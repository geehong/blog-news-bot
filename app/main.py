import argparse
import fcntl
import os
from app.core.config import get_settings
from app.collectors.news_rss_collector import NewsRSSCollector
from app.services import article_store
from app.services.ai_generator import AIGenerator
from app.services.merge_service import merge_and_publish


def _acquire_run_lock(site: str):
    """같은 사이트에 대해 이 프로세스(수집+AI 병합+워드프레스 업로드, 몇 분씩 걸릴 수 있음)가
    아직 실행 중이면 다음 cron 실행이 겹치지 않도록 즉시 건너뛰게 합니다. JSON 파일 락과
    달리 '저장이 안전한가'가 아니라 '이미 누가 처리 중인가'를 다음 실행에게 알려주는 역할 —
    이게 없으면 같은 대기글 뭉치를 cron 주기마다 계속 중복으로 병합/발행하게 됨."""
    from app.core.config import DATA_DIR
    lock_path = os.path.join(DATA_DIR, f".run_{site}.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def collect(site: str, settings):
    # 백그라운드 뉴스 수집 시점에 워드프레스 포스트의 실시간 상태 동기화 수행
    print(f"[{site}] 워드프레스 글 상태 동기화 진행 중...")
    try:
        from app.services.publish_service import sync_with_wordpress
        reverted = sync_with_wordpress(site)
        if reverted > 0:
            print(f"🔄 워드프레스에서 삭제/휴지통 이동된 글 {reverted}건이 목록(대기중)으로 정상 복원되었습니다.")
    except Exception as e:
        print(f"⚠️ 워드프레스 글 상태 동기화 중 에러 발생: {e}")

    # 3달(90일) 경과된 오래된 백업 마크다운 파일 자동 정리 스케줄러 실행
    try:
        from app.services.backup_cleaner import cleanup_old_backups
        cleaned_files = cleanup_old_backups(site, retention_days=90)
        if cleaned_files > 0:
            print(f"🧹 [{site}] 3달(90일) 경과 백업 파일 {cleaned_files}개가 자동 정돈 삭제되었습니다.")
    except Exception as e:
        print(f"⚠️ 백업 청소 중 에러: {e}")

    article_store.prune_processed_urls(site, days=30)

    items = []
    for query in settings.KEYWORDS:
        print(f"'{query}' 관련 뉴스 수집 중...")
        items.extend(NewsRSSCollector.fetch_google_news(
            query,
            max_items=settings.NEWS_ITEMS_PER_KEYWORD,
            hl=settings.LOCALE_HL,
            gl=settings.LOCALE_GL,
            ceid=settings.LOCALE_CEID,
        ))

    for sq in settings.SITE_QUERIES:
        query = sq["query"]
        print(f"'{query}' ({sq.get('hl', 'ko')} 로케일) 관련 뉴스 수집 중...")
        items.extend(NewsRSSCollector.fetch_google_news(
            query,
            max_items=settings.NEWS_ITEMS_PER_KEYWORD,
            hl=sq.get("hl", "ko"),
            gl=sq.get("gl", "KR"),
            ceid=sq.get("ceid", "KR:ko"),
        ))

    added = article_store.add_new_articles(site, items)
    print(f"신규 수집: {len(added)}건 (1차 글목록에 저장됨)")

    if added:
        content_types = AIGenerator.classify_content_types(settings, [a['title'] for a in added])
        article_store.set_content_types(site, {a['id']: ct for a, ct in zip(added, content_types)})

    return added


def main():
    parser = argparse.ArgumentParser(description="Blog News Bot Run")
    parser.add_argument('--site', default='vibecoding', help="사이트 프로필 (sites/*.yaml 파일명)")
    parser.add_argument('--dry-run', action='store_true', help="대기 중인 글을 병합하되 워드프레스에는 올리지 않고 로컬 저장/콘솔 출력만 진행")
    parser.add_argument('--merge-pending', action='store_true', help="수집 후 대기 중인 1차 글을 즉시 AI로 병합해 워드프레스에 발행 (기존 완전자동 방식)")
    args = parser.parse_args()

    settings = get_settings(args.site)

    lock_fd = _acquire_run_lock(args.site)
    if lock_fd is None:
        print(f"[{settings.SITE}] 이전 실행이 아직 진행 중이라 이번 cron 실행은 건너뜁니다.")
        return

    try:
        print(f"[{settings.SITE}] 사이트 설정으로 실행합니다.")
        collect(args.site, settings)

        if args.merge_pending or args.dry_run:
            pending = article_store.get_pending(args.site)
            if not pending:
                print("병합할 대기 중인 글이 없습니다.")
                return
            print(f"대기 중인 {len(pending)}건의 기사를 스마트 주제 그룹(2~4개 단위)으로 묶어 로컬 머지(dry-run)를 진행합니다...")
            clusters = AIGenerator.cluster_articles(settings, pending)
            print(f"총 {len(clusters)}개의 연관 주제 그룹으로 분류 완료! 로컬 머지 시작...")
            for idx, cluster in enumerate(clusters, 1):
                try:
                    # 기본 자동 머지는 로컬 파일로만 생성(dry_run=True), 워드프레스에는 올리지 않음
                    merge_and_publish(args.site, cluster, dry_run=True)
                    print(f"  [{idx}/{len(clusters)}] 스마트 로컬 머지 생성 완료 ({len(cluster)}개 원문 결합)")
                except Exception as e:
                    print(f"  [{idx}/{len(clusters)}] 머지 중 에러 발생: {e}")
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


if __name__ == "__main__":
    main()
