"""One call that prepares the whole review: proofs for every pending candidate, a CCSU-location picture where needed, and a compact table.

It replaces many separate commands (summary, proof per candidate, locate per candidate) and keeps their output short,
which is what keeps the review agent's token use low. Small JPEG copies (about 900 px wide) are written next to the full proofs.

It also writes three small files for run-agent, which attaches the images to the agent as pictures
(the agent cannot otherwise look at pictures when it runs headless):
    runs/DATE/prepared-images.txt   one image path per line (project-relative)
    runs/DATE/prepared-args.txt     the same as ready-made "-i path -i path" arguments (one line)
    runs/DATE/prepare-table.txt     the numbered table that is appended to the agent's prompt

Usage:  python prepare_review.py --date 2026-11-08
Writes only under runs/DATE/ (proofs through the pipeline's own `proof` command and alias_locate.py, plus the three files above).
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
ROOT = Path(__file__).resolve().parent
SMALL = 900       # width of the small pictures: readable, and cheaper for the agent than full-size proofs
MAX_IMAGES = 60   # attached images per run (a busy day has about 35 candidates): keeps the token cost bounded
NL = chr(10)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def small_copy(png):
    png = Path(png)
    if not png.exists():
        return None
    out = png.with_name(png.stem + '-small.jpg')
    with Image.open(png) as im:
        im = im.convert('RGB')
        if im.width > SMALL:
            im = im.resize((SMALL, round(im.height * SMALL / im.width)), Image.Resampling.LANCZOS)
        im.save(out, quality=82)
    return out


def run(args):
    # a Linux server runs the pipeline with its server configs (Chromium, Linux fonts), exactly as bot.js / run.sh do
    if sys.platform != 'win32' and args[:2] == ['-m', 'ccsu_pipeline'] and (ROOT / 'config.server.json').exists():
        args = [*args, '--config', 'config.server.json', '--collage-config', 'collage-config.server.json']
    return subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--date', required=True)
    p.add_argument('--light', action='store_true', help='compact table with the OCR text; pictures only where the proposed crop looks doubtful (fewer tokens)')
    args = p.parse_args()
    runs = ROOT / 'runs' / args.date
    manifest = read_json(runs / 'manifest.json')
    if not manifest:
        print(f'runs/{args.date}/manifest.json not found: run the scraper / daily --offline first')
        return 2
    decisions = read_json(runs / 'decisions.json', {}) or {}
    pending = [c for c in manifest.get('candidates', []) if decisions.get(c['id'], {}).get('decision') in (None, 'pending')]
    lines = [f'Candidates: {len(manifest.get("candidates", []))}  pending: {len(pending)}']
    attached = []   # project-relative paths, in the order they are attached to the agent

    def attach(path):
        if not path or len(attached) >= MAX_IMAGES:
            return None
        attached.append(str(Path(path).resolve().relative_to(ROOT)))
        return len(attached)

    for n, c in enumerate(pending, 1):
        cid = c['id']
        proof = run(['-m', 'ccsu_pipeline', 'proof', '--date', args.date, '--id', cid])
        meta = read_json(runs / 'proofs' / f'{cid}.json', {}) or {}
        page_small = small_copy(meta.get('full_page_file') or runs / 'proofs' / f'{cid}-page.png')
        crop_small = small_copy(meta.get('crop_file') or runs / 'proofs' / f'{cid}-crop.png')
        loc = run(['alias_locate.py', '--date', args.date, '--id', cid, '--brief', '--max-width', str(SMALL)])
        line = (loc.stdout.strip().splitlines() or [''])[-1]
        m = re.search(r'HITS=(\d+)(?: INSIDE=(\d+) PICTURE=(.*))?', line)
        hits, inside, picture = (int(m[1]), int(m[2] or 0), m[3]) if m else (0, 0, None)
        locate_small = small_copy(picture) if picture else None
        box = c.get('bbox_points')
        headline = (c.get('headline') or c.get('crop_text') or c.get('text') or '').replace(NL, ' ').strip()[:70]
        # the locate picture is the only one with a ruler (bbox_points are read from it); attach it only when the proposal may be wrong:
        # no CCSU mention inside it, or the pipeline itself asked for a layout review
        needs_locate = bool(c.get('layout_review_required')) or (hits > 0 and inside == 0)
        if args.light:
            text_snip = re.sub(r'\s+', ' ', (c.get('crop_text') or c.get('text') or '')).strip()[:260]
            doubtful = bool(c.get('layout_review_required')) or (hits > 0 and inside == 0) or len(text_snip) < 80
            crop_no = attach(crop_small) if doubtful else None
            locate_no = attach(locate_small) if (locate_small and needs_locate) else None
            pics = ('crop #%d' % crop_no if crop_no else 'no crop picture') + (' + locate #%d (rulers = page points)' % locate_no if locate_no else '')
            lines.append(NL + f'{n}. {cid} | {c.get("publication", "")} p{c.get("page", "")} | CCSU mentions {hits} on page, {inside} in the proposed crop'
                         + (' | pipeline asks for a layout review' if c.get('layout_review_required') else ''))
            lines.append(f'   head: {headline}')
            lines.append(f'   text: {text_snip}')
            lines.append(f'   pictures: {pics}   proposal: {[round(v) for v in box] if box else None}')
            continue
        crop_no = attach(crop_small)
        locate_no = attach(locate_small) if (locate_small and needs_locate) else None
        lines.append(NL + f'{n}. {cid}  ({c.get("publication", "")} p{c.get("page", "")})')
        lines.append(f'   headline : {headline}')
        lines.append(f'   proposal : {[round(v) for v in box] if box else None}  layout_review_required={bool(c.get("layout_review_required"))}')
        lines.append(f'   CCSU hits: {hits} on the page, {inside} inside the proposal' + ('' if hits == 0 or inside > 0 else '  <- the proposal may show another story'))
        if proof.returncode != 0:
            lines.append('   proof    : FAILED to build')
        if crop_no is None:
            lines.append('   attached : NO IMAGE (the image limit was reached): decide from the headline and text only, or leave it pending')
        else:
            lines.append(f'   attached : crop = image #{crop_no} (no coordinates)' + (f', locate = image #{locate_no} (green = CCSU printed, red = proposal, rulers = PAGE POINTS: take bbox_points only from here)' if locate_no else ''))
        lines.append(f'   files    : crop {crop_small} | page {page_small} | locate {locate_small}')
    lines.append(NL + 'Next: decide from the attached images; use bbox_points whenever the crop is not the whole article.')
    text = NL.join(lines)
    print(text)
    (runs / 'prepared-images.txt').write_text(NL.join(attached) + (NL if attached else ''), encoding='utf-8')
    (runs / 'prepared-args.txt').write_text(' '.join(f'-i {a}' for a in attached) + NL, encoding='utf-8')
    (runs / 'prepare-table.txt').write_text(text + NL, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
