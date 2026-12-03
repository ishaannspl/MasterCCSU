"""Archive of one day: high-quality cut-outs of every ACCEPTED CCSU story plus the full newspaper pages they came from.

    python archive_day.py --date 2026-12-01          # build runs/<date>/delivery/archive/
    python archive_day.py --zip 2026-12-01 cutouts    # stream a zip (cutouts | pages | all) to stdout (the dashboard uses this)

Output (inside delivery/, so the daily cleanup keeps it):
    delivery/archive/cutouts/<paper>_p<page>_<id>.png   each story re-rendered from the ORIGINAL page PDF at high resolution (not the small collage clip)
    delivery/archive/pages/<paper>_p<page>.pdf          the whole newspaper page (original PDF; image-only papers: a PDF made from the page image)
    delivery/archive/index.json                         paper, edition, page, headline, files, flags for the dashboard page /archive

It needs the downloaded pages in .cache/<paper>/<date>/, so it must run BEFORE the daily cleanup deletes them (agent_run.py calls it after the review).
"""
import argparse
import io
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import agent_tools as T  # noqa: E402

PAPER_NAMES = {'hindustan': 'Hindustan', 'jagran': 'Dainik Jagran', 'amarujala': 'Amar Ujala', 'janwani': 'Janwani', 'inext': 'i Next', 'dharanews': 'Dhara News'}
SCALE = 8.0            # PDF points x 8 = 576 dpi (the collage clips are 300 dpi)
MAX_SIDE = 7000        # never write a huge file for a tall story


def paper_label(pub):
    base = pub.replace('-ghaziabad', '').replace('-noida', '').replace('-greater-noida', '')
    name = PAPER_NAMES.get(base, base.title())
    return name + (' (Ghaziabad)' if 'ghaziabad' in pub else ' (Noida)' if 'noida' in pub else '')


def slug(pub):
    return re.sub(r'[^a-z0-9]+', '-', pub.lower()).strip('-')


def archive_dir(date):
    return T.run_dir(date) / 'delivery' / 'archive'


def accepted_candidates(date):
    man = T.read_json(T.run_dir(date) / 'manifest.json', {}) or {}
    held = T.read_json(T.run_dir(date) / 'decisions.json', {}) or {}
    return [c for c in man.get('candidates', []) if (held.get(c['id']) or {}).get('decision') == 'accept'], held


def page_pdf(date, pub, section, page):
    """Path of a PDF of the whole page (original PDF, or made from the page image for image-only papers); None when the page is not downloaded."""
    f = T.page_files(date, pub, section, page)
    if f['pdf'].exists():
        return f['pdf'], 'original'
    img = f['orig'] if f['orig'].exists() else (f['png180'] if f['png180'].exists() else None)
    return (img, 'image') if img else (None, None)


def build(date):
    from PIL import Image
    cands, held = accepted_candidates(date)
    if not cands:
        print(f'ARCHIVE {date}: no accepted stories')
        return 0
    out = archive_dir(date)
    (out / 'cutouts').mkdir(parents=True, exist_ok=True)
    (out / 'pages').mkdir(parents=True, exist_ok=True)
    vc = T.read_json(T.agent_dir(date) / 'vc-check.json', {}) or {}
    stories, pages, missing = [], {}, []
    for c in cands:
        pub, section, page = c['publication'], c.get('section') or 'main', int(c['page'])
        paper = paper_label(pub)
        name = f'{slug(pub)}_p{page:02d}_{c["id"][-12:]}'
        rect = c.get('crop_bbox_points') or c.get('reviewed_bbox_points') or c.get('bbox_points')
        cut_file, quality = None, 'collage clip'
        try:
            got = T.render(date, pub, section, page, rect, scale=SCALE) if rect else None
        except Exception as e:  # noqa: BLE001
            got = None
            print(f'ARCHIVE render failed for {c["id"]}: {e}')
        if got:
            im = got[0]
            if max(im.size) > MAX_SIDE:
                im.thumbnail((MAX_SIDE, MAX_SIDE))
            im.save(out / 'cutouts' / f'{name}.png', optimize=False)
            from_pdf = T.page_files(date, pub, section, page)['pdf'].exists()
            cut_file = f'{name}.png'
            quality = f'{im.size[0]}x{im.size[1]} px (' + ('re-rendered from the original page PDF, 576 dpi' if from_pdf else 'cut from the page image: this paper publishes no PDF, so this is its best quality') + ')'
        elif c.get('image_file') and (T.run_dir(date) / c['image_file']).exists():
            src = T.run_dir(date) / c['image_file']
            Image.open(src).convert('RGB').save(out / 'cutouts' / f'{name}.png')
            cut_file, quality = f'{name}.png', 'collage clip (original page not available)'
            missing.append(c['id'])
        pkey = (pub, section, page)
        if pkey not in pages:
            src, kind = page_pdf(date, pub, section, page)
            pname = f'{slug(pub)}_p{page:02d}.pdf' if section == 'main' else f'{slug(pub)}_{slug(section)}_p{page:02d}.pdf'
            if src is not None:
                if kind == 'original':
                    (out / 'pages' / pname).write_bytes(Path(src).read_bytes())
                else:
                    Image.open(src).convert('RGB').save(out / 'pages' / pname, 'PDF', resolution=200.0)
                pages[pkey] = {'file': pname, 'paper': paper, 'pub': pub, 'section': section, 'page': page, 'source': kind,
                               'size_mb': round((out / 'pages' / pname).stat().st_size / 1e6, 1), 'source_url': c.get('source_page') or c.get('source_url')}
            else:
                pages[pkey] = None
        v = vc.get(c['id']) or {}
        stories.append({'id': c['id'], 'paper': paper, 'pub': pub, 'edition': c.get('edition'), 'section': section, 'page': page,
                        'headline': c.get('headline') or (held.get(c['id']) or {}).get('headline') or c['id'],
                        'cutout': cut_file, 'quality': quality, 'page_pdf': (pages.get(pkey) or {}).get('file'),
                        'vc': bool(v.get('vc') or c.get('is_vc')), 'photo': bool(v.get('photo')),
                        'source_url': c.get('source_page') or c.get('source_url')})
    stories.sort(key=lambda s: (not s['vc'], s['paper'], s['page']))
    (out / 'index.json').write_text(json.dumps({'date': date, 'stories': stories, 'pages': [p for p in pages.values() if p],
                                                'built_at': __import__('time').strftime('%Y-%m-%d %H:%M:%S')}, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'ARCHIVE {date}: {len(stories)} cut-out(s), {len([p for p in pages.values() if p])} page PDF(s)' + (f', {len(missing)} only as collage clip' if missing else ''))
    return len(stories)


def stream_zip(date, kind):
    out = archive_dir(date)
    kinds = ['cutouts', 'pages'] if kind == 'all' else [kind]
    zf = zipfile.ZipFile(sys.stdout.buffer, 'w', zipfile.ZIP_STORED)       # PNG and PDF are already compressed
    for k in kinds:
        for f in sorted((out / k).glob('*')):
            zf.write(f, f'{k}/{f.name}')
    zf.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date')
    ap.add_argument('--zip', nargs=2, metavar=('DATE', 'KIND'))
    a = ap.parse_args()
    if a.zip:
        stream_zip(a.zip[0], a.zip[1])
        return 0
    if not a.date:
        ap.error('--date is required')
    build(a.date)
    return 0


if __name__ == '__main__':
    sys.exit(main())
