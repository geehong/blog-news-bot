---
name: article-research-updater
description: "blog-news-bot의 기존 글(ID/제목/파일명)을 실제 웹 리서치로 찾은 최신 자료로 보완하고, 로컬 마크다운/JSON에 반영한 뒤 변경 전후를 비교 요약하는 스킬"
---

# Article Research & Auto-Updater Skill

이 스킬은 `/home/geehong/blog-news-bot`의 특정 아티클(ID, 제목, 또는 파일명)을 실제 웹 검색으로 확인한 최신 자료로 보완할 때 사용합니다. "최신 연구에 따르면" 같은 AI가 지어낸 표현을 실제로 존재하는 논문/통계로 교체하는 것이 핵심 목적입니다.

## 실행 절차

1. **대상 아티클 식별**
   - `app/services/article_store.load_articles(site)`로 `data/articles_{site}.json`을 읽어 id/display_title/file_name으로 대상 검색 (site는 `unageing` 또는 `vibecoding`).
   - 본문은 JSON에 들어있지 않고, 레코드의 `file_name` 필드가 가리키는 마크다운 파일에 있음. 실제 경로는 날짜 하위 폴더를 포함하므로 직접 조합해야 함:
     ```python
     date_folder = f"{fn[0:4]}-{fn[4:6]}-{fn[6:8]}"
     path = os.path.join(settings.BACKUPS_DIR, date_folder, fn)
     ```
   - 파일 앞부분에 `---` frontmatter(id/title/content_type/draft/date/edit_history)가 있으면 파싱해서 본문(HTML)과 분리.

2. **기존 본문에서 검증이 필요한 주장 찾기**
   - "2026년 최신 연구에 따르면", "최근 연구들에 따르면" 처럼 근거 없이 최신성을 주장하는 문장을 표시.
   - 하단 `<div class="references">` 목록에 있는 기존 인용이 실존 문헌인지도 함께 확인 (제목/저자/연도로 판단).

3. **WebSearch로 실제 자료 찾기**
   - `WebSearch` 도구로 주제 관련 최신(가능하면 올해~작년) 임상/과학 연구를 검색. 필요하면 `WebFetch`로 PubMed/저널 페이지에서 정확한 저자·연도·저널명·DOI를 확인.
   - 검색으로 못 찾은 구체적 수치·연구는 절대 지어내지 말 것 — 못 찾으면 해당 문장을 일반적인 설명으로 순화하거나 기존의 검증 가능한 인용으로 대체.

4. **기존 서식을 지키며 본문 보완**
   - `div.blog_intro` / `div.blog_body` / `div.references` / `div.annotation` / `div.disclaimer` 구조와 `[su_spoiler]`, `[su_box]`, `[su_note]` 숏코드는 그대로 유지.
   - 참조 링크 규칙 (이 프로젝트에서 이미 확정된 규칙, `sites/default.yaml`의 `common_seo_rules_blog` 6번 참고):
     - 번호는 실제 인용 지점마다 순차 증가(`#references01`, `02`, `03`...). 같은 번호를 여러 군데 재사용하지 말 것.
     - 참조 태그는 소제목 바로 뒤나 문장 시작 전이 아니라, 그 주장을 뒷받침하는 문장이 끝나는 지점에 붙일 것.
     - 참조(references)와 주석(annotation) 태그를 같은 자리에 나란히 두 개 붙이지 말 것 — 주석은 전문 용어 설명용으로 별도 위치에 최대 1개만.
   - 하단 참조문헌 목록의 `id="referencesXX"`와 본문의 `href="#referencesXX"` 번호가 1:1로 정확히 일치해야 함. 새로 추가한 실제 논문은 목록 맨 뒤에 이어서 추가.

5. **로컬 파일 저장**
   - 마크다운 파일: frontmatter가 있었으면 유지하며 본문만 교체(직접 덮어쓰기). `date`/`edit_history`를 갱신할 경우 기존 `edit_history` 배열에 `{"at": now, "action": "research_grounded_rewrite"}` 항목을 append.
   - JSON 레코드: `article_store._locked(site)` 안에서 `load_articles` → 대상 레코드의 `updated_at`, 필요시 `display_title`, `edit_history` 갱신 → `save_articles`로 저장 (동시성 문제를 피하려면 반드시 `_locked` 컨텍스트 안에서 읽고 쓸 것 — 락 없이 별도 스크립트로 나눠 하면 6분 주기 크론과 경합해서 유실될 수 있음).
   - 대상 레코드에 `post_url`이 있으면(이미 워드프레스에 임시글/발행글로 올라간 경우) `WPPublisher.update_post(settings, post_id, title, content)`로도 반영. `post_id`는 `publish_service.get_wp_post_id(settings, record)`로 구함.

6. **글자수 확인**
   - `app.utils.text.count_body_chars()`로 순수 텍스트 글자수 확인. 블로그형은 4500자 이상 권장(목록 화면 배지와 동일 기준).

7. **변경 사항 요약**
   - 무엇을 바꿨는지(어떤 문장이 어떤 실제 논문 인용으로 바뀌었는지), 새로 추가된 참조문헌, 글자수 변화를 사용자에게 표/목록으로 정리해서 보고.
   - 검증 가능한 자료를 못 찾은 부분이 있다면 숨기지 말고 그대로 보고할 것.
