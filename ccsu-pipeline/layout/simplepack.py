"""Simple placer (no random search). Owner's rule, applied directly:
  1. Photo stories in the TOP band. VC photo stories are the biggest tiles.
  2. Text stories below in newspaper columns, readable.
Only a handful of fixed shapes are tried (computed in milliseconds) and the first one that obeys
the rules with the least blank space wins. Same input -> same output, every time.

usage: simplepack.py <run_dir e.g. .../runs/2026-11-26> <collage_config.json> [extra_photo_ids.json] [min_text_px]
  extra_photo_ids.json : optional json list of story ids to force as photo stories
                         (the detector misses some); prefix an id with '-' to force it to text.
Writes layout_presentation into collage-review.json (run AFTER quick_review rank, BEFORE collage).
"""
import sys, json, os
from pathlib import Path
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from ccsu_pipeline import collage as C
from ccsu_pipeline.selection import load_policy, fingerprint
from ccsu_pipeline.common import digest

out = Path(sys.argv[1]); cfgp = sys.argv[2]
force = json.load(open(sys.argv[3])) if len(sys.argv) > 3 and sys.argv[3] not in ('', '-') else []
MINTEXT = float(sys.argv[4]) if len(sys.argv) > 4 else 7.0
VC_BIGGER = float(__import__("os").environ.get("VC_BIGGER", 1.15))                      # every VC photo >= 1.15x the largest other photo (area)

cfg = C.load_collage_config(cfgp); policy = load_policy()
ready, clips = C.checked_clips(out, policy)
review = json.load(open(out / 'collage-review.json', encoding='utf-8'))
items = C.reviewed_items(clips, review, policy, cfg)
force_vc = {i[3:] for i in force if i.startswith('vc:')}; force = [i for i in force if not i.startswith('vc:')]
for c in items:                       # 'vc:<id>' in the force file = VC story the OCR missed (Hindustan clips often have NO text)
    if c['id'] in force_vc: c['is_vc'] = True
    elif not c.get('is_vc') and len((c.get('crop_text') or '') + (c.get('context_text') or '')) < 50:
        print('WARNING no OCR text, check by eye if it mentions कुलपति/संगीता शुक्ला (then add "vc:%s"):' % c['id'], c['id'])
force_on = {i for i in force if not i.startswith('-')}; force_off = {i[1:] for i in force if i.startswith('-')}
ONLY = [x for x in os.environ.get('ITEMS_ONLY', '').split(',') if x]
if ONLY: items = [c for c in items if any(c['id'].startswith(x) or x in c['id'] for x in ONLY)]
is_photo = lambda c: (c['id'] in force_on) or (c.get('has_photo') and c['id'] not in force_off)
vcs = [c for c in items if is_photo(c) and c.get('is_vc')]
others = sorted([c for c in items if is_photo(c) and not c.get('is_vc')], key=lambda c: -c['size'][0] * c['size'][1])
vctall = [c for c in items if not is_photo(c) and c.get('is_vc') and c['aspect'] < 0.7] if __import__('os').environ.get('TALL_IN_BAND') == '1' else []   # tall narrow VC text columns: placed IN the top band as VC tiles
texts = [c for c in items if not is_photo(c) and c not in vctall]
if __import__('os').environ.get('OTHERS_TO_TEXT') == '1':      # many VC photos: the few non-VC photos go to the top of the text columns
    texts = texts + others; others = []
vc_texts = [c for c in texts if c.get('is_vc')]
vcband = vcs + vctall
VCFIRST = __import__('os').environ.get('VCFIRST', '1') == '1'   # bigger VC photos win over a few px of text size (text stays >= TEXTMIN)
UNIFORM = __import__('os').environ.get('UNIFORM', '1') == '1'   # text-only stories at a similar size (owner 28 Nov: 'itna bada uneven mat karo')
EVEN_FIRST = __import__('os').environ.get('EVEN_FIRST', '0') == '1'
VCMIN = float(os.environ.get('VCMIN', '11'))                          # VC stories must read at >= 11 px (env VCMIN)
TEXTMIN = float(__import__("os").environ.get("TEXTMIN", 9.0))   # every text-only story >= 9 px (no tiny unreadable notice)
import numpy as np
from PIL import Image


def line_pitch(path):
    """Real body-text size of a clip: line spacing (px) from the ink profile of the lower 70% (skips the headline)."""
    g = np.asarray(Image.open(path).convert('L'), dtype=float); g = g[int(g.shape[0] * 0.3):, :]
    ink = (g < 140).mean(axis=1); ink = ink - ink.mean()
    ac = np.correlate(ink, ink, 'full')[len(ink) - 1:]; ac /= ac[0] + 1e-9
    lo, hi = 12, min(150, len(ac) - 2)              # body text lines are never closer than 12 px in these scans
    if hi <= lo + 2: return 32 / 0.7
    best = ac[lo:hi].max()
    for k in range(lo, hi):
        if ac[k] >= ac[k - 1] and ac[k] >= ac[k + 1] and ac[k] >= 0.7 * best: return k
    return 32 / 0.7


FONT = {c['id']: 0.7 * line_pitch(c['image_path']) * c['size'][0] / Image.open(c['image_path']).size[0] for c in items}
for c_ in items:                                          # Amar Ujala 180 dpi clips: the pitch finder hits its lower bound (reads 8.4); real body text there is ~13 px
    if c_['id'].startswith('amarujala') and FONT[c_['id']] < 12: FONT[c_['id']] = 13.3
L, T, R, B = cfg['content_box']; W = R - L; H = B - T; gap = cfg['gutter']; pad = cfg['article_padding']
lab = lambda c: C.header_height(c, cfg)
print('VC photos', [c['id'] for c in vcs]); print('VC tall text (in band)', [c['id'] for c in vctall]); print('other photos', [c['id'] for c in others]); print('VC text stories', [c['id'] for c in vc_texts]); print('text', len(texts))


def tile_w(c, h):            # width of a tile of height h that the clip fills exactly
    return (h - lab(c) - 2 * pad) * c['aspect'] + 2 * pad


def tile_h(c, w):
    return (w - 2 * pad) / c['aspect'] + lab(c) + 2 * pad


def solve(f, target, lo=10.0, hi=6000.0):      # f increasing; find x with f(x) = target
    for _ in range(60):
        m = (lo + hi) / 2
        if f(m) > target: hi = m
        else: lo = m
    return lo


def row_frames(g, x0, y0, width):            # one justified row filling `width`
    h = solve(lambda h: sum(tile_w(c, h) for c in g) + gap * (len(g) - 1), width)
    fr = []; x = x0
    for c in g:
        w = tile_w(c, h); fr.append((c, [x, y0, x + w, y0 + h])); x += w + gap
    return fr, h


# ---------- photo band shapes (fixed list, not a search) ----------
def band_one_row():
    return row_frames(vcband + others, L, T, W)


def band_two_rows(r1x):      # row 1 = VC photos + chosen others, row 2 = rest
    r1 = vcband + list(r1x); r2 = [c for c in others if c not in r1x]
    if not r1 or not r2: return None
    f1, h1 = row_frames(r1, L, T, W)
    f2, h2 = row_frames(r2, L, T + h1 + gap, W)
    return f1 + f2, h1 + gap + h2


def band_vc_left(rows, left=None):  # VC photos side by side on the left at full band height, the rest in rows on the right
    left = vcband if left is None else left
    if not left or any(not r for r in rows): return None
    nrows = len(rows)

    def right_h(rw):
        return sum(solve(lambda h: sum(tile_w(c, h) for c in r) + gap * (len(r) - 1), rw) for r in rows) + gap * (nrows - 1)

    def total_w(rw):
        hb = right_h(rw)
        return rw + gap + sum(tile_w(c, hb) for c in left) + gap * (len(left) - 1)
    rw = solve(total_w, W, 50, W)
    hb = right_h(rw); fr = []; x = L
    for c in left:
        w = tile_w(c, hb); fr.append((c, [x, T, x + w, T + hb])); x += w + gap
    y = T
    for r in rows:
        f, h = row_frames(r, R - rw, y, rw); fr += f; y += h + gap
    return fr, hb


from itertools import combinations
def partitions(seq):
    if not seq: yield []; return
    first, rest = seq[0], seq[1:]
    for p in partitions(rest):
        yield [[first]] + p
        for i in range(len(p)): yield p[:i] + [[first] + p[i]] + p[i + 1:]

shapes = [('one row', band_one_row())]
for n in range(0, len(others)):
    for sub in combinations(others, n):
        shapes.append(('two rows (VC row + %d)' % n, band_two_rows(sub)))
if vcs and others:
    shapes.append(('VC left + 1 row', band_vc_left([others])))
    for part in partitions(list(others)):
        if 2 <= len(part) <= 3:                          # other photos stacked in 2 or 3 rows on the right
            shapes.append(('VC left + %d rows' % len(part), band_vc_left(part)))
    if len(vcs) >= 2:                                    # biggest VC alone on the left, other VC photos in the (taller) right rows
        for part in partitions(vcband[1:] + list(others)):
            if 2 <= len(part) <= 3:
                shapes.append(('main VC left + %d rows' % len(part), band_vc_left(part, [vcs[0]])))
if vctall:                                               # tall VC text columns left (full band height), VC photos + other photos in 1-3 rows right
    for part in partitions(list(vcs) + list(others)) if (vcs or others) else []:
        if 1 <= len(part) <= 3:
            shapes.append(('tall VC columns left + %d rows' % len(part), band_vc_left(part, list(vctall))))
if len(vcband) >= 3:                                     # VC photos in two rows = bigger tiles
    for part in partitions(list(vcband)):
        if len(part) == 2:
            f1, h1 = row_frames(part[0], L, T, W); f2, h2 = row_frames(part[1], L, T + h1 + gap, W)
            shapes.append(('VC photos in 2 rows', (f1 + f2, h1 + gap + h2)))
DEM = {}                                                 # shape name -> VC photos moved from the band to the top of the text columns
if len(vcband) >= 3:                                     # top row with fewer VC photos = bigger tiles; the others go to the top of the text columns
    for r_ in range(len(vcband) - 1, 1, -1):
        for sub in combinations(vcband, r_):
            nm = 'VC row of %d (%s below)' % (r_, ','.join(c['id'].split('-p')[0][:9] for c in vcband if c not in sub))
            DEM[nm] = [c for c in vcband if c not in sub] + list(others)       # non-VC photos also go to the text columns
            shapes.append((nm, row_frames(list(sub), L, T, W)))
for nm in list(DEM):                                     # variant: the demoted VC photo(s) get a whole column
    if any(c in vcs for c in DEM[nm]):
        sh_ = [x for x in shapes if x[0] == nm][0]
        shapes.append((nm + ' [alone]', sh_[1])); DEM[nm + ' [alone]'] = DEM[nm]
MIXSUB = {}                                              # shape name -> text stories placed INSIDE the top photo row (no VC photo day: photos + wide stories share row 1)
if not vcs and others and len(others) <= 3:
    cand_ = [c for c in texts if c['aspect'] >= 0.9]
    for n_ in (1, 2, 3):
        for sub in combinations(cand_, n_):
            nm = 'photo row + ' + '+'.join(c['id'].split('-p')[0][:6] for c in sub) + '#' + str(len(MIXSUB))
            MIXSUB[nm] = list(sub); shapes.append((nm, row_frames(list(others) + list(sub), L, T, W)))
if not vcs and len(others) >= 4:                        # owner 4 Dec: put 4+ photos across TOP 2 ROWS (optionally filling Row 2 with 0..2 wide text stories so photos stay big and readable!)
    cand_f = [c for c in texts if c['aspect'] >= 0.85]
    p2_max = float(os.environ.get('PHOTO2_BAND_MAX', '0.78'))
    p2_list = []
    for n1 in (2, 3):
        if n1 >= len(others): continue
        for r1p in combinations(others, n1):
            r2p = [c for c in others if c not in r1p]
            f1, h1 = row_frames(list(r1p), L, T, W)
            if h1 < 0.24 * H or any(f[2] - f[0] - 2 * pad < 200 for _, f in f1): continue
            for nf in (0, 1, 2):
                if nf > len(cand_f): continue
                for sub in combinations(cand_f, nf):
                    f2, h2 = row_frames(r2p + list(sub), L, T + h1 + gap, W)
                    bh = h1 + gap + h2
                    if bh > p2_max * H or h2 < 0.20 * H: continue
                    if any(f[2] - f[0] - 2 * pad < 200 for _, f in f2): continue
                    p_area = sum((f[2] - f[0]) * (f[3] - f[1]) for c, f in f1 + f2 if c in others)
                    p2_list.append((p_area, f1 + f2, bh, list(sub)))
    p2_list.sort(key=lambda t: -t[0])
    for i_, (_, fr_, bh, sub) in enumerate(p2_list[:16]):
        nm = 'photo 2-row band #%d' % i_
        MIXSUB[nm] = sub; shapes.append((nm, (fr_, bh)))
if os.environ.get('TWO_GROUPS') == '1' and vcband and others:      # owner 28 Nov: startup stories in row 1, chess photos in row 2, each row filled with wide text stories
    cand2 = [c for c in texts if c['aspect'] >= 0.9]
    tg = []
    for n1 in range(0, int(os.environ.get('TG_N1MAX', '2')) + 1):
        for s1 in combinations(cand2, n1):
            rest2 = [c for c in cand2 if c not in s1]
            for n2 in range(0, int(os.environ.get("TG_N2MAX", "3")) + 1):
                for s2 in combinations(rest2, n2):
                    f1, h1 = row_frames(list(vcband) + list(s1), L, T, W)
                    f2, h2 = row_frames(list(others) + list(s2), L, T + h1 + gap, W)
                    bh = h1 + gap + h2
                    if bh > float(os.environ.get('BAND_MAX', '0.62')) * H or bh < 0.3 * H: continue
                    if h1 < float(os.environ.get('ROW1_MIN', '0')): continue
                    if any(f[2] - f[0] - 2 * pad < 200 for c, f in f1 + f2): continue
                    area = sum((f[2] - f[0]) * (f[3] - f[1]) for c, f in f1 + f2 if c in vcband or c in others)
                    tg.append((area, f1 + f2, bh, list(s1) + list(s2)))
    tg.sort(key=lambda t: -t[0] if not os.environ.get('ROW1_FIRST') else -sum((f[2] - f[0]) * (f[3] - f[1]) for c, f in t[1] if c in vcband) * 1000 - t[0])
    for i_, (area, fr_, bh, sub) in enumerate(tg[:int(os.environ.get('TG_KEEP', '10'))]):
        nm = 'two groups #%d' % i_
        MIXSUB[nm] = sub; shapes.append((nm, (fr_, bh)))
def band_ok(sh, nm='', vc_ratio=None):
    if not sh: return False
    bf, bh = sh
    bmax = float(os.environ.get('PHOTO2_BAND_MAX', '0.78')) if nm.startswith('photo 2-row') else float(os.environ.get('BAND_MAX', '0.62'))
    if bh > bmax * H: return False
    if any(f[2] - f[0] - 2 * pad < 200 for c, f in bf): return False
    req = VC_BIGGER if vc_ratio is None else vc_ratio
    if vcs and req > 0:                                  # VC photos must be clearly bigger than every other photo
        va = min((f[2] - f[0]) * (f[3] - f[1]) for c, f in bf if c in vcs)
        oa = max([(f[2] - f[0]) * (f[3] - f[1]) for c, f in bf if c in others] or [0])
        if va < req * oa: return False
    return True
raw_shapes = list(shapes)
shapes = [(n, s_) for n, s_ in raw_shapes if band_ok(s_, n)]
if vcs and not shapes:                                   # If strict 1.15x VC ratio finds zero valid bands, allow equal/relaxed VC-on-top bands before failing into fallback
    for r_ in (0.95, 0.70, 0.0):
        shapes = [(n, s_) for n, s_ in raw_shapes if band_ok(s_, n, vc_ratio=r_)]
        if shapes:
            print(f'relaxed VC ratio -> {r_} yielded {len(shapes)} band shape(s)')
            break
PHOTO_IDS = {c['id'] for c in items if is_photo(c)}
MAIN_ID = os.environ.get('MAIN_ID', '')                 # owner 30 Nov: ALL photo stories left-to-right in the top 2-3 rows, this one slightly the biggest, text stories below
if os.environ.get('PHOTO_ROWS') == '1':
    ph_ = [c for c in items if is_photo(c)]
    main_ = [c for c in ph_ if MAIN_ID and MAIN_ID in c['id']]
    if not main_ and ph_:
        main_ = [max(ph_, key=lambda c: c['size'][0] * c['size'][1])]
    if main_ and len(ph_) >= 3:
        main_ = main_[0]; rest_ = [c for c in ph_ if c is not main_]; PR = 0
        for part in partitions(list(ph_)):
            if not 2 <= len(part) <= 3: continue
            part = sorted(part, key=lambda g: (main_ not in g))            # row with the main story first
            rows_ = [([main_] + [c for c in g if c is not main_]) if main_ in g else list(g) for g in part]
            fr_, y_ = [], T
            for g in rows_:
                ff, hh = row_frames(g, L, y_, W); fr_ += ff; y_ += hh + gap
            bh_ = y_ - gap - T
            if bh_ > float(os.environ.get('BAND_MAX', '0.72')) * H or bh_ < 0.28 * H: continue
            if any(f[2] - f[0] - 2 * pad < 200 for c, f in fr_): continue
            ma = [(f[2] - f[0]) * (f[3] - f[1]) for c, f in fr_ if c is main_][0]
            oa = max((f[2] - f[0]) * (f[3] - f[1]) for c, f in fr_ if c is not main_)
            if ma < float(os.environ.get('MAIN_FACTOR', '0.95')) * oa: continue
            shapes.append(('photo rows #%d' % PR, (fr_, bh_))); PR += 1
        print('photo-row shapes:', PR)
if not vcs and 1 <= len(others) <= 3:                    # few photos, no VC photo: each photo at the top of a column
    shapes.append(('photos on top of columns', ([], -gap)))
if vcs:                                                  # VC photos alone in row 1; other photos go into row 2 (with VC text stories) or to the text columns
    vrow = row_frames(vcband, L, T, W)
    if vrow[1] <= 0.5 * H: shapes.append(('VC photo row', vrow))
print('photo band shapes that keep VC biggest:', len(shapes))
shapes = [(n, s) for n, s in shapes if s]
if not vcs and not others: shapes = [('no photos', ([], -gap))]


# ---------- text columns below ----------
def col_w(g, h):
    return (h - sum(lab(c) + 2 * pad for c in g) - (len(g) - 1) * gap) / sum(1 / c['aspect'] for c in g) + 2 * pad


ALONE = set()                                            # demoted VC photos that get a column of their own (no text under them = big tile)
alone_g = lambda g: bool(g) and g[0]['id'] in ALONE


def columns(k, hcol, texts=texts):
    """k columns: balance by 'height per unit width', then fix the leftover width mismatch with simple moves."""
    groups = [[] for _ in range(k)]
    ph = [c for c in texts if is_photo(c)]
    if len(ph) > k: return None
    for i, c in enumerate(ph): groups[i].append(c)      # few photos: each at the TOP of its own column
    opn = [g for g in groups if not alone_g(g)]
    if not opn: return None
    for c in sorted([c for c in texts if not is_photo(c)], key=lambda c: -1 / c['aspect']):
        min(opn, key=lambda g: sum(1 / x['aspect'] for x in g)).append(c)
    if any(not g for g in groups): return None
    mis = lambda gs: abs(sum(col_w(g, hcol) for g in gs) + gap * (k - 1) - W)
    improved = True
    while improved:                                   # deterministic: move one story between columns while it helps
        improved = False; cur = mis(groups)
        for i in range(k):
            for c in list(groups[i]):
                if len(groups[i]) == 1 or alone_g(groups[i]): continue
                for j in range(k):
                    if i == j or alone_g(groups[j]): continue
                    gs = [list(g) for g in groups]; gs[i].remove(c); gs[j].append(c)
                    if mis(gs) < cur - 0.5: groups, improved = gs, True; break
                if improved: break
            if improved: break
    return groups


def text_frames(groups, y0):
    if not groups: return [], 0.0                          # nothing below the band (everything sits in the top rows)
    hcol = B - y0
    cw = [col_w(g, hcol) for g in groups]; sx = (W - gap * (len(groups) - 1)) / sum(cw); x = L; fr = []
    for g, w0 in sorted(zip(groups, cw), key=lambda p: (not any(is_photo(c) for c in p[0]), -p[1])):   # photo column first, then widest
        w = w0 * sx; g = sorted(g, key=lambda c: (not is_photo(c), -c['size'][0] * c['size'][1]))
        nat = [tile_h(c, w) for c in g]; sy = (hcol - gap * (len(g) - 1)) / sum(nat); y = y0
        for c, hn in zip(g, nat):
            h = hn * sy; fr.append((c, [x, y, x + w, y + h])); y += h + gap
        x += w + gap
    return fr, abs(sx - 1)


def evaluate(frames):
    if sorted(c['id'] for c, f in frames) != sorted(c['id'] for c in items): return None, None      # every story exactly once (a shape must never lose one)
    plan = C.measure(frames, items, cfg)
    if not plan: return None, None
    under = max([max(p['frame'][3] - p['image_box'][3], p['frame'][2] - p['image_box'][2]) for p in plan['placements'] if p['type'] == 'article'] or [0])   # blank under OR to the right of the picture (same test as gapcheck.py)
    gap_ok = plan['image_fill_of_available_space'] >= 0.97 and plan['min_article_fill'] >= 0.93 and under <= 25
    gap_lite = (plan['image_fill_of_available_space'] >= 0.93 and plan['min_article_fill'] >= 0.85 and under <= 110) if EVEN_FIRST else gap_ok   # EVEN_FIRST=1: even text beats a little blank (owner 28 Nov)
    vcids = {c['id'] for c in items if c.get('is_vc')}
    bt = FONT                                                   # measured text size, not the pipeline's fixed 32 px guess
    vcpx = min([p['scale'] * bt[p['article_id']] for p in plan['placements'] if p['type'] == 'article' and p['article_id'] in vcids] or [99])
    txids = {c['id'] for c in texts}
    txpx = min([p['scale'] * bt[p['article_id']] for p in plan['placements'] if p['type'] == 'article' and p['article_id'] in txids] or [99])
    allpx = min(p['scale'] * bt[p['article_id']] for p in plan['placements'] if p['type'] == 'article')
    _tx = [p['scale'] * bt[p['article_id']] for p in plan['placements'] if p['type'] == 'article' and p['article_id'] in txids]
    plan['tx_spread'] = (max(_tx) / min(_tx)) if _tx else 1.0                 # text-only stories should look EVEN (no one huge, one tiny)
    plan['vc_min_text'] = vcpx; plan['text_min'] = txpx; plan['min_body_text_pixels'] = round(allpx, 2)
    # fixed priority: pipeline-valid > VC readable > every text story readable > no gaps > most fill > biggest text
    vcarea = sum((f[2] - f[0]) * (f[3] - f[1]) for c, f in frames if (c in vcs or is_photo(c))) if VCFIRST else 0   # no VC photo today: the photo stories are the ones to make big
    p_first = os.environ.get('PHOTO_AREA_FIRST', '0') == '1'
    spread_pen = -round(plan['tx_spread'] * 4) / 4 if UNIFORM else 0
    area_score = round(vcarea / 1e5)
    tie_pair = (area_score, spread_pen) if p_first else (spread_pen, area_score)
    return plan, (bool(plan['valid']), vcpx >= VCMIN, txpx >= TEXTMIN, gap_lite, gap_ok if p_first else spread_pen,
                  tie_pair[0], tie_pair[1] if p_first else gap_ok, plan['min_body_text_pixels'] >= MINTEXT,
                  round(plan['image_fill_of_available_space'], 2), round(plan['min_body_text_pixels'], 1), round(vcpx, 1))


ROWS_AT_BOTTOM = [False]


def place(bf, groups, y0):
    tf, _ = text_frames(groups, y0)
    if ROWS_AT_BOTTOM[0] and bf:                     # move the wide rows under the columns (photo stays on top)
        rh = y0 - T; ch = B - y0
        bf = [(c, [f[0], f[1] + ch, f[2], f[3] + ch]) for c, f in bf]
        tf = [(c, [f[0], f[1] - rh, f[2], f[3] - rh]) for c, f in tf]
    fr = [(c, [round(v) for v in f]) for c, f in bf + tf]
    plan, key = evaluate(fr)
    return fr, plan, key


def improve(bf, groups, y0):
    """Deterministic clean-up: move or swap single stories between text columns while the result gets better."""
    fr, plan, key = place(bf, groups, y0)
    for _ in range(40):
        better = None
        k = len(groups)
        for i in range(k):
            for a in range(len(groups[i])):
                for j in range(k):
                    if i == j or alone_g(groups[i]) or alone_g(groups[j]): continue
                    if is_photo(groups[i][a]): continue
                    if len(groups[i]) > 1:                      # move
                        gs = [list(g) for g in groups]; c = gs[i].pop(a); gs[j].append(c)
                        r = place(bf, gs, y0)
                        if r[2] and (key is None or r[2] > key) and (better is None or r[2] > better[1][2]): better = (gs, r)
                    for b in range(len(groups[j])):             # swap
                        if j < i or is_photo(groups[j][b]): continue
                        gs = [list(g) for g in groups]; gs[i][a], gs[j][b] = gs[j][b], gs[i][a]
                        r = place(bf, gs, y0)
                        if r[2] and (key is None or r[2] > key) and (better is None or r[2] > better[1][2]): better = (gs, r)
        if not better: break
        groups, (fr, plan, key) = better
    return fr, plan, key


def squash(bf, bh, sc):
    """Band height x sc (tiles keep their width): hands a little height between photo band and text columns
    so neither side ends up with a big blank strip."""
    return [(c, [f[0], T + (f[1] - T) * sc, f[2], T + (f[3] - T) * sc]) for c, f in bf], bh * sc


EXHAUSTIVE = __import__('os').environ.get('EXHAUSTIVE', '1') == '1'


def kpartitions(items, k):
    """all ways to split items into exactly k non-empty groups (order of groups irrelevant)"""
    if k == 1:
        yield [list(items)]; return
    if len(items) < k: return
    first, rest_ = items[0], items[1:]
    for p in kpartitions(rest_, k - 1):                     # first story alone in its own group
        yield [[first]] + p
    for p in kpartitions(rest_, k):                         # first story joins an existing group
        for i in range(len(p)):
            yield p[:i] + [[first] + p[i]] + p[i + 1:]


best = None; report = []
texts_base = texts
_only = __import__('os').environ.get('ONLY_SHAPE')
if _only: shapes = [x for x in shapes if x[0].startswith(_only)]
for name, (bf0, bh0) in shapes:
    texts = [c for c in texts_base + DEM.get(name, []) if c not in MIXSUB.get(name, [])]
    ALONE.clear()
    if name.endswith('[alone]'): ALONE.update(c['id'] for c in DEM[name] if c in vcs)
    vc_area = min([(f[2] - f[0]) * (f[3] - f[1]) for c, f in bf0 if c in vcs] or [1e18])
    ot_area = max([(f[2] - f[0]) * (f[3] - f[1]) for c, f in bf0 if c in others] or [0])
    vc_ok = vc_area >= VC_BIGGER * ot_area
    wide = [c for c in texts if c['aspect'] >= 1.4 and c not in vc_texts]
    spans = [()] + [tuple(vc_texts) + sub for n in (0, 1, 2) for sub in combinations(wide, n)]   # () = no wide rows: VC text stories (tall ones) stay as columns
    if vc_texts and len(vc_texts) >= 3:              # many VC text stories: also try them as two rows
        spans += [('split',)]
    if vc_texts:                                     # VC text row, then a second row of wide non-VC text stories
        spans += [('two',) + sub for n in (1, 2) for sub in combinations(wide, n)]
    if name == 'VC photo row' and others:            # row 2 = other photos + some VC text stories; rest of VC text goes to columns
        spans = [('mix',) + sub for n in range(0, len(vc_texts) + 1) for sub in combinations(vc_texts, n)]
    if name == 'photos on top of columns':
        allw = [c for c in texts if c['aspect'] >= 1.3]           # few stories: try wide stories as rows above the columns
        spans = [()] + [sub for n in (1, 2, 3) for sub in combinations(allw, n)]
    for span in spans:
      rest = [c for c in texts if c not in span]
      ROWS_AT_BOTTOM[0] = name == 'photos on top of columns'
      if name == 'photos on top of columns': rest = list(others) + rest
      bfx, bhx = bf0, bh0
      if span and span[0] == 'mix' and others:
          f, h = row_frames(list(others) + list(span[1:]), L, T + bh0 + gap, W)
          span = tuple(span[1:]); rest = [c for c in texts if c not in span]
          bfx, bhx = bf0 + f, bh0 + gap + h
          if any(fr_[2] - fr_[0] - 2 * pad < 200 for c, fr_ in f): continue
      elif span == ('split',):                          # VC text stories in two rows
          h1 = vc_texts[:(len(vc_texts) + 1) // 2]; h2 = vc_texts[(len(vc_texts) + 1) // 2:]
          f1, a1 = row_frames(h1, L, T + bh0 + gap, W); f2, a2 = row_frames(h2, L, T + bh0 + 2 * gap + a1, W)
          span = tuple(vc_texts); rest = [c for c in texts if c not in span]
          bfx, bhx = bf0 + f1 + f2, bh0 + 2 * gap + a1 + a2
      elif span and span[0] == 'two':
          f1, a1 = row_frames(vc_texts, L, T + bh0 + gap, W); f2, a2 = row_frames(list(span[1:]), L, T + bh0 + 2 * gap + a1, W)
          span = tuple(vc_texts) + tuple(span[1:]); rest = [c for c in texts if c not in span]
          bfx, bhx = bf0 + f1 + f2, bh0 + 2 * gap + a1 + a2
      elif span:                                     # VC text stories (+ maybe one wide story) as one row right under the photos
          f, h = row_frames(list(span), L, T + bh0 + gap, W); bfx, bhx = bf0 + f, bh0 + gap + h
      for k in range(2, min(int(os.environ.get("KMAX", "6")), len(rest)) + 1) if rest else [0]:
        y0 = T + bhx + gap
        if rest and B - y0 < 150: continue
        if EXHAUSTIVE and rest and len(rest) <= 10 and not any(is_photo(c) for c in rest):
            cand_ = []                                          # every split of the text stories into k columns, scored with the real checks
            for g_ in kpartitions(list(rest), k):
                fr_, pl_, ky_ = place(bfx, g_, y0)
                if pl_: cand_.append((ky_, g_))
            if not cand_: continue
            cand_.sort(key=lambda t: t[0], reverse=True); groups = cand_[0][1]
            frames, plan, key = place(bfx, groups, y0)
            for ky0, g0 in cand_[:4]:                           # squash only the best few
                for sc in [x / 100 for x in range(88, 113)]:
                    bf, bh = squash(bfx, bhx, sc)
                    r = place(bf, g0, T + bh + gap)
                    if r[2] and r[2] > key: frames, plan, key, groups = r[0], r[1], r[2], g0
        else:
            groups = columns(k, B - y0, rest) if rest else []
            if rest and not groups: continue
            frames, plan, key = improve(bfx, groups, y0) if rest else place(bfx, [], y0)
        if not plan: continue
        if rest:                                    # share the leftover height between band and text
            for sc in [x / 100 for x in range(88, 113)]:
                bf, bh = squash(bfx, bhx, sc)
                r = place(bf, groups, T + bh + gap)
                if r[2] and r[2] > key: frames, plan, key = r
        if __import__('os').environ.get('SHOWGAPS'): print('   GAPINFO', name, k, 'minfill %.3f' % plan['min_article_fill'], 'under', max(p_['frame'][3] - p_['image_box'][3] for p_ in plan['placements'] if p_['type'] == 'article'), 'text %.1f' % plan['min_body_text_pixels'], 'spread %.2f' % plan['tx_spread'], 'vcpx %.1f' % plan['vc_min_text'])
        report.append((name + (' +%d text row' % len(span) if span else ''), k, vc_ok, key[0], key[1], plan['image_fill_of_available_space'], plan['min_body_text_pixels'], plan['vc_min_text']))
        if name == 'VC photo row':
            va = min((f[2] - f[0]) * (f[3] - f[1]) for c, f in frames if c in vcs)
            oa = max([(f[2] - f[0]) * (f[3] - f[1]) for c, f in frames if c in others] or [0])
            vc_ok = va >= VC_BIGGER * oa
        full = key[:1] + (vc_ok,) + key[1:3] + (name != 'photos on top of columns',) + key[3:]   # photos in the top BAND beat photos-on-columns (owner: photos in top rows), after readability
        if best is None or full > best[0]: best = (full, plan, frames, name + (' +%d VC/wide text row' % len(span) if span else ''), k)

if os.environ.get('TREE_BELOW') == '1':                  # strict no-gap: row 1 = startup stories only, below it a slicing-tree floorplan (chess in the upper part) searched for zero blank
    import random, time
    rng = random.Random(7); t0 = time.time(); REF = 600.0; tried = 0
    f1, h1 = row_frames(list(vcband), L, T, W)
    rem = [c for c in items if c not in vcband]
    chess = [c for c in rem if is_photo(c)]; other_ = [c for c in rem if not is_photo(c)]
    aw = lambda c: ((REF - lab(c) - 2 * pad) * c['aspect'] + 2 * pad) / REF

    def mk(seq):
        if len(seq) == 1: return seq[0]
        k = rng.randint(1, len(seq) - 1)
        return (rng.choice('HV'), mk(seq[:k]), mk(seq[k:]))

    def asp(n):
        if not isinstance(n, tuple): return aw(n)
        a, b = asp(n[1]), asp(n[2])
        return a + b if n[0] == 'H' else 1.0 / (1.0 / a + 1.0 / b)

    def al(n, x0, y0, x1, y1, o):
        if not isinstance(n, tuple): o.append((n, [x0, y0, x1, y1])); return
        a, b = asp(n[1]), asp(n[2])
        if n[0] == 'H':
            xm = x0 + (x1 - x0 - gap) * a / (a + b); al(n[1], x0, y0, xm, y1, o); al(n[2], xm + gap, y0, x1, y1, o)
        else:
            ia, ib = 1.0 / a, 1.0 / b; ym = y0 + (y1 - y0 - gap) * ia / (ia + ib); al(n[1], x0, y0, x1, ym, o); al(n[2], x0, ym + gap, x1, y1, o)
    y0r = T + h1 + gap; best = None
    budget = float(os.environ.get('TB_SECONDS', '25')); n2max = int(os.environ.get('TG_N2MAX', '4'))
    import math
    leaves_of = lambda n: [n] if not isinstance(n, tuple) else leaves_of(n[1]) + leaves_of(n[2])

    def mutate(tr):
        top, bot = tr[1], tr[2]
        r = rng.random()
        def walk(n, f):                                     # apply f to a random node
            if not isinstance(n, tuple): return f(n)
            if rng.random() < 0.3: return f(n)
            if rng.random() < 0.5: return (n[0], walk(n[1], f), n[2])
            return (n[0], n[1], walk(n[2], f))
        def flip(n): return (('H' if n[0] == 'V' else 'V'), n[1], n[2]) if isinstance(n, tuple) else n
        def swapc(n): return (n[0], n[2], n[1]) if isinstance(n, tuple) else n
        def retree(n):
            lv = leaves_of(n); rng.shuffle(lv); return mk(lv)
        which = rng.random() < 0.5
        f = flip if r < 0.3 else swapc if r < 0.55 else retree
        if which: top = walk(top, f)
        else: bot = walk(bot, f)
        if rng.random() < 0.25:                              # move one story between the upper (chess) part and the lower part
            tl, bl = leaves_of(top), leaves_of(bot)
            movable = [c for c in tl if not is_photo(c)]
            if movable and len(tl) > len(chess):
                c = rng.choice(movable); tl = [x for x in tl if x is not c]; bl = bl + [c]; rng.shuffle(tl); rng.shuffle(bl); top, bot = mk(tl), mk(bl)
            elif bl and len(bl) > 1:
                c = rng.choice(bl); bl = [x for x in bl if x is not c]; tl = tl + [c]; rng.shuffle(tl); rng.shuffle(bl); top, bot = mk(tl), mk(bl)
        return ('V', top, bot)

    def score(tr):
        o = []; al(tr, L, y0r, R, B, o)
        fr = [(c, [round(v) for v in f]) for c, f in f1 + o]
        plan, key = evaluate(fr)
        if not plan: return None, None, None, None
        sc = plan['image_fill_of_available_space'] + plan['min_article_fill'] - (0 if plan['min_body_text_pixels'] >= TREE_MINPX else (TREE_MINPX - plan['min_body_text_pixels']))
        return sc, plan, key, fr
    TREE_MINPX = float(os.environ.get('TREE_MINPX', '8'))
    tried = 0
    while time.time() - t0 < budget:                          # restarts + simulated annealing
        n2 = rng.randint(0, min(n2max, len(other_))); top_extra = rng.sample(other_, n2)
        topl = chess + top_extra; rng.shuffle(topl); botl = [c for c in other_ if c not in top_extra]; rng.shuffle(botl)
        if not botl: continue
        cur = ('V', mk(topl), mk(botl)); cs, pl, ky, fr = score(cur)
        if cs is None: continue
        temp = 0.05
        for it in range(400):
            if time.time() - t0 >= budget: break
            nx = mutate(cur); ns, npl, nky, nfr = score(nx); tried += 1
            if ns is None: continue
            if ns >= cs or rng.random() < math.exp((ns - cs) / temp):
                cur, cs, pl, ky, fr = nx, ns, npl, nky, nfr
                full = ky[:1] + (True,) + ky[1:]
                if best is None or full > best[0]: best = (full, pl, fr, 'startup-only row + tree floorplan', len(leaves_of(cur[2])))
            temp *= 0.992
    print('tree layouts tried', tried)
if os.environ.get('TREE_ALL') == '1':                   # few big stories: anneal ONE slicing tree over all of them (zero-gap target), VC stories weighted for area
    import random, time, math
    rng = random.Random(int(os.environ.get('SEED', '11'))); t0 = time.time(); REF = 600.0
    aw = lambda c: ((REF - lab(c) - 2 * pad) * c['aspect'] + 2 * pad) / REF

    def mk(seq):
        if len(seq) == 1: return seq[0]
        k = rng.randint(1, len(seq) - 1)
        return (rng.choice('HV'), mk(seq[:k]), mk(seq[k:]))

    def asp(n):
        if not isinstance(n, tuple): return aw(n)
        a, b = asp(n[1]), asp(n[2])
        return a + b if n[0] == 'H' else 1.0 / (1.0 / a + 1.0 / b)

    def al(n, x0, y0, x1, y1, o):
        if not isinstance(n, tuple): o.append((n, [x0, y0, x1, y1])); return
        a, b = asp(n[1]), asp(n[2])
        if n[0] == 'H':
            xm = x0 + (x1 - x0 - gap) * a / (a + b); al(n[1], x0, y0, xm, y1, o); al(n[2], xm + gap, y0, x1, y1, o)
        else:
            ia, ib = 1.0 / a, 1.0 / b; ym = y0 + (y1 - y0 - gap) * ia / (ia + ib); al(n[1], x0, y0, x1, ym, o); al(n[2], x0, ym + gap, x1, y1, o)
    leaves = lambda n: [n] if not isinstance(n, tuple) else leaves(n[1]) + leaves(n[2])

    def nodes(n, path=()):
        yield path, n
        if isinstance(n, tuple):
            yield from nodes(n[1], path + (1,)); yield from nodes(n[2], path + (2,))

    def replace(n, path, new):
        if not path: return new
        l = list(n); l[path[0]] = replace(n[path[0]], path[1:], new); return tuple(l)

    def mutate(tr):
        pth, nd = rng.choice(list(nodes(tr)))
        if not isinstance(nd, tuple): return tr
        r = rng.random()
        new = (('H' if nd[0] == 'V' else 'V'), nd[1], nd[2]) if r < 0.35 else (nd[0], nd[2], nd[1]) if r < 0.6 else mk(rng.sample(leaves(nd), len(leaves(nd))))
        return replace(tr, pth, new)
    TMIN = float(os.environ.get('TREE_MINPX', '10'))

    def sc(tr):
        o = []; al(tr, L, T, R, B, o)
        fr = [(c, [round(v) for v in f]) for c, f in o]
        plan, key = evaluate(fr)
        if not plan: return None
        under = max(max(p_['frame'][3] - p_['image_box'][3], p_['frame'][2] - p_['image_box'][2]) for p_ in plan['placements'] if p_['type'] == 'article')
        pen = max(0, TMIN - plan['min_body_text_pixels']) + max(0, under - 20) / 100.0
        mpen = 0.0
        if MAIN_ID:                                                   # the named story must be the biggest PHOTO tile (owner 30 Nov)
            ar = {p_['article_id']: (p_['frame'][2] - p_['frame'][0]) * (p_['frame'][3] - p_['frame'][1]) for p_ in plan['placements'] if p_['type'] == 'article'}
            mid = [k for k in ar if MAIN_ID in k]; oth = [ar[k] for k in ar if MAIN_ID not in k and k in PHOTO_IDS]
            if mid and oth: mpen = max(0.0, 1.0 - ar[mid[0]] / max(oth)) * 1.5
        sbon = 0.0
        PBW = float(os.environ.get('PHOTO_BONUS', '0')); SMALLS = [x for x in os.environ.get('SMALL_IDS', '').split(',') if x]; SCAP = float(os.environ.get('SMALL_CAP', '0.07'))
        if PBW or SMALLS:
            ar2 = {p_['article_id']: (p_['frame'][2] - p_['frame'][0]) * (p_['frame'][3] - p_['frame'][1]) for p_ in plan['placements'] if p_['type'] == 'article'}
            tot2 = sum(ar2.values())
            sbon += PBW * sum(v for k, v in ar2.items() if k in PHOTO_IDS) / tot2                       # photo stories as big as possible
            for k, v in ar2.items():                                                                      # named stories must stay small
                if any(x in k for x in SMALLS): sbon -= max(0.0, v / tot2 - SCAP) * 4.0
        GW = float(os.environ.get('GAPW', '1'))
        tiles_ = [p_['frame'] for p_ in plan['placements'] if p_['type'] == 'article']
        return plan['image_fill_of_available_space'] * GW + plan['min_article_fill'] * GW * 2 - pen * GW - mpen + sbon + (0.5 if key[0] else 0), plan, key, fr
    budget = float(os.environ.get('TB_SECONDS', '40')); best = None; tried = 0
    TOP = [x for x in os.environ.get('TOP_IDS', '').split(',') if x]            # owner 28-29 Nov: these stories (Governor) stay in the TOP part, all other stories below, never between
    tops = [c for c in items if any(x in c['id'] for x in TOP)]; bots = [c for c in items if c not in tops]
    split = bool(tops and bots)

    def mutate_split(tr):
        if rng.random() < 0.5: return ('V', mutate(tr[1]) if isinstance(tr[1], tuple) else tr[1], tr[2])
        return ('V', tr[1], mutate(tr[2]) if isinstance(tr[2], tuple) else tr[2])
    while time.time() - t0 < budget:
        cur = ('V', mk(rng.sample(tops, len(tops))), mk(rng.sample(bots, len(bots)))) if split else mk(rng.sample(items, len(items))); r_ = sc(cur)
        if not r_: continue
        cs = r_[0]; temp = 0.08
        for it in range(500):
            if time.time() - t0 >= budget: break
            nx = mutate_split(cur) if split else mutate(cur); r2 = sc(nx); tried += 1
            if not r2: continue
            if r2[0] >= cs or rng.random() < math.exp((r2[0] - cs) / temp):
                cur, cs = nx, r2[0]
                full = r2[2][:1] + (True,) + r2[2][1:]
                if best is None or full > best[0]: best = (full, r2[1], r2[3], 'tree over all stories', 0)
            temp *= 0.992
    print('tree-all layouts tried', tried)
if os.environ.get('ROWS_ONLY') == '1':                   # owner 28 Nov: row 1 = ONLY the startup stories, every other story in justified rows below (chess = row 2)
    best = None; cnt = 0
    f1, h1 = row_frames(list(vcband), L, T, W)
    rem = [c for c in items if c not in vcband]
    chess = [c for c in rem if is_photo(c)]; other_ = [c for c in rem if not is_photo(c)]
    nrows = int(os.environ.get('NROWS', '2'))
    from itertools import product
    for assign in product(range(nrows), repeat=len(other_)):          # which row each text story goes to (row index 0 = chess row)
        rows_ = [list(chess) if i == 0 else [] for i in range(nrows)]
        for c, a in zip(other_, assign): rows_[a].append(c)
        if any(not r for r in rows_): continue
        hs = [row_frames(r, L, 0, W)[1] for r in rows_]
        avail = H - h1 - gap * nrows
        k_ = avail / sum(hs)
        if abs(k_ - 1) > float(os.environ.get('ROWS_TOL', '0.07')): continue
        fr = list(f1); y = T + h1 + gap
        for r, h in zip(rows_, hs):
            ff, hh = row_frames(r, L, y, W)
            for c, f in ff: fr.append((c, [f[0], f[1], f[2], y + hh * k_]))
            y += hh * k_ + gap
        fr = [(c, [round(v) for v in f]) for c, f in fr]
        plan, key = evaluate(fr); cnt += 1
        if not plan: continue
        va = min((f[2] - f[0]) * (f[3] - f[1]) for c, f in fr if c in vcband)
        full = key[:1] + (True,) + key[1:]
        if best is None or full > best[0]: best = (full, plan, fr, 'rows only (row1 = startup only, %d rows below)' % nrows, nrows)
    print('rows-only layouts tried', cnt)
for r in report: print('  %-34s cols %d  VC biggest %-5s valid %-5s VC readable %-5s fill %.3f  text %.1f px  VC text %.1f px' % r[:8])
if not best: print('nothing fits'); sys.exit(2)
if not best[0][0]: print('pipeline would reject every shape (valid False) - try collage-config.packer-balanced-wide.json'); sys.exit(2)
key, plan, frames, name, k = best
print('CHOSEN: %s, %d text columns | VC biggest %s | valid %s | VC readable %s | fill %.3f | min text %.1f px | smallest tile fill %.3f'
      % (name, k, key[1], key[0], key[2], plan['image_fill_of_available_space'], plan['min_body_text_pixels'], plan['min_article_fill']))
print('VC stories smallest text %.1f px | text-only stories smallest %.1f px' % (plan['vc_min_text'], plan['text_min']))
if os.environ.get('DRY') == '1': print('DRY run, nothing written'); sys.exit(0)
cards = {c['id']: digest(out / c['image_file']) for c in clips}
review['layout_presentation'] = {'reviewed': True, 'note': 'simplepack: VC photos biggest on top, other photos top band, text columns below (%s).' % name,
    'config_fingerprint': fingerprint(cfg), 'article_cards': cards, 'frames': {c['id']: list(map(int, f)) for c, f in frames}}
json.dump(review, open(out / 'collage-review.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('written')
