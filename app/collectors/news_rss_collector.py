import requests
import xml.etree.ElementTree as ET
import urllib.parse
from typing import List, Dict

class NewsRSSCollector:
    @staticmethod
    def fetch_google_news(query: str, max_items: int = 5, hl: str = "ko", gl: str = "KR", ceid: str = "KR:ko") -> List[Dict[str, str]]:
        encoded_query = urllib.parse.quote(query)
        rss_url = f"https://news.google.com/rss/search?q={encoded_query}&hl={hl}&gl={gl}&ceid={ceid}"

        try:
            response = requests.get(rss_url, timeout=15)
            response.raise_for_status()
            root = ET.fromstring(response.content)

            items = []
            for item in root.findall('./channel/item'):
                title = item.find('title').text if item.find('title') is not None else ""
                link = item.find('link').text if item.find('link') is not None else ""
                pub_date = item.find('pubDate').text if item.find('pubDate') is not None else ""

                items.append({
                    'title': title,
                    'link': link,
                    'pubDate': pub_date
                })

                if len(items) >= max_items:
                    break

            return items
        except Exception as e:
            print(f"[{query}] RSS 수집 중 에러 발생: {e}")
            return []
