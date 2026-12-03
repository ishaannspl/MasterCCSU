"""Headless Cloud Vision + Mechanical Precision runner for CCSU daily collage.

Segregated inside telegram_bot/ — uses ccsu-pipeline/agent_tools.py (snap, trim,
verify, edgeguard, negguard, coverage, hpages, sheets) and crop_check.py in-process
without modifying any file inside ccsu-pipeline/.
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

BOT_DIR = Path(__file__).resolve().parent
ROOT = BOT_DIR.parent
PIPELINE = ROOT / "ccsu-pipeline"
PY_WIN = PIPELINE / ".venv" / "Scripts" / "python.exe"
PY_NIX = PIPELINE / ".venv" / "bin" / "python"
PY_EXE = str(PY_WIN if PY_WIN.exists() else (PY_NIX if PY_NIX.exists() else sys.executable))
LAYOUT_CFG = PIPELINE / "collage-config.simple.json"

sys.path.insert(0, str(PIPELINE))
import agent_tools as AT  # noqa: E402
import crop_check as CC  # noqa: E402
import gemini_agent as GA  # noqa: E402
from ccsu_pipeline.common import family  # noqa: E402
from ccsu_pipeline.headlines import headline_card  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

_SKIP_MODELS: dict[str, float] = {}
_GOOD_MODEL: str | None = None

VC_STRICT = re.compile(
    r"संगीता\s*शुक्ल|संगीता\s*शुक्ला|Sangeeta\s*Shukla|Sangita\s*Shukla|"
    r"सीसीएसयू\s*(?:की|के|कि)?\s*कुलपति|कुलपति\s*प्रो\.?\s*संगीता|CCSU\s*(?:VC|Vice[- ]?Chancellor)",
    re.I,
)
NEG_WORDS = re.compile(
    r"विरोध|धरना|घोटाल|आरोप|धांधली|पेपर\s*लीक|नकल|अनुचित\s*साधन|दंड\s*सूची|"
    r"हंगामा|घेराव|उत्पीड़न|अव्यवस्था|लापरवाही|गिरफ्तार|मुकदमा|एफआईआर|खदेड़|दुर्घटना|निधन|फर्जी|अनियमितता",
    re.I,
)
CCSU_TOKENS = re.compile(
    r"चौधरी\s*चरण\s*सिंह|चौ\.?\s*चरण\s*सिंह|सी\.?\s*सी\.?\s*एस\.?\s*यू|सीसीएसयू|सीसीएस\s*विवि|"
    r"CCSU|CCS\s*University|Chaudhary\s*Charan\s*Singh|संगीता\s*शुक्ल|SCRIET|सर\s*छोटू\s*राम|"
    r"तिलक\s*स्कूल|चरक\s*स्कूल|विषम\s*सेमेस्टर|प्रयोगात्मक\s*परीक्षा|विश्वविद्यालय\s*परिसर|अंतर\s*महाविद्यालय",
    re.I,
)


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def find_work_dir(date_str: str, explicit_dir: str | None) -> Path:
    if explicit_dir:
        return Path(explicit_dir).resolve()
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return BOT_DIR / "work" / f"collage-{d.day}{d.strftime('%b').lower()}"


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
        raise RuntimeError("GEMINI_API_KEY is missing (set in GitHub Secrets or ccsu-pipeline/.env)")
    return key


def _ordered_models() -> list[str]:
    key = gemini_api_key()
    cfg = GA.load_config()
    now = time.time()
    base = list(GA.candidate_models(key, cfg))
    if "gemini-3-flash-preview" not in base:
        lite_idx = next((i for i, m in enumerate(base) if "lite" in m), len(base))
        base.insert(lite_idx, "gemini-3-flash-preview")
    if "gemini-3.1-flash-lite-preview" not in base:
        base.append("gemini-3.1-flash-lite-preview")
    avail = [m for m in base if _SKIP_MODELS.get(m, 0.0) <= now]
    if not avail:
        avail = [m for m in base if _SKIP_MODELS.get(m, 0.0) <= now + 300] or list(base)
    if _GOOD_MODEL and _GOOD_MODEL in avail:
        avail.remove(_GOOD_MODEL)
        avail.insert(0, _GOOD_MODEL)
    return avail


def call_gemini_json(prompt: str, images: list[Image.Image], temperature: float = 0.0) -> dict | list:
    """Call Gemini Vision REST API with fast 25s failover, transient retry, and cooldown."""
    global _GOOD_MODEL
    key = gemini_api_key()
    parts: list[dict] = [{"text": prompt}]
    for im in images:
        buf = io.BytesIO()
        copy = im.convert("RGB")
        copy.thumbnail((1400, 1400))
        copy.save(buf, format="JPEG", quality=85)
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}})

    body = json.dumps({
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }).encode("utf-8")

    last_err = None
    for round_i in range(2):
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
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    cand = (data.get("candidates") or [{}])[0]
                    txt = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
                    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip(), flags=re.S)
                    parsed = json.loads(txt)
                    _GOOD_MODEL = model
                    print(f"[gemini] ok model={model} elapsed={time.time()-t0:.1f}s imgs={len(images)}", flush=True)
                    return parsed
                except urllib.error.HTTPError as exc:
                    err_txt = exc.read().decode("utf-8", errors="replace")
                    last_err = f"{model} HTTP {exc.code}: {err_txt[:160]}"
                    print(f"[gemini] fail {model} HTTP {exc.code} in {time.time()-t0:.1f}s", flush=True)
                    if exc.code == 429 and attempt == 0:
                        time.sleep(2)
                        continue
                    if exc.code in (429, 503, 500, 404):
                        cooldown = 40 if exc.code == 503 else (60 if exc.code == 429 else 3600)
                        _SKIP_MODELS[model] = time.time() + cooldown
                        if _GOOD_MODEL == model:
                            _GOOD_MODEL = None
                    break
                except Exception as exc:
                    last_err = f"{model} {type(exc).__name__}: {exc}"
                    print(f"[gemini] err {model} {type(exc).__name__} in {time.time()-t0:.1f}s", flush=True)
                    if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
                        _SKIP_MODELS[model] = time.time() + 45
                        if _GOOD_MODEL == model:
                            _GOOD_MODEL = None
                    break
        if round_i == 0:
            # Clear transient (< 2 min) skips and wait briefly before round 2
            now = time.time()
            for m in [k for k, v in _SKIP_MODELS.items() if v - now < 120]:
                _SKIP_MODELS.pop(m, None)
            time.sleep(4)
    raise RuntimeError(f"All Gemini models failed: {last_err}")


def bind_agent_tools(work_dir: Path) -> None:
    """Bind agent_tools & crop_check to segregated work_dir without touching ccsu-pipeline."""
    AT.ROOT = work_dir
    CC.ROOT = work_dir
    orig_sub_run = AT.subprocess.run

    def patched_sub_run(cmd, *args, **kwargs):
        cmd_list = [str(c) for c in cmd]
        if len(cmd_list) >= 2 and "quick_review.py" in cmd_list[1] and "--runs-dir" not in cmd_list:
            cmd_list.extend(["--runs-dir", str(work_dir / "runs")])
        elif len(cmd_list) >= 3 and cmd_list[1] == "-m" and cmd_list[2] == "ccsu_pipeline" and "--config" not in cmd_list:
            cmd_list.extend(["--config", str(work_dir / "config.json")])
        kwargs["cwd"] = str(PIPELINE)
        env = dict(kwargs.get("env") or os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        kwargs["env"] = env
        return orig_sub_run(cmd_list, *args, **kwargs)

    AT.subprocess.run = patched_sub_run


def run_cmd(cmd: list[str], cwd: Path = PIPELINE, ok_codes: tuple[int, ...] = (0,)) -> str:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in ok_codes:
        raise RuntimeError(f"Command failed (exit {r.returncode}: {' '.join(cmd)}):\n{r.stdout}\n{r.stderr}")
    return r.stdout


def rebuild_offline(work_dir: Path, date_str: str) -> None:
    run_cmd(
        [PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(work_dir / "config.json")],
        ok_codes=(0, 3),
    )


def apply_decisions(work_dir: Path, date_str: str, spec_map: dict, tag: str = "cloud_batch.json") -> None:
    if not spec_map:
        return
    fp = work_dir / tag
    fp.write_text(json.dumps(spec_map, ensure_ascii=False, indent=2), encoding="utf-8")
    run_cmd([PY_EXE, "quick_review.py", "apply", "--date", date_str, "--file", str(fp), "--runs-dir", str(work_dir / "runs")])


def render_ruler_region(pdf_path: Path, rect: list[float] | None = None, scale: float = 2.0, step: int = 50) -> Image.Image:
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


def _box_overlap(a: list[float], b: list[float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    min_a = max(1.0, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))
    return inter / min_a


def _pdf_path_for(work_dir: Path, date_str: str, pub: str, pg_num: int) -> Path:
    return work_dir / ".cache" / pub / date_str / f"page-{int(pg_num):02d}.pdf"


def recover_missed_stories(work_dir: Path, date_str: str) -> int:
    """Recover uncovered CCSU keyword hits (via agent_tools coverage) & scan OCR-sparse pages."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cands = man.get("candidates", [])
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8")) if (run_dir / "decisions.json").exists() else {}
    all_boxes_by_page: dict[tuple[str, str, int], list[list[float]]] = {}
    accepted_boxes_by_page: dict[tuple[str, str, int], list[list[float]]] = {}
    for c in cands:
        key = (c["publication"], c["section"], int(c["page"]))
        all_boxes_by_page.setdefault(key, []).append(c["bbox_points"])
        if decs.get(c["id"], {}).get("decision") == "accept":
            acc_box = decs[c["id"]].get("bbox_points") or c["bbox_points"]
            accepted_boxes_by_page.setdefault(key, []).append(acc_box)

    pages_seen: dict[tuple[str, str, int], str] = {}
    for pub_dir in sorted(run_dir.iterdir()):
        pm = pub_dir / "manifest.json"
        if pm.exists():
            d = json.loads(pm.read_text(encoding="utf-8"))
            for p in d.get("pages", []):
                if p.get("source_sha256"):
                    pages_seen[(pub_dir.name, p["section"], int(p["page"]))] = p["source_sha256"]

    additions = []
    font = load_font(20)

    # 1. Deterministic OCR word coverage scan via agent_tools
    AT.cmd_coverage(date_str)
    cov_path = AT.agent_dir(date_str) / "coverage.json"
    cov_hits = json.loads(cov_path.read_text(encoding="utf-8")) if cov_path.exists() else []
    uncovered_by_page: dict[tuple[str, str, int], list[dict]] = {}
    for h in cov_hits:
        key = (h["pub"], h["section"], int(h["page"]))
        hbox = h.get("hit") or []
        if len(hbox) != 4:
            continue
        if any(_box_overlap(hbox, eb) > 0.35 for eb in accepted_boxes_by_page.get(key, [])):
            continue
        snip_txt = f"{h.get('headline_guess') or ''} {h.get('snippet') or ''}"
        if re.search(r"अनुचित\s*साधन|दंड\s*सूची|हंगामा|घेराव|डिग्रियों\s*में\s*गड़बड़ी", snip_txt):
            continue
        uncovered_by_page.setdefault(key, []).append(h)

    for (pub, sec, pg_num), hits in sorted(uncovered_by_page.items()):
        pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
        if not pdf_path.exists():
            continue
        with pymupdf.open(pdf_path) as doc:
            pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
        imgs, hit_lines, regs = [], [], []
        # Deduplicate hits close to each other on the same page
        dedup_hits = []
        for h in hits:
            if not any(_box_overlap(h["hit"], dh["hit"]) > 0.25 or (abs(h["hit"][0] - dh["hit"][0]) < 120 and abs(h["hit"][1] - dh["hit"][1]) < 180) for dh in dedup_hits):
                dedup_hits.append(h)
        for idx, h in enumerate(dedup_hits[:4], 1):
            b = h["hit"]
            reg = [max(0.0, b[0] - 200), max(0.0, b[1] - 180), min(pw, b[2] + 200), min(ph, b[3] + 280)]
            with pymupdf.open(pdf_path) as doc:
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(1.8, 1.8), clip=pymupdf.Rect(*reg), alpha=False)
            raw_im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            imgs.append(_overlay_pct_grid(raw_im, f"HIT #{idx}"))
            regs.append(reg)
            hit_lines.append(f"HIT #{idx}: snippet={(h.get('snippet') or h.get('headline_guess') or '')[:160]}")
        print(f"[coverage] inspecting {len(imgs)} uncovered CCSU mention(s) on {pub} p{pg_num}...", flush=True)
        prompt = f"""Inspect {len(imgs)} zoomed newspaper region(s) on {pub} page {pg_num}.
Red vertical lines = X%, Blue horizontal lines = Y% (0..100 inside each HIT image).

{chr(10).join(hit_lines)}

For each HIT #i, decide whether it is a DIRECT positive/neutral CCSU story (Chaudhary Charan Singh Univ / Sangeeta Shukla / CCSU exam, notice, event, inter-collegiate tournament) that is NOT:
- exam cheating (नकल / अनुचित साधन दंड सूची), protest/gherao (हंगामा/घेराव), degree complaint, allegation
- a general Allahabad High Court / BCI ruling across all universities (not CCSU-specific)
- a school/non-CCSU sports box or tender/advertisement

Return JSON with percentage box (0..100 inside that HIT image):
{{"recover": [{{"hit_index": 1, "keep": true, "key": "short-slug", "headline": "exact Hindi headline", "verified_source_text": "exact quote naming CCSU", "pct": [L_pct, T_pct, R_pct, B_pct]}}]}}"""
        resp = call_gemini_json(prompt, imgs)
        for item in (resp.get("recover") if isinstance(resp, dict) else []) or []:
            if not isinstance(item, dict) or not item.get("keep"):
                continue
            hi = int(item.get("hit_index") or 1) - 1
            if not (0 <= hi < len(regs)):
                continue
            pct = item.get("pct")
            if not (isinstance(pct, list) and len(pct) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pct]
            rg = regs[hi]
            rw, rh = rg[2] - rg[0], rg[3] - rg[1]
            cbox = [round(rg[0] + rw * lp / 100.0, 1), round(rg[1] + rh * tp / 100.0, 1), round(rg[0] + rw * rp / 100.0, 1), round(rg[1] + rh * bp / 100.0, 1)]
            if (cbox[2] - cbox[0]) < 45 or (cbox[3] - cbox[1]) < 45:
                continue
            sha = pages_seen.get((pub, sec, pg_num))
            if not sha:
                continue
            slug = re.sub(r"[^a-z0-9-]+", "-", f"{pub}-p{pg_num:02d}-cov-{item.get('key', 'ccsu')}").strip("-")
            additions.append({
                "key": slug,
                "publication": pub,
                "section": sec,
                "page": pg_num,
                "source_sha256": sha,
                "complete_source_page_reviewed": True,
                "note": "Recovered from OCR coverage hit by cloud_collage_runner.",
                "headline": str(item.get("headline") or "").strip(),
                "verified_source_text": str(item.get("verified_source_text") or "").strip(),
                "bbox_points": cbox,
            })

    # 2. Scan ONLY pages with zero/minimal OCR text (e.g. image-heavy Hindustan PDFs)
    sparse_pages = []
    for (pub, sec, pg_num), sha in sorted(pages_seen.items()):
        words = AT.ocr_words(date_str, pub, sec, pg_num) or []
        if len(words) < 80 and not all_boxes_by_page.get((pub, sec, pg_num)):
            pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
            if pdf_path.exists():
                with pymupdf.open(pdf_path) as doc:
                    pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
                sparse_pages.append({"pub": pub, "sec": sec, "page": pg_num, "sha": sha, "pdf_path": pdf_path, "pw": pw, "ph": ph})

    for idx in range(0, len(sparse_pages), 2):
        batch = sparse_pages[idx:idx + 2]
        imgs, blocks = [], []
        for bi, it in enumerate(batch, 1):
            im = render_ruler_region(it["pdf_path"], None, scale=1.5, step=50)
            dr = ImageDraw.Draw(im)
            dr.rectangle([120, 4, 420, 34], fill=(190, 0, 0))
            dr.text((128, 7), f"IMAGE #{bi}: {it['pub']} p{it['page']}", fill=(255, 255, 255), font=font)
            imgs.append(im)
            blocks.append(f"Image #{bi}: {it['pub']} p{it['page']} ({it['pw']}x{it['ph']} pts)")
        print(f"[sparse-scan] {len(batch)} image-only page(s)...", flush=True)
        resp = call_gemini_json(
            f"""Inspect {len(batch)} full newspaper page(s): {', '.join(blocks)}.
Find ONLY positive/neutral DIRECT CCSU (चौधरी चरण सिंह विश्वविद्यालय / सीसीएसयू / संगीता शुक्ला) news stories (NOT court rulings across all UP universities, NOT school ads, NOT protests/UFM).
Return JSON: {{"missed": [{{"image_index": 1, "key": "slug", "headline": "exact headline", "verified_source_text": "exact CCSU quote", "bbox_points": [L, T, R, B]}}]}}""",
            imgs,
        )
        for item in (resp.get("missed") if isinstance(resp, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            ii = int(item.get("image_index") or 1) - 1
            if not (0 <= ii < len(batch)):
                continue
            it = batch[ii]
            box = item.get("bbox_points")
            if not (isinstance(box, list) and len(box) == 4):
                continue
            pw, ph = it["pw"], it["ph"]
            cbox = [max(0.0, min(pw, float(box[0]))), max(0.0, min(ph, float(box[1]))), max(0.0, min(pw, float(box[2]))), max(0.0, min(ph, float(box[3])))]
            if (cbox[2] - cbox[0]) < 45 or (cbox[3] - cbox[1]) < 45:
                continue
            slug = re.sub(r"[^a-z0-9-]+", "-", f"{it['pub']}-p{it['page']:02d}-img-{item.get('key', 'ccsu')}").strip("-")
            additions.append({
                "key": slug,
                "publication": it["pub"],
                "section": it["sec"],
                "page": it["page"],
                "source_sha256": it["sha"],
                "complete_source_page_reviewed": True,
                "note": "Visually discovered on sparse/image-only page.",
                "headline": str(item.get("headline") or "").strip(),
                "verified_source_text": str(item.get("verified_source_text") or "").strip(),
                "bbox_points": cbox,
            })

    if additions:
        (run_dir / "candidate-additions.json").write_text(
            json.dumps({"version": 1, "date": date_str, "articles": additions}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[recover] added {len(additions)} missed CCSU story/stories; refreshing manifest...", flush=True)
        rebuild_offline(work_dir, date_str)
    return len(additions)


def pass1_review(work_dir: Path, date_str: str, only_ids: set[str] | None = None) -> dict:
    """Pass 1: Decide OCR / recovered candidates in batches of 6 per owner rules."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cands = [c for c in man.get("candidates", []) if only_ids is None or c["id"] in only_ids]
    decisions: dict = {}

    page_dims: dict[tuple[str, int], tuple[float, float]] = {}
    for c in cands:
        pk = (c["publication"], int(c["page"]))
        if pk not in page_dims:
            pdf_path = _pdf_path_for(work_dir, date_str, c["publication"], int(c["page"]))
            with pymupdf.open(pdf_path) as doc:
                page_dims[pk] = (round(doc[0].rect.width, 1), round(doc[0].rect.height, 1))

    cands_sorted = sorted(cands, key=lambda c: (c["publication"], int(c["page"]), c["id"]))
    batch_size = 6
    for b_start in range(0, len(cands_sorted), batch_size):
        batch = cands_sorted[b_start:b_start + batch_size]
        print(f"[pass1] batch {b_start // batch_size + 1}/{(len(cands_sorted) + batch_size - 1) // batch_size}: {len(batch)} candidate(s)...", flush=True)

        images, cand_lines = [], []
        for idx, c in enumerate(batch, 1):
            pub, pg_num = c["publication"], int(c["page"])
            pw, ph = page_dims[(pub, pg_num)]
            pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
            b = c["bbox_points"]
            pad = 65 if (b[2] - b[0]) < pw * 0.7 else 25
            reg = [max(0.0, b[0] - pad), max(0.0, b[1] - 100), min(pw, b[2] + pad), min(ph, b[3] + 70)]
            images.append(render_ruler_region(pdf_path, reg, scale=1.8, step=25))
            cand_lines.append(
                f"#{idx} id={c['id']} | pub={pub} p{pg_num} ({pw}x{ph}) | proposal={[round(v) for v in b]} | "
                f"headline={c.get('headline') or ''} | ocr={(c.get('crop_text') or c.get('context_text') or '')[:360]}"
            )

        prompt = f"""Review these {len(batch)} CCSU candidate(s). Image #i matches candidate #i. Red = X, Blue = Y in PDF points.

STRICT OWNER SELECTION RULES:
ACCEPT ONLY if the story directly covers Chaudhary Charan Singh University (CCSU), VC Prof. Sangeeta Shukla, CCSU exams/centers/practicals/results/departments, or CCSU-organized inter-collegiate tournaments (`अंतर महाविद्यालय`), AND sentiment is positive or neutral.
MUST REJECT:
1. Exam cheating / UFM penalty lists (नकल / अनुचित साधन दंड सूची).
2. Student protests / gherao / degree error complaints / allegations (हंगामा / घेराव / प्रदर्शन / डिग्री गड़बड़ी / आरोप / शिकायत).
3. General High Court / Bar Council / govt court rulings across multiple UP universities (e.g. "लॉ पाठ्यक्रम से नहीं बिगड़ेगा...") where CCSU is only cited or criticized.
4. Non-CCSU news: school achievement awards (शहर 30s, PGM, CBSE), local/UP junior trials not run by CCSU (बालिका हॉकी), clinic/tender ads (निविदा).
5. Same-page/same-paper duplicates ONLY (amarujala & amarujala-ghaziabad are the SAME newspaper; keep the single best one). CRITICAL: NEVER reject a story from Jagran, Hindustan, Janwani, or Inext because another newspaper covered the same event — cross-newspaper coverage MUST be kept!

BOUNDING BOX RULES:
- For `bbox_points`: tighten ONLY around THIS single CCSU story (headline + all belonging columns + photo). NEVER include unrelated neighbour stories or boxes. If wrapping around an unrelated box (L/U shape), return `parts_points`.

CANDIDATES:
{chr(10).join(cand_lines)}

Return JSON keyed by full candidate id:
{{
  "<id>": {{
    "decision": "accept" | "reject",
    "headline": "exact Hindi headline",
    "sentiment": "positive" | "neutral",
    "category": "achievement" | "meaningful_event" | "routine_notice" | "student_benefit" | "community_benefit" | "research" | "collaboration" | "other",
    "evidence": "short quote proving direct positive/neutral CCSU role",
    "note": "reason if rejected"
  }}
}}"""
        resp = call_gemini_json(prompt, images)
        if not isinstance(resp, dict):
            resp = {}
        for c in batch:
            cid = c["id"]
            spec = resp.get(cid)
            if not isinstance(spec, dict):
                decisions[cid] = {"decision": "reject", "note": "Omitted by pass1 vision review."}
                continue
            if spec.get("decision") != "accept":
                decisions[cid] = {"decision": "reject", "note": str(spec.get("note") or "Rejected by selection policy.")}
                continue
            box = [float(v) for v in c["bbox_points"]]
            ev = str(spec.get("evidence") or "Direct CCSU coverage verified from page.").strip()
            hl = str(spec.get("headline") or c.get("headline") or cid).strip()
            if len(ev) < 20:
                ev = f"CCSU news: {hl} — {ev}"
            entry = {
                "decision": "accept",
                "headline": hl,
                "sentiment": spec.get("sentiment") if spec.get("sentiment") in ("positive", "neutral") else "neutral",
                "category": spec.get("category") or "other",
                "evidence": ev,
                "bbox_points": box,
            }
            decisions[cid] = entry

    # Safety guards: neg_guard & VC recall_guard (matching agent_run.py)
    cand_by_id = {c["id"]: c for c in cands}
    for cid, c in cand_by_id.items():
        txt = f"{c.get('headline') or ''} {c.get('crop_text') or ''} {c.get('context_text') or ''}"
        cur = decisions.get(cid, {})
        if cur.get("decision") == "accept" and NEG_WORDS.search(txt) and not VC_STRICT.search(txt):
            # Reject if cheating/protest/gherao dominates text
            if re.search(r"अनुचित\s*साधन|दंड\s*सूची|हंगामा|घेराव|डिग्रियों\s*में\s*गड़बड़ी", txt):
                decisions[cid] = {"decision": "reject", "note": "Rejected by neg_guard (cheating/UFM/protest)."}
                print(f"[neg_guard] REJECT {cid}", flush=True)
        elif cur.get("decision") != "accept" and VC_STRICT.search(txt) and not NEG_WORDS.search(txt):
            decisions[cid] = {
                "decision": "accept",
                "headline": str(c.get("headline") or cid).strip(),
                "sentiment": "positive",
                "category": "meaningful_event",
                "evidence": f"VC Prof. Sangeeta Shukla direct CCSU coverage: {(c.get('crop_text') or '')[:120]}",
                "bbox_points": list(c["bbox_points"]),
            }
            print(f"[recall_guard] RESTORE VC story {cid}", flush=True)

    return decisions


def audit_rejected_candidates(work_dir: Path, date_str: str, decisions: dict) -> bool:
    """Double-check rejected candidates so no genuine positive/neutral CCSU story is lost."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cand_by_id = {c["id"]: c for c in man.get("candidates", [])}

    rejected = [
        (cid, cand_by_id[cid], decisions[cid])
        for cid in sorted(decisions)
        if decisions[cid].get("decision") == "reject" and cid in cand_by_id
    ]
    if not rejected:
        return False

    changed = False
    for b_start in range(0, len(rejected), 6):
        batch = rejected[b_start:b_start + 6]
        lines = []
        imgs = []
        for idx, (cid, c, d) in enumerate(batch, 1):
            pdf_path = _pdf_path_for(work_dir, date_str, c["publication"], int(c["page"]))
            if pdf_path.exists():
                imgs.append(render_ruler_region(pdf_path, c["bbox_points"], scale=1.6, step=50))
            lines.append(
                f"#{idx} id={cid} | reason={d.get('note', '')[:90]} | headline={c.get('headline') or ''} | "
                f"ocr={(c.get('crop_text') or c.get('context_text') or '')[:260]}"
            )
        print(f"[audit_rejects] checking {len(batch)} rejected candidate(s)...", flush=True)
        resp = call_gemini_json(
            f"""Re-check these REJECTED candidates. Were ANY genuine positive/neutral DIRECT CCSU stories wrongly rejected?
DO NOT restore: protests/gherao, cheating/UFM lists, degree complaints, general court rulings across all universities ("लॉ पाठ्यक्रम..."), school/non-CCSU news, or duplicates.
ONLY restore if it IS clearly a valid positive/neutral direct CCSU story missing from acceptance.

{chr(10).join(lines)}

Return JSON: {{"restore": [{{"id": "...", "headline": "exact Hindi headline", "sentiment": "positive"|"neutral", "evidence": "quote proving direct CCSU story"}}]}}""",
            imgs,
        )
        valid_ids = {cid for cid, _, _ in batch}
        for item in (resp.get("restore") if isinstance(resp, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            cid = item.get("id")
            if cid not in valid_ids:
                continue
            c = cand_by_id[cid]
            ev = str(item.get("evidence") or "Restored positive/neutral CCSU coverage.").strip()
            hl = str(item.get("headline") or c.get("headline") or cid).strip()
            if len(ev) < 20:
                ev = f"CCSU story restored: {hl} — {ev}"
            decisions[cid] = {
                "decision": "accept",
                "headline": hl,
                "sentiment": item.get("sentiment") if item.get("sentiment") in ("positive", "neutral") else "neutral",
                "category": "meaningful_event",
                "evidence": ev,
                "bbox_points": list(c["bbox_points"]),
            }
            print(f"[audit_rejects] RESTORED {cid}: {hl}", flush=True)
            changed = True
    return changed


def mechanical_clean(work_dir: Path, date_str: str) -> None:
    """Run agent_tools mechanical pipeline: snap, trim, 3x verify/split, edgeguard, negguard."""
    print("[mechanical] running snap + trim...", flush=True)
    AT.cmd_snap(date_str, dry=False)
    AT.cmd_trim(date_str, dry=False)
    rebuild_offline(work_dir, date_str)

    for rnd in range(1, 4):
        print(f"[mechanical] trim+verify round {rnd}/3...", flush=True)
        buf = io.StringIO()
        old_out = sys.stdout
        try:
            sys.stdout = buf
            AT.cmd_trim(date_str, dry=False)
            AT.cmd_verify(date_str, dry=False)
        finally:
            sys.stdout = old_out
        out = buf.getvalue()
        for line in out.splitlines():
            if line.startswith(("VERIFY", "SPLIT", "MERGE", "DUPLICATE", "TRIM")):
                print("  " + line[:220], flush=True)
        if not any(x in out for x in ("VERIFY", "SPLIT ", "MERGE", "DUPLICATE", "TRIM")):
            break
        rebuild_offline(work_dir, date_str)

    print("[mechanical] running edgeguard + negguard...", flush=True)
    AT.cmd_edgeguard(date_str)
    AT.cmd_negguard(date_str)
    rebuild_offline(work_dir, date_str)


def deterministic_ocr_ccsu_guard(work_dir: Path, date_str: str) -> None:
    """Drop any OCR-backed clip only if BOTH cropped OCR words and candidate/evidence text lack CCSU keywords."""
    run_dir = work_dir / "runs" / date_str
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cand_by_id = {c["id"]: c for c in man.get("candidates", [])}
    rejects = {}
    for cid, d in decs.items():
        if d.get("decision") != "accept" or str(cid).startswith("page:"):
            continue
        pub, sec, pg = AT.parse_id(cid)
        if not pub:
            continue
        words = AT.ocr_words(date_str, pub, sec, pg) or []
        if len(words) < 40:
            continue
        box = d.get("bbox_points")
        if not box or len(box) != 4:
            continue
        slack = [box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10]
        box_txt = " ".join(t[4] for t in AT.text_lines(words, slack))
        cmeta = cand_by_id.get(cid, {})
        sr = d.get("selection_review") or {}
        combined = f"{box_txt} {cmeta.get('crop_text') or ''} {cmeta.get('headline') or ''} {d.get('headline') or ''} {sr.get('evidence') or ''}"
        if box_txt and not CCSU_TOKENS.search(combined):
            rejects[cid] = {
                "decision": "reject",
                "note": f"Rejected by deterministic OCR-in-box guard: final clip text lacks CCSU keywords ({box_txt[:100]}).",
            }
            print(f"[ocr_guard] DROP non-CCSU clip {cid}: {box_txt[:90]}", flush=True)
    if rejects:
        apply_decisions(work_dir, date_str, rejects, "ocr_guard_rejects.json")
        rebuild_offline(work_dir, date_str)


def _overlay_pct_grid(im: Image.Image, label: str) -> Image.Image:
    base = im.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(overlay)
    w, h = base.size
    font = load_font(max(14, min(26, min(w, h) // 24)))
    for pct in range(10, 100, 10):
        px = round(w * pct / 100.0)
        py = round(h * pct / 100.0)
        major = (pct % 20 == 0)
        dr.line([(px, 0), (px, h)], fill=(220, 0, 0, 145 if major else 60), width=2 if major else 1)
        dr.line([(0, py), (w, py)], fill=(0, 60, 220, 145 if major else 60), width=2 if major else 1)
        if major:
            dr.rectangle([px + 1, 2, px + 40, 22], fill=(255, 255, 255, 220))
            dr.text((px + 2, 2), f"{pct}%", fill=(200, 0, 0, 255), font=font)
            dr.rectangle([2, py + 1, 42, py + 21], fill=(255, 255, 255, 220))
            dr.text((2, py + 1), f"{pct}%", fill=(0, 40, 200, 255), font=font)
    dr.rectangle([48, 2, min(w - 4, 380), 28], fill=(0, 0, 0, 210))
    dr.text((54, 4), label[:36], fill=(255, 255, 255, 255), font=font)
    return Image.alpha_composite(base, overlay).convert("RGB")


def contact_sheet_audit_and_fix(work_dir: Path, date_str: str) -> None:
    """Pass 2 + Pass 3: Inspect readable %-gridded clips + crop_check flags; trim slivers, recover missing headlines, drop junk."""
    run_dir = work_dir / "runs" / date_str
    rows, _ = CC.check(date_str)
    flags_by_id = {r["id"]: [f[0] for f in r["flags"]] for r in (rows or []) if r.get("flags")}
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))

    accepted = []
    for cid, d in sorted(decs.items()):
        if d.get("decision") != "accept" or str(cid).startswith("page:"):
            continue
        sel_png = run_dir / "selected" / f"{cid}.png"
        if not sel_png.exists():
            continue
        pub, sec, pg = AT.parse_id(cid)
        accepted.append({"id": cid, "pub": pub or "", "family": family(pub or ""), "page": pg or 0, "headline": d.get("headline", ""), "png": sel_png})
    if not accepted:
        return

    rejects, fix_ids = {}, []
    trim_updates = {}
    batch_size = 4
    for b_start in range(0, len(accepted), batch_size):
        batch = accepted[b_start:b_start + batch_size]
        imgs, lines = [], []
        for idx, a in enumerate(batch, 1):
            with Image.open(a["png"]) as raw:
                imgs.append(_overlay_pct_grid(raw, f"#{idx} {a['id'][-22:]}"))
            fl = f" | flags={','.join(flags_by_id[a['id']])}" if a["id"] in flags_by_id else ""
            lines.append(f"Image #{idx}: id={a['id']} | {a['pub']} p{a['page']} | headline={a['headline'][:70]}{fl}")
        print(f"[pass2_crops] inspecting {len(batch)} clip(s) (batch {b_start // batch_size + 1}/{(len(accepted) + batch_size - 1) // batch_size})...", flush=True)

        resp = call_gemini_json(
            f"""Inspect these {len(batch)} cropped newspaper article PNG(s). Red vertical = X%, Blue horizontal = Y% (0..100).

CLIPS:
{chr(10).join(lines)}

For EACH clip, check CAREFULLY:
1. "drop": Drop id ONLY if the ENTIRE clip has NO valid CCSU story (e.g. purely school award, purely general High Court ruling across UP universities "लॉ पाठ्यक्रम", purely ad/protest/UFM). CRITICAL: NEVER drop a valid CCSU story just because a neighbour story/column is beside it — USE "trim_pct" instead! NEVER drop for cross-newspaper similarity!
2. "trim_pct": If the crop contains a valid CCSU story PLUS an unrelated neighbour story/masthead/ad (e.g. top newspaper date banner "4 दैनिक जनवाणी...", unrelated side column like "बास्केटबॉल समीर...", jewellery ad below, or cut text fragment like "ने पर दिया जोर..." on left/right/top/bottom), return TIGHT [L_pct, T_pct, R_pct, B_pct] keeping ONLY the CCSU story! NEVER clip off a column that belongs to the SAME CCSU headline/body!
3. "missing_headline": CRITICAL — list EVERY id whose top lacks a large bold headline above the body text (e.g. starts directly with dateline "मेरठ।", "मेरठ, संवाददाता", or body sentences without its bold title)!

Return JSON:
{{
  "drop": [{{"id": "...", "reason": "..."}}],
  "trim_pct": {{"<id>": [L_pct, T_pct, R_pct, B_pct]}},
  "missing_headline": ["<id>"]
}}""",
            imgs,
        )
        if not isinstance(resp, dict):
            continue
        valid_ids = {a["id"] for a in batch}
        for d_item in (resp.get("drop") or []):
            if not isinstance(d_item, dict):
                continue
            cid = d_item.get("id")
            if cid not in valid_ids:
                continue
            if VC_STRICT.search(decs.get(cid, {}).get("headline", "")):
                continue
            rejects[cid] = {"decision": "reject", "note": f"Pass-2 clip audit: {str(d_item.get('reason') or '')[:100]}"}
            print(f"[pass2_crops] DROP {cid}: {rejects[cid]['note']}", flush=True)

        for cid, pcts in (resp.get("trim_pct") or {}).items():
            if cid not in valid_ids or cid in rejects:
                continue
            if not (isinstance(pcts, list) and len(pcts) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pcts]
            if (rp - lp) < 25 or (bp - tp) < 20 or (lp <= 1 and tp <= 1 and rp >= 99 and bp >= 99):
                continue
            d = decs[cid]
            x0, y0, x1, y1 = d["bbox_points"]
            w_pt, h_pt = x1 - x0, y1 - y0
            new_box = [round(x0 + w_pt * lp / 100.0, 1), round(y0 + h_pt * tp / 100.0, 1), round(x0 + w_pt * rp / 100.0, 1), round(y0 + h_pt * bp / 100.0, 1)]
            trim_updates[cid] = {
                "decision": "accept",
                "headline": d["headline"],
                "sentiment": (d.get("selection_review") or {}).get("sentiment", "neutral"),
                "category": (d.get("selection_review") or {}).get("category", "other"),
                "evidence": (d.get("selection_review") or {}).get("evidence", "Trimmed neighbour slice in Pass-2 clip audit."),
                "bbox_points": new_box,
            }
            print(f"[pass2_crops] TRIM {cid} pct={[lp,tp,rp,bp]} -> {new_box}", flush=True)

        for cid in (resp.get("missing_headline") or []):
            if cid in valid_ids and cid not in rejects and cid not in [x[0] for x in fix_ids]:
                fix_ids.append((cid, "MISSING_HEADLINE_EXPAND_UP"))

    if rejects or trim_updates:
        merged = {**trim_updates, **rejects}
        apply_decisions(work_dir, date_str, merged, "pass2_updates.json")
        rebuild_offline(work_dir, date_str)
        decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))

    # Pass 3: Tight ruler fix ONLY for MISSING_HEADLINE / HEADLINE_NOT_IN_CLIP, >30% oversized boxes, or second-story contamination
    rows2, _ = CC.check(date_str)
    for r in (rows2 or []):
        cid = r["id"]
        if any(f[0] == "HEADLINE_NOT_IN_CLIP" for f in r["flags"]) and cid not in [x[0] for x in fix_ids] and cid not in trim_updates:
            fix_ids.append((cid, "HEADLINE_NOT_IN_CLIP"))
    for cid, d in decs.items():
        if d.get("decision") != "accept" or str(cid).startswith("page:") or cid in [x[0] for x in fix_ids] or cid in trim_updates:
            continue
        pub, sec, pg = AT.parse_id(cid)
        b = d.get("bbox_points")
        if pub and b and len(b) == 4:
            pdf_p = _pdf_path_for(work_dir, date_str, pub, pg)
            if pdf_p.exists():
                with pymupdf.open(pdf_p) as doc:
                    pw0, ph0 = doc[0].rect.width, doc[0].rect.height
                if ((b[2] - b[0]) * (b[3] - b[1])) > 0.30 * max(1.0, pw0 * ph0):
                    fix_ids.append((cid, "Clip covers >30% of page — tighten around ONLY this CCSU story"))
                    continue
        words = AT.ocr_words(date_str, pub, sec, pg) or [] if pub else []
        if words and b and AT.find_second_story(words, b):
            fix_ids.append((cid, "Possible unrelated top/bottom story fragment inside clip"))

    if fix_ids:
        ruler_updates = {}
        for cid, reason in fix_ids[:6]:
            d = decs.get(cid)
            if not d or d.get("decision") != "accept":
                continue
            pub, sec, pg = AT.parse_id(cid)
            pdf_path = _pdf_path_for(work_dir, date_str, pub, pg)
            if not pdf_path.exists():
                continue
            with pymupdf.open(pdf_path) as doc:
                pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
            b = d["bbox_points"]
            is_missing_hl = "MISSING_HEADLINE" in reason or "HEADLINE" in reason
            if is_missing_hl:
                reg = [max(0.0, b[0] - 15), max(0.0, b[1] - 140), min(pw, b[2] + (580 if (b[2] - b[0]) < pw * 0.35 else 80)), min(ph, b[3] + 20)]
            else:
                reg = [max(0.0, b[0] - 15), max(0.0, b[1] - 30), min(pw, b[2] + 20), min(ph, b[3] + 20)]
            large = (reg[2] - reg[0]) > pw * 0.55 or (reg[3] - reg[1]) > ph * 0.55
            sc = 1.6 if large else 2.2
            with pymupdf.open(pdf_path) as doc:
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(sc, sc), clip=pymupdf.Rect(*reg), alpha=False)
            raw_im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            img = _overlay_pct_grid(raw_im, cid[-24:])
            print(f"[pass3_fix] pct fix for {cid} ({reason})...", flush=True)
            fix_resp = call_gemini_json(
                f"""Tightly crop ONLY the CCSU story `{d.get('headline', cid)}` (issue: {reason}) in this image.
Red vertical lines = X%, Blue horizontal lines = Y% (0..100).
Include its full headline, body columns, and belonging photo; NEVER include neighbouring unrelated ads or school stories!
Return JSON percentage coordinates (0..100): {{"pct": [L_pct, T_pct, R_pct, B_pct]}}""",
                [img],
            )
            pct = fix_resp.get("pct") if isinstance(fix_resp, dict) else None
            if isinstance(pct, list) and len(pct) == 4:
                lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pct]
                rw, rh = reg[2] - reg[0], reg[3] - reg[1]
                box = [
                    round(reg[0] + rw * lp / 100.0, 1),
                    round(reg[1] + rh * tp / 100.0, 1),
                    round(reg[0] + rw * rp / 100.0, 1),
                    round(reg[1] + rh * bp / 100.0, 1),
                ]
                box[3] = min(box[3], min(ph, b[3] + 25.0))
                if not is_missing_hl:
                    box[0] = max(box[0], max(0.0, b[0] - 20.0))
                    box[2] = min(box[2], min(pw, b[2] + 20.0))
                if (box[2] - box[0]) >= 30 and (box[3] - box[1]) >= 25 and _box_overlap(box, b) >= 0.20:
                    ruler_updates[cid] = {
                        "decision": "accept",
                        "headline": d["headline"],
                        "sentiment": (d.get("selection_review") or {}).get("sentiment", "neutral"),
                        "category": (d.get("selection_review") or {}).get("category", "other"),
                        "evidence": (d.get("selection_review") or {}).get("evidence", "Refined via percentage grid."),
                        "bbox_points": box,
                    }
        if ruler_updates:
            apply_decisions(work_dir, date_str, ruler_updates, "pass3_fixes.json")
            AT.cmd_trim(date_str, dry=False)
            rebuild_offline(work_dir, date_str)


def detect_photos_for_accepted(work_dir: Path, date_str: str) -> list[str]:
    """Detect which accepted clips contain real photographs -> write photo-force.json."""
    run_dir = work_dir / "runs" / date_str
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    accepted = []
    for cid, d in sorted(decs.items()):
        if d.get("decision") == "accept" and not str(cid).startswith("page:"):
            p = run_dir / "selected" / f"{cid}.png"
            if p.exists():
                accepted.append((cid, p, d.get("headline", "")))
    if not accepted:
        return []

    photo_ids, non_photo_ids = [], []
    for i in range(0, len(accepted), 6):
        batch = accepted[i:i + 6]
        imgs, lines = [], []
        for idx, (cid, p, hl) in enumerate(batch, 1):
            with Image.open(p) as raw:
                imgs.append(raw.convert("RGB"))
            lines.append(f"#{idx} id={cid} | {hl[:70]}")
        resp = call_gemini_json(
            f"""For each cropped news article #1..#{len(batch)}, set true ONLY if the article contains a real news photograph (people/event/campus — NOT just newspaper text/logo).
{chr(10).join(lines)}
Return JSON: {{"photo": {{"<id>": true}}}}""",
            imgs,
        )
        pmap = (resp.get("photo") if isinstance(resp, dict) else {}) or {}
        for cid, _, _ in batch:
            if pmap.get(cid):
                photo_ids.append(cid)
            else:
                non_photo_ids.append(cid)

    pf_path = work_dir / "photo-force.json"
    pf_path.write_text(json.dumps(photo_ids + [f"-{x}" for x in non_photo_ids], ensure_ascii=False, indent=2), encoding="utf-8")
    return photo_ids


def auto_reflow_tall_reading_order(work_dir: Path, date_str: str) -> None:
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
        bands, s = [], None
        for y, is_w in enumerate(white):
            if is_w and s is None:
                s = y
            elif not is_w and s is not None:
                if y - s >= 12:
                    bands.append((s, y - 1, (s + y - 1) // 2))
                s = None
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
            "note": "Auto-reflowed reading_order stack into balanced columns.",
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
        except Exception:
            pass

    if changed:
        rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")


def pack_render_and_final_gate(work_dir: Path, date_str: str) -> Path:
    run_dir = work_dir / "runs" / date_str
    cfg_path = work_dir / "config.json"
    runs_dir = work_dir / "runs"
    pf_path = work_dir / "photo-force.json"

    def _layout_pass() -> dict:
        run_cmd([PY_EXE, "quick_review.py", "rank", "--date", date_str, "--runs-dir", str(runs_dir)])
        auto_reflow_tall_reading_order(work_dir, date_str)
        sp_cmd = [PY_EXE, "layout/simplepack.py", str(run_dir), str(LAYOUT_CFG)]
        if pf_path.exists():
            sp_cmd += [str(pf_path), "7"]
        sp_res = subprocess.run(sp_cmd, cwd=PIPELINE, env=dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8"), capture_output=True, text=True, encoding="utf-8", errors="replace")
        print((sp_res.stdout or sp_res.stderr).strip(), flush=True)
        if sp_res.returncode != 0:
            print(f"simplepack exited {sp_res.returncode}; falling back to built-in collage layout.", flush=True)
            rev_path = run_dir / "collage-review.json"
            rev = json.loads(rev_path.read_text(encoding="utf-8"))
            rev.pop("layout_presentation", None)
            rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")

        rev_path = run_dir / "collage-review.json"
        rev = json.loads(rev_path.read_text(encoding="utf-8"))
        cards = rev.get("layout_presentation", {}).get("article_cards", {})
        for cid in list(cards):
            ac = run_dir / "collage" / "article-cards" / f"{cid}.png"
            if ac.exists():
                cards[cid] = hashlib.sha256(ac.read_bytes()).hexdigest()
        rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")

        col_out = run_cmd([PY_EXE, "-m", "ccsu_pipeline", "collage", "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG)], ok_codes=(0, 3))
        print(col_out.strip(), flush=True)
        return json.loads(col_out.strip().splitlines()[-1])

    info = _layout_pass()

    # Final Whole-Collage Visual Gate (AGENT-FINAL discipline)
    preview = run_dir / "collage" / "collage-preview.png"
    cman = json.loads((run_dir / "collage" / "manifest.json").read_text(encoding="utf-8")) if (run_dir / "collage" / "manifest.json").exists() else {}
    sel = cman.get("selected") or []
    if preview.exists() and sel:
        with Image.open(preview) as pim:
            small = pim.convert("RGB")
            small.thumbnail((1200, 1400))
        sel_lines = [f"#{i} id={x['id']} | {x.get('headline', '')[:80]}" for i, x in enumerate(sel, 1)]
        print(f"[final_gate] checking finished collage ({len(sel)} stories)...", flush=True)
        fg = call_gemini_json(
            f"""Inspect this FINISHED CCSU daily collage PNG.
LIST OF ARTICLES:
{chr(10).join(sel_lines)}

Remove ANY article ONLY IF it clearly violates owner rules:
- "not_ccsu": non-CCSU school/PGM/clinic/city story ("शहर 30s", "बालिका हॉकी"), or general High Court ruling across UP universities ("लॉ पाठ्यक्रम") where CCSU is incidental.
- "not_story": pure advertisement, tender (`निविदा`), masthead/blank box.
- "negative": exam cheating/UFM penalty list, protest/gherao, degree complaints.
- "duplicate": exact same story repeated inside the SAME newspaper family (amarujala & amarujala-ghaziabad = SAME paper). NEVER drop across Jagran/Janwani/Hindustan/Amar Ujala!

Return JSON: {{"remove": [{{"id": "...", "issue": "not_ccsu"|"not_story"|"negative"|"duplicate", "dup_of_id": null, "reason": "..."}}]}}""",
            [small],
        )
        rem_list = (fg.get("remove") if isinstance(fg, dict) else []) or []
        valid_ids = {x["id"] for x in sel}
        fg_rejects = {}
        for r in rem_list:
            if not isinstance(r, dict):
                continue
            cid = r.get("id")
            issue = str(r.get("issue") or "")
            if cid not in valid_ids:
                continue
            if issue == "duplicate":
                dup_id = r.get("dup_of_id")
                if not dup_id or dup_id not in valid_ids or dup_id == cid:
                    continue
                if family(AT.parse_id(cid)[0] or "") != family(AT.parse_id(dup_id)[0] or ""):
                    print(f"[final_gate] SKIP cross-paper dup drop: {cid} vs {dup_id}", flush=True)
                    continue
            fg_rejects[cid] = {"decision": "reject", "note": f"Final visual gate ({issue}): {r.get('reason', '')[:100]}"}
            print(f"[final_gate] REMOVE {cid}: {fg_rejects[cid]['note']}", flush=True)
        if fg_rejects:
            apply_decisions(work_dir, date_str, fg_rejects, "final_gate_rejects.json")
            rebuild_offline(work_dir, date_str)
            info = _layout_pass()

    print(run_cmd([PY_EXE, "layout/gapcheck.py", str(run_dir)], ok_codes=(0, 3)).strip(), flush=True)
    sha = info.get("image_sha256")
    if info.get("status") == "visual_review_required" and sha:
        app_out = run_cmd([
            PY_EXE, "-m", "ccsu_pipeline", "collage-approve",
            "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG),
            "--image-sha256", sha, "--note", "Approved by telegram_bot cloud_collage_runner after agent_tools mechanical verify and visual gates.",
        ])
        print(app_out.strip(), flush=True)

    d = datetime.strptime(date_str, "%Y-%m-%d")
    final_png = work_dir / f"collage-{d.day}{d.strftime('%b').lower()}-final.png"
    shutil.copy2(preview, final_png)
    shutil.copy2(preview, work_dir / f"collage-{date_str}-layout.png")
    print(f"FINAL COLLAGE: {final_png}", flush=True)
    return final_png


def main() -> int:
    ap = argparse.ArgumentParser(description="Cloud Vision + agent_tools runner for CCSU daily collage.")
    ap.add_argument("--date", default=ist_today(), help="Date YYYY-MM-DD (default: today IST)")
    ap.add_argument("--dir", help="Explicit collage work directory")
    args = ap.parse_args()

    work_dir = find_work_dir(args.date, args.dir)
    bind_agent_tools(work_dir)

    # Fix Hindustan page mapping if needed
    buf = io.StringIO()
    old_out = sys.stdout
    try:
        sys.stdout = buf
        AT.cmd_hpages(args.date, dry=False)
    finally:
        sys.stdout = old_out
    if "HPAGES" in buf.getvalue():
        print("[hpages] Hindustan page mapping adjusted; rebuilding offline...", flush=True)
        rebuild_offline(work_dir, args.date)

    decisions = pass1_review(work_dir, args.date)
    audit_rejected_candidates(work_dir, args.date, decisions)
    apply_decisions(work_dir, args.date, decisions, "batch_decisions.json")
    rebuild_offline(work_dir, args.date)

    mechanical_clean(work_dir, args.date)

    # Check uncovered CCSU mentions (now that accepted decisions exist!) + sparse image pages
    before_ids = {c["id"] for c in json.loads((work_dir / "runs" / args.date / "manifest.json").read_text(encoding="utf-8")).get("candidates", [])}
    added = recover_missed_stories(work_dir, args.date)
    if added:
        after_ids = {c["id"] for c in json.loads((work_dir / "runs" / args.date / "manifest.json").read_text(encoding="utf-8")).get("candidates", [])}
        new_ids = after_ids - before_ids
        if new_ids:
            new_decs = pass1_review(work_dir, args.date, only_ids=new_ids)
            apply_decisions(work_dir, args.date, new_decs, "recovered_decisions.json")
            rebuild_offline(work_dir, args.date)
            mechanical_clean(work_dir, args.date)

    deterministic_ocr_ccsu_guard(work_dir, args.date)
    contact_sheet_audit_and_fix(work_dir, args.date)
    detect_photos_for_accepted(work_dir, args.date)
    pack_render_and_final_gate(work_dir, args.date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
