"""Owner-operated Google login, followed by publisher-only Playwright session reuse."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
PRIVATE = HERE / '.auth'
PROFILE = PRIVATE / 'edge-profile'
STATE = PRIVATE / 'amarujala.json'
HOME = 'https://epaper.amarujala.com/home'
GOOGLE_LOGIN = 'https://sso.amarujala.com/v1/auth/google?callingpage=https%3A%2F%2Fepaper.amarujala.com%2Fhome'

def edge_executable():
    for env in ('PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA'):
        base = os.environ.get(env)
        if base:
            candidate = Path(base) / 'Microsoft/Edge/Application/msedge.exe'
            if candidate.is_file():
                return candidate
    raise RuntimeError('Installed Microsoft Edge was not found.')

def open_login():
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(edge_executable()), '--user-data-dir='+str(PROFILE),
                      '--no-first-run', '--no-default-browser-check',
                      '--new-window', GOOGLE_LOGIN],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print('Opened normal Edge with a dedicated newspaper profile, without Playwright or remote debugging.')
    print('Complete Google sign-in, return to Amar Ujala and check Meerut page 3.')
    print('Then close every window belonging to this dedicated profile before running verify.')

def publisher_domain(host):
    host = host.lstrip('.').lower()
    return host == 'amarujala.com' or host.endswith('.amarujala.com')

def save_verification(result):
    record = dict(result)
    record['checked_at'] = datetime.now(timezone(timedelta(hours=5, minutes=30))).isoformat()
    record['browser'] = 'headless Microsoft Edge controlled by Python Playwright'
    record['scope'] = 'Meerut main edition, requested date and full-resolution page 3'
    record['google_state_exported'] = False
    (HERE / 'verification.json').write_text(json.dumps(record, indent=2)+'\n', encoding='utf-8')

async def inspect_access(context, date):
    page = await context.new_page()
    page.set_default_timeout(15000)
    try:
        compact_date = date.replace('-', '')
        await page.goto(f'https://epaper.amarujala.com/meerut-city/{compact_date}/01.html',
                        wait_until='domcontentloaded', timeout=60000)
        await page.wait_for_timeout(5000)
        returned_date = await page.evaluate("() => typeof year !== 'undefined' && typeof month !== 'undefined' && typeof day !== 'undefined' ? [year,String(month).padStart(2,'0'),String(day).padStart(2,'0')].join('-') : null")
        if returned_date != date:
            return {'status': 'edition_date_unverified', 'date': date,
                    'returned_date': returned_date, 'signed_in': False,
                    'page3_image_loaded': False}
        logged_in = await page.evaluate("() => typeof user_id !== 'undefined' && String(user_id).trim() !== '' && String(user_id) !== '0'")
        if not logged_in:
            return {'status': 'login_not_verified', 'signed_in': False,
                    'page3_image_loaded': False, 'date': date}
        await page.locator('#select-pageno').select_option('03')
        try:
            await page.wait_for_function("() => [...document.images].some(i => i.complete && i.naturalWidth > 1000 && /\\/03\\/hdimage\\.jpg/.test(i.src))", timeout=20000)
        except Exception:
            pass
        image_loaded = await page.locator('img').evaluate_all("es => es.some(i => i.complete && i.naturalWidth > 1000 && /\\/03\\/hdimage\\.jpg/.test(i.src))")
        return {'status': 'access_verified' if image_loaded else 'signed_in_access_unverified',
                'signed_in': bool(logged_in), 'page3_image_loaded': image_loaded, 'date': date}
    finally:
        await page.close()

async def verify(date):
    from playwright.async_api import async_playwright
    if not PROFILE.is_dir():
        raise RuntimeError('Run open-login and complete sign-in first.')
    async with async_playwright() as playwright:
        # The owner must close normal Edge first. Never attach to the Google login flow.
        context = await playwright.chromium.launch_persistent_context(
            str(PROFILE), channel='msedge', headless=True,
            viewport={'width':1440, 'height':1000})
        try:
            first = await inspect_access(context, date)
            if first['status'] != 'access_verified':
                print(json.dumps(first))
                return 2
            full_state = await context.storage_state(indexed_db=True)
            publisher_state = {
                'cookies': [c for c in full_state['cookies'] if publisher_domain(c['domain'])],
                'origins': [o for o in full_state['origins'] if publisher_domain(urlparse(o['origin']).hostname or '')],
            }
        finally:
            await context.close()
        # Test in an isolated browser that receives no Google cookies or Google state.
        browser = await playwright.chromium.launch(channel='msedge', headless=True)
        try:
            clean = await browser.new_context(storage_state=publisher_state,
                                              viewport={'width':1440, 'height':1000})
            second = await inspect_access(clean, date)
            if second['status'] == 'access_verified':
                PRIVATE.mkdir(parents=True, exist_ok=True)
                # Export publisher state only. Never print session values.
                STATE.write_text(json.dumps(publisher_state), encoding='utf-8')
                second['publisher_only_session_reuse'] = True
                save_verification(second)
                print(json.dumps(second))
                return 0
            second['publisher_only_session_reuse'] = False
            print(json.dumps(second))
            return 2
        finally:
            await browser.close()

async def check(date):
    from playwright.async_api import async_playwright
    if not STATE.is_file():
        raise RuntimeError('No verified publisher session. Complete open-login and verify first.')
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel='msedge', headless=True)
        try:
            context = await browser.new_context(storage_state=str(STATE),
                                                viewport={'width':1440, 'height':1000})
            result = await inspect_access(context, date)
            result['publisher_only_session_reuse'] = result['status'] == 'access_verified'
            save_verification(result)
            print(json.dumps(result))
            return 0 if result['status'] == 'access_verified' else 2
        finally:
            await browser.close()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['open-login', 'verify', 'check'])
    parser.add_argument('--date', default=datetime.now(timezone(timedelta(hours=5,minutes=30))).strftime('%Y-%m-%d'))
    args = parser.parse_args()
    datetime.strptime(args.date, '%Y-%m-%d')
    if args.command == 'open-login':
        open_login()
        return 0
    return asyncio.run(check(args.date) if args.command == 'check' else verify(args.date))

if __name__ == '__main__':
    raise SystemExit(main())
