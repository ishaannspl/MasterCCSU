"""Fail-closed editorial gate. Sentiment requires a complete-article review."""
import hashlib
import json
from pathlib import Path
import re
import shutil

from .common import atomic_json,digest,read_json

POLICY_PATH=Path(__file__).resolve().parents[1]/'selection-policy.json'
CATEGORIES=('achievement','research','collaboration','meaningful_event','student_benefit','community_benefit',
            'routine_notice','security_restriction','other')
SENTIMENTS=('positive','neutral','negative','mixed','uncertain')
RELEVANCE=('direct_ccsu','affiliated_only','venue_only','incidental','unrelated','uncertain')

def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def load_policy(path=None):
    policy=read_json(Path(path) if path else POLICY_PATH)
    legacy=policy.get('id')=='strict-positive-ccsu' and policy.get('version')==1
    current=policy.get('id')=='positive-neutral-ccsu' and policy.get('version')==2
    if not (legacy or current):
        raise ValueError('Unsupported selection policy')
    valid_sentiments=policy.get('allowed_sentiment')=='positive' if legacy else set(policy.get('allowed_sentiments',[]))=={'positive','neutral'}
    if (not valid_sentiments or policy.get('required_relevance')!='direct_ccsu'
        or policy.get('uncertain_action')!='pending_review'
        or set(policy.get('allowed_categories',[]))!=set(CATEGORIES[:6] if legacy else CATEGORIES)):
        raise ValueError('Selection requires the supported sentiments, direct CCSU involvement and complete review')
    return policy

def policy_info(policy):
    return {k:policy[k] for k in ('id','version','name')}|{'fingerprint':fingerprint(policy)}

def crop_binding(source_sha256,box,parts=None,parts_layout=None,parts_width_points=None):
    value={'source_sha256':source_sha256,'bbox_points':box,'parts_points':parts or []}
    if parts_layout not in (None,'source'):
        value.update(parts_layout=parts_layout,parts_width_points=parts_width_points)
    return fingerprint(value)

def make_assessment(policy,decision,*,sentiment,relevance,category,adverse_context,evidence,complete_article_checked):
    assessment={'policy_fingerprint':fingerprint(policy),'sentiment':sentiment,'relevance':relevance,
                'category':category,'adverse_context':adverse_context,'evidence':evidence,
                'complete_article_checked':complete_article_checked,
                'crop_binding':crop_binding(decision['source_sha256'],decision.get('bbox_points'),decision.get('parts_points'),decision.get('parts_layout'),decision.get('parts_width_points'))}
    return assessment

def assessment_problem(policy,assessment,source_sha256,box,parts=None,parts_layout=None,parts_width_points=None):
    if not isinstance(assessment,dict):return 'Editorial selection review missing; earlier approval cannot be reused'
    if assessment.get('policy_fingerprint')!=fingerprint(policy):return 'Selection policy changed; review required'
    if assessment.get('crop_binding')!=crop_binding(source_sha256,box,parts,parts_layout,parts_width_points):return 'Crop changed after editorial review'
    if assessment.get('complete_article_checked') is not True:return 'Complete article and source page were not checked'
    allowed=policy.get('allowed_sentiments',[policy.get('allowed_sentiment')])
    if assessment.get('sentiment') not in allowed:return 'Selection sentiment is ineligible; negative, mixed or uncertain coverage cannot pass'
    if assessment.get('relevance')!='direct_ccsu':return 'Selection requires meaningful direct CCSU involvement; venue or affiliation alone is insufficient'
    if assessment.get('category') not in policy['allowed_categories']:return 'Unsupported news category is ineligible'
    if assessment.get('adverse_context')!='none':return 'Adverse or uncertain CCSU context is ineligible'
    if not isinstance(assessment.get('evidence'),str) or len(assessment['evidence'].strip())<20:
        return 'Article meaning and direct CCSU involvement need an explicit evidence note'
    return None

def export_selected(clips,out,policy):
    """The final folder contains only current, policy-approved generated exports."""
    folder=out/'selected';folder.mkdir(exist_ok=True)
    index=folder/'.owned-clips.json'
    previous=read_json(index).get('files',[]) if index.exists() else []
    current={Path(c['image_file']).name for c in clips}
    for name in previous:
        path=folder/name
        if isinstance(name,str) and re.fullmatch(r'[a-z0-9_-]+\.png',name) and path.resolve().parent==folder.resolve() and name not in current:
            path.unlink(missing_ok=True)
    selected=[]
    for clip in clips:
        problem=assessment_problem(policy,clip.get('selection_review'),clip['source_sha256'],
                                   clip.get('reviewed_bbox_points'),clip.get('crop_parts_points'),clip.get('crop_parts_layout'),clip.get('crop_parts_width_points'))
        if problem:raise ValueError('Ineligible image cannot be exported: '+problem)
        source=out/clip['image_file']
        if not source.resolve().is_relative_to(out.resolve()):raise ValueError('Candidate image is outside this run')
        if digest(source)!=clip['image_sha256']:raise ValueError('Candidate image changed after review')
        dest=folder/source.name
        if source.resolve()!=dest.resolve():shutil.copyfile(source,dest)
        selected.append(dict(clip,candidate_image_file=clip['image_file'],image_file=dest.relative_to(out).as_posix()))
    atomic_json(index,{'policy':policy_info(policy),'files':sorted(current)})
    return selected
