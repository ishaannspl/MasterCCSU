"""Exact tight packer: photo stories in a top band (1-2 rows), text stories in newspaper columns below; every clip fills its tile width.
usage: tightpack.py <date> <runs> <collage_config> <seconds> <photo ids file(json list)>"""
import sys, json, random, time, math
from pathlib import Path
sys.path.insert(0, r'D:\NUFORM SOCIAL\MASTER-CCSU\ccsu-pipeline')
from ccsu_pipeline import collage as C
from ccsu_pipeline.selection import load_policy, fingerprint
from ccsu_pipeline.common import digest
date, runs, cfgp, budget, pfile = sys.argv[1], Path(sys.argv[2]), sys.argv[3], float(sys.argv[4]), sys.argv[5]
MINTEXT = float(sys.argv[6]) if len(sys.argv) > 6 else 8.5   # readable floor (px)
MAXMIS = float(sys.argv[7]) if len(sys.argv) > 7 else 0.03   # allowed height mismatch before scaling (blank space)
out = runs / date
cfg = C.load_collage_config(cfgp); policy = load_policy()
ready, clips = C.checked_clips(out, policy)
review = json.load(open(out / 'collage-review.json', encoding='utf-8'))
items = C.reviewed_items(clips, review, policy, cfg)
photo_ids = set(json.load(open(pfile)))
photos = [c for c in items if c['id'] in photo_ids]; texts = [c for c in items if c['id'] not in photo_ids]
l, t, r, b = cfg['content_box']; W = r - l; H = b - t; gap = cfg['gutter']; pad = cfg['article_padding']
lab = lambda c: C.header_height(c, cfg)
print('photos', len(photos), 'texts', len(texts))
def row_h(g):
    lo, hi = 40.0, float(H)
    for _ in range(50):
        h = (lo + hi) / 2
        w = sum((h - lab(c) - 2 * pad) * c['aspect'] + 2 * pad for c in g) + gap * (len(g) - 1)
        if w > W: hi = h
        else: lo = h
    return lo
def col_w(g, h):
    return (h - sum(lab(c) + 2 * pad for c in g) - (len(g) - 1) * gap) / sum(1 / c['aspect'] for c in g) + 2 * pad
def cols_h(groups):
    lo, hi = 40.0, float(H)
    for _ in range(50):
        h = (lo + hi) / 2
        if sum(col_w(g, h) for g in groups) + gap * (len(groups) - 1) > W: hi = h
        else: lo = h
    return lo
def build(prows, groups):
    hbs = [row_h(g) for g in prows]
    hc = cols_h(groups)
    avail = H - gap * len(prows)            # gaps: between band rows and between the band and the columns
    S = sum(hbs) + hc
    k = avail / S
    mis = abs(S + gap * len(prows) - H) / H
    frames = []; y = t
    for g, h0 in zip(prows, hbs):
        h = h0 * k
        tw = [((h0 - lab(c) - 2 * pad) * c['aspect'] + 2 * pad) for c in g]
        sx = (W - gap * (len(g) - 1)) / sum(tw); x = l
        for c, w0 in zip(g, tw):
            w = w0 * sx; frames.append((c, [x, y, x + w, y + h])); x += w + gap
        y += h + gap
    hcol = b - y
    cw = [col_w(g, hc) for g in groups]; sx = (W - gap * (len(groups) - 1)) / sum(cw); x = l
    for g, w0 in zip(groups, cw):
        w = w0 * sx
        nat = [((w - 2 * pad) / c['aspect'] + lab(c) + 2 * pad) for c in g]
        sy = (hcol - gap * (len(g) - 1)) / sum(nat); yy = y
        for c, hn in zip(g, nat):
            h = hn * sy; frames.append((c, [x, yy, x + w, yy + h])); yy += h + gap
        x += w + gap
    return [(c, [round(v) for v in f]) for c, f in frames], mis
rng = random.Random(11); n = len(texts); best = None; tried = 0; t0 = time.time(); seen = set()
while time.time() - t0 < budget:
    p = list(photos); rng.shuffle(p)
    prows = [p] if (len(p) <= 5 and rng.random() < .3) else [p[:(c := rng.randint(2, len(p) - 2))], p[c:]] if len(p) >= 4 else [p]
    kcol = rng.randint(3, min(8, n - 1)); order = list(texts); rng.shuffle(order)
    cuts = sorted(rng.sample(range(1, n), kcol - 1)); groups = [order[i:j] for i, j in zip([0] + cuts, cuts + [n])]
    sig = (tuple(tuple(c['uid'] for c in g) for g in prows), tuple(tuple(c['uid'] for c in g) for g in groups))
    if sig in seen: continue
    seen.add(sig)
    frames, mis = build(prows, groups)
    if mis > MAXMIS: continue
    plan = C.measure(frames, items, cfg); tried += 1
    if not plan or not plan['valid']: continue
    if plan['min_body_text_pixels'] < MINTEXT: continue
    key = (round(plan['image_fill_of_available_space'], 3), round(plan['min_article_fill'], 3), round(plan['min_body_text_pixels'], 1))
    if best is None or key > best[0]: best = (key, plan, frames)
print('tried', tried, 'best', None if not best else best[0])
if not best: sys.exit(2)
plan, frames = best[1], best[2]
cards = {c['id']: digest(out / c['image_file']) for c in clips}
review['layout_presentation'] = {'reviewed': True, 'note': 'Tight exact packing: photo stories in the top band, text stories in newspaper columns.',
    'config_fingerprint': fingerprint(cfg), 'article_cards': cards, 'frames': {c['id']: list(map(int, f)) for c, f in frames}}
json.dump(review, open(out / 'collage-review.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print('written; min text', plan['min_body_text_pixels'], 'fill', plan['image_fill_of_available_space'], 'min tile', plan['min_article_fill'])
