import os
import shutil
import re

base_backups_dir = '/home/geehong/blog-news-bot/data/backups'

if os.path.exists(base_backups_dir):
    sites = [s for s in os.listdir(base_backups_dir) if os.path.isdir(os.path.join(base_backups_dir, s))]
    total_moved = 0
    for site in sites:
        site_dir = os.path.join(base_backups_dir, site)
        files = [f for f in os.listdir(site_dir) if f.endswith('.md') and os.path.isfile(os.path.join(site_dir, f))]
        site_moved = 0
        for f in files:
            src = os.path.join(site_dir, f)
            date_match = re.search(r'(\d{4})(\d{2})(\d{2})_\d{6}', f)
            if date_match:
                date_folder = f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}"
            else:
                date_folder = "archive"
                
            target_dir = os.path.join(site_dir, date_folder)
            os.makedirs(target_dir, exist_ok=True)
            dest = os.path.join(target_dir, f)
            try:
                shutil.move(src, dest)
                site_moved += 1
            except Exception as e:
                print(f"Error moving {f} in {site}: {e}")
        
        total_moved += site_moved
        print(f"[{site}] Organized {site_moved} backup files into date subfolders.")

    print(f"ALL DONE! Successfully organized a total of {total_moved} backup files across all sites!")
