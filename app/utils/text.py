import re


def count_body_chars(content: str) -> int:
    """frontmatter/HTML태그/마크다운링크를 제거한 순수 본문 글자수.
    목록 화면의 글자수 배지(_get_article_char_count)와 AI 생성 후 분량 검증이
    동일한 기준으로 세도록 공용 함수로 둠."""
    if content.startswith('---'):
        parts = content.split('---', 2)
        if len(parts) >= 3:
            content = parts[2]
    clean_text = re.sub(r'<[^>]+>', '', content)
    clean_text = re.sub(r'\[.*?\]\(.*?\)', '', clean_text)
    clean_text = re.sub(r'\s+', '', clean_text)
    return len(clean_text)
