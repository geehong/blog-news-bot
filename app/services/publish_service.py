import os
import re
import urllib.parse
import requests
from datetime import datetime
from typing import List, Dict, Optional, Tuple

from app.core.config import get_settings
from app.services.ai_generator import AIGenerator
from app.services.wp_publisher import WPPublisher
from app.services import article_store
from app.utils.slugify import slugify

GENERATORS = {
    'blog': AIGenerator.generate_single_blog_post,
    'news': AIGenerator.generate_news_brief,
}
CATEGORY_NAMES = {
    'blog': None,
    'news': 'news',
}


def publish_individual(site: str, articles: List[Dict], action_type: str, dry_run: bool = False, post_status: str = 'draft', provider: str = 'gemini') -> List[Tuple[Dict, Optional[str], Optional[str]]]:
    """선택된 기사들을 하나씩 AI로 가공해 각각 별도 글로 발행합니다.

    반환값: (기사, 발행 URL 또는 None, 에러 메시지 또는 None) 튜플 리스트.
    """
    if action_type not in GENERATORS:
        raise ValueError(f"알 수 없는 action_type: {action_type}")

    settings = get_settings(site)
    generate = GENERATORS[action_type]
    category_name = CATEGORY_NAMES[action_type]

    results = []
    for article in articles:
        # 그룹 구조인 경우 첫 번째 원문 기사를 기준으로 생성 및 검사
        source = article['sources'][0] if 'sources' in article and article['sources'] else article
        if article_store.is_already_merged_link(site, source.get('link', '')):
            results.append((article, None, "이미 처리된 원문입니다 (중복 실행 방지)"))
            continue
        try:
            title = source.get('title') or source.get('display_title') or '제목 없음'
            print(f"✍️ [블로깅 처리 중] '{title}' ({action_type}) 생성 시도...")
            news_item = {'title': title, 'link': source.get('link', ''), 'pubDate': source.get('pubDate', '')}
            content = generate(settings, news_item, provider=provider)

            title_match = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
            post_title = title_match.group(1) if title_match else title
            if title_match:
                content = content.replace(title_match.group(0), '', 1).strip()

            # (사용자 요청에 따라 뉴스기사 링크는 빼고 AI가 생성한 학술 참조만 유지하기 위해 주석 처리)
            # content += _build_reference_links([source])

            frontmatter = f"---\ntitle: \"{post_title}\"\ndraft: true\ndate: \"{datetime.now().isoformat()}\"\n---\n\n"
            file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{site}_{action_type}_{article['id']}.md"
            file_path = os.path.join(settings.BACKUPS_DIR, file_name)
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(frontmatter + content)

            if dry_run:
                print(f"ℹ️ [dry-run] 로컬 백업 완료: {file_name}")
                results.append((article, None, None))
                continue

            slug = slugify(title, fallback=f"{site}-{action_type}-{article['id']}")
            post_url, post_slug = WPPublisher.upload_draft(settings, post_title, content, category_name=category_name, post_status=post_status, slug=slug)
            if post_url:
                sources_to_save = article.get('sources')
                if not sources_to_save:
                    sources_to_save = [article]
                # 실제 발행됐을 때만 news/blog, 임시저장이면 draft_news/draft_blog — action_type과
                # publish_status가 항상 같이 맞아떨어지게 함 (하나가 발행을 뜻하면 나머지도 그래야 함)
                is_published = (post_status == 'publish')
                final_action_type = action_type if is_published else f"draft_{action_type}"
                article_store.mark_merged(
                    site, [article['id']],
                    post_url=post_url, file_name=file_name, action_type=final_action_type, publish_status=is_published,
                    display_title=post_title, post_slug=post_slug,
                    sources_list=sources_to_save,
                )
                article_store.mark_links_merged(site, [source.get('link', '')])
                results.append((article, post_url, None))
            else:
                results.append((article, None, "워드프레스 업로드 실패"))
        except Exception as e:
            import traceback
            err_msg = f"에러: {e}"
            print(f"❌ [블로깅 처리 실패] '{source.get('title', '제목 없음')}' 처리 중 에러:\n{traceback.format_exc()}")
            results.append((article, None, err_msg))

    return results


def get_wp_post_id(settings, record: Dict) -> Optional[int]:
    """포스트의 워드프레스 ID를 가져옵니다. 저장된 ID가 없거나 URL 구조가 단축 링크(?p=) 형태가
    아닐 경우, 워드프레스 API를 슬러그로 조회하여 ID를 동적으로 찾아냅니다."""
    # 1. 이미 저장된 post_id가 있으면 바로 사용
    if record.get('post_id'):
        return int(record['post_id'])

    # 2. post_url에서 ?p= 추출 시도
    post_url = record.get('post_url')
    if post_url:
        query = urllib.parse.urlparse(post_url).query
        p_val = urllib.parse.parse_qs(query).get('p', [None])[0]
        if p_val and p_val.isdigit():
            return int(p_val)

    # 3. post_slug 또는 post_url의 마지막 경로를 slug로 삼아 워드프레스 API 조회
    slug = record.get('post_slug')
    if not slug and post_url:
        path = urllib.parse.urlparse(post_url).path.strip('/')
        if path:
            slug = path.split('/')[-1]

    if slug:
        headers = WPPublisher._auth_headers(settings)
        url = f"{settings.WP_URL}/wp-json/wp/v2/posts"
        params = {
            'slug': slug,
            'status': 'publish,draft,trash,private,pending,future'
        }
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=15)
            if resp.status_code == 200:
                posts = resp.json()
                if posts:
                    return posts[0]['id']
        except Exception as e:
            print(f"⚠️ 워드프레스 슬러그('{slug}')로 글 ID 조회 실패: {e}")

    return None


def delete_articles_permanently_with_cleanup(site: str, article_ids: List[str]) -> int:
    """목록에서 선택삭제할 때 워드프레스 글(있는 경우)을 삭제하고 목록 DB에서 정리합니다.
    로컬 백업 마크다운 파일은 차후 참조를 위해 삭제하지 않고 디스크에 안전 보존합니다."""
    settings = get_settings(site)
    for article_id in article_ids:
        record = article_store.get_by_id(site, article_id)
        if not record:
            continue
        post_id = get_wp_post_id(settings, record)
        if post_id:
            WPPublisher.delete_post(settings, post_id)
    return article_store.delete_articles_permanently(site, article_ids)


def publish_custom(site: str, custom_title: str, custom_text: str = "", post_status: str = 'draft') -> Optional[str]:
    """사용자가 직접 입력한 주제/텍스트로 AI 글을 작성하고 워드프레스에 포스팅합니다."""
    settings = get_settings(site)

    news_item = {
        'title': custom_title,
        'link': '',
        'pubDate': datetime.now().strftime('%Y-%m-%d %H:%M')
    }
    if custom_text.strip():
        news_item['title'] = f"{custom_title}\n\n[참조 상세 내용 및 노트]:\n{custom_text.strip()}"

    print(f"✍️ [사용자 정의 블로깅 처리 중] '{custom_title}' 생성 시도...")
    content = AIGenerator.generate_single_blog_post(settings, news_item)

    title_match = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
    post_title = title_match.group(1) if title_match else custom_title
    if title_match:
        content = content.replace(title_match.group(0), '', 1).strip()

    frontmatter = f"---\ntitle: \"{post_title}\"\ndraft: true\ndate: \"{datetime.now().isoformat()}\"\n---\n\n"
    custom_article_id = f"custom_{int(datetime.now().timestamp() * 1000)}"
    # article_id를 파일명에 포함 — 초 단위 타임스탬프만 쓰면 같은 초에 연달아 호출될 때 파일이 충돌함
    file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{site}_custom_{custom_article_id}.md"
    file_path = os.path.join(settings.BACKUPS_DIR, file_name)
    with open(file_path, 'w', encoding='utf-8') as f:
        f.write(frontmatter + content)

    slug = slugify(custom_title, fallback=f"{site}-custom-{custom_article_id}")
    post_url, post_slug = WPPublisher.upload_draft(settings, post_title, content, category_name="블로그", post_status=post_status, slug=slug)

    article_record = {
        'id': custom_article_id,
        'title': custom_title,
        'link': '',
        'pubDate': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'collected_at': datetime.now().isoformat()
    }
    article_store.add_new_articles(site, [article_record])
    if post_url:
        article_store.mark_merged(
            site, [custom_article_id],
            post_url=post_url, file_name=file_name, action_type='blog', publish_status=(post_status == 'publish'),
            display_title=post_title, post_slug=post_slug, status='written',
        )

    return post_url


def publish_editor_post(site: str, title: str, html_content: str, post_status: str = 'draft', slug: Optional[str] = None, save_target: str = 'wp') -> Tuple[Optional[str], str]:
    """TinyMCE 에디터에서 사용자가 작성한 HTML 본문을 로컬 마크다운 및 DB에 저장하고 선택시 워드프레스에 반영합니다."""
    settings = get_settings(site)

    custom_article_id = f"editor_{int(datetime.now().timestamp() * 1000)}"
    file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{site}_editor_{custom_article_id}.md"
    file_path = os.path.join(settings.BACKUPS_DIR, file_name)

    is_published = (post_status == 'publish' and save_target != 'local_only')
    target_slug = slug.strip() if slug and slug.strip() else slugify(title, fallback=f"{site}-editor-{custom_article_id}")

    post_url = None
    post_slug = target_slug

    if save_target != 'local_only':
        res_url, res_slug = WPPublisher.upload_draft(settings, title, html_content, category_name="블로그", post_status=post_status, slug=target_slug)
        if res_url:
            post_url = res_url
            post_slug = res_slug or target_slug

    frontmatter = f"---\nid: \"{custom_article_id}\"\ntitle: \"{title}\"\ncontent_type: \"blog\"\ndraft: {'true' if not is_published else 'false'}\ndate: \"{datetime.now().isoformat()}\"\n---\n\n"
    with open(file_path, 'w', encoding='utf-8') as f:
        f.write(frontmatter + html_content)

    article_record = {
        'id': custom_article_id,
        'title': title,
        'link': '',
        'pubDate': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'collected_at': datetime.now().isoformat()
    }
    article_store.add_new_articles(site, [article_record])
    
    action_type = 'blog' if is_published else ('draft_blog' if save_target == 'wp_draft' else 'unassigned')
    article_store.mark_merged(
        site, [custom_article_id],
        post_url=post_url, file_name=file_name, action_type=action_type, publish_status=is_published,
        display_title=title, post_slug=post_slug, status='written' if is_published else 'AiGeneration',
    )

    return post_url, file_name


def sync_with_wordpress(site: str) -> int:
    """로컬 DB의 발행 완료('merged'/'news'/'blog') 상태인 글들이 워드프레스 상에 여전히
    잘 존재하고 있는지 확인하고, 삭제된 글은 로컬 목록에서 대기중(pending)으로 되돌립니다.
    원복된 글 개수를 반환합니다."""
    settings = get_settings(site)
    articles = article_store.load_articles(site)

    # post_url 이 있고 status 가 'AiGeneration' 인 글들을 필터링
    merged_articles = [a for a in articles if a.get('post_url') and a.get('status') == 'AiGeneration']
    if not merged_articles:
        return 0

    post_map = {}
    for a in merged_articles:
        post_id = get_wp_post_id(settings, a)
        if post_id:
            post_map[post_id] = a['id']

    if not post_map:
        return 0

    # 워드프레스 상의 현재 상태 조회
    wp_status = WPPublisher.check_posts_status(settings, list(post_map.keys()))

    reverted_count = 0
    for post_id, local_id in post_map.items():
        status = wp_status.get(post_id, 'unknown')
        if status in ('deleted', 'trash'):
            print(f"🔄 [동기화] 워드프레스 글(#{post_id}) 삭제/휴지통 감지됨. 로컬 기사 ID '{local_id}' 복구 시도...")
            # 워드프레스에서 삭제되었으므로 로컬 백업 파일도 함께 지워줍니다.
            record = article_store.get_by_id(site, local_id)
            if record and record.get('file_name'):
                path = os.path.join(settings.BACKUPS_DIR, record['file_name'])
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except Exception as e:
                        print(f"⚠️ 백업 파일 삭제 오류: {e}")

            # 로컬 목록에서도 영구 삭제
            article_store.delete_articles_permanently(site, [local_id])
            reverted_count += 1

    return reverted_count
