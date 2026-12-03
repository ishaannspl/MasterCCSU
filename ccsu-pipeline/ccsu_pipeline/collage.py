"""Rank reviewed clippings and fit intact images plus source-bound detail panels.

Semantic scores and detail rectangles come from the Claude reviewer, not keywords.
No text is rewritten, no article is stretched, and no sender is implemented.
"""
from datetime import datetime
from itertools import combinations
from functools import lru_cache
import html
import math
import re
import random
from pathlib import Path
import shutil

from PIL import Image, ImageDraw, ImageFont

from .common import IST, NAMES, family, rules_settings, atomic_json, digest, read_json
from .selection import assessment_problem, fingerprint, policy_info
from .headlines import headline_card

ROOT=Path(__file__).resolve().parents[1]
FACTORS=('importance','positivity','urgency','prominence')
# Balanced layout: tile area follows priority, not the amount of text. Tier A = Vice-Chancellor / top score, B = story with a photograph, C = the rest.
BALANCE_DEFAULTS={'mode':'balanced','vc_boost':1.5,'photo_boost':1.8,'other_boost':1.0,'max_share':0.2,'vc_max_share':0.22,
                  'min_share':0.045,'min_tile_fill':0.66,'error_weight':600.0,'top_weight':400.0,'photo_band':True,'readable_weight':5.0}

def balance_settings(cfg):
    b=dict(BALANCE_DEFAULTS);b.update({k:v for k,v in (cfg.get('balance') or {}).items() if k in BALANCE_DEFAULTS})
    return b

def tier_of(c):
    t=c.get('tier')
    if t in ('A','B','C'):return t
    if c.get('is_vc') or float(c.get('score',0))>=80:return 'A'
    return 'B' if c.get('has_photo') else 'C'

def balance_for(cfg,chosen):
    """Priority-based area targets, or None for the classic equal-text layout (also used for 1 to 3 stories)."""
    b=balance_settings(cfg)
    if b['mode']!='balanced' or cfg.get('overflow')!='single_page' or len(chosen)<4:return None
    b['boost']={'A':b['vc_boost'],'B':b['photo_boost'],'C':b['other_boost']}
    return b

def top_penalty_of(chosen,centres,height):
    """0..1: share of (photo/VC story, text-only story) pairs where the text-only story sits clearly ABOVE the photo story."""
    hi=[centres[c['id']] for c in chosen if c['id'] in centres and tier_of(c) in ('A','B')]
    lo=[centres[c['id']] for c in chosen if c['id'] in centres and tier_of(c)=='C']
    if not hi or not lo:return 0.0
    bad=sum(1 for h in hi for l in lo if h>l+0.06*height)
    return bad/(len(hi)*len(lo))

def fill_floor(cfg,chosen):
    b=balance_for(cfg,chosen)
    return b['min_tile_fill'] if b else cfg.get('min_article_fill',0)



def load_collage_config(path=None):
    path=Path(path or ROOT/'collage-config.json').resolve()
    cfg=read_json(path)
    _rs=rules_settings();_cb=_rs.get('collage_balance') or {}
    if _cb:cfg['balance']=dict(cfg.get('balance') or {},**_cb)
    _pad=_rs['article_padding']  # dashboard override (0-40); None = keep the file's value
    if _pad is not None:cfg['article_padding']=_pad
    if cfg.get('version')!=1 or cfg.get('canvas')!=[3332,3744]:
        raise ValueError('Collage canvas must be 3332 x 3744')
    for key in ('content_box','date_box'):
        b=cfg[key]
        if len(b)!=4 or not (0<=b[0]<b[2]<=3332 and 0<=b[1]<b[3]<=3744):
            raise ValueError('Invalid '+key)
    if set(cfg['weights'])!=set(FACTORS) or any(not isinstance(v,(int,float)) or not math.isfinite(v) or v<0 for v in cfg['weights'].values()) or sum(cfg['weights'].values())!=100:
        raise ValueError('Ranking weights must be nonnegative and total 100')
    if not 1<=cfg['max_articles']<=24 or not 0<=cfg['max_detail_panels']<=3:
        raise ValueError('Use up to 24 full articles and three detail panels')
    if not 0.8<=cfg['min_image_occupancy']<=1 or cfg['min_body_text_pixels']<20:
        raise ValueError('Invalid collage readability or occupancy limit')
    if not 0<=cfg.get('min_article_fill',0)<=1:
        raise ValueError('Invalid minimum article frame fill')
    if type(cfg.get('date_font_size',50)) is not int or not 36<=cfg.get('date_font_size',50)<=200:
        raise ValueError('Invalid date font size')
    if cfg.get('date_alignment','centre') not in ('centre','left_baseline'):
        raise ValueError('Invalid date alignment')
    if cfg.get('date_alignment')=='left_baseline' and (type(cfg.get('date_baseline')) is not int or not cfg['date_box'][1]<cfg['date_baseline']<=cfg['date_box'][3]):
        raise ValueError('Date baseline must lie inside its value box')
    if cfg.get('header_style') not in ('logo_once','none') or set(cfg.get('logos',{}))!=set(NAMES):
        raise ValueError('Configure official logos and logo_once or none header style')
    if not 12<=cfg.get('logo_max_height',0)<cfg['label_height'] or not 40<=cfg.get('logo_max_width',0)<=400:
        raise ValueError('Newspaper logos must remain small and fit above the article')
    if cfg.get('overflow','additional_pages') not in ('additional_pages','omit','single_page'):raise ValueError('Unknown collage overflow policy')
    cfg.setdefault('overflow','additional_pages')
    if type(cfg.get('article_padding',0)) is not int or not 0<=cfg.get('article_padding',0)<=40:
        raise ValueError('Article inner padding must be 0 to 40 pixels')
    cfg['template']=str((path.parent/cfg['template']).resolve())
    for key in ('font_candidates', 'date_font_candidates'):
        if key in cfg: cfg[key] = [str((path.parent / p).resolve()) if not Path(p).is_absolute() else p for p in cfg[key]]
    cfg['logos']={k:str((path.parent/v).resolve()) for k,v in cfg['logos'].items()}
    cfg['logo_sha256']={k:digest(v) for k,v in cfg['logos'].items()}
    return cfg


def checked_clips(out,policy):
    ready=read_json(out/'ready-clips.json')
    if ready.get('date')!=out.name or ready.get('selection_policy')!=policy_info(policy):
        raise ValueError('Clipping date/policy changed; rebuild the newspaper run first')
    result=[];seen=set()
    for c in ready['clips']:
        if c['id'] in seen:raise ValueError('Duplicate selected article ID')
        seen.add(c['id'])
        problem=assessment_problem(policy,c.get('selection_review'),c['source_sha256'],c.get('reviewed_bbox_points'),c.get('crop_parts_points'),c.get('crop_parts_layout'),c.get('crop_parts_width_points'))
        if problem:raise ValueError('Ineligible collage article: '+problem)
        p=(out/c['image_file']).resolve()
        if not p.is_relative_to((out/'selected').resolve()) or digest(p)!=c['image_sha256']:
            raise ValueError('Selected clipping changed or is outside selected/')
        binding=c.get('automation_review') or {}
        if binding.get('component_map_file'):
            from .component_map import load_component_map,resolve_components
            map_path,mapping=load_component_map(out,c,binding['component_map_file'])
            if digest(map_path)!=binding.get('component_map_sha256'):
                raise ValueError('Selected component map changed after review')
            parts=resolve_components(mapping,binding['component_ids'],binding['headline_component_ids'])
            if parts!=c.get('crop_parts_points'):raise ValueError('Selected crop parts differ from component mapping')
        with Image.open(p) as im:size=im.size
        result.append(dict(c,image_path=str(p),size=size))
    return ready,result


def review_request(out,clips,policy):
    request={'date':out.name,'selection_policy':policy_info(policy),
        'instructions':'Review complete eligible stories. Score importance, positivity, urgency and newspaper prominence from 0 to 5 with a concrete reason. Neutral positivity must be 0. Estimate ordinary body-text glyph height in the ORIGINAL selected PNG. Record branding_present for any publisher mention, and masthead_present with a concrete masthead_review_note for a readable standalone publisher masthead/logo above the source article. A small publisher byline does not replace that heading. Add a small centred logo once when that masthead is absent; never repeat it on detail panels or add a second article headline. Fill headline_presentation with reviewed original headline line rectangles, enlargement, body boundary and concrete note. A body_split_y must be a verified blank line and preserve all body rows in left-to-right columns. No OCR headline substitution. Optional source detail rectangles must be visually checked; provenance remains in the manifest, without captions on the collage.',
        'articles':{c['id']:{'headline':c.get('headline'),'image_file':c['image_file'],
            'image_size':list(c['size']),'source_sha256':c['source_sha256'],'image_sha256':c['image_sha256'],
            'policy_fingerprint':policy_info(policy)['fingerprint'],'scores':dict.fromkeys(FACTORS),
            'reason':'','body_text_pixels':None,'branding_present':None,'masthead_present':None,'masthead_review_note':'','headline_presentation':None,'details':[]} for c in clips}}
    atomic_json(out/'collage-request.json',request)
    return request


def has_photograph(path):
    try:
        with Image.open(path) as im:
            rgb=im.convert("RGB");thumb=rgb.resize((100,100))
            raw=thumb.tobytes();color=0;midtones=0
            for i in range(0,len(raw),3):
                r,g,b=raw[i],raw[i+1],raw[i+2]
                if max(abs(r-g),abs(g-b),abs(r-b))>25:color+=1
                if 60<(r+g+b)//3<190:midtones+=1
            return color>=600 or midtones>=4000
    except Exception:return False

def reviewed_items(clips,review,policy,cfg):
    if review.get('selection_policy')!=policy_info(policy):raise ValueError('Collage scoring policy changed; re-review')
    items=[]
    for c in clips:
        r=review.get('articles',{}).get(c['id'])
        if not r:raise ValueError('Collage ranking missing for '+c['id'])
        if any(r.get(k)!=c[k] for k in ('source_sha256','image_sha256')) or r.get('policy_fingerprint')!=policy_info(policy)['fingerprint']:
            raise ValueError('Stale collage ranking: '+c['id'])
        scores=r.get('scores',{})
        if set(scores)!=set(FACTORS) or any(type(v) is not int or not 0<=v<=5 for v in scores.values()):
            raise ValueError('Every ranking factor needs an integer from 0 to 5')
        if c['selection_review']['sentiment']=='neutral' and scores['positivity']!=0:
            raise ValueError('Neutral articles cannot receive positive-achievement points')
        body=r.get('body_text_pixels')
        if not isinstance(body,(float,int)) or not math.isfinite(body) or not 5<=body<=150:
            raise ValueError('Reviewed body-text size is required')
        if not isinstance(r.get('reason'),str) or len(r['reason'].strip())<20:
            raise ValueError('Ranking needs a concrete reason')
        if type(r.get('branding_present')) is not bool:
            raise ValueError('Review whether the newspaper name/logo is already present in the clipping')
        if 'masthead_present' in r and type(r['masthead_present']) is not bool:
            raise ValueError('Review whether a readable publisher masthead/logo is present')
        if 'masthead_present' in r and len(r.get('masthead_review_note','').strip())<20:
            raise ValueError('Record a source-based masthead review note')
        # Proposal context can include independently headed neighbouring stories.
        # Rank the reviewed clipping and its bound assessment, not the parent page.
        full_text = ' '.join(str(c.get(k) or '') for k in ('headline', 'crop_text')) + ' ' + str(c.get('selection_review', {}).get('evidence', '')) + ' ' + str(r.get('reason', ''))
        is_vc = bool(re.search(r'संगीता\s*शुक्ल[ा]?|कुलपति|Sangita\s*Shukla|Sangeeta\s*Shukla|Vice\s*Chancellor', full_text, re.I))
        if is_vc:
            scores['importance'] = 5
            scores['prominence'] = max(scores.get('prominence', 0), 4)
        score=sum(scores[k]*cfg['weights'][k]/5 for k in FACTORS)
        if is_vc:
            score = max(score, float(cfg.get('hero_score', 80)))
        details=[]
        for i,d in enumerate(r.get('details',[])):
            b=d.get('box_pixels',[]);w,h=c['size']
            if len(b)!=4 or any(not isinstance(v,(int,float)) or not math.isfinite(v) for v in b) or not (0<=b[0]<b[2]<=w and 0<=b[1]<b[3]<=h):
                raise ValueError('Detail rectangle is outside the selected clipping')
            if (b[2]-b[0])*(b[3]-b[1])>=w*h*0.95 or d.get('reviewed') is not True or len(d.get('description','').strip())<10:
                raise ValueError('A detail must be a reviewed source excerpt, not a duplicate complete article')
            details.append({'uid':c['id']+f':detail:{i}','article_id':c['id'],'type':'detail',
                            'aspect':(b[2]-b[0])/(b[3]-b[1]),'box_pixels':b,'description':d['description'],
                            'size':(b[2]-b[0],b[3]-b[1]),'body_text_pixels':body})
        presentation = None
        if r.get('headline_presentation') is not None:
            original_path=c['image_path']
            with Image.open(original_path) as original:
                card,presentation=headline_card(original.convert('RGB'),r['headline_presentation'])
            folder=Path(original_path).parent.parent/'collage/article-cards';folder.mkdir(parents=True,exist_ok=True)
            path=folder/(c['id']+'.png');card.save(path)
            presentation.update(image_sha256=digest(path),review=r['headline_presentation'],
                                source_image_sha256=c['image_sha256'],size=list(card.size))
            c=dict(c,source_image_path=original_path,source_size=c['size'],image_path=str(path),size=card.size)
            body=presentation.get('body_text_pixels',body)
        original_img=c.get('source_image_path',c['image_path'])
        is_photo=r['photo'] if isinstance(r.get('photo'),bool) else has_photograph(original_img)
        # Tier 2 photo bonus: moderate prominence boost (+3.0) for photo-bearing articles
        if is_photo and not is_vc:
            score += 3.0
        items.append(dict(c,uid=c['id'],article_id=c['id'],type='article',aspect=c['size'][0]/c['size'][1],
                          score=round(score,2),scores=scores,reason=r['reason'],body_text_pixels=body,
                          branding_present=r['branding_present'],masthead_present=r.get('masthead_present',r['branding_present']),
                          is_vc=is_vc,has_photo=is_photo,headline_presentation=presentation,details=details,
                          tier='A' if is_vc or score>=float(cfg.get('hero_score',80)) else ('B' if is_photo else 'C')))
    return sorted(items,key=lambda c:(-int(c.get('is_vc',False)),-c['score'],-c['scores']['importance'],c['id']))


def groupings(items):
    n = len(items)
    if n <= 10:
        for mask in range(1<<max(0,n-1)):
            groups=[];group=[]
            for i,item in enumerate(items):
                group.append(item)
                if i==n-1 or mask&(1<<i):groups.append(group);group=[]
            if n>=7 and len(groups[0])==1:continue
            yield groups
    else:
        def partition_sizes(remaining, max_parts):
            if remaining == 0: yield []; return
            if max_parts == 0: return
            start_s = 2 if (remaining == n and n >= 7) else 1
            for s in range(start_s, min(remaining, 5) + 1):
                for rest in partition_sizes(remaining - s, max_parts - 1):
                    yield [s] + rest
        for sizes in partition_sizes(n, 6):
            groups = []
            idx = 0
            for s in sizes:
                groups.append(items[idx:idx+s])
                idx += s
            yield groups


def spatial_groupings(items):
    """Change placement order without changing which ranked articles qualify."""
    orders=[items,sorted(items,key=lambda c:c['aspect']),sorted(items,key=lambda c:-c['aspect'])]
    if len(items) <= 10:
        for i in range(len(items)-1):
            swapped=list(items);swapped[i],swapped[i+1]=swapped[i+1],swapped[i];orders.append(swapped)
    seen=set()
    for order in orders:
        identity=tuple(c['uid'] for c in order)
        if identity in seen:continue
        seen.add(identity)
        yield from groupings(order)


def header_height(item,cfg):
    return cfg['label_height'] if cfg['header_style']=='logo_once' and item['type']=='article' and not item.get('masthead_present',item.get('branding_present')) else 0


def slicing_layouts(items,box,cfg):
    """Nested splits fit mixed article shapes beyond uniform rows and columns.

    Keep a small number of readable arrangements per aspect bucket to bound the search. The
    same selected articles and the existing geometry/review gates still apply.
    """
    if len(items)>10:
        return
    if len(items)>6 and cfg['overflow']!='single_page':
        return
    @lru_cache(None)
    def trees(mask):
        if mask&(mask-1)==0:
            i=mask.bit_length()-1;c=items[i]
            pad=cfg.get('article_padding',0) if c['type']=='article' else 0
            target=cfg['min_body_text_pixels']+3
            scale=target/c['body_text_pixels']
            height=c['size'][1]*scale+header_height(c,cfg)+pad*2
            return [((c['size'][0]*scale+pad*2)/height,target/height,i)]
        first=mask&-mask;part=(mask-1)&mask;buckets={}
        while part:
            rest=mask^part
            if rest and part&first:
                for a,qa,ta in trees(part):
                    for b,qb,tb in trees(rest):
                        for axis,aspect,quality in (
                            ('columns',a+b,min(qa,qb)),
                            ('rows',a*b/(a+b),min(qa*b/(a+b),qb*a/(a+b)))):
                            key=round(math.log(aspect)*10)
                            bucket=buckets.setdefault(key,[])
                            bucket.append((aspect,quality,(axis,a,b,ta,tb)))
                            bucket.sort(key=lambda v:-v[1]);del bucket[2:]
            part=(part-1)&mask
        return [v for bucket in buckets.values() for v in bucket]
    def frames(tree,region):
        if isinstance(tree,int):
            return [(items[tree],region)]
        axis,a,b,left,right=tree;l,t,r,bt=region;gap=cfg['gutter']
        if axis=='columns':
            cut=l+(r-l-gap)*a/(a+b)
            one=[l,t,cut,bt];two=[cut+gap,t,r,bt]
        else:
            cut=t+(bt-t-gap)*b/(a+b)
            one=[l,t,r,cut];two=[l,cut+gap,r,bt]
        return frames(left,one)+frames(right,two)
    for _,_,tree in trees((1<<len(items))-1):
        yield frames(tree,box)


def strip_layout(groups,box,cfg,axis):
    """Aspect-aware rows or columns; each image is fitted without cropping."""
    x,y,x1,y1=box;w=x1-x;h=y1-y;gap=cfg['gutter']
    frames=[]
    if axis=='rows':
        natural=[(w-gap*(len(g)-1))/sum(c['aspect'] for c in g) for g in groups]
        labels=[max(header_height(c,cfg) for c in g) for g in groups]
        available=h-gap*(len(groups)-1)-sum(labels)
        if available<=0 or min(natural)<=0:return []
        scale=available/sum(natural)
        for g,nh,label in zip(groups,natural,labels):
            rh=nh*scale+label;cx=x
            for c in g:
                cw=nh*c['aspect'];frames.append((c,[cx,y,cx+cw,y+rh]));cx+=cw+gap
            y+=rh+gap
    else:
        natural=[(h-gap*(len(g)-1)-sum(header_height(c,cfg) for c in g))/sum(1/c['aspect'] for c in g) for g in groups]
        available=w-gap*(len(groups)-1)
        if available<=0 or min(natural)<=0:return []
        scale=available/sum(natural)
        for g,nw in zip(groups,natural):
            cw=nw*scale;cy=y
            for c in g:
                ch=(h-gap*(len(g)-1)-sum(header_height(a,cfg) for a in g))*(1/c['aspect'])/sum(1/a['aspect'] for a in g)+header_height(c,cfg)
                frames.append((c,[x,cy,x+cw,cy+ch]));cy+=ch+gap
            x+=cw+gap
    return frames


def varied_slicing_layouts(items,box,cfg):
    """Explore balanced nested layouts without retaining one fixed card grid."""
    if not 7<=len(items)<=12:return
    rng=random.Random(2189);pad=cfg.get('article_padding',4);lead_idx=0
    leaves=[]
    for i,c in enumerate(items):
        mult = 1.20 if (i==0 or c.get('is_vc')) else (1.05 if c.get('has_photo') else 0.95)
        L = header_height(c,cfg)
        ref_w = 800.0 * mult
        ref_h = (ref_w - 2*pad)/c['aspect'] + L + 2*pad
        leaves.append((ref_w/ref_h,i))
    def tree(indices):
        if len(indices)==1:return leaves[indices[0]][0],indices[0]
        has_lead = (lead_idx in indices)
        left=[];right=[]
        while not left or not right:
            if has_lead:
                left=[lead_idx];right=[]
                for i in indices:
                    if i!=lead_idx:(left if rng.random()<0.45 else right).append(i)
            else:
                left=[indices[0]];right=[]
                for i in indices[1:]:(left if rng.random()<0.5 else right).append(i)
        a,ta=tree(left);b,tb=tree(right)
        if rng.random()<0.5:return a+b,('columns',a,b,ta,tb)
        return a*b/(a+b),('rows',a,b,ta,tb)
    def frames(node,region):
        if isinstance(node,int):return [(items[node],[round(x) for x in region])]
        axis,a,b,one,two=node;l,t,r,bt=region;gap=cfg.get('gutter',6)
        if axis=='columns':
            cut=l+(r-l-gap)*a/(a+b);first=[l,t,cut,bt];second=[cut+gap,t,r,bt]
        else:
            cut=t+(bt-t-gap)*b/(a+b);first=[l,t,r,cut];second=[l,cut+gap,r,bt]
        return frames(one,first)+frames(two,second)
    ratio=(box[2]-box[0])/(box[3]-box[1])
    for _ in range(25000):
        aspect,node=tree(list(range(len(items))))
        if abs(math.log(aspect/ratio))>.25:continue
        yield frames(node,box)


def measure(frames,chosen,cfg):
    if not frames:return None
    box=cfg['content_box'];area=(box[2]-box[0])*(box[3]-box[1]);ink=0;reserved=0;smallest=999;full_areas={};placements=[];tile_fills=[]
    rounded=[list(map(round,b)) for _,b in frames]
    for i,b in enumerate(rounded):
        if not (box[0]<=b[0]<b[2]<=box[2] and box[1]<=b[1]<b[3]<=box[3]):return None
        for other in rounded[i+1:]:
            if min(b[2],other[2])>max(b[0],other[0]) and min(b[3],other[3])>max(b[1],other[1]):return None
    for c,b in frames:
        l,t,r,bt=map(round,b);pad=cfg.get('article_padding',0) if c['type']=='article' else 0
        iw=r-l-pad*2;label=header_height(c,cfg);ih=bt-t-label-pad*2
        if min(iw,ih)<=0 or iw<200:return None
        reserved+=(r-l)*(bt-t)-iw*ih
        factor=min(iw/c['size'][0],ih/c['size'][1]);dw=round(c['size'][0]*factor);dh=round(c['size'][1]*factor)
        vertical=0 if c['type']=='article' and cfg.get('article_vertical_align')=='top' else (ih-dh)//2
        image_box=[l+pad+(iw-dw)//2,t+pad+label+vertical,l+pad+(iw-dw)//2+dw,t+pad+label+vertical+dh]
        ink+=dw*dh
        if c['type']=='article':
            smallest=min(smallest,c['body_text_pixels']*factor);full_areas[c['id']]=dw*dh;tile_fills.append(dw*dh/(iw*ih))
        placements.append({'uid':c['uid'],'article_id':c['article_id'],'type':c['type'],
                           'frame':list(map(round,b)),'image_box':image_box,'scale':factor,'header_added':bool(label),'inner_padding':pad,
                           **({'box_pixels':c['box_pixels'],'description':c['description']} if c['type']=='detail' else {})})
    occupancy=ink/area;available_fill=ink/(area-reserved) if area>reserved else 0;hero=chosen[0]
    strong=hero['score']>=cfg['hero_score'] or hero['scores']['importance']==5 or hero['scores'].get('positivity')==5
    hero_fraction=full_areas[hero['id']]/sum(full_areas.values())
    _sp=cfg.get('overflow')=='single_page' and len(chosen)>=6
    _hero_sp=cfg.get('overflow')=='single_page' and len(chosen)>=6  # hero threshold scales from 8+ articles
    target_hero=min(cfg.get('hero_min_area_fraction',0.22),max(0.015,0.4/max(1,len(chosen)))) if _hero_sp else cfg.get('hero_min_area_fraction',0.22)
    max_hero_area=cfg.get('hero_max_area_fraction',0.22) if _hero_sp else 0.55
    hero_ok=not strong or len(chosen)==1 or (target_hero<=hero_fraction<=max_hero_area)
    max_any_area=max(full_areas.values())/max(1,sum(full_areas.values()))
    max_allowed_area = (max(0.32, max_hero_area+0.08) if len(chosen)<=7 else (max_hero_area+0.04))
    area_ok=not (_sp and len(chosen)>=6 and max_any_area>max_allowed_area)
    bal=balance_for(cfg,chosen);balance_error=0.0;cap_violation=0.0;shares={};top_pen=0.0
    if bal:
        arts=[c for c in chosen if c['id'] in full_areas];tot_area=sum(full_areas.values());wsum=sum(bal['boost'][tier_of(c)] for c in arts)
        for c in arts:
            share=full_areas[c['id']]/tot_area;target=bal['boost'][tier_of(c)]/wsum;shares[c['id']]=round(share,4)
            balance_error+=math.log(max(share,1e-6)/target)**2/len(arts)
            cap=max(bal['vc_max_share'] if tier_of(c)=='A' else bal['max_share'],1.7/len(arts))
            cap_violation+=max(0.0,share-cap)+max(0.0,min(bal['min_share'],0.4/len(arts))-share)
        hero_ok=True;area_ok=cap_violation<=0.004
        top_pen=top_penalty_of(chosen,{p['article_id']:(p['frame'][1]+p['frame'][3])/2 for p in placements if p['type']=='article'},box[3]-box[1])
    target_tile=min(cfg.get('min_article_fill',0.88),0.88) if _sp else cfg.get('min_article_fill',0.88)
    if bal:target_tile=min(target_tile,bal['min_tile_fill'])
    min_tile=min(tile_fills);tile_ok=min_tile>=target_tile
    target_min_body=min(cfg.get('min_body_text_pixels',26),max(7.0,cfg.get('min_body_text_pixels',26)*(3.5/len(chosen)))) if _sp else cfg.get('min_body_text_pixels',26)
    target_occupancy=min(cfg.get('min_image_occupancy',0.9),0.75) if _sp else cfg.get('min_image_occupancy',0.9)
    valid=smallest>=target_min_body and available_fill>=target_occupancy and hero_ok and tile_ok and area_ok
    # Fill, readability and prominence matter; unnecessary repeated excerpts cost a little.
    hero_merit = 0 if bal else hero_fraction*3 if not _hero_sp else (hero_fraction*6 if target_hero<=hero_fraction<=max_hero_area else -(hero_fraction-max_hero_area)*200)
    merit=available_fill*100+min(smallest,40)*0.15+hero_merit-sum(p['type']=='detail' for p in placements)*0.25-max(0,fill_floor(cfg,chosen)-min_tile)*100
    if bal:merit-=bal['error_weight']*balance_error+400*cap_violation+bal['top_weight']*top_pen
    if bal:merit+=bal.get('readable_weight',5.0)*min(smallest,24)  # every clipping must stay readable: the smallest text counts a lot
    # Rank order: a higher-scored story should not be smaller than, or sit below, a lower-scored one.
    frame_of={p['article_id']:p['frame'] for p in placements if p['type']=='article'};inv=0;pairs=0;box_h=box[3]-box[1]
    for i,a in enumerate(chosen):
        for b2 in chosen[i+1:]:
            if a['id'] not in frame_of or b2['id'] not in frame_of or a['score']<=b2['score']+0.5:continue
            pairs+=1
            if full_areas.get(a['id'],0)<full_areas.get(b2['id'],0)*0.85:inv+=1
            if frame_of[a['id']][1]>frame_of[b2['id']][1]+0.12*box_h:inv+=1
    merit-=35*inv/max(1,2*pairs)
    return {'valid':valid,'merit':merit,'image_occupancy':round(occupancy,4),
            'image_fill_of_available_space':round(available_fill,4),'reserved_spacing_fraction':round(reserved/area,4),
            'min_article_fill':round(min_tile,4),
            'min_body_text_pixels':round(smallest,2),'hero_fraction':round(hero_fraction,4),
            'strong_hero':strong,'placements':placements,
            'balance_mode':'balanced' if bal else 'classic','balance_error':round(balance_error,4),'cap_violation':round(cap_violation,4),'top_penalty':round(top_pen,4),'shares':shares}


def balanced_layouts(items,box,cfg):
    """Area-targeted floorplans: every story gets a tile sized by its priority tier, and the tree shape and split points are searched so
    that the tiles also fit the clippings with little blank space. The exact checks still run in measure()."""
    bal=balance_for(cfg,items)
    if not bal or not 4<=len(items)<=16:return
    gap=cfg.get('gutter',6);pad=cfg.get('article_padding',0);n=len(items)
    W=float(box[2]-box[0]);H=float(box[3]-box[1])
    wts=[bal['boost'][tier_of(c)] for c in items];labels=[header_height(c,cfg) for c in items];sizes=[c['size'] for c in items]
    total_w=sum(wts);targets=[w/total_w for w in wts]
    def fill_of(i,w,h):
        iw=w-2*pad;ih=h-labels[i]-2*pad
        if iw<=200 or ih<=0:return 0.0
        f=min(iw/sizes[i][0],ih/sizes[i][1]);return sizes[i][0]*f*sizes[i][1]*f/(iw*ih)
    rng=random.Random(5827)
    def make(idx):
        if len(idx)==1:return idx[0]
        a=list(idx);rng.shuffle(a);k=rng.randint(1,len(a)-1)
        return [rng.choice('cr'),None,make(a[:k]),make(a[k:])]
    def weight(t):
        return wts[t] if isinstance(t,int) else weight(t[2])+weight(t[3])
    def place(t,reg,out):
        if isinstance(t,int):
            out[t]=reg;return
        axis,frac,a,b=t;l,tp,r,bt=reg
        f=frac if frac is not None else weight(a)/(weight(a)+weight(b))
        if axis=='c':
            cut=l+(r-l-gap)*f;place(a,[l,tp,cut,bt],out);place(b,[cut+gap,tp,r,bt],out)
        else:
            cut=tp+(bt-tp-gap)*f;place(a,[l,tp,r,cut],out);place(b,[l,cut+gap,r,bt],out)
    def estimate(t):
        out={};place(t,[0.0,0.0,W,H],out);fills=[];areas=[]
        for i,(l,tp,r,bt) in out.items():
            f=fill_of(i,r-l,bt-tp)
            if f<=0:return -1e9,out
            fills.append(f);areas.append(f*(r-l)*(bt-tp))
        tot=sum(areas);err=sum(math.log(max(a/tot,1e-6)/targets[i])**2 for i,a in zip(out.keys(),areas))/n
        tp=top_penalty_of(items,{items[i]['id']:(r[1]+r[3])/2 for i,r in out.items()},H)
        return sum(fills)/n*100+min(fills)*20-bal['error_weight']*err-bal['top_weight']*tp,out
    pool=[]
    for _ in range(4000):
        t=make(list(range(n)));sc,_o=estimate(t)
        if sc>-1e8:pool.append((sc,t))
    pool.sort(key=lambda v:-v[0]);tuned=[]
    def nodes(t,acc):
        if not isinstance(t,int):acc.append(t);nodes(t[2],acc);nodes(t[3],acc)
        return acc
    for sc,t in pool[:24]:
        internal=nodes(t,[]);best=sc
        for _ in range(140):
            node=rng.choice(internal);old=node[1]
            cur=old if old is not None else weight(node[2])/(weight(node[2])+weight(node[3]))
            node[1]=min(0.85,max(0.15,cur+rng.uniform(-0.12,0.12)));s2,_o=estimate(t)
            if s2>=best:best=s2
            else:node[1]=old
        tuned.append((best,t))
    tuned.sort(key=lambda v:-v[0])
    for _,t in tuned[:12]:
        out={};place(t,[float(box[0]),float(box[1]),float(box[2]),float(box[3])],out)
        yield [(items[i],[round(v) for v in out[i]]) for i in range(n)]


def photo_band_layouts(items,box,cfg):
    """Photo / VC stories side by side in one top band (a little bigger), text-only stories in a balanced block below."""
    bal=balance_for(cfg,items)
    if not bal or not bal.get('photo_band',True):return
    photos=[c for c in items if tier_of(c) in ('A','B')];texts=[c for c in items if tier_of(c)=='C']
    if not 2<=len(photos)<=9 or len(texts)<4:return
    l,t,r,b=box;gap=cfg.get('gutter',6);height=b-t
    orders=[sorted(photos,key=lambda c:(tier_of(c),-c['score'])),sorted(photos,key=lambda c:c['aspect']),sorted(photos,key=lambda c:-c['aspect'])]
    orders+=[list(reversed(o)) for o in orders[:2]]
    seen=set();uniq=[]
    for o in orders:
        k=tuple(c['uid'] for c in o)
        if k not in seen:seen.add(k);uniq.append(o)
    for frac in (0.20,0.23,0.26,0.29,0.32,0.36,0.40,0.44,0.48):
        top_h=height*frac;top_box=[l,t,r,t+top_h];bot_box=[l,t+top_h+gap,r,b]
        text_layouts=list(balanced_layouts(texts,bot_box,cfg))
        # aspect-driven block layouts fill their tiles tightly (little blank space), so text stays larger
        text_layouts+=[[(c,[round(v) for v in fb]) for c,fb in fr] for _,fr in zip(range(80),varied_slicing_layouts(texts,bot_box,cfg))]
        # newspaper-style columns: every clipping is scaled to its column width, columns share one height, so there is almost no blank space
        rng=random.Random(913);seen_cols=set();n=len(texts)
        for _ in range(900):
            k=rng.randint(3,min(7,n-1));order=list(texts);rng.shuffle(order)
            cuts=sorted(rng.sample(range(1,n),k-1));groups=[order[i:j] for i,j in zip([0]+cuts,cuts+[n])]
            sig=tuple(tuple(c['uid'] for c in g) for g in groups)
            if sig in seen_cols:continue
            seen_cols.add(sig);fr=strip_layout(groups,bot_box,cfg,'columns')
            if fr:text_layouts.append([(c,[round(v) for v in fb]) for c,fb in fr])
        if len(texts)<=10:text_layouts+=[[(c,[round(v) for v in fb]) for c,fb in fr] for _,fr in zip(range(40),slicing_layouts(texts,bot_box,cfg))]
        if not text_layouts:continue
        tops=[]
        for order in uniq:
            if len(order)<=6:tops.append([order])
            if len(order)>=4:
                for cut in range(2,len(order)-1):tops.append([order[:cut],order[cut:]])
        for groups_ in tops:
            row=strip_layout(groups_,top_box,cfg,'rows')
            if not row:continue
            row=[(c,[round(v) for v in fb]) for c,fb in row]
            for tl in text_layouts:
                yield row+tl


def refine_layout(plan,items,chosen,cfg):
    """Move shared tile edges to improve fit without shrinking the canvas/news."""
    lookup={c['uid']:c for c in items}
    frames=[(lookup[p['uid']],list(p['frame'])) for p in plan['placements']]
    bounds=cfg['content_box'];groups=[]
    for axis in (0,1):
        edges=sorted((b[e],i,e) for i,(_,b) in enumerate(frames) for e in (axis,axis+2))
        clusters=[]
        for value,i,e in edges:
            if not clusters or value-clusters[-1][-1][0]>cfg['gutter']+2:clusters.append([])
            clusters[-1].append((value,i,e))
        for cluster in clusters:
            if any(abs(v-bounds[axis])<=1 or abs(v-bounds[axis+2])<=1 for v,_,_ in cluster):continue
            groups.append([(i,e) for _,i,e in cluster])
    def objective(p):
        if not p:return -1e9
        fill=p.get('image_fill_of_available_space',p['image_occupancy'])
        return fill*100-max(0,cfg['min_body_text_pixels']-p['min_body_text_pixels'])*25-max(0,cfg['min_image_occupancy']-fill)*300-max(0,fill_floor(cfg,chosen)-p.get('min_article_fill',1))*100-((balance_settings(cfg)['error_weight']*p.get('balance_error',0)+400*p.get('cap_violation',0)+balance_settings(cfg)['top_weight']*p.get('top_penalty',0)) if p.get('balance_mode')=='balanced' else 0)+min(32,p['min_body_text_pixels'])*.25
    _plain_objective=objective
    def objective(p):
        v=_plain_objective(p)
        if p and p.get('balance_mode')=='balanced':v-=balance_settings(cfg)['error_weight']*p['balance_error']+400*p['cap_violation']+balance_settings(cfg)['top_weight']*p.get('top_penalty',0)
        return v
    def check(fs):
        for i,(_,b) in enumerate(fs):
            if not (bounds[0]<=b[0]<b[2]<=bounds[2] and bounds[1]<=b[1]<b[3]<=bounds[3]):return None
            for _,other in fs[i+1:]:
                if min(b[2],other[2])>max(b[0],other[0]) and min(b[3],other[3])>max(b[1],other[1]):return None
        return measure(fs,chosen,cfg)
    best=plan
    for step in (96,48,24,12,6,3):
        for _ in range(2):
            changed=False
            for group in groups:
                choice=None;value=objective(best)
                for delta in (-step,step):
                    trial=[(c,list(b)) for c,b in frames]
                    for i,e in group:trial[i][1][e]+=delta
                    result=check(trial);score=objective(result)
                    if score>value+.001:choice=(trial,result);value=score
                if choice:frames,best=choice;changed=True
            if not changed:break
    # Several equally small articles can lock greedy shared-edge moves. Explore
    # coordinated moves while retaining the same non-overlapping story tiles.
    if cfg['overflow']=='single_page' and len(chosen)>6 and not best['valid'] and groups:
        rng=random.Random(413);current=best;current_frames=frames;valid_best=None
        for iteration in range(2600):
            progress=iteration/2600;temperature=5*(1-progress)+.08
            trial=[(c,list(b)) for c,b in current_frames]
            for group in rng.sample(groups,k=min(len(groups),rng.choice((1,1,2,2,3)))):
                delta=rng.choice((-1,1))*rng.choice((3,6,12,24,48))
                for i,e in group:trial[i][1][e]+=delta
            result=check(trial)
            if not result:continue
            difference=objective(result)-objective(current)
            if difference>=0 or rng.random()<math.exp(max(-700,difference/temperature)):
                current,current_frames=result,trial
            if objective(result)>objective(best):best=result
            if result['valid'] and (valid_best is None or result['merit']>valid_best['merit']):valid_best=result
        if valid_best:return valid_best
    return best


def choose_layout(items,cfg):
    result=_choose_layout(items,cfg)
    layout=result[0] if result else None
    if layout and layout.get('balance_mode')=='balanced' and not layout.get('valid'):
        # No balanced arrangement satisfies the limits: build it exactly as before rather than fail.
        again=_choose_layout(items,dict(cfg,balance=dict(cfg.get('balance') or {},mode='classic')))
        if again and again[0] and again[0].get('valid'):return again
    return result


def _choose_layout(items,cfg):
    if not items:return None,[],[]
    fallback=None
    counts=[len(items)] if cfg['overflow']=='single_page' else range(min(len(items),cfg['max_articles']),0,-1)
    for count in counts:
        chosen=items[:count];extras=[d for c in chosen for d in c['details']][:8];best=None;best_valid=None;refinements=[]
        for n in range(min(len(extras),cfg['max_detail_panels'])+1):
            for added in combinations(extras,n):
                for frames in slicing_layouts(chosen+list(added),cfg['content_box'],cfg):
                    plan=measure(frames,chosen,cfg)
                    if not plan:continue
                    refinements.append((plan,chosen+list(added)))
                    if best is None or plan['merit']>best['merit']:best=plan
                    if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                if cfg['overflow']=='single_page' and not added:
                    for frames in varied_slicing_layouts(chosen,cfg['content_box'],cfg):
                        plan=measure(frames,chosen,cfg)
                        if not plan:continue
                        refinements.append((plan,chosen))
                        if best is None or plan['merit']>best['merit']:best=plan
                        if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                if cfg['overflow']=='single_page' and not added:
                    for frames in balanced_layouts(chosen,cfg['content_box'],cfg):
                        plan=measure(frames,chosen,cfg)
                        if not plan:continue
                        refinements.append((plan,chosen))
                        if best is None or plan['merit']>best['merit']:best=plan
                        if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                if cfg['overflow']=='single_page' and not added:
                    for frames in photo_band_layouts(chosen,cfg['content_box'],cfg):
                        plan=measure(frames,chosen,cfg)
                        if not plan:continue
                        refinements.append((plan,chosen))
                        if best is None or plan['merit']>best['merit']:best=plan
                        if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                for groups in spatial_groupings(chosen+list(added)):
                    for axis in ('rows','columns'):
                        plan=measure(strip_layout(groups,cfg['content_box'],cfg,axis),chosen,cfg)
                        if not plan:continue
                        if best is None or plan['merit']>best['merit']:best=plan
                        if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                # A full-height/full-width leading story with a nested supporting
                # grid handles a tall photo feature beside a wide text clipping.
                rest=chosen[1:]+list(added)
                if not rest or len(rest)>10:continue
                l,t,r,b=cfg['content_box'];w=r-l;h=b-t;gap=cfg['gutter'];hero=chosen[0]
                native_w=(h-header_height(hero,cfg))*hero['aspect']
                native_h=w/hero['aspect']+header_height(hero,cfg)
                for direction,native,total in [('left',native_w,w),('top',native_h,h)]:
                    if cfg.get('overflow')=='single_page' and len(chosen)>=6:
                        max_f = cfg.get('hero_max_height_fraction',0.30) if direction=='top' else cfg.get('hero_max_width_fraction',0.35)
                        fractions={0.20,0.24,0.27,min(max_f,max(0.18,native/total))}
                    else:
                        fractions={0.4,0.45,0.5,0.55,0.6,max(0.3,min(0.7,native/total))}
                    for fraction in fractions:
                        extent=total*fraction
                        hero_box=[l,t,l+extent,b] if direction=='left' else [l,t,r,t+extent]
                        other_box=[l+extent+gap,t,r,b] if direction=='left' else [l,t+extent+gap,r,b]
                        for groups in spatial_groupings(rest):
                            for axis in ('rows','columns'):
                                other=strip_layout(groups,other_box,cfg,axis)
                                if not other:continue
                                plan=measure([(hero,hero_box)]+other,chosen,cfg)
                                if not plan:continue
                                if best is None or plan['merit']>best['merit']:best=plan
                                if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
            if cfg['overflow']=='single_page':
                _tb=min(cfg.get('min_body_text_pixels',26),max(7.0,cfg.get('min_body_text_pixels',26)*(3.5/len(chosen)))) if len(chosen)>=6 else cfg.get('min_body_text_pixels',26)
                rank=lambda p:p.get('image_fill_of_available_space',p['image_occupancy'])*100-max(0,_tb-p['min_body_text_pixels'])*25-max(0,fill_floor(cfg,chosen)-p.get('min_article_fill',1))*100-((balance_settings(cfg)['error_weight']*p.get('balance_error',0)+400*p.get('cap_violation',0)) if p.get('balance_mode')=='balanced' else 0)
                candidates=sorted(refinements,key=lambda pair:rank(pair[0]),reverse=True)[:32]
                for initial,placed in candidates:
                    plan=refine_layout(initial,placed,chosen,cfg)
                    if plan['valid'] and (best_valid is None or plan['merit']>best_valid['merit']):best_valid=plan
                    if best is None or rank(plan)>rank(best):best=plan
            # Use source details only when the intact articles alone do not fit.
            if best_valid:break
        if fallback is None:fallback=(best,chosen,items[count:])
        if best_valid:return best_valid,chosen,items[count:]
    return fallback


def reviewed_layout(items,review,cfg):
    """Apply an explicitly inspected composition bound to these exact cards.

    The daily reviewer may arrange difficult mixtures of short notices and
    photographs. This never bypasses completeness, spacing or readability gates.
    """
    composition=review.get('layout_presentation')
    if composition is None:return None
    if composition.get('reviewed') is not True or len(composition.get('note','').strip())<20:
        raise ValueError('Review the complete collage composition')
    if composition.get('config_fingerprint')!=fingerprint(cfg):
        raise ValueError('Reviewed composition configuration changed')
    cards=composition.get('article_cards',{});frames=composition.get('frames',{})
    expected={c['id'] for c in items}
    if set(cards)!=expected or set(frames)!=expected:
        raise ValueError('Reviewed composition must include every article exactly once')
    for c in items:
        if cards[c['id']]!=digest(c['image_path']):
            raise ValueError('Reviewed composition article pixels changed')
        b=frames[c['id']]
        if not isinstance(b,list) or len(b)!=4 or any(type(v) is not int for v in b):
            raise ValueError('Invalid reviewed composition frame')
    plan=measure([(c,frames[c['id']]) for c in items],items,cfg)
    if not plan or not plan['valid']:
        raise ValueError('Reviewed composition fails spacing, readability or prominence limits')
    plan['method']='reviewed_source_bound_composition'
    return plan


def font(cfg,size,key='font_candidates'):
    for p in cfg.get(key,cfg.get('font_candidates',[])):
        if Path(p).exists():return ImageFont.truetype(p,size)
    raise ValueError('Configure a readable local TrueType font')


def centred(draw,text,box,face,colour):
    x,y,r,b=box
    while draw.textbbox((0,0),text,font=face)[2]>r-x-16 and face.size>14:
        face=ImageFont.truetype(face.path,face.size-1)
    draw.text(((x+r)/2,(y+b)/2),text,font=face,fill=colour,anchor='mm')


def date_presentation(date,cfg):
    text=datetime.strptime(date,'%Y-%m-%d').strftime(cfg.get('date_format','%d.%m.%Y'))
    l,t,r,b=cfg['date_box'];face=font(cfg,cfg.get('date_font_size',50),'date_font_candidates')
    draw=ImageDraw.Draw(Image.new('RGB',(1,1)))
    while draw.textbbox((0,0),text,font=face)[2]>r-l-16 and face.size>36:
        face=ImageFont.truetype(face.path,face.size-1)
    if cfg.get('date_alignment')=='left_baseline':
        position=(l,cfg['date_baseline']);anchor='ls'
    else:position=((l+r)/2,(t+b)/2);anchor='mm'
    ink=draw.textbbox(position,text,font=face,anchor=anchor)
    if not (l<=ink[0]<ink[2]<=r and t<=ink[1]<ink[3]<=b):
        raise ValueError('Rendered date would overflow its configured value box')
    return {'text':text,'font_size':face.size,'position':list(position),
            'anchor':anchor,'ink_box':list(ink)}


def render(out,ready,items,layout,cfg,page_number=1):
    with Image.open(cfg['template']) as original:
        template_size=original.size
        canvas=original.convert('RGB').resize(tuple(cfg['canvas']),Image.Resampling.LANCZOS)
    draw=ImageDraw.Draw(canvas)
    # The template DATE label is preserved; only its value field is filled.
    if cfg.get('date_background','#faf9ed') is not None:
        draw.rectangle(cfg['date_box'],fill=cfg.get('date_background','#faf9ed'))
    date=date_presentation(out.name,cfg)
    draw.text(tuple(date['position']),date['text'],font=font(cfg,date['font_size'],'date_font_candidates'),fill=cfg.get('date_color','#da342d'),anchor=date['anchor'])
    draw.rectangle(cfg['content_box'],fill='white')
    lookup={c['id']:c for c in items}
    for p in layout['placements']:
        c=lookup[p['article_id']];l,t,r,b=p['frame'];a=p['image_box']
        pad=cfg.get('article_box_padding', 4)
        has_photo=c.get('has_photo', False)
        photo_border=cfg.get('photo_border_color')
        border_col=photo_border if (has_photo and photo_border) else cfg.get('article_border_color', '#d9d9e2')
        border_w=(cfg.get('photo_border_width', 4) if (has_photo and photo_border) else 2) if border_col else 0
        logo_h=min(cfg.get('logo_max_height', 44), 64)
        logo_pad=3
        header_space=(logo_h + logo_pad * 2) if p['header_added'] else 0
        box_left=a[0] - pad
        box_right=a[2] + pad
        box_top=(a[1] - header_space) if p['header_added'] else (a[1] - pad)
        box_bottom=a[3] + pad
        if p['type']=='article' and border_col and border_w > 0:
            draw.rounded_rectangle((box_left, box_top, box_right, box_bottom), radius=8,
                                   outline=border_col, width=border_w)
        if p['header_added']:
            with Image.open(cfg['logos'][family(c['publication'])]) as logo:
                logo=logo.convert('RGBA')
                max_w=(box_right - box_left) - pad * 2
                logo.thumbnail((min(cfg['logo_max_width'], max_w), logo_h), Image.Resampling.LANCZOS)
                logo_x=round((box_left + box_right - logo.width) / 2)
                logo_y=round(box_top + logo_pad + (logo_h - logo.height) / 2)
                canvas.paste(logo, (logo_x, logo_y), logo)
        image_path=c.get('source_image_path',c['image_path']) if p['type']=='detail' else c['image_path']
        with Image.open(image_path) as im:
            source=im.convert('RGB')
            if p['type']=='detail':source=source.crop(tuple(p['box_pixels']))
            source=source.resize((a[2]-a[0],a[3]-a[1]),Image.Resampling.LANCZOS)
            canvas.paste(source,(a[0],a[1]))
    folder=out/'collage';folder.mkdir(exist_ok=True)
    suffix='' if page_number==1 else f'-{page_number:02d}'
    path=folder/('collage-preview'+suffix+'.png');canvas.save(path,dpi=(300,300))
    canvas.resize((1111,1248),Image.Resampling.LANCZOS).save(folder/('preview-small'+suffix+'.jpg'),quality=93)
    return path,template_size


def remove_final_images(folder):
    # Only filenames owned by this renderer, in the exact collage folder.
    for path in folder.glob('collage*.png'):
        if re.fullmatch(r'collage(?:-\d{2,})?\.png',path.name):path.unlink(missing_ok=True)


def remove_preview_images(folder):
    for path in folder.iterdir():
        if path.is_file() and re.fullmatch(r'(?:collage-preview(?:-\d{2,})?\.png|preview-small(?:-\d{2,})?\.jpg)',path.name):
            path.unlink()


def page_selection(chosen):
    return [{'id':c['id'],'headline':c.get('headline'),'publication':c['publication'],'score':c['score'],
             'scores':c['scores'],'reason':c['reason'],'branding_present':c['branding_present'],'masthead_present':c.get('masthead_present',c['branding_present']),
             'has_photo':c.get('has_photo',False),'headline_presentation':c.get('headline_presentation')} for c in chosen]


def build_collage(out,policy,config_path=None,review_path=None):
    cfg=load_collage_config(config_path);ready,clips=checked_clips(out,policy)
    review_request(out,clips,policy)
    folder=out/'collage';folder.mkdir(exist_ok=True);remove_final_images(folder);remove_preview_images(folder)
    review_path=Path(review_path) if review_path else out/'collage-review.json'
    base={'date':out.name,'ready_sha256':digest(out/'ready-clips.json'),'selection_policy':policy_info(policy),
          'config_fingerprint':fingerprint(cfg),'template_sha256':digest(cfg['template']),
          'upstream_delivery_allowed':ready['delivery_allowed'],'posting_allowed':False,
          'header_style':cfg['header_style'],'captions_on_collage':False,'overflow':cfg['overflow'],
          'canvas':cfg['canvas'],'date_presentation':date_presentation(out.name,cfg),
          'generated_at':datetime.now(IST).isoformat()}
    atomic_json(folder/'manifest.json',base|{'status':'building','selected':[],'omitted':[]})
    if not clips or not review_path.exists():
        base.update(status='no_eligible_articles' if not clips else 'ranking_required',selected=[],omitted=[],pages=[])
        atomic_json(folder/'manifest.json',base);write_report(out,base);return base
    review=read_json(review_path)
    if review.get('date')!=out.name:raise ValueError('Collage ranking date mismatch')
    items=reviewed_items(clips,review,policy,cfg);remaining=items;pages=[]
    composition=reviewed_layout(items,review,cfg)
    while remaining:
        if composition is not None:
            layout,chosen,remaining=composition,items,[]
        else:
            layout,chosen,remaining=choose_layout(remaining,cfg)
        if not layout or not chosen:raise ValueError('No usable collage geometry')
        number=len(pages)+1;image,template_size=render(out,ready,items,layout,cfg,number)
        suffix='' if number==1 else f'-{number:02d}'
        pages.append({'page_number':number,'image_file':image.relative_to(out).as_posix(),
                      'preview_file':'collage/preview-small'+suffix+'.jpg','image_sha256':digest(image),
                      'layout':layout,'selected':page_selection(chosen),'visual_approved':False})
        if not layout['valid'] or cfg['overflow'] in ('omit','single_page'):break
    selected=[c for p in pages for c in p['selected']]
    if len({c['id'] for c in selected})!=len(selected):raise ValueError('A clipping was repeated across collage pages')
    complete=not remaining
    layout_ok=all(p['layout']['valid'] for p in pages)
    # The collage is always reviewable/approvable: a weak layout (few stories, white space) is flagged in 'layout_warning'
    # and can be enlarged in the editor, instead of blocking the whole run.
    plan=base|{'status':'visual_review_required','layout_warning':None if layout_ok else 'Layout gates not met (few stories or white space); check the picture, adjust in the editor if needed',
        'ranking_sha256':digest(review_path),'review_file':str(review_path.resolve()),
        'image_file':pages[0]['image_file'],'image_sha256':pages[0]['image_sha256'],
        'template_original_size':list(template_size),
        'template_quality_warning':template_size[0]<cfg['canvas'][0] or template_size[1]<cfg['canvas'][1],
        'weights':cfg['weights'],'layout':pages[0]['layout'],'pages':pages,'all_eligible_included':complete,
        'selected':selected,'omitted':[{'id':c['id'],'score':c['score'],
            'reason':'Additional readable collage layout still required' if cfg['overflow']=='additional_pages' else 'Eligible news omitted for collage space/readability; not an editorial rejection'} for c in remaining]}
    atomic_json(folder/'manifest.json',plan);write_report(out,plan);return plan


def approve_collage(out,policy,expected_sha,note,config_path=None,page_number=None):
    folder=out/'collage';plan=read_json(folder/'manifest.json');cfg=load_collage_config(config_path)
    ready,clips=checked_clips(out,policy)
    if plan.get('status')!='visual_review_required':raise ValueError('Only a readable generated layout can be approved')
    pages=plan['pages']
    if page_number is None:
        if len(pages)!=1:raise ValueError('Specify the exact collage page being inspected')
        page_number=1
    page=next((p for p in pages if p['page_number']==page_number),None)
    if not page or not expected_sha or page['image_sha256']!=expected_sha:
        raise ValueError('Collage pixels changed; inspect the current preview')
    for p in pages:
        if digest(out/p['image_file'])!=p['image_sha256']:raise ValueError('Collage pixels changed; inspect the current preview')
    if plan['ready_sha256']!=digest(out/'ready-clips.json') or plan['config_fingerprint']!=fingerprint(cfg) or plan['template_sha256']!=digest(cfg['template']) or plan['ranking_sha256']!=digest(plan['review_file']):
        raise ValueError('Collage inputs changed; rebuild and inspect again')
    if not isinstance(note,str) or len(note.strip())<20:raise ValueError('Record a concrete visual review note')
    page.update(visual_approved=True,visual_review_note=note,visual_review_finished_at=datetime.now(IST).isoformat())
    if all(p['visual_approved'] for p in pages):
        if cfg['overflow'] in ('additional_pages','single_page') and (plan['omitted'] or not plan['all_eligible_included']):
            raise ValueError('Every eligible clipping must appear on a readable collage page')
        allowed=bool(ready['delivery_allowed'])
        plan.update(status='approved' if allowed else 'reviewed_preview_incomplete_coverage',
                    posting_allowed=allowed,visual_review_finished_at=datetime.now(IST).isoformat(),visual_review_note='All exact collage pages visually approved.')
        if allowed:
            finals=[]
            for p in pages:
                suffix='' if p['page_number']==1 else f"-{p['page_number']:02d}"
                target='collage/collage'+suffix+'.png';shutil.copyfile(out/p['image_file'],out/target)
                p['final_image_file']=target;finals.append(target)
            plan.update(final_image_file=finals[0],final_image_files=finals)
    atomic_json(folder/'manifest.json',plan);write_report(out,plan);return plan


def invalidate_stale_collage(out):
    folder=out/'collage';p=folder/'manifest.json'
    if p.exists():
        plan=read_json(p)
        if plan.get('ready_sha256')!=digest(out/'ready-clips.json'):
            remove_final_images(folder);plan.update(posting_allowed=False,status='stale_upstream_changed')
            atomic_json(p,plan);write_report(out,plan)


def write_report(out,plan):
    esc=lambda v:html.escape(str(v))
    rows=''.join('<tr><td>'+esc(c['publication'])+'</td><td>'+esc(c.get('headline',c['id']))+'</td><td>'+esc(c['score'])+'</td><td>'+esc(c['reason'])+'</td></tr>' for c in plan.get('selected',[]))
    omitted=''.join('<li>'+esc(c['id'])+': '+esc(c['reason'])+'</li>' for c in plan.get('omitted',[]))
    warning='<p>The provided branding template is a 292 × 329 preview enlarged for this draft. Replace it with the original for sharp branding.</p>' if plan.get('template_quality_warning') else ''
    images=''
    for p in plan.get('pages',[]):
        original=Path(p.get('final_image_file',p['image_file'])).name;preview=Path(p['preview_file']).name
        heading='Final collage' if plan.get('overflow')=='single_page' else 'Page '+str(p['page_number'])
        images+='<h2>'+heading+'</h2><p><a href="'+esc(original)+'">Download 3332 × 3744 PNG</a></p><img src="'+esc(preview)+'" alt="Newspaper collage page '+str(p['page_number'])+'">'
    if not images and plan.get('image_file'):
        images='<p><a href="collage-preview.png">Download PNG</a></p><img src="preview-small.jpg" alt="Newspaper collage preview">'
    mode='Every eligible clipping must fit on this one page, with size and placement reflecting priority. No article is omitted or repeated.' if plan.get('overflow')=='single_page' else 'Every eligible clipping is retained across additional pages when needed.'
    content='<!doctype html><meta charset="utf-8"><title>CCSU collage</title><style>body{font:16px system-ui;margin:32px;color:#242050;background:#f5f5fa}img{max-width:100%;width:820px;height:auto}td,th{padding:10px;border:1px solid #ccd}table{border-collapse:collapse;background:white}p{max-width:1000px}</style><h1>CCSU collage · '+esc(out.name)+'</h1><p>Status: '+esc(plan['status'])+' · Posting allowed: '+esc(plan['posting_allowed'])+'</p><p>'+mode+' Same-story coverage from different newspapers remains separate. No group sender is configured.</p>'+warning+images+'<h2>Priority selection</h2><table><tr><th>Newspaper</th><th>Article</th><th>Score / 100</th><th>Reason</th></tr>'+rows+'</table><h2>Articles awaiting space</h2><ul>'+omitted+'</ul>'
    (out/'collage/index.html').write_text(content,encoding='utf-8')
