"""Replay source crops and collage pixels; preserve explicit coordinate provenance."""
from pathlib import Path
import tempfile

import pymupdf
from PIL import Image, ImageChops

from .common import atomic_json, digest, read_json
from .inspection import source_item
from .rendering import save_clip
from .collage import checked_clips, load_collage_config, reviewed_items, render
from .selection import fingerprint


def same_pixels(first, second):
    with Image.open(first) as a, Image.open(second) as b:
        return a.size == b.size and ImageChops.difference(a.convert('RGB'), b.convert('RGB')).getbbox() is None


def verify_mapping(out, cache, policy, config_path=None, ranking_path=None, include_collage=True):
    ready, clips = checked_clips(out, policy)
    result = dict(date=out.name, ready_sha256=digest(out/'ready-clips.json'),
                  source_crops_verified=False, collage_pixels_verified=False, articles=[])
    with tempfile.TemporaryDirectory(prefix='ccsu-trace-') as directory:
        scratch=Path(directory)/out.name;scratch.mkdir()
        for c in clips:
            item,source=source_item(cache,out.name,c)
            dest=scratch/(c['id']+'.png')
            box=c['reviewed_bbox_points']
            kwargs=dict(parts=c.get('crop_parts_points'),parts_layout=c.get('crop_parts_layout'),
                        parts_width_points=c.get('crop_parts_width_points'))
            with pymupdf.open() as doc:
                if 'image' in item:
                    with Image.open(source) as im:
                        page=doc.new_page(width=im.width/2.5,height=im.height/2.5)
                    save_clip(page,source,dest,pymupdf.Rect(box),image_source=True,**kwargs)
                else:
                    with pymupdf.open(source) as original:
                        if len(original)!=1:raise ValueError('Expected a single source page')
                        save_clip(original[0],source,dest,pymupdf.Rect(box),**kwargs)
            if not same_pixels(dest,out/c['image_file']):
                raise ValueError('Selected crop does not replay from its original source: '+c['id'])
            automation=c.get('automation_review') or {}
            result['articles'].append(dict(id=c['id'],publication=c['publication'],page=c['page'],section=c['section'],
                source_sha256=c['source_sha256'],source_bbox_points=box,
                source_parts_points=c.get('crop_parts_points') or [box],
                parts_layout=c.get('crop_parts_layout','source'),parts_width_points=c.get('crop_parts_width_points'),
                component_map_file=automation.get('component_map_file'),component_map_sha256=automation.get('component_map_sha256'),
                component_ids=automation.get('component_ids'),selected_file=c['image_file'],
                selected_sha256=c['image_sha256'],exact_source_pixels=True))
        result['source_crops_verified']=True
        plan_path=out/'collage/manifest.json'
        if include_collage and plan_path.exists():
            plan=read_json(plan_path);cfg=load_collage_config(config_path)
            review_path=Path(ranking_path or plan.get('review_file',out/'collage-review.json'))
            if (plan.get('ready_sha256')!=result['ready_sha256'] or plan.get('config_fingerprint')!=fingerprint(cfg)
                or plan.get('template_sha256')!=digest(cfg['template']) or plan.get('ranking_sha256')!=digest(review_path)):
                raise ValueError('Collage input bindings changed; rebuild before tracing')
            items=reviewed_items(clips,read_json(review_path),policy,cfg)
            by_id={a['id']:a for a in result['articles']}
            placements=[]
            for page in plan.get('pages',[]):
                actual=out/page['image_file']
                if digest(actual)!=page['image_sha256']:raise ValueError('Collage pixels changed after generation')
                reference,_=render(scratch,ready,items,page['layout'],cfg,page['page_number'])
                if not same_pixels(actual,reference):raise ValueError('Collage differs from deterministic rendering of its approved inputs')
                for p in page['layout']['placements']:
                    if p['type']!='article':raise ValueError('Source trace requires complete articles without repeated detail panels')
                    if p['article_id'] not in by_id:raise ValueError('Untracked article in collage')
                    placements.append(p['article_id'])
                    c=next(c for c in items if c['id']==p['article_id'])
                    by_id[c['id']]['collage']=dict(page=page['page_number'],frame=p['frame'],image_box=p['image_box'],
                        scale=p['scale'],header_added=p['header_added'],inner_padding=p.get('inner_padding',0),
                        presentation_sha256=digest(c['image_path']),headline_presentation=c.get('headline_presentation'))
            if not placements or len(placements)!=len(set(placements)) or set(placements)!=set(by_id):
                raise ValueError('Every selected story must occur exactly once in the traced collage')
            result['collage_pixels_verified']=True
            result['collage_manifest_sha256']=digest(plan_path)
    atomic_json(out/('mapping-trace.json' if include_collage else 'source-trace.json'),result)
    return result
