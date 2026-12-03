"""Shows WHERE the CCSU name is printed on a candidate's page, so the right article box can be chosen.

The pipeline's proposed crop is sometimes a neighbouring story (it was the exam story next to the library notice on
8 Nov) or only a headline. This tool reads the page's cached OCR words, finds every CCSU alias, and writes an annotated
picture with a ruler in PAGE POINTS (the same units as bbox_points in `review --bbox` and quick_review.py):

    green boxes (hit 1, 2, ...) = where an alias is printed        red box = the pipeline's proposed crop
    rulers     = page-point coordinates (x along the top, y down the left side)

Usage:  python alias_locate.py --date 2026-11-08 --id jagran-main-p35-de125b6858ce [--radius 380]
Read-only for the pipeline's data: it only writes runs/DATE/proofs/<id>-locate.png.
Needs the OCR cache of that date (the run's .cache folder), so it works right after the scraper / daily --offline.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from ccsu_pipeline.vendor.inext_daily import words_from_tsv, keyword_spans  # noqa: E402
from ccsu_pipeline.vendor.inext_extract import ALIASES  # noqa: E402

DPI = 180
SCALE = DPI / 72  # image pixels per page point


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def find_page_image(cache, section, page):
    for name in (f'page-{page:02d}-180dpi.png', f'{section}-{page:02d}-original-pixels.png'):
        if (cache / name).exists():
            return cache / name
    return None


def ruler(draw, size, origin, step=50):
    """Tick labels in page points along the top and the left edge of the cropped picture."""
    font = ImageFont.load_default()
    ox, oy = origin  # page point at the picture's top-left
    w, h = size
    first_x = int(ox // step + 1) * step
    x = first_x
    while (x - ox) * SCALE < w:
        px = (x - ox) * SCALE
        draw.line([(px, 0), (px, 14)], fill=(0, 0, 0), width=2)
        draw.text((px + 2, 14), str(x), fill=(0, 0, 0), font=font)
        x += step
    y = int(oy // step + 1) * step
    while (y - oy) * SCALE < h:
        py = (y - oy) * SCALE
        draw.line([(0, py), (14, py)], fill=(0, 0, 0), width=2)
        draw.text((16, py - 5), str(y), fill=(0, 0, 0), font=font)
        y += step


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--date', required=True)
    p.add_argument('--id', required=True, help='candidate id from the manifest')
    p.add_argument('--radius', type=int, default=380, help='page points shown around the alias hit (default 380)')
    p.add_argument('--brief', action='store_true', help='print one summary line only')
    p.add_argument('--max-width', type=int, default=1700, help='width of the picture in pixels (default 1700)')
    args = p.parse_args()

    run = ROOT / 'runs' / args.date
    manifest = read_json(run / 'manifest.json', {})
    cand = next((c for c in manifest.get('candidates', []) if c.get('id') == args.id), None)
    if not cand:
        # rejected / pending candidates are not always listed in the manifest: read the id itself
        m = re.match(r'^(?P<pub>[a-z]+)-(?P<section>.+)-p(?P<page>\d+)-[0-9a-f]{12}$', args.id)
        if not m:
            print(f'Cannot read publication and page from the id {args.id}')
            return 2
        cand = {'publication': m['pub'], 'section': m['section'], 'page': int(m['page'])}
        decision = (read_json(run / 'decisions.json', {}) or {}).get(args.id) or {}
        proof = read_json(run / 'proofs' / f'{args.id}.json', {}) or {}
        cand['bbox_points'] = decision.get('bbox_points') or proof.get('crop_bbox_points')
    pub, page, section = cand['publication'], int(cand['page']), cand.get('section', 'main')
    cache = ROOT / '.cache' / pub / args.date
    image = find_page_image(cache, section, page)
    if not image:
        print(f'No cached page image for {pub} page {page} in {cache}. Run: run.cmd daily --offline --date {args.date}')
        return 2
    ocr_file = cache / (hashlib.sha256(image.read_bytes()).hexdigest() + '.tsv-ocr.json')
    ocr = read_json(ocr_file)
    if not ocr:
        print('The OCR cache for this page is missing; run the daily scan first (daily --offline).')
        return 2
    words = words_from_tsv(ocr.get('tsv'))
    spans = keyword_spans(words, ALIASES)
    with Image.open(image) as im:
        page_w, page_h = im.size[0] / SCALE, im.size[1] / SCALE
        proposal = cand.get('bbox_points') if isinstance(cand.get('bbox_points'), list) and len(cand['bbox_points']) == 4 else None
        if not args.brief:
            print(f'{args.id}: {pub} page {page}  ({page_w:.0f} x {page_h:.0f} page points)')
            if proposal:
                print('Pipeline proposal (red):  [{:.0f}, {:.0f}, {:.0f}, {:.0f}]'.format(*proposal))
        if not spans:
            print('HITS=0' if args.brief else 'No CCSU alias found in the OCR words of this page. The mention may be misread: look at the full page proof.')
            return 1
        hits = []
        for s in spans:
            xs0 = min(w['bbox'][0] for w in s['words']); ys0 = min(w['bbox'][1] for w in s['words'])
            xs1 = max(w['bbox'][2] for w in s['words']); ys1 = max(w['bbox'][3] for w in s['words'])
            box = [xs0, ys0, xs1, ys1]
            inside = bool(proposal) and proposal[0] - 2 <= (xs0 + xs1) / 2 <= proposal[2] + 2 and proposal[1] - 2 <= (ys0 + ys1) / 2 <= proposal[3] + 2
            # the printed line around the hit, left to right
            cy = (ys0 + ys1) / 2
            near = sorted((w for w in words if abs((w['bbox'][1] + w['bbox'][3]) / 2 - cy) < 9 and abs(w['bbox'][0] - xs0) < 260),
                          key=lambda w: w['bbox'][0])
            hits.append((s['alias'], box, inside, ' '.join(w['text'] for w in near)))
        for i, (alias, box, inside, line) in enumerate([] if args.brief else hits, 1):
            print('Hit {}: "{}" at [{:.0f}, {:.0f}, {:.0f}, {:.0f}]  {}'.format(
                i, alias, *box, 'INSIDE the red proposal' if inside else 'OUTSIDE the red proposal (the proposal is probably a neighbouring story)'))
            print(f'       line: {line[:140]}')

        # picture: crop around all hits, drawn on a copy
        x0 = max(0, min(h[1][0] for h in hits) - args.radius)
        y0 = max(0, min(h[1][1] for h in hits) - args.radius)
        x1 = min(page_w, max(h[1][2] for h in hits) + args.radius)
        y1 = min(page_h, max(h[1][3] for h in hits) + args.radius)
        crop = im.convert('RGB').crop((round(x0 * SCALE), round(y0 * SCALE), round(x1 * SCALE), round(y1 * SCALE)))
        draw = ImageDraw.Draw(crop)

        def rect(box, colour, width):
            draw.rectangle([(box[0] - x0) * SCALE, (box[1] - y0) * SCALE, (box[2] - x0) * SCALE, (box[3] - y0) * SCALE], outline=colour, width=width)

        if proposal:
            rect(proposal, (220, 30, 30), 4)
        label_font = ImageFont.load_default()
        for n, (_, box, _, _) in enumerate(hits, 1):
            rect([box[0] - 3, box[1] - 3, box[2] + 3, box[3] + 3], (0, 170, 60), 6)
            draw.text(((box[0] - x0) * SCALE, max(0, (box[1] - y0) * SCALE - 14)), f'hit {n}', fill=(0, 120, 40), font=label_font)
        ruler(draw, crop.size, (x0, y0))
        if crop.width > args.max_width:
            k = args.max_width / crop.width
            crop = crop.resize((args.max_width, round(crop.height * k)), Image.Resampling.LANCZOS)
        out = run / 'proofs' / f'{args.id}-locate.png'
        out.parent.mkdir(exist_ok=True)
        crop.save(out)
    if args.brief:
        inside_n = sum(1 for h in hits if h[2])
        print(f'HITS={len(hits)} INSIDE={inside_n} PICTURE={out}')
        return 0
    print(f'Picture: {out}')
    print('Next: open it, find the printed boundary of the article that contains a green box (rulers are page points), '
          'then use that box as bbox_points. Do not reject or leave pending only because the red box shows another story.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
