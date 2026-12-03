"""Text-only Dhara News side check: lists posts for one date that mention a CCSU alias.

Dhara News publishes plain WordPress posts (no page images or PDFs), so nothing here can
become a collage clipping. The output is a review list for the owner only.

Usage: python dhara_scan.py [YYYY-MM-DD]
"""
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

from ccsu_pipeline.common import aliases_in, atomic_json, terms_in
from ccsu_pipeline.vendor.inext_extract import IST

ROOT = Path(__file__).resolve().parent
API = 'https://dharanews.com/wp-json/wp/v2/posts'

def fetch_posts(date):
    day = datetime.strptime(date, '%Y-%m-%d')
    params = {'after': day.strftime('%Y-%m-%dT00:00:00'),
              'before': (day + timedelta(days=1)).strftime('%Y-%m-%dT00:00:00'),
              '_fields': 'id,date,link,title,content', 'per_page': 100}
    posts, page = [], 1
    while True:
        req = Request(f'{API}?{urlencode({**params, "page": page})}', headers={'User-Agent': 'ccsu-pipeline-dhara-scan'})
        try:
            with urlopen(req, timeout=60) as res:
                batch = json.load(res)
                total_pages = int(res.headers.get('X-WP-TotalPages', 1))
        except OSError as exc:
            if getattr(exc, 'code', None) == 400 and page > 1:
                break  # WordPress answers 400 for a page beyond the last one
            raise
        posts += batch
        if page >= total_pages:
            return posts
        page += 1

def text_of(html):
    return BeautifulSoup(html or '', 'html.parser').get_text(' ', strip=True)

def main():
    date = sys.argv[1] if len(sys.argv) > 1 else datetime.now(IST).strftime('%Y-%m-%d')
    posts = fetch_posts(date)
    matches = []
    for post in posts:
        title = text_of(post['title']['rendered'])
        body = text_of(post['content']['rendered'])
        hits = aliases_in(title + ' ' + body)
        if hits:
            first = re.search('|'.join(re.escape(h) for h in hits), body)
            start = max(0, first.start() - 120) if first else 0
            matches.append({'id': post['id'], 'date': post['date'], 'link': post['link'], 'headline': title,
                            'aliases': hits, 'review_terms': terms_in(title + ' ' + body),
                            'context': body[start:start + 360]})
    out = ROOT / 'runs' / date
    out.mkdir(parents=True, exist_ok=True)
    atomic_json(out / 'dhara-news.json', {'date': date, 'source': 'dharanews.com',
                                          'note': 'Text-only posts; owner review list, never a collage clipping',
                                          'posts_checked': len(posts), 'matches': matches})
    print(f'DHARA {date}: posts_checked={len(posts)} ccsu_matches={len(matches)}')
    for m in matches:
        print(f"  {m['headline']} | {m['aliases']} | {m['link']}")

if __name__ == '__main__':
    main()
