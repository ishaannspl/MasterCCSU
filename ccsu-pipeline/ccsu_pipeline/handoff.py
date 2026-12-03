"""Export an approved local collage for the owner's existing delivery code.

This module never connects to WhatsApp or any other external service.
"""
from collections import Counter
from datetime import datetime
from pathlib import Path
import shutil

from PIL import Image

from .collage import checked_clips,load_collage_config
from .common import IST,atomic_json,digest,read_json
from .selection import fingerprint,policy_info


def export_handoff(out,policy,config_path=None,destination=None):
    out=Path(out).resolve();folder=Path(destination).resolve() if destination else out/'delivery'
    folder.mkdir(parents=True,exist_ok=True)
    manifest_path=folder/'handoff.json'
    # A failed rerun must not leave an older ready manifest at this destination.
    atomic_json(manifest_path,{'schema_version':1,'date':out.name,'status':'blocked',
                              'delivery_allowed':False,'files':[]})
    ready,clips=checked_clips(out,policy);cfg=load_collage_config(config_path)
    plan=read_json(out/'collage/manifest.json')
    if ready.get('delivery_allowed') is not True or plan.get('status')!='approved' or plan.get('posting_allowed') is not True:
        raise ValueError('Handoff requires complete coverage and an approved collage')
    if plan.get('date')!=out.name or plan.get('selection_policy')!=policy_info(policy):
        raise ValueError('Handoff date or selection policy changed')
    if (plan.get('ready_sha256')!=digest(out/'ready-clips.json') or
        plan.get('config_fingerprint')!=fingerprint(cfg) or
        plan.get('template_sha256')!=digest(cfg['template']) or
        plan.get('ranking_sha256')!=digest(out/'collage-review.json')):
        raise ValueError('Handoff inputs changed; rebuild and inspect the collage')
    pages=plan.get('pages',[]);selected=plan.get('selected',[])
    if (len(pages)!=1 or not pages[0].get('visual_approved') or not plan.get('all_eligible_included') or
        plan.get('omitted') or not plan.get('layout',{}).get('valid') or
        len(selected)!=len(clips) or {c['id'] for c in selected}!={c['id'] for c in clips} or
        plan.get('final_image_files')!=['collage/collage.png']):
        raise ValueError('Handoff requires every eligible article on one reviewed page')
    expected=pages[0]['image_sha256'];source=out/'collage/collage.png'
    preview=(out/pages[0]['image_file']).resolve()
    if not preview.is_relative_to((out/'collage').resolve()):
        raise ValueError('Preview path must stay inside the collage folder')
    if digest(source)!=expected or digest(preview)!=expected or plan.get('image_sha256')!=expected:
        raise ValueError('Handoff collage pixels changed')
    with Image.open(source) as im:
        if im.size!=(3332,3744):raise ValueError('Unexpected handoff canvas size')
    target=folder/'collage.png'
    if target.resolve()!=source.resolve():shutil.copyfile(source,target)
    if digest(target)!=expected:raise ValueError('Handoff image copy did not verify')
    manifest={'schema_version':1,'date':out.name,'edition':'Meerut','status':'ready',
        'delivery_allowed':True,'external_delivery_performed':False,
        'generated_at':datetime.now(IST).isoformat(),'selection_policy':policy_info(policy),
        'article_count':len(clips),
        'sentiment_counts':dict(Counter(c['selection_review']['sentiment'] for c in clips)),
        'counts_by_newspaper':dict(Counter(c['publication'] for c in clips)),
        'files':[{'path':'collage.png','media_type':'image/png','width':3332,'height':3744,'sha256':expected}],
        'articles':[{'id':c['id'],'publication':c['publication'],'headline':c.get('headline',''),
                     'sentiment':c['selection_review']['sentiment']} for c in clips],
        'ready_clips_sha256':digest(out/'ready-clips.json'),
        'collage_manifest_sha256':digest(out/'collage/manifest.json')}
    atomic_json(manifest_path,manifest)
    return manifest_path,manifest


def read_handoff(path,expected_date=None):
    """Validate the portable handoff before passing its PNG to a sender.

    Defaults to today's Indian date, so a previous day's file is never selected
    implicitly. Pass an explicit historical date only for an intentional replay.
    """
    path=Path(path).resolve();data=read_json(path)
    expected_date=expected_date or datetime.now(IST).strftime('%Y-%m-%d')
    if (data.get('schema_version')!=1 or data.get('status')!='ready' or
        data.get('delivery_allowed') is not True or data.get('date')!=expected_date):
        raise ValueError('Handoff is blocked, stale or has an unsupported schema')
    files=data.get('files',[])
    if len(files)!=1 or files[0].get('media_type')!='image/png':
        raise ValueError('Expected exactly one final PNG')
    image=(path.parent/files[0]['path']).resolve()
    if not image.is_relative_to(path.parent):raise ValueError('Handoff image path escapes its folder')
    if digest(image)!=files[0]['sha256']:raise ValueError('Handoff image checksum mismatch')
    with Image.open(image) as im:
        if im.size!=(3332,3744):raise ValueError('Unexpected handoff canvas size')
    return image,data
