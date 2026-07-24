import os
import re
import hashlib
from datetime import datetime
from typing import List, Dict, Optional

from app.core.config import get_settings
from app.services.ai_generator import AIGenerator
from app.services.wp_publisher import WPPublisher
from app.services import article_store
from app.utils.slugify import slugify


def merge_and_publish(site: str, articles: List[Dict], dry_run: bool = False, post_status: str = 'draft', provider: str = 'gemini') -> Optional[str]:
    """선택/클러스터링된 기사 목록을 AI로 하나의 머지글로 가공합니다.

    새로 만들어지는 머지 결과는 아직 워드프레스 액션(임시저장/발행)을 정하지 않았으므로
    action_type='unassigned'로 시작합니다. 머지에 사용된 원문들은 목록에서 지워지지 않고
    action_type='merged'로 표시된 채 그대로 남습니다 (keep_sources_visible=True).

    선택 항목 중 이미 다른 원문들을 품은 결과물(예: 이전에 머지된 글, sources를 가진 레코드)이
    섞여 있으면, 그 안의 원문들을 펼쳐서(flatten) AI 생성 재료로 사용합니다 — 그룹 레코드 자체는
    최상위에 link/title이 없어서 그대로 쓰면 에러가 나기 때문.

    'link'가 있으면(원문 기사) 그대로 쓰고, 없으면(그룹/결과물 레코드) sources를 펼쳐 씁니다.
    sources가 []인 오래된 결과물 레코드(link도 sources도 없음)는 병합 재료로 쓸 수 없으므로
    건너뜁니다 — 예전엔 `a.get('sources')`의 진위 판정만 썼는데, sources가 존재하지만 빈 리스트인
    레코드가 else 분기로 빠져 link 없는 그룹 레코드 자체가 그대로 들어가 KeyError('link')가 났었음."""
    top_level_ids = [a['id'] for a in articles]

    flat_sources: List[Dict] = []
    for a in articles:
        if a.get('link'):
            flat_sources.append(a)
        elif a.get('sources'):
            flat_sources.extend(a['sources'])

    # 겹침 실행 등으로 이미 머지 완료 처리된 원문 링크가 다시 들어오면 걸러냄 — AI 호출/업로드
    # 전에 확인해서, 이미 끝난 작업을 또 하느라 API를 낭비하거나 중복 글을 만들지 않도록 함
    flat_sources = [a for a in flat_sources if not article_store.is_already_merged_link(site, a['link'])]
    if not flat_sources:
        # 조용히 None을 반환하면 호출부(서버 라우트/크론)가 예외가 안 났다는 이유만으로 "성공"으로
        # 오인해 실제로는 아무것도 안 만들어졌는데 성공 메시지를 띄우는 문제가 있었음 — 예외로
        # 명확히 실패 사유를 알림.
        raise ValueError("선택한 원문이 이미 다른 글에 사용되어 병합할 내용이 없습니다")

    settings = get_settings(site)  # 요청마다 새로 로드 — 다른 사이트 설정과 섞이지 않도록 함

    # 1차 수집 시 판별된 content_type('news' vs 'post'/'blog')을 반영
    # 머지 대상 기사 중 'news' 비율이 높거나 news가 지정되어 있으면 뉴스 단신 포맷 적용
    news_count = sum(1 for a in flat_sources if a.get('content_type') == 'news')
    post_count = sum(1 for a in flat_sources if a.get('content_type') in ('post', 'blog'))

    first_stage_format = getattr(settings, "FIRST_STAGE_FORMAT", None)
    if first_stage_format is not None:
        effective_format = first_stage_format
    else:
        effective_format = "news" if news_count > post_count else "blog"

    news_items = [{'title': a['title'], 'link': a['link'], 'pubDate': a.get('pubDate', '')} for a in flat_sources]
    if effective_format == "news":
        news_text = ""
        for idx, item in enumerate(news_items, 1):
            news_text += f"{idx}. 제목: {item['title']}\n   링크: {item['link']}\n   날짜: {item['pubDate']}\n\n"
        prompt = settings.NEWS_PROMPT_TEMPLATE.replace("{news_text}", news_text).replace("{tone}", settings.TONE)
        blog_content = AIGenerator.generate(settings, prompt, provider=provider)
    else:
        blog_content = AIGenerator.generate_blog_post(settings, news_items, provider=provider)

    title_match = re.search(r'^#\s+(.+)$', blog_content, re.MULTILINE)
    post_title = title_match.group(1) if title_match else f"{site} 트렌드 - {datetime.now().strftime('%Y-%m-%d')}"
    if title_match:
        blog_content = blog_content.replace(title_match.group(0), '', 1).strip()

    group_id = hashlib.sha1(('|'.join(sorted(top_level_ids))).encode('utf-8')).hexdigest()[:12]
    # group_id를 파일명에 포함 — 초 단위 타임스탬프만 쓰면 같은 초에 여러 머지가 처리될 때
    # (예: --merge-pending으로 여러 클러스터를 연속 처리) 서로 다른 머지가 같은 파일을 덮어씀
    file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{site}_{group_id}_news.md"
    now_iso = datetime.now().isoformat()
    frontmatter = (
        f"---\n"
        f"id: \"{group_id}\"\n"
        f"title: \"{post_title}\"\n"
        f"content_type: \"{effective_format}\"\n"
        f"draft: true\n"
        f"date: \"{now_iso}\"\n"
        f"edit_history: []\n"
        f"---\n\n"
    )
    today_folder = datetime.now().strftime('%Y-%m-%d')
    date_backup_dir = os.path.join(settings.BACKUPS_DIR, today_folder)
    os.makedirs(date_backup_dir, exist_ok=True)
    file_path = os.path.join(date_backup_dir, file_name)
    with open(file_path, 'w', encoding='utf-8') as f:
        f.write(frontmatter + blog_content)

    if dry_run:
        # 로컬 저장만 하고 워드프레스 액션은 아직 안 정했으므로 작업전(unassigned).
        # content_type은 실제로 어떤 템플릿(news/blog)으로 생성했는지(effective_format) 그대로 넘김
        # — mark_merged가 원문 비율로 다시 추측하면 동점일 때 실제 생성 템플릿과 라벨이 어긋날 수 있음
        article_store.mark_merged(
            site, top_level_ids,
            post_url=None, file_name=file_name, publish_status=False,
            display_title=post_title, post_slug=None,
            sources_list=flat_sources, action_type="unassigned",
            keep_sources_visible=True, content_type=effective_format,
        )
        article_store.mark_links_merged(site, [a['link'] for a in flat_sources])
        return None

    slug = slugify(flat_sources[0]['title'], fallback=f"{site}-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    post_url, post_slug = WPPublisher.upload_draft(settings, post_title, blog_content, post_status=post_status, slug=slug)
    if post_url:
        # 실제 발행됐을 때만 news/blog, 임시저장이면 draft_news/draft_blog — action_type과
        # publish_status가 항상 같이 맞아떨어지게 함
        is_published = (post_status == 'publish')
        final_action_type = effective_format if is_published else f"draft_{effective_format}"
        article_store.mark_merged(
            site, top_level_ids,
            post_url=post_url, file_name=file_name, publish_status=is_published,
            display_title=post_title, post_slug=post_slug,
            sources_list=flat_sources, action_type=final_action_type,
            keep_sources_visible=True, content_type=effective_format,
        )
        article_store.mark_links_merged(site, [a['link'] for a in flat_sources])
    return post_url
