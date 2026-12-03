"""Local source geometry catalog. Models select IDs, never invent crop coordinates.

OCR lines are atomic. Publisher regions remain separately labelled hints; optional
Paddle detections add photographs/captions/layout regions. Mapping is not approval.
"""
import csv
import io
import json
from functools import lru_cache
from pathlib import Path
from statistics import median
from types import SimpleNamespace

import pymupdf
from PIL import Image, ImageDraw

from .common import atomic_json, digest, read_json, union_boxes
from .inspection import source_item
from .rendering import valid_rect
from .selection import fingerprint
from .vendor.inext_daily import OCR

VERSION = 'source-components-v1'


def catalog(tsv, page_points, publisher=(), detections=(), pixels_per_point=2.5, warnings=None):
    bounds = pymupdf.Rect(page_points)
    warnings = [] if warnings is None else warnings
    grouped = {}
    header = 'level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n'
    if tsv and not tsv.lstrip('\ufeff').startswith('level\t'):
        tsv = header + tsv
    for word in csv.DictReader(io.StringIO(tsv or ''), delimiter='\t', quoting=csv.QUOTE_NONE):
        if word.get('level') != '5' or not word.get('text', '').strip():
            continue
        key = tuple(word[k] for k in ('page_num', 'block_num', 'par_num', 'line_num'))
        x, y, w, h = [float(word[k])/pixels_per_point for k in ('left', 'top', 'width', 'height')]
        grouped.setdefault(key, []).append((word['text'], [x, y, x+w, y+h]))
    entries = []

    def add(kind, box, text='', origin='local_ocr'):
        rect = pymupdf.Rect(box) & bounds
        if origin.startswith('publisher:') and (rect.is_empty or min(rect.width, rect.height) < 2):
            warnings.append('Ignored invalid publisher hint ' + origin)
            return
        valid_rect(list(rect), bounds)
        rounded = [round(v, 4) for v in rect]
        uid = kind + '-' + fingerprint([origin, rounded, text])[:12]
        if not any(c['id'] == uid for c in entries):
            entries.append(dict(id=uid, kind=kind, bbox_points=rounded, text=text, origin=origin))

    for words in grouped.values():
        ordered = sorted(words, key=lambda w: w[1][0])
        chunks = []
        heights = [w[1][3] - w[1][1] for w in ordered]
        gaps = [max(0, b[1][0] - a[1][2]) for a, b in zip(ordered, ordered[1:])]
        # Tighter column gap multiplier (2.2x instead of 3x) so adjacent newspaper columns don't merge
        threshold = max(6, median(heights) * 0.75, (median(gaps) if len(gaps) > 2 else 0) * 2.2)
        for word in ordered:
            if not chunks or word[1][0] - chunks[-1][-1][1][2] > threshold:
                chunks.append([])
            chunks[-1].append(word)
        for chunk in chunks:
            b = union_boxes([w[1] for w in chunk])
            # Extra vertical breathing margin (4.5px) so Hindi upper/lower matras never get clipped
            margin_x = 3.0 / pixels_per_point
            margin_y = 4.5 / pixels_per_point
            add('text_line', [b[0] - margin_x, b[1] - margin_y, b[2] + margin_x, b[3] + margin_y], ' '.join(w[0] for w in chunk))

    for region in publisher:
        for box in region.get('source_components_points', [region.get('bbox_points')]):
            if box:
                add('publisher_region', box, origin='publisher:' + str(region['id']))

    for detection in detections:
        box = [v / pixels_per_point for v in detection['coordinate']]
        if float(detection.get('score', 0)) >= 0.45:
            add(str(detection['label']), box, origin='paddle_layout')

    return sorted(entries, key=lambda c: (c['bbox_points'][1], c['bbox_points'][0], c['id']))


def resolve_components(mapping, ids, headline_ids=()):
    if not ids or len(ids) != len(set(ids)):
        raise ValueError('Choose unique source component IDs')
    lookup = {c['id']: c for c in mapping['components']}
    if not set(ids) <= lookup.keys() or not set(headline_ids) <= set(ids):
        raise ValueError('Unknown source component or headline outside selected story')
    chosen = [lookup[i] for i in ids]

    # FIX: Block lazy selection of a single faulty publisher_region when OCR text lines exist
    has_text_lines = any(c['kind'] == 'text_line' for c in mapping['components'])
    if has_text_lines and all(c['kind'] == 'publisher_region' for c in chosen):
        raise ValueError(
            'Cannot rely solely on publisher_region; must explicitly select all story text_line, '
            'headline, and image/figure component IDs so columns and photos are not clipped'
        )

    parts = [c['bbox_points'] for c in chosen]
    # Require explicit selection of any text_line that significantly overlaps the selected region
    for c in mapping['components']:
        if c['kind'] != 'text_line' or c['id'] in ids:
            continue
        b = c['bbox_points']
        x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        if any(a[0] <= x <= a[2] and a[1] <= y <= a[3] for a in parts):
            raise ValueError('Selected region includes an unassigned text line; account for it explicitly')
    return parts


def resolve_story_group(mapping, stories):
    assigned = set()
    for story in stories:
        ids = story['component_ids']
        if assigned.intersection(ids):
            raise ValueError('Independent articles cannot share the same source components')
        assigned.update(ids)
        story['parts_points'] = resolve_components(mapping, ids, story['headline_component_ids'])
    return stories


@lru_cache(maxsize=1)
def paddle_model():
    try:
        from paddleocr import LayoutDetection
    except ImportError:
        raise RuntimeError('Optional Paddle layout backend is not installed; install it separately or use OCR mode') from None
    return LayoutDetection(model_name='PP-DocLayout_plus-L', device='cpu')


def paddle_boxes(image_path, model=None):
    model = model or paddle_model()
    result = next(iter(model.predict(str(image_path), batch_size=1, layout_nms=True)))
    data = result.json
    if callable(data):
        data = data()
    if isinstance(data, str):
        data = json.loads(data)
    return data.get('res', data)['boxes']


async def build_component_maps(out, cache, cfg, backend='paddle', targets=None):
    if backend not in ('ocr', 'paddle'):
        raise ValueError('Unknown component layout backend')
    manifest = read_json(out / 'manifest.json')
    targets = targets if targets is not None else manifest['candidates']
    folder = out / 'component-maps'
    folder.mkdir(exist_ok=True)
    index = dict(version=VERSION, date=out.name, backend=backend, pages=[], failures=[])
    previous = folder / 'index.json'
    if previous.exists():
        old = read_json(previous)
        if old.get('version') == VERSION and old.get('date') == out.name:
            index['pages'] = old.get('pages', [])
    log = (folder / 'ocr.log').open('w', encoding='utf-8')
    ocr = OCR(SimpleNamespace(node=cfg.get('node', 'node'), cache=str(cache)), log)
    seen = set()
    try:
        for target in targets:
            identity = f"{target['publication']}-{target['section']}-{target['page']:02d}"
            if identity in seen:
                continue
            seen.add(identity)
            index['pages'] = [p for p in index['pages'] if p['identity'] != identity]
            try:
                item, source = source_item(cache, out.name, target)
                image = folder / (identity + '-working.png')
                if 'image' in item:
                    with Image.open(source) as raw:
                        raw.convert('RGB').save(image)
                        bounds = [0, 0, raw.width / 2.5, raw.height / 2.5]
                else:
                    with pymupdf.open(source) as doc:
                        if len(doc) != 1:
                            raise ValueError('Expected a single source page')
                        bounds = list(doc[0].rect)
                        doc[0].get_pixmap(dpi=180, alpha=False).save(image)
                recognition = await ocr.recognize(image, source.parent)
                warnings = []
                detections = []
                active_backend = backend
                if backend == 'paddle':
                    try:
                        detections = paddle_boxes(image)
                    except RuntimeError as exc:
                        active_backend = 'ocr'
                        warnings.append(str(exc) + ' — fell back to OCR mode.')
                components = catalog(recognition.get('tsv'), bounds, item.get('regions', []), detections, warnings=warnings)
                if not components:
                    raise ValueError('No local components detected; cannot map the story')
                final_image = folder / (identity + '-' + digest(image)[:20] + '-source.png')
                if final_image.exists():
                    image.unlink()
                else:
                    image.replace(final_image)
                image = final_image
                data = dict(
                    version=VERSION,
                    date=out.name,
                    source_sha256=target['source_sha256'],
                    page_points=bounds,
                    source_image_sha256=digest(image),
                    backend=active_backend,
                    components=components,
                    source_image_file=str(image.relative_to(out)),
                    warnings=warnings + (['OCR/publisher mode may miss photos; never approve incomplete coverage.'] if active_backend == 'ocr' else [])
                )
                path = folder / (identity + '-' + fingerprint(data)[:20] + '.json')
                atomic_json(path, data)
                with Image.open(image) as raw:
                    overlay = raw.convert('RGB')
                    draw = ImageDraw.Draw(overlay)
                    for c in components:
                        b = [round(v * 2.5) for v in c['bbox_points']]
                        draw.rectangle(b, outline='#db274d', width=2)
                    overlay.thumbnail((1500, 2000))
                    overlay.save(folder / (identity + '-overlay.jpg'))
                index['pages'].append(dict(
                    identity=identity,
                    map_file=str(path.relative_to(out)),
                    map_sha256=digest(path),
                    components=len(components)
                ))
            except Exception as exc:
                reason = type(exc).__name__ + ': component mapping unavailable'
                if isinstance(exc, RuntimeError) and str(exc).startswith('Optional Paddle'):
                    reason = str(exc)
                index['failures'].append(dict(identity=identity, reason=reason))
    finally:
        await ocr.close()
        log.close()
    atomic_json(folder / 'index.json', index)
    return index


def load_component_map(out, candidate, relative=None):
    identity = f"{candidate['publication']}-{candidate['section']}-{candidate['page']:02d}"
    entry = None
    if relative is None:
        index = read_json(out / 'component-maps/index.json')
        entry = next((p for p in index['pages'] if p['identity'] == identity), None)
        if not entry:
            raise ValueError('No current component map for source page')
        relative = entry['map_file']
    path = (out / relative).resolve()
    if not path.is_relative_to((out / 'component-maps').resolve()):
        raise ValueError('Component map lies outside this run')
    if entry:
        if digest(path) != entry['map_sha256']:
            raise ValueError('Current component map index binding changed')
    mapping = read_json(path)
    if mapping.get('version') != VERSION or mapping.get('date') != out.name or mapping.get('source_sha256') != candidate['source_sha256']:
        raise ValueError('Component map is stale or belongs to another source')
    image = (out / mapping['source_image_file']).resolve()
    if not image.is_relative_to((out / 'component-maps').resolve()) or digest(image) != mapping['source_image_sha256']:
        raise ValueError('Component map source pixels changed')
    return path, mapping