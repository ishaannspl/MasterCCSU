import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import time

from playwright.async_api import async_playwright
from .adapters import collect_one,ADAPTERS
from .common import IST,read_json,atomic_json,digest,union_boxes,pipeline_settings,EDITIONS
from .engine import scan_all,summarize,OcrPrewarm
from .daily import collect_with_retries
from .inspection import review_packet,make_proof
from .collage import build_collage,approve_collage
from .handoff import export_handoff
from .selection import POLICY_PATH,CATEGORIES,SENTIMENTS,RELEVANCE,load_policy,make_assessment,assessment_problem
from .articles import validate_duplicate_targets
from .component_map import build_component_maps
from .mapping_trace import verify_mapping

ROOT=Path(__file__).resolve().parents[1]

def resolve_ocr_workers(value,logical_cpu_count=None):
    if value=='auto':
        detected=logical_cpu_count if logical_cpu_count is not None else os.cpu_count()
        return min(4,max(1,(detected or 2)//2))
    try:workers=int(value)
    except (TypeError,ValueError) as exc:raise ValueError('OCR workers must be auto or an integer from one to four') from exc
    if not 1<=workers<=4:raise ValueError('Use one to four local OCR workers')
    return workers

@contextmanager
def run_lock(cache,date):
    lock=cache/'locks'/(date+'.lock');lock.parent.mkdir(parents=True,exist_ok=True)
    fd=None
    for attempt in range(2):
        try:
            fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
            break
        except FileExistsError:
            if attempt==0:
                try:
                    data=json.loads(lock.read_text(encoding='utf-8'))
                    pid=data.get('pid')
                    alive=False
                    if pid:
                        if os.name=='nt':
                            import ctypes
                            h=ctypes.windll.kernel32.OpenProcess(0x00100000,False,pid)
                            if h:
                                ctypes.windll.kernel32.CloseHandle(h)
                                alive=True
                        else:
                            os.kill(pid,0)
                            alive=True
                    if not alive:
                        lock.unlink(missing_ok=True)
                        continue
                except Exception:
                    pass
            raise RuntimeError('A run lock already exists for this date. Check whether its process is still running before removing a stale lock.')
    try:
        with os.fdopen(fd,'w') as f:json.dump({'pid':os.getpid(),'date':date},f)
        yield
    finally:lock.unlink(missing_ok=True)

def load_config(path):
    path=Path(path).resolve();cfg=read_json(path);base=path.parent
    for key in ('cache','output'):cfg[key]=str((base/cfg[key]).resolve())
    cfg['states']={k:str((base/v).resolve()) for k,v in cfg.get('states',{}).items()}
    cfg['selection_policy_data']=load_policy((base/cfg['selection_policy']).resolve() if cfg.get('selection_policy') else POLICY_PATH)
    if cfg.get('edition')!='Meerut':raise ValueError('Only Meerut adapters are implemented')
    cfg['ocr_workers']=resolve_ocr_workers(cfg.get('ocr_workers',2))
    extra=pipeline_settings(ROOT)['editions_on']
    cfg['publications']=cfg['publications']+[k for k in extra if k in EDITIONS and k in ADAPTERS and k not in cfg['publications']]
    if not set(cfg['publications'])<=ADAPTERS.keys():raise ValueError('Unknown configured publication')
    st=pipeline_settings(ROOT)
    cfg['optional']=[k for k in st['optional'] if k in cfg['publications']]
    cfg['publications']=[k for k in cfg['publications'] if k not in set(st['disabled'])]
    if not cfg['publications']:raise ValueError('Every newspaper is switched off in the dashboard settings')
    if float(cfg.get('request_interval_seconds',1.5))<1:raise ValueError('Publisher request interval must be at least one second')
    if not os.environ.get('INEXT_OCR_MODULE'):
        for module in (ROOT/'node_modules/tesseract.js',ROOT.parent/'inext-extractor/node_modules/tesseract.js',Path('D:/cssu-final-deploy/node_modules/tesseract.js')):
            if module.exists():os.environ['INEXT_OCR_MODULE']=str(module);break
    if (ROOT/'.runtime.json').exists():cfg['node']=read_json(ROOT/'.runtime.json')['node']
    return cfg

async def execute(args,cfg):
    started=time.perf_counter();cache=Path(cfg['cache']);out=Path(cfg['output'])/args.date
    out.mkdir(parents=True,exist_ok=True)
    selected=args.publications or cfg['publications']
    if len(selected)!=len(set(selected)):raise ValueError('Duplicate publications requested')
    if args.command=='map-components':
        targets=None
        if args.id:
            targets=[c for c in read_json(out/'manifest.json')['candidates'] if c['id']==args.id]
            if not targets:raise ValueError('Candidate ID not found for mapping')
        result=await build_component_maps(out,cache,cfg,args.layout_backend,targets)
        print(json.dumps({'pages_mapped':len(result['pages']),'failures':len(result['failures'])}),flush=True)
        return 2 if result['failures'] else 0
    if args.command=='verify-mapping':
        result=verify_mapping(out,cache,cfg['selection_policy_data'],args.collage_config,args.ranking_file)
        print(json.dumps({'date':args.date,'source_crops_verified':result['source_crops_verified'],
                          'collage_pixels_verified':result['collage_pixels_verified'],'articles':len(result['articles'])}),flush=True)
        return 0
    if args.command=='handoff':
        path,result=export_handoff(out,cfg['selection_policy_data'],args.collage_config,args.handoff_dir)
        print(json.dumps({'date':result['date'],'status':result['status'],
                         'handoff_file':str(path),'article_count':result['article_count'],
                         'files':result['files'],'external_delivery_performed':False},ensure_ascii=False),flush=True)
        return 0
    if args.command in ('collage','collage-approve'):
        if args.command=='collage':
            result=build_collage(out,cfg['selection_policy_data'],args.collage_config,args.ranking_file)
        else:
            result=approve_collage(out,cfg['selection_policy_data'],args.image_sha256,args.note,args.collage_config,args.collage_page)
        print(json.dumps({k:result[k] for k in ('date','status','canvas','posting_allowed')}|
                         {'selected_articles':len(result.get('selected',[])),'collage_pages':len(result.get('pages',[])),
                          'omitted_for_space':len(result.get('omitted',[])),
                          'image_file':result.get('image_file'),'image_sha256':result.get('image_sha256'),
                          'layout_metrics':{k:result.get('layout',{}).get(k) for k in ('image_occupancy','min_body_text_pixels','hero_fraction')}},ensure_ascii=False),flush=True)
        return 0 if result['status']=='approved' else 2 if result['status']=='reviewed_preview_incomplete_coverage' else 3
    if args.command=='proof':
        print(json.dumps(make_proof(out,cache,args.id,args.bbox),ensure_ascii=False),flush=True)
        return 0
    if args.command=='review':
        summary=read_json(out/'manifest.json')
        candidate=next((a for a in summary['candidates'] if a['id']==args.id),None)
        if not candidate and args.id.startswith('page:'):
            for key in cfg['publications']:
                manifest=out/key/'manifest.json'
                if manifest.exists():
                    candidate=next((p for p in read_json(manifest)['pages'] if p.get('review_id')==args.id and p['status']=='processed'),None)
                    if candidate:break
        if not candidate:raise ValueError('Candidate ID not found in this dated run')
        if args.duplicate_of:
            if args.decision!='reject':raise ValueError('Only a rejected repeated capture can be marked duplicate')
            targets=[next((c for c in summary['candidates'] if c['id']==cid),None) for cid in args.duplicate_of]
            if any(t is None for t in targets):raise ValueError('Retained duplicate target not found')
            validate_duplicate_targets(candidate,targets)
        path=out/'decisions.json';decisions=read_json(path) if path.exists() else {}
        decisions[args.id]={'decision':args.decision,'source_sha256':candidate['source_sha256'],
                            'note':args.note,'reviewed_at':datetime.now(IST).isoformat()}
        if args.duplicate_of:decisions[args.id]['duplicate_of']=args.duplicate_of
        if args.bbox or candidate.get('crop_bbox_points'):
            decisions[args.id]['bbox_points']=args.bbox or candidate['crop_bbox_points']
        if args.part:
            decisions[args.id]['parts_points']=args.part
            decisions[args.id]['bbox_points']=union_boxes(args.part)
        if args.parts_layout:
            if not args.part:raise ValueError('A component layout requires reviewed source parts')
            decisions[args.id].update(parts_layout=args.parts_layout,parts_width_points=args.parts_width_points)
        if args.headline:decisions[args.id]['headline']=args.headline
        if args.kind:decisions[args.id]['kind']=args.kind
        if not args.id.startswith('page:') and args.decision=='accept':
            decision=decisions[args.id]
            assessment=make_assessment(cfg['selection_policy_data'],decision,sentiment=args.sentiment,
                relevance=args.relevance,category=args.category,adverse_context=args.adverse_context,
                evidence=args.selection_evidence,complete_article_checked=args.complete_article_reviewed)
            problem=assessment_problem(cfg['selection_policy_data'],assessment,decision['source_sha256'],
                                       decision.get('bbox_points'),decision.get('parts_points'),decision.get('parts_layout'),decision.get('parts_width_points'))
            if problem:raise ValueError(problem)
            decision['selection_review']=assessment
        atomic_json(path,decisions)
        print('Saved review decision. Replay with run --offline to regenerate reviewed clips and manifest.')
        return 0
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(channel=cfg['browser_channel'],headless=True)
        try:
            prewarm=None
            if args.command=='daily' and not args.offline and cfg.get('ocr_prewarm',True) is not False:
                try:
                    prewarm=OcrPrewarm(cache,out,cfg);prewarm.start()
                except Exception:prewarm=None
            async def one(key):
                rec=await collect_one(browser,key,args.date,cache,cfg,args.offline)
                atomic_json(out/key/'collection.json',rec)
                print(f"COLLECT RESULT {key}: {rec['status']} ({len(rec['pages'])} pages)",flush=True)
                if prewarm is not None:prewarm.submit(rec)
                return rec
            if args.command=='daily' and not args.offline:
                cutoff=datetime.strptime(args.date+' '+args.collection_cutoff,'%Y-%m-%d %H:%M').replace(tzinfo=IST) if args.collection_cutoff else None
                collections=await collect_with_retries(one,selected,args.date,out/'daily-status.json',
                    max_attempts=args.max_attempts,retry_delay=args.retry_delay_seconds,cutoff=cutoff,no_retry=cfg.get('optional',[]))
            else:collections=await asyncio.gather(*(one(key) for key in selected))
        finally:
            if prewarm is not None:await prewarm.finish()
            await browser.close()
    if args.command=='collect':
        atomic_json(out/'collection-summary.json',collections)
        return 0 if all(r['status']=='collected' for r in collections) else 2
    decisions=read_json(out/'decisions.json') if (out/'decisions.json').exists() else {}
    reports=await scan_all(collections,cache,out,cfg,decisions)
    result=summarize(reports,out,args.date,full_scope=set(selected)==set(cfg['publications']),selection_policy=cfg['selection_policy_data'],optional=cfg.get('optional',[]))
    result['scope']='all_configured_publications' if set(selected)==set(cfg['publications']) else 'selected_publications'
    for _fp in result.get('failed_pages',[]):
        print(f"WARNING page failed: {_fp['publication']} {_fp['section']} p{_fp['page']}: {_fp.get('error')} - the stories on this page are NOT in the collage",flush=True)
    result['ocr_workers']=cfg['ocr_workers']
    result['ocr_timing_schema_version']=1
    result['configured_publications']=cfg['publications'];result['requested_publications']=selected
    result['started_for_date']=args.date;result['finished_at']=datetime.now(IST).isoformat()
    result['elapsed_seconds']=round(time.perf_counter()-started,2);result['offline']=args.offline
    if result['scope']!='all_configured_publications':
        result['delivery_allowed']=False
        ready=read_json(out/'ready-clips.json');ready['delivery_allowed']=False;ready['scope']=result['scope'];atomic_json(out/'ready-clips.json',ready)
    atomic_json(out/'manifest.json',result)
    review_packet(out,cache,collections)
    if args.command=='daily':
        status_path=out/'daily-status.json'
        daily=read_json(status_path) if status_path.exists() else {'date':args.date,'attempts':[]}
        daily.update(stage='finished',status=result['status'],counts=result['counts'],
                     selection_policy=result['selection_policy'],
                     delivery_allowed=result['delivery_allowed'],finished_at=result['finished_at'],
                     elapsed_seconds=result['elapsed_seconds'],offline=args.offline)
        atomic_json(status_path,daily)
    print(json.dumps({k:result[k] for k in ('date','status','scope','counts','delivery_allowed','elapsed_seconds')}),flush=True)
    code={'complete':0,'needs_review':3,'incomplete':2}[result['status']]
    return code

def main():
    parser=argparse.ArgumentParser(description='Daily CCSU clipping for five Meerut newspapers. No group sending or scheduling.')
    parser.add_argument('command',choices=['run','daily','collect','review','map-components','verify-mapping','proof','collage','collage-approve','handoff'])
    parser.add_argument('--config',default=str(ROOT/'config.json'))
    parser.add_argument('--date',default=datetime.now(IST).strftime('%Y-%m-%d'))
    parser.add_argument('--publications',nargs='+',choices=list(ADAPTERS))
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--layout-backend',choices=['ocr','paddle'],default='ocr')
    parser.add_argument('--max-attempts',type=int,default=4)
    parser.add_argument('--retry-delay-seconds',type=float,default=300)
    parser.add_argument('--collection-cutoff',help='Daily retry cutoff in Indian time, HH:MM; initial attempt always runs')
    parser.add_argument('--id')
    parser.add_argument('--decision',choices=['accept','reject'])
    parser.add_argument('--note',default='')
    parser.add_argument('--collage-config',default=str(ROOT/'collage-config.json'))
    parser.add_argument('--ranking-file',help='Reviewed per-article ranking and detail rectangles; defaults to dated collage-review.json')
    parser.add_argument('--handoff-dir',help='Local handoff output folder; defaults to runs/DATE/delivery. Does not send anything.')
    parser.add_argument('--image-sha256',help='Exact inspected collage preview hash for collage-approve')
    parser.add_argument('--collage-page',type=int,help='Exact page number being visually approved in a multi-page collage')
    parser.add_argument('--parts-layout',choices=['source','reading_order'])
    parser.add_argument('--parts-width-points',type=float,help='Reviewed output column width for complete source components in reading order')
    parser.add_argument('--headline')
    parser.add_argument('--duplicate-of',nargs='+',help='Retained complete clipping IDs from the same newspaper and date only')
    parser.add_argument('--kind',choices=['article','event_listing'])
    parser.add_argument('--sentiment',choices=SENTIMENTS)
    parser.add_argument('--relevance',choices=RELEVANCE)
    parser.add_argument('--category',choices=CATEGORIES)
    parser.add_argument('--adverse-context',choices=['none','present','uncertain'])
    parser.add_argument('--selection-evidence',default='',help='Evidence of article sentiment and direct CCSU involvement')
    parser.add_argument('--complete-article-reviewed',action='store_true')
    parser.add_argument('--bbox',type=float,nargs=4,metavar=('LEFT','TOP','RIGHT','BOTTOM'))
    parser.add_argument('--part',type=float,nargs=4,action='append',metavar=('LEFT','TOP','RIGHT','BOTTOM'),help='Repeat for an irregular story footprint; retain source positions and blank unselected neighbors')
    args=parser.parse_args()
    datetime.strptime(args.date,'%Y-%m-%d')
    if args.command=='review' and (not args.id or not args.decision):parser.error('Review needs --id and --decision')
    if args.command=='proof' and not args.id:parser.error('Proof needs --id')
    cfg=load_config(args.config)
    with run_lock(Path(cfg['cache']),args.date):return asyncio.run(execute(args,cfg))

if __name__=='__main__':raise SystemExit(main())
