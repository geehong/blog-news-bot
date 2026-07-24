import re
import json
from typing import List, Dict, Optional

from google import genai
from google.genai import types
from groq import Groq

class AIGenerator:
    @staticmethod
    def _generate(settings, prompt: str) -> str:
        if not settings.GOOGLE_API_KEY:
            raise ValueError("GOOGLE_API_KEY가 설정되지 않았습니다.")

        client = genai.Client(api_key=settings.GOOGLE_API_KEY)

        last_error = None
        for model in settings.MODELS:
            try:
                print(f"Gemini API로 글을 작성 중입니다... (모델: {model})")
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.7,
                    )
                )
                return response.text
            except Exception as e:
                print(f"  ↳ {model} 실패: {e}. 다음 모델로 전환합니다.")
                last_error = e
                continue

        raise last_error if last_error else RuntimeError("사용 가능한 모델이 없습니다.")

    @staticmethod
    def _generate_groq(settings, prompt: str) -> str:
        """Groq(Llama) 엔진 호출 — 현재는 에디터 화면 'AI 교정' 테스트 전용 경로.
        Gemini용 _generate()와 별개로 두어서 기존 자동 수집/머지 파이프라인엔 영향이 없음."""
        if not settings.GROQ_API_KEY:
            raise ValueError("GROQ_API_KEY가 설정되지 않았습니다.")

        client = Groq(api_key=settings.GROQ_API_KEY)
        model = getattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
        print(f"Groq API로 글을 작성 중입니다... (모델: {model})")
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
        )
        return response.choices[0].message.content

    @staticmethod
    def generate(settings, prompt: str, provider: str = "gemini") -> str:
        """provider를 명시적으로 고를 수 있는 진입점. 기존 자동화 경로(_generate)는 그대로
        Gemini만 쓰고, 이 함수는 에디터 화면의 AI 교정 provider 선택 테스트용."""
        if provider == "groq":
            return AIGenerator._generate_groq(settings, prompt)
        return AIGenerator._generate(settings, prompt)

    @staticmethod
    def generate_blog_post(settings, news_items: List[Dict[str, str]], provider: str = "gemini") -> str:
        """여러 기사를 하나로 종합한 트렌드 블로그 포스트를 생성합니다 (머지)."""
        news_text = ""
        for idx, item in enumerate(news_items, 1):
            news_text += f"{idx}. 제목: {item['title']}\n   링크: {item['link']}\n   날짜: {item['pubDate']}\n\n"

        prompt = settings.PROMPT_TEMPLATE.replace("{news_text}", news_text).replace("{tone}", settings.TONE)
        return AIGenerator.generate(settings, prompt, provider=provider)

    @staticmethod
    def generate_single_blog_post(settings, item: Dict[str, str], provider: str = "gemini") -> str:
        """기사 1건을 일반 블로그 글로 확장합니다."""
        news_text = f"1. 제목: {item['title']}\n   링크: {item['link']}\n   날짜: {item.get('pubDate', '')}\n\n"
        template = getattr(settings, 'SINGLE_BLOG_PROMPT_TEMPLATE', settings.PROMPT_TEMPLATE)
        prompt = template.replace("{news_text}", news_text).replace("{tone}", settings.TONE).replace("{title}", item['title']).replace("{link}", item['link']).replace("{pubDate}", item.get('pubDate', ''))
        return AIGenerator.generate(settings, prompt, provider=provider)

    @staticmethod
    def generate_news_brief(settings, item: Dict[str, str], provider: str = "gemini") -> str:
        """기사 1건을 개별 뉴스 단신 포스트로 가공합니다."""
        news_text = f"1. 제목: {item['title']}\n   링크: {item['link']}\n   날짜: {item.get('pubDate', '')}\n\n"
        template = settings.NEWS_PROMPT_TEMPLATE
        prompt = template.replace("{news_text}", news_text).replace("{tone}", settings.TONE).replace("{title}", item['title']).replace("{link}", item['link']).replace("{pubDate}", item.get('pubDate', ''))
        return AIGenerator.generate(settings, prompt, provider=provider)

    @staticmethod
    def classify_content_types(settings, titles: List[str]) -> List[Optional[str]]:
        """수집된 기사 제목들을 한 번의 호출로 'news' 또는 'post' 유형으로 분류합니다.
        분류에 실패한 항목은 None으로 남습니다."""
        if not titles:
            return []

        items_text = "\n".join(f"{i}. {t}" for i, t in enumerate(titles, 1))
        template = settings.BATCH_CLASSIFY_PROMPT_TEMPLATE
        prompt = template.replace("{items_text}", items_text).replace("{count}", str(len(titles)))

        results: List[Optional[str]] = [None] * len(titles)
        try:
            raw = AIGenerator._generate(settings, prompt)
        except Exception as e:
            print(f"콘텐츠 유형 분류 실패: {e}")
            return results

        for line in raw.splitlines():
            match = re.match(r'\s*(\d+)\s*[:.\-]\s*(news|post)', line.strip(), re.IGNORECASE)
            if match:
                idx = int(match.group(1)) - 1
                if 0 <= idx < len(titles):
                    results[idx] = match.group(2).lower()
        return results

    @staticmethod
    def cluster_articles(settings, articles: List[Dict]) -> List[List[Dict]]:
        """기사 제목과 내용 연관성을 기반으로 AI가 2~4개씩 연관 주제 그룹으로 묶어줍니다."""
        if not articles:
            return []
        if len(articles) <= 3:
            return [articles]

        titles_text = "\n".join(f"{i}. {a.get('title', '')}" for i, a in enumerate(articles, 1))
        template = settings.CLUSTER_ARTICLES_PROMPT_TEMPLATE
        prompt = template.replace("{titles_text}", titles_text).replace("{count}", str(len(articles)))

        try:
            raw = AIGenerator._generate(settings, prompt)
            json_match = re.search(r'\[\s*\[.*\]\s*\]', raw, re.DOTALL)
            if json_match:
                groups_idx = json.loads(json_match.group(0))
                clustered = []
                used = set()
                for grp in groups_idx:
                    valid_grp = []
                    for idx in grp:
                        real_idx = idx - 1
                        if 0 <= real_idx < len(articles) and real_idx not in used:
                            valid_grp.append(articles[real_idx])
                            used.add(real_idx)
                    if valid_grp:
                        clustered.append(valid_grp)
                
                # 누락된 항목 챙기기
                leftovers = [a for i, a in enumerate(articles) if i not in used]
                for i in range(0, len(leftovers), 3):
                    clustered.append(leftovers[i:i+3])
                return clustered
        except Exception as e:
            print(f"⚠️ AI 연관성 그룹핑 실패 (기본 3개 단위 묶음으로 대체): {e}")

        # AI 그룹핑 실패 시 3개씩 분할
        return [articles[i:i+3] for i in range(0, len(articles), 3)]
