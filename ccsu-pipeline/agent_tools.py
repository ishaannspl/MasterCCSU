"""Mechanical helpers for the review agent: everything that does not need judgement is done here, not by the model.

    python agent_tools.py trim     --date D [--dry-run]   tighten accepted boxes (page-edge marks, neighbour slivers) and drop same-paper duplicates
    python agent_tools.py coverage --date D               CCSU mentions that no accepted clip covers (stories a big region may have swallowed)
    python agent_tools.py sheets   --date D               contact sheets of the accepted clips (one picture per six clips) for the visual check
    python agent_tools.py view     --date D --id ID --box L T R B [--out FILE]   page picture with a ruler in page points + the OCR lines inside

Reads runs/DATE and .cache/<paper>/DATE; writes only under runs/DATE/agent/ (and, for `trim`, decisions through quick_review.py apply).
"""
import argparse
import collections
import hashlib
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
NL = chr(10)
S180 = 180 / 72   # pixels per page point of the cached 180 dpi page images


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def run_dir(date):
    return ROOT / 'runs' / date


def agent_dir(date):
    d = run_dir(date) / 'agent'
    d.mkdir(parents=True, exist_ok=True)
    return d


try:
    from ccsu_pipeline.common import family as _family, EDITIONS as _EDITIONS
except Exception:  # keep the tools usable even if the package cannot be imported
    _EDITIONS = {'amarujala-ghaziabad': 1, 'hindustan-ghaziabad': 1, 'jagran-ghaziabad': 1}
    _family = lambda k: str(k).replace('-ghaziabad', '')
ID_RE = re.compile(r'^(?P<pub>' + ''.join(re.escape(k) + '|' for k in sorted(_EDITIONS, key=len, reverse=True)) + r'[a-z]+)-(?P<section>.+)-p(?P<page>\d+)-[0-9a-f]{12}$')


def parse_id(cid):
    m = ID_RE.match(cid)
    return (m['pub'], m['section'], int(m['page'])) if m else (None, None, None)


# ----------------------------------------------------------------------------------------------- page access
def page_files(date, pub, section, page):
    cache = ROOT / '.cache' / pub / date
    return {'pdf': cache / f'page-{page:02d}.pdf', 'png180': cache / f'page-{page:02d}-180dpi.png',
            'orig': cache / f'{section}-{page:02d}-original-pixels.png', 'cache': cache}


def render(date, pub, section, page, rect, scale=3.0):
    """Region of a page (page points) as a PIL image, or None."""
    f = page_files(date, pub, section, page)
    x0, y0, x1, y1 = rect
    if f['pdf'].exists():
        import pymupdf
        with pymupdf.open(f['pdf']) as doc:
            pg = doc[0]
            r = pymupdf.Rect(max(0, x0), max(0, y0), min(pg.rect.x1, x1), min(pg.rect.y1, y1))
            pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=r, alpha=False)
            return Image.open(io.BytesIO(pix.tobytes('png'))).convert('RGB'), scale, (r.x0, r.y0)
    img = f['orig'] if f['orig'].exists() else (f['png180'] if f['png180'].exists() else None)
    if not img:
        return None
    with Image.open(img) as im:
        W, H = im.size[0] / S180, im.size[1] / S180
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        return im.convert('RGB').crop((round(x0 * S180), round(y0 * S180), round(x1 * S180), round(y1 * S180))), S180, (x0, y0)


def ocr_words(date, pub, section, page):
    """OCR words (bbox in page points) when the page was OCR-scanned or PDF-backed, else None."""
    from ccsu_pipeline.vendor.inext_daily import words_from_tsv
    f = page_files(date, pub, section, page)
    img = f['orig'] if f['orig'].exists() else (f['png180'] if f['png180'].exists() else None)
    if not img:
        if f['pdf'].exists():
            import pymupdf
            try:
                with pymupdf.open(f['pdf']) as doc:
                    if len(doc) > 0:
                        raw = doc[0].get_text('words')
                        words = []
                        for w in raw:
                            txt = w[4]
                            subwords = [s for s in re.split(r'[A-Za-z\W_]+', txt) if s]
                            words.append({'text': txt, 'bbox': [w[0], w[1], w[2], w[3]], 'subwords': subwords})
                        return words
            except Exception:
                pass
        return None
    ocr = read_json(f['cache'] / (hashlib.sha256(img.read_bytes()).hexdigest() + '.tsv-ocr.json'))
    return words_from_tsv(ocr.get('tsv')) if ocr else None


def text_lines(words, box):
    """OCR lines inside box: [(y0, y1, x0, x1, text)] top to bottom."""
    rows = collections.defaultdict(list)
    for w in words:
        b = w['bbox']
        if box[0] <= b[0] <= box[2] and box[1] <= b[1] <= box[3]:
            rows[round(b[1] / 6)].append(w)
    out = []
    for k in sorted(rows):
        r = sorted(rows[k], key=lambda a: a['bbox'][0])
        out.append((min(a['bbox'][1] for a in r), max(a['bbox'][3] for a in r), r[0]['bbox'][0], r[-1]['bbox'][2], ' '.join(a['text'] for a in r)))
    return out


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1])
    ub = (b[2] - b[0]) * (b[3] - b[1])
    return inter / (ua + ub - inter) if ua + ub - inter > 0 else 0.0, inter / max(1e-9, min(ua, ub))


DECISIONS_OVERRIDE = None   # tests only: path of a decisions file to use instead of runs/DATE/decisions.json


def accepted(date):
    d = read_json(DECISIONS_OVERRIDE or run_dir(date) / 'decisions.json', {}) or {}
    return {k: v for k, v in d.items() if v.get('decision') == 'accept'}


def boxes_of(v):
    """All rectangles that make up an accepted clip."""
    if v.get('parts_points'):
        return [list(p) for p in v['parts_points']]
    return [list(v['bbox_points'])] if v.get('bbox_points') else []


# ----------------------------------------------------------------------------------------------- trim + dedupe
def _clusters(img):
    """Row clusters of ink: [(row0, row1, max_runs, has_colour)] using a sampled scan."""
    px = img.load()
    w, h = img.size
    kind = []
    for y in range(h):
        dark = sat = runs = 0
        prev = False
        for x in range(0, w, 2):
            r, g, b = px[x, y]
            ink = max(r, g, b) < 130 or (max(r, g, b) - min(r, g, b) > 90)
            if max(r, g, b) < 110:
                dark += 1
            elif max(r, g, b) - min(r, g, b) > 90:
                sat += 1
            if ink and not prev:
                runs += 1
            prev = ink
        kind.append((dark > 2 or sat > 2, runs, sat > 2))
    out, y = [], 0
    while y < h:
        if kind[y][0]:
            y0, runs, col = y, 0, False
            while y < h and kind[y][0]:
                runs = max(runs, kind[y][1])
                col = col or kind[y][2]
                y += 1
            out.append((y0, y, runs, col))
        else:
            y += 1
    return out


def trim_box(date, pub, section, page, box, max_cut=22.0):
    """Tighten a box at its top and bottom: cut graphic marks (colour dots, rules) and partial neighbour lines at the edge."""
    got = render(date, pub, section, page, box)
    if not got:
        return box, []
    img, sc, (ox, oy) = got
    cl = _clusters(img)
    if len(cl) < 3:
        return box, []
    heights = sorted((c[1] - c[0]) for c in cl if c[2] > 8)
    med = heights[len(heights) // 2] if heights else 0
    notes = []
    top, bottom = box[1], box[3]
    band = int(max_cut * sc)

    def is_junk(c, edge_dist):
        h = c[1] - c[0]
        graphic = c[2] <= 5 and h <= 16 * sc and edge_dist <= int(40 * sc)   # few ink runs and short: a dot, a rule, a registration mark
        sliver = bool(med) and c[2] > 5 and h < 0.55 * med and edge_dist <= band   # a cut-through line of the neighbouring story
        return graphic or sliver

    # bottom: walk upward while the last cluster is junk and a gap separates it from the next one
    cl2 = list(cl)
    while len(cl2) >= 3:
        last, prev = cl2[-1], cl2[-2]
        if is_junk(last, img.height - last[0]) and (last[0] - prev[1]) >= 0.8 * sc:
            cut = (prev[1] + 1.6 * sc)
            bottom = oy + min(cut, last[0]) / sc
            notes.append(f'bottom cut at {bottom:.1f}')
            cl2.pop()
        else:
            break
    while len(cl2) >= 3:
        first, nxt = cl2[0], cl2[1]
        if is_junk(first, first[1]) and (nxt[0] - first[1]) >= 0.8 * sc:
            cut = nxt[0] - 1.6 * sc
            top = oy + max(cut, first[1]) / sc
            notes.append(f'top cut at {top:.1f}')
            cl2.pop(0)
        else:
            break
    # [partial neighbour line][rule][story] at the top, or [story][rule][partial line] at the bottom: a printed rule separates stories
    def short_text(c):
        return c[2] > 5 and bool(med) and (c[1] - c[0]) < 0.95 * med

    def rule(c):
        return c[2] <= 5 and (c[1] - c[0]) <= 5 * sc   # thin separator: a hairline or a thin colour bar

    if len(cl2) >= 4 and short_text(cl2[0]) and cl2[0][1] <= band:
        i = 1
        while i < len(cl2) - 2 and rule(cl2[i]) and (cl2[i + 1][0] - cl2[i][1]) >= 0.8 * sc:
            i += 1
        if i >= 2 or (i == 1 and rule(cl2[1])):
            top = oy + (cl2[i][0] - 1.6 * sc) / sc
            notes.append(f'top cut at {top:.1f} (partial line + rule)')
    return [box[0], round(top, 1), box[2], round(bottom, 1)], notes


def cmd_trim(date, dry):
    acc = accepted(date)
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cand = {c['id']: c for c in manifest.get('candidates', [])}
    batch, report = {}, []
    # 1. same-paper duplicates: two accepted boxes on one page that overlap strongly are one story
    by_page = collections.defaultdict(list)
    for k, v in acc.items():
        pub, section, page = parse_id(k)
        if pub and v.get('bbox_points') and not v.get('parts_points'):
            by_page[(pub, section, page)].append(k)
    dropped = set()
    for key, ids in by_page.items():
        ids.sort(key=lambda k: -((acc[k]['bbox_points'][2] - acc[k]['bbox_points'][0]) * (acc[k]['bbox_points'][3] - acc[k]['bbox_points'][1])))
        for i, a in enumerate(ids):
            if a in dropped:
                continue
            for b in ids[i + 1:]:
                if b in dropped:
                    continue
                j, inner = iou(acc[a]['bbox_points'], acc[b]['bbox_points'])
                if j >= 0.6:
                    dropped.add(b)
                    ba, bb = acc[a]['bbox_points'], acc[b]['bbox_points']
                    uni = [min(ba[0], bb[0]), min(ba[1], bb[1]), max(ba[2], bb[2]), max(ba[3], bb[3])]
                    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
                    if area(uni) <= 1.6 * max(area(ba), area(bb)) and uni != list(ba):
                        sr = acc[a].get('selection_review') or {}
                        batch[a] = {'decision': 'accept', 'headline': acc[a].get('headline') or '', 'sentiment': sr.get('sentiment') or 'positive',
                                    'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.',
                                    'bbox_points': [round(x, 1) for x in uni]}
                        report.append(f'MERGE {b[-30:]} into {a[-30:]} (two partial boxes of one story) -> {[round(x, 1) for x in uni]}')
                    batch[b] = {'decision': 'reject', 'note': 'Same-paper repeat capture of the same story, kept once under ' + a[-12:], 'duplicate_of': a}
                    report.append(f'DUPLICATE {b[-30:]} of {a[-30:]} (iou {j:.2f}, overlap {inner:.2f})')
    # 2. edge clean-up of the remaining accepted boxes
    for k, v in acc.items():
        if k in dropped or not v.get('bbox_points') or v.get('parts_points'):
            continue
        pub, section, page = parse_id(k)
        if not pub:
            continue
        new, notes = trim_box(date, pub, section, page, v['bbox_points'])
        if notes and new != v['bbox_points']:
            sr = v.get('selection_review') or {}
            batch[k] = {'decision': 'accept', 'headline': v.get('headline') or '', 'sentiment': sr.get('sentiment') or 'neutral',
                        'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.',
                        'bbox_points': new}
            report.append(f'TRIM {k[-30:]} {[round(x, 1) for x in v["bbox_points"]]} -> {new}  ({"; ".join(notes)})')
    print(NL.join(report) if report else 'trim: nothing to change')
    if batch and not dry:
        f = agent_dir(date) / 'trim-batch.json'
        f.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(f)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0


# ----------------------------------------------------------------------------------------------- auto-snap
STOPWORDS = {
    'की', 'का', 'के', 'में', 'पर', 'से', 'को', 'ने', 'और', 'है', 'हैं', 'था',
    'थी', 'थे', 'हुआ', 'हुई', 'हुए', 'किया', 'गया', 'गई', 'गए', 'तक', 'एक',
    'यह', 'वह', 'तो', 'भी', 'ही', 'या', 'पर', 'कर', 'दिया', 'दिए', 'रहा', 'रही', 'रहे'
}


def clean_tokens(text):
    if not text:
        return []
    toks = re.findall(r'[\u0900-\u097FA-Za-z0-9]+', text)
    return [t for t in toks if len(t) >= 2 and t not in STOPWORDS]


def find_vertical_gutters(words, y0, y1, min_w=4.0):
    """Finds vertical white gutters (gaps between columns) between y0 and y1."""
    bands = []
    for w in words:
        b = w.get('bbox') or []
        if len(b) == 4 and max(b[1], y0) < min(b[3], y1):
            bands.append((b[0], b[2]))
    if not bands:
        return []
    bands.sort()
    merged = [list(bands[0])]
    for iv in bands[1:]:
        if iv[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], iv[1])
        else:
            merged.append(list(iv))
    gutters = []
    for i in range(len(merged) - 1):
        g0 = merged[i][1]
        g1 = merged[i+1][0]
        if g1 - g0 >= min_w:
            gutters.append((g0, g1, (g0 + g1) / 2))
    return gutters


def snap_box_to_text(words, headline='', story_text='', rough_box=None, margin=4.0):
    """
    Snap a rough bounding box to exact printed article boundaries.
    1. If full story_text is available: matches words and computes hull.
    2. Otherwise: uses headline tokens to anchor the banner, snaps columns to gutters,
       and walks lines down until story break.
    """
    if not words or not rough_box or len(rough_box) != 4:
        return rough_box

    x0, y0, x1, y1 = [float(v) for v in rough_box]

    # Case A: Rich story text available (e.g. Hindustan / Janwani)
    s_tokens = clean_tokens(story_text)
    if len(s_tokens) >= 15:
        token_set = set(s_tokens)
        matched_words = []
        for w in words:
            b = w.get('bbox')
            if b and (x0 - 50 <= b[0] <= x1 + 50) and (y0 - 50 <= b[1] <= y1 + 50):
                txt = w.get('text', '')
                if txt in token_set or any(t in txt for t in token_set if len(t) >= 3):
                    matched_words.append(w)
        if len(matched_words) >= 10:
            mb_x0 = min(w['bbox'][0] for w in matched_words)
            mb_y0 = min(w['bbox'][1] for w in matched_words)
            mb_x1 = max(w['bbox'][2] for w in matched_words)
            mb_y1 = max(w['bbox'][3] for w in matched_words)
            return [
                round(mb_x0 - margin, 1),
                round(mb_y0 - margin, 1),
                round(mb_x1 + margin, 1),
                round(mb_y1 + margin, 1)
            ]

    # Case B: Headline-based Column & Gutter Snapping
    h_tokens = clean_tokens(headline)
    h_matched = []
    for w in words:
        b = w.get('bbox')
        if b and (x0 - 40 <= (b[0]+b[2])/2 <= x1 + 140) and (y0 - 30 <= (b[1]+b[3])/2 <= min(y1, y0 + 100)):
            txt = w.get('text', '')
            for t in h_tokens:
                if t == txt or (len(t) >= 3 and (t in txt or txt in t)):
                    h_matched.append(w)
                    break

    if h_matched:
        h_matched.sort(key=lambda w: w['bbox'][1])
        min_hy = min(w['bbox'][1] for w in h_matched)
        banner_words = [w for w in h_matched if w['bbox'][1] <= min_hy + 35]
        if banner_words:
            hx0 = min(w['bbox'][0] for w in banner_words)
            hx1 = max(w['bbox'][2] for w in banner_words)
            hy0 = min(w['bbox'][1] for w in banner_words)
            hy1 = max(w['bbox'][3] for w in banner_words)

            if hx1 > x1 + 5.0:
                x1 = hx1 + margin
            if x0 < hx0 - 20.0:
                x0 = hx0 - margin
            if y0 < hy0 - 20.0:
                y0 = hy0 - margin

    # Gutter alignment
    gutters = find_vertical_gutters(words, max(y0, y0 + 15), min(y1, y1 - 10))
    if gutters:
        near0 = [g for g in gutters if abs(g[2] - x0) <= 18.0]
        if near0:
            x0 = min(near0, key=lambda g: abs(g[2] - x0))[2]
        near1 = [g for g in gutters if abs(g[2] - x1) <= 18.0]
        if near1:
            x1 = min(near1, key=lambda g: abs(g[2] - x1))[2]

    # Bottom line continuation
    col_words = [w for w in words if (x0 - 3.0 <= (w['bbox'][0]+w['bbox'][2])/2 <= x1 + 3.0) and (y0 - 2.0 <= w['bbox'][1] <= y1 + 100)]
    if col_words:
        col_words.sort(key=lambda w: w['bbox'][1])
        lines = []
        for w in col_words:
            b = w['bbox']
            if not lines or b[1] - max(x['bbox'][3] for x in lines[-1]) > 3.0:
                lines.append([w])
            else:
                lines[-1].append(w)

        best_y1 = y1
        for i in range(len(lines)):
            l = lines[i]
            l_bottom = max(w['bbox'][3] for w in l)
            if l_bottom >= y1 - 10:
                if i + 1 < len(lines):
                    nxt = lines[i+1]
                    nxt_top = min(w['bbox'][1] for w in nxt)
                    nxt_h = max(w['bbox'][3] - w['bbox'][1] for w in nxt)
                    gap = nxt_top - l_bottom
                    if gap >= 6.5 or nxt_h >= 8.5:
                        best_y1 = l_bottom
                        break
                best_y1 = max(best_y1, l_bottom)
        y1 = best_y1 + margin

    return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]


def cmd_snap(date, dry=False):
    """Snap all accepted candidate boxes to exact printed article boundaries."""
    acc = accepted(date)
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cand_map = {c['id']: c for c in manifest.get('candidates', [])}
    batch, report = {}, []

    for k, v in acc.items():
        if not v.get('bbox_points') or v.get('parts_points'):
            continue
        pub, section, page = parse_id(k)
        if not pub:
            continue
        words = ocr_words(date, pub, section, page)
        if not words:
            continue
        c = cand_map.get(k, {})
        headline = v.get('headline') or c.get('headline') or ''
        story_text = c.get('text') or ''
        old_box = v['bbox_points']
        new_box = snap_box_to_text(words, headline=headline, story_text=story_text, rough_box=old_box, margin=3.0)
        new_box = clamp_snap(old_box, new_box) if new_box else new_box
        new_box = region_cap(old_box, new_box, c.get('bbox_points')) if new_box else new_box
        if new_box and new_box != old_box:
            sr = v.get('selection_review') or {}
            batch[k] = {'decision': 'accept', 'headline': headline, 'sentiment': sr.get('sentiment') or 'neutral',
                        'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution (auto-snapped box).',
                        'bbox_points': new_box}
            report.append(f'SNAP {k[-30:]} {old_box} -> {new_box}')

    print(NL.join(report) if report else 'snap: nothing to change')
    if batch and not dry:
        f = agent_dir(date) / 'snap-batch.json'
        f.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(f)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0



# ----------------------------------------------------------------------------------------------- verify + repair boxes
CCSU_RE = re.compile(r'सीसीएसयू|चौधरी\s*चरण\s*सिंह\s*वि|सी\.?सी\.?एस\.?यू|CCSU|संगीता\s*शुक्ल|कुलपति', re.I)


def clamp_snap(old, new, max_shrink=6.0, max_grow=8.0):
    """A snap may tidy an edge, but must never cut into the box the reviewer drew (that cut the Jagran clip on 10 Nov)."""
    out = []
    for i, (o, n) in enumerate(zip(old, new)):
        lo_side = i < 2          # x0, y0: moving up/left grows the box
        shrink = (n - o) if lo_side else (o - n)
        if shrink > max_shrink:
            n = o + max_shrink if lo_side else o - max_shrink
        grow = (o - n) if lo_side else (n - o)
        cap = 0.0 if i == 3 else max_grow       # the bottom edge must not creep into the next story's first line
        if grow > cap:
            n = o - cap if lo_side else o + cap
        out.append(round(n, 1))
    return out


def region_cap(old, new, region, tol=10.0):
    """Automatic edge repair (snap, verify, edge guard, nudge) must not push a LEFT/RIGHT edge outward past the scanner's own story region
    (+tol). Each of those steps grows an edge a little, and together they walked boxes into the neighbouring story's columns on 2 Dec
    (Janwani 679 -> 710, Amar Ujala 154 -> 255). An edge already beyond the region (the reviewer drew it so) is only kept, never grown further."""
    try:
        if not region or len(region) != 4 or not new:
            return new
        out = [float(v) for v in new]
        old = [float(v) for v in old]
        out[0] = max(out[0], min(old[0], float(region[0]) - tol))
        out[2] = min(out[2], max(old[2], float(region[2]) + tol))
        return [round(v, 1) for v in out] if out[2] - out[0] > 20 else new
    except Exception:
        return new


def _lines(words, x0, x1, y0, y1):
    """Printed lines whose words centre inside the column span: [{'y0','y1','x0','x1','h','words'}] top to bottom."""
    sel = [w for w in words if w.get('bbox') and x0 - 1 <= (w['bbox'][0] + w['bbox'][2]) / 2 <= x1 + 1 and y0 <= (w['bbox'][1] + w['bbox'][3]) / 2 <= y1]
    sel.sort(key=lambda w: (w['bbox'][1] + w['bbox'][3]) / 2)
    out = []
    for w in sel:
        c = (w['bbox'][1] + w['bbox'][3]) / 2
        if out and abs(c - out[-1]['c']) <= max(3.0, 0.45 * (out[-1]['y1'] - out[-1]['y0'])):
            L = out[-1]
            L['words'].append(w)
            L['y0'] = min(L['y0'], w['bbox'][1]); L['y1'] = max(L['y1'], w['bbox'][3])
            L['x0'] = min(L['x0'], w['bbox'][0]); L['x1'] = max(L['x1'], w['bbox'][2])
        else:
            out.append({'c': c, 'y0': w['bbox'][1], 'y1': w['bbox'][3], 'x0': w['bbox'][0], 'x1': w['bbox'][2], 'words': [w]})
    for L in out:
        L['h'] = L['y1'] - L['y0']
    return out


def _median_h(words, box):
    hs = sorted((w['bbox'][3] - w['bbox'][1]) for w in words if w.get('bbox') and box[0] <= w['bbox'][0] <= box[2] and box[1] <= w['bbox'][1] <= box[3] and 4 <= (w['bbox'][3] - w['bbox'][1]) <= 30)
    return hs[len(hs) // 2] if hs else 10.0


def repair_edges(words, box, story_tokens=None, origin=None):
    """Moves each edge so that no printed word is cut by it. Returns (new_box, notes)."""
    x0, y0, x1, y1 = [float(v) for v in box]
    ox0, oy0, ox1, oy1 = [float(v) for v in (origin or box)]
    notes = []
    hmed = _median_h(words, box)
    # left / right: a word straddling a vertical edge means a column is cut
    for _ in range(2):
        right = [w for w in words if w.get('bbox') and w['bbox'][0] + 0.2 * (w['bbox'][2] - w['bbox'][0]) < x1 < w['bbox'][2] - 0.2 * (w['bbox'][2] - w['bbox'][0]) and y0 + 3 < (w['bbox'][1] + w['bbox'][3]) / 2 < y1 - 3 and (w['bbox'][3] - w['bbox'][1]) < 3 * hmed and (w['bbox'][2] - w['bbox'][0]) < 60 and w['bbox'][2] - x1 <= 8.0]
        if right:
            nx = min(max(w['bbox'][2] for w in right) + 1.5, ox1 + 10.0)
            if nx > x1:
                notes.append(f'right edge {x1:.1f} -> {nx:.1f} (a column was cut)')
                x1 = nx
        left = [w for w in words if w.get('bbox') and w['bbox'][0] + 0.2 * (w['bbox'][2] - w['bbox'][0]) < x0 < w['bbox'][2] - 0.2 * (w['bbox'][2] - w['bbox'][0]) and y0 + 3 < (w['bbox'][1] + w['bbox'][3]) / 2 < y1 - 3 and (w['bbox'][3] - w['bbox'][1]) < 3 * hmed and (w['bbox'][2] - w['bbox'][0]) < 60 and x0 - w['bbox'][0] <= 8.0]
        if left:
            nx = max(min(w['bbox'][0] for w in left) - 1.5, ox0 - 10.0)
            if nx < x0:
                notes.append(f'left edge {x0:.1f} -> {nx:.1f} (a column was cut)')
                x0 = nx
    lines = _lines(words, x0 + 3, x1 - 3, y0 - 40, y1 + 40)
    if len(lines) >= 2:
        gaps = sorted(lines[i + 1]['y0'] - lines[i]['y1'] for i in range(len(lines) - 1) if lines[i + 1]['y0'] - lines[i]['y1'] > -1)
        norm = gaps[len(gaps) // 2] if gaps else 2.0
    else:
        norm = 2.0

    def own(L):
        if not story_tokens:
            return None
        toks = clean_tokens(' '.join(w.get('text', '') for w in L['words']))
        if len(toks) < 2:
            return None
        return sum(1 for t in toks if t in story_tokens) / len(toks) >= 0.5

    for i, L in enumerate(lines):          # top edge
        if L['y0'] + 0.25 * L['h'] < y0 < L['y1'] - 0.25 * L['h'] and L['h'] < 3.5 * hmed:
            big = L['h'] >= 1.5 * hmed
            below = lines[i + 1]['y0'] - L['y1'] if i + 1 < len(lines) else 0
            mine = own(L)
            if big or mine is True or (mine is None and below <= 1.6 * norm + 1.5):
                ny = max(L['y0'] - 1.5, oy0 - 6.0)
                notes.append(f'top edge {y0:.1f} -> {ny:.1f} (line cut at the top: kept)')
            else:
                ny = min(L['y1'] + 1.5, oy0 + 10.0)
                notes.append(f'top edge {y0:.1f} -> {ny:.1f} (neighbour line removed)')
            y0 = ny
            break
    for i, L in enumerate(lines):          # bottom edge
        if L['y0'] + 0.25 * L['h'] < y1 < L['y1'] - 0.25 * L['h'] and L['h'] < 3.5 * hmed:
            big = L['h'] >= 1.5 * hmed
            above = L['y0'] - lines[i - 1]['y1'] if i > 0 else 0
            mine = own(L)
            if mine is True or (mine is None and not big and above <= 1.6 * norm + 1.5):
                ny = min(L['y1'] + 1.5, oy1 + 6.0)
                notes.append(f'bottom edge {y1:.1f} -> {ny:.1f} (last line was cut: kept)')
            else:
                ny = max(L['y0'] - 1.5, oy1 - 10.0)
                notes.append(f'bottom edge {y1:.1f} -> {ny:.1f} (neighbour line removed)')
            y1 = ny
            break
    if story_tokens and len(story_tokens) >= 40:       # a thin strip of foreign text above the headline is a neighbour's last line
        for _ in range(2):
            ls = _lines(words, x0 + 3, x1 - 3, y0 - 1, y1 + 1)
            if len(ls) < 4:
                break
            first = ls[0]
            toks = clean_tokens(' '.join(w.get('text', '') for w in first['words']))
            if first['y1'] < y0 + 14 and first['h'] < 1.5 * hmed and len(toks) >= 3 and sum(1 for t in toks if t in story_tokens) / len(toks) <= 0.1 and ls[1]['h'] >= 1.5 * hmed:
                notes.append(f'top edge {y0:.1f} -> {first["y1"] + 1.5:.1f} (neighbour text above the headline removed)')
                y0 = first['y1'] + 1.5
            else:
                break
    return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)], notes


def find_second_story(words, box):
    """A second full-width headline inside the box followed by body lines: (split_y, headline_text, prev_line_bottom) or None."""
    x0, y0, x1, y1 = box
    hmed = _median_h(words, box)
    lines = _lines(words, x0 + 2, x1 - 2, y0, y1)
    def isolated(i):
        L = lines[i]
        prev_ok = i == 0 or lines[i - 1]['y1'] <= L['y0'] + 0.5
        next_ok = i == len(lines) - 1 or lines[i + 1]['y0'] >= L['y1'] - 0.5
        return prev_ok and next_ok
    big = [(i, L) for i, L in enumerate(lines) if 1.25 * hmed <= L['h'] <= 3.5 * hmed and (i == 0 or i == len(lines) - 1 or L['h'] >= 1.3 * max(lines[i - 1]['h'], lines[i + 1]['h']) or L['h'] >= 1.6 * hmed) and (L['x1'] - L['x0']) >= 0.6 * (x1 - x0) and len(L['words']) >= 3 and isolated(i)]
    for i, L in big:
        if i < 4:                 # the story's own headline (and its second row) sits at the top
            continue
        body_after = [M for M in lines[i + 1:] if M['h'] < 1.9 * hmed]
        if len(body_after) >= 4:
            gap = L['y0'] - lines[i - 1]['y1'] if i > 0 else 0
            return (L['y0'] + lines[i - 1]['y1']) / 2, ' '.join(w.get('text', '') for w in L['words']), lines[i - 1]['y1']
    return None


def cmd_verify(date, dry=False):
    """Checks every accepted box against the printed words and repairs cut columns/lines, neighbour lines and a second story in one box."""
    acc = accepted(date)
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cands = manifest.get('candidates', [])
    cand = {c['id']: c for c in cands}
    all_dec = read_json(DECISIONS_OVERRIDE or run_dir(date) / 'decisions.json', {}) or {}
    batch, report, used = {}, [], set()
    origin_file = agent_dir(date) / 'verify-origin.json'
    origins = read_json(origin_file, {}) or {}
    for k, v in acc.items():
        if not v.get('bbox_points') or v.get('parts_points'):
            continue
        pub, section, page = parse_id(k)
        if not pub:
            continue
        words = ocr_words(date, pub, section, page)
        if not words:
            continue
        c = cand.get(k, {})
        box = [float(x) for x in v['bbox_points']]
        origins.setdefault(k, list(box))
        notes = []
        pb = c.get('bbox_points')
        if pb and len(pb) == 4 and _family(pub) in ('hindustan', 'jagran') and c.get('layout_method') != 'ocr_block_proposal' and c.get('region_type') not in ('proposal',):
            tx = 12.0 if _family(pub) == 'jagran' else 4.0     # Jagran's printed region is a few points narrower than its text
            clamped = [max(box[0], pb[0] - tx), max(box[1], pb[1] - 4.0), min(box[2], pb[2] + tx), min(box[3], pb[3] + 4.0)]
            if clamped[2] - clamped[0] > 20 and clamped[3] - clamped[1] > 20 and max(abs(a - b) for a, b in zip(clamped, box)) > 0.5:
                notes.append(f'box clamped to the publisher story region {[round(x) for x in pb]}')
                box = [round(x, 1) for x in clamped]
        stext = c.get('text') or c.get('context_text') or ''
        stoks = set(t for t in clean_tokens(stext) if len(t) >= 3)
        if pb and len(pb) == 4 and stoks and len(stoks) >= 40 and c.get('region_type') not in (None, 'proposal') and not c.get('layout_review_required'):
            def hits(b):
                return sum(1 for w in words if w.get('bbox') and b[0] - 1 <= w['bbox'][0] and w['bbox'][2] <= b[2] + 1 and b[1] - 1 <= w['bbox'][1] and w['bbox'][3] <= b[3] + 1 and w.get('text') in stoks)
            h_box, h_pub = hits(box), hits(pb)
            pw, bw = pb[2] - pb[0], box[2] - box[0]
            narrow = bw <= 0.4 * pw and (pb[2] - pb[0]) * (pb[3] - pb[1]) <= 4.0 * (box[2] - box[0]) * (box[3] - box[1])
            if _family(pub) == 'jagran' and narrow and h_pub >= 1.25 * h_box + 4 and iou(box, pb)[1] >= 0.6:
                notes.append(f'publisher box used: it holds {h_pub} story words, the drawn box only {h_box}')
                box = [float(x) for x in pb]
        tokens = set(clean_tokens(c.get('text') or c.get('context_text') or '')) if c.get('region_type') not in (None, 'proposal') else set(clean_tokens(c.get('text') or ''))
        origin = list(origins[k])
        seen = {tuple(box)}
        for _ in range(3):
            new, n2 = repair_edges(words, box, tokens or None, origin=origin)
            if new == box or tuple(new) in seen:
                break
            seen.add(tuple(new))
            notes += n2
            box = new
        sec = find_second_story(words, box)
        if sec:
            split_y, head2, prev_bottom = sec
            sibs = [o for o in cands if o['id'] != k and o['id'] not in used and (all_dec.get(o['id'], {}).get('decision') in (None, 'reject'))
                    and o.get('source_sha256') == c.get('source_sha256') and o.get('page') == c.get('page') and o.get('bbox_points')
                    and iou(o['bbox_points'], c.get('bbox_points') or box)[0] > 0.6]
            second_box = [box[0], round(split_y + 0.2, 1), box[2], box[3]]
            lower = ' '.join(w.get('text', '') for w in words if w.get('bbox') and w['bbox'][1] >= split_y and box[0] <= w['bbox'][0] <= box[2] and w['bbox'][3] <= box[3] + 2)
            if sibs and CCSU_RE.search(lower):
                box = [box[0], box[1], box[2], round(max(prev_bottom, split_y - 0.2), 1)]
                notes.append(f'second story split off at y={split_y:.1f}')
                sid = sibs[0]['id']
                used.add(sid)
                batch[sid] = {'decision': 'accept', 'headline': head2.strip(), 'sentiment': 'positive', 'category': 'meaningful_event',
                              'evidence': 'CCSU is named in this second story of the same printed block (auto-split by verify).', 'bbox_points': second_box}
                report.append(f'SPLIT {sid[-30:]} new story {second_box}')
            else:
                report.append(f'NOTE a second story may be inside {k[-30:]} (no free candidate id or no CCSU mention): box left unchanged, check by hand')
        if not sec:                       # a second-story split already cut the box on purpose
            box = region_cap(v['bbox_points'], box, pb)
        if max(abs(a - float(b)) for a, b in zip(box, v['bbox_points'])) > 0.3:
            sr = v.get('selection_review') or {}
            batch[k] = {'decision': 'accept', 'headline': v.get('headline') or '', 'sentiment': sr.get('sentiment') or 'positive',
                        'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.', 'bbox_points': box}
            report.append(f'VERIFY {k[-30:]} {[round(x, 1) for x in v["bbox_points"]]} -> {box}  ({"; ".join(notes)})')
    if not dry:
        origin_file.write_text(json.dumps(origins), encoding='utf-8')
    print(NL.join(report) if report else 'verify: nothing to change')
    if batch and not dry:
        f = agent_dir(date) / 'verify-batch.json'
        f.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(f)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0



# ----------------------------------------------------------------------------------------------- Hindustan page mapping
def cmd_hpages(date, dry=False):
    """Hindustan's full PDF skips some web pages (ad/supplement pages), so web page N is not PDF page N.
    Matches every web page to the PDF page that holds its story texts and rewrites the cached page-NN.pdf when they differ."""
    import pymupdf
    base = ROOT / '.cache' / 'hindustan' / date
    complete = base / 'complete.pdf'
    if not complete.exists():
        print('hpages: no Hindustan PDF cached')
        return 0
    doc = pymupdf.open(complete)
    tok = lambda t: set(re.findall(r'[ऀ-ॿ]{4,}', t or ''))
    texts = [tok(pg.get_text()) for pg in doc]
    changed = []
    for rf in sorted(base.glob('page-*-regions.json')):
        n = int(rf.name.split('-')[1])
        regs = read_json(rf, []) or []
        ids = list(dict.fromkeys(r['Storyid'] for r in regs if r.get('Storyid') and r.get('clickable', True)))
        toks = set()
        for sid in ids:
            s = read_json(base / (sid + '.json'), None)
            if s:
                body = ((s.get('StoryContent') or [{}])[0].get('BodyText')) or ''
                toks |= tok((s.get('headline') or '') + ' ' + body)
        if len(toks) < 60 or n - 1 >= len(texts):
            continue
        scores = [len(toks & t) for t in texts]
        best = max(range(len(scores)), key=lambda i: scores[i])
        cur = scores[n - 1]
        second = sorted(scores, reverse=True)[1] if len(scores) > 1 else 0
        if best != n - 1 and scores[best] >= 40 and scores[best] >= 1.8 * max(cur, 1) and scores[best] >= 1.3 * second:
            changed.append((n, best + 1, cur, scores[best]))
            if not dry:
                piece = pymupdf.open()
                piece.insert_pdf(doc, from_page=best, to_page=best)
                tmp = base / f'page-{n:02d}.pdf.tmp'
                piece.save(tmp)
                piece.close()
                os.replace(tmp, base / f'page-{n:02d}.pdf')
    if changed:
        print('HPAGES ' + '; '.join(f'web page {n} = PDF page {b} (match {m} vs {c} words)' for n, b, c, m in changed))
    else:
        print('hpages: every Hindustan page matches its PDF page')
    return 0


# ----------------------------------------------------------------------------------------------- audits (second Claude opinions)
def cmd_auditrejects(date):
    """Writes agent/audit-rejects-table.txt: rejected stories that mention CCSU (candidates for a second opinion)."""
    d = read_json(run_dir(date) / 'decisions.json', {}) or {}
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    rows = []
    for c in manifest.get('candidates', []):
        v = d.get(c['id']) or {}
        if v.get('decision') != 'reject' or v.get('duplicate_of'):
            continue
        text = (c.get('text') or c.get('context_text') or '')
        if not (CCSU_RE.search(text) or c.get('aliases')):
            continue
        rows.append(f"{c['id']} | {c.get('publication')} p{c.get('page')}\n   headline: {(v.get('headline') or c.get('headline') or '')[:120]}\n   text: {text[:520]}\n   first reviewer's reason: {(v.get('note') or '')[:200]}")
    out = agent_dir(date) / 'audit-rejects-table.txt'
    out.write_text(NL.join(rows), encoding='utf-8')
    print(f'AUDITREJECTS {len(rows)}')
    return 0


def cmd_auditclips(date, per_side=900, only=None):
    """Writes one downscaled picture per accepted clip (agent/audit-NN.jpg) and agent/audit-clips.json (order)."""
    acc = accepted(date)
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cand = {c['id']: c for c in manifest.get('candidates', [])}
    order = []
    for k in acc:
        if only and k not in only:
            continue
        c = cand.get(k) or {}
        f = run_dir(date) / (c.get('image_file') or '')
        if not c.get('image_file') or not f.exists():
            continue
        with Image.open(f) as im:
            im = im.convert('RGB')
            sc = min(1.0, per_side / max(im.size))
            if sc < 1.0:
                im = im.resize((max(1, round(im.size[0] * sc)), max(1, round(im.size[1] * sc))), Image.LANCZOS)
            n = len(order) + 1
            im.save(agent_dir(date) / f'audit-{n:02d}.jpg', quality=85)
        order.append(k)
    (agent_dir(date) / 'audit-clips.json').write_text(json.dumps(order), encoding='utf-8')
    print(f'AUDITCLIPS {len(order)}')
    return 0


def cmd_nudge(date, file, step=5.0):
    """Applies the crop audit's findings: small, bounded moves of one edge (5 pt), or the pixel trim for neighbour lines."""
    findings = read_json(file, {}) or {}
    acc = accepted(date)
    cand_regions = {c['id']: c.get('bbox_points') for c in (read_json(run_dir(date) / 'manifest.json', {}) or {}).get('candidates', [])}
    batch, report = {}, []
    for k, f in findings.items():
        issue = (f or {}).get('issue') if isinstance(f, dict) else None
        v = acc.get(k)
        if not v or not issue or issue == 'ok' or not v.get('bbox_points') or v.get('parts_points'):
            continue
        pub, section, page = parse_id(k)
        if not pub:
            continue
        x0, y0, x1, y1 = [float(x) for x in v['bbox_points']]
        old = [x0, y0, x1, y1]
        trimmed, notes = trim_box(date, pub, section, page, [x0, y0, x1, y1], max_cut=40.0)
        if issue == 'neighbour_top':
            y0 = trimmed[1] if trimmed[1] > y0 + 0.5 else y0 + step
        elif issue == 'neighbour_bottom':
            y1 = trimmed[3] if trimmed[3] < y1 - 0.5 else y1 - step
        elif issue == 'neighbour_left':
            x0 += step
        elif issue == 'neighbour_right':
            x1 -= step
        elif issue == 'cut_top':
            y0 -= step
        elif issue == 'cut_bottom':
            y1 += step
        elif issue == 'cut_left':
            x0 -= step
        elif issue == 'cut_right':
            x1 += step
        else:
            report.append(f'AUDIT {issue} for {k[-30:]}: not fixable by moving an edge (check by hand)')
            continue
        new = [round(max(0.0, x0), 1), round(max(0.0, y0), 1), round(x1, 1), round(y1, 1)]
        if issue in ('cut_left', 'cut_right'):
            new = region_cap(old, new, (cand_regions.get(k) or None))
        try:
            from ccsu_pipeline.common import page_size_points, clamp_box
            new = clamp_box(new, page_size_points(ROOT, date, pub, section, page))
        except Exception:
            pass
        if new[2] - new[0] < 30 or new[3] - new[1] < 30 or new == [round(a, 1) for a in old]:
            continue
        sr = v.get('selection_review') or {}
        batch[k] = {'decision': 'accept', 'headline': v.get('headline') or '', 'sentiment': sr.get('sentiment') or 'positive',
                    'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.', 'bbox_points': new}
        report.append(f'NUDGE {k[-30:]} {issue}: {[round(a, 1) for a in old]} -> {new}')
    print(NL.join(report) if report else 'nudge: nothing to change')
    if batch:
        fp = agent_dir(date) / 'nudge-batch.json'
        fp.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(fp)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0

# ----------------------------------------------------------------------------------------------- edge guard (additive safety net)
def edge_fix(words, box, region=None, min_hits=4, max_shift=140.0):
    """A left/right edge that slices through a column of printed words cuts the story. Returns (new_box, notes).
    Moves such an edge back OUTWARD: to the scanner's own region edge when that one is clean, else to the nearest clean gutter."""
    x0, y0, x1, y1 = [float(v) for v in box]
    ws = [w['bbox'] for w in words if y0 <= (w['bbox'][1] + w['bbox'][3]) / 2 <= y1 and w['bbox'][2] - w['bbox'][0] > 2]

    def hits(x):
        return sum(1 for b in ws if b[0] < x - 0.8 and b[2] > x + 0.8)

    notes = []
    if hits(x0) >= min_hits:
        target = None
        if region and region[0] < x0 and x0 - region[0] <= max_shift and hits(region[0]) <= 1:
            target = float(region[0])
        else:
            x = x0 - 1.0
            while x >= max(0.0, x0 - max_shift):
                if hits(x) == 0:
                    target = x
                    break
                x -= 1.0
        if target is not None and x0 - target >= 3:
            notes.append(f'left edge {x0:.0f} sliced through {hits(x0)} printed words -> {target:.0f}')
            x0 = round(max(0.0, target), 1)
    if hits(x1) >= min_hits:
        target = None
        if region and region[2] > x1 and region[2] - x1 <= max_shift and hits(region[2]) <= 1:
            target = float(region[2])
        else:
            x = x1 + 1.0
            while x <= x1 + max_shift:
                if hits(x) == 0:
                    target = x
                    break
                x += 1.0
        if target is not None and target - x1 >= 3:
            notes.append(f'right edge {x1:.0f} sliced through {hits(x1)} printed words -> {target:.0f}')
            x1 = round(target, 1)
    return [x0, y0, x1, y1], notes


def cmd_edgeguard(date):
    from ccsu_pipeline.common import page_size_points, clamp_box
    acc = accepted(date)
    cands = {c['id']: c for c in (read_json(run_dir(date) / 'manifest.json', {}) or {}).get('candidates', [])}
    batch, report = {}, []
    for k, v in acc.items():
        if not v.get('bbox_points') or v.get('parts_points'):
            continue
        pub, section, page = parse_id(k)
        if not pub:
            continue
        try:
            words = ocr_words(date, pub, section, page)
        except Exception:
            words = None
        if not words:
            continue
        region = (cands.get(k) or {}).get('bbox_points')
        region = region if isinstance(region, list) and len(region) == 4 else None
        new, notes = edge_fix(words, v['bbox_points'], region)
        if not notes:
            continue
        new = region_cap(v['bbox_points'], new, region)
        if max(abs(a - float(b)) for a, b in zip(new, v['bbox_points'])) < 0.5:
            report.append(f'EDGEGUARD {k[-30:]}: edge would grow into the neighbouring story: left as it is')
            continue
        new = clamp_box(new, page_size_points(ROOT, date, pub, section, page))
        sr = v.get('selection_review') or {}
        batch[k] = {'decision': 'accept', 'headline': v.get('headline') or '', 'sentiment': sr.get('sentiment') or 'positive',
                    'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.',
                    'bbox_points': new, 'note': 'Edge guard: ' + '; '.join(notes)}
        report.append(f'EDGEGUARD {k[-30:]}: ' + '; '.join(notes))
    print(NL.join(report) if report else 'edgeguard: no edge cuts a column of text')
    if batch:
        fp = agent_dir(date) / 'edgeguard-batch.json'
        fp.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(fp)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0


# ----------------------------------------------------------------------------------------------- negative-story guard (owner rule: never post negative news)
# Words of an actual incident (cheating caught, arrest, fraud, punishment). "नकल रोकने की तैयारी" is NOT matched: only the incident forms are.
NEG_RE = re.compile('|'.join([
    r'नकल\s*कर(?:ते|ने\s*वाले|ता)', r'नकल(?:ची|चियों|फि)', r'नकल\s*के\s*आरोप', r'पकड़े\s*गए', r'पकड़ा\s*गया', r'गिरफ्त?ार', r'घोटाल', r'भ्रष्टाचार', r'फर्ज़?ी',
    r'धांधली', r'अनुचित\s*साधन', r'यूएफएम|\bUFM\b', r'आरोपी|आरोपित', r'दंडित', r'पेपर\s*लीक', r'छेड़छाड़', r'उत्पीड़न', r'निलंबित', r'बर्खास्त',
    r'\bcheating\b', r'\barrest(?:ed)?\b', r'\bscam\b',
]))


def negative_hits(text):
    return sorted({m.group(0) for m in NEG_RE.finditer(text or '')})


def cmd_negguard(date):
    """Rejects an accepted clip whose own printed text (the words inside its box) is a negative story: a negative headline, or two different
    incident words. A block that also holds a positive notice is rejected too; the report says so, the notice must be clipped on its own."""
    if os.environ.get('NEGGUARD', '1') == '0':
        print('negguard: switched off (NEGGUARD=0)')
        return 0
    acc = accepted(date)
    cands = {c['id']: c for c in (read_json(run_dir(date) / 'manifest.json', {}) or {}).get('candidates', [])}
    batch, report = {}, []
    for k, v in acc.items():
        box = v.get('bbox_points')
        pub, section, page = parse_id(k)
        if not box or not pub or v.get('parts_points'):
            continue
        try:
            words = ocr_words(date, pub, section, page) or []
        except Exception:
            words = []
        inside = [w for w in words if w.get('bbox') and box[0] <= (w['bbox'][0] + w['bbox'][2]) / 2 <= box[2] and box[1] <= (w['bbox'][1] + w['bbox'][3]) / 2 <= box[3]]
        inside.sort(key=lambda w: (round((w['bbox'][1] + w['bbox'][3]) / 2 / 6), w['bbox'][0]))
        body = ' '.join(w.get('text', '') for w in inside)
        if not inside:
            body = (cands.get(k) or {}).get('text') or ''
        head_hits = negative_hits(v.get('headline') or '')
        body_hits = negative_hits(body)
        if head_hits or len(body_hits) >= 2:
            why = 'headline ' + ', '.join(head_hits) if head_hits else 'text ' + ', '.join(body_hits)
            batch[k] = {'decision': 'reject', 'note': f'Negative story (cheating/arrest/fraud/punishment): {why}. Owner rule: never post negative news. If a positive notice sits in the same block, clip the notice on its own.'}
            report.append(f'NEGGUARD {k[-30:]}: rejected as a negative story ({why})')
    print(NL.join(report) if report else 'negguard: no negative story among the accepted clips')
    if batch:
        fp = agent_dir(date) / 'negguard-batch.json'
        fp.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding='utf-8')
        r = subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(fp)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print((r.stdout.strip().splitlines() or [''])[-1])
    return 0


# ----------------------------------------------------------------------------------------------- human review list (additive, never blocks)
STRICT_CCSU_RE = re.compile(r'सीसीएसयू|चौधरी\s*चरण\s*सिंह\s*वि|सी\.?सी\.?एस\.?यू|CCSU|CCS\s*University|संगीता\s*शुक्ल', re.I)
VC_EVIDENCE_RE = re.compile(r'कुलपति|Vice.?Chancellor|same event|VENUE|venue|Same event', re.I)


def _tokens(text):
    out = set()
    for t in re.findall(r'[\w\u0900-\u097F]+', text or ''):
        if len(t) >= 4 or (t.isdigit() and len(t) >= 2):
            out.add(t)
    return out


def cmd_reviewlist(date):
    """Writes agent/review-list.json: things a human should glance at. Only reads; the one change it may make is rejecting a page-header strip that was accepted as a story."""
    import contextlib
    import io
    decisions = read_json(run_dir(date) / 'decisions.json', {}) or {}
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cand = {c['id']: c for c in manifest.get('candidates', [])}
    acc = accepted(date)
    items, header_rejects = [], {}

    # 1. CCSU mentions that no candidate region covers at all (the old log line "no free candidate id" lands here too)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cmd_coverage(date)
        for it in read_json(agent_dir(date) / 'coverage.json', []) or []:
            if not it.get('carriers'):
                items.append({'kind': 'uncovered_mention', 'pub': it['pub'], 'page': it['page'], 'where': it['hit'], 'text': (it.get('headline_guess') or it.get('line') or '')[:110],
                              'note': 'CCSU is named here but no candidate region covers it: look at this spot on the page'})
    except Exception as e:  # never block the run
        items.append({'kind': 'check_failed', 'note': f'coverage scan failed: {e}'})

    # 2. accepted clips: page-header strip (rejected automatically) / own text never names CCSU (flag only, the clip stays)
    for k, v in acc.items():
        box = v.get('bbox_points')
        if not box:
            continue
        pub, section, page = parse_id(k)
        x0, y0, x1, y1 = [float(x) for x in box]
        if (x1 - x0) >= 800 and (y1 - y0) <= 110 and y0 < 120:
            header_rejects[k] = {'decision': 'reject', 'note': 'Auto-rejected: a full-width strip at the top of the page (page header / teaser), not a story.'}
            items.append({'kind': 'header_rejected', 'id': k, 'pub': pub, 'page': page, 'text': (v.get('headline') or '')[:90], 'note': 'looked like a page header, so it was removed from the collage'})
            continue
        try:
            words = ocr_words(date, pub, section, page) if pub else None
        except Exception:
            words = None
        if not words:
            continue
        inside = ' '.join(w['text'] for b in boxes_of(v) for w in words if b[0] - 2 <= (w['bbox'][0] + w['bbox'][2]) / 2 <= b[2] + 2 and b[1] - 2 <= (w['bbox'][1] + w['bbox'][3]) / 2 <= b[3] + 2)
        sr = v.get('selection_review') or {}
        why = ' '.join([str(sr.get('evidence') or ''), str(v.get('note') or ''), str(v.get('headline') or '')])
        garbled = _family(pub) == 'hindustan' or re.search(r'[ሀ-፿]', inside) or inside.count('r') > len(inside) / 25  # the publisher PDF text layer of some papers is not readable text
        if inside and not garbled and not STRICT_CCSU_RE.search(inside) and not VC_EVIDENCE_RE.search(why):
            items.append({'kind': 'accepted_without_ccsu_text', 'id': k, 'pub': pub, 'page': page, 'text': (v.get('headline') or '')[:90],
                          'note': 'kept in the collage, but its own text does not name CCSU or the Vice-Chancellor: check it'})

    # 3. rejected stories that read like the same event as an accepted story of another paper
    df = {}
    toks = {k: _tokens((c.get('text') or c.get('context_text') or '')) for k, c in cand.items()}
    for t in toks.values():
        for w in t:
            df[w] = df.get(w, 0) + 1
    for k, v in decisions.items():
        if v.get('decision') != 'reject' or v.get('duplicate_of') or k not in cand:
            continue
        pub = cand[k].get('publication')
        mine = {w for w in toks.get(k, set()) if df.get(w, 99) <= 3}
        best = None
        for a in acc:
            if a == k or _family((cand.get(a) or {}).get('publication')) == _family(pub):
                continue
            shared = mine & {w for w in toks.get(a, set()) if df.get(w, 99) <= 3}
            other = {w for w in toks.get(a, set()) if df.get(w, 99) <= 3}
            if len(shared) >= 8 and len(shared) / max(1, min(len(mine), len(other))) >= 0.35 and (best is None or len(shared) > best[0]):
                best = (len(shared), a)
        if best:
            items.append({'kind': 'maybe_same_event', 'id': k, 'pub': pub, 'page': cand[k].get('page'), 'text': (v.get('headline') or cand[k].get('headline') or '')[:90],
                          'note': f'rejected, but shares {best[0]} rare words with the accepted story {best[1][-30:]}: maybe the same event'})

    out = {'date': date, 'count': len(items), 'items': items}
    (agent_dir(date) / 'review-list.json').write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    if header_rejects:
        f = agent_dir(date) / 'header-rejects.json'
        f.write_text(json.dumps(header_rejects, ensure_ascii=False), encoding='utf-8')
        subprocess.run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', str(f)], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
        print(f'HEADERS {len(header_rejects)}')
    print(f'REVIEWLIST {len(items)}')
    for it in items:
        print(f'  [{it["kind"]}] {it.get("pub", "")} p{it.get("page", "")} {it.get("text", "")} | {it["note"]}')
    return 0


# ----------------------------------------------------------------------------------------------- low-confidence page reviews (additive, never blocks)
def cmd_pagereviews(date):
    """A low-confidence page with no CCSU mention in its text (an advertisement, an image-only page) keeps the whole run in
    needs_review and blocks the collage hand-off. Accept such a page with a note; a page that does mention CCSU stays pending."""
    run = run_dir(date)
    out = {'accepted': [], 'pending': []}
    for pdir in sorted(p for p in run.iterdir() if p.is_dir() and (p / 'manifest.json').exists()):
        mf = read_json(pdir / 'manifest.json', {}) or {}
        for pg in mf.get('pages', []):
            if not pg.get('page_review_required') or not pg.get('review_id'):
                continue
            pub = pdir.name
            section, page = pg.get('section'), pg.get('page')
            try:
                words = ocr_words(date, pub, section, page) or []
            except Exception:
                words = []
            text = ' '.join(w['text'] for w in words)
            hit = bool(STRICT_CCSU_RE.search(text)) or bool(re.search(r'विश्वविद्यालय|University', text))
            few = len(words) < 80
            if hit or (_family(pub) == 'hindustan' and not few):
                out['pending'].append(pg['review_id'])
                continue
            r = subprocess.run([sys.executable, '-m', 'ccsu_pipeline', 'review', '--date', date, '--id', pg['review_id'], '--decision', 'accept',
                                '--note', f'Auto: low-confidence page with no CCSU mention in its text ({len(words)} words read), nothing to clip.'],
                               cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')
            (out['accepted'] if r.returncode == 0 else out['pending']).append(pg['review_id'])
    print('PAGEREVIEWS accepted=' + str(len(out['accepted'])) + ' pending=' + str(len(out['pending'])))
    for k in out['accepted']:
        print('  accepted ' + k)
    for k in out['pending']:
        print('  PENDING ' + k + ' (mentions CCSU or unreadable text: look at this page)')
    return 0


# ----------------------------------------------------------------------------------------------- coverage
def cmd_coverage(date, limit=40):
    from ccsu_pipeline.vendor.inext_daily import keyword_spans
    from ccsu_pipeline.vendor.inext_extract import ALIASES
    acc = accepted(date)
    decisions = read_json(run_dir(date) / 'decisions.json', {}) or {}
    manifest = read_json(run_dir(date) / 'manifest.json', {}) or {}
    cand = {c['id']: c for c in manifest.get('candidates', [])}
    pages = {}
    for k in decisions:
        pub, section, page = parse_id(k)
        if pub:
            pages.setdefault((pub, section, page), []).append(k)
    items = []
    for (pub, section, page), ids in sorted(pages.items()):
        words = ocr_words(date, pub, section, page)
        if not words:
            continue
        covered = [b for k in ids if k in acc for b in boxes_of(acc[k])]
        hits = []
        for s in keyword_spans(words, ALIASES):
            b = [min(w['bbox'][0] for w in s['words']), min(w['bbox'][1] for w in s['words']), max(w['bbox'][2] for w in s['words']), max(w['bbox'][3] for w in s['words'])]
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            if any(r[0] - 2 <= cx <= r[2] + 2 and r[1] - 2 <= cy <= r[3] + 2 for r in covered):
                continue
            hits.append(b)
        # merge hits that sit in the same spot (the same alias is often matched twice)
        merged = []
        for b in sorted(hits, key=lambda b: (b[1], b[0])):
            if merged and abs(merged[-1][1] - b[1]) < 14 and abs(merged[-1][0] - b[0]) < 120:
                continue
            merged.append(b)
        for b in merged:
            cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            carriers = []
            for k in ids:
                v = decisions[k]
                regions = [r for r in (v.get('bbox_points'), (cand.get(k) or {}).get('bbox_points')) if r]
                if any(r[0] - 2 <= cx <= r[2] + 2 and r[1] - 2 <= cy <= r[3] + 2 for r in regions):
                    carriers.append((k, v.get('decision'), (v.get('note') or '')[:90]))
            ctx = text_lines(words, (b[0] - 140, b[1] - 3, b[2] + 160, b[3] + 14))
            line = ' '.join(t[4] for t in ctx)[:110]
            # nearest big headline above the hit in the same horizontal span
            heads = [w for w in words if b[0] - 200 <= w['bbox'][0] <= b[2] + 200 and b[1] - 260 <= w['bbox'][3] <= b[1] and (w['bbox'][3] - w['bbox'][1]) > 14]
            head = ' '.join(w['text'] for w in sorted(heads, key=lambda w: (round(w['bbox'][1] / 8), w['bbox'][0])))[:90]
            items.append({'pub': pub, 'section': section, 'page': page, 'hit': [round(x) for x in b], 'line': line, 'headline_guess': head, 'carriers': carriers})
    out = agent_dir(date) / 'coverage.json'
    out.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'coverage: {len(items)} CCSU mention(s) are not inside any accepted clip')
    for i, it in enumerate(items[:limit], 1):
        print(f'{i}. {it["pub"]} p{it["page"]} at {it["hit"]}  head: {it["headline_guess"] or "-"}  | {it["line"]}')
        for k, dec, note in it['carriers']:
            print(f'     region of {k[-12:]} ({dec}): {note}')
    return 0


# ----------------------------------------------------------------------------------------------- pictures
def ruler_image(date, pub, section, page, box, maxw=1100):
    got = render(date, pub, section, page, box, scale=2.5)
    if not got:
        return None
    img, sc, (ox, oy) = got
    dr = ImageDraw.Draw(img, 'RGBA')
    font = ImageFont.load_default()
    step = 25
    x = int(ox // step + 1) * step
    while (x - ox) * sc < img.width:
        px = (x - ox) * sc
        dr.line([(px, 0), (px, img.height)], fill=(255, 0, 0, 90 if x % 100 else 160), width=1)
        dr.text((px + 2, 2), str(x), fill=(200, 0, 0, 255), font=font)
        x += step
    y = int(oy // step + 1) * step
    while (y - oy) * sc < img.height:
        py = (y - oy) * sc
        dr.line([(0, py), (img.width, py)], fill=(0, 0, 255, 90 if y % 100 else 160), width=1)
        dr.text((2, py + 2), str(y), fill=(0, 0, 200, 255), font=font)
        y += step
    if img.width > maxw:
        img = img.resize((maxw, round(img.height * maxw / img.width)), Image.Resampling.LANCZOS)
    return img


def cmd_view(date, cid, box, out):
    pub, section, page = parse_id(cid)
    img = ruler_image(date, pub, section, page, box)
    if img is None:
        print('no page image for', cid)
        return 2
    out = Path(out) if out else agent_dir(date) / f'view-{cid[-12:]}.jpg'
    img.convert('RGB').save(out, quality=82)
    print('picture:', out)
    words = ocr_words(date, pub, section, page)
    if words:
        for y0, y1, x0, x1, t in text_lines(words, box)[:60]:
            print(f'y {y0:6.0f}-{y1:6.0f} x {x0:4.0f}-{x1:4.0f} | {t[:70]}')
    return 0


def cmd_sheets(date, per=6, cw=540, ch=760):
    acc = accepted(date)
    sel = run_dir(date) / 'selected'
    files = [(k, sel / f'{k}.png') for k in acc if (sel / f'{k}.png').exists()]
    outdir = agent_dir(date)
    for old in outdir.glob('sheet-*.jpg'):
        old.unlink()
    font = ImageFont.load_default()
    made = []
    for s in range(0, len(files), per):
        chunk = files[s:s + per]
        sheet = Image.new('RGB', (cw * 3 + 20, (ch + 16) * 2), (225, 225, 225))
        dr = ImageDraw.Draw(sheet)
        for i, (k, f) in enumerate(chunk):
            im = Image.open(f).convert('RGB')
            sc = min(cw / im.width, ch / im.height)
            t = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), Image.Resampling.LANCZOS)
            x, y = (i % 3) * (cw + 10), (i // 3) * (ch + 16)
            dr.text((x + 2, y + 1), f'#{s + i + 1}', fill=(200, 0, 0), font=font)
            sheet.paste(t, (x, y + 14))
        p = outdir / f'sheet-{s // per + 1}.jpg'
        sheet.save(p, quality=80)
        made.append(str(p.relative_to(ROOT)))
    (outdir / 'sheets.json').write_text(json.dumps({'order': [k for k, _ in files], 'sheets': made, 'per': per}, indent=1), encoding='utf-8')
    print(f'{len(files)} clips on {len(made)} sheet(s)')
    for p in made:
        print(p)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['trim', 'coverage', 'sheets', 'view', 'snap', 'verify', 'hpages', 'auditrejects', 'auditclips', 'nudge', 'reviewlist', 'pagereviews', 'edgeguard', 'negguard'])
    ap.add_argument('--date', required=True)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--id')
    ap.add_argument('--box', type=float, nargs=4)
    ap.add_argument('--out')
    ap.add_argument('--decisions', help='tests only: use this decisions file')
    ap.add_argument('--file', help='nudge: the crop audit answer')
    ap.add_argument('--only', help='auditclips: comma separated ids')
    ap.add_argument('--step', type=float, default=5.0, help='nudge: points to move an edge')
    a = ap.parse_args()
    global DECISIONS_OVERRIDE
    DECISIONS_OVERRIDE = a.decisions
    if not run_dir(a.date).is_dir():
        print('no run folder for', a.date)
        return 2
    if a.cmd == 'snap':
        return cmd_snap(a.date, a.dry_run)
    if a.cmd == 'auditrejects':
        return cmd_auditrejects(a.date)
    if a.cmd == 'auditclips':
        return cmd_auditclips(a.date, only=set(a.only.split(',')) if a.only else None)
    if a.cmd == 'nudge':
        return cmd_nudge(a.date, a.file, a.step)
    if a.cmd == 'edgeguard':
        return cmd_edgeguard(a.date)
    if a.cmd == 'negguard':
        return cmd_negguard(a.date)
    if a.cmd == 'pagereviews':
        return cmd_pagereviews(a.date)
    if a.cmd == 'reviewlist':
        return cmd_reviewlist(a.date)
    if a.cmd == 'hpages':
        return cmd_hpages(a.date, a.dry_run)
    if a.cmd == 'verify':
        return cmd_verify(a.date, a.dry_run)
    if a.cmd == 'trim':
        return cmd_trim(a.date, a.dry_run)
    if a.cmd == 'coverage':
        return cmd_coverage(a.date)
    if a.cmd == 'sheets':
        return cmd_sheets(a.date)
    if not a.id or not a.box:
        print('view needs --id and --box')
        return 2
    return cmd_view(a.date, a.id, a.box, a.out)


if __name__ == '__main__':
    sys.exit(main())
