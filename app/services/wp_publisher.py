import base64
import requests
import markdown
from typing import Optional


class WPPublisher:
    @staticmethod
    def _auth_headers(settings) -> dict:
        credentials = f"{settings.WP_USERNAME}:{settings.WP_APP_PASSWORD}"
        token = base64.b64encode(credentials.encode()).decode('utf-8')
        return {
            'Authorization': f'Basic {token}',
            'Content-Type': 'application/json'
        }

    @staticmethod
    def get_or_create_category_id(settings, category_name: str) -> Optional[int]:
        """카테고리 이름으로 조회하고 없으면 새로 만들어 ID를 반환합니다. 실패 시 None."""
        headers = WPPublisher._auth_headers(settings)
        base_url = f"{settings.WP_URL}/wp-json/wp/v2/categories"

        search_resp = requests.get(base_url, headers=headers, params={'search': category_name}, timeout=15)
        if search_resp.status_code == 200:
            for cat in search_resp.json():
                if cat['name'].lower() == category_name.lower():
                    return cat['id']

        create_resp = requests.post(base_url, headers=headers, json={'name': category_name}, timeout=15)
        if create_resp.status_code == 201:
            return create_resp.json()['id']

        print(f"❌ 카테고리 '{category_name}' 조회/생성 실패 ({create_resp.status_code}): {create_resp.text}")
        return None

    @staticmethod
    def delete_post(settings, post_id: int) -> bool:
        """워드프레스 글을 휴지통을 거치지 않고 완전히 삭제합니다 (복구 불가)."""
        headers = WPPublisher._auth_headers(settings)
        url = f"{settings.WP_URL}/wp-json/wp/v2/posts/{post_id}"
        response = requests.delete(url, headers=headers, params={'force': 'true'}, timeout=15)
        if response.status_code == 200:
            print(f"🗑️ 워드프레스 글(#{post_id}) 삭제 완료")
            return True
        print(f"❌ 워드프레스 글(#{post_id}) 삭제 실패 ({response.status_code}): {response.text}")
        return False

    @staticmethod
    def upload_draft(settings, title: str, markdown_content: str, category_name: Optional[str] = None, post_status: str = 'draft', slug: Optional[str] = None):
        """성공 시 (글 URL, 영문 slug) 튜플을, 실패 시 (None, None)을 반환합니다.
        slug를 넘기면 워드프레스가 (한글 제목 기준으로 인코딩된 slug를 자동생성하는 대신)
        그 영문 slug를 그대로 사용함 (충돌 시 워드프레스가 알아서 -2, -3 등을 붙임)."""
        if not settings.WP_APP_PASSWORD or settings.WP_APP_PASSWORD == "YOUR_APP_PASSWORD_HERE":
            print("❌ 워드프레스 업로드 실패: WP_APP_PASSWORD가 설정되지 않았습니다.")
            return None, None

        html_content = markdown.markdown(markdown_content, extensions=['fenced_code', 'tables'])
        url = f"{settings.WP_URL}/wp-json/wp/v2/posts"
        headers = WPPublisher._auth_headers(settings)

        data = {
            'title': title,
            'content': html_content,
            'status': post_status
        }
        if slug:
            data['slug'] = slug

        if category_name:
            category_id = WPPublisher.get_or_create_category_id(settings, category_name)
            if category_id:
                data['categories'] = [category_id]

        print(f"[{settings.SITE}] 워드프레스({settings.WP_URL})에 임시글('{title}') 업로드 시도 중...")
        response = requests.post(url, headers=headers, json=data, timeout=15)

        if response.status_code == 201:
            post_info = response.json()
            print(f"✅ 포스팅 성공! (임시글) 주소: {post_info['link']}")
            return post_info['link'], post_info.get('slug')
        else:
            print(f"❌ 포스팅 실패 ({response.status_code}): {response.text}")
            return None, None

    @staticmethod
    def update_post(settings, post_id: int, title: str, markdown_content: str, post_status: Optional[str] = None, slug: Optional[str] = None) -> bool:
        """기존 워드프레스 글(ID)의 제목과 본문을 수정합니다."""
        if not settings.WP_APP_PASSWORD or settings.WP_APP_PASSWORD == "YOUR_APP_PASSWORD_HERE":
            print("❌ 워드프레스 수정 실패: WP_APP_PASSWORD가 설정되지 않았습니다.")
            return False

        html_content = markdown.markdown(markdown_content, extensions=['fenced_code', 'tables'])
        url = f"{settings.WP_URL}/wp-json/wp/v2/posts/{post_id}"
        headers = WPPublisher._auth_headers(settings)

        data = {
            'title': title,
            'content': html_content,
        }
        if post_status:
            data['status'] = post_status
        if slug:
            data['slug'] = slug

        print(f"[{settings.SITE}] 워드프레스 글(#{post_id}) 수정 시도 중...")
        response = requests.post(url, headers=headers, json=data, timeout=15)

        if response.status_code == 200:
            print(f"✅ 워드프레스 글(#{post_id}) 수정 완료!")
            return True
        else:
            print(f"❌ 워드프레스 글 수정 실패 ({response.status_code}): {response.text}")
            return False

    @staticmethod
    def check_posts_status(settings, post_ids: list[int]) -> dict[int, str]:
        """주어진 post_ids에 대해 워드프레스 상의 현재 상태를 조회해 {post_id: status} 딕셔너리로 반환합니다.
        존재하지 않거나 삭제된 경우 'deleted'를 상태로 가집니다."""
        if not post_ids:
            return {}

        headers = WPPublisher._auth_headers(settings)
        url = f"{settings.WP_URL}/wp-json/wp/v2/posts"

        results = {}
        chunk_size = 50
        for i in range(0, len(post_ids), chunk_size):
            chunk = post_ids[i:i+chunk_size]
            params = {
                'include': ','.join(map(str, chunk)),
                'status': 'publish,draft,trash,private,pending,future',
                'per_page': len(chunk)
            }
            try:
                response = requests.get(url, headers=headers, params=params, timeout=15)
                if response.status_code == 200:
                    found_posts = response.json()
                    found_ids = set()
                    for post in found_posts:
                        pid = post['id']
                        status = post['status']  # 'publish', 'draft', 'trash' 등
                        results[pid] = status
                        found_ids.add(pid)
                    # 청크 중 응답에 없는 ID는 삭제된 것으로 간주
                    for pid in chunk:
                        if pid not in found_ids:
                            results[pid] = 'deleted'
                else:
                    print(f"⚠️ 워드프레스 포스트 상태 일괄 조회 실패 ({response.status_code}): {response.text}")
                    for pid in chunk:
                        results[pid] = 'unknown'
            except Exception as e:
                print(f"⚠️ 워드프레스 포스트 상태 일괄 조회 중 네트워크 에러: {e}")
                for pid in chunk:
                    results[pid] = 'unknown'

        return results

