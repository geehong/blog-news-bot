import os
import json
import re

site = 'unageing'
backups_dir = f'/home/geehong/blog-news-bot/data/backups/{site}'
articles_path = f'/home/geehong/blog-news-bot/data/articles_{site}.json'

with open(articles_path, 'r', encoding='utf-8') as f:
    articles = json.load(f)

cleaned_c = 0
for a in articles:
    file_name = a.get('file_name')
    if not file_name:
        continue
    file_path = os.path.join(backups_dir, file_name)
    if os.path.exists(file_path):
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            c_type = a.get('content_type', 'blog')
            
            # 1. 모든 원문 링크 추출
            all_links = re.findall(r'<a\s+[^>]*href=["\'](http[^"\']+)["\'][^>]*>(.*?)</a>', content, re.IGNORECASE)
            md_links = re.findall(r'\[([^\]]+)\]\((http[^\)]+)\)', content)
            
            unique_links = []
            seen_urls = set()
            for text, url in md_links:
                if url not in seen_urls and not url.startswith('#'):
                    seen_urls.add(url)
                    unique_links.append((url, text))
            for url, text in all_links:
                if url not in seen_urls and not url.startswith('#'):
                    seen_urls.add(url)
                    clean_t = re.sub(r'<[^>]+>', '', text).strip() or url
                    unique_links.append((url, clean_t))
            
            if content.startswith('---'):
                parts = content.split('---', 2)
                if len(parts) >= 3:
                    fm = parts[1]
                    body = parts[2].strip()
                    
                    # 2. 본문 내 꼬인 news_footer 및 hr, 그리고 모든 형태의 '--- 참고 자료', '### 참고 링크' 중복 단락 강제 제거
                    body = re.sub(r'<div class="news_footer"[\s\S]*?</div>', '', body)
                    body = re.sub(r'<hr[\s\S]*?>', '', body)
                    body = re.sub(r'(?:---\s*)?(?:###\s*)?(?:참고자료|참고\s*자료|참고\s*링크|참고\s*원문|참고\s*자료\s*및\s*출처)[\s\S]*$', '', body, flags=re.IGNORECASE).strip()
                    body = re.sub(r'⚡ 뉴스 브리핑', '', body)
                    body = re.sub(r'\[su_box title=\'📰 3초 핵심 요약[\s\S]*?\[/su_box\]', '', body)
                    body = re.sub(r'<div class="news_header">[\s\S]*?</div>', '', body)
                    body = re.sub(r'<div class="news_container">', '', body)
                    body = re.sub(r'<div class="news_body"[^>]*>', '', body)
                    body = re.sub(r'</div>', '', body)
                    
                    lines = [line.strip() for line in body.splitlines() if line.strip()]
                    pure_text = '\n\n'.join(lines)
                    
                    if c_type == 'news':
                        plain_sentences = [s.strip() for s in re.split(r'[\.\?\!]\s+', re.sub(r'<[^>]+>', '', pure_text)) if len(s.strip()) > 15]
                        title = a.get('display_title', '')
                        sum1 = plain_sentences[0] if len(plain_sentences) > 0 else title
                        sum2 = plain_sentences[1] if len(plain_sentences) > 1 else '해당 뉴스 관련 주요 경과 및 핵심 쟁점 분석'
                        sum3 = plain_sentences[2] if len(plain_sentences) > 2 else '업계 및 관련 시장의 향후 대응 방향 주목'
                        
                        ref_card = ''
                        if unique_links:
                            l_strs = [f'<a href="{u}" target="_blank" rel="noopener noreferrer">{t}</a>' for u, t in unique_links]
                            ref_card = f'\n\n<hr style="margin: 25px 0 15px 0; border: 0; border-top: 1px dashed #cbd5e1;"><div class="news_footer" style="background: #f8fafc; padding: 12px 15px; border-radius: 6px; border-left: 4px solid #0284c7; margin-top: 15px;"><strong>🔗 참고 원문 기사 링크:</strong><br>{"<br>".join(l_strs)}</div>'
                        
                        final_body = f'''<div class="news_container">
  <div class="news_header">
    <div style="margin-bottom: 12px;">
      <span style="background: #0284c7; color: #fff; padding: 4px 10px; border-radius: 4px; font-weight: bold; font-size: 13px;">
        ⚡ 뉴스 브리핑
      </span>
    </div>

    [su_box title='📰 3초 핵심 요약 (TL;DR)' style="soft" box_color="#0284c7"]
    <ol style="margin-bottom: 0;">
      <li><strong>핵심 요약 1:</strong> {sum1}</li>
      <li><strong>핵심 요약 2:</strong> {sum2}</li>
      <li><strong>핵심 요약 3:</strong> {sum3}</li>
    </ol>
    [/su_box]
  </div>

  <div class="news_body" style="margin-top: 20px;">
{pure_text}{ref_card}
  </div>
</div>'''
                    else:
                        ref_card = ''
                        if unique_links:
                            l_strs = [f'* [{t}]({u})' for u, t in unique_links]
                            ref_card = '\n\n---\n**참고 자료 및 출처:**\n' + '\n'.join(l_strs)
                        final_body = f"{pure_text}{ref_card}"
                    
                    with open(file_path, 'w', encoding='utf-8') as f:
                        f.write(f'---{fm}---\n\n{final_body}')
                    cleaned_c += 1
        except Exception as e:
            print(f'Error processing {file_name}: {e}')

print(f'SUCCESSFULLY SANITIZED ALL {cleaned_c} LOCAL MARKDOWN FILES ON DISK!')
