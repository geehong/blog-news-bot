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


def _build_reference_links(articles: List[Dict]) -> str:
    lines = ["\n\n---\n### 참고 링크\n"]
    for i, a in enumerate(articles, 1):
        lines.append(f"{i}. [{a['title']}]({a['link']})")
    return "\n".join(lines) + "\n"


def merge_and_publish(site: str, articles: List[Dict], dry_run: bool = False, post_status: str = 'draft', is_manual: bool = False) -> Optional[str]:
    """선택/클러스터링된 기사 목록을 AI로 하나의 머지글로 가공합니다."""
    # 겹침 실행 등으로 이미 머지 완료 처리된 원문 링크가 다시 들어오면 걸러냄 — AI 호출/업로드
    # 전에 확인해서, 이미 끝난 작업을 또 하느라 API를 낭비하거나 중복 글을 만들지 않도록 함
    articles = [a for a in articles if not article_store.is_already_merged_link(site, a['link'])]
    if not articles:
        return None

    settings = get_settings(site)  # 요청마다 새로 로드 — 다른 사이트 설정과 섞이지 않도록 함
    action_type = "merge" if is_manual else "unassigned"

    # 1차 수집 시 판별된 content_type('news' vs 'post'/'blog')을 반영
    # 머지 대상 기사 중 'news' 비율이 높거나 news가 지정되어 있으면 뉴스 단신 포맷 적용
    news_count = sum(1 for a in articles if a.get('content_type') == 'news')
    post_count = sum(1 for a in articles if a.get('content_type') in ('post', 'blog'))
    
    first_stage_format = getattr(settings, "FIRST_STAGE_FORMAT", None)
    if first_stage_format is not None:
        effective_format = first_stage_format
    else:
        effective_format = "news" if news_count > post_count else "blog"

    news_items = [{'title': a['title'], 'link': a['link'], 'pubDate': a.get('pubDate', '')} for a in articles]
    if effective_format == "news":
        news_text = ""
        for idx, item in enumerate(news_items, 1):
            news_text += f"{idx}. 제목: {item['title']}\n   링크: {item['link']}\n   날짜: {item['pubDate']}\n\n"
        prompt = settings.NEWS_PROMPT_TEMPLATE.replace("{news_text}", news_text).replace("{tone}", settings.TONE)
        blog_content = AIGenerator._generate(settings, prompt)
    else:
        blog_content = AIGenerator.generate_blog_post(settings, news_items)

    title_match = re.search(r'^#\s+(.+)$', blog_content, re.MULTILINE)
    post_title = title_match.group(1) if title_match else f"{site} 트렌드 - {datetime.now().strftime('%Y-%m-%d')}"
    if title_match:
        blog_content = blog_content.replace(title_match.group(0), '', 1).strip()

    file_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{site}_news.md"
    group_id = hashlib.sha1(('|'.join(sorted(a['id'] for a in articles))).encode('utf-8')).hexdigest()[:12]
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
        article_store.mark_merged(
            site, [a['id'] for a in articles],
            post_url=None, file_name=file_name, publish_status=False,
            display_title=post_title, post_slug=None,
            sources_list=articles, action_type=action_type
        )
        article_store.mark_links_merged(site, [a['link'] for a in articles])
        return None

    slug = slugify(articles[0]['title'], fallback=f"{site}-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    post_url, post_slug = WPPublisher.upload_draft(settings, post_title, blog_content, post_status=post_status, slug=slug)
    if post_url:
        article_store.mark_merged(
            site, [a['id'] for a in articles],
            post_url=post_url, file_name=file_name, publish_status=(post_status == 'publish'),
            display_title=post_title, post_slug=post_slug,
            sources_list=articles, action_type=action_type
        )
        article_store.mark_links_merged(site, [a['link'] for a in articles])
    return post_url
