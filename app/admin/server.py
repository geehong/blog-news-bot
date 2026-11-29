import os
import re
import json
import hashlib
import secrets
import urllib.parse
from datetime import datetime
from typing import Annotated

from fastapi import FastAPI, Depends, Form, HTTPException, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.responses import RedirectResponse, PlainTextResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from starlette.requests import Request

import markdown
from app.core.config import list_sites, load_site_config, save_site_config, get_settings, ENV_PATH
from app.services import article_store
from app.services.merge_service import merge_and_publish
from app.services.publish_service import publish_individual, delete_articles_permanently_with_cleanup, publish_custom, publish_editor_post
from app.services.ai_generator import AIGenerator
from app.utils.text import count_body_chars
from dotenv import dotenv_values

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

app = FastAPI(title="blog-news-bot 관리")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIR)
security = HTTPBasic()


def render(request: Request, template: str, context: dict, active_site: str | None = None, active_tab: str | None = None):
    """모든 페이지에 공통으로 필요한 사이드바/탭 컨텍스트를 주입해 렌더링합니다."""
    full_context = {
        **context,
        "sites": list_sites(),
        "active_site": active_site,
        "active_tab": active_tab,
    }
    return templates.TemplateResponse(request, template, full_context)


def _batch_result_message(site: str, titles: list[str], action_name: str, fail_count: int = 0, fail_reason: str = "") -> str:
    """일괄 액션(머지/블로깅/단신발행/유형변경/삭제) 결과 메시지를 통일된 형식으로 만들고
    서버 콘솔에도 같이 남깁니다. titles: 처리 대상 표시용 제목 리스트 (첫 항목이 대표)."""
    total = len(titles)
    first = (titles[0] if titles else "(제목 없음)")[:40]
    label = f"{first}...외 {total - 1}개" if total > 1 else first
    if fail_count == 0:
        message = f"{label}가 {action_name}되었습니다."
    else:
        message = f"{label}중 {fail_count}개가 {action_name}이 {fail_reason}로 실패하였습니다."
    print(f"[{site}] {message}")
    return message


def require_login(credentials: Annotated[HTTPBasicCredentials, Depends(security)]):
    env = dotenv_values(ENV_PATH)
    correct_username = env.get("ADMIN_USERNAME", "admin")
    correct_password = env.get("ADMIN_PASSWORD", "")

    is_user_ok = secrets.compare_digest(credentials.username, correct_username)
    is_pw_ok = secrets.compare_digest(credentials.password, correct_password)

    if not (is_user_ok and is_pw_ok):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="아이디 또는 비밀번호가 올바르지 않습니다.",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


@app.get("/")
def index(request: Request, user: str = Depends(require_login)):
    return render(request, "index.html", {})


@app.get("/site/{site}")
def edit_site(request: Request, site: str, user: str = Depends(require_login)):
    try:
        config = load_site_config(site)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="사이트를 찾을 수 없습니다.")

    settings = get_settings(site)
    keywords_text = "\n".join(config.get("keywords", []))
    blog_prompt = config.get("prompt_template") or config.get("blog_prompt_template") or settings.PROMPT_TEMPLATE
    news_prompt = config.get("news_prompt_template") or settings.NEWS_PROMPT_TEMPLATE

    return render(
        request,
        "edit_site.html",
        {
            "site": site,
            "schedule_interval_minutes": config.get("schedule_interval_minutes", 60),
            "news_items_per_keyword": config.get("news_items_per_keyword", 5),
            "keywords_text": keywords_text,
            "tone": config.get("tone", ""),
            "prompt_template": blog_prompt,
            "news_prompt_template": news_prompt,
            "models": config.get("models", []),
            "saved": request.query_params.get("saved") == "1",
        },
        active_site=site,
        active_tab="settings",
    )


@app.post("/site/{site}")
def save_site(
    site: str,
    schedule_interval_minutes: int = Form(...),
    news_items_per_keyword: int = Form(...),
    keywords_text: str = Form(""),
    tone: str = Form(""),
    prompt_template: str = Form(""),
    news_prompt_template: str = Form(""),
    user: str = Depends(require_login),
):
    try:
        config = load_site_config(site)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="사이트를 찾을 수 없습니다.")

    keywords = [line.strip() for line in keywords_text.splitlines() if line.strip()]

    config["schedule_interval_minutes"] = schedule_interval_minutes
    config["news_items_per_keyword"] = news_items_per_keyword
    config["keywords"] = keywords
    config["tone"] = tone
    config["prompt_template"] = prompt_template
    config["news_prompt_template"] = news_prompt_template

    save_site_config(site, config)
    return RedirectResponse(url=f"/site/{site}?saved=1", status_code=status.HTTP_303_SEE_OTHER)


def _get_article_char_count(site: str, file_name: str) -> int:
    """마크다운 파일에서 본문 순수 글자 수를 계산합니다."""
    if not file_name:
        return 0
    try:
        path = _safe_backup_path(site, file_name)
        if path and os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
            return count_body_chars(content)
    except Exception:
        pass
    return 0


@app.get("/site/{site}/articles")
def list_articles(
    request: Request,
    site: str,
    page: int = 1,
    page_size: int = 10,
    q: str = "",
    filter_type: str = "all",
    sort_by: str = "date",
    sort_dir: str = "desc",
    user: str = Depends(require_login)
):
    articles = article_store.load_articles(site)
    grouped = article_store.group_for_display(articles)

    # display_title은 머지/처리 시점에 이미 JSON에 캐싱되어 있어 보통은 파일을 다시 열 필요가 없음.
    # 아직 캐싱 전의 옛 레코드만 예외적으로 .md에서 한 번 읽어 보완.
    settings = get_settings(site)
    backups_dir = settings.BACKUPS_DIR
    for a in grouped:
        if not a.get("display_title"):
            a["display_title"] = article_store.read_post_title(backups_dir, a.get("file_name")) or a.get("title", "")

    result = article_store.paginate(grouped, page=page, page_size=page_size, q=q, filter_type=filter_type, sort_by=sort_by, sort_dir=sort_dir)

    for item in result["items"]:
        char_cnt = _get_article_char_count(site, item.get("file_name"))
        item["char_count"] = char_cnt
        item["char_count_formatted"] = f"{char_cnt:,}" if char_cnt else ""

    return render(
        request,
        "articles.html",
        {
            "site": site,
            "articles": result["items"],
            "page": result["page"],
            "page_size": result["page_size"],
            "total_pages": result["total_pages"],
            "total": result["total"],
            "start_idx": result["start_idx"],
            "end_idx": result["end_idx"],
            "q": result["q"],
            "filter_type": result["filter_type"],
            "sort_by": result["sort_by"],
            "sort_dir": result["sort_dir"],
            "merged_url": request.query_params.get("merged_url"),
            "error": request.query_params.get("error"),
            "merged_url_json": json.dumps(request.query_params.get("merged_url")),
            "error_json": json.dumps(request.query_params.get("error")),
            "wp_url": get_settings(site).WP_URL,
        },
        active_site=site,
        active_tab="articles",
    )


def _redirect_to_articles(
    site: str,
    page: int = 1,
    page_size: int = 10,
    q: str = "",
    filter_type: str = "all",
    *,
    merged_url: str | None = None,
    error: str | None = None
):
    params = {"page": page, "page_size": page_size}
    if q:
        params["q"] = q
    if filter_type and filter_type != "all":
        params["filter_type"] = filter_type
    if merged_url:
        params["merged_url"] = merged_url
    if error:
        params["error"] = error
    return RedirectResponse(
        url=f"/site/{site}/articles?{urllib.parse.urlencode(params)}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@app.post("/site/{site}/merge")
def merge_selected(
    site: str,
    article_ids: list[str] = Form([]),
    provider: str = Form("gemini"),
    page: int = Form(1),
    page_size: int = Form(10),
    q: str = Form(""),
    user: str = Depends(require_login),
):
    """머지는 항상 로컬 전용입니다 (워드프레스에 올리지 않음). 사용된 원문은 action_type='merged'로
    목록에 남고, 새로 만들어진 결과물은 action_type='unassigned' 상태로 시작해 이후 Blog/News
    버튼으로 별도 발행합니다."""
    if len(article_ids) < 2:
        return _redirect_to_articles(site, page, page_size, q, error="머지는 2개 이상 선택해야 합니다")
    if provider not in ("gemini", "groq"):
        raise HTTPException(status_code=400, detail="지원하지 않는 AI 엔진입니다.")

    selected = article_store.get_by_ids(site, article_ids)
    titles = [(a.get('display_title') or a.get('title') or '') for a in selected]
    try:
        merge_and_publish(site, selected, dry_run=True, provider=provider)
    except Exception as e:
        message = _batch_result_message(site, titles, "머지", fail_count=len(selected), fail_reason=str(e))
        return _redirect_to_articles(site, page, page_size, q, error=message)

    message = _batch_result_message(site, titles, "머지")
    return _redirect_to_articles(site, page, page_size, q, merged_url=message)


@app.post("/site/{site}/publish")
def publish_selected(
    site: str,
    action_type: str = Form(...),
    article_ids: list[str] = Form([]),
    dry_run: str = Form(""),
    post_status: str = Form("draft"),
    provider: str = Form("gemini"),
    page: int = Form(1),
    page_size: int = Form(10),
    q: str = Form(""),
    user: str = Depends(require_login),
):
    if action_type not in ("blog", "news"):
        raise HTTPException(status_code=400, detail="잘못된 action_type입니다.")
    if not article_ids:
        return _redirect_to_articles(site, page, page_size, q, error="선택된 글이 없습니다")
    if provider not in ("gemini", "groq"):
        raise HTTPException(status_code=400, detail="지원하지 않는 AI 엔진입니다.")

    selected = article_store.get_by_ids(site, article_ids)
    titles = [(a.get('display_title') or a.get('title') or '') for a in selected]
    action_label = "블로깅" if action_type == "blog" else "단신발행"
    results = publish_individual(site, selected, action_type, dry_run=bool(dry_run), post_status=post_status, provider=provider)

    fail_reasons = [err for _, _, err in results if err is not None]
    fail_count = len(fail_reasons)
    message = _batch_result_message(site, titles, action_label, fail_count=fail_count, fail_reason=(fail_reasons[0] if fail_reasons else ""))

    if fail_count == 0:
        return _redirect_to_articles(site, page, page_size, q, merged_url=message)
    return _redirect_to_articles(site, page, page_size, q, error=message)


@app.post("/site/{site}/custom-publish")
def publish_custom_route(
    site: str,
    custom_title: str = Form(...),
    custom_text: str = Form(""),
    post_status: str = Form("draft"),
    page: int = Form(1),
    page_size: int = Form(10),
    q: str = Form(""),
    user: str = Depends(require_login),
):
    if not custom_title.strip():
        return _redirect_to_articles(site, page, page_size, q, error="주제 또는 제목을 입력해주세요.")

    try:
        post_url = publish_custom(site, custom_title.strip(), custom_text.strip(), post_status=post_status)
    except Exception as e:
        return _redirect_to_articles(site, page, page_size, q, error=f"글 생성 실패: {e}")

    if post_url:
        return _redirect_to_articles(site, page, page_size, q, merged_url=f"직접 작성 글 발행 완료: {post_url}")
    return _redirect_to_articles(site, page, page_size, q, error="워드프레스 업로드 실패")


@app.get("/site/{site}/wp-edit-redirect/{article_id}")
def redirect_to_wp_editor(site: str, article_id: str, user: str = Depends(require_login)):
    settings = get_settings(site)
    article = article_store.get_by_id(site, article_id)
    if not article:
        raise HTTPException(status_code=404, detail="글을 찾을 수 없습니다.")

    from app.services.publish_service import get_wp_post_id
    from app.services.wp_publisher import WPPublisher
    from app.utils.slugify import slugify

    post_id = get_wp_post_id(settings, article)
    
    # 아직 워드프레스에 올라가지 않은 로컬 머지글인 경우: 지금 클릭 시점에 즉시 임시글로 업로드 후 워드프레스 에디터 화면으로 이동!
    if not post_id and article.get("file_name"):
        file_path = os.path.join(settings.BACKUPS_DIR, article["file_name"])
        if os.path.exists(file_path):
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
            # frontmatter 파싱
            title = article.get("display_title") or "제목 없음"
            if content.startswith("---"):
                parts = content.split("---", 2)
                if len(parts) >= 3:
                    content = parts[2].strip()
            
            slug = slugify(title, fallback=f"{site}-{article_id}")
            category_name = "news" if article.get("content_type") == "news" else None
            post_url, post_slug = WPPublisher.upload_draft(settings, title, content, category_name=category_name, post_status="draft", slug=slug)
            if post_url:
                article["post_url"] = post_url
                article["post_slug"] = post_slug
                post_id = get_wp_post_id(settings, article)
                article_store.mark_merged(
                    site, [s["id"] for s in article.get("sources", [article]) if "id" in s],
                    post_url=post_url, file_name=article["file_name"], publish_status=False,
                    display_title=title, post_slug=post_slug, sources_list=article.get("sources")
                )

    if post_id and settings.WP_URL:
        target_url = f"{settings.WP_URL.rstrip('/')}/wp-admin/post.php?post={post_id}&action=edit"
        return RedirectResponse(url=target_url, status_code=status.HTTP_302_FOUND)

    fallback_url = f"{settings.WP_URL.rstrip('/')}/wp-admin/post-new.php" if settings.WP_URL else "/"
    return RedirectResponse(url=fallback_url, status_code=status.HTTP_302_FOUND)


@app.get("/site/{site}/create", response_class=HTMLResponse)
def create_page(site: str, request: Request, user: str = Depends(require_login)):
    sites = list_sites()
    if site not in sites:
        raise HTTPException(status_code=404, detail="사이트를 찾을 수 없습니다.")
    return render(request, "create.html", {"site": site, "title": "", "content": ""}, active_site=site, active_tab="create")


@app.post("/site/{site}/create")
def submit_create_page(
    request: Request,
    site: str,
    title: str = Form(""),
    content: str = Form(""),
    slug: str = Form(None),
    action: str = Form("save"),
    save_target: str = Form("wp"),
    user: str = Depends(require_login),
):
    title_str = title.strip()
    content_str = content.strip()

    if not title_str or not content_str:
        return render(
            request,
            "create.html",
            {
                "site": site,
                "title": title,
                "content": content,
                "slug": slug,
                "error": "제목과 본문 내용을 모두 입력해 주세요.",
            },
            active_site=site,
            active_tab="create",
        )

    try:
        post_status = "publish" if action == "publish" or save_target == "wp_publish" else "draft"
        post_url, file_name = publish_editor_post(site, title_str, content_str, post_status=post_status, slug=slug, save_target=save_target)
        
        # 저장 후 생성된 포스트 수정 화면으로 리다이렉트
        redirect_url = f"/site/{site}/post/{file_name}?saved=1"
        if post_url and save_target != "local_only":
            from app.services.publish_service import get_wp_post_id
            settings = get_settings(site)
            mock_record = {"post_url": post_url}
            post_id = get_wp_post_id(settings, mock_record)
            if post_id and settings.WP_URL:
                wp_edit_url = f"{settings.WP_URL}/wp-admin/post.php?post={post_id}&action=edit"
                redirect_url += f"&wp_edit_url={urllib.parse.quote(wp_edit_url)}"

        return RedirectResponse(url=redirect_url, status_code=303)
    except Exception as e:
        return render(
            request,
            "create.html",
            {
                "site": site,
                "title": title,
                "content": content,
                "slug": slug,
                "error": f"글 저장/발행 실패: {e}",
            },
            active_site=site,
            active_tab="create",
        )


@app.post("/site/{site}/api/ai-refine")
def ai_refine_api(
    site: str,
    mode: str = Form("refine"),
    title: str = Form(""),
    content: str = Form(""),
    instruction: str = Form(""),
    provider: str = Form("gemini"),
    user: str = Depends(require_login),
):
    settings = get_settings(site)
    if provider not in ("gemini", "groq"):
        raise HTTPException(status_code=400, detail="지원하지 않는 AI 엔진입니다.")

    if mode == "create":
        topic = title.strip() if title.strip() else instruction.strip()
        if not topic:
            raise HTTPException(status_code=400, detail="생성할 주제를 입력해주세요.")
        news_item = {'title': topic, 'link': '', 'pubDate': datetime.now().strftime('%Y-%m-%d %H:%M')}
        try:
            md_content = AIGenerator.generate_single_blog_post(settings, news_item, provider=provider)
            title_match = re.search(r'^#\s+(.+)$', md_content, re.MULTILINE)
            post_title = title_match.group(1) if title_match else topic
            if title_match:
                md_content = md_content.replace(title_match.group(0), '', 1).strip()
            html_content = markdown.markdown(md_content, extensions=['fenced_code', 'tables'])
            return {"title": post_title, "content": html_content}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    elif mode == "refine_news":
        if not content.strip():
            raise HTTPException(status_code=400, detail="수정할 본문 내용이 없습니다. 본문을 작성하거나 생성 후 실행해주세요.")

        matching_article = next((a for a in article_store.load_articles(site) if a.get("display_title") == title), None)
        source_link = ""
        if matching_article and matching_article.get("sources"):
            source_link = matching_article["sources"][0].get("link", "")

        prompt = settings.REFINE_NEWS_PROMPT_TEMPLATE.format(
            title=title,
            instruction=instruction if instruction else '팩트 중심 뉴스단신 템플릿 서식 적용',
            content=content,
            tone=settings.TONE,
            link=source_link
        )

        try:
            raw_response = AIGenerator.generate(settings, prompt, provider=provider)
            refined_html = raw_response.strip()
            if refined_html.startswith("```"):
                refined_html = re.sub(r'^```\w*\n?', '', refined_html)
                refined_html = re.sub(r'\n?```$', '', refined_html).strip()
            return {"title": title, "content": refined_html}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))
    else:
        if not content.strip():
            raise HTTPException(status_code=400, detail="수정할 본문 내용이 없습니다. 본문을 작성하거나 생성 후 실행해주세요.")

        prompt = settings.REFINE_BLOG_PROMPT_TEMPLATE.format(
            title=title,
            instruction=instruction if instruction else 'NIH 등 학술 논문 근거 리서치 추가 및 워드프레스 템플릿 구조 적용',
            content=content,
            tone=settings.TONE
        )

        try:
            raw_response = AIGenerator.generate_with_length_retry(settings, prompt, provider=provider)
            refined_html = raw_response.strip()
            if refined_html.startswith("```"):
                refined_html = re.sub(r'^```\w*\n?', '', refined_html)
                refined_html = re.sub(r'\n?```$', '', refined_html).strip()
            return {"title": title, "content": refined_html}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


def _format_news_body(title: str, body: str) -> str:
    """중첩된 news_footer, hr, 블로그 서식을 모두 깨끗이 소독하고 단 1개의 news_footer 카드만 생성."""
    clean = body

    # 1. 기존 본문 내의 모든 외부 뉴스 링크 사전 추출
    links = re.findall(r'<a\s+[^>]*href=["\'](http[^"\']+)["\'][^>]*>(.*?)</a>', clean, re.IGNORECASE)

    # 1.5 각주형 참조/주석 마커(<a href="#references01"><sup>[...참조]</sup></a> 등)는 태그만 벗기면
    #     "[참조]" 같은 괄호 텍스트가 그대로 남아 TL;DR 요약 문장에 섞여 들어가므로 통째로 제거
    clean = re.sub(r'<a\s+href="#(?:references|annotation|re_annotation)\d*"[^>]*>.*?</a>', '', clean, flags=re.IGNORECASE | re.DOTALL)

    # 2. 중첩된 news_footer, hr, news_header, news_container, blog_intro, references, disclaimer 등 싹 삭제
    clean = re.sub(r'<div class="news_footer"[\s\S]*?</div>', '', clean)
    clean = re.sub(r'<div class="news_header">[\s\S]*?</div>', '', clean)
    clean = re.sub(r'<div class="news_container">', '', clean)
    clean = re.sub(r'<div class="news_body"[^>]*>', '', clean)
    clean = re.sub(r'<div class="blog_intro">[\s\S]*?</div>', '', clean)
    clean = re.sub(r'<div class="references">[\s\S]*?</div>', '', clean)
    clean = re.sub(r'<div class="annotation">[\s\S]*?</div>', '', clean)
    clean = re.sub(r'<div class="disclaimer">[\s\S]*?</div>', '', clean)
    clean = re.sub(r'\[su_spoiler[\s\S]*?\[/su_spoiler\]', '', clean)
    clean = re.sub(r'\[su_box[\s\S]*?\[/su_box\]', '', clean)
    clean = re.sub(r'\[su_note[\s\S]*?\[/su_note\]', '', clean)
    clean = re.sub(r'\[su_divider[^\]]*\]', '', clean)
    clean = re.sub(r'<div class="blog_body">', '', clean)
    clean = re.sub(r'</div>', '', clean)
    clean = re.sub(r'<hr\s*/?>', '', clean)
    clean = re.sub(r'⚡ 뉴스 브리핑', '', clean)
    clean = re.sub(r'🔗\s*참고\s*원문\s*기사\s*링크:?', '', clean)

    # 3. 본문 내 남아있는 마크다운 파싱
    clean = re.sub(r'^###\s+(.+)$', r'<h3>\1</h3>', clean, flags=re.MULTILINE)
    clean = re.sub(r'^##\s+(.+)$', r'<h2>\1</h2>', clean, flags=re.MULTILINE)
    clean = re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', clean)

    lines = [line.strip() for line in clean.splitlines() if line.strip()]
    pure_text = "\n\n".join(lines)

    plain_sentences = [s.strip() for s in re.split(r'[\.\?\!]\s+', re.sub(r'<[^>]+>', '', pure_text)) if len(s.strip()) > 15]
    sum1 = plain_sentences[0] if len(plain_sentences) > 0 else title
    sum2 = plain_sentences[1] if len(plain_sentences) > 1 else "해당 뉴스 관련 주요 경과 및 핵심 쟁점 분석"
    sum3 = plain_sentences[2] if len(plain_sentences) > 2 else "업계 및 관련 시장의 향후 대응 방향 주목"

    # 4. 단일화된 하단 원문 링크 카드 생성
    ref_footer_html = ""
    seen_urls = set()
    link_items = []
    for url, text in links:
        if url not in seen_urls and not url.startswith('#'):
            seen_urls.add(url)
            clean_t = re.sub(r'<[^>]+>', '', text).strip() or url
            link_items.append(f'<a href="{url}" target="_blank" rel="noopener noreferrer">{clean_t}</a>')

    if link_items:
        links_str = "<br>".join(link_items)
        ref_footer_html = f'''<hr style="margin: 25px 0 15px 0; border: 0; border-top: 1px dashed #cbd5e1;"><div class="news_footer" style="background: #f8fafc; padding: 12px 15px; border-radius: 6px; border-left: 4px solid #0284c7; margin-top: 15px;"><strong>🔗 참고 원문 기사 링크:</strong><br>{links_str}</div>'''

    news_html = f"""<div class="news_container">
  <div class="news_header">
    <div style="margin-bottom: 12px;">
      <span style="background: #0284c7; color: #fff; padding: 4px 10px; border-radius: 4px; font-weight: bold; font-size: 13px;">
        ⚡ 뉴스 브리핑
      </span>
    </div>

    [su_box title='📰 3초 핵심 요약 (TL;DR)' style="soft" box_color="#0284c7"]
    <ol style="margin-bottom: 0;">
      <li>{sum1}</li>
      <li>{sum2}</li>
      <li>{sum3}</li>
    </ol>
    [/su_box]
  </div>

  <div class="news_body" style="margin-top: 20px;">
{pure_text}
{ref_footer_html}
  </div>
</div>"""
    return news_html


@app.post("/site/{site}/articles/batch-change-type")
def batch_change_content_type(
    site: str,
    article_ids: list[str] = Form(...),
    target_type: str = Form(...),
    page: int = Form(1),
    page_size: int = Form(10),
    q: str = Form(""),
    filter_type: str = Form("all"),
    user: str = Depends(require_login)
):
    if target_type not in ("news", "blog"):
        raise HTTPException(status_code=400, detail="유효하지 않은 콘텐츠 유형입니다.")
    
    articles = article_store.load_articles(site)
    id_set = set(article_ids)
    titles = [(a.get('display_title') or a.get('title') or '') for a in articles if a["id"] in id_set]

    settings = get_settings(site)
    backups_dir = settings.BACKUPS_DIR

    for a in articles:
        if a["id"] in id_set:
            a["content_type"] = target_type
            file_name = a.get("file_name")
            if file_name:
                file_path = os.path.join(backups_dir, file_name)
                if os.path.exists(file_path):
                    try:
                        with open(file_path, "r", encoding="utf-8") as f:
                            content = f.read()
                        if content.startswith("---"):
                            parts = content.split("---", 2)
                            if len(parts) >= 3:
                                fm = parts[1]
                                body = parts[2].strip()
                                fm = re.sub(r'content_type:\s*\".*?\"', f'content_type: "{target_type}"', fm)
                                if target_type == "news":
                                    body = _format_news_body(a.get("display_title", ""), body)
                                with open(file_path, "w", encoding="utf-8") as f:
                                    f.write(f"---{fm}---\n\n{body}")
                    except Exception:
                        pass

    article_store.save_articles(site, articles)
    message = _batch_result_message(site, titles, "유형변경")
    return _redirect_to_articles(site, page, page_size, q, filter_type, merged_url=message)


@app.post("/site/{site}/articles/delete")
@app.post("/site/{site}/articles/batch-delete")
def delete_article_route(
    site: str,
    article_ids: list[str] = Form(...),
    page: int = Form(1),
    page_size: int = Form(10),
    q: str = Form(""),
    filter_type: str = Form("all"),
    user: str = Depends(require_login)
):
    selected = article_store.get_by_ids(site, article_ids)
    titles = [(a.get('display_title') or a.get('title') or '') for a in selected]
    try:
        delete_articles_permanently_with_cleanup(site, article_ids)
        message = _batch_result_message(site, titles, "삭제")
        return _redirect_to_articles(site, page, page_size, q, filter_type, merged_url=message)
    except Exception as e:
        message = _batch_result_message(site, titles, "삭제", fail_count=len(titles), fail_reason=str(e))
        return _redirect_to_articles(site, page, page_size, q, filter_type, error=message)


def _safe_backup_path(site: str, file_name: str) -> str:
    # 경로 조작(../ 등) 방지 — 파일명만 허용
    if "/" in file_name or "\\" in file_name or not file_name.endswith(".md"):
        raise HTTPException(status_code=400, detail="잘못된 파일명입니다.")
    settings = get_settings(site)
    direct_path = os.path.join(settings.BACKUPS_DIR, file_name)
    if os.path.exists(direct_path):
        return direct_path

    # 날짜별 서브폴더(YYYY-MM-DD 등) 내부 재귀 검색
    if os.path.exists(settings.BACKUPS_DIR):
        for root, _, files in os.walk(settings.BACKUPS_DIR):
            if file_name in files:
                return os.path.join(root, file_name)

    raise HTTPException(status_code=404, detail="파일을 찾을 수 없습니다.")


@app.get("/site/{site}/post/{file_name}")
def view_post_file(request: Request, site: str, file_name: str, user: str = Depends(require_login)):
    path = _safe_backup_path(site, file_name)
    with open(path, "r", encoding="utf-8") as f:
        full_content = f.read()

    post_title = ""
    body_content = full_content

    # Frontmatter 정밀 파싱 (개행문자 독립적)
    if full_content.startswith("---"):
        parts = full_content.split("---", 2)
        if len(parts) >= 3:
            fm_text = parts[1]
            body_content = parts[2].strip()
            title_m = re.search(r'^title:\s*["\']?(.*?)["\']?\s*$', fm_text, re.MULTILINE)
            if title_m and title_m.group(1).strip():
                post_title = title_m.group(1).strip().strip('"\'')

    matching_article = next((a for a in article_store.load_articles(site) if a.get("file_name") == file_name), None)

    # 포스트 제목이 없는 경우 matching_article의 display_title / title 확인
    if not post_title and matching_article:
        post_title = matching_article.get("display_title") or matching_article.get("title") or ""

    # 여전히 제목이 없거나 파일명과 같거나 .md 확장자가 포함된 경우 본문에서 제목 추론
    if not post_title or post_title == file_name or post_title.endswith(".md"):
        title_match = re.search(r'^#\s+(.+)$', body_content, re.MULTILINE)
        if title_match:
            post_title = title_match.group(1).strip()
            body_content = body_content.replace(title_match.group(0), '', 1).strip()
        else:
            h_match = re.search(r'<h[12][^>]*>(.*?)</h[12]>', body_content, re.DOTALL | re.IGNORECASE)
            if h_match:
                post_title = re.sub(r'<[^>]+>', '', h_match.group(1)).strip()

    # 최종 폴백
    if not post_title or post_title.endswith(".md"):
        if matching_article:
            post_title = matching_article.get("display_title") or matching_article.get("title") or file_name
        else:
            post_title = file_name

    post_slug = ""
    if matching_article:
        post_slug = matching_article.get("post_slug", "")

    from app.utils.slugify import slugify
    new_slug = slugify(post_title, fallback=f"{site}-{matching_article['id'] if matching_article else 'post'}")
    if not post_slug or post_slug.isdigit() or post_slug.startswith(f"{site}-202") or "newsmd" in post_slug:
        post_slug = new_slug

    if matching_article and post_title and not post_title.endswith(".md"):
        article_store.record_edit(site, file_name, post_title, post_slug)

    # 마크다운 헤더 및 마크다운 링크 파싱 처리
    body_content = re.sub(r'^###\s+(.+)$', r'<h3>\1</h3>', body_content, flags=re.MULTILINE)
    body_content = re.sub(r'^##\s+(.+)$', r'<h2>\1</h2>', body_content, flags=re.MULTILINE)
    body_content = re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', body_content)
    body_content = re.sub(r'\[([^\]]+)\]\(([^\)]+)\)', r'<a href="\2" target="_blank" rel="noopener noreferrer">\1</a>', body_content)

    if not body_content.startswith("<div") and not body_content.startswith("<p") and not body_content.startswith("<h"):
        html_body = markdown.markdown(body_content, extensions=['fenced_code', 'tables'])
    else:
        html_body = body_content

    return render(
        request,
        "post_file.html",
        {
            "site": site,
            "file_name": file_name,
            "post_title": post_title,
            "post_slug": post_slug,
            "html_body": html_body,
            "article": matching_article or {},
            "saved": request.query_params.get("saved") == "1",
            "wp_edit_url": request.query_params.get("wp_edit_url"),
            "wp_edit_url_json": json.dumps(request.query_params.get("wp_edit_url")),
        },
        active_site=site,
        active_tab="articles",
    )


@app.get("/site/{site}/post/{file_name}/raw")
def get_post_file_raw(site: str, file_name: str, user: str = Depends(require_login)):
    """목록 화면에서 토글로 미리보기할 때 쓰는 원문 텍스트 응답."""
    path = _safe_backup_path(site, file_name)
    with open(path, "r", encoding="utf-8") as f:
        content = f.read()
    return PlainTextResponse(content)


@app.post("/site/{site}/post/{file_name}")
def save_post_file(
    site: str,
    file_name: str,
    title: str = Form(""),
    content: str = Form(...),
    slug: str = Form(None),
    action: str = Form("save"),
    save_target: str = Form("wp"),
    user: str = Depends(require_login)
):
    settings = get_settings(site)
    articles = article_store.load_articles(site)
    matching_article = next((a for a in articles if a.get("file_name") == file_name), None)
    
    rec_id = matching_article.get("id") if matching_article else hashlib.sha1(file_name.encode("utf-8")).hexdigest()[:12]
    content_type = matching_article.get("content_type", "blog") if matching_article else "blog"
    save_title = title.strip() if title.strip() else "제목 없음"
    now_iso = datetime.now().isoformat()
    
    from app.services.publish_service import get_wp_post_id
    from app.services.wp_publisher import WPPublisher
    from app.utils.slugify import slugify

    post_status = "publish" if action == "publish" or save_target == "wp_publish" else "draft"
    target_slug = slug if slug else slugify(save_title, fallback=f"{site}-{rec_id}")
    
    post_id = get_wp_post_id(settings, matching_article) if matching_article else None
    post_url = matching_article.get("post_url") if matching_article else None
    post_slug = matching_article.get("post_slug") if matching_article else None
    category_name = "news" if content_type == "news" else None

    # 로컬 전용 저장이 아닌 경우에만 워드프레스 통신 수행
    if save_target != "local_only":
        if post_id and settings.WP_URL:
            # 이미 워드프레스에 올라간 포스트인 경우 -> 내용 및 상태 업데이트
            WPPublisher.update_post(settings, post_id, save_title, content.strip(), post_status=post_status, slug=target_slug)
            post_slug = target_slug
        else:
            # 아직 워드프레스에 없는 포스트인 경우 -> 클릭 시점에 워드프레스 임시글(draft) 또는 공개글(publish)로 생성
            res_url, res_slug = WPPublisher.upload_draft(settings, save_title, content.strip(), category_name=category_name, post_status=post_status, slug=target_slug)
            if res_url:
                post_url = res_url
                post_slug = res_slug
                # 방금 생성된 포스트의 ID를 URL에서 추출하여 post_id 변수에 할당 (리다이렉트용)
                mock_record = {"post_url": post_url}
                post_id = get_wp_post_id(settings, mock_record)

    publish_status = (post_status == "publish" and save_target != "local_only")

    # 2. 로컬 마크다운 파일 헤더(Frontmatter) 및 이력 업데이트
    edit_history = []
    if matching_article:
        edit_history = matching_article.get("edit_history", [])
    edit_history.append({"at": now_iso, "action": "editor_publish" if publish_status else "editor_save_draft"})

    frontmatter = (
        f"---\n"
        f"id: \"{rec_id}\"\n"
        f"title: \"{save_title}\"\n"
        f"content_type: \"{content_type}\"\n"
        f"draft: {str(not publish_status).lower()}\n"
        f"date: \"{now_iso}\"\n"
        f"edit_history: {json.dumps(edit_history)}\n"
        f"---\n\n"
    )

    path = _safe_backup_path(site, file_name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(frontmatter + content.strip())

    # 3. DB (articles_unageing.json) 상태 갱신 (action_type을 unassigned -> blog/news/draft로 갱신)
    if matching_article:
        current_action = matching_article.get("action_type") or "unassigned"
        if publish_status:
            current_action = "blog" if content_type == "blog" else "news"
        elif save_target == "wp_draft":
            current_action = "draft_blog" if content_type == "blog" else "draft_news"
        elif save_target == "local_only" and current_action == "unassigned":
            current_action = "unassigned"

        sources_list = matching_article.get("sources", [matching_article])
        article_store.mark_merged(
            site, [s["id"] for s in sources_list if "id" in s],
            post_url=post_url, file_name=file_name, publish_status=publish_status,
            display_title=save_title, post_slug=post_slug, sources_list=sources_list,
            action_type=current_action
        )
        article_store.record_edit(site, file_name, save_title, post_slug, publish_status, action_type=current_action)

    redirect_url = f"/site/{site}/post/{file_name}?saved=1"
    if save_target in ("wp_draft", "wp_publish") and post_id and settings.WP_URL:
        # 현재 편집 화면은 그대로 두고, 워드프레스 에디터는 새 탭에서 열도록 URL을 실어서 돌려보냄
        wp_edit_url = f"{settings.WP_URL.rstrip('/')}/wp-admin/post.php?post={post_id}&action=edit"
        redirect_url += f"&wp_edit_url={urllib.parse.quote(wp_edit_url, safe='')}"

    return RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)
