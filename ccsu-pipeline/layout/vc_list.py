"""Lists the clips that go into the collage of one run, for the VC and photo check (agent_run.py vc_check).
usage: python layout/vc_list.py <run_dir e.g. runs/2026-11-26> [collage_config.json]
Prints one JSON line: [{"id", "headline", "image_path" (absolute), "is_vc", "has_photo", "ocr_chars"}, ...]
Run AFTER quick_review.py rank (it reads collage-review.json)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ccsu_pipeline import collage as C  # noqa: E402
from ccsu_pipeline.selection import load_policy  # noqa: E402

out = Path(sys.argv[1])
cfgp = sys.argv[2] if len(sys.argv) > 2 else str(ROOT / 'collage-config.simple.json')
cfg = C.load_collage_config(cfgp)
policy = load_policy()
ready, clips = C.checked_clips(out, policy)
review = json.load(open(out / 'collage-review.json', encoding='utf-8'))
items = C.reviewed_items(clips, review, policy, cfg)
rows = []
for c in items:
    img = Path(c.get('source_image_path') or c['image_path'])
    if not img.is_absolute():
        img = (ROOT / img)
    rows.append({'id': c['id'], 'headline': c.get('headline') or '', 'image_path': str(img.resolve()),
                 'is_vc': bool(c.get('is_vc')), 'has_photo': bool(c.get('has_photo')),
                 'ocr_chars': len((c.get('crop_text') or '') + (c.get('context_text') or ''))})
print(json.dumps(rows, ensure_ascii=False))
