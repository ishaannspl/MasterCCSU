"""Crop sanity check for the accepted clippings of one run date. Read-only on the pipeline's data.

It looks for the failures a reviewer most often misses:
  * HEADLINE_CUT  - printed text touches the top edge of the clip (the headline or its first line is cut off)
  * EDGE_CUT      - printed text touches the left, right or bottom edge (a column or last line may be missing)
  * UNVERIFIED_BOX - the reviewed box is almost the pipeline's own OCR proposal (layout_review_required), i.e. it looks
                     accepted without being corrected against the full page

A flag means "open the proof image and look". Once the clip is confirmed (or fixed), record that with:
    python crop_check.py --date DATE --ack CLIP_ID --note "what you checked"
An acknowledgement is bound to the clip's source hash and box, so changing the crop makes it flag again.

Usage:  python crop_check.py --date 2026-11-07
Exit code 0 = nothing unresolved, 1 = clips still need a look, 2 = nothing to check / bad input.
Writes only runs/DATE/crop-check.json and runs/DATE/crop-ack.json.
"""
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import agent_tools as T
BAND = 3            # pixel rows/columns examined at each edge
INK = 140           # greyscale below this counts as printed ink
MIN_FRAGMENTS = 10  # many short ink pieces on an edge = letters cut through (a ruled border is one long piece)
MIN_SHARE = 0.08    # share of the edge that carries ink
SHORT_RUN = 14
IOU_UNVERIFIED = 0.70


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def edge_profile(image):
    """For each edge: (number of short ink fragments, share of the edge that is ink)."""
    grey = image.convert('L')
    w, h = grey.size
    px = grey.load()

    def scan(lines):
        ink = [any(px[x, y] < INK for x, y in line) for line in lines]
        runs, cur = [], 0
        for v in ink:
            if v:
                cur += 1
            elif cur:
                runs.append(cur)
                cur = 0
        if cur:
            runs.append(cur)
        short = sum(1 for r in runs if r <= SHORT_RUN)
        return short, sum(runs) / max(1, len(ink))

    return {
        'top': scan([[(x, y) for y in range(min(BAND, h))] for x in range(w)]),
        'bottom': scan([[(x, y) for y in range(max(0, h - BAND), h)] for x in range(w)]),
        'left': scan([[(x, y) for x in range(min(BAND, w))] for y in range(h)]),
        'right': scan([[(x, y) for x in range(max(0, w - BAND), w)] for y in range(h)]),
    }


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


STOPWORDS = {
    'से', 'तक', 'में', 'पर', 'ने', 'का', 'के', 'की', 'को', 'है', 'हैं', 'थी', 'था', 'थे',
    'भी', 'और', 'या', 'हुआ', 'हुई', 'हुए', 'दिया', 'गया', 'गई', 'गए', 'इस', 'बार', 'हर',
    'एक', 'दो', 'तीन', 'चार', 'पांच', 'छह', 'सात', 'आठ', 'नौ', 'दस', 'आज', 'कल'
}
FATAL_CODES = {'HEADLINE_NOT_IN_CLIP', 'MISSING_CLIP'}


def tokenize_headline(text):
    return [w for w in re.findall(r'[\u0900-\u097FA-Za-z0-9]+', text) if w not in STOPWORDS and len(w) >= 2]


def ocr_clip_image(clip_path):
    worker = ROOT / 'ccsu_pipeline' / 'vendor' / 'ocr_worker.cjs'
    models = ROOT / '.cache' / 'ocr-models'
    if not worker.exists() or not Path(clip_path).exists():
        return ""
    try:
        proc = subprocess.Popen(
            ['node', str(worker), str(models)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8'
        )
        req = json.dumps({'id': 'clip', 'path': str(clip_path), 'tsv': False}) + '\n'
        out, _ = proc.communicate(input=req, timeout=25)
        res = json.loads(out)
        return res.get('text', '')
    except Exception:
        return ""


def verify_clip_headline(date, cid, headline, box=None, parts=None, clip_path=None):
    tokens = tokenize_headline(headline)
    if not tokens:
        return True, "No significant tokens in headline"

    pub, sec, page = T.parse_id(cid)
    words = T.ocr_words(date, pub, sec, page)

    if words:
        inside = []
        tol = 3.0
        if parts:
            for p in parts:
                inside.extend([w for w in words if (p[0] - tol <= (w['bbox'][0]+w['bbox'][2])/2 <= p[2] + tol) and (p[1] - tol <= (w['bbox'][1]+w['bbox'][3])/2 <= p[3] + tol)])
        elif box:
            inside = [w for w in words if (box[0] - tol <= (w['bbox'][0]+w['bbox'][2])/2 <= box[2] + tol) and (box[1] - tol <= (w['bbox'][1]+w['bbox'][3])/2 <= box[3] + tol)]
        
        found = []
        for t in tokens:
            if any(t in w.get('text', '') or t in w.get('subwords', []) or (len(w.get('text', '')) >= 3 and w.get('text', '') in t) for w in inside):
                found.append(t)
                
        match_ratio = len(found) / max(1, len(tokens))
        if match_ratio >= 0.4 and len(found) >= 1:
            return True, f"Matched {len(found)}/{len(tokens)} tokens via page OCR"
        
    # If page words didn't give enough matches (e.g. custom font encoding in PDF), try direct clip image OCR
    if clip_path and Path(clip_path).exists():
        clip_text = ocr_clip_image(clip_path)
        clip_found = [t for t in tokens if t in clip_text]
        clip_ratio = len(clip_found) / max(1, len(tokens))
        if clip_ratio >= 0.4 and len(clip_found) >= 1:
            return True, f"Matched {len(clip_found)}/{len(tokens)} tokens via clip OCR"

    if words:
        page_found = [t for t in tokens if any(t in w.get('text', '') or t in w.get('subwords', []) for w in words)]
        missing = [t for t in tokens if t not in found]
        if len(page_found) >= max(1, 0.4 * len(tokens)):
            return False, f"headline not in clip ({len(found)}/{len(tokens)} tokens, missing: {', '.join(missing[:4])}), but found on page {page} - adjust crop box"
        else:
            return False, f"headline not in clip ({len(found)}/{len(tokens)} tokens, missing: {', '.join(missing[:4])}) and not found on page {page} - possible page mismatch"

    missing = tokens
    return False, f"headline not in clip (0/{len(tokens)} tokens found, missing: {', '.join(missing[:4])})"


def check(date):
    run = ROOT / 'runs' / date
    decisions = read_json(run / 'decisions.json')
    manifest = read_json(run / 'manifest.json', {})
    if not decisions:
        return None, f'No decisions found for {date}'
    candidates = {c['id']: c for c in manifest.get('candidates', [])}
    acks = read_json(run / 'crop-ack.json', {})
    rows = []
    for cid, d in sorted(decisions.items()):
        if d.get('decision') != 'accept' or str(cid).startswith('page:'):
            continue
        clip = run / 'selected' / f'{cid}.png'
        row = {'id': cid, 'headline': d.get('headline', ''), 'flags': [], 'acknowledged': False}
        if not clip.exists():
            row['flags'].append(('MISSING_CLIP', 'The accepted clip image was not produced; rebuild with daily --offline'))
            rows.append(row)
            continue
        with Image.open(clip) as im:
            edges = edge_profile(im)
        top_f, top_s = edges['top']
        if top_f >= MIN_FRAGMENTS and top_s >= MIN_SHARE:
            row['flags'].append(('HEADLINE_CUT', f'printed text touches the top edge ({top_f} pieces) - check that the full headline is inside'))
        for side in ('left', 'right', 'bottom'):
            f, s = edges[side]
            if f >= MIN_FRAGMENTS and s >= MIN_SHARE:
                row['flags'].append(('EDGE_CUT', f'printed text touches the {side} edge ({f} pieces) - check no column or last line is missing'))
        cand = candidates.get(cid) or {}
        box = d.get('bbox_points')
        # bbox_points is the pipeline's own OCR proposal (crop_bbox_points becomes the reviewed crop after a rebuild);
        # quick_review.py apply falls back to the proposal when a decision gives no box of its own
        proposals = [b for b in (cand.get('bbox_points'),) if b and len(b) == 4]
        if cand.get('layout_review_required') and box and len(box) == 4 and proposals and not d.get('parts_points'):
            overlap = max(iou(box, b) for b in proposals)
            if overlap >= IOU_UNVERIFIED:
                row['flags'].append(('UNVERIFIED_BOX', f'the box is {overlap:.0%} the same as the OCR proposal - confirm it against the full page'))
        
        # Verify headline
        hl_ok, hl_msg = verify_clip_headline(date, cid, d.get('headline', ''), box=box, parts=d.get('parts_points'), clip_path=clip)
        if not hl_ok:
            row['flags'].append(('HEADLINE_NOT_IN_CLIP', hl_msg))

        ack = acks.get(cid)
        has_fatal = any(f[0] in FATAL_CODES for f in row['flags'])
        if row['flags'] and ack and ack.get('source_sha256') == d.get('source_sha256') and ack.get('bbox') == box:
            if not has_fatal or ack.get('override_fatal'):
                row['acknowledged'] = True
                row['ack_note'] = ack.get('note', '')
        rows.append(row)
    return rows, None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--date', required=True)
    p.add_argument('--ack', metavar='CLIP_ID', help='record that this clip was looked at and is correct')
    p.add_argument('--note', default='')
    p.add_argument('--force', action='store_true', help='allow acknowledging fatal errors (e.g. HEADLINE_NOT_IN_CLIP)')
    args = p.parse_args()
    if not (ROOT / 'runs' / args.date).is_dir():
        print(f'No run folder for {args.date}')
        return 2
    if args.ack:
        if len(args.note.strip()) < 15:
            print('Add --note with what you checked (at least a short sentence).')
            return 2
        decisions = read_json(ROOT / 'runs' / args.date / 'decisions.json', {})
        d = decisions.get(args.ack)
        if not d or d.get('decision') != 'accept':
            print('That clip id is not an accepted clip of this date.')
            return 2
        path = ROOT / 'runs' / args.date / 'crop-ack.json'
        acks = read_json(path, {})
        acks[args.ack] = {'note': args.note.strip(), 'source_sha256': d.get('source_sha256'), 'bbox': d.get('bbox_points'),
                          'override_fatal': bool(args.force),
                          'at': datetime.now().astimezone().isoformat(timespec='seconds')}
        path.write_text(json.dumps(acks, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'Recorded: {args.ack}')
        return 0
    rows, error = check(args.date)
    if error:
        print(error)
        return 2
    open_items = [r for r in rows if r['flags'] and not r['acknowledged']]
    print(f'Crop check {args.date}: {len(rows)} accepted clips, {len(open_items)} need a look, '
          f'{sum(1 for r in rows if r["acknowledged"])} already confirmed')
    for r in rows:
        if not r['flags']:
            continue
        mark = 'OK (confirmed)' if r['acknowledged'] else 'LOOK'
        print(f'\n[{mark}] {r["id"]}  {r["headline"][:60]}')
        for code, text in r['flags']:
            print(f'    {code}: {text}')
    report = {'date': args.date, 'checked_at': datetime.now().astimezone().isoformat(timespec='seconds'),
              'accepted_clips': len(rows), 'unresolved': [r['id'] for r in open_items],
              'rows': [{**r, 'flags': [{'code': c, 'text': t} for c, t in r['flags']]} for r in rows]}
    (ROOT / 'runs' / args.date / 'crop-check.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if open_items:
        print('\nFor each LOOK clip: open runs/%s/proofs/<id>-page.png and <id>-crop.png. If the crop is wrong, correct it with'
              % args.date)
        print('  run.cmd review ... --bbox/--part ...   and rebuild. If it is correct, run:')
        print('  python crop_check.py --date %s --ack <id> --note "what you checked"' % args.date)
        return 1
    print('\nAll clips are either clean or confirmed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
