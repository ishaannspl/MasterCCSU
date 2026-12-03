import asyncio
import hashlib
import json
import re
from pathlib import Path
import time
from urllib.parse import urlparse

from .vendor.inext_extract import ALIASES, REVIEW_TERMS, IST, atomic_json, compact

def rules_settings(root=None):
    """Dashboard-editable rules (rules-settings.json). Defaults = the original behaviour; extra keywords are only ever ADDED."""
    try:d=json.loads((Path(root or Path(__file__).resolve().parents[1])/'rules-settings.json').read_text(encoding='utf-8-sig'))
    except Exception:d={}
    d=d if isinstance(d,dict) else {}
    pad=d.get('article_padding')
    kws=[str(k).strip() for k in d.get('extra_keywords',[]) if isinstance(k,str) and 2<=len(k.strip())<=80] if isinstance(d.get('extra_keywords'),list) else []
    cb=d.get('collage_balance') if isinstance(d.get('collage_balance'),dict) else {};clean={}
    if cb.get('mode') in ('balanced','classic'):clean['mode']=cb['mode']
    for k,lo,hi in (('vc_boost',1.0,3.0),('photo_boost',1.0,2.5),('max_share',0.10,0.40)):
        v=cb.get(k)
        if isinstance(v,(int,float)) and not isinstance(v,bool) and lo<=v<=hi:clean[k]=float(v)
    return {'vc_priority':d.get('vc_priority',True) is not False,'article_padding':pad if type(pad) is int and 0<=pad<=40 else None,'extra_keywords':kws[:50],'collage_balance':clean}

for _kw in rules_settings()['extra_keywords']:
    if _kw not in ALIASES:ALIASES.append(_kw)

CANDIDATE_SEARCH = {'id':'explicit-ccsu-only','version':1,'aliases':list(ALIASES),
                    'generic_university_terms_create_candidates':False}

NAMES = {'hindustan':'Hindustan Hindi','janwani':'Janwani','jagran':'Dainik Jagran','inext':'iNext','amarujala':'Amar Ujala','dharanews':'Dhara News'}

# Extra editions of a newspaper we already scan. Each is its own publication key (own cache/run folder, own pages),
# but it is the SAME newspaper for logos, login state and same-paper duplicate rules.
# Known editions live in editions-catalog.json; more can be added from the dashboard (pipeline-settings.json -> custom_editions).
_ROOT=Path(__file__).resolve().parents[1]
PAPER_LABELS={'amarujala':'Amar Ujala','hindustan':'Hindustan Hindi','jagran':'Dainik Jagran'}

def _read_loose(path,default):
    try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except Exception:return default

def load_editions(root=None):
    root=Path(root or _ROOT);found={}
    entries=_read_loose(root/'editions-catalog.json',[])
    entries=entries if isinstance(entries,list) else []
    custom=(_read_loose(root/'pipeline-settings.json',{}) or {}).get('custom_editions',[])
    entries=entries+(custom if isinstance(custom,list) else [])
    for e in entries:
        try:
            paper=e['paper'];slug=str(e['slug']);key=e.get('key') or paper+'-'+slug
            if paper not in PAPER_LABELS or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',slug) or key!=paper+'-'+slug:continue
            if paper=='jagran' and not isinstance(e.get('eid'),int):continue
            label=str(e.get('name') or slug.replace('-',' ').title())[:40]
            found[key]={'family':paper,'edition':label,'slug':slug,'name':PAPER_LABELS[paper]+' ('+label+')',**({'eid':e['eid']} if 'eid' in e else {})}
        except (KeyError,TypeError):continue
    # the three Ghaziabad editions work even if the catalog file is missing
    for k,(p,eid) in {'amarujala-ghaziabad':('amarujala',None),'hindustan-ghaziabad':('hindustan',None),'jagran-ghaziabad':('jagran',242)}.items():
        found.setdefault(k,{'family':p,'edition':'Ghaziabad','slug':'ghaziabad','name':PAPER_LABELS[p]+' (Ghaziabad)',**({'eid':eid} if eid else {})})
    return found

EDITIONS=load_editions()

def family(key):
    return EDITIONS.get(key, {}).get('family', key)

def edition_name(key):
    return EDITIONS.get(key, {}).get('edition', 'Meerut')

def paper_name(key):
    return EDITIONS[key]['name'] if key in EDITIONS else NAMES[key]

def pipeline_settings(root):
    """Dashboard-editable switches (pipeline-settings.json). 'disabled' newspapers are not downloaded at all; 'optional'
    newspapers are scanned but can never block the collage (a failed download or a pending review there is only a warning).
    Without the file the extra editions are optional and nothing is disabled."""
    try:d=json.loads((Path(root)/'pipeline-settings.json').read_text(encoding='utf-8-sig'))
    except Exception:d={}
    if not isinstance(d,dict):d={}
    pick=lambda v:[str(k) for k in v] if isinstance(v,list) else []
    return {'disabled':pick(d.get('disabled')),'editions_on':pick(d.get('editions_on')),'optional':pick(d['optional']) if 'optional' in d else list(EDITIONS)}

def page_size_points(root,date,pub,section,page):
    """(width,height) in points of a cached source page, or None when it cannot be found."""
    try:
        cache=Path(root)/'.cache'/pub/date;n=int(page)
        pdf=cache/f'page-{n:02d}.pdf'
        if pdf.exists():
            import pymupdf
            with pymupdf.open(pdf) as d:return float(d[0].rect.width),float(d[0].rect.height)
        img=cache/f'{section}-{n:02d}.jpg'  # Amar Ujala pages are 180 dpi images
        if img.exists():
            from PIL import Image
            with Image.open(img) as im:return im.width*72/180.0,im.height*72/180.0
    except Exception:return None
    return None

def clamp_box(box,size,tol=12.0):
    """Pull a box that overshoots the page edge by at most tol points back inside the page. Bigger overshoots are returned unchanged."""
    try:
        if not size or len(box)!=4:return list(box)
        pw,ph=size;x0,y0,x1,y1=[float(v) for v in box]
    except (TypeError,ValueError):return list(box)
    over=max(-x0,-y0,x1-pw,y1-ph)
    if over<=0 or over>tol:return [float(v) for v in box]
    return [round(max(0.0,x0),2),round(max(0.0,y0),2),int(min(pw,x1)*100)/100.0,int(min(ph,y1)*100)/100.0]

def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def aliases_in(text):
    value=compact(text)
    return [a for a in ALIASES if compact(a) in value]

def terms_in(text):
    value=compact(text)
    return [a for a in REVIEW_TERMS if compact(a) in value]

def union_boxes(boxes):
    if not boxes: raise ValueError('No article rectangles')
    return [min(b[0] for b in boxes),min(b[1] for b in boxes),max(b[2] for b in boxes),max(b[3] for b in boxes)]

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def require_date(actual, expected):
    if str(actual)[:10] != expected:
        raise RuntimeError(f'Edition date mismatch: requested {expected}, got {actual}')

def validate_pages(items, total):
    numbers=[int(i['page']) for i in items]
    if len(numbers)!=total or set(numbers)!=set(range(1,total+1)):
        raise RuntimeError('Missing, duplicate or unexpected edition pages')

class Fetch:
    """One sequential request stream per publisher; stop on denied access."""
    def __init__(self,context,interval):
        self.context=context; self.interval=max(1,float(interval)); self.last=0; self.denied=False

    async def get(self,url,**kwargs):
        if self.denied: raise PermissionError('Publisher access denied earlier in this run')
        for attempt in range(3):
            await asyncio.sleep(max(0,self.interval-(time.monotonic()-self.last)))
            self.last=time.monotonic()
            res=await self.context.request.get(url,timeout=60000,**kwargs)
            if res.status in (401,403):
                self.denied=True
                raise PermissionError(f'Publisher denied access ({res.status})')
            if res.status==429 or res.status>=500:
                if attempt==2: raise RuntimeError(f'Publisher temporarily unavailable ({res.status})')
                await asyncio.sleep(2**attempt);continue
            if not res.ok: raise RuntimeError(f'Publisher resource unavailable ({res.status})')
            return res

    async def json(self,url,path,**kwargs):
        if Path(path).exists(): return read_json(path)
        res=await self.get(url,**kwargs);data=await res.json()
        atomic_json(Path(path),data)
        return data

    async def pdf(self,url,path,**kwargs):
        path=Path(path)
        if path.exists(): return
        raw=await (await self.get(url,**kwargs)).body()
        if not raw.startswith(b'%PDF'): raise RuntimeError('Expected PDF; received HTML or a login response')
        path.write_bytes(raw)

def safe_error(exc):
    # Browser errors can contain URLs with session parameters. Keep reports short.
    if isinstance(exc, PermissionError): return str(exc)
    message=str(exc).splitlines()[0]
    if 'http' in message: return type(exc).__name__+': publisher navigation/request failed'
    return message[:240]
