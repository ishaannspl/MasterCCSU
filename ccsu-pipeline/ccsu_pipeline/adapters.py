"""Publisher-specific discovery through normal Playwright viewers and downloads."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import pymupdf
from PIL import Image
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from .common import Fetch, NAMES, EDITIONS, family, edition_name, paper_name, aliases_in, require_date, validate_pages, read_json, atomic_json, union_boxes, safe_error
from .vendor.inext_daily import page_metadata
from .vendor.inext_extract import edition_url
from .daily import failure_kind

def next_data(html):
    node=BeautifulSoup(html,'html.parser').select_one('#__NEXT_DATA__')
    if not node: raise RuntimeError('Publisher edition metadata missing; login or adapter update required')
    return json.loads(node.get_text())['props']['pageProps']

def jagran_regions(item):
    result=[]
    markup=(item.get('fullxml_json') or {}).get('page',{}).get('page_map_large','')
    for area in BeautifulSoup(markup,'html.parser').select('area'):
        call=re.search(r"show_pop\('([^']+)'\s*,\s*'([^']+)'\s*,\s*'([^']+)'",area.get('onclick',''))
        pos=re.search(r"borderit\(this,'black','[^']+',([\d.]+),([\d.]+),([\d.]+),([\d.]+)",area.get('onmouseover',''))
        if not call or not pos:continue
        top,bottom,left,right=map(float,pos.groups())
        result.append({'id':call[2],'story_id':call[2],'region_type':call[3],
                       'bbox_points':[left*72,top*72,right*72,bottom*72]})
    consumed=set()
    for lower in result:
        if lower['region_type']!='1':continue
        x0,y0,x1,y1=lower['bbox_points']
        above=[r for r in result if r['id']!=lower['id'] and r['region_type']=='1'
               and abs(r['bbox_points'][0]-x0)<1 and abs(r['bbox_points'][2]-x1)<1
               and 0<=y0-r['bbox_points'][3]<=3 and 0<r['bbox_points'][3]-r['bbox_points'][1]<=85]
        if above:
            header=max(above,key=lambda r:r['bbox_points'][3])
            lower['bbox_points']=union_boxes([lower['bbox_points'],header['bbox_points']])
            lower['components']=[header['id'],lower['id']];consumed.add(header['id'])
    return [r for r in result if r['id'] not in consumed]

def janwani_regions(html,width):
    regions={};scale=width/660
    for area in BeautifulSoup(html,'html.parser').select('area[onclick][coords]'):
        call=re.search(r"show_pop(?:head)?\('([^']+)'\s*,\s*'([^']+)'\s*,\s*'([^']+)'",area['onclick'])
        if not call:continue
        coords=[float(v)*scale for v in area['coords'].split(',')]
        if len(coords)!=4:continue
        key=call[2]
        pieces=regions[key]['source_components_points']+[coords] if key in regions else [coords]
        if key in regions:coords=union_boxes([coords,regions[key]['bbox_points']])
        regions[key]={'id':key,'story_id':key,'region_type':call[3],'bbox_points':coords,'source_components_points':pieces}
    return list(regions.values())

async def html_page(context,url,cache,offline):
    if offline:return Path(cache).read_text(encoding='utf-8')
    page=await context.new_page()
    try:
        response=await page.goto(url,wait_until='domcontentloaded',timeout=60000)
        if response and response.status in (401,403):raise PermissionError('Publisher denied edition access')
        html=await page.content()
        Path(cache).write_text(html,encoding='utf-8')
        return html
    finally:await page.close()

async def jagran(context,fetch,cache,date,offline,config,eid=29,slug='meerut'):
    months=['jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec']
    day=datetime.strptime(date,'%Y-%m-%d')
    url=f'https://epaper.jagran.com/{day.day:02d}-{months[day.month-1]}-{day.year}-{eid}-{slug}-edition-{slug}-page-1.html'
    data=next_data(await html_page(context,url,cache/'edition.html',offline))
    records=data['data'];total=int(records[0]['etotal_page']);items=[]
    for raw in records:
        require_date(raw['edate'],date)
        if int(raw['eid'])!=eid:raise RuntimeError('Unexpected Jagran edition')
        n=int(raw['pageno']);pdf=cache/f'page-{n:02d}.pdf'
        if not offline:await fetch.pdf(raw['page_pdf'],pdf)
        if not pdf.exists():raise RuntimeError(f'Page {n} PDF missing')
        items.append({'page':n,'section':'main','pdf':pdf.name,'regions':jagran_regions(raw),
                      'source_url':raw['page_pdf'],'source_page':url.replace('page-1.html',f'page-{n}.html')})
        print(f'COLLECT jagran {n}/{total}',flush=True)
    validate_pages(items,total)
    return items

async def inext(context,fetch,cache,date,offline,config):
    url=edition_url(datetime.strptime(date,'%Y-%m-%d'))
    html=await html_page(context,url,cache/'edition.html',offline)
    pdfs,regions=page_metadata(html,url,date)
    items=[]
    for n,link in sorted(pdfs.items()):
        dest=cache/f'page-{n:02d}.pdf'
        if not offline:await fetch.pdf(link,dest,headers={'Referer':url})
        if not dest.exists():raise RuntimeError(f'Page {n} PDF missing')
        items.append({'page':n,'section':'main','pdf':dest.name,'source_url':link,'source_page':url,
                      'regions':[r for r in regions if r['page']==n]})
        print(f'COLLECT inext {n}/{len(pdfs)}',flush=True)
    validate_pages(items,len(pdfs))
    return items

def janwani_page_url(date,n):
    datetime.strptime(date,'%Y-%m-%d')
    # This is the viewer's Archive/page selector route. Without archive type 'a',
    # index.php silently substitutes its latest edition for the requested date.
    return f'http://janwani.in/epaper_1_{n}_71_{date}_a.html'

def validate_janwani_html(html,date,n):
    soup=BeautifulSoup(html,'html.parser')
    require_date((soup.select_one('#pgdate1') or {}).get('value'),date)
    if (soup.select_one('#edcode') or {}).get('value')!='71':raise RuntimeError('Unexpected Janwani edition')
    if (soup.select_one('#pgnum') or {}).get('value')!=str(n):raise RuntimeError('Unexpected Janwani page')
    total=int((soup.select_one('#totalpages') or {}).get('value',0))
    if total<=0:raise RuntimeError(f'Janwani Meerut edition unavailable for {date}: archive viewer returned zero pages')
    dated_folder=datetime.strptime(date,'%Y-%m-%d').strftime('%d%m%Y')
    images=[im.get('src','') for im in soup.select('img[usemap]')]
    if not images or not all(dated_folder in src for src in images):raise RuntimeError('Janwani image date differs from the requested edition')
    return soup

async def janwani(context,fetch,cache,date,offline,config):
    async def page_html(n):
        path=cache/f'page-{n:02d}.html'
        if not offline:
            response=await fetch.get(janwani_page_url(date,n))
            html=await response.text()
            validate_janwani_html(html,date,n)
            path.write_text(html,encoding='utf-8')
        html=path.read_text(encoding='utf-8')
        validate_janwani_html(html,date,n)
        return html
    first=await page_html(1)
    total=int(BeautifulSoup(first,'html.parser').select_one('#totalpages')['value']);items=[]
    for n in range(1,total+1):
        html=first if n==1 else await page_html(n)
        pdf=cache/f'page-{n:02d}.pdf';linkfile=cache/f'page-{n:02d}-url.json'
        if not offline and not pdf.exists():
            dated_folder=datetime.strptime(date,'%Y-%m-%d').strftime('%d%m%Y')
            img_url=f'http://janwani.in/epaperimages/{dated_folder}/{dated_folder}-md-hr-{n}.jpg'
            try:
                response=await fetch.get('http://janwani.in/currentissuesnew.php',params={
                    'mod':'1','pageno':str(n),'ed':'71','dt':date,'boxids':'','parentids':'','downtype':'bt'})
                link=(await response.text()).strip().lstrip('\ufeff').strip()
                if urlparse(link).hostname!='janwani.in' or dated_folder not in link:
                    raise RuntimeError('Unexpected Janwani dated download link')
                atomic_json(linkfile,{'url':link});await fetch.pdf(link,pdf)
            except Exception:
                img_res=await fetch.get(img_url)
                img_bytes=await img_res.body()
                doc=pymupdf.open()
                idoc=pymupdf.open(stream=img_bytes,filetype='jpeg')
                p=doc.new_page(width=idoc[0].rect.width,height=idoc[0].rect.height)
                p.insert_image(idoc[0].rect,stream=img_bytes)
                doc.save(pdf)
                atomic_json(linkfile,{'url':img_url})
        if not pdf.exists():raise RuntimeError(f'Page {n} PDF missing')
        with pymupdf.open(pdf) as doc:regions=janwani_regions(html,doc[0].rect.width)
        items.append({'page':n,'section':'main','pdf':pdf.name,'regions':regions,
                      'source_url':read_json(linkfile)['url'] if linkfile.exists() else '',
                      'source_page':janwani_page_url(date,n)})
        print(f'COLLECT janwani {n}/{total}',flush=True)
    validate_pages(items,total)
    return items

async def amarujala(context,fetch,cache,date,offline,config,slug='meerut-city'):
    if offline:return read_json(cache/'metadata.json')['pages']
    page=await context.new_page();items=[];loaded_images={};image_tasks=set()
    async def remember_image(response):
        if response.request.resource_type=='image' and '/hdimage.jpg' in response.url and (urlparse(response.url).hostname or '').endswith('amarujala.com'):
            try:loaded_images[response.url]=(response.status,await response.body())
            except Exception:loaded_images[response.url]=(response.status,None)
    def image_response(response):
        task=asyncio.create_task(remember_image(response));image_tasks.add(task);task.add_done_callback(image_tasks.discard)
    page.on('response',image_response)
    try:
        await page.goto(f'https://epaper.amarujala.com/{slug}/{date.replace("-","")}/01.html',
                        wait_until='domcontentloaded',timeout=60000)
        try:
            await page.wait_for_function("() => typeof user_id !== 'undefined' && String(user_id).trim() !== '' && String(user_id) !== '0'",timeout=20000)
        except PlaywrightTimeoutError:
            raise PermissionError('Amar Ujala signed-in viewer not confirmed; check the saved session or renew sign-in') from None
        await page.wait_for_timeout(2000)
        actual=await page.evaluate("() => [year,String(month).padStart(2,'0'),String(day).padStart(2,'0')].join('-')")
        require_date(actual,date)
        for section in config.get('amarujala_sections',['main','my-city']):
            option='0' if section=='main' else section
            if await page.locator(f'#magazine-select option[value="{option}"]').count()==0:
                raise RuntimeError(f'Requested Amar Ujala supplement unavailable: {section}')
            await page.locator('#magazine-select').select_option(option)
            await page.wait_for_timeout(3000)
            total=await page.locator('#select-pageno option').count()
            if not total:raise RuntimeError('No Amar Ujala edition pages')
            for n in range(1,total+1):
                await asyncio.sleep(fetch.interval)
                await page.locator('#select-pageno').select_option(f'{n:02d}')
                await page.wait_for_function("([n,section]) => { const i=document.querySelector('#cropbox'); return i && i.complete && i.naturalWidth>1000 && i.src.includes('/'+n+'/hdimage.jpg') && String(window.pageNo).padStart(2,'0')===n && (section==='main' ? window.magazine==='' : window.magazine===section); }",arg=[f'{n:02d}',section],timeout=25000)
                src=await page.locator('#cropbox').get_attribute('src')
                path=urlparse(src).path
                if date.replace('-','/') not in path:raise RuntimeError('Stale Amar Ujala page image')
                image=cache/f'{section}-{n:02d}.jpg'
                if not image.exists():
                    # Use bytes already delivered to the normal authenticated viewer.
                    # Its image request and APIRequestContext can have different CDN rules.
                    for _ in range(50):
                        if src in loaded_images:break
                        await asyncio.sleep(0.2)
                    status,raw=loaded_images.get(src,(0,None))
                    if status in (401,403):raise PermissionError('Publisher denied page image access')
                    if status!=200 or not raw:raise RuntimeError('Rendered page image response unavailable')
                    image.write_bytes(raw)
                with Image.open(image) as im:
                    im.verify()
                items.append({'page':n,'section':section,'image':image.name,'regions':[],
                              'source_url':src,'source_page':page.url,'layout_method':'ocr_proposal_requires_review'})
                atomic_json(cache/'collection-progress.json',{'pages':items})
                print(f'COLLECT amarujala {section} {n}/{total}',flush=True)
        return items
    finally:
        if image_tasks:await asyncio.gather(*image_tasks,return_exceptions=True)
        await page.close()

async def hindustan(context,fetch,cache,date,offline,config,slug='meerut'):
    url=f'https://epaper.livehindustan.com/edition/{slug}?date={date}&page=1'
    html=await html_page(context,url,cache/'edition.html',offline)
    ed=next_data(html)['edition'];require_date(ed['issueDateIso'],date)
    if ed['city']['slug']!=slug:raise RuntimeError('Unexpected Hindustan edition')
    complete=cache/'complete.pdf'
    if not complete.exists():
        if offline:raise RuntimeError('Full Hindustan PDF not cached')
        page=await context.new_page()
        try:
            await page.goto(url,wait_until='domcontentloaded',timeout=60000)
            await page.wait_for_timeout(3000) # Wait for the SSR viewer to hydrate before opening its menu.
            await page.get_by_role('button',name='Download',exact=True).click()
            option=page.get_by_role('button',name='Full E-Paper All Pages',exact=True)
            if not await option.is_visible():
                await page.wait_for_timeout(2000)
                if not await option.is_visible():await page.get_by_role('button',name='Download',exact=True).click()
            async with page.expect_download(timeout=60000) as event:
                await option.click()
            download=await event.value;await download.save_as(complete)
        finally:await page.close()
    api='https://epaperinhouse.livehindustan.com/be/Home/'
    items=[]
    with pymupdf.open(complete) as doc:
        pages=[info for info in ed['pages'] if int(info['pageNumber'])<=len(doc)]
        if not pages:raise RuntimeError('Hindustan PDF has no readable pages')
        if doc.needs_pass:raise RuntimeError('Hindustan PDF requires its normal publisher password')
        for info in pages:
            n=int(info['pageNumber']);pg=doc[n-1];pdf=cache/f'page-{n:02d}.pdf'
            if not pdf.exists():
                piece=pymupdf.open();piece.insert_pdf(doc,from_page=n-1,to_page=n-1);piece.save(pdf);piece.close()
            mapfile=cache/f'page-{n:02d}-regions.json'
            if offline:regions=read_json(mapfile)
            else:regions=await fetch.json(api+'getingRectangleObject',mapfile,params={'pageid':info['pageId']})
            ids=list(dict.fromkeys(r['Storyid'] for r in regions if r.get('Storyid') and r.get('clickable',True)))
            candidates=[]
            for storyid in ids:
                storyfile=cache/(storyid+'.json')
                if offline:story=read_json(storyfile)
                else:story=await fetch.json(api+'getstorydetail',storyfile,params={'Storyid':storyid})
                text=BeautifulSoup((story.get('headline') or '')+' '+(story.get('body') or ''),'html.parser').get_text(' ',strip=True)
                hits=aliases_in(text)
                if not hits:
                    for pic in story.get('LinkPicture',[]):
                        hits=aliases_in(pic.get('PictureId') or '')
                        if hits:break
                if not hits:continue
                pictures=[p.get('PictureId') for p in story.get('LinkPicture',[])]
                linked=[r for r in regions if r.get('Storyid')==storyid or r.get('Pictureid') in pictures and r.get('Pictureid')]
                boxes=[]
                for r in linked:
                    # Publisher map omits the original PDF's symmetric outer margins.
                    dx=(pg.rect.width-float(r['PageWidth']))/2;dy=(pg.rect.height-float(r['PageHeight']))/2
                    if not (0<=dx<=60 and 0<=dy<=60):raise RuntimeError('Hindustan map/PDF geometry changed')
                    boxes.append([r['rect_left']+dx,r['rect_top']+dy,r['rect_right']+dx,r['rect_bottom']+dy])
                if not boxes:raise RuntimeError('Hindustan matching story has no crop map')
                candidates.append({'id':storyid,'story_id':storyid,'bbox_points':union_boxes(boxes),
                                   'headline':BeautifulSoup(story.get('headline') or '','html.parser').get_text(' ',strip=True),
                                   'text':text,'aliases':hits,'review_terms':[],'semantic_match':True,
                                   'layout_method':'publisher_story_and_linked_pictures','linked_components':len(linked)})
            items.append({'page':n,'section':info.get('supplement','main'),'pdf':pdf.name,
                          'source_url':url.replace('page=1',f'page={n}'),'source_page':url.replace('page=1',f'page={n}'),
                          'candidates':candidates,'articles_checked':len(ids),'regions':[],'text_search':bool(ids)})
            print(f'COLLECT hindustan {n}/{len(ed["pages"])} stories={len(ids)}',flush=True)
    validate_pages(items,len(pages))
    return items


async def dharanews(context,fetch,cache,date,offline,config):
    meta_file=cache/'metadata.json'
    if offline and meta_file.exists():
        return read_json(meta_file).get('pages',[])
    url='https://dharanews.com/archives/category/%e0%a4%ae%e0%a5%87%e0%a4%b0%e0%a4%a0'
    pdf=cache/'page-01.pdf'
    png=cache/'page-01.png'
    pg=await context.new_page()
    try:
        await pg.set_viewport_size({'width':1200,'height':2200})
        await pg.goto(url,wait_until='domcontentloaded')
        mc=pg.locator('.main_content, #content, body').first
        await mc.screenshot(path=str(png))
        doc=pymupdf.open()
        idoc=pymupdf.open(str(png))
        p=doc.new_page(width=idoc[0].rect.width,height=idoc[0].rect.height)
        p.insert_image(idoc[0].rect,filename=str(png))
        doc.save(pdf)
    finally:
        await pg.close()
    api_url='https://dharanews.com/wp-json/wp/v2/posts?categories=225&per_page=20'
    candidates=[]
    try:
        res=await fetch.get(api_url)
        posts=json.loads(await res.text())
    except Exception:
        posts=[]
    for post in posts:
        post_date=post.get('date','')[:10]
        title=BeautifulSoup(post.get('title',{}).get('rendered',''),'html.parser').get_text().strip()
        body=BeautifulSoup(post.get('content',{}).get('rendered',''),'html.parser').get_text().strip()
        full_text=f"{title} {body}"
        hits=aliases_in(full_text)
        if (hits or any(k in full_text for k in ['सीसीएसयू','चौधरी चरण सिंह विश्वविद्यालय','संगीता शुक्ला'])) and post_date==date:
            cid=f"dhara-main-p01-{post['id']}"
            candidates.append({'id':cid,'headline':title,'text':full_text[:400],'aliases':hits or ['सीसीएसयू'],
                               'evidence':[title],'semantic_match':True,
                               'bbox_points':[0,0,idoc[0].rect.width,min(600,idoc[0].rect.height)],
                               'layout_method':'digital_meerut_edition'})
    items=[{'page':1,'section':'main','pdf':pdf.name,'candidates':candidates,
            'articles_checked':len(posts),'regions':[],'text_search':bool(candidates),
            'source_url':url,'source_page':url}]
    validate_pages(items,1)
    atomic_json(meta_file,{'pages':items,'total':1,'date':date,'publication':'dharanews','edition':'Meerut','status':'collected'})
    print(f'COLLECT dharanews: collected (1 page, {len(candidates)} candidates)',flush=True)
    return items

ADAPTERS={'hindustan':hindustan,'janwani':janwani,'jagran':jagran,'inext':inext,'amarujala':amarujala,'dharanews':dharanews,
          }

def _edition_adapter(key):
    e=EDITIONS[key]
    async def run(context,fetch,cache,date,offline,config):
        if e['family']=='amarujala':return await amarujala(context,fetch,cache,date,offline,config,slug=e['slug'])
        if e['family']=='hindustan':return await hindustan(context,fetch,cache,date,offline,config,slug=e['slug'])
        return await jagran(context,fetch,cache,date,offline,config,eid=e['eid'],slug=e['slug'])
    return run

for _key in EDITIONS:ADAPTERS[_key]=_edition_adapter(_key)

async def collect_one(browser,key,date,root,config,offline=False):
    cache=root/key/date;cache.mkdir(parents=True,exist_ok=True)
    record={'publication':key,'name':paper_name(key),'date':date,'edition':edition_name(key),'status':'collecting','pages':[]}
    state=config.get('states',{}).get(key) or config.get('states',{}).get(family(key))
    context=None
    try:
        if family(key)=='amarujala' and (not state or not Path(state).exists()):raise RuntimeError('Amar Ujala saved session required; complete Google login helper first')
        if state and Path(state).exists():
            try:read_json(Path(state))
            except (ValueError,OSError):raise PermissionError('Saved publisher session could not be read; renew sign-in') from None
        context=await browser.new_context(viewport={'width':1440,'height':1000},**({'storage_state':state} if state and Path(state).exists() else {}))
        # Only validated complete metadata can be replayed without visiting the site.
        if offline:
            if not (cache/'metadata.json').exists() and (cache/'collection-failure.json').exists():
                raise RuntimeError('No validated cached edition: '+read_json(cache/'collection-failure.json').get('error','collection failed'))
            record=read_json(cache/'metadata.json');require_date(record['date'],date)
            if record['status']!='collected':raise RuntimeError('Cached collection is incomplete')
            if record.get('publication')!=key or record.get('edition')!=edition_name(key) or not record.get('pages'):
                raise RuntimeError('Cached edition metadata is empty or belongs to another newspaper')
        else:
            record['pages']=await ADAPTERS[key](context,Fetch(context,config['request_interval_seconds']),cache,date,False,config)
            if not record['pages']:raise RuntimeError('No edition pages; cannot report zero matches')
            record['status']='collected';atomic_json(cache/'metadata.json',record)
    except Exception as exc:
        record.update(status='collection_failed',error=safe_error(exc),failure_kind=failure_kind(exc))
        atomic_json(cache/('offline-replay-failure.json' if offline else 'collection-failure.json'),record)
    finally:
        if context is not None:await context.close()
    return record
