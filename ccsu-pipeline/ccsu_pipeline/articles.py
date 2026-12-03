"""Reviewed article boundaries and publisher-local duplicate handling."""
import hashlib
import re

from .common import union_boxes, aliases_in, family
from .rendering import valid_rect

DUPLICATE_POLICY = {
    'scope': 'same_newspaper_same_date',
    'cross_newspaper_deduplication': False,
    'automatic_match': 'identical_complete_clipping_pixels',
    'other_duplicates': 'explicit_source_bound_editorial_review',
}


def article_id(publication, item, region):
    raw = f"{publication}|{item['section']}|{item['page']}|{region['id']}"
    return publication + '-' + item['section'] + f"-p{item['page']:02d}-" + hashlib.sha256(raw.encode()).hexdigest()[:12]


def add_reviewed_candidates(candidates, publication, item, source_sha256, additions, page_rect):
    """Recover visually discovered OCR misses; discovery never grants approval."""
    result = list(candidates)
    seen = {c['id'] for c in result}
    for entry in additions or []:
        if (entry.get('publication'), entry.get('section'), entry.get('page')) != (publication, item['section'], item['page']):
            continue
        if entry.get('source_sha256') != source_sha256:
            raise ValueError('Source changed for a manually discovered article; renew the source-page discovery review')
        key = entry.get('key', '')
        if not re.fullmatch('[a-z0-9-]+', key):
            raise ValueError('Manual article discovery needs a stable key')
        cid = 'manual-' + key
        if cid in seen:
            raise ValueError('Duplicate manual article discovery key')
        text = entry.get('verified_source_text', '')
        hits = aliases_in(text)
        if (entry.get('complete_source_page_reviewed') is not True or len(entry.get('note', '').strip()) < 30
                or not hits or not entry.get('headline', '').strip()):
            raise ValueError('Manual discovery needs a reviewed source page, explicit CCSU transcription, headline and evidence')
        box = list(valid_rect(entry['bbox_points'], page_rect))
        result.append(dict(id=cid, bbox_points=box, headline=entry['headline'], text=text,
                           aliases=hits, evidence=[text], semantic_match=True,
                           layout_method='source_bound_manual_discovery', layout_review_required=True,
                           discovery_note=entry['note'], review_reasons=['Visually discovered OCR miss; complete article selection still requires review']))
        seen.add(cid)
    return result


def expand_articles(candidates, publication, item, source_sha256, boundaries):
    result = []
    for original in candidates:
        parent_id = article_id(publication, item, original)
        boundary = boundaries.get(parent_id)
        if not boundary:
            result.append(original)
            continue
        if boundary.get('source_sha256') != source_sha256:
            c = dict(original)
            c.setdefault('review_reasons', []).append('Source changed; independently headed articles need a fresh boundary review')
            result.append(c)
            continue
        if boundary.get('independent_articles_verified') is not True or len(boundary.get('note', '')) < 30:
            raise ValueError('Separating a publisher group requires a complete source-page boundary review')
        children = boundary.get('articles', [])
        if not children:
            raise ValueError('A reviewed group must retain its independently headed articles for individual decisions')
        seen = set()
        for child in children:
            key = child.get('key', '')
            if not re.fullmatch('[a-z0-9-]+', key) or key in seen:
                raise ValueError('Article split keys must be unique and stable')
            seen.add(key)
            parts = child['parts_points']
            c = dict(original, id=original['id'] + '::' + key,
                     headline=child['headline'], bbox_points=union_boxes(parts),
                     proposed_parts_points=parts,
                     proposed_parts_layout=child.get('parts_layout', 'source'),
                     proposed_parts_width_points=child.get('parts_width_points'),
                     parent_candidate_id=parent_id, article_key=key, boundary_review_note=boundary['note'],
                     layout_method='reviewed_independent_article', layout_review_required=True)
            # Parent text can contain several independent stories; do not present it as this child's text.
            c.pop('text', None)
            result.append(c)
    return result


def mark_identical_captures(articles):
    """Never compare across publishers; preserve distinct updates and different stories."""
    seen = {}
    for c in articles:
        if c.get('review_status') != 'approved':
            continue
        sha = c.get('image_sha256')
        if not sha:
            continue
        key = (c.get('date'), family(c['publication']), sha)
        if key in seen:
            c.update(review_status='excluded', duplicate_of=seen[key],
                     review_note='Repeated complete clipping from the same newspaper/date; identical pixels retained once.')
        else:
            seen[key] = c['id']


def validate_duplicate_targets(candidate, targets):
    if not targets or any(t['id']==candidate['id'] or
                          (not DUPLICATE_POLICY.get('cross_newspaper_deduplication') and family(t['publication'])!=family(candidate['publication'])) or
                          t.get('date')!=candidate.get('date') for t in targets):
        raise ValueError('A duplicate can reference only another clipping from the same newspaper and date')
