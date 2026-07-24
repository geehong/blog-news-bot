import re


def slugify(text: str, fallback: str) -> str:
    """한글 및 영문 텍스트를 워드프레스에 보낼 URL slug로 변환."""
    s = re.sub(r'[^a-zA-Z0-9가-힣\s-]', '', text).strip().lower()
    s = re.sub(r'[\s_-]+', '-', s).strip('-')
    return s[:80] if s else fallback
