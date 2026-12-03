"""Daily iNext extraction: collect pages once, OCR locally, extract matching regions.

Web access: headless Python Playwright. Image processing: local PyMuPDF/Tesseract.
Use this entry point for daily runs; inext_extract.py supplies shared parsing helpers.
"""
import argparse
import asyncio
import csv
import hashlib
import io
import json
import re
from pathlib import Path
from datetime import datetime
import time
from urllib.parse import urljoin, urlparse

import pymupdf
from bs4 import BeautifulSoup
from PIL import Image
from playwright.async_api import async_playwright
from .inext_extract import (ALIASES, REVIEW_TERMS, BASE, IST, CALL, compact,
                           discover, edition_url, atomic_json, request, login)

DPI = 180

def page_metadata(html, url, day):
    pages, regions = discover(html, url, day)
    soup = BeautifulSoup(html, 'html.parser')
    pdfs = {}
    for number in pages:
        thumb = soup.select_one(f'#img{number}')
        src = urljoin(url, (thumb.get('data-src') or thumb.get('src','')) if thumb else '')
        if not src.endswith('0ss.png'):
            raise RuntimeError(f'Unrecognized PDF link pattern for page {number}; viewer adapter needs updating.')
        # Same transformation used by the inspected viewer's Download handler.
        pdfs[number] = src[:-len('0ss.png')] + '0.pdf'
    lookup = {(r['page'], r['story_id']):r for r in regions}
    for area in soup.select('area[onclick]'):
        call = CALL.search(area['onclick'])
        if not call:
            continue
        r = lookup.get((int(call[5]), call[2]))
        hover = area.get('onmouseover','')
        match = re.search(r"borderit\(this,'black','[^']+',([\d.]+),([\d.]+),([\d.]+),([\d.]+)", hover)
        if r is not None and match:
            top, bottom, left, right = map(float, match.groups())
            # Publisher positions are inches; PDF coordinates are 72 points/inch.
            r['bbox_points'] = [left*72, top*72, right*72, bottom*72]
    return pdfs, regions

def words_from_tsv(tsv):
    words=[]
    tsv = tsv or ''
    if tsv and not tsv.lstrip('\ufeff').startswith('level\t'):
        tsv='level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'+tsv
    for row in csv.DictReader(io.StringIO(tsv.lstrip('\ufeff')), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row.get('level') != '5' or not row.get('text','').strip():
            continue
        try:
            x,y,w,h=(int(row[k]) for k in ('left','top','width','height'))
            words.append({'text':row['text'], 'confidence':float(row['conf']),
                          'bbox':[x/DPI*72,y/DPI*72,(x+w)/DPI*72,(y+h)/DPI*72]})
        except (ValueError,TypeError):
            continue
    return words

def keyword_spans(words, aliases):
    targets={compact(a):a for a in aliases}
    result=[]
    for start in range(len(words)):
        combined=''
        for stop in range(start,min(start+8,len(words))):
            combined+=compact(words[stop]['text'])
            if combined in targets:
                result.append({'alias':targets[combined], 'words':words[start:stop+1]})
            if len(combined)>max(map(len,targets)):
                break
    return result

def containing_region(span, regions):
    candidates=[]
    for r in regions:
        if 'bbox_points' not in r:
            continue
        x0,y0,x1,y1=r['bbox_points']
        centers=[((w['bbox'][0]+w['bbox'][2])/2,(w['bbox'][1]+w['bbox'][3])/2) for w in span['words']]
        if all(x0-2<=x<=x1+2 and y0-2<=y<=y1+2 for x,y in centers):
            candidates.append(r)
    if not candidates:
        return None
    # Prefer a story/image-group region to a tiny header or caption region.
    return min(candidates,key=lambda r:(r['region_type'] not in ('3','4'),
        (r['bbox_points'][2]-r['bbox_points'][0])*(r['bbox_points'][3]-r['bbox_points'][1])))

class OCR:
    def __init__(self,args,log):
        self.args=args
        self.log=log
        self.proc=None
        self.last_call_stats={}

    async def recognize(self,path,cache):
        call_started=time.perf_counter()
        hash_started=call_started
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        hash_seconds=time.perf_counter()-hash_started
        saved=cache/(digest+'.tsv-ocr.json')
        if saved.exists():
            cache_started=time.perf_counter()
            result=json.loads(saved.read_text(encoding='utf-8'))
            self.last_call_stats={'cache_hit':True,'hash_seconds':hash_seconds,
                                  'cache_read_seconds':time.perf_counter()-cache_started,
                                  'recognition_seconds':0.0,
                                  'total_seconds':time.perf_counter()-call_started}
            return result
        if self.proc is None:
            self.proc=await asyncio.create_subprocess_exec(self.args.node,
                str(Path(__file__).with_name('ocr_worker.cjs')),
                str(Path(self.args.cache).resolve()/'ocr-models'),
                stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=self.log,
                limit=16*1024*1024)
        self.proc.stdin.write((json.dumps({'id':digest,'path':str(path),'tsv':True})+'\n').encode())
        await self.proc.stdin.drain()
        recognition_started=time.perf_counter()
        try:
            line=await asyncio.wait_for(self.proc.stdout.readline(),timeout=300)
        except asyncio.TimeoutError:
            await self.close()
            self.proc=None
            raise RuntimeError('OCR exceeded five minutes; worker reset to avoid mixing page results')
        worker_seconds=time.perf_counter()-recognition_started
        if not line:
            raise RuntimeError('Local OCR stopped; inspect ocr-errors.log')
        result=json.loads(line)
        if result.get('id') != digest:
            await self.close()
            self.proc=None
            raise RuntimeError('OCR result did not match the requested image')
        if result.get('error'):
            raise RuntimeError(result['error'])
        atomic_json(saved,result)
        self.last_call_stats={'cache_hit':False,'hash_seconds':hash_seconds,
                              'cache_read_seconds':0.0,
                              'recognition_seconds':worker_seconds,
                              'total_seconds':time.perf_counter()-call_started}
        return result

    async def close(self):
        if self.proc and self.proc.returncode is None:
            self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(),timeout=15)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()

async def daily(args):
    day=args.date
    url=edition_url(datetime.strptime(day,'%Y-%m-%d'))
    out=Path(args.output).resolve()/day
    cache=Path(args.cache).resolve()/'inext-meerut'/day
    out.mkdir(parents=True,exist_ok=True)
    cache.mkdir(parents=True,exist_ok=True)
    report={'publication':'iNext','edition':'Meerut','date':day,'edition_url':url,
            'status':'running','scope':'selected_pages' if args.pages else 'whole_edition',
            'offline':args.offline,'pages':[],'articles':[],'errors':[]}
    manifest=out/'manifest.json'
    atomic_json(manifest,report)
    browser=context=ocr=None
    try:
        async with async_playwright() as p:
            try:
                if not args.offline:
                    browser=await p.chromium.launch(channel=args.channel,headless=True)
                    kwargs={'viewport':{'width':1440,'height':1000}}
                    if Path(args.state).exists():
                        kwargs['storage_state']=args.state
                    context=await browser.new_context(**kwargs)
                    page=await context.new_page()
                    await page.goto(url,wait_until='domcontentloaded',timeout=60000)
                    html=await page.content()
                    page_metadata(html,url,day) # Never cache an error/login/stale page.
                    (cache/'edition.html').write_text(html,encoding='utf-8')
                else:
                    html=(cache/'edition.html').read_text(encoding='utf-8')
                pdfs,regions=page_metadata(html,url,day)
                chosen=sorted(set(args.pages or pdfs))
                if set(chosen)-pdfs.keys():
                    raise RuntimeError('Requested page does not exist in this edition')
                report.update(pages_expected=chosen,regions_discovered=len(regions))
                blocked=False
                with (out/'ocr-errors.log').open('w',encoding='utf-8') as log:
                    ocr=OCR(args,log)
                    for number in chosen:
                        record={'page':number,'pdf_url':pdfs[number]}
                        pdf_path=cache/f'page-{number:02d}.pdf'
                        png_path=cache/f'page-{number:02d}-{DPI}dpi.png'
                        try:
                            if not pdf_path.exists():
                                if blocked or args.offline:
                                    raise RuntimeError('Page not cached; network unavailable or intentionally disabled')
                                await asyncio.sleep(args.request_interval)
                                response=await request(context,'get',pdfs[number],headers={'Referer':url})
                                raw=await response.body()
                                if not raw.startswith(b'%PDF'):
                                    raise RuntimeError('Publisher returned a non-PDF response')
                                pdf_path.write_bytes(raw)
                            with pymupdf.open(pdf_path) as doc:
                                if len(doc)!=1:
                                    raise RuntimeError('Expected a single page PDF')
                                pg=doc[0]
                                if not png_path.exists():
                                    pg.get_pixmap(dpi=DPI,alpha=False).save(png_path)
                                print(f'PAGE {number}: local Hindi/English OCR',flush=True)
                                result=await ocr.recognize(png_path,cache)
                                words=words_from_tsv(result.get('tsv'))
                                page_regions=[r for r in regions if r['page']==number]
                                if not words:
                                    raise RuntimeError('OCR returned no words; page needs review')
                                if not any('bbox_points' in r for r in page_regions):
                                    raise RuntimeError('Publisher coordinate mapping unavailable')
                                strong=keyword_spans(words,ALIASES)
                                weak=keyword_spans(words,REVIEW_TERMS)
                                candidates={}
                                for desired,span in [('matched',s) for s in strong]+[('review',s) for s in weak]:
                                    region=containing_region(span,page_regions)
                                    if not region:
                                        record.setdefault('unmapped_mentions',[]).append(span['alias'])
                                        continue
                                    status=desired
                                    if min(w['confidence'] for w in span['words'])<45:
                                        status='review'
                                    item=candidates.setdefault(region['id'],dict(region,status=status,matched_aliases=[],evidence=[]))
                                    if status=='matched':
                                        item['status']='matched'
                                    item['matched_aliases'].append(span['alias'])
                                    item['evidence'].append(' '.join(w['text'] for w in span['words']))
                                for item in candidates.values():
                                    dest=out/item['status']/(item['id']+'.png')
                                    dest.parent.mkdir(parents=True,exist_ok=True)
                                    box=pymupdf.Rect(item['bbox_points'])
                                    # Publisher rectangles can start below tall Hindi headline marks.
                                    # Keep modest extra headroom; record actual crop bounds for review.
                                    clip=pymupdf.Rect(box.x0-2,box.y0-14,box.x1+2,box.y1+4) & pg.rect
                                    if clip.is_empty or clip.width<2 or clip.height<2:
                                        raise RuntimeError('Invalid article crop bounds')
                                    pg.get_pixmap(dpi=DPI,clip=clip,alpha=False).save(dest)
                                    item.update(image_file=str(dest.relative_to(out)),
                                        extraction='publisher_region_from_page_pdf',source_pdf=pdfs[number],
                                        crop_bbox_points=list(clip))
                                    item['matched_aliases']=sorted(set(item['matched_aliases']))
                                    # Verify the crop also contains the matching text. Disagreement goes to review.
                                    crop_result=await ocr.recognize(dest,cache)
                                    item['text']=crop_result['text']
                                    item['ocr_confidence']=crop_result['confidence']
                                    if item['status']=='matched' and not any(compact(a) in compact(item['text']) for a in ALIASES):
                                        old=dest
                                        dest=out/'review'/old.name
                                        dest.parent.mkdir(parents=True,exist_ok=True)
                                        old.replace(dest)
                                        item.update(status='review',image_file=str(dest.relative_to(out)),reason='page/crop OCR disagreement')
                                    report['articles'].append(item)
                                record.update(status='processed',ocr_confidence=result['confidence'],
                                              strong_mentions=len(strong),candidate_clips=len(candidates))
                                if record.get('unmapped_mentions') or result['confidence']<35:
                                    record['status']='needs_review'
                        except PermissionError as exc:
                            blocked=True # No further requests after an access denial.
                            record.update(status='failed',error=str(exc))
                        except Exception as exc:
                            record.update(status='failed',error=str(exc))
                        report['pages'].append(record)
                        atomic_json(manifest,report)
                        print(f"PAGE {number}: {record['status']}; clips={record.get('candidate_clips',0)}"+
                              (f"; {record['error']}" if record.get('error') else ''),flush=True)
            finally:
                if ocr:
                    await ocr.close()
                if browser:
                    await browser.close()
        counts={s:sum(a['status']==s for a in report['articles']) for s in ('matched','review')}
        report['counts']=counts
        if any(p['status']=='failed' for p in report['pages']):
            report['status']='incomplete'
        elif counts['review'] or any(p['status']=='needs_review' for p in report['pages']):
            report['status']='needs_review'
        else:
            report['status']='complete'
    except Exception as exc:
        report['status']='incomplete'
        report['errors'].append(str(exc))
    report['finished_at']=datetime.now(IST).isoformat()
    atomic_json(manifest,report)
    print(json.dumps({'status':report['status'],'counts':report.get('counts'),'manifest':str(manifest)}),flush=True)
    return {'complete':0,'needs_review':3,'incomplete':2}[report['status']]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['run','login'])
    parser.add_argument('--date',default=datetime.now(IST).strftime('%Y-%m-%d'))
    parser.add_argument('--output',default='runs')
    parser.add_argument('--cache',default='.cache')
    parser.add_argument('--state',default='.auth/inext.json')
    parser.add_argument('--channel',default='msedge')
    parser.add_argument('--node',default='node')
    parser.add_argument('--pages',type=int,nargs='+')
    parser.add_argument('--offline',action='store_true',help='Use cached edition HTML/PDFs; no website calls')
    parser.add_argument('--request-interval',type=float,default=3.0)
    args=parser.parse_args()
    datetime.strptime(args.date,'%Y-%m-%d')
    if args.request_interval<1:
        parser.error('Request interval must be at least 1 second')
    return asyncio.run(login(args) if args.command=='login' else daily(args))

if __name__=='__main__':
    raise SystemExit(main())
