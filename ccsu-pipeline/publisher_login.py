import sys
"""Owner-operated one-time login for publisher email/OTP flows. No passwords in code."""
import argparse
import asyncio
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright
from ccsu_pipeline.common import IST

ROOT=Path(__file__).resolve().parent
SITES={
 'hindustan':('https://epaper.livehindustan.com/edition/meerut',('livehindustan.com','hindustantimes.com')),
 'jagran':('https://epaper.jagran.com/',('jagran.com',)),
 'inext':('https://epaper.inextlive.com/',('inextlive.com','jagran.com')),
}

def owned(host,domain):
    host=host.lstrip('.').lower()
    return host==domain or host.endswith('.'+domain)

async def main(key):
    url,domains=SITES[key]
    async with async_playwright() as pw:
        channel = 'msedge' if sys.platform == 'win32' else None
        try:
            browser = await pw.chromium.launch(channel=channel, headless=False)
        except Exception:
            browser = await pw.chromium.launch(headless=False)
        try:
            context=await browser.new_context()
            page=await context.new_page();await page.goto(url,wait_until='domcontentloaded')
            await asyncio.to_thread(input,'Complete the publisher email/OTP sign-in, return to the edition, then press Enter here: ')
            state=await context.storage_state(indexed_db=True)
            filtered={'cookies':[c for c in state['cookies'] if any(owned(c['domain'],d) for d in domains)],
                      'origins':[o for o in state['origins'] if any(owned(urlparse(o['origin']).hostname or '',d) for d in domains)]}
            if not filtered['cookies'] and not filtered['origins']:raise RuntimeError('No publisher session state found')
            target=ROOT/'.auth'/(key+'.json');target.parent.mkdir(exist_ok=True)
            import json
            target.write_text(json.dumps(filtered),encoding='utf-8')
            print('Saved private publisher state. Run collection to verify subscribed access; this alone does not confirm it.')
        finally:await browser.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('publication',choices=list(SITES))
    asyncio.run(main(parser.parse_args().publication))
