"""Final blank-space check for a built collage. usage: gapcheck.py <run_dir e.g. .../runs/2026-11-18>
Exit 0 = OK, exit 3 = gaps too big (do NOT send; re-run tightpack or tell the owner). Limits: overall fill >= 0.97, every tile fill >= 0.93,
blank under any tile <= 25 px (canvas px)."""
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
c = json.load(open(run / 'collage' / 'manifest.json', encoding='utf-8')); L = c['layout']
bad = []
fill = L['image_fill_of_available_space']; minfill = L['min_article_fill']
for p in L['placements']:
    if p['type'] != 'article': continue
    f, ib = p['frame'], p['image_box']
    under = f[3] - ib[3]; right = f[2] - ib[2]
    if under > 25 or right > 25: bad.append((p['article_id'][:34], 'blank under %d px, right %d px' % (under, right)))
print('overall fill', fill, '| smallest tile fill', minfill, '| min text px', L['min_body_text_pixels'])
if fill < 0.97 or minfill < 0.93: bad.append(('collage', 'fill %.3f / min tile %.3f below limit' % (fill, minfill)))
for b in bad: print('GAP PROBLEM', b)
sys.exit(3 if bad else 0)
