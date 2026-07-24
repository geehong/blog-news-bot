import os
import shutil
from datetime import datetime, timedelta

def cleanup_old_backups(site: str, retention_days: int = 90) -> int:
    """생성된 지 retention_days(기본 90일/3달)가 지난 오래된 날짜별 백업 폴더 및 마크다운 파일들을 자동 정리합니다."""
    from app.core.config import get_settings
    try:
        settings = get_settings(site)
        backups_dir = settings.BACKUPS_DIR
    except Exception:
        backups_dir = f"/home/geehong/blog-news-bot/data/backups/{site}"

    if not os.path.exists(backups_dir):
        return 0

    cutoff_date = datetime.now() - timedelta(days=retention_days)
    removed_count = 0

    for item in os.listdir(backups_dir):
        item_path = os.path.join(backups_dir, item)
        # 날짜별 서브폴더 (YYYY-MM-DD 형식) 검사
        if os.path.isdir(item_path):
            try:
                folder_date = datetime.strptime(item, "%Y-%m-%d")
                if folder_date < cutoff_date:
                    # 90일 경과된 백업 폴더 전체 삭제
                    files_in_folder = len(os.listdir(item_path))
                    shutil.rmtree(item_path)
                    removed_count += files_in_folder
                    print(f"🧹 [BackupCleaner] {site}: 3달(90일) 경과 백업 폴더 삭제 완료: {item} ({files_in_folder}개 파일)")
            except ValueError:
                # 날짜 폴더 형식이 아닌 다른 폴더는 무시
                pass

    return removed_count


def cleanup_all_sites_backups(retention_days: int = 90) -> int:
    """모든 사이트의 3달 이상 된 오래된 백업 마크다운 파일 정리."""
    base_dir = "/home/geehong/blog-news-bot/data/backups"
    if not os.path.exists(base_dir):
        return 0

    total_removed = 0
    for site in os.listdir(base_dir):
        site_path = os.path.join(base_dir, site)
        if os.path.isdir(site_path):
            total_removed += cleanup_old_backups(site, retention_days=retention_days)
    return total_removed
