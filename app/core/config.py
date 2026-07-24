import os
import argparse
import yaml
from typing import Optional
from dotenv import dotenv_values

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SITES_DIR = os.path.join(BASE_DIR, 'sites')
DATA_DIR = os.path.join(BASE_DIR, 'data')
ENV_PATH = os.path.join(BASE_DIR, '.env')

DEFAULT_PROMPT_TEMPLATE = ""


def _detect_site() -> str:
    """--site 인자를 미리 파싱 (main.py의 argparse보다 먼저 site를 알아야 설정을 로드할 수 있음)"""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--site', default=os.environ.get('SITE', 'vibecoding'))
    args, _ = parser.parse_known_args()
    return args.site


def list_sites() -> list:
    if not os.path.isdir(SITES_DIR):
        return []
    return sorted(
        f[:-len('.yaml')] for f in os.listdir(SITES_DIR) if f.endswith('.yaml') and f != "default.yaml" and f != "seo_prompt.yaml"
    )


def load_site_config(site: str) -> dict:
    config_path = os.path.join(SITES_DIR, f"{site}.yaml")
    if not os.path.exists(config_path):
        raise FileNotFoundError(f"사이트 설정 파일을 찾을 수 없습니다: {config_path}")
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def save_site_config(site: str, config: dict) -> None:
    config_path = os.path.join(SITES_DIR, f"{site}.yaml")
    with open(config_path, 'w', encoding='utf-8') as f:
        yaml.dump(config, f, allow_unicode=True, sort_keys=False)


class Settings:
    def __init__(self, site: str):
        self.SITE = site
        env = dotenv_values(ENV_PATH)
        prefix = site.upper()

        # 비밀값(API 키, 워드프레스 자격증명)은 .env에서만 로드 — sites/*.yaml에는 두지 않음
        self.GOOGLE_API_KEY: str = env.get(f"{prefix}_GOOGLE_API_KEY", "")
        self.WP_URL: str = env.get(f"{prefix}_WP_URL", "")
        self.WP_USERNAME: str = env.get(f"{prefix}_WP_USERNAME", "")
        self.WP_APP_PASSWORD: str = env.get(f"{prefix}_WP_APP_PASSWORD", "")

        self.ADMIN_USERNAME: str = env.get("ADMIN_USERNAME", "admin")
        self.ADMIN_PASSWORD: str = env.get("ADMIN_PASSWORD", "")

        # Groq(Llama) — 사이트별 키가 아니라 계정 전체 공용 키 (테스트용: 에디터 화면 AI 교정에서만 사용)
        self.GROQ_API_KEY: str = env.get("GROQ_API_KEY", "")

        # Load default.yaml
        default_config = {}
        default_config_path = os.path.join(SITES_DIR, "default.yaml")
        if os.path.exists(default_config_path):
            with open(default_config_path, 'r', encoding='utf-8') as f:
                default_config = yaml.safe_load(f) or {}
                
        self.COMMON_SEO_RULES_BLOG = default_config.get("common_seo_rules_blog", "")
        self.COMMON_SEO_RULES_NEWS = default_config.get("common_seo_rules_news", "")

        site_config = load_site_config(site)
        self.KEYWORDS: list = site_config.get("keywords", [])
        self.NEWS_ITEMS_PER_KEYWORD: int = site_config.get("news_items_per_keyword", 5)
        # 기본 수집 로케일 (keywords 검색에 공통 적용). 한국 뉴스를 빼려면 en-US/US로 설정.
        self.LOCALE_HL: str = site_config.get("locale_hl", "ko")
        self.LOCALE_GL: str = site_config.get("locale_gl", "KR")
        self.LOCALE_CEID: str = site_config.get("locale_ceid", "KR:ko")
        # 국가/언어 로케일이 다른 추가 소스 (예: site:health.com 같은 해외 사이트 한정 검색)
        # 각 항목: {"query": "...", "hl": "en-US", "gl": "US", "ceid": "US:en"}
        self.SITE_QUERIES: list = site_config.get("site_queries", [])
        self.TONE: str = site_config.get("tone", "전문적이고 친절한 IT/테크 블로거")
        # 2차 가공(머지)에 쓸 텍스트 모델 폴백 체인 (앞에서부터 순서대로 시도, 실패 시 다음 모델로 전환)
        self.MODELS: list = site_config.get("models") or [site_config.get("model", "gemini-2.5-flash")]
        self.SCHEDULE_INTERVAL_MINUTES: int = site_config.get("schedule_interval_minutes", 60)
        # 명시적으로 지정 안 하면 None — merge_service.py가 news/blog 비율로 자동 판별하도록 함
        self.FIRST_STAGE_FORMAT: Optional[str] = site_config.get("first_stage_format")
        self.GROQ_MODEL: str = site_config.get("groq_model", "llama-3.3-70b-versatile")
        
        def get_template(key: str, default_seo_rules: str) -> str:
            tpl = site_config.get(key) or default_config.get(key, "")
            return tpl.replace("{seo_rules}", default_seo_rules)

        self.PROMPT_TEMPLATE: str = get_template("prompt_template", self.COMMON_SEO_RULES_BLOG)
        if not self.PROMPT_TEMPLATE:
            self.PROMPT_TEMPLATE = get_template("blog_prompt_template", self.COMMON_SEO_RULES_BLOG)
            
        self.SINGLE_BLOG_PROMPT_TEMPLATE: str = get_template("single_blog_prompt_template", self.COMMON_SEO_RULES_BLOG)
        self.NEWS_PROMPT_TEMPLATE: str = get_template("news_prompt_template", self.COMMON_SEO_RULES_NEWS)
        self.REFINE_BLOG_PROMPT_TEMPLATE: str = get_template("refine_blog_prompt_template", self.COMMON_SEO_RULES_BLOG)
        self.REFINE_NEWS_PROMPT_TEMPLATE: str = get_template("refine_news_prompt_template", self.COMMON_SEO_RULES_NEWS)
        
        self.BATCH_CLASSIFY_PROMPT_TEMPLATE: str = default_config.get("batch_classify_prompt_template", "")
        self.CLUSTER_ARTICLES_PROMPT_TEMPLATE: str = default_config.get("cluster_articles_prompt_template", "")

        # 사이트별 데이터 경로 분리
        self.BACKUPS_DIR = os.path.join(DATA_DIR, 'backups', site)
        self.PROCESSED_URLS_FILE = os.path.join(DATA_DIR, f"processed_urls_{site}.json")

        os.makedirs(self.BACKUPS_DIR, exist_ok=True)


def get_settings(site: str) -> "Settings":
    """사이트별 설정을 매번 새로 로드합니다 (여러 사이트를 한 프로세스에서 다루는
    관리 서버 등에서 다른 사이트의 설정이 섞이지 않도록, 전역 싱글턴을 쓰지 않습니다)."""
    return Settings(site)
