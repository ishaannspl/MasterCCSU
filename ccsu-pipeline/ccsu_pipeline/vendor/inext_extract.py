"""Shared iNext parsing, keyword, request, and user-operated login helpers."""
import asyncio
import json
from pathlib import Path
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

BASE = 'https://epaper.inextlive.com'
IST = timezone(timedelta(hours=5, minutes=30))
ALIASES = ['CCSU', 'CCS University', 'Chaudhary Charan Singh University',
           'सीसीएसयू', 'सीसीएस यूनिवर्सिटी', 'सीसीएस विश्वविद्यालय',
           'चौधरी चरण सिंह विश्वविद्यालय', 'चौधरी चरण सिंह यूनिवर्सिटी',
           'चौधरी चरण सिंह विवि', 'चौ. चरण सिंह विश्वविद्यालय',
           'चौ. चरण सिंह विवि', 'सीसीएस विवि',
           'संगीता शुक्ला', 'कुलपति संगीता शुक्ला', 'कुलपति प्रो. संगीता शुक्ला', 'कुलपति प्रो संगीता शुक्ला',
           'Kulpati Sangita Shukla', 'Prof Sangeeta Shukla', 'Prof Sangita Shukla', 'Sangeeta Shukla', 'Sangita Shukla',
           'तिलक स्कूल ऑफ जर्नलिज्म', 'तिलक पत्रकारिता', 'Tilak School of Journalism',
           'चरक स्कूल ऑफ फार्मेसी', 'चरक फार्मेसी', 'Charak School of Pharmacy',
           'सर छोटूराम', 'सर छोटू राम', 'सर छोटूराम इंजीनियरिंग कॉलेज',
           'Sir Choturam Institute of Technology', 'Sir Chhotu Ram Institute', 'SCRIET', 'एससीआरआईईटी']
REVIEW_TERMS = ['चरण सिंह', 'विश्वविद्यालय', 'यूनिवर्सिटी', 'विश्वविवि', 'CCS', 'University']
CALL = re.compile(r"show_pop\('([^']+)'\s*,\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*'([^']+)'\s*,\s*(\d+)\s*,\s*(\d+)\)")

def compact(text):
    return ''.join(c for c in unicodedata.normalize('NFKC',text).casefold()
                   if unicodedata.category(c)[0] in 'LMN')

def classify(text, confidence):
    # Do not fuzzy-match all university mentions into CCSU.
    normalized = compact(text)
    hits = [a for a in ALIASES if compact(a) in normalized]
    if hits:
        return ('matched' if confidence >= 45 else 'review'), hits
    if any(compact(a) in normalized for a in REVIEW_TERMS):
        return 'review', []
    if len(normalized) < 15 or confidence < 35:
        return 'review', []
    return 'not_matched', []

def edition_url(day):
    months = ['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec']
    return f'{BASE}/epaper/{day.day:02d}-{months[day.month-1]}-{day.year}-13-meerut-edition-meerut.html'

def discover(html, url, expected_date):
    soup = BeautifulSoup(html, 'html.parser')
    date_input = soup.select_one('#pagedt')
    if not date_input or date_input.get('value') != expected_date:
        raise RuntimeError('Requested edition/date was not returned. It may be unpublished, login may be required, or the viewer changed.')
    pages = {}
    for img in soup.select('img[usemap]'):
        m = re.fullmatch(r'image(\d+)', img.get('id', ''))
        if m:
            pages[int(m[1])] = urljoin(url, img.get('data-src') or img.get('src', ''))
    if not pages:
        raise RuntimeError('No newspaper page images found. Check login and viewer layout.')
    regions = {}
    for area in soup.select('area[onclick]'):
        m = CALL.search(area['onclick'])
        if not m:
            continue
        parent, story, kind, day, number, edition = m.groups()
        number = int(number)
        if day != expected_date or number not in pages or edition != '13':
            raise RuntimeError('Unexpected date, edition, or page in article metadata.')
        key = f'p{number:02d}-{parent}-{story}'
        regions[key] = dict(id=key, page=number, parent_id=parent, story_id=story,
                            region_type=kind, page_image=pages[number], coords=area.get('coords'))
    if not regions:
        raise RuntimeError('No mapped regions found; this is a collection failure, not zero CCSU stories.')
    return pages, list(regions.values())

def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)

async def request(context, method, url, **kwargs):
    for attempt in range(3):
        try:
            response = await getattr(context.request, method)(url, timeout=20000, **kwargs)
            if response.status in (401, 403):
                raise PermissionError(f'Access denied ({response.status}) by {urlparse(url).hostname}; access/session or CDN restriction must be resolved.')
            if response.status == 429 or response.status >= 500:
                raise OSError(f'Publisher temporarily unavailable: HTTP {response.status}')
            if not response.ok:
                raise RuntimeError(f'HTTP {response.status} for newspaper resource')
            return response
        except (OSError, asyncio.TimeoutError, PlaywrightTimeoutError) as exc:
            if attempt == 2:
                raise exc
            await asyncio.sleep(2 ** attempt)

async def login(args):
    # Interactive one-time setup run by the owner. No passwords stored in code.
    async with async_playwright() as p:
        browser=await p.chromium.launch(channel=args.channel,headless=False)
        context=await browser.new_context()
        page=await context.new_page()
        await page.goto(BASE+'/login.php',wait_until='domcontentloaded')
        await asyncio.to_thread(input,'Complete login in this dedicated browser, then press Enter here: ')
        path=Path(args.state)
        path.parent.mkdir(parents=True,exist_ok=True)
        await context.storage_state(path=str(path))
        await browser.close()
        print('Saved session. Treat the state file as a credential; do not share it.')
    return 0


