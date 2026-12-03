import asyncio
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup
import json

async def test():
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.goto('https://epaper.jagran.com/', wait_until='networkidle')
            print('Redirected URL:', page.url)
            content = await page.content()
            soup = BeautifulSoup(content, 'html.parser')
            next_data = soup.select_one('#__NEXT_DATA__')
            if next_data:
                nd = json.loads(next_data.get_text())['props']['pageProps']
                print('Home currentDate:', nd.get('currentDate'))
                print('Home slug:', nd.get('slug'))
                print('Home data len:', len(nd.get('data', [])))
            await browser.close()
    except Exception as e:
        print('Error:', e)

asyncio.run(test())
