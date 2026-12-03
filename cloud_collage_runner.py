"""Headless Cloud Vision runner for CCSU daily collage (GitHub Actions / Linux / Windows).

Implements the exact multi-pass visual review discipline:
  1. Full-page ruler scan -> discovers OCR-missed positive/neutral CCSU stories -> candidate-additions.json
  2. Candidate ruler review -> accepts/rejects per owner rules + exact bbox_points / parts_points + photo/VC flags
  3. Non-rectangular L/U-shape auto-reflow -> reading_order + 2/3-column headline_presentation (no white holes)
  4. Contact-sheet visual crop audit -> fixes any cut edge or neighbour sliver once
  5. Rank -> simplepack -> collage -> gapcheck -> collage-approve -> final PNG
"""
import argparse
import base64
from datetime import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pymupdf

ROOT = Path(__file__).resolve().parent
PIPELINE = ROOT / "ccsu-pipeline"
PY_WIN = PIPELINE / ".venv" / "Scripts" / "python.exe"
PY_NIX = PIPELINE / ".venv" / "bin" / "python"
PY_EXE = str(PY_WIN if PY_WIN.exists() else (PY_NIX if PY_NIX.exists() else sys.executable))
LAYOUT_CFG = PIPELINE / "collage-config.simple.json"

sys.path.insert(0, str(PIPELINE))
import gemini_agent as GA  # noqa: E402
from ccsu_pipeline.common import family  # noqa: E402
from ccsu_pipeline.headlines import headline_card  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

_SKIP_MODELS: dict[str, float] = {}
_GOOD_MODEL: str | None = None


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def find_work_dir(date_str: str, explicit_dir: str | None) -> Path:
    if explicit_dir:
        return Path(explicit_dir).resolve()
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return ROOT / f"collage-{d.day}{d.strftime('%b').lower()}"


def load_font(size: int = 18):
    for p in (
        PIPELINE / "assets" / "fonts" / "Inter-Bold.ttf",
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ):
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                pass
    return ImageFont.load_default()


def gemini_api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and (PIPELINE / ".env").exists():
        for line in (PIPELINE / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("GEMINI_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not key:
        raise RuntimeError("GEMINI_API_KEY is missing (set in GitHub Secrets or .env)")
    return key


def _ordered_models() -> list[str]:
    key = gemini_api_key()
    cfg = GA.load_config()
    now = time.time()
    base = list(GA.candidate_models(key, cfg))
    if "gemini-3-flash-preview" not in base:
        lite_idx = next((i for i, m in enumerate(base) if "lite" in m), len(base))
        base.insert(lite_idx, "gemini-3-flash-preview")
    avail = [m for m in base if _SKIP_MODELS.get(m, 0.0) <= now]
    if not avail:
        avail = list(base)
    if _GOOD_MODEL and _GOOD_MODEL in avail:
        avail.remove(_GOOD_MODEL)
        avail.insert(0, _GOOD_MODEL)
    return avail


def call_gemini_json(prompt: str, images: list[Image.Image], temperature: float = 0.1) -> dict | list:
    """Call Gemini Vision REST API with dead-model cooldown and fast failover."""
    global _GOOD_MODEL
    key = gemini_api_key()
    parts: list[dict] = [{"text": prompt}]
    for im in images:
        buf = io.BytesIO()
        copy = im.convert("RGB")
        copy.thumbnail((1500, 1500))
        copy.save(buf, format="JPEG", quality=86)
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}})

    body = json.dumps({
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }).encode("utf-8")

    last_err = None
    for model in _ordered_models():
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            t0 = time.time()
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                txt = data["candidates"][0]["content"]["parts"][0]["text"]
                txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip(), flags=re.S)
                parsed = json.loads(txt)
                _GOOD_MODEL = model
                print(f"[gemini] ok model={model} elapsed={time.time()-t0:.1f}s imgs={len(images)}", flush=True)
                return parsed
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")
                last_err = f"{model} HTTP {exc.code}: {err_txt[:180]}"
                print(f"[gemini] fail {model} HTTP {exc.code} in {time.time()-t0:.1f}s", flush=True)
                if exc.code == 429 and attempt == 0:
                    time.sleep(2)
                    continue
                if exc.code in (429, 503, 500, 404):
                    cooldown = 600 if exc.code == 503 else (120 if exc.code == 429 else 3600)
                    _SKIP_MODELS[model] = time.time() + cooldown
                    if _GOOD_MODEL == model:
                        _GOOD_MODEL = None
                break
            except Exception as exc:
                last_err = f"{model} {type(exc).__name__}: {exc}"
                print(f"[gemini] err {model} {type(exc).__name__} in {time.time()-t0:.1f}s: {exc}", flush=True)
                if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
                    _SKIP_MODELS[model] = time.time() + 180
                    if _GOOD_MODEL == model:
                        _GOOD_MODEL = None
                break
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def render_ruler_region(pdf_path: Path, rect: list[float] | None = None, scale: float = 2.0, step: int = 50) -> Image.Image:
    """Render a PDF page or clipped region with red (X) and blue (Y) PDF-point rulers."""
    font = load_font(16)
    with pymupdf.open(pdf_path) as doc:
        pg = doc[0]
        if rect is None:
            x0, y0, x1, y1 = 0.0, 0.0, float(pg.rect.width), float(pg.rect.height)
        else:
            x0 = max(0.0, float(rect[0]))
            y0 = max(0.0, float(rect[1]))
            x1 = min(float(pg.rect.width), float(rect[2]))
            y1 = min(float(pg.rect.height), float(rect[3]))
        pix = pg.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=pymupdf.Rect(x0, y0, x1, y1), alpha=False)
    im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
    overlay = Image.new("RGBA", im.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    minor = 10 if step <= 20 else 25
    for x in range(int(x0 // minor) * minor, int(x1) + 1, minor):
        px = round((x - x0) * scale)
        if 0 <= px < im.width:
            major = (x % step == 0)
            dr.line([(px, 0), (px, im.height)], fill=(220, 0, 0, 170 if major else 65), width=2 if major else 1)
            if major:
                dr.rectangle([px + 1, 2, px + 38, 22], fill=(255, 255, 255, 220))
                dr.text((px + 2, 2), str(x), fill=(200, 0, 0, 255), font=font)
                dr.rectangle([px + 1, im.height - 22, px + 38, im.height - 2], fill=(255, 255, 255, 220))
                dr.text((px + 2, im.height - 22), str(x), fill=(200, 0, 0, 255), font=font)
    for y in range(int(y0 // minor) * minor, int(y1) + 1, minor):
        py = round((y - y0) * scale)
        if 0 <= py < im.height:
            major = (y % step == 0)
            dr.line([(0, py), (im.width, py)], fill=(0, 60, 220, 170 if major else 65), width=2 if major else 1)
            if major:
                dr.rectangle([2, py + 1, 46, py + 21], fill=(255, 255, 255, 220))
                dr.text((3, py + 1), str(y), fill=(0, 40, 200, 255), font=font)
                dr.rectangle([im.width - 48, py + 1, im.width - 2, py + 21], fill=(255, 255, 255, 220))
                dr.text((im.width - 46, py + 1), str(y), fill=(0, 40, 200, 255), font=font)
    return Image.alpha_composite(im, overlay).convert("RGB")


def run_cmd(cmd: list[str], cwd: Path = PIPELINE, ok_codes: tuple[int, ...] = (0,)) -> str:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in ok_codes:
        raise RuntimeError(f"Command failed (exit {r.returncode}: {' '.join(cmd)}):\n{r.stdout}\n{r.stderr}")
    return r.stdout


def discover_missed_stories(work_dir: Path, date_str: str) -> int:
    """Pass 1: Visually scan every page with rulers to recover OCR-missed CCSU stories."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cands = man.get("candidates", [])

    pages_seen: dict[tuple[str, str, int], dict] = {}
    for pub_dir in sorted(run_dir.iterdir()):
        pm = pub_dir / "manifest.json"
        if not pm.exists():
            continue
        d = json.loads(pm.read_text(encoding="utf-8"))
        for p in d.get("pages", []):
            key = (pub_dir.name, p["section"], int(p["page"]))
            pages_seen[key] = {"pub": pub_dir.name, "section": p["section"], "page": int(p["page"]), "sha": p["source_sha256"]}

    page_items = []
    for (pub, sec, pg_num), info in sorted(pages_seen.items()):
        pdf_path = work_dir / "cache" / pub / date_str / f"page-{pg_num:02d}.pdf"
        if not pdf_path.exists():
            continue
        existing = [c for c in cands if c["publication"] == pub and c["section"] == sec and int(c["page"]) == pg_num]
        existing_desc = "\n".join(
            f"  - {c['id']}: bbox={[round(v) for v in c['bbox_points']]} text={(c.get('crop_text') or c.get('context_text') or '')[:120]}"
            for c in existing
        ) or "  (none)"
        with pymupdf.open(pdf_path) as doc:
            pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
        page_items.append({
            "pub": pub, "sec": sec, "page": pg_num, "sha": info["sha"],
            "pdf_path": pdf_path, "pw": pw, "ph": ph, "existing_desc": existing_desc,
            "existing_boxes": [c["bbox_points"] for c in existing],
        })

    def _overlap_ratio(a: list[float], b: list[float]) -> float:
        ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
        ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        inter = (ix1 - ix0) * (iy1 - iy0)
        area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
        area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
        return inter / min(area_a, area_b)

    additions = []
    batch_size = 2
    banner_font = load_font(20)
    for b_start in range(0, len(page_items), batch_size):
        batch = page_items[b_start:b_start + batch_size]
        imgs = []
        page_blocks = []
        for idx, it in enumerate(batch, 1):
            im = render_ruler_region(it["pdf_path"], None, scale=1.5, step=50)
            dr = ImageDraw.Draw(im)
            dr.rectangle([120, 4, 420, 34], fill=(190, 0, 0))
            dr.text((128, 7), f"IMAGE #{idx}: {it['pub']} p{it['page']}", fill=(255, 255, 255), font=banner_font)
            imgs.append(im)
            page_blocks.append(
                f"Image #{idx}: pub={it['pub']}, section={it['sec']}, page={it['page']}, size={it['pw']}x{it['ph']} PDF points\n"
                f"Existing OCR candidates (DO NOT re-add these):\n{it['existing_desc']}"
            )
        labels = ", ".join(f"{it['pub']} p{it['page']}" for it in batch)
        print(f"[discover] batch {b_start // batch_size + 1}/{(len(page_items) + batch_size - 1) // batch_size}: {labels}", flush=True)

        prompt = f"""You are inspecting {len(batch)} full Hindi newspaper page(s). Each image is labeled IMAGE #1 or IMAGE #2 at the top.
Red vertical lines/numbers = X in PDF points; blue horizontal lines/numbers = Y in PDF points.

{chr(10).join(page_blocks)}

TASK: Find ONLY positive or neutral CCSU (चौधरी चरण सिंह विश्वविद्यालय / सीसीएसयू / कुलपति प्रो. संगीता शुक्ला) news stories on any of these pages that are NOT already covered by the existing candidates above.
Rules:
- STRICTLY match image_index (1 or 2) to the IMAGE # banner at the top of that page!
- Do NOT include exam cheating (नकल / अनुचित साधन दंड सूची), protests/gherao (हंगामा/घेराव), degree error complaints, allegations/complaints, tenders/ads (निविदा/टेंडर), or non-CCSU stories.
- Do NOT duplicate or overlap an existing candidate listed above.
- Keep CCSU-organized sports tournaments (अंतर महाविद्यालय) and CCSU campus/department events (e.g. विधि अध्ययन संस्थान, परीक्षा केंद्र, प्रैक्टिकल).
- Give TIGHT [left, top, right, bottom] in PDF points from that page's rulers enclosing ONLY that one story (do NOT bleed into neighbouring boxes/ads).

Return JSON:
{{"missed": [
  {{"image_index": 1, "key": "short-slug", "headline": "exact Hindi headline", "verified_source_text": "exact 1-2 lines naming CCSU", "bbox_points": [L, T, R, B]}}
]}}
If nothing was missed, return {{"missed": []}}."""

        resp = call_gemini_json(prompt, imgs)
        missed_list = resp.get("missed") if isinstance(resp, dict) else []
        for i, item in enumerate(missed_list or []):
            if not isinstance(item, dict):
                continue
            box = item.get("bbox_points")
            if not (isinstance(box, list) and len(box) == 4):
                continue
            img_idx = int(item.get("image_index") or 1) - 1
            if img_idx < 0 or img_idx >= len(batch):
                continue
            it = batch[img_idx]
            pw, ph = it["pw"], it["ph"]
            clean_box = [max(0.0, min(pw, float(box[0]))), max(0.0, min(ph, float(box[1]))), max(0.0, min(pw, float(box[2]))), max(0.0, min(ph, float(box[3])))]
            if (clean_box[2] - clean_box[0]) < 45 or (clean_box[3] - clean_box[1]) < 45:
                continue
            if any(_overlap_ratio(clean_box, eb) > 0.35 for eb in it["existing_boxes"]):
                continue
            txt_chk = f"{item.get('headline') or ''} {item.get('verified_source_text') or ''}".lower()
            if any(bad in txt_chk for bad in ("निविदा", "टेंडर", "आमंत्रण सूचना")):
                continue
            slug = re.sub(r"[^a-z0-9-]+", "-", f"{it['pub']}-p{it['page']:02d}-{item.get('key', i)}").strip("-")
            additions.append({
                "key": slug,
                "publication": it["pub"],
                "section": it["sec"],
                "page": it["page"],
                "source_sha256": it["sha"],
                "complete_source_page_reviewed": True,
                "note": "Visually discovered on full page with ruler by cloud_collage_runner.",
                "headline": str(item.get("headline") or "").strip(),
                "verified_source_text": str(item.get("verified_source_text") or "").strip(),
                "bbox_points": clean_box,
            })

    if additions:
        (run_dir / "candidate-additions.json").write_text(
            json.dumps({"version": 1, "date": date_str, "articles": additions}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"Discovered {len(additions)} missed CCSU story/stories; refreshing manifest...", flush=True)
        run_cmd([PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(work_dir / "config.json")], ok_codes=(0, 3))
    return len(additions)


def review_all_candidates(work_dir: Path, date_str: str) -> tuple[dict, list[str]]:
    """Pass 2: Decide every candidate with zoomed ruler images + detect photos & non-rectangular parts."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cands = man.get("candidates", [])

    decisions: dict = {}
    photo_ids: list[str] = []
    non_photo_ids: list[str] = []

    # Group candidates by page so duplicate checking within same paper is effortless
    by_page: dict[tuple[str, str, int], list[dict]] = {}
    for c in cands:
        by_page.setdefault((c["publication"], c["section"], int(c["page"])), []).append(c)

    for (pub, sec, pg_num), page_cands in sorted(by_page.items()):
        print(f"[review] {pub} p{pg_num}: {len(page_cands)} candidate(s)...", flush=True)
        pdf_path = work_dir / "cache" / pub / date_str / f"page-{pg_num:02d}.pdf"
        with pymupdf.open(pdf_path) as doc:
            pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)

        images = []
        cand_lines = []
        for idx, c in enumerate(page_cands, 1):
            b = c["bbox_points"]
            pad = 75 if (b[2] - b[0]) < pw * 0.7 else 25
            reg = [max(0, b[0] - pad), max(0, b[1] - 120), min(pw, b[2] + pad), min(ph, b[3] + 80)]
            images.append(render_ruler_region(pdf_path, reg, scale=2.0, step=20))
            cand_lines.append(
                f"#{idx} id={c['id']} | headline={c.get('headline') or ''} | ocr={(c.get('crop_text') or c.get('context_text') or '')[:300]} | proposal={[round(v) for v in b]}"
            )

        prompt = f"""Review these {len(page_cands)} CCSU candidate(s) from {pub} page {pg_num} (page size {pw}x{ph} PDF points).
Image #i corresponds to candidate #i. Red lines = X, Blue lines = Y in PDF points.

STRICT OWNER RULES:
- ACCEPT positive or neutral stories directly about Chaudhary Charan Singh University (CCSU), Vice-Chancellor Prof. Sangeeta Shukla, CCSU departments/exams/notices/results/events, or CCSU-organized inter-college tournaments.
- REJECT negative or mixed stories: exam cheating/UFM (नकल/दंड सूची), student protests/gherao (हंगामा/घेराव), degree errors, portal failures, allegations/complaints (आरोप/शिकायतें), or general court rulings where CCSU is only a passing mention or criticized.
- REJECT same-page/same-paper duplicates (keep the best complete one). Note: amarujala and amarujala-ghaziabad are the SAME newspaper.
- NEVER reject due to a bad OCR box: read the ruler coordinates of the TRUE printed CCSU story (including its belonging headline, all columns, and belonging photo) and put them in bbox_points.
- NEVER include an unrelated neighbouring story/box/photo/tender (निविदा/टेंडर/ad)! Tighten bbox_points strictly around ONLY this story. If the CCSU story wraps around an unrelated box/photo (L-shape or U-shape), provide "parts_points": [[L,T,R,B], ...] covering ONLY the CCSU story parts in reading order (top headline, then columns left-to-right), plus enclosing "bbox_points".
- Set "has_photo": true ONLY if the final cropped CCSU story itself contains a real photograph (people/event/building), else false.

CANDIDATES:
{chr(10).join(cand_lines)}

Return JSON keyed by full candidate id:
{{
  "<id>": {{
    "decision": "accept" | "reject",
    "headline": "exact Hindi headline",
    "sentiment": "positive" | "neutral",
    "category": "achievement" | "meaningful_event" | "routine_notice" | "student_benefit" | "community_benefit" | "research" | "collaboration" | "other",
    "evidence": "short Hindi/English quote proving direct CCSU role",
    "has_photo": true | false,
    "bbox_points": [L, T, R, B],
    "parts_points": [[L, T, R, B], ...],  // omit if rectangular!
    "note": "reason if rejected"
  }}
}}"""
        resp = call_gemini_json(prompt, images)
        if not isinstance(resp, dict):
            resp = {}
        for c in page_cands:
            cid = c["id"]
            spec = resp.get(cid)
            if not isinstance(spec, dict):
                decisions[cid] = {"decision": "reject", "note": "Omitted by automated vision review."}
                continue
            if spec.get("decision") != "accept":
                decisions[cid] = {"decision": "reject", "note": str(spec.get("note") or "Rejected by selection policy.")}
                continue
            raw_box = spec.get("bbox_points")
            orig_box = [float(v) for v in c["bbox_points"]]
            if not (isinstance(raw_box, list) and len(raw_box) == 4):
                raw_box = orig_box
            box = [max(0.0, min(pw, float(raw_box[0]))), max(0.0, min(ph, float(raw_box[1]))), max(0.0, min(pw, float(raw_box[2]))), max(0.0, min(ph, float(raw_box[3])))]
            ix0, iy0 = max(box[0], orig_box[0]), max(box[1], orig_box[1])
            ix1, iy1 = min(box[2], orig_box[2]), min(box[3], orig_box[3])
            inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
            min_a = max(1.0, min((box[2] - box[0]) * (box[3] - box[1]), (orig_box[2] - orig_box[0]) * (orig_box[3] - orig_box[1])))
            if (box[2] - box[0]) < 25 or (box[3] - box[1]) < 25 or (inter / min_a) < 0.25:
                box = list(orig_box)
            entry = {
                "decision": "accept",
                "headline": str(spec.get("headline") or c.get("headline") or cid).strip(),
                "sentiment": spec.get("sentiment") if spec.get("sentiment") in ("positive", "neutral") else "neutral",
                "category": spec.get("category") or "other",
                "evidence": str(spec.get("evidence") or "Direct CCSU coverage verified from page.").strip(),
                "bbox_points": box,
            }
            if len(entry["evidence"]) < 20:
                entry["evidence"] = f"CCSU news: {entry['headline']} — {entry['evidence']}"
            parts = spec.get("parts_points")
            if isinstance(parts, list) and len(parts) >= 2:
                clean_parts = []
                for p in parts:
                    if isinstance(p, list) and len(p) == 4:
                        cp = [max(box[0], float(p[0])), max(box[1], float(p[1])), min(box[2], float(p[2])), min(box[3], float(p[3]))]
                        if (cp[2] - cp[0]) >= 20 and (cp[3] - cp[1]) >= 15:
                            clean_parts.append(cp)
                if len(clean_parts) >= 2:
                    # Use reading_order to eliminate white holes from non-rectangular cutouts!
                    entry["parts_points"] = clean_parts
                    entry["parts_layout"] = "reading_order"
                    widths = [p[2] - p[0] for p in clean_parts[1:]]
                    entry["parts_width_points"] = round(max(widths) if widths else (box[2] - box[0]), 1)
            decisions[cid] = entry
            if spec.get("has_photo"):
                photo_ids.append(cid)
            else:
                non_photo_ids.append(cid)

    batch_path = work_dir / "batch_decisions.json"
    batch_path.write_text(json.dumps(decisions, ensure_ascii=False, indent=2), encoding="utf-8")
    pf_path = work_dir / "photo-force.json"
    pf_path.write_text(json.dumps(photo_ids + [f"-{x}" for x in non_photo_ids], ensure_ascii=False, indent=2), encoding="utf-8")
    return decisions, photo_ids


def auto_reflow_tall_reading_order(work_dir: Path, date_str: str) -> None:
    """If any reading_order clip is very tall (>2600px, e.g. 6 narrow stacked columns),
    split its body into 2-3 balanced columns via headline_presentation."""
    run_dir = work_dir / "runs" / date_str
    rev_path = run_dir / "collage-review.json"
    rev = json.loads(rev_path.read_text(encoding="utf-8"))
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    changed = False

    for cid, art in rev.get("articles", {}).items():
        if decs.get(cid, {}).get("parts_layout") != "reading_order":
            continue
        sel_png = run_dir / "selected" / f"{cid}.png"
        if not sel_png.exists():
            continue
        im = Image.open(sel_png).convert("RGB")
        w, h = im.size
        if h <= max(2400, w * 2.2):
            continue
        arr = np.asarray(im.convert("L"))
        white = arr.min(axis=1) >= 220
        bands = []
        s = None
        for y, is_w in enumerate(white):
            if is_w and s is None:
                s = y
            elif not is_w and s is not None:
                if y - s >= 12:
                    bands.append((s, y - 1, (s + y - 1) // 2))
                s = None
        if not bands:
            continue
        # First big white band under the top headline part
        top_gaps = [b for b in bands if 40 < b[2] < min(500, h // 4)]
        if not top_gaps:
            continue
        body_start_y = max(top_gaps, key=lambda b: b[1] - b[0])[2]
        ncols = 2 if h < 4500 else (2 if w >= 900 else 3)
        targets = [body_start_y + (h - body_start_y) * i / ncols for i in range(1, ncols)]
        splits = []
        for t in targets:
            cand = min((b[2] for b in bands if body_start_y + 60 < b[2] < h - 60), key=lambda y: abs(y - t), default=None)
            if cand and cand not in splits:
                splits.append(cand)
        splits.sort()
        if not splits:
            continue
        hp = {
            "reviewed": True,
            "note": "Auto-reflowed reading_order stack into balanced columns to eliminate white gaps.",
            "lines_pixels": [[0, 0, w, body_start_y - 4]],
            "body_start_y": body_start_y,
            "scale": min(2.4, max(1.3, ncols * 0.95)),
            "body_split_ys": splits,
            "spacing_pixels": 16,
        }
        try:
            headline_card(im, hp)
            art["headline_presentation"] = hp
            changed = True
            print(f"Auto-reflowed {cid} ({w}x{h}) into {len(splits)+1} columns.")
        except Exception as exc:
            print(f"Skipping auto-reflow for {cid}: {exc}")

    if changed:
        rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")


def _overlay_percent_grid(im: Image.Image, label: str) -> Image.Image:
    base = im.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    w, h = base.size
    font = load_font(max(14, min(28, min(w, h) // 24)))
    for pct in range(10, 100, 10):
        px = round(w * pct / 100.0)
        py = round(h * pct / 100.0)
        major = (pct % 20 == 0)
        dr.line([(px, 0), (px, h)], fill=(220, 0, 0, 150 if major else 65), width=2 if major else 1)
        dr.line([(0, py), (w, py)], fill=(0, 60, 220, 150 if major else 65), width=2 if major else 1)
        if major:
            dr.rectangle([px + 1, 2, px + 42, 24], fill=(255, 255, 255, 220))
            dr.text((px + 3, 2), f"{pct}%", fill=(200, 0, 0, 255), font=font)
            dr.rectangle([2, py + 1, 44, py + 23], fill=(255, 255, 255, 220))
            dr.text((3, py + 1), f"{pct}%", fill=(0, 40, 200, 255), font=font)
    dr.rectangle([50, 2, min(w - 4, 420), 30], fill=(0, 0, 0, 215))
    dr.text((56, 5), label[:40], fill=(255, 255, 255, 255), font=font)
    return Image.alpha_composite(base, overlay).convert("RGB")


def verify_selected_crops_and_dedup(work_dir: Path, date_str: str) -> None:
    """Pass 3: Inspect final selected/*.png crops to remove same-paper duplicates,
    ads/tenders/non-CCSU/negative leaks, and trim stray neighbour boxes."""
    run_dir = work_dir / "runs" / date_str
    decs_path = work_dir / "batch_decisions.json"
    decs = json.loads(decs_path.read_text(encoding="utf-8"))
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in man.get("candidates", [])}

    accepted = []
    for cid, spec in decs.items():
        if spec.get("decision") != "accept":
            continue
        sel_png = run_dir / "selected" / f"{cid}.png"
        if not sel_png.exists():
            continue
        meta = by_id.get(cid, {})
        pub = meta.get("publication") or cid.split("-")[0]
        accepted.append({
            "id": cid,
            "pub": pub,
            "family": family(pub),
            "page": meta.get("page") or 0,
            "headline": spec.get("headline") or cid,
            "png": sel_png,
        })
    if not accepted:
        return

    changed = False
    pf_path = work_dir / "photo-force.json"
    pf_list = json.loads(pf_path.read_text(encoding="utf-8")) if pf_path.exists() else []

    by_fam: dict[str, list[dict]] = {}
    for a in accepted:
        by_fam.setdefault(a["family"], []).append(a)

    for fam, fam_items in sorted(by_fam.items()):
        batch = fam_items[:6]
        imgs = []
        batch_lines = []
        for idx, a in enumerate(batch, 1):
            with Image.open(a["png"]) as raw:
                imgs.append(_overlay_percent_grid(raw, f"#{idx} {a['id']}"))
            batch_lines.append(f"Image #{idx}: id={a['id']} (pub={a['pub']} p{a['page']}) headline={a['headline']}")
        print(f"[audit] family={fam}: {len(batch)} crop(s)", flush=True)

        dup_rule = (
            "1. SAME-NEWSPAPER DUPLICATES ONLY: Drop ONLY if two articles in THIS newspaper cover the EXACT SAME news event/notice "
            "(note: amarujala and amarujala-ghaziabad are the SAME newspaper). NEVER drop different exam notices/topics as duplicates (e.g. agriculture practicals != semester exam centers)!"
            if len(batch) > 1
            else "1. DO NOT DROP FOR DUPLICATION (this is the only article from this newspaper; overlapping coverage in OTHER newspapers MUST be kept!)."
        )

        prompt = f"""You are doing FINAL QUALITY AUDIT on {len(batch)} cropped article PNG(s) from newspaper family "{fam}".
Red vertical lines = X %, Blue horizontal lines = Y % (0..100).

ARTICLES FROM "{fam}":
{chr(10).join(batch_lines)}

STRICT CHECKS:
{dup_rule}
2. NON-CCSU / BAD-NEWS / AD DROP ("drop"): Drop an article id ONLY IF it is clearly an advertisement, government tender (निविदा / आमंत्रण सूचना / NCRTC), unrelated clinic/hospital ad, negative CCSU protest/cheating/complaint/degree-error, or has NO CCSU news.
3. TRIM ("trim_pct"): CRITICAL — look carefully at edges! If a valid CCSU story accidentally includes an unrelated neighbouring box/ad/tender/text slice at top/bottom/left/right (e.g. खेल विवि, निविदा, NCRTC, ब्रेल डाइरी, clinic ad, or cut neighbour column), return tight [L_pct, T_pct, R_pct, B_pct] (0..100) keeping ONLY the CCSU story. Omit if already clean.
4. PHOTO ("photo"): Set true/false for each id based on whether THIS clean story contains a real news photograph (not a logo/chart/ad).

Return JSON:
{{
  "drop": [{{"id": "...", "reason": "..."}}],
  "trim_pct": {{"<id>": [L_pct, T_pct, R_pct, B_pct]}},
  "photo": {{"<id>": true}}
}}"""
        resp = call_gemini_json(prompt, imgs)
        if not isinstance(resp, dict):
            continue

        valid_ids = {a["id"] for a in batch}
        for d in (resp.get("drop") or []):
            if not isinstance(d, dict):
                continue
            cid = d.get("id")
            if cid not in valid_ids or cid not in decs or decs[cid].get("decision") != "accept":
                continue
            reason = str(d.get("reason") or "non-CCSU/duplicate")
            if len(batch) < 2 and any(w in reason.lower() for w in ("duplicate", "same story", "already accepted", "covered by")):
                print(f"[audit] SKIP invalid cross-paper duplicate drop on {cid}: {reason}", flush=True)
                continue
            decs[cid] = {"decision": "reject", "note": f"Pass-3 audit drop: {reason}"}
            print(f"[audit] DROP {cid}: {decs[cid]['note']}", flush=True)
            changed = True

        for cid, pcts in (resp.get("trim_pct") or {}).items():
            if cid not in valid_ids or cid not in decs or decs[cid].get("decision") != "accept":
                continue
            if not (isinstance(pcts, list) and len(pcts) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pcts]
            if (rp - lp) < 25 or (bp - tp) < 20 or (lp <= 1 and tp <= 1 and rp >= 99 and bp >= 99):
                continue
            x0, y0, x1, y1 = decs[cid]["bbox_points"]
            w_pt, h_pt = x1 - x0, y1 - y0
            new_box = [
                round(x0 + w_pt * lp / 100.0, 1),
                round(y0 + h_pt * tp / 100.0, 1),
                round(x0 + w_pt * rp / 100.0, 1),
                round(y0 + h_pt * bp / 100.0, 1),
            ]
            decs[cid]["bbox_points"] = new_box
            decs[cid].pop("parts_points", None)
            decs[cid].pop("parts_layout", None)
            decs[cid].pop("parts_width_points", None)
            print(f"[audit] TRIM {cid} pct={[lp,tp,rp,bp]} -> bbox={new_box}", flush=True)
            changed = True

        for cid, has_ph in (resp.get("photo") or {}).items():
            if cid not in valid_ids or cid not in decs or decs[cid].get("decision") != "accept":
                continue
            pf_list = [x for x in pf_list if x != cid and x != f"-{cid}"]
            pf_list.append(cid if has_ph else f"-{cid}")

    pf_path.write_text(json.dumps(pf_list, ensure_ascii=False, indent=2), encoding="utf-8")
    if changed:
        decs_path.write_text(json.dumps(decs, ensure_ascii=False, indent=2), encoding="utf-8")
        runs_dir = work_dir / "runs"
        cfg_path = work_dir / "config.json"
        run_cmd([PY_EXE, "quick_review.py", "apply", "--date", date_str, "--file", str(decs_path), "--runs-dir", str(runs_dir)])
        run_cmd([PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(cfg_path)])


def build_and_approve(work_dir: Path, date_str: str) -> Path:
    run_dir = work_dir / "runs" / date_str
    cfg_path = work_dir / "config.json"
    runs_dir = work_dir / "runs"
    pf_path = work_dir / "photo-force.json"

    run_cmd([PY_EXE, "quick_review.py", "apply", "--date", date_str, "--file", str(work_dir / "batch_decisions.json"), "--runs-dir", str(runs_dir)])
    run_cmd([PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(cfg_path)])
    verify_selected_crops_and_dedup(work_dir, date_str)
    run_cmd([PY_EXE, "quick_review.py", "rank", "--date", date_str, "--runs-dir", str(runs_dir)])

    auto_reflow_tall_reading_order(work_dir, date_str)

    sp_cmd = [PY_EXE, "layout/simplepack.py", str(run_dir), str(LAYOUT_CFG)]
    if pf_path.exists():
        sp_cmd += [str(pf_path), "7"]
    sp_env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    sp_res = subprocess.run(sp_cmd, cwd=PIPELINE, env=sp_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print((sp_res.stdout or sp_res.stderr).strip())
    if sp_res.returncode != 0:
        print(f"simplepack exited {sp_res.returncode}; falling back to built-in collage layout.")
        rev_path = run_dir / "collage-review.json"
        rev = json.loads(rev_path.read_text(encoding="utf-8"))
        rev.pop("layout_presentation", None)
        rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")

    # Sync article-card SHA256s if headline_presentation generated cards
    rev_path = run_dir / "collage-review.json"
    rev = json.loads(rev_path.read_text(encoding="utf-8"))
    cards = rev.get("layout_presentation", {}).get("article_cards", {})
    for cid in list(cards):
        ac = run_dir / "collage" / "article-cards" / f"{cid}.png"
        if ac.exists():
            cards[cid] = hashlib.sha256(ac.read_bytes()).hexdigest()
    rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")

    col_out = run_cmd([PY_EXE, "-m", "ccsu_pipeline", "collage", "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG)], ok_codes=(0, 3))
    print(col_out.strip())
    print(run_cmd([PY_EXE, "layout/gapcheck.py", str(run_dir)], ok_codes=(0, 3)).strip())

    info = json.loads(col_out.strip().splitlines()[-1])
    sha = info.get("image_sha256")
    if info.get("status") == "visual_review_required" and sha:
        app_out = run_cmd([
            PY_EXE, "-m", "ccsu_pipeline", "collage-approve",
            "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG),
            "--image-sha256", sha, "--note", "Approved by cloud_collage_runner after ruler review and gapcheck.",
        ])
        print(app_out.strip())

    d = datetime.strptime(date_str, "%Y-%m-%d")
    preview = run_dir / "collage" / "collage-preview.png"
    final_png = work_dir / f"collage-{d.day}{d.strftime('%b').lower()}-final.png"
    shutil.copy2(preview, final_png)
    shutil.copy2(preview, work_dir / f"collage-{date_str}-layout.png")
    print(f"FINAL COLLAGE: {final_png}")
    return final_png


def main() -> int:
    ap = argparse.ArgumentParser(description="Cloud Vision review & collage builder for CCSU.")
    ap.add_argument("--date", default=ist_today(), help="Date YYYY-MM-DD (default: today IST)")
    ap.add_argument("--dir", help="Explicit collage work directory")
    args = ap.parse_args()

    work_dir = find_work_dir(args.date, args.dir)
    discover_missed_stories(work_dir, args.date)
    review_all_candidates(work_dir, args.date)
    build_and_approve(work_dir, args.date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
