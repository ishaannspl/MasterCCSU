"""Draws the empty collage page for the layout editor: template, date and a blank white news area.

Read-only use of the pipeline: it only imports its config loader, date and font helpers. Nothing in the
pipeline or in runs/<date>/ other than the editor folder is written.

Usage: python editor_background.py DATE [collage-config.json]
"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

from ccsu_pipeline.collage import date_presentation, font, load_collage_config

ROOT = Path(__file__).resolve().parent


def main():
    date = sys.argv[1]
    cfg = load_collage_config(sys.argv[2] if len(sys.argv) > 2 else None)
    with Image.open(cfg['template']) as original:
        canvas = original.convert('RGB').resize(tuple(cfg['canvas']), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(canvas)
    if cfg.get('date_background', '#faf9ed') is not None:
        draw.rectangle(cfg['date_box'], fill=cfg.get('date_background', '#faf9ed'))
    shown = date_presentation(date, cfg)
    draw.text(tuple(shown['position']), shown['text'], font=font(cfg, shown['font_size'], 'date_font_candidates'),
              fill=cfg.get('date_color', '#da342d'), anchor=shown['anchor'])
    draw.rectangle(cfg['content_box'], fill='white')
    out = ROOT / 'runs' / date / 'editor'
    out.mkdir(parents=True, exist_ok=True)
    canvas.save(out / 'background.png')
    print(out / 'background.png')


if __name__ == '__main__':
    main()
