"""Create source-pixel proofs for visual review, without a desktop browser."""
from pathlib import Path
import shutil

import pymupdf
from PIL import Image

from .common import atomic_json,digest,read_json

def find_review_target(out,review_id):
    manifest=read_json(out/'manifest.json')
    if review_id.startswith('page:'):
        _,key,section,number=review_id.split(':')
        page=next(p for p in read_json(out/key/'manifest.json')['pages']
                  if p['section']==section and p['page']==int(number) and p['status']=='processed')
        return dict(page,publication=key)
    return next(a for a in manifest['candidates'] if a['id']==review_id)

def source_item(cache,date,target):
    key=target['publication']
    meta=read_json(cache/key/date/'metadata.json')
    item=next(p for p in meta['pages'] if p['page']==target['page'] and p['section']==target['section'])
    source=cache/key/date/item.get('pdf',item.get('image',''))
    if digest(source)!=target['source_sha256']:raise ValueError('Source changed; rescan before reviewing')
    return item,source

def review_packet(out,cache,collections):
    manifest=read_json(out/'manifest.json');pages={}
    targets=[a for a in manifest['candidates'] if a['review_status']=='pending_review']
    for collection in collections:
        path=out/collection['publication']/'manifest.json'
        if path.exists():
            targets += [dict(p,publication=collection['publication'],id=p['review_id'])
                        for p in read_json(path)['pages'] if p.get('page_review_required')]
    for target in targets:
        key=target['publication'];identity=f"{key}:{target['section']}:{target['page']}"
        if identity not in pages:
            item,source=source_item(cache,out.name,target)
            pages[identity]={'publication':key,'section':target['section'],'page':target['page'],
                             'source_file':str(source),'source_sha256':target['source_sha256'],
                             'source_page':item.get('source_page'),'candidates':[]}
        pages[identity]['candidates'].append({k:target[k] for k in
            ('id','headline','text','aliases','evidence','context_text','crop_text','bbox_points','crop_bbox_points','crop_parts_points','selection_review','review_reasons','page_review_required') if k in target})
    packet={'date':out.name,'status':manifest['status'],'selection_policy':manifest.get('selection_policy'),'pages':list(pages.values()),
            'instructions':'Read the current selection-policy.json. Inspect the COMPLETE article and source page; establish eligible sentiment and direct CCSU involvement. The current policy permits positive and neutral coverage, including routine student notices. Reject negative/mixed and venue-only mentions. Never cherry-pick a flattering fragment. Keep uncertainty pending. Record the policy-bound assessment, reviewed bounds, photographs and continuations; rebuild offline.'}
    atomic_json(out/'review-packet.json',packet)
    return packet

def make_proof(out,cache,review_id,bbox=None):
    target=find_review_target(out,review_id);item,source=source_item(cache,out.name,target)
    box=bbox or target.get('crop_bbox_points')
    stem=review_id.replace(':','-');folder=out/'proofs';folder.mkdir(exist_ok=True)
    full=folder/f'{stem}-page.png';crop=folder/f'{stem}-crop.png'
    if 'image' in item:
        with Image.open(source) as original:
            im=original.convert('RGB');width,height=im.size
            rect=pymupdf.Rect(0,0,width*72/180,height*72/180)
            im.save(full)
            if box:
                clip=pymupdf.Rect(box)
                if clip.is_empty or not rect.contains(clip):raise ValueError('Proof crop is outside source page')
                im.crop(tuple(round(v*180/72) for v in clip)).save(crop)
        full_scale=180/72
    else:
        with pymupdf.open(source) as doc:
            if len(doc)!=1:raise ValueError('Expected one source page')
            page=doc[0];rect=page.rect
            page.get_pixmap(dpi=150,alpha=False).save(full)
            if box:
                clip=pymupdf.Rect(box)
                if clip.is_empty or not rect.contains(clip):raise ValueError('Proof crop is outside source page')
                page.get_pixmap(dpi=300,clip=clip,alpha=False).save(crop)
        full_scale=150/72
    if target.get('crop_parts_points') and not bbox and target.get('image_file'):
        shutil.copyfile(out/target['image_file'],crop)
    result={'id':review_id,'source_sha256':target['source_sha256'],'page_points':list(rect),
            'full_page_file':str(full),'full_page_pixels_per_point':full_scale,
            'crop_parts_points':target.get('crop_parts_points') if not bbox else None,
            'crop_bbox_points':list(box) if box else None,'crop_file':str(crop) if box else None,
            'coordinate_note':'Review bounds use page points. Divide full-page PNG pixel coordinates by full_page_pixels_per_point.'}
    atomic_json(folder/f'{stem}.json',result)
    return result
