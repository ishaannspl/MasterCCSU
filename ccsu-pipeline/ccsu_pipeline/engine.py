"""Shared bounded OCR pool, provenance, conservative crop proposals and review gate."""
import asyncio
import csv
import hashlib
import html
import io
import json
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pymupdf
from PIL import Image

from .common import ALIASES, REVIEW_TERMS, CANDIDATE_SEARCH, edition_name, family, aliases_in, atomic_json, digest, read_json, safe_error, union_boxes
from .vendor.inext_daily import OCR, words_from_tsv, keyword_spans, containing_region
from .rendering import save_clip
from .articles import expand_articles, add_reviewed_candidates, mark_identical_captures, DUPLICATE_POLICY
from .selection import load_policy,policy_info,assessment_problem,export_selected
from .collage import invalidate_stale_collage

def ocr_blocks(tsv):
    header='level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
    if not tsv.lstrip('\ufeff').startswith('level\t'):tsv=header+tsv
    blocks=[]
    for row in csv.DictReader(io.StringIO(tsv.lstrip('\ufeff')),delimiter='\t',quoting=csv.QUOTE_NONE):
        if row.get('level')!='2':continue
        x,y,w,h=[float(row[k])*72/180 for k in ['left','top','width','height']]
        blocks.append({'id':'block-'+row['block_num'],'region_type':'proposal','bbox_points':[x,y,x+w,y+h]})
    return blocks

def propose_region(span,blocks,page_rect):
    """A review proposal, never an assertion that the entire story was found."""
    seed=containing_region(span,blocks)
    if not seed:
        box=union_boxes([w['bbox'] for w in span['words']])
        seed={'id':'near-'+str(round(box[1])),'bbox_points':box,'region_type':'proposal'}
    box=list(seed['bbox_points'])
    # Include nearby aligned headline/body blocks, without crossing into a second column.
    for _ in range(3):
        nearby=[]
        for block in blocks:
            b=block['bbox_points'];overlap=max(0,min(box[2],b[2])-max(box[0],b[0]))
            aligned=overlap/max(1,min(box[2]-box[0],b[2]-b[0]))>0.8
            gap=max(b[1]-box[3],box[1]-b[3],0)
            if aligned and gap<14 and b[2]-b[0] < max(70,(box[2]-box[0])*1.4):nearby.append(b)
        new=union_boxes([box]+nearby)
        if new==box:break
        box=new
    return dict(seed,bbox_points=box,layout_method='ocr_block_proposal',layout_review_required=True)

def checked_crop(box,page_rect):
    if len(box)!=4:raise ValueError('Crop needs four coordinates')
    original=pymupdf.Rect(box)
    if original.is_empty or original.is_infinite or original.width<2 or original.height<2:
        raise ValueError('Invalid crop geometry')
    clip=original & page_rect
    if clip.is_empty or clip.width<2 or clip.height<2:raise ValueError('Crop is outside page')
    return clip

def janwani_crop_box(box,words):
    # Observed map edges can start just inside the first letter/title. Use actual
    # OCR title glyphs near that edge to preserve the complete Hindi headline.
    headers=[w['bbox'][1] for w in words if box[1]-12<=w['bbox'][1]<=box[1]+35
             and w['bbox'][3]-w['bbox'][1]>=11
             and box[0]-8<=(w['bbox'][0]+w['bbox'][2])/2<=box[2]+9]
    top=min(box[1]+4,min(headers)-3) if headers else box[1]-12
    return [max(0,box[0]-8),top,box[2]+9,box[3]+5]

def apply_decision(candidate,decision,selection_policy=None):
    if not decision:return 'pending_review'
    if decision.get('source_sha256')!=candidate['source_sha256']:
        candidate.setdefault('review_reasons',[]).append('Source changed after review; decision not applied')
        return 'pending_review'
    if decision.get('decision') not in ('accept','reject'):raise ValueError('Unknown review decision')
    if decision['decision']=='accept' and not decision.get('bbox_points'):
        candidate.setdefault('review_reasons',[]).append('Approval does not specify the reviewed crop bounds')
        return 'pending_review'
    if decision['decision']=='accept':
        problem=assessment_problem(selection_policy or load_policy(),decision.get('selection_review'),
                                   candidate['source_sha256'],decision['bbox_points'],decision.get('parts_points'),decision.get('parts_layout'),decision.get('parts_width_points'))
        if problem:
            candidate.setdefault('review_reasons',[]).append(problem)
            return 'pending_review'
    return 'approved' if decision['decision']=='accept' else 'excluded'

def candidate_id(key,item,region):
    raw=f"{key}|{item['section']}|{item['page']}|{region['id']}"
    return key+'-'+item['section']+f"-p{item['page']:02d}-"+hashlib.sha256(raw.encode()).hexdigest()[:12]

async def scan_page(key,item,cache,out,ocr,decisions,selection_policy=None,boundaries=None,additions=None):
    started=time.perf_counter()
    item=dict(item)
    if item.get('articles_checked')==0:item['text_search']=False
    rec={'page':item['page'],'section':item['section'],'status':'processing','articles_checked':item.get('articles_checked')}
    source=cache/item.get('pdf',item.get('image',''))
    sha=digest(source)
    rec['source_sha256']=sha
    doc=None
    try:
        is_image='image' in item
        if is_image:
            normalized=cache/(source.stem+'-original-pixels.png')
            with Image.open(source) as original:
                width,height=original.size
                # The CDN may return WebP/AVIF with a .jpg URL. Normalize losslessly
                # for PDF/Tesseract readers; retain original bytes and source hash.
                if not normalized.exists():original.convert('RGB').save(normalized)
            doc=pymupdf.open();pg=doc.new_page(width=width*72/180,height=height*72/180)
            pg.insert_image(pg.rect,filename=str(normalized));ocr_file=normalized
        else:
            doc=pymupdf.open(source)
            if len(doc)!=1:raise RuntimeError('Expected one page in cached page PDF')
            pg=doc[0];ocr_file=cache/(source.stem+'-180dpi.png')
        # Keep a complete page preview for crop QA, without exposing browser/account UI.
        preview=out/'pages'/f"{item['section']}-{item['page']:02d}.jpg";preview.parent.mkdir(exist_ok=True)
        preview_started=time.perf_counter()
        pg.get_pixmap(dpi=90,alpha=False).pil_save(preview,format='JPEG',quality=80)
        rec['page_preview_seconds']=round(time.perf_counter()-preview_started,3)
        rec['preview_file']=preview.relative_to(out).as_posix()
        regions=item.get('regions',[])
        words=[]
        crop_ocr_calls=0
        crop_ocr_cache_hits=0
        crop_ocr_call_seconds=0.0
        crop_ocr_recognition_seconds=0.0
        crop_ocr_hash_seconds=0.0
        crop_ocr_cache_read_seconds=0.0
        if item.get('text_search'):
            # Reassess cached publisher metadata too: an old broad search is not
            # permission to reintroduce generic university/person matches.
            candidates=[]
            for cached in item['candidates']:
                hits=aliases_in(cached.get('text',''))
                if hits:
                    candidates.append(dict(cached,aliases=hits,review_terms=[],semantic_match=True))
        else:
            ocr_render_started=time.perf_counter()
            if not ocr_file.exists():pg.get_pixmap(dpi=180,alpha=False).save(ocr_file)
            rec['ocr_input_render_seconds']=round(time.perf_counter()-ocr_render_started,3)
            with Image.open(ocr_file) as ocr_input:
                rec['ocr_input_pixels']=list(ocr_input.size)
            result=await ocr.recognize(ocr_file,cache)
            full_ocr_stats=getattr(ocr,'last_call_stats',{})
            rec['full_page_ocr_call_seconds']=round(full_ocr_stats.get('total_seconds',0),3)
            rec['full_page_ocr_seconds']=round(full_ocr_stats.get('recognition_seconds',0),3)
            rec['full_page_ocr_cache_hit']=bool(full_ocr_stats.get('cache_hit',False))
            rec['full_page_ocr_hash_seconds']=round(full_ocr_stats.get('hash_seconds',0),3)
            rec['full_page_ocr_cache_read_seconds']=round(full_ocr_stats.get('cache_read_seconds',0),3)
            rec['ocr_confidence']=result['confidence']
            words=words_from_tsv(result.get('tsv'))
            if not words:
                rec['page_review_required']=True
                rec['ocr_warning']='No words recognized; inspect the complete page before accepting coverage'
            strong=keyword_spans(words,ALIASES);weak=keyword_spans(words,REVIEW_TERMS)
            rec.update(strong_mentions=len(strong),generic_mentions=len(weak))
            blocks=ocr_blocks(result.get('tsv') or '')
            candidates_by_id={}
            # Generic terms are diagnostic counts only, never candidate seeds.
            for span in strong:
                region=containing_region(span,regions)
                if region is not None:
                    box=region['bbox_points']
                    if box[3]-box[1]>pg.rect.height*0.75 and box[2]-box[0]<pg.rect.width*0.35:
                        region=None # An overlapping full-height sidebar is not a reliable story boundary.
                if region is None:region=propose_region(span,blocks,pg.rect)
                hit_conf=min(w['confidence'] for w in span['words'])
                c=candidates_by_id.setdefault(region['id'],dict(region,aliases=[],evidence=[],semantic_match=False))
                c['aliases'].append(span['alias'])
                c['evidence'].append(' '.join(w['text'] for w in span['words']))
                c['semantic_match'] |= hit_conf>=45
                c.setdefault('review_reasons',[])
                if hit_conf<45:c['review_reasons'].append('Low keyword OCR confidence')
            candidates=list(candidates_by_id.values())
            if result['confidence']<35:rec['page_review_required']=True
        candidates=add_reviewed_candidates(candidates,key,item,sha,additions,pg.rect)
        candidates=expand_articles(candidates,key,item,sha,boundaries or {})
        artifacts=[]
        for c in candidates:
            cid=candidate_id(key,item,c)
            # Keep the publisher/OCR region identity so a server reviewer can
            # source-bind independently headed child articles on a later replay.
            c['source_region_id']=c['id']
            c.update(id=cid,publication=key,date=out.parent.name,edition=edition_name(key),page=item['page'],section=item['section'],
                     source_sha256=sha,source_url=item['source_url'],source_page=item.get('source_page'),
                     page_preview=rec['preview_file'])
            c.setdefault('kind','article')
            if words:
                b=c['bbox_points']
                inside=[w for w in words if b[0]<=(w['bbox'][0]+w['bbox'][2])/2<=b[2]
                        and b[1]<=(w['bbox'][1]+w['bbox'][3])/2<=b[3]]
                c['context_text']=' '.join(w['text'] for w in inside)
            decision=decisions.get(cid)
            status=apply_decision(c,decision,selection_policy)
            mapping=(decision or {}).get('reviewer',{}).get('component_map_file')
            if status=='approved' and mapping:
                path=(out.parent/mapping).resolve()
                if (not path.is_relative_to((out.parent/'component-maps').resolve()) or not path.is_file()
                    or digest(path)!=decision['reviewer'].get('component_map_sha256')):
                    status='pending_review'
                    c.setdefault('review_reasons',[]).append('Component map changed after automated review')
            if status=='approved' and decision.get('reviewer'):c['automation_review']=decision['reviewer']
            if decision and decision.get('selection_review'):c['selection_review']=dict(decision['selection_review'])
            if status=='approved':c['reviewed_bbox_points']=decision['bbox_points']
            if status in ('approved','excluded') and decision.get('headline'):c['headline']=decision['headline']
            if status=='approved' and decision.get('kind'):c['kind']=decision['kind']
            crop_box=decision.get('bbox_points') if decision and status=='approved' and decision.get('bbox_points') else None
            if crop_box is None:
                b=c['bbox_points'];crop_box=[b[0]-2,b[1]-(3 if c.get('components') else 14),b[2]+2,b[3]+4]
                if key=='janwani':crop_box=janwani_crop_box(b,words)
                if family(key)=='hindustan':crop_box=[b[0]-2,b[1]-3,b[2]+3,b[3]+3]
            elif not pg.rect.contains(pymupdf.Rect(crop_box)):
                raise ValueError('Reviewed crop is outside the source page')
            clip=checked_crop(crop_box,pg.rect)
            parts=decision.get('parts_points') if status=='approved' else c.get('proposed_parts_points')
            parts_layout=decision.get('parts_layout') if status=='approved' else c.get('proposed_parts_layout')
            parts_width=decision.get('parts_width_points') if status=='approved' else c.get('proposed_parts_width_points')
            if parts:
                c.update(crop_parts_points=parts,crop_parts_layout=parts_layout or 'source',crop_parts_width_points=parts_width)
            c['crop_bbox_points']=list(clip);c['review_status']=status
            if status=='excluded':
                if decision.get('duplicate_of'):c['duplicate_of']=decision['duplicate_of']
                c['review_note']=decision.get('note','');artifacts.append(c);continue
            dest=out/'candidates'/(cid+'.png');dest.parent.mkdir(exist_ok=True)
            if is_image:
                # Preserve original publisher pixels; don't label upscaling as added detail.
                save_clip(pg,source,dest,clip,image_source=True,parts=parts,parts_layout=parts_layout,parts_width_points=parts_width)
                c.update(pixel_source='publisher_original_image',render_dpi=None)
            else:
                save_clip(pg,source,dest,clip,parts=parts,parts_layout=parts_layout,parts_width_points=parts_width)
                c.update(pixel_source='original_page_pdf',render_dpi=300)
            c['image_file']=dest.relative_to(out).as_posix();c['image_sha256']=digest(dest)
            auto_pixels=(decision or {}).get('reviewer',{}).get('image_sha256')
            if status=='approved' and auto_pixels and c['image_sha256']!=auto_pixels:
                c['review_status']=status='pending_review'
                c.setdefault('review_reasons',[]).append('Rendered pixels differ from the automated crop verification; re-review required')
            if not item.get('text_search') and c['semantic_match']:
                # Recheck a crop at OCR resolution, independent of the 300-DPI export.
                check=cache/(cid+'-crop180.png')
                if parts:
                    with Image.open(dest) as crop_image:
                        scale=1 if is_image else 180/300
                        crop_image.resize((max(1,round(crop_image.width*scale)),max(1,round(crop_image.height*scale))),Image.Resampling.LANCZOS).save(check)
                else:pg.get_pixmap(dpi=180,clip=clip,alpha=False).save(check)
                crop_ocr=await ocr.recognize(check,cache)
                crop_stats=getattr(ocr,'last_call_stats',{})
                crop_ocr_calls+=1
                crop_ocr_cache_hits+=int(bool(crop_stats.get('cache_hit',False)))
                crop_ocr_call_seconds+=crop_stats.get('total_seconds',0)
                crop_ocr_recognition_seconds+=crop_stats.get('recognition_seconds',0)
                crop_ocr_hash_seconds+=crop_stats.get('hash_seconds',0)
                crop_ocr_cache_read_seconds+=crop_stats.get('cache_read_seconds',0)
                c['crop_text']=crop_ocr['text'];c['crop_aliases']=aliases_in(crop_ocr['text'])
                if c['semantic_match'] and not c['crop_aliases']:
                    c.setdefault('review_reasons',[]).append('Page/crop OCR disagreement')
            c.setdefault('review_reasons',[])
            if not c['semantic_match']:c['review_reasons'].append('Low-confidence explicit CCSU mention')
            if re.search(r'(?:शेष|बाकी).{0,25}(?:पृष्ठ|पेज)|continued\s+(?:on|from)',c.get('crop_text',''),re.I):
                c['continuation_notice']=True
                c['review_reasons'].append('Possible continuation; inspect linked page before approving complete story')
            if c.get('layout_review_required') or not regions and not item.get('text_search'):
                c['review_reasons'].append('No publisher article boundary; inspect complete story extent')
            if status=='approved':c['review_note']=decision.get('note','')
            c['review_reasons']=list(dict.fromkeys(c['review_reasons']))
            artifacts.append(c)
        rec['candidate_search']=CANDIDATE_SEARCH
        rec['review_id']=f"page:{key}:{item['section']}:{item['page']}"
        page_decision=decisions.get(rec['review_id'])
        if page_decision and page_decision.get('source_sha256')==sha and page_decision.get('decision')=='accept':
            rec['page_review_required']=False
            rec['review_note']=page_decision.get('note','')
        page_processing_seconds=time.perf_counter()-started
        rec.update(status='processed',candidate_count=len(artifacts),
                    crop_ocr_calls=crop_ocr_calls,crop_ocr_cache_hits=crop_ocr_cache_hits,
                    crop_ocr_call_seconds=round(crop_ocr_call_seconds,3),
                    crop_ocr_recognition_seconds=round(crop_ocr_recognition_seconds,3),
                    crop_ocr_hash_seconds=round(crop_ocr_hash_seconds,3),
                    crop_ocr_cache_read_seconds=round(crop_ocr_cache_read_seconds,3),
                    processing_seconds=round(page_processing_seconds,2))
        measured=(rec.get('page_preview_seconds',0)+rec.get('ocr_input_render_seconds',0)
                  +rec.get('full_page_ocr_call_seconds',0)+crop_ocr_call_seconds)
        rec['other_processing_seconds']=round(max(0,page_processing_seconds-measured),3)
        return rec,artifacts
    finally:
        if doc is not None:doc.close()

class OcrPrewarm:
    """Runs the (slow) OCR of a newspaper's pages WHILE the other newspapers are still downloading.
    It only fills the OCR cache (<page cache>/<sha256>.tsv-ocr.json); the normal scan_all afterwards finds those results and
    produces exactly the same candidates as before. Anything that goes wrong here is ignored and simply costs the old waiting time."""
    def __init__(self,root,out,config):
        self.root=root;self.out=out;self.config=config;self.queue=asyncio.Queue();self.submitted=set();self.stop=False
        self.tasks=[];self.tmp=out/'.prewarm';self.pages_done=0
    def start(self):
        for i in range(max(1,int(self.config.get('ocr_workers',2)))):
            self.tasks.append(asyncio.create_task(self._worker(i+1)))
    def submit(self,rec):
        try:
            key=rec.get('publication')
            if rec.get('status')!='collected' or not rec.get('pages') or key in self.submitted:return
            self.submitted.add(key)
            for item in rec['pages']:self.queue.put_nowait((key,dict(item)))
            print(f"PREWARM queued {key}: {len(rec['pages'])} pages",flush=True)
        except Exception:pass
    async def _worker(self,index):
        log=None;ocr=None
        try:
            self.tmp.mkdir(parents=True,exist_ok=True)
            log=(self.tmp/f'worker-{index}.log').open('w',encoding='utf-8')
            ocr=OCR(SimpleNamespace(node=self.config.get('node','node'),cache=str(self.root)),log)
            while not self.stop:
                try:key,item=self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    await asyncio.sleep(1.0);continue
                try:
                    folder=self.tmp/key;folder.mkdir(parents=True,exist_ok=True)
                    await scan_page(key,item,self.root/key/self.out.name,folder,ocr,{},self.config.get('selection_policy_data'),{},[])
                    self.pages_done+=1
                except Exception:pass
        except Exception:pass
        finally:
            try:
                if ocr is not None:await ocr.close()
                if log is not None:log.close()
            except Exception:pass
    async def finish(self):
        """Stop taking new pages (those left are scanned by the normal scan), let the page in progress end, remove scratch files."""
        self.stop=True
        try:await asyncio.gather(*self.tasks,return_exceptions=True)
        except Exception:pass
        try:shutil.rmtree(self.tmp,ignore_errors=True)
        except Exception:pass
        print(f"PREWARM finished: {self.pages_done} page(s) were already read while downloading",flush=True)

async def scan_all(collections,root,out,config,decisions):
    boundary_file=out/'article-boundaries.json'
    boundary_data=read_json(boundary_file) if boundary_file.exists() else {'date':out.name,'parents':{}}
    if boundary_data.get('date')!=out.name:raise ValueError('Article boundaries belong to another date')
    boundaries=boundary_data['parents']
    addition_file=out/'candidate-additions.json'
    addition_data=read_json(addition_file) if addition_file.exists() else {'version':1,'date':out.name,'articles':[]}
    if addition_data.get('version')!=1 or addition_data.get('date')!=out.name or not isinstance(addition_data.get('articles'),list):
        raise ValueError('Manual candidate discoveries must belong to this date')
    additions=addition_data['articles']
    reports={};queue=asyncio.Queue()
    for collection in collections:
        key=collection['publication'];folder=out/key;folder.mkdir(parents=True,exist_ok=True)
        report={'publication':key,'name':collection['name'],'date':collection['date'],'edition':edition_name(key),
                'expected_pages':len(collection['pages']),'pages':[],'articles':[],
                'collection_status':collection['status'],'status':'incomplete' if collection['status']!='collected' else 'processing'}
        if collection.get('error'):report['error']=collection['error']
        reports[key]=report
        atomic_json(folder/'manifest.json',report)
    # Interleave publications, sharing a bounded OCR pool across the entire batch.
    for index in range(max((len(c['pages']) for c in collections),default=0)):
        for collection in collections:
            if index<len(collection['pages']):await queue.put((collection['publication'],collection['pages'][index]))
    async def worker(index):
        log=(out/f'ocr-worker-{index}.log').open('w',encoding='utf-8')
        ocr=OCR(SimpleNamespace(node=config.get('node','node'),cache=str(root)),log)
        try:
            while True:
                try:key,item=queue.get_nowait()
                except asyncio.QueueEmpty:break
                print(f"SCAN {key} {item['section']} {item['page']}",flush=True)
                try:
                    rec,articles=await scan_page(key,item,root/key/out.name,out/key,ocr,decisions,config.get('selection_policy_data'),boundaries,additions)
                    reports[key]['articles'].extend(articles)
                except Exception as exc:
                    rec={'page':item['page'],'section':item['section'],'status':'failed','error':safe_error(exc)}
                reports[key]['pages'].append(rec)
                atomic_json(out/key/'manifest.json',reports[key])
                print(f"PAGE RESULT {key} {item['page']}: {rec['status']} candidates={rec.get('candidate_count',0)}",flush=True)
                queue.task_done()
        finally:await ocr.close();log.close()
    await asyncio.gather(*(worker(i+1) for i in range(config['ocr_workers'])))
    for key,r in reports.items():
        r['pages'].sort(key=lambda p:(p['section'],p['page']))
        r['articles'].sort(key=lambda a:(a['section'],a['page'],a['id']))
        pending=sum(a['review_status']=='pending_review' for a in r['articles'])
        failed=r['collection_status']!='collected' or len(r['pages'])!=r['expected_pages'] or any(p['status']=='failed' for p in r['pages'])
        r['status']='incomplete' if failed else 'needs_review' if pending or any(p.get('page_review_required') for p in r['pages']) else 'complete'
        r['counts']={s:sum(a['review_status']==s for a in r['articles']) for s in ('approved','excluded','pending_review')}
        atomic_json(out/key/'manifest.json',r)
    return list(reports.values())

def summarize(reports,out,date,full_scope=True,selection_policy=None,optional=()):
    selection_policy=selection_policy or load_policy()
    ready=[];candidates=[]
    for r in reports:
        # Defense at the final export boundary as well as at decision application.
        for a in r['articles']:
            if a['review_status']!='approved':continue
            reviewed=a.get('reviewed_bbox_points',a.get('crop_bbox_points'))
            problem=assessment_problem(selection_policy,a.get('selection_review'),a['source_sha256'],reviewed,a.get('crop_parts_points'),a.get('crop_parts_layout'),a.get('crop_parts_width_points'))
            actual=a.get('crop_bbox_points')
            if not actual or not reviewed or len(actual)!=4 or len(reviewed)!=4 or any(abs(x-y)>0.01 for x,y in zip(actual,reviewed)):
                problem='Exported bounds differ from editorially reviewed crop'
            if problem:
                a['review_status']='pending_review';a.setdefault('review_reasons',[]).append(problem)
                if r['status']!='incomplete':r['status']='needs_review'
        mark_identical_captures(r['articles'])
        r['counts']={s:sum(a['review_status']==s for a in r['articles']) for s in ('approved','excluded','pending_review')}
        if len(r['pages'])!=r['expected_pages'] or any(p['status']!='processed' for p in r['pages']):
            r['status']='incomplete'
        elif r['status']!='incomplete' and (r['counts']['pending_review'] or any(p.get('page_review_required') for p in r['pages'])):
            r['status']='needs_review'
        atomic_json(out/r['publication']/'manifest.json',r)
        for a in r['articles']:
            a=dict(a)
            for field in ('image_file','page_preview'):
                if a.get(field):a[field]=r['publication']+'/'+a[field].replace('\\','/')
            candidates.append(a)
            if a['review_status']=='approved':ready.append(dict(a))
    ready=export_selected(ready,out,selection_policy)
    optional=set(optional)
    required=[r for r in reports if r['publication'] not in optional] or reports
    optional_issues=[{'publication':r['publication'],'status':r['status'],'error':r.get('error')} for r in reports if r['publication'] in optional and r['status']!='complete']
    has_needs_review=any(r['status']=='needs_review' for r in required)
    completed_reports=[r for r in required if r['status']=='complete']
    has_complete=len(completed_reports)>0
    status='needs_review' if has_needs_review else ('complete' if has_complete else 'incomplete')
    delivery_allowed=status=='complete' and full_scope
    result={'schema_version':1,'date':date,'edition':'Meerut','status':status,'delivery_allowed':delivery_allowed,
            'selection_policy':policy_info(selection_policy),'candidate_search':CANDIDATE_SEARCH,'duplicate_policy':DUPLICATE_POLICY,
            'page_reviews_pending':sum(bool(p.get('page_review_required')) for r in required for p in r['pages']),
            'optional_publications':sorted(optional),'optional_issues':optional_issues,
            'failed_pages':[{'publication':r['publication'],'section':p['section'],'page':p['page'],'error':p.get('error')} for r in reports for p in r['pages'] if p['status']=='failed'],
            'publications':[{'publication':r['publication'],'name':r['name'],'status':r['status'],
                             'expected_pages':r['expected_pages'],'pages_processed':sum(p['status']=='processed' for p in r['pages']),
                             'counts':r['counts'],'error':r.get('error')} for r in reports],
            'counts':{'pages':sum(len(r['pages']) for r in reports),'approved_clips':len(ready),
                      'pending_review':sum(a['review_status']=='pending_review' for a in candidates)},
            'candidates':candidates}
    atomic_json(out/'manifest.json',result)
    atomic_json(out/'ready-clips.json',{'schema_version':1,'date':date,'status':status,'delivery_allowed':delivery_allowed,
                                      'selection_policy':policy_info(selection_policy),'duplicate_policy':DUPLICATE_POLICY,'clips':ready,
                                      'note':selection_policy['name']+'. Use selected/ exports. Do not send a complete batch unless delivery_allowed is true.'})
    invalidate_stale_collage(out)
    atomic_json(out/'selection-audit.json',{'date':date,'selection_policy':policy_info(selection_policy),
                'candidates':[{k:a[k] for k in ('id','publication','headline','review_status','selection_review','review_reasons','review_note') if k in a} for a in candidates]})
    rows=''.join('<tr>'+''.join('<td>'+html.escape('' if r.get(k) is None else str(r.get(k,'')))+'</td>' for k in ('name','status','expected_pages','pages_processed','error'))+'</tr>' for r in result['publications'])
    warnings=[]
    for r in reports:
        for p in r['pages']:
            if p.get('page_review_required'):
                link=r['publication']+'/'+p['preview_file'].replace('\\','/')
                warnings.append('<li><a href="'+html.escape(link,quote=True)+'">'+html.escape(p['review_id'])+'</a>: inspect the complete low-confidence page.</li>')
            if p['status']=='failed':warnings.append('<li>'+html.escape(f"{r['publication']} {p['section']} {p['page']}: {p.get('error','processing failed')}")+'</li>')
    cards={s:[] for s in ['approved','pending_review','excluded']}
    for a in candidates:
        image=('<a href="'+html.escape(a['image_file'],quote=True)+'"><img loading="lazy" src="'+html.escape(a['image_file'],quote=True)+'"></a>') if a.get('image_file') else ''
        triggers='; '.join(a.get('review_reasons',[])) if a['review_status']=='pending_review' else ''
        assessment=a.get('selection_review') or {}
        selection_note=' · '.join(str(assessment[k]) for k in ('sentiment','relevance','category') if assessment.get(k))
        cards[a['review_status']].append('<article><h3>'+html.escape(a.get('headline') or a['id'])+'</h3><p>'+html.escape(f"{a['publication']} · {a['section']} · page {a['page']} · {a['review_status']}")+'</p><code>'+html.escape(a['id'])+'</code><p>'+html.escape(triggers)+'</p><p>'+html.escape(selection_note)+'</p><p>'+html.escape(assessment.get('evidence',''))+'</p><p>'+html.escape(a.get('review_note',''))+'</p><a href="'+html.escape(a['page_preview'],quote=True)+'">Full page</a>'+image+'</article>')
    page='<!doctype html><meta charset="utf-8"><title>CCSU clipping review</title><style>body{font:16px system-ui;margin:32px;background:#f4f6fa;color:#172033}table{border-collapse:collapse}td,th{padding:10px;border:1px solid #bbc4d3}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:20px}article{background:white;padding:16px;border-radius:12px}img{width:100%;height:auto;margin-top:14px}code{overflow-wrap:anywhere}</style><h1>CCSU · Meerut · '+html.escape(date)+'</h1><p>Status: '+html.escape(status)+' · Delivery allowed: '+str(delivery_allowed)+'</p><table><tr><th>Newspaper</th><th>Status</th><th>Expected pages</th><th>Processed</th><th>Reason</th></tr>'+rows+'</table><ul>'+''.join(warnings)+'</ul><h2>Approved clips</h2><div class="grid">'+''.join(cards['approved'])+'</div><h2>Pending review</h2><p>Only explicit CCSU names and abbreviations create candidates. Generic university terms and Charan Singh alone do not. Verify direct CCSU involvement and complete story boundaries, photos and sidebars before approval.</p><div class="grid">'+''.join(cards['pending_review'])+'</div><details><summary>Excluded candidates ('+str(len(cards['excluded']))+')</summary><div class="grid">'+''.join(cards['excluded'])+'</div></details>'
    allowed=', '.join(selection_policy.get('allowed_sentiments',[selection_policy.get('allowed_sentiment')]))
    page=page.replace('<h2>Approved clips</h2>','<p><strong>Selection: '+html.escape(selection_policy['name'])+'</strong>. Eligible sentiment: '+html.escape(allowed)+'. Negative, mixed and venue-only coverage is excluded. Uncertain cases remain pending.</p><h2>Approved clips</h2>')
    (out/'report.html').write_text(page,encoding='utf-8')
    return result
