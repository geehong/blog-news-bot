import os
import json
import re
import hashlib
import fcntl
from datetime import datetime
from typing import List, Dict, Optional
from contextlib import contextmanager

_FRONTMATTER_TITLE_RE = re.compile(r'^title:\s*"(.*)"\s*$', re.MULTILINE)


def read_post_title(backups_dir: str, file_name: Optional[str]) -> Optional[str]:
    """로컬 백업(.md) 파일의 frontmatter title을 읽어옵니다. 파일이 없거나 title이 없으면 None."""
    if not file_name:
        return None
    path = os.path.join(backups_dir, file_name)
    try:
        with open(path, 'r', encoding='utf-8') as f:
            head = f.read(2000)
    except FileNotFoundError:
        return None
    match = _FRONTMATTER_TITLE_RE.search(head)
    return match.group(1) if match else None


def _store_path(site: str) -> str:
    from app.core.config import DATA_DIR
    return os.path.join(DATA_DIR, f"articles_{site}.json")


def _lock_path(site: str) -> str:
    from app.core.config import DATA_DIR
    return os.path.join(DATA_DIR, f".articles_{site}.lock")


def _article_id(link: str) -> str:
    return hashlib.sha1(link.encode('utf-8')).hexdigest()[:12]


def _processed_urls_path(site: str) -> str:
    from app.core.config import DATA_DIR
    return os.path.join(DATA_DIR, f"processed_urls_{site}.json")


def _processed_urls_lock_path(site: str) -> str:
    from app.core.config import DATA_DIR
    return os.path.join(DATA_DIR, f".processed_urls_{site}.lock")


@contextmanager
def _processed_urls_locked(site: str):
    lock_path = _processed_urls_lock_path(site)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def load_processed_urls(site: str) -> Dict[str, Dict]:
    """수집된 원본 링크를 약 한 달간 보관하는 장기 레지스트리. articles_<site>.json과 달리
    한 번 머지되면 지워지지 않아서, 라이브 목록 상태가 어떻든 상관없이 '이 링크를 이전에
    수집/머지한 적이 있는가'를 항상 확인할 수 있음 (겹침 실행으로 같은 원문이 재수집/재머지
    되는 것을 막는 두 번째 방어선)."""
    path = _processed_urls_path(site)
    if not os.path.exists(path):
        return {}
    with open(path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if isinstance(data, list):
        return {}  # 예전 버전(단순 링크 배열) 포맷 — 새 구조로 자연스럽게 교체됨
    return data


def save_processed_urls(site: str, data: Dict[str, Dict]) -> None:
    with open(_processed_urls_path(site), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def is_already_merged_link(site: str, link: str) -> bool:
    """원본 링크가 이미 '실제 공개 발행(publish_status=True)' 완료됐거나, 이미 다른 머지에
    소모(action_type='merged')된 상태인지 확인합니다. 후자를 빼먹으면 (--merge-pending 등에서)
    같은 원문이 계속 재사용되어 중복 글이 끝없이 생성되는 문제가 있었음."""
    articles = load_articles(site)
    for a in articles:
        if a.get('status') == 'deleted':
            continue
        if a.get('publish_status') is True or a.get('action_type') == 'merged':
            if a.get('link') == link:
                return True
            for s in a.get('sources', []):
                if s.get('link') == link:
                    return True
    return False


def mark_links_merged(site: str, links: List[str]) -> None:
    with _processed_urls_locked(site):
        data = load_processed_urls(site)
        now = datetime.now().isoformat()
        for link in links:
            aid = _article_id(link)
            entry = data.setdefault(aid, {'link': link, 'collected_at': now})
            entry['merged'] = True
            entry['merged_at'] = now
        save_processed_urls(site, data)


def unmark_links_merged(site: str, links: List[str]) -> None:
    """주어진 원본 링크들의 중복 처리(merged) 플래그를 해제하여 다시 수집/발행 가능하게 만듭니다."""
    if not links:
        return
    with _processed_urls_locked(site):
        data = load_processed_urls(site)
        for link in links:
            aid = _article_id(link)
            if aid in data:
                data.pop(aid, None)
        save_processed_urls(site, data)


def prune_processed_urls(site: str, days: int = 30) -> int:
    """collected_at 기준 days일보다 오래된 항목을 정리. 정리된 건수를 반환."""
    from datetime import timedelta
    with _processed_urls_locked(site):
        data = load_processed_urls(site)
        cutoff = (datetime.now() - timedelta(days=days)).isoformat()
        kept = {k: v for k, v in data.items() if v.get('collected_at', '') >= cutoff}
        removed = len(data) - len(kept)
        if removed:
            save_processed_urls(site, kept)
        return removed


@contextmanager
def _locked(site: str):
    """같은 사이트의 articles_<site>.json에 대한 읽기-수정-쓰기 구간을 프로세스 간에
    직렬화합니다. cron과 관리서버가 동시에 write하면 나중에 저장한 쪽이 먼저 저장한 변경을
    통째로 덮어써 상태가 유실되는 문제(예: 머지 완료 표시가 사라짐)를 막기 위함."""
    lock_path = _lock_path(site)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def load_articles(site: str) -> List[Dict]:
    path = _store_path(site)
    if not os.path.exists(path):
        return []
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def save_articles(site: str, articles: List[Dict]) -> None:
    with open(_store_path(site), 'w', encoding='utf-8') as f:
        json.dump(articles, f, ensure_ascii=False, indent=2)


def add_new_articles(site: str, items: List[Dict[str, str]]) -> List[Dict]:
    """RSS에서 수집한 항목 중 아직 저장 안 된 것만 status='collected'로 추가. 새로 추가된 항목 리스트 반환.

    현재 목록(articles_<site>.json)에 있는지뿐 아니라, 장기 보관 레지스트리(processed_urls_<site>.json)에도
    없는지 함께 확인함 — 이미 머지까지 끝난 뒤 목록에서 정리된 링크가 겹침 실행 등으로 다시
    수집되는 것까지 막기 위함."""
    with _locked(site):
        articles = load_articles(site)
        existing_ids = {a['id'] for a in articles}
        processed = load_processed_urls(site)

        added = []
        now = datetime.now().isoformat()
        for item in items:
            aid = _article_id(item['link'])
            if aid in existing_ids or aid in processed:
                continue
            article = {
                'id': aid,
                'title': item['title'],
                'link': item['link'],
                'pubDate': item.get('pubDate', ''),
                'collected_at': now,
                'status': 'collected',
                'post_url': None,
                'post_slug': None,
                'content_type': None,
                'display_title': None,
                'edit_history': [],
                'updated_at': now,
            }
            articles.append(article)
            existing_ids.add(aid)
            processed[aid] = {'link': item['link'], 'collected_at': now, 'merged': False}
            added.append(article)

        if added:
            save_articles(site, articles)
            with _processed_urls_locked(site):
                save_processed_urls(site, processed)
        return added


def get_by_ids(site: str, ids: List[str]) -> List[Dict]:
    articles = load_articles(site)
    id_set = set(ids)
    return [a for a in articles if a['id'] in id_set]


def get_pending(site: str) -> List[Dict]:
    """머지 대상 후보를 찾습니다. status가 'collected'라도 이미 머지에 소모되어
    action_type='merged'로 표시된 원문(keep_sources_visible로 목록엔 남아있지만 재사용되면 안 됨)은
    제외합니다 — 안 그러면 크론의 --merge-pending이 같은 원문을 계속 다시 집어서 중복 글을 만듭니다."""
    return [
        a for a in load_articles(site)
        if a['status'] == 'collected' and a.get('action_type', 'unassigned') == 'unassigned'
    ]


def set_content_types(site: str, id_to_type: Dict[str, Optional[str]]) -> None:
    """AI가 분류한 콘텐츠 유형('news' 또는 'post')을 기사에 기록합니다."""
    with _locked(site):
        articles = load_articles(site)
        for a in articles:
            if a['id'] in id_to_type:
                a['content_type'] = id_to_type[a['id']]
        save_articles(site, articles)


def mark_merged(
    site: str,
    ids: List[str],
    post_url: Optional[str] = None,
    file_name: Optional[str] = None,
    action_type: str = 'unassigned',
    publish_status: Optional[bool] = None,
    display_title: Optional[str] = None,
    post_slug: Optional[str] = None,
    status: str = 'AiGeneration',
    sources_list: Optional[List[Dict]] = None,
    keep_sources_visible: bool = False,
    content_type: Optional[str] = None,
) -> None:
    """선택된 원문(ids)을 AI가 가공한 결과물 레코드 1개로 묶어 저장합니다.

    publish_status: 워드프레스에 실제로 공개 발행됐는지 여부 (True/False 둘뿐 — draft/trash/미확인은 모두 False).
    display_title: AI가 만든 실제 발행 제목 — 목록 렌더링 시 매번 .md 파일을 다시 열어 파싱하지 않도록 캐싱.
    post_slug: 워드프레스 REST 응답의 영문 slug (숫자 ID 대신 사람이 읽을 수 있는 식별자).
    status: 'AiGeneration'(수집 원문을 AI로 가공) 또는 'written'(글작성 페이지에서 직접 작성).
    keep_sources_visible: True면(=여러 원문을 합치는 '머지') 사용된 원문들을 목록에서 지우지 않고
        그대로 남겨둔 채 action_type만 'merged'로 갱신합니다 (나중에 어떤 원문이 어떤 글에 쓰였는지
        목록에서 계속 확인 가능). False면(개별 블로그/뉴스 생성 등 1건→1건 변환) 기존처럼 원문을
        제거하고 결과물 레코드로 대체합니다.

    결과물 레코드는 file_name(없으면 ids) 기준 group_id로 upsert합니다 — 같은 글을 에디터에서
    재저장할 때마다 새 레코드가 계속 append되어 동일 id가 중복되는 문제를 막기 위함.

    content_type은 원문(sources) 안에 묻혀있지 않고 이 레코드 자체의 컬럼으로 저장함 — 목록의
    News/Blog 필터와 뱃지가 어떤 버튼으로 처리했는지(action_type)가 아니라 실제 만들어진 글의
    성격(뉴스 단신 vs 블로그)만 보면 되도록. action_type→content_type 매핑: news→news,
    blog/merge→blog (merge도 심화 블로그 템플릿으로 만들어지므로 블로그 성격)."""
    with _locked(site):
        articles = load_articles(site)
        id_set = set(ids)
        if sources_list is not None:
            sources = sources_list
        else:
            sources = [a for a in articles if a['id'] in id_set]
        now = datetime.now().isoformat()

        if keep_sources_visible:
            remaining = []
            for a in articles:
                if a['id'] in id_set:
                    a['action_type'] = 'merged'
                    a['updated_at'] = now
                    a.setdefault('edit_history', []).append({'at': now, 'action': 'merged'})
                remaining.append(a)
        else:
            remaining = [a for a in articles if a['id'] not in id_set]

        group_id = hashlib.sha1((file_name or '|'.join(sorted(ids))).encode('utf-8')).hexdigest()[:12]
        collected_at = max((s['collected_at'] for s in sources), default=now)
        # content_type을 호출자가 명시적으로 넘기면 그대로 사용 (예: merge_and_publish가 실제로
        # 어떤 템플릿(news/blog)으로 AI 생성했는지 이미 알고 있으므로 재추측하지 않고 그 값을 그대로 씀
        # — 별도로 재계산하면 비율 동점(예: news 1 vs post 1) 케이스에서 실제 생성에 쓰인 템플릿과
        # 라벨이 어긋나는 문제가 있었음). 안 넘기면 기존처럼 action_type/원문 비율로 추론.
        if content_type is None:
            if action_type in ('news', 'draft_news'):
                content_type = 'news'
            elif action_type in ('blog', 'draft_blog'):
                content_type = 'blog'
            else:
                news_count = sum(1 for s in sources if s.get('content_type') == 'news')
                post_count = sum(1 for s in sources if s.get('content_type') in ('post', 'blog'))
                content_type = 'news' if news_count >= post_count else 'blog'

        result_record = {
            'id': group_id,
            'display_title': display_title,
            'status': status,
            'post_url': post_url,
            'post_slug': post_slug,
            'file_name': file_name,
            'action_type': action_type,
            'content_type': content_type,
            'publish_status': bool(publish_status),
            'sources': sources,
            'collected_at': collected_at,
            'processed_at': now,
            'updated_at': now,
        }

        existing_idx = next((i for i, a in enumerate(remaining) if a['id'] == group_id), None)
        if existing_idx is not None:
            remaining[existing_idx] = result_record
        else:
            remaining.append(result_record)

        save_articles(site, remaining)


def get_by_id(site: str, article_id: str) -> Optional[Dict]:
    return next((a for a in load_articles(site) if a['id'] == article_id), None)


def reset_to_pending(site: str, article_id: str) -> None:
    """발행 결과(워드프레스 글/로컬 파일)를 삭제한 뒤, 그 안에 있던 원문들을 각각 개별
    대기중(collected) 레코드로 되돌립니다. 머지로 소모되어 이미 목록에 별도 행으로 남아있던
    원문(action_type='merged')은 그 행을 그대로 되돌리고, 1건→1건 처리라 목록에서 사라졌던
    원문은 새 행으로 다시 풀어놓습니다 (중복 행 생성 방지)."""
    with _locked(site):
        articles = load_articles(site)
        target = next((a for a in articles if a['id'] == article_id), None)
        if not target:
            return
        now = datetime.now().isoformat()

        # 대상 발행 완료 글의 status를 'deleted'로 표시하여 보관
        target['status'] = 'deleted'
        target['updated_at'] = now

        # 중복 방지 플래그 해제
        links_to_unmark = [s['link'] for s in target.get('sources', []) if s.get('link')]
        unmark_links_merged(site, links_to_unmark)

        existing_by_id = {a['id']: a for a in articles}
        for s in target.get('sources', []):
            existing = existing_by_id.get(s['id'])
            if existing is not None and existing is not target:
                # 머지로 소모되어 이미 목록에 남아있던 원문 행 — 그 행을 대기중으로 되돌림
                existing['status'] = 'collected'
                existing['action_type'] = 'unassigned'
                existing['post_url'] = None
                existing['post_slug'] = None
                existing['file_name'] = None
                existing['display_title'] = None
                existing['publish_status'] = False
                existing.pop('processed_at', None)
                existing['updated_at'] = now
            else:
                # 1건→1건 처리라 목록에서 사라졌던 원문 — 새 행으로 다시 풀어놓음
                s = dict(s)
                s['status'] = 'collected'
                s['post_url'] = None
                s['post_slug'] = None
                s['file_name'] = None
                s['display_title'] = None
                s['publish_status'] = False
                s['action_type'] = 'unassigned'
                s.pop('processed_at', None)
                s['updated_at'] = now
                articles.append(s)
        save_articles(site, articles)


def delete_articles_permanently(site: str, article_ids: List[str]) -> int:
    """선택한 기사들을 목록(JSON)에서 영구히 삭제하거나 status='deleted'로 변경합니다."""
    with _locked(site):
        articles = load_articles(site)
        id_set = set(article_ids)
        now = datetime.now().isoformat()
        remaining = []
        deleted_count = 0
        for a in articles:
            if a['id'] in id_set:
                deleted_count += 1
                
                # 중복 방지 플래그 해제
                links_to_unmark = []
                if a.get('link'):
                    links_to_unmark.append(a['link'])
                for s in a.get('sources', []):
                    if s.get('link'):
                        links_to_unmark.append(s['link'])
                unmark_links_merged(site, links_to_unmark)
                
                if a.get('status') == 'AiGeneration':
                    # status가 'AiGeneration'인 글은 삭제하지 않고 status만 'deleted'로 변경
                    a['status'] = 'deleted'
                    a['updated_at'] = now
                    remaining.append(a)
            else:
                remaining.append(a)
        save_articles(site, remaining)
        return deleted_count


def discard_pending(site: str) -> int:
    """대기 중인 글을 전부 발행 없이 'skipped' 처리 (백로그 초기화용). 처리된 건수를 반환."""
    with _locked(site):
        articles = load_articles(site)
        count = 0
        now = datetime.now().isoformat()
        for a in articles:
            if a['status'] == 'collected':
                a['status'] = 'skipped'
                a['processed_at'] = now
                a['updated_at'] = now
                count += 1
        save_articles(site, articles)
        return count


def record_edit(site: str, file_name: str, new_display_title: str, new_slug: Optional[str] = None, publish_status: Optional[bool] = None, action_type: Optional[str] = None) -> None:
    """타이니에디터로 발행된 글의 제목/본문/액션타입을 직접 수정했을 때, 같은 file_name을 공유하는
    모든 원문 레코드의 display_title을 갱신하고 수정 이력을 남깁니다."""
    with _locked(site):
        articles = load_articles(site)
        now = datetime.now().isoformat()
        for a in articles:
            if a.get('file_name') == file_name:
                a['display_title'] = new_display_title
                if new_slug is not None:
                    a['post_slug'] = new_slug
                if publish_status is not None:
                    a['publish_status'] = publish_status
                if action_type is not None:
                    a['action_type'] = action_type
                a['updated_at'] = now
                a.setdefault('edit_history', []).append({'at': now, 'action': action_type or 'editor_update'})
        save_articles(site, articles)


def group_for_display(articles: List[Dict]) -> List[Dict]:
    """머지/블로그/뉴스로 처리된 레코드는 저장 시점에 이미 원문들을 'sources'로 품은
    파일 단위 1건으로 묶여 있으므로 추가로 묶을 필요가 없다. 아직 처리 전이라 'sources'가
    없는 대기중 레코드만 템플릿이 항상 참조할 수 있도록 자기 자신 하나짜리 목록을 채워준다."""
    return [a if 'sources' in a else {**a, 'sources': [a]} for a in articles]


_SORT_KEYS = {
    'date': lambda a: a.get('updated_at') or a.get('collected_at') or '',
    'title': lambda a: (a.get('display_title') or a.get('title') or '').lower(),
}


def paginate(
    articles: List[Dict],
    page: int = 1,
    page_size: int = 10,
    q: str = "",
    filter_type: str = "all",
    sort_by: str = "date",
    sort_dir: str = "desc",
) -> Dict:
    key_fn = _SORT_KEYS.get(sort_by, _SORT_KEYS['date'])
    ordered = sorted(articles, key=key_fn, reverse=(sort_dir != 'asc'))

    def _not_deleted(a: Dict) -> bool:
        return a.get('status') != 'deleted'

    def _unactioned(a: Dict) -> bool:
        # action_type이 'unassigned'인 것 = 관리툴에서 아직 아무 액션(머지/블로깅/단신발행/임시저장)도
        # 취하지 않은 상태. 머지는 됐지만 WP 액션을 아직 안 정한 초안도 여기 포함됨(의도된 동작).
        return a.get('action_type', 'unassigned') == 'unassigned'

    if filter_type == "all" or not filter_type:
        ordered = [a for a in ordered if _not_deleted(a) and _unactioned(a)]
    elif filter_type == "news":
        ordered = [a for a in ordered if _not_deleted(a) and _unactioned(a) and a.get('content_type') == 'news']
    elif filter_type == "blog":
        ordered = [a for a in ordered if _not_deleted(a) and _unactioned(a) and a.get('content_type') in ('post', 'blog')]
    elif filter_type in ("publishing", "published"):
        # Publishing: 워드프레스에 실제로 공개 발행된 글만 (삭제/취소된 건 제외)
        ordered = [a for a in ordered if _not_deleted(a) and a.get('publish_status') is True]
    elif filter_type == "actioned":
        # Actioned: 머지에 사용됐거나(merged), 임시저장/발행 등 관리툴에서 뭔가 액션을 취한 것
        ordered = [a for a in ordered if _not_deleted(a) and not _unactioned(a)]
    elif filter_type == "everything":
        # Everything: deleted 포함 전체 목록, 필터 없음
        pass

    if q and q.strip():
        query = q.strip().lower()
        filtered = []
        for a in ordered:
            title_match = query in a.get('title', '').lower() or query in a.get('display_title', '').lower()
            source_match = any(query in s.get('title', '').lower() for s in a.get('sources', []))
            if title_match or source_match:
                filtered.append(a)
        ordered = filtered

    total = len(ordered)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    start = (page - 1) * page_size
    end = min(start + page_size, total)
    start_idx = start + 1 if total > 0 else 0

    return {
        'items': ordered[start:start + page_size],
        'page': page,
        'page_size': page_size,
        'total_pages': total_pages,
        'total': total,
        'start_idx': start_idx,
        'end_idx': end,
        'q': q,
        'filter_type': filter_type,
        'sort_by': sort_by,
        'sort_dir': sort_dir,
    }
