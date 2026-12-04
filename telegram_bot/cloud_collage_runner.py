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
_LAST_CALL_TS: dict[str, float] = {}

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
POLICY_REJECT_PAT = re.compile(
    r"लॉ\s*पाठ्यक्रम|बार\s*काउंसिल|बीएलएलबी|हाईकोर्ट.*(?:लॉ|संबद्धता|सत्र)|"
    r"क्यू-?स्पाइडर्स|JMSIT|JEMS|बास्केटबॉल\s*समीर|एनबीए\s*ऑल\s*स्टार|बालिका\s*हॉकी\s*के\s*लिए\s*सात",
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


def gemini_api_keys() -> list[str]:
    """Return deduplicated Gemini API keys from GEMINI_API_KEYS / GEMINI_API_KEY / GEMINI_API_KEY_2 / .env."""
    keys: list[str] = []
    for raw in (
        os.environ.get("GEMINI_API_KEYS", ""),
        os.environ.get("GEMINI_API_KEY", ""),
        os.environ.get("GEMINI_API_KEY_2", ""),
    ):
        for k in raw.split(","):
            k = k.strip().strip('"').strip("'")
            if k and k not in keys:
                keys.append(k)
    if (PIPELINE / ".env").exists():
        for line in (PIPELINE / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if s.startswith(("GEMINI_API_KEY=", "GEMINI_API_KEY_2=")):
                k = s.split("=", 1)[1].strip().strip('"').strip("'")
                if k and k not in keys:
                    keys.append(k)
    return keys


def gemini_api_key() -> str:
    keys = gemini_api_keys()
    if not keys:
        raise RuntimeError("GEMINI_API_KEY is missing (set in GitHub Secrets or ccsu-pipeline/.env)")
    return keys[0]


def openrouter_api_key() -> str:
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def groq_api_key() -> str:
    return os.environ.get("GROQ_API_KEY", "").strip()


def call_groq_text_json(prompt: str) -> dict | list | None:
    """Ultra-fast (<0.5s) optional Groq text triage helper when GROQ_API_KEY is set."""
    gk = groq_api_key()
    if not gk:
        return None
    try:
        body = json.dumps({
            "model": "openai/gpt-oss-120b",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
            "max_tokens": 1024,
            "response_format": {"type": "json_object"},
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {gk}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        txt = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return _extract_json_payload(txt) if txt.strip() else None
    except Exception:
        return None


def _extract_json_payload(raw_txt: str) -> dict | list:
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw_txt or "").strip(), flags=re.S)
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        dec = json.JSONDecoder()
        for i, ch in enumerate(txt):
            if ch in "{[":
                try:
                    val, _ = dec.raw_decode(txt, i)
                    return val
                except json.JSONDecodeError:
                    continue
        raise


def _openai_compat_vision_json(
    url: str,
    api_key: str,
    model: str,
    prompt: str,
    b64_imgs: list[str],
    temperature: float,
    timeout: int,
    extra_headers: dict[str, str] | None = None,
    use_json_format: bool = False,
    reasoning_tokens: int | None = None,
) -> dict | list:
    content: list[dict] = [{"type": "text", "text": prompt}]
    for b64 in b64_imgs:
        content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    payload: dict = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": temperature,
        "max_tokens": 3072,
    }
    if use_json_format:
        payload["response_format"] = {"type": "json_object"}
    if reasoning_tokens:
        payload["reasoning"] = {"max_tokens": reasoning_tokens}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    ch = (data.get("choices") or [{}])[0]
    txt = (ch.get("message") or {}).get("content") or ""
    if not txt.strip():
        raise ValueError(f"Empty content (finish={ch.get('finish_reason')})")
    return _extract_json_payload(txt)


def _ordered_targets(n_imgs: int = 1) -> list[tuple[str, str, str]]:
    """Build ordered (provider_tag, model, secret) chain:
    1) Gemini 3 Flash + Gemini 2.5 Flash across all configured Gemini keys
    2) Groq Llama 4 Maverick / Scout Vision (when GROQ_API_KEY set and <=5 images)
    3) OpenRouter auto/free Vision models (when OPENROUTER_API_KEY set)
    4) Gemini Flash-Lite fallback across configured Gemini keys
    """
    now = time.time()
    g_keys = gemini_api_keys()
    gr_key = groq_api_key()
    or_key = openrouter_api_key()

    targets: list[tuple[str, str, str]] = []
    if g_keys:
        cfg = GA.load_config()
        raw_g = GA.candidate_models(g_keys[0], cfg)
        primary_flash = ["gemini-3-flash-preview", "gemini-2.5-flash"]
        for m in raw_g:
            if "flash" in m and "lite" not in m and not m.startswith("gemini-2.0") and m not in primary_flash:
                primary_flash.append(m)
        for m in primary_flash[:4]:
            for ki, k in enumerate(g_keys, 1):
                targets.append((f"gemini-k{ki}", m, k))
        lite_flash = [m for m in raw_g if "lite" in m and not m.startswith("gemini-2.0")]
        for lm in ("gemini-2.5-flash-lite", "gemini-3.1-flash-lite-preview"):
            if lm not in lite_flash:
                lite_flash.append(lm)
    else:
        lite_flash = []

    # Groq Llama 4 early-fusion Vision supports up to 5 images per request cleanly on free tier
    if gr_key and n_imgs <= 5:
        for gm in (
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "meta-llama/llama-4-scout-17b-16e-instruct",
        ):
            targets.append(("groq", gm, gr_key))

    if or_key:
        for m in (
            "openrouter/free",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3.5-super-vl:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        ):
            targets.append(("openrouter", m, or_key))

    for m in lite_flash:
        for ki, k in enumerate(g_keys, 1):
            targets.append((f"gemini-k{ki}", m, k))

    avail = [t for t in targets if _SKIP_MODELS.get(f"{t[0]}:{t[1]}", 0.0) <= now]
    if not avail:
        avail = list(targets)
    if _GOOD_MODEL:
        gm = _GOOD_MODEL.split(":", 1)
        if len(gm) == 2:
            match = [t for t in avail if t[0] == gm[0] and t[1] == gm[1]]
            if match:
                avail.remove(match[0])
                avail.insert(0, match[0])
    return avail


def call_gemini_json(prompt: str, images: list[Image.Image], temperature: float = 0.0) -> dict | list:
    """Call Vision LLM with Multi-Key Gemini Flash -> Groq Llama-4 Vision -> OpenRouter -> Flash-Lite."""
    global _GOOD_MODEL
    b64_imgs: list[str] = []
    for im in images:
        buf = io.BytesIO()
        copy = im.convert("RGB")
        copy.thumbnail((1100, 1100))
        copy.save(buf, format="JPEG", quality=84)
        b64_imgs.append(base64.b64encode(buf.getvalue()).decode("ascii"))

    last_err = None
    for round_i in range(2):
        for provider, model, api_key in _ordered_targets(len(b64_imgs)):
            key_tag = f"{provider}:{model}"
            is_gemini = provider.startswith("gemini")
            if is_gemini:
                wait_s = 2.0 - (time.time() - _LAST_CALL_TS.get(provider, 0.0))
                if wait_s > 0:
                    time.sleep(wait_s)
            t0 = time.time()
            try:
                if is_gemini:
                    parts: list[dict] = [{"text": prompt}]
                    for b64 in b64_imgs:
                        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})
                    gen_cfg: dict = {"temperature": temperature, "responseMimeType": "application/json"}
                    if "lite" not in model and re.match(r"gemini-3(\.\d+)?-flash", model):
                        gen_cfg["thinkingConfig"] = {"thinkingLevel": "minimal"}
                    body = json.dumps({"contents": [{"role": "user", "parts": parts}], "generationConfig": gen_cfg}).encode("utf-8")
                    _LAST_CALL_TS[provider] = time.time()
                    req = urllib.request.Request(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        data=body,
                        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                    )
                    with urllib.request.urlopen(req, timeout=14 if "lite" in model else 36) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    cand = (data.get("candidates") or [{}])[0]
                    txt = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
                    parsed = _extract_json_payload(txt)
                elif provider == "groq":
                    _LAST_CALL_TS["groq"] = time.time()
                    parsed = _openai_compat_vision_json(
                        "https://api.groq.com/openai/v1/chat/completions",
                        api_key,
                        model,
                        prompt,
                        b64_imgs,
                        temperature,
                        timeout=30,
                        use_json_format=True,
                    )
                else:
                    _LAST_CALL_TS["openrouter"] = time.time()
                    parsed = _openai_compat_vision_json(
                        "https://openrouter.ai/api/v1/chat/completions",
                        api_key,
                        model,
                        prompt,
                        b64_imgs,
                        temperature,
                        timeout=34,
                        extra_headers={"HTTP-Referer": "https://github.com/ishaannspl/MasterCCSU"},
                        reasoning_tokens=650 if ("nemotron" in model or "reasoning" in model) else None,
                    )

                if "lite" not in model and provider != "openrouter":
                    _GOOD_MODEL = key_tag
                print(f"[vision] ok {key_tag} elapsed={time.time()-t0:.1f}s imgs={len(images)}", flush=True)
                return parsed
            except urllib.error.HTTPError as exc:
                err_txt = exc.read().decode("utf-8", errors="replace")
                last_err = f"{key_tag} HTTP {exc.code}: {err_txt[:140]}"
                print(f"[vision] fail {key_tag} HTTP {exc.code} in {time.time()-t0:.1f}s", flush=True)
                if exc.code in (400, 404, 410):
                    cooldown = 3600
                elif provider in ("openrouter", "groq") and exc.code == 429:
                    cooldown = 30
                elif exc.code == 429 and "lite" not in model:
                    cooldown = 65
                elif exc.code == 503 and "lite" not in model:
                    cooldown = 15
                else:
                    cooldown = 180
                _SKIP_MODELS[key_tag] = time.time() + cooldown
                if _GOOD_MODEL == key_tag:
                    _GOOD_MODEL = None
            except Exception as exc:
                last_err = f"{key_tag} {type(exc).__name__}: {exc}"
                print(f"[vision] err {key_tag} {type(exc).__name__} in {time.time()-t0:.1f}s", flush=True)
                _SKIP_MODELS[key_tag] = time.time() + (25 if (provider in ("openrouter", "groq") or "lite" not in model) else 120)
                if _GOOD_MODEL == key_tag:
                    _GOOD_MODEL = None
        if round_i == 0:
            _SKIP_MODELS.clear()
            time.sleep(3)
    raise RuntimeError(f"All Vision models failed: {last_err}")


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
    out = run_cmd([PY_EXE, "quick_review.py", "apply", "--date", date_str, "--file", str(fp), "--runs-dir", str(work_dir / "runs")])
    if "not found in manifest" in out:
        dec_p = work_dir / "runs" / date_str / "decisions.json"
        if dec_p.exists():
            decs = json.loads(dec_p.read_text(encoding="utf-8"))
            patched = False
            for cid, spec in spec_map.items():
                if f"Candidate {cid} not found in manifest" in out and cid in decs and isinstance(spec, dict):
                    decs[cid]["decision"] = spec.get("decision", decs[cid].get("decision"))
                    for k in ("headline", "bbox_points", "parts_points", "parts_layout", "parts_width_points", "note"):
                        if k in spec:
                            decs[cid][k] = spec[k]
                    patched = True
            if patched:
                dec_p.write_text(json.dumps(decs, ensure_ascii=False, indent=2), encoding="utf-8")


def render_ruler_region(
    pdf_path: Path,
    rect: list[float] | None = None,
    scale: float = 2.0,
    step: int = 50,
    highlight_box: list[float] | None = None,
) -> Image.Image:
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
    if highlight_box and len(highlight_box) == 4:
        hx0 = max(0, round((highlight_box[0] - x0) * scale))
        hy0 = max(0, round((highlight_box[1] - y0) * scale))
        hx1 = min(im.width - 1, round((highlight_box[2] - x0) * scale))
        hy1 = min(im.height - 1, round((highlight_box[3] - y0) * scale))
        if hx1 > hx0 + 8 and hy1 > hy0 + 8:
            dr.rectangle([hx0, hy0, hx1, hy1], outline=(0, 175, 0, 235), width=4)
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
    decided_boxes_by_page: dict[tuple[str, str, int], list[list[float]]] = {}
    for c in cands:
        key = (c["publication"], c["section"], int(c["page"]))
        b = c["bbox_points"]
        all_boxes_by_page.setdefault(key, []).append(b)
        dec_entry = decs.get(c["id"], {})
        d_val = dec_entry.get("decision")
        d_note = str(dec_entry.get("note") or "")
        acc_box = dec_entry.get("bbox_points") or b
        if d_val == "accept":
            accepted_boxes_by_page.setdefault(key, []).append(acc_box)
            decided_boxes_by_page.setdefault(key, []).append(acc_box)
        elif d_val == "reject" and "Omitted" not in d_note:
            # Never let huge whole-page container boxes block coverage on Jagran/Hindustan p6!
            if (b[2] - b[0]) * (b[3] - b[1]) < 450000:
                decided_boxes_by_page.setdefault(key, []).append(acc_box)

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
    extra_pat = re.compile(
        r"अ[ंँ]तर[\s_]*(?:महाविद्यालय|कॉलेज)|एथलेटिक्स\s*में\s*मेरठ|केंद्रों\s*पर\s*होंगी|"
        r"जन\s*भवन|जनभवन|राजभवन|यातायात\s*नियमों\s*का\s*पालन",
        re.I,
    )
    for (pub, sec, pg_num) in sorted(pages_seen):
        words = AT.ocr_words(date_str, pub, sec, pg_num) or []
        if not words:
            continue
        max_x = max((w["bbox"][2] for w in words), default=900.0)
        # Slice horizontally in overlapping 240pt strips so text_lines NEVER merges unrelated distant columns!
        x_step = 0.0
        while x_step < max_x:
            strip = [x_step, 0.0, x_step + 240.0, 2000.0]
            for y0, y1, x0, x1, txt in AT.text_lines(words, strip):
                if extra_pat.search(txt):
                    # Tighten hit around actual matched OCR words so distant columns aren't pulled in
                    mw = [
                        w["bbox"] for w in words
                        if x0 <= w["bbox"][0] <= x1 and (y0 - 4) <= w["bbox"][1] <= (y1 + 4)
                        and re.search(r"अ[ंँ]तर|महाविद्यालय|एथलेटिक्स|मेरठ|केंद्रों|जन|भवन|जनभवन|यातायात|नियमों", str(w.get("text") or ""), re.I)
                    ]
                    hx0 = min((m[0] for m in mw), default=x0)
                    hx1 = min(x1, max((m[2] for m in mw), default=x1), hx0 + 170.0)
                    cov_hits.append({"pub": pub, "section": sec, "page": pg_num, "hit": [hx0, y0, hx1, y1], "headline_guess": txt[:80], "snippet": txt[:160]})
            x_step += 150.0
    uncovered_by_page: dict[tuple[str, str, int], list[dict]] = {}
    for h in cov_hits:
        key = (h["pub"], h["section"], int(h["page"]))
        hbox = h.get("hit") or []
        if len(hbox) != 4:
            continue
        if any(_box_overlap(hbox, eb) > 0.35 for eb in decided_boxes_by_page.get(key, [])):
            continue
        snip_txt = f"{h.get('headline_guess') or ''} {h.get('snippet') or ''}"
        if re.search(r"अनुचित\s*साधन|दंड\s*सूची|हंगामा|घेराव|डिग्रियों\s*में\s*गड़बड़ी|लॉ\s*(?:कोर्स|पाठ्यक्रम)|हाईकोर्ट\s*द्वारा\s*लॉ|संबद्धता\s*की\s*समय", snip_txt):
            continue
        uncovered_by_page.setdefault(key, []).append(h)

    # Flatten deduplicated hits across pages into compact 3-image batches (2-3x faster & fewer API calls)
    global_hits = []
    for (pub, sec, pg_num), hits in sorted(uncovered_by_page.items()):
        pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
        if not pdf_path.exists():
            continue
        with pymupdf.open(pdf_path) as doc:
            pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
        dedup_hits = []
        for h in hits:
            if not any(_box_overlap(h["hit"], dh["hit"]) > 0.25 or (abs(h["hit"][0] - dh["hit"][0]) < 120 and abs(h["hit"][1] - dh["hit"][1]) < 180) for dh in dedup_hits):
                dedup_hits.append(h)
        for h in dedup_hits[:6]:
            b = h["hit"]
            reg = [max(0.0, b[0] - 45), max(0.0, b[1] - 110), min(pw, b[2] + 135), min(ph, b[3] + 240)]
            with pymupdf.open(pdf_path) as doc:
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(1.75, 1.75), clip=pymupdf.Rect(*reg), alpha=False)
            raw_im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            global_hits.append({"pub": pub, "sec": sec, "page": pg_num, "reg": reg, "im": raw_im, "snip": (h.get("snippet") or h.get("headline_guess") or "")[:150]})

    for c_off in range(0, len(global_hits), 3):
        sub = global_hits[c_off:c_off + 3]
        sub_imgs = [_overlay_pct_grid(it["im"], f"HIT #{i} {it['pub']} p{it['page']}") for i, it in enumerate(sub, 1)]
        sub_lines = [f"HIT #{i}: {it['pub']} p{it['page']} | snippet={it['snip']}" for i, it in enumerate(sub, 1)]
        print(f"[coverage] inspecting {len(sub)} uncovered mention(s)...", flush=True)
        prompt = f"""Inspect {len(sub)} zoomed newspaper region(s). Red = X%, Blue = Y% (0..100 inside each HIT image).

{chr(10).join(sub_lines)}

For EACH HIT #i (1..{len(sub)}), accept ONLY if it is a DIRECT positive/neutral CCSU story (CCSU, VC Sangeeta Shukla, जन भवन योगाभ्यास, CCSU exams / 188 केंद्रों, यातायात रैली, अंतर महाविद्यालय एथलेटिक्स मेरठ कॉलेज) and NOT cheating/UFM, protest/gherao, High Court "लॉ पाठ्यक्रम", school awards ("शहर 30s", "PGM"), or non-CCSU sports ("बास्केटबॉल समीर").
Return JSON with percentage box (0..100 inside THAT HIT image, including full headline & photo if present):
{{"recover": [{{"hit_index": 1, "keep": true, "key": "short-slug", "headline": "exact Hindi headline", "verified_source_text": "exact quote naming CCSU/event", "pct": [L_pct, T_pct, R_pct, B_pct]}}]}}"""
        resp = call_gemini_json(prompt, sub_imgs)
        for item in (resp.get("recover") if isinstance(resp, dict) else []) or []:
            if not isinstance(item, dict) or not item.get("keep"):
                continue
            hi = int(item.get("hit_index") or 1) - 1
            if not (0 <= hi < len(sub)):
                continue
            pct = item.get("pct")
            if not (isinstance(pct, list) and len(pct) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pct]
            it = sub[hi]
            rg = it["reg"]
            rw, rh = rg[2] - rg[0], rg[3] - rg[1]
            cbox = [round(rg[0] + rw * lp / 100.0, 1), round(rg[1] + rh * tp / 100.0, 1), round(rg[0] + rw * rp / 100.0, 1), round(rg[1] + rh * bp / 100.0, 1)]
            if (cbox[2] - cbox[0]) < 45 or (cbox[3] - cbox[1]) < 45:
                continue
            sha = pages_seen.get((it["pub"], it["sec"], it["page"]))
            if not sha:
                continue
            slug = re.sub(r"[^a-z0-9-]+", "-", f"{it['pub']}-p{it['page']:02d}-cov-{item.get('key', 'ccsu')}").strip("-")
            additions.append({
                "key": slug,
                "publication": it["pub"],
                "section": it["sec"],
                "page": it["page"],
                "source_sha256": sha,
                "complete_source_page_reviewed": True,
                "note": "Recovered from OCR coverage hit by cloud_collage_runner.",
                "headline": str(item.get("headline") or "").strip(),
                "verified_source_text": str(item.get("verified_source_text") or "").strip(),
                "bbox_points": cbox,
            })

    # 2. Full-page visual scan ONLY on sparse/corrupted-OCR or low-yield pages (saves API quota & runtime)
    scan_pages = []
    for (pub, sec, pg_num), sha in sorted(pages_seen.items()):
        words = AT.ocr_words(date_str, pub, sec, pg_num) or []
        acc_cnt = len(accepted_boxes_by_page.get((pub, sec, pg_num), []))
        if acc_cnt >= 2 and len(words) >= 350:
            continue
        pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
        if pdf_path.exists():
            with pymupdf.open(pdf_path) as doc:
                pw, ph = round(doc[0].rect.width, 1), round(doc[0].rect.height, 1)
            scan_pages.append({"pub": pub, "sec": sec, "page": pg_num, "sha": sha, "pdf_path": pdf_path, "pw": pw, "ph": ph})

    for idx in range(0, len(scan_pages), 3):
        batch = scan_pages[idx:idx + 3]
        imgs, blocks = [], []
        for bi, it in enumerate(batch, 1):
            with pymupdf.open(it["pdf_path"]) as doc:
                pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(1.25, 1.25), alpha=False)
            raw_im = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
            ov = Image.new("RGBA", raw_im.size, (0, 0, 0, 0))
            dr = ImageDraw.Draw(ov)
            sx, sy = raw_im.width / max(1.0, it["pw"]), raw_im.height / max(1.0, it["ph"])
            for ab in accepted_boxes_by_page.get((it["pub"], it["sec"], it["page"]), []):
                dr.rectangle([ab[0] * sx, ab[1] * sy, ab[2] * sx, ab[3] * sy], fill=(0, 180, 0, 75), outline=(0, 150, 0, 230), width=3)
            marked = Image.alpha_composite(raw_im, ov).convert("RGB")
            imgs.append(_overlay_pct_grid(marked, f"#{bi} {it['pub']} p{it['page']}"))
            blocks.append(f"Image #{bi}: {it['pub']} p{it['page']}")
        print(f"[page-scan] visually inspecting {len(batch)} page(s) for missed CCSU news...", flush=True)
        resp = call_gemini_json(
            f"""Inspect these {len(batch)} newspaper page(s): {', '.join(blocks)}.
Green shaded boxes are ALREADY ACCEPTED — skip them. Red vertical lines = X%, Blue horizontal lines = Y% (0..100).
Find EVERY remaining positive/neutral DIRECT CCSU news story NOT in green boxes (e.g. "188 केंद्रों...", "एथलेटिक्स में मेरठ कॉलेज के खिलाड़ियों...", "जन भवन... योगाभ्यास...", "कॉलेज बताएंगे, किस धर्म में अल्पसंख्यक...", "यातायात नियमों का पालन...").
REJECT protests/UFM, High Court "लॉ पाठ्यक्रम", school awards ("शहर 30s", "PGM"), non-CCSU sports ("बास्केटबॉल समीर", "बालिका हॉकी").
Return JSON: {{"missed": [{{"image_index": 1, "key": "slug", "headline": "exact Hindi headline", "verified_source_text": "short CCSU/event proof", "pct": [L_pct, T_pct, R_pct, B_pct]}}]}}""",
            imgs,
        )
        for item in (resp.get("missed") if isinstance(resp, dict) else []) or []:
            if not isinstance(item, dict):
                continue
            ii = int(item.get("image_index") or 1) - 1
            if not (0 <= ii < len(batch)):
                continue
            it = batch[ii]
            pct = item.get("pct")
            if not (isinstance(pct, list) and len(pct) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pct]
            pw, ph = it["pw"], it["ph"]
            cbox = [round(pw * lp / 100.0, 1), round(ph * tp / 100.0, 1), round(pw * rp / 100.0, 1), round(ph * bp / 100.0, 1)]
            if (cbox[2] - cbox[0]) < 45 or (cbox[3] - cbox[1]) < 45:
                continue
            key = (it["pub"], it["sec"], it["page"])
            if any(_box_overlap(cbox, eb) > 0.35 for eb in accepted_boxes_by_page.get(key, [])):
                continue
            if any(_box_overlap(cbox, ab["bbox_points"]) > 0.35 for ab in additions if (ab["publication"], ab["section"], ab["page"]) == key):
                continue
            slug = re.sub(r"[^a-z0-9-]+", "-", f"{it['pub']}-p{it['page']:02d}-pg-{item.get('key', 'ccsu')}").strip("-")
            additions.append({
                "key": slug,
                "publication": it["pub"],
                "section": it["sec"],
                "page": it["page"],
                "source_sha256": it["sha"],
                "complete_source_page_reviewed": True,
                "note": "Visually discovered in page-scan outside existing accepted boxes.",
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
    batch_size = 5
    for b_start in range(0, len(cands_sorted), batch_size):
        batch = cands_sorted[b_start:b_start + batch_size]
        print(f"[pass1] batch {b_start // batch_size + 1}/{(len(cands_sorted) + batch_size - 1) // batch_size}: {len(batch)} candidate(s)...", flush=True)

        images, cand_lines = [], []
        for idx, c in enumerate(batch, 1):
            pub, pg_num = c["publication"], int(c["page"])
            pw, ph = page_dims[(pub, pg_num)]
            pdf_path = _pdf_path_for(work_dir, date_str, pub, pg_num)
            b = c["bbox_points"]
            is_container = ((b[2] - b[0]) * (b[3] - b[1])) >= 0.45 * max(1.0, pw * ph)
            pad = 65 if (b[2] - b[0]) < pw * 0.7 else 25
            reg = [max(0.0, b[0] - pad), max(0.0, b[1] - 100), min(pw, b[2] + pad), min(ph, b[3] + 70)]
            images.append(render_ruler_region(pdf_path, reg, scale=1.8, step=25, highlight_box=None if is_container else b))
            words = AT.ocr_words(date_str, pub, c["section"], pg_num) or []
            box_ocr = " ".join(t[4] for t in AT.text_lines(words, b)) if (words and not is_container) else ""
            c["_box_ocr"] = box_ocr
            c["_is_container"] = is_container
            ocr_s = (box_ocr or c.get("crop_text") or c.get("context_text") or "")[:380]
            cand_lines.append(
                f"#{idx} id={c['id']} | pub={pub} p{pg_num} ({pw}x{ph}) | proposal={[round(v) for v in b]} | "
                f"headline={c.get('headline') or ''} | ocr={ocr_s}"
            )

        prompt = f"""Review these {len(batch)} CCSU candidate(s). Image #i matches candidate #i (the target story is outlined in GREEN when smaller than page). Red = X, Blue = Y in PDF points.

STRICT OWNER SELECTION RULES:
ACCEPT ONLY if the story directly covers Chaudhary Charan Singh University (CCSU), VC Prof. Sangeeta Shukla, CCSU trainers/teams at Raj Bhavan / Jan Bhavan (जन भवन / जनभवन / राजभवन योगाभ्यास), CCSU exams/centers/practicals/results/departments, CCSU student/community drives (मतदाता जागरूकता "मतदाता बनने को प्रेरित करेगा विवि", सड़क सुरक्षा रैली, सेमिनार, कॉलेज संबद्धता), or CCSU-organized inter-collegiate tournaments (`अंतर महाविद्यालय`), AND sentiment is positive or neutral.
MUST REJECT:
1. Exam cheating / UFM penalty lists (नकल / अनुचित साधन दंड सूची).
2. Student protests / gherao / degree error complaints / allegations (हंगामा / घेराव / प्रदर्शन / डिग्री गड़बड़ी / आरोप / शिकायत).
3. General High Court / Bar Council / govt court rulings across multiple UP universities (e.g. "लॉ पाठ्यक्रम से नहीं बिगड़ेगा...") where CCSU is only cited or criticized.
4. Non-CCSU news: school achievement awards (शहर 30s, PGM, CBSE), local/UP junior trials not run by CCSU (बालिका हॉकी), clinic/tender ads (निविदा).
5. Same-page/same-paper duplicates ONLY (amarujala & amarujala-ghaziabad are the SAME newspaper; keep the single best one). CRITICAL: NEVER reject a story from Jagran, Hindustan, Janwani, or Inext because another newspaper covered the same event — cross-newspaper coverage MUST be kept! ALSO NEVER reject a full headline+photo story (e.g. Janwani Inter-Collegiate Athletics or Janwani Road Safety Rally) as a "duplicate" of a small column fragment — accept full stories!

BOUNDING BOX RULES:
- For `bbox_points`: tighten ONLY around THIS single CCSU story (headline + all belonging columns + photo). NEVER include unrelated neighbour stories/boxes, colored newspaper section masthead bars above the story (like yellow/orange "city sports", "my city", "सिटी लाइव" banners), separated bottom stubs/teasers ("खेल डायरी", "प्रदेश स्तरीय जूडो..."), or bottom printer CMYK color circle bars. If wrapping around an unrelated box (L/U shape), return `parts_points`.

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
                note_s = str(spec.get("note") or "Rejected by selection policy.")
                # Protect genuine multi-col/distinct CCSU stories from hallucinated "same-page duplicate" drops
                b_cur = c["bbox_points"]
                box_area = (b_cur[2] - b_cur[0]) * (b_cur[3] - b_cur[1])
                raw_txt = f"{c.get('headline') or ''} {c.get('_box_ocr') or c.get('crop_text') or ''}"
                if "duplicate" in note_s.lower() and not c.get("_is_container") and CCSU_TOKENS.search(raw_txt) and not NEG_WORDS.search(raw_txt):
                    same_pg_bigger = any(
                        (decisions.get(x["id"], {}).get("decision") == "accept" or x["id"] != cid)
                        and (x["publication"], x["section"], int(x["page"])) == (c["publication"], c["section"], int(c["page"]))
                        and _box_overlap(b_cur, x["bbox_points"]) >= 0.55
                        and (
                            ((x["bbox_points"][2] - x["bbox_points"][0]) * (x["bbox_points"][3] - x["bbox_points"][1])) > box_area
                            or (not str(c.get("headline") or "").strip() and bool(str(x.get("headline") or "").strip()))
                        )
                        for x in batch
                    )
                    if not same_pg_bigger:
                        ocr_hl = ""
                        if not str(spec.get("headline") or "").strip() and not str(c.get("headline") or "").strip():
                            pwords = AT.ocr_words(date_str, c["publication"], c["section"], int(c["page"])) or []
                            tlines = AT.text_lines(pwords, b_cur) if pwords else []
                            if tlines:
                                ocr_hl = tlines[0][4][:85].strip()
                        hl_safe = str(spec.get("headline") or c.get("headline") or ocr_hl or "सीसीएसयू समाचार").strip()
                        decisions[cid] = {
                            "decision": "accept",
                            "headline": hl_safe,
                            "sentiment": "positive",
                            "category": "meaningful_event",
                            "evidence": str(spec.get("evidence") or f"Direct CCSU coverage preserved ({raw_txt[:100]})").strip(),
                            "bbox_points": [float(v) for v in b_cur],
                        }
                        print(f"[dup_guard] PRESERVED {cid} against false same-page duplicate drop", flush=True)
                        continue
                decisions[cid] = {"decision": "reject", "note": note_s}
                continue
            box = [float(v) for v in c["bbox_points"]]
            ev = str(spec.get("evidence") or "Direct CCSU coverage verified from page.").strip()
            hl = str(spec.get("headline") or c.get("headline") or cid).strip()
            if POLICY_REJECT_PAT.search(f"{hl} {ev}"):
                decisions[cid] = {"decision": "reject", "note": "Rejected by owner rule (multi-university High Court / non-CCSU placement/school sports)."}
                continue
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

    # Safety guards: neg_guard & VC recall_guard (matching agent_run.py; ONLY inspect clipped box OCR, never container/neighbour text!)
    cand_by_id = {c["id"]: c for c in cands}
    for cid, c in cand_by_id.items():
        box_txt = f"{c.get('headline') or ''} {c.get('_box_ocr') or c.get('crop_text') or ''}"
        cur = decisions.get(cid, {})
        if cur.get("decision") == "accept" and not c.get("_is_container") and NEG_WORDS.search(box_txt) and not VC_STRICT.search(box_txt):
            # Reject ONLY if cheating/protest/gherao dominates THIS clip's own text
            if re.search(r"अनुचित\s*साधन|दंड\s*सूची|हंगामा|घेराव|डिग्रियों\s*में\s*गड़बड़ी", box_txt):
                decisions[cid] = {"decision": "reject", "note": "Rejected by neg_guard (cheating/UFM/protest)."}
                print(f"[neg_guard] REJECT {cid}", flush=True)
        elif cur.get("decision") != "accept" and not c.get("_is_container") and not NEG_WORDS.search(box_txt) and (
            VC_STRICT.search(box_txt) or (re.search(r"जन\s*भवन|जनभवन|राजभवन", box_txt) and CCSU_TOKENS.search(box_txt))
        ):
            decisions[cid] = {
                "decision": "accept",
                "headline": str(c.get("headline") or cid).strip(),
                "sentiment": "positive",
                "category": "meaningful_event",
                "evidence": f"VC / Raj Bhavan direct CCSU coverage: {box_txt[:140]}",
                "bbox_points": list(c["bbox_points"]),
            }
            print(f"[recall_guard] RESTORE VC/RajBhavan story {cid}", flush=True)

    return decisions


def audit_rejected_candidates(work_dir: Path, date_str: str, decisions: dict) -> bool:
    """Double-check rejected/omitted candidates so no genuine positive/neutral CCSU story is lost."""
    run_dir = work_dir / "runs" / date_str
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    cand_by_id = {c["id"]: c for c in man.get("candidates", [])}

    rejected = [
        (cid, cand_by_id[cid], decisions[cid])
        for cid in sorted(decisions)
        if decisions[cid].get("decision") == "reject" and cid in cand_by_id
    ]
    # Check omitted candidates first, then only candidates whose OCR actually mentions CCSU/VC/RajBhavan
    rejected.sort(key=lambda x: (0 if "Omitted" in str(x[2].get("note") or "") else 1, x[0]))
    rejected = [
        x for x in rejected
        if "Omitted" in str(x[2].get("note") or "")
        or CCSU_TOKENS.search(f"{x[1].get('headline') or ''} {x[1].get('crop_text') or ''} {x[1].get('context_text') or ''}")
        or VC_STRICT.search(f"{x[1].get('headline') or ''} {x[1].get('crop_text') or ''} {x[1].get('context_text') or ''}")
    ]
    if not rejected:
        return False

    # Fast optional Groq text pre-triage: skip obvious UFM/protest/High-Court/placement rejects before Vision calls
    text_candidates = [x for x in rejected if "Omitted" not in str(x[2].get("note") or "") and len(f"{x[1].get('headline') or ''} {x[1].get('_box_ocr') or x[1].get('crop_text') or ''}") >= 70]
    if text_candidates and groq_api_key():
        t_lines = [
            f"{x[0]} | reason={x[2].get('note','')[:70]} | text={(x[1].get('headline') or '')} {(x[1].get('_box_ocr') or x[1].get('crop_text') or '')[:220]}"
            for x in text_candidates
        ]
        gresp = call_groq_text_json(
            f"""Check these rejected CCSU newspaper items. Return JSON {{"confirm_reject": ["<id>", ...]}} ONLY for items that are CLEARLY non-CCSU (High Court लॉ पाठ्यक्रम, placement drive, protest/gherao, UFM cheating). Leave anything possibly positive CCSU OUT of confirm_reject.
{chr(10).join(t_lines)}"""
        )
        confirmed = set(gresp.get("confirm_reject") or []) if isinstance(gresp, dict) else set()
        if confirmed:
            rejected = [x for x in rejected if x[0] not in confirmed]
            if not rejected:
                return False

    changed = False
    for b_start in range(0, len(rejected), 5):
        batch = rejected[b_start:b_start + 5]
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
            f"""Re-check these REJECTED/OMITTED candidates. Were ANY genuine positive/neutral DIRECT CCSU stories wrongly rejected?
MUST RESTORE IF MISSED:
- VC Prof. Sangeeta Shukla or CCSU at Raj Bhavan / Jan Bhavan (जन भवन / जनभवन योगाभ्यास)
- CCSU student/community initiatives (मतदाता बनने को प्रेरित करेगा विवि, सड़क सुरक्षा रैली)
- CCSU exams/centers/practicals/minority colleges (विषम सेमेस्टर परीक्षाओं, 188 केंद्रों, कॉलेज बताएंगे अल्पसंख्यक दर्जा)
- CCSU inter-collegiate sports (`अंतर महाविद्यालय` / एथलेटिक्स मेरठ कॉलेज)
- Larger complete headline+photo stories (e.g. जनवाणी इंटर कालेजिएट, जनवाणी सड़क सुरक्षा) — NEVER reject because Inext/Amar Ujala covered it or a small sub-column existed!
DO NOT restore: protests/gherao, cheating/UFM lists, degree complaints, general High Court rulings ("लॉ पाठ्यक्रम..."), or non-CCSU placement/school news (Q-Spiders, JMSIT, शहर 30s, PGM, बास्केटबॉल समीर).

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
            if POLICY_REJECT_PAT.search(f"{hl} {ev} {c.get('_box_ocr') or ''} {c.get('crop_text') or ''}"):
                continue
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
    """Run agent_tools mechanical pipeline: snap, trim, 2x verify/split, edgeguard, negguard, then 1 rebuild."""
    print("[mechanical] running snap + trim...", flush=True)
    AT.cmd_snap(date_str, dry=False)
    AT.cmd_trim(date_str, dry=False)

    for rnd in range(1, 3):
        print(f"[mechanical] trim+verify round {rnd}/2...", flush=True)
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

    print("[mechanical] running edgeguard + negguard...", flush=True)
    AT.cmd_edgeguard(date_str)
    AT.cmd_negguard(date_str)
    _refine_accepted_crops_with_ocr(work_dir, date_str, rebuild=False)
    _dedup_contained_clips(work_dir, date_str, rebuild=False)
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


def _dedup_contained_clips(work_dir: Path, date_str: str, rebuild: bool = True) -> None:
    """Reject small single-column fragments already >=72% contained inside a larger accepted clip on the same page."""
    run_dir = work_dir / "runs" / date_str
    decs_now = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    dup_rejects = {}
    acc_items = [
        (k, v, AT.parse_id(k))
        for k, v in decs_now.items()
        if v.get("decision") == "accept" and not str(k).startswith("page:") and isinstance(v.get("bbox_points"), list) and len(v["bbox_points"]) == 4
    ]
    for cid_a, da, (pa, sa, pga) in acc_items:
        ba = da["bbox_points"]
        area_a = max(1.0, (ba[2] - ba[0]) * (ba[3] - ba[1]))
        for cid_b, db, (pb, sb, pgb) in acc_items:
            if cid_a == cid_b or (pa, sa, pga) != (pb, sb, pgb):
                continue
            bb = db["bbox_points"]
            area_b = max(1.0, (bb[2] - bb[0]) * (bb[3] - bb[1]))
            if area_a < area_b:
                ix0, iy0 = max(ba[0], bb[0]), max(ba[1], bb[1])
                ix1, iy1 = min(ba[2], bb[2]), min(ba[3], bb[3])
                if ix1 > ix0 and iy1 > iy0 and ((ix1 - ix0) * (iy1 - iy0)) / area_a >= 0.72:
                    dup_rejects[cid_a] = {"decision": "reject", "note": f"Contained inside multi-column CCSU clip {cid_b}"}
                    print(f"[dedup] contained clip {cid_a} inside {cid_b}", flush=True)
                    break
    if dup_rejects:
        apply_decisions(work_dir, date_str, dup_rejects, "contained_dedup.json")
        if rebuild:
            rebuild_offline(work_dir, date_str)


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

For EACH clip, inspect its FOUR EDGES CAREFULLY:
1. "drop": Drop id ONLY if the ENTIRE clip has NO valid CCSU story (e.g. purely school award, purely general High Court ruling across UP universities "लॉ पाठ्यक्रम", purely ad/protest/UFM). CRITICAL: NEVER drop a valid CCSU story just because an unrelated neighbour story/column is beside it — USE "trim_pct" instead! NEVER drop for cross-newspaper similarity!
2. "trim_pct": DO NOT trim if the top edge already starts cleanly with this story's own bold Hindi headline or white margin! Return tight [L_pct, T_pct, R_pct, B_pct] ONLY when you clearly see a DIFFERENT unrelated fragment or banner on an edge — e.g. a colored section banner ("city sports", "my city") above the headline, cut-off top/bottom text or stub from ANOTHER story ("खेल डायरी", separated by a thin horizontal rule or smaller body font), a newspaper masthead/date header ("दैनिक जनवाणी..."), printer CMYK color bars at bottom, or a side neighbour column ("बास्केटबॉल समीर...", "शहर 30s"). NEVER chop off this story's own headline!
3. "missing_headline": ONLY list an id if its ORIGINAL clip already lacked a bold headline above its body text (starts directly with dateline "मेरठ।", "• जनवाणी संवाददाता", or body sentences with NO bold title)!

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
            d_cur = decs.get(cid, {})
            hl_ev = f"{d_cur.get('headline', '')} {(d_cur.get('selection_review') or {}).get('evidence', '')}"
            reason_s = str(d_item.get("reason") or "")
            if VC_STRICT.search(hl_ev) or re.search(r"जन\s*भवन|जनभवन|राजभवन", hl_ev):
                continue
            if CCSU_TOKENS.search(hl_ev) and re.search(
                r"half|side|right|left|adjacent|neighbour|neighbor|beside|portion|part|column|split|बास्केटबॉल|top|bottom|fragment|other story",
                reason_s,
                re.I,
            ):
                if cid not in [x[0] for x in fix_ids]:
                    fix_ids.append((cid, f"SPLIT_NEIGHBOUR_FROM_CCSU: {reason_s[:60]}"))
                print(f"[pass2_crops] PROTECT {cid} from drop -> route to Pass 3 split ({reason_s[:70]})", flush=True)
                continue
            rejects[cid] = {"decision": "reject", "note": f"Pass-2 clip audit: {reason_s[:100]}"}
            print(f"[pass2_crops] DROP {cid}: {rejects[cid]['note']}", flush=True)

        missing_hl_set = {x for x in (resp.get("missing_headline") or []) if x in valid_ids}
        for cid, pcts in (resp.get("trim_pct") or {}).items():
            if cid not in valid_ids or cid in rejects:
                continue
            if not (isinstance(pcts, list) and len(pcts) == 4):
                continue
            lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in pcts]
            # Prevent self-contradictory top trims that chop off this story's own headline
            if tp > 3.0 and cid in missing_hl_set:
                tp = 0.0
                missing_hl_set.discard(cid)
            if (rp - lp) < 25 or (bp - tp) < 20 or (lp <= 1 and tp <= 1 and rp >= 99 and bp >= 99):
                continue
            d = decs[cid]
            x0, y0, x1, y1 = d["bbox_points"]
            w_pt, h_pt = x1 - x0, y1 - y0
            # Guard: never allow weak Vision calls to chop continuous body columns on left/right edges!
            pub_p, sec_p, pg_p = AT.parse_id(cid)
            pwords = AT.ocr_words(date_str, pub_p, sec_p, pg_p) or [] if pub_p else []
            neigh_guard_pat = re.compile(r"बास्केटबॉल|एनबीए|समीर|शहर\s*30|PGM|निविदा|टेंडर|प्रदूषण|MANOHAR|RMLIMS|LOHIA|असफलता", re.I)
            if pwords and lp > 2.0:
                cut_l = x0 + w_pt * lp / 100.0
                l_words = [w for w in pwords if x0 <= w["bbox"][0] and w["bbox"][2] <= cut_l and y0 <= w["bbox"][1] <= y1]
                if len(l_words) >= 6 and not any(neigh_guard_pat.search(str(w.get("text") or "")) for w in l_words):
                    lp = 0.0
            if pwords and rp < 98.0:
                cut_r = x0 + w_pt * rp / 100.0
                r_words = [w for w in pwords if cut_r <= w["bbox"][0] and w["bbox"][2] <= x1 and y0 <= w["bbox"][1] <= y1]
                if len(r_words) >= 6 and not any(neigh_guard_pat.search(str(w.get("text") or "")) for w in r_words):
                    rp = 100.0
            if (rp - lp) < 25 or (bp - tp) < 20 or (lp <= 1 and tp <= 1 and rp >= 99 and bp >= 99):
                continue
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

        for cid in sorted(missing_hl_set):
            if cid not in rejects and cid not in [x[0] for x in fix_ids]:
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
                if ((b[2] - b[0]) * (b[3] - b[1])) > 0.45 * max(1.0, pw0 * ph0):
                    fix_ids.append((cid, "Clip covers >45% of page — tighten around ONLY this CCSU story"))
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
- Include its full headline, all belonging columns, and belonging photo; NEVER include neighbouring unrelated ads or school stories!
- If this story is rectangular, return `"pct": [L_pct, T_pct, R_pct, B_pct]`.
- If this story is L-shaped or T-shaped (a wide banner headline spanning right across columns above a box belonging to another story), ALSO return `"parts_pct": [[L,T,R,B], ...]` (top headline strip first, then columns left-to-right in reading order) covering ONLY this story's clean rectangles!
Return JSON: {{"pct": [L_pct, T_pct, R_pct, B_pct], "parts_pct": [[L, T, R, B], ...]}}""",
                [img],
            )
            pct = fix_resp.get("pct") if isinstance(fix_resp, dict) else None
            parts_pct = fix_resp.get("parts_pct") if isinstance(fix_resp, dict) else None
            rw, rh = reg[2] - reg[0], reg[3] - reg[1]

            def _map_pct(p):
                lp, tp, rp, bp = [max(0.0, min(100.0, float(v))) for v in p]
                return [round(reg[0] + rw * lp / 100.0, 1), round(reg[1] + rh * tp / 100.0, 1), round(reg[0] + rw * rp / 100.0, 1), round(reg[1] + rh * bp / 100.0, 1)]

            if isinstance(pct, list) and len(pct) == 4:
                box = _map_pct(pct)
                box[3] = min(box[3], min(ph, b[3] + 25.0))
                if not is_missing_hl:
                    box[0] = max(box[0], max(0.0, b[0] - 20.0))
                    box[2] = min(box[2], min(pw, b[2] + 20.0))
                if (box[2] - box[0]) >= 30 and (box[3] - box[1]) >= 25 and _box_overlap(box, b) >= 0.20:
                    old_area = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
                    new_area = (box[2] - box[0]) * (box[3] - box[1])
                    if not parts_pct and new_area < 0.70 * old_area and ((box[2] - box[0]) < 105.0 or (box[3] - box[1]) < 90.0):
                        print(f"[pass3_fix] skip over-tight sliver shrink for {cid}: {box} vs {b}", flush=True)
                        continue
                    upd = {
                        "decision": "accept",
                        "headline": d["headline"],
                        "sentiment": (d.get("selection_review") or {}).get("sentiment", "neutral"),
                        "category": (d.get("selection_review") or {}).get("category", "other"),
                        "evidence": (d.get("selection_review") or {}).get("evidence", "Refined via percentage grid."),
                        "bbox_points": box,
                    }
                    if isinstance(parts_pct, list) and len(parts_pct) >= 2:
                        clean_parts = []
                        for sp in parts_pct:
                            if isinstance(sp, list) and len(sp) == 4:
                                mp = _map_pct(sp)
                                mp = [max(box[0], mp[0]), max(box[1], mp[1]), min(box[2], mp[2]), min(box[3], mp[3])]
                                if (mp[2] - mp[0]) >= 20 and (mp[3] - mp[1]) >= 15:
                                    clean_parts.append(mp)
                        if len(clean_parts) >= 2:
                            upd["bbox_points"], clean_parts = _union_parts_box(clean_parts, pw, ph)
                            upd["parts_points"] = clean_parts
                            upd["parts_layout"] = "reading_order"
                            widths = [p[2] - p[0] for p in clean_parts[1:]]
                            upd["parts_width_points"] = round(max(widths) if widths else (upd["bbox_points"][2] - upd["bbox_points"][0]), 1)
                    ruler_updates[cid] = upd
        if ruler_updates:
            apply_decisions(work_dir, date_str, ruler_updates, "pass3_fixes.json")
            AT.cmd_trim(date_str, dry=False)
            AT.cmd_edgeguard(date_str)
            rebuild_offline(work_dir, date_str)
            _dedup_contained_clips(work_dir, date_str)

    AT.cmd_edgeguard(date_str)
    _refine_accepted_crops_with_ocr(work_dir, date_str)


def _union_parts_box(parts: list[list[float]], pw: float, ph: float) -> tuple[list[float], list[list[float]]]:
    """Clamp every part inside [0..pw, 0..ph] and return exact enclosing bbox_points union."""
    clean = [
        [
            round(max(0.0, min(pw, float(p[0]))), 1),
            round(max(0.0, min(ph, float(p[1]))), 1),
            round(max(0.0, min(pw, float(p[2]))), 1),
            round(max(0.0, min(ph, float(p[3]))), 1),
        ]
        for p in parts
    ]
    union = [
        round(min(p[0] for p in clean), 1),
        round(min(p[1] for p in clean), 1),
        round(max(p[2] for p in clean), 1),
        round(max(p[3] for p in clean), 1),
    ]
    return union, clean


def _refine_accepted_crops_with_ocr(work_dir: Path, date_str: str, rebuild: bool = True) -> None:
    """Deterministic OCR+PDF geometry safety net:
    1. Shrink any remaining >30% whole-page container (e.g. Jagran p6 जन भवन) around its CCSU+photo cluster.
    2. Clamp out unrelated right-side/bottom neighbour stories (e.g. बास्केटबॉल समीर, असफलताओं से सीखना).
    3. Re-attach cut-off bold headline lines immediately above clips starting with a dateline/partial header.
    """
    run_dir = work_dir / "runs" / date_str
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    updates = {}

    for cid, d in list(decs.items()):
        if d.get("decision") != "accept" or str(cid).startswith("page:"):
            continue
        pub, sec, pg = AT.parse_id(cid)
        b = list(d.get("bbox_points") or [])
        if not pub or len(b) != 4:
            continue
        pdf_p = _pdf_path_for(work_dir, date_str, pub, pg)
        words = AT.ocr_words(date_str, pub, sec, pg) or []
        if not pdf_p.exists() or not words:
            continue
        with pymupdf.open(pdf_p) as doc:
            pw, ph = float(doc[0].rect.width), float(doc[0].rect.height)
            imgs_info = doc[0].get_image_info(xrefs=False)

        hl = str(d.get("headline") or "")
        orig_b = list(b)
        changed = False
        new_parts = None
        attached_photo = False

        # 1. True half/whole-page (>=48%) container -> isolate positive CCSU cluster + touching photo using WORD coords
        #    (keep 30-45% multi-column banner+photo stories like jagran-p22 sports intact)
        if ((b[2] - b[0]) * (b[3] - b[1])) > 0.48 * max(1.0, pw * ph):
            anchor_word_pat = re.compile(r"जनभवन|राजभवन|योगाभ्यास|संगीता|सी\.?सी\.?एस\.?यू|सीसीएसयू", re.I)
            whits = [
                w["bbox"]
                for w in words
                if b[0] <= w["bbox"][0] and w["bbox"][2] <= b[2] and b[1] <= w["bbox"][1] and w["bbox"][3] <= b[3]
                and anchor_word_pat.search(str(w.get("text") or ""))
            ]
            if whits:
                best_x = sorted(h[0] for h in whits)[len(whits) // 2]
                best_y = sorted(h[1] for h in whits)[len(whits) // 2]
                cluster_w = [
                    w["bbox"] for w in words
                    if (best_x - 160) <= w["bbox"][0] <= (best_x + 205)
                    and (best_y - 240) <= w["bbox"][1] <= (best_y + 230)
                ]
                col_x0 = max(0.0, best_x - 20)
                col_x1 = min(pw, best_x + 225)
                top_y = max(0.0, best_y - 45)
                bot_y = min(ph, best_y + 235)
                if cluster_w:
                    col_x0 = max(0.0, min(w[0] for w in cluster_w if w[0] >= best_x - 30) - 8)
                    col_x1 = min(pw, min(best_x + 225, max(w[2] for w in cluster_w if w[2] <= best_x + 230) + 6))
                    bot_y = min(ph, max(w[3] for w in cluster_w if w[0] >= col_x0 and w[2] <= col_x1 and w[1] <= best_y + 240) + 6)
                for inf in imgs_info:
                    ib = inf.get("bbox")
                    if not ib or len(ib) != 4:
                        continue
                    iw, ih = ib[2] - ib[0], ib[3] - ib[1]
                    if iw < 55 or ih < 45 or (iw > pw * 0.70 and ih > ph * 0.70):
                        continue
                    if min(col_x1 + 25, ib[2]) - max(col_x0 - 25, ib[0]) > 0.5 * iw and ib[1] >= best_y - 250 and ib[3] <= bot_y + 40:
                        top_y = min(top_y, ib[1] - 6)
                        col_x0 = min(col_x0, ib[0] - 8)
                        col_x1 = min(col_x1, ib[2] + 4) if iw >= 180 else max(col_x1, ib[2] + 4)
                cand_box = [round(max(0.0, col_x0), 1), round(max(0.0, top_y), 1), round(min(pw, col_x1), 1), round(min(ph, bot_y), 1)]
                if 80 <= (cand_box[2] - cand_box[0]) and 80 <= (cand_box[3] - cand_box[1]) and ((cand_box[2] - cand_box[0]) * (cand_box[3] - cand_box[1])) < 0.25 * pw * ph:
                    b = cand_box
                    changed = True
                    print(f"[ocr_refine] shrunk container {cid} -> {b}", flush=True)

        # 2. Clamp right-side / bottom unrelated neighbour boxes (Basketball / Asafalta / PGM / RMLIMS)
        box_w, box_h = b[2] - b[0], b[3] - b[1]
        neigh_r = [
            w["bbox"][0]
            for w in words
            if b[0] + 0.42 * box_w <= w["bbox"][0] <= b[2]
            and b[1] + 50 <= w["bbox"][1] <= b[3]
            and re.search(r"बास्केटबॉल|एनबीए|ऑल\s*स्टार|समीर|शहर\s*30|PGM", str(w.get("text") or ""), re.I)
        ]
        if neigh_r:
            cut_x = round(min(neigh_r) - 6.0, 1)
            if cut_x - b[0] >= 180.0:
                ny_min = min(
                    w["bbox"][1] for w in words
                    if cut_x <= w["bbox"][0] <= b[2] and b[1] <= w["bbox"][1] <= b[3]
                    and re.search(r"बास्केटबॉल|एनबीए|ऑल\s*स्टार|समीर|शहर\s*30|PGM", str(w.get("text") or ""), re.I)
                )
                hl_words_top = [w["bbox"] for w in words if b[0] <= w["bbox"][0] and w["bbox"][2] <= b[2] + 15 and b[1] <= w["bbox"][1] <= b[1] + 95 and w["bbox"][3] < ny_min - 4]
                max_hl_r = max((w[2] for w in hl_words_top), default=cut_x)
                hl_row_b = max((w[3] for w in hl_words_top if w[2] > cut_x + 15), default=0.0)
                if max_hl_r > cut_x + 30 and hl_row_b > b[1] + 15 and hl_row_b < ny_min - 3:
                    new_parts = [
                        [b[0], b[1], min(pw, max(b[2], max_hl_r + 6.0)), hl_row_b + 3.0],
                        [b[0], hl_row_b + 4.0, cut_x, b[3]],
                    ]
                else:
                    b[2] = cut_x
                changed = True
                print(f"[ocr_refine] clamped right neighbour {cid} R -> {cut_x} (banner_parts={bool(new_parts)})", flush=True)

        # 2b. Strip orphan top tail sliver directly above bold headline
        hl_tokens = [w for w in re.findall(r"[\u0900-\u097F]{3,}", hl) if w not in ("विश्वविद्यालय", "चौधरी", "सीसीएसयू", "छात्रों")][:4]
        if len(hl_tokens) >= 2:
            top_lines = AT.text_lines(words, [b[0], b[1], b[2], min(b[3], b[1] + 85)])
            hl_hit_y = [l[0] for l in top_lines if sum(1 for t in hl_tokens if t in l[4]) >= 1]
            if hl_hit_y:
                first_hl_y = min(hl_hit_y)
                if 12.0 <= (first_hl_y - b[1]) <= 68.0:
                    junk_above = [l for l in top_lines if l[1] <= first_hl_y - 2.0]
                    junk_txt = " ".join(l[4] for l in junk_above)
                    if junk_above and re.search(r"मौजूद\s*रहे|तक\s*चलेंगे|जरूरी\s*है|प्रक्रिया|समझाई|प्राचार्य|दक्षता|डॉ\.\s*सुशील|अपेक्षा\s*चौधरी", junk_txt):
                        new_t = round(max(l[1] for l in junk_above) + 2.0, 1)
                        if new_t > b[1] + 8.0 and new_t < first_hl_y + 4.0:
                            b[1] = new_t
                            changed = True
                            print(f"[ocr_refine] stripped top tail sliver {cid} T -> {new_t}", flush=True)

        neigh_b = [
            w["bbox"][1]
            for w in words
            if b[0] <= w["bbox"][0] <= b[2]
            and b[1] + 0.65 * box_h <= w["bbox"][1] <= b[3]
            and re.search(r"असफलता|सीखना\s*जरूरी|टेंडर|निविदा|खेल\s*डायरी|MANOHAR|RMLIMS|LOHIA", str(w.get("text") or ""), re.I)
        ]
        if neigh_b:
            cut_y = round(min(neigh_b) - 5.0, 1)
            if cut_y - b[1] >= 120.0:
                b[3] = cut_y
                changed = True
                print(f"[ocr_refine] clamped bottom neighbour {cid} B -> {cut_y}", flush=True)

        # 2d. Deterministically trim saturated yellow/orange section banner bars ("city sports" / "my city") at top
        #     and CMYK registration circle footers at bottom of rendered clip
        sel_png = run_dir / "selected" / f"{cid}.png"
        if not new_parts and sel_png.exists() and (b[3] - b[1]) >= 140.0:
            try:
                with Image.open(sel_png) as sim:
                    sarr = np.asarray(sim.convert("RGB"))
                sh_px, sw_px = sarr.shape[:2]
                pt_per_px_y = (orig_b[3] - orig_b[1]) / max(1, sh_px)
                # Top banner check: bright orange/yellow band (R>170, G>90, B<90) in upper 22% with clean white gap below
                top_lim = min(sh_px, int(sh_px * 0.24))
                if top_lim > 25:
                    oy = (sarr[:top_lim, :, 0] > 165) & (sarr[:top_lim, :, 1] > 85) & (sarr[:top_lim, :, 2] < 95)
                    oy_frac = oy.mean(axis=1)
                    band_rows = np.where(oy_frac > 0.35)[0]
                    if len(band_rows) >= 12:
                        band_bot = int(band_rows.max())
                        wgap = [y for y in range(band_bot + 1, min(sh_px - 40, band_bot + 26)) if sarr[y].min() >= 230]
                        if wgap:
                            top_ocr = " ".join(
                                str(w.get("text") or "")
                                for w in words
                                if orig_b[0] <= w["bbox"][0] <= orig_b[2]
                                and orig_b[1] <= w["bbox"][1] <= orig_b[1] + (wgap[-1] * pt_per_px_y)
                            )
                            if re.search(r"sports|city|सिटी|लाइव|डायरी", top_ocr, re.I) or oy_frac[band_rows].mean() > 0.50:
                                cand_t = round(orig_b[1] + wgap[-1] * pt_per_px_y, 1)
                                if orig_b[3] - cand_t >= 110.0 and cand_t > b[1]:
                                    b[1] = cand_t
                                    changed = True
                                    print(f"[ocr_refine] stripped top colored banner {cid} T -> {cand_t}", flush=True)
                # Bottom CMYK rainbow circle strip check (last 10% of clip after pure white row)
                bot_start = max(int(sh_px * 0.86), 0)
                chroma = sarr[bot_start:].max(axis=2).astype(int) - sarr[bot_start:].min(axis=2).astype(int)
                c_rows = np.where((chroma > 70).mean(axis=1) > 0.08)[0]
                if len(c_rows) >= 6:
                    c_top = bot_start + int(c_rows.min())
                    wgap_b = [y for y in range(max(bot_start - 30, c_top - 30), c_top) if sarr[y].min() >= 230]
                    if wgap_b:
                        cand_b = round(orig_b[1] + wgap_b[0] * pt_per_px_y, 1)
                        if cand_b - b[1] >= 120.0 and cand_b < b[3]:
                            b[3] = cand_b
                            changed = True
                            print(f"[ocr_refine] stripped bottom CMYK bar {cid} B -> {cand_b}", flush=True)
            except Exception:
                pass

        # 2c. Lock width of 2-col embedded-photo VC/RajBhavan stories so edgeguard/VERIFY never bleeds right into Col 3 ads
        if not new_parts and re.search(r"जन\s*भवन|जनभवन|राजभवन|योगाभ्यास", f"{hl} {d.get('note', '')}"):
            for inf in imgs_info:
                ib = inf.get("bbox")
                if not ib or len(ib) != 4:
                    continue
                iw, ih = ib[2] - ib[0], ib[3] - ib[1]
                if 170 <= iw <= pw * 0.40 and ih >= 80 and ib[0] >= b[0] - 12 and ib[1] >= b[1] - 12 and ib[3] <= b[3] + 15:
                    if b[2] > ib[2] + 25.0:
                        b[2] = round(min(pw, ib[2] + 4.0), 1)
                        changed = True
                        print(f"[ocr_refine] locked photo-column right edge {cid} R -> {b[2]}", flush=True)
                    break

        # 3b. Include an unowned embedded news photograph directly above a rally/event text column BEFORE headline check
        if not new_parts and re.search(r"रैली|जागरूकता|योगाभ्यास|जन\s*भवन", f"{hl} {d.get('note', '')}"):
            for inf in imgs_info:
                ib = inf.get("bbox")
                if not ib or len(ib) != 4:
                    continue
                iw, ih = ib[2] - ib[0], ib[3] - ib[1]
                if iw < 80 or ih < 60 or iw > pw * 0.45 or ih > ph * 0.45:
                    continue
                if ib[0] <= b[2] + 15 and ib[2] >= b[0] - 10 and 20.0 <= (b[1] - ib[1]) <= 230.0 and ib[3] >= b[1] - 35.0:
                    cap_txt = " ".join(l[4] for l in AT.text_lines(words, [max(0.0, ib[0] - 6), ib[1], min(pw, ib[2] + 6), b[1] + 15]))
                    if re.search(r"रैली|सड़क|सुरक्षा|चरण\s*सिंह|विश्वविद्यालय|सीसीएसयू|योगाभ्यास", cap_txt):
                        new_x0 = round(min(b[0], max(0.0, ib[0] - 2.0)), 1)
                        new_y0 = round(max(0.0, ib[1] - 4.0), 1)
                        new_x1 = round(min(pw, max(b[2], min(ib[2], b[0] + 220.0))), 1)
                        if new_y0 < b[1] - 20.0:
                            b = [new_x0, new_y0, new_x1, round(b[3], 1)]
                            changed = True
                            attached_photo = True
                            print(f"[ocr_refine] attached top photo to {cid} -> {b}", flush=True)
                            break

        # 3. Re-attach cut-off bold headline immediately above dateline/partial header (skip if photo header already attached)
        if not attached_photo and not new_parts and len(hl_tokens) >= 2:
            top_txt = " ".join(l[4] for l in AT.text_lines(words, [b[0], b[1], b[2], min(b[3], b[1] + 42)]))
            matched_in_top = sum(1 for t in hl_tokens if t in top_txt)
            if matched_in_top < max(2, len(hl_tokens) - 1):
                right_reach = min(pw, b[2] + (580.0 if (b[2] - b[0]) < 180.0 else 150.0))
                above_lines = AT.text_lines(words, [max(0.0, b[0] - 8), max(0.0, b[1] - 105), right_reach, b[1] + 8])
                hl_lines = [l for l in above_lines if sum(1 for t in hl_tokens if t in l[4]) >= 2 and l[0] < b[1] - 4 and l[2] < b[2] - 10]
                if hl_lines:
                    hy0 = round(max(0.0, min(l[0] for l in hl_lines) - 5.0), 1)
                    hx1 = round(min(pw, max(b[2], max(l[3] for l in hl_lines) + 5.0)), 1)
                    if 6.0 <= (b[1] - hy0) <= 100.0:
                        if hx1 > b[2] + 35.0:
                            new_parts = [
                                [b[0], hy0, hx1, b[1] - 2.0],
                                [b[0], b[1], b[2], b[3]],
                            ]
                        else:
                            b[1] = hy0
                        changed = True
                        print(f"[ocr_refine] expanded top headline {cid} T -> {hy0} (R={b[2]})", flush=True)

        # 4. Recover sliced multi-column continuation when agent_tools region_cap blocked edge_fix (e.g. amarujala-ghaziabad 89x75)
        if not new_parts:
            try:
                ef_box, ef_notes = AT.edge_fix(words, b, region=None)
            except Exception:
                ef_box, ef_notes = b, []
            if ef_notes and ef_box != b and (ef_box[2] - b[2] >= 12.0 or b[0] - ef_box[0] >= 12.0):
                dx = max(0.0, ef_box[2] - b[2]) + max(0.0, b[0] - ef_box[0])
                ef_area = (ef_box[2] - ef_box[0]) * (ef_box[3] - ef_box[1])
                if dx <= 155.0 and ef_area <= 0.32 * max(1.0, pw * ph) and not AT.find_second_story(words, ef_box):
                    hits_distinct_peer = any(
                        pid != cid
                        and pd.get("decision") == "accept"
                        and not str(pid).startswith("page:")
                        and AT.parse_id(pid) == (pub, sec, pg)
                        and isinstance(pd.get("bbox_points"), list)
                        and len(pd["bbox_points"]) == 4
                        and _box_overlap(ef_box, pd["bbox_points"]) >= 0.35
                        and _box_overlap(b, pd["bbox_points"]) < 0.25
                        for pid, pd in decs.items()
                    )
                    extra_txt = " ".join(
                        str(w.get("text") or "")
                        for w in words
                        if ef_box[0] <= w["bbox"][0] <= ef_box[2] and ef_box[1] <= w["bbox"][1] <= ef_box[3]
                        and not (b[0] <= w["bbox"][0] and w["bbox"][2] <= b[2])
                    )
                    if not hits_distinct_peer and not POLICY_REJECT_PAT.search(extra_txt) and not NEG_WORDS.search(extra_txt):
                        b = [round(ef_box[0], 1), round(ef_box[1], 1), round(ef_box[2], 1), round(ef_box[3], 1)]
                        changed = True
                        print(f"[ocr_refine] healed sliced column edge {cid} -> {b} ({'; '.join(ef_notes)})", flush=True)

        if changed and (b != orig_b or new_parts):
            if new_parts:
                b, new_parts = _union_parts_box(new_parts, pw, ph)
            upd = {
                "decision": "accept",
                "headline": hl,
                "sentiment": (d.get("selection_review") or {}).get("sentiment", "neutral"),
                "category": (d.get("selection_review") or {}).get("category", "other"),
                "evidence": (d.get("selection_review") or {}).get("evidence", "Refined via deterministic OCR/PDF geometry."),
                "bbox_points": b,
            }
            if new_parts:
                upd["parts_points"] = new_parts
                upd["parts_layout"] = "reading_order"
                upd["parts_width_points"] = round(new_parts[1][2] - new_parts[1][0], 1)
            updates[cid] = upd

    if updates:
        apply_decisions(work_dir, date_str, updates, "ocr_refine.json")
        AT.cmd_trim(date_str, dry=False)
        if rebuild:
            _dedup_contained_clips(work_dir, date_str, rebuild=False)
            rebuild_offline(work_dir, date_str)
    elif rebuild:
        _dedup_contained_clips(work_dir, date_str, rebuild=True)


def _pdf_raster_flags(work_dir: Path, date_str: str, cid: str, bbox: list[float] | None) -> tuple[bool, bool, bool]:
    """Return (is_full_page_scan, has_large_photo_raster, has_any_raster_inside_clip)."""
    if not bbox or len(bbox) != 4:
        return False, False, False
    pub, _, pg = AT.parse_id(cid)
    if not pub or not pg:
        return False, False, False
    pdf_p = _pdf_path_for(work_dir, date_str, pub, pg)
    if not pdf_p.exists():
        return False, False, False
    is_full_scan, has_large, has_any = False, False, False
    try:
        with pymupdf.open(pdf_p) as doc:
            page = doc[0]
            pw, ph = float(page.rect.width), float(page.rect.height)
            for info in page.get_image_info(xrefs=False):
                ib = info.get("bbox")
                if not ib or len(ib) != 4:
                    continue
                iw, ih = ib[2] - ib[0], ib[3] - ib[1]
                if iw <= 0 or ih <= 0:
                    continue
                if iw > pw * 0.70 and ih > ph * 0.70:
                    is_full_scan = True
                    continue
                if iw < 26 or ih < 26 or (iw / ih) > 5.0 or (ih / iw) > 5.0:
                    continue
                ix0, iy0 = max(bbox[0], ib[0]), max(bbox[1], ib[1])
                ix1, iy1 = min(bbox[2], ib[2]), min(bbox[3], ib[3])
                if ix1 > ix0 and iy1 > iy0:
                    frac = ((ix1 - ix0) * (iy1 - iy0)) / (iw * ih)
                    if frac >= 0.45:
                        has_any = True
                        if iw >= 50 and ih >= 42 and (iw / ih) <= 4.5 and (ih / iw) <= 4.5 and frac >= 0.50:
                            has_large = True
    except Exception:
        pass
    return is_full_scan, has_large, has_any


def detect_photos_for_accepted(work_dir: Path, date_str: str) -> list[str]:
    """Tag VC priority ('vc:<id>') and real photographs ('<id>' / '-<id>') in photo-force.json."""
    run_dir = work_dir / "runs" / date_str
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    accepted = []
    for cid, d in sorted(decs.items()):
        if d.get("decision") == "accept" and not str(cid).startswith("page:"):
            p = run_dir / "selected" / f"{cid}.png"
            if p.exists():
                sr = d.get("selection_review") or {}
                txt = f"{d.get('headline', '')} {sr.get('evidence', '')}"
                accepted.append((cid, p, d.get("headline", ""), txt, d.get("bbox_points")))
    if not accepted:
        return []

    force_entries, photo_ids = [], []
    for i in range(0, len(accepted), 4):
        batch = accepted[i:i + 4]
        imgs, lines = [], []
        for idx, (cid, p, hl, _, _) in enumerate(batch, 1):
            with Image.open(p) as raw:
                imgs.append(raw.convert("RGB"))
            lines.append(f"#{idx} id={cid} | {hl[:70]}")
        resp = call_gemini_json(
            f"""For each cropped CCSU article #1..#{len(batch)}:
- "photo": true ONLY if it contains a real news photograph (people/event/campus — NOT just text or newspaper masthead/logo).
- "vc": true ONLY if the story's MAIN subject/headline is CCSU Vice-Chancellor Prof. Sangeeta Shukla (कुलपति प्रो. संगीता शुक्ला) herself or a Raj Bhavan / Jan Bhavan (जन भवन / राजभवन) event — DO NOT mark routine campus seminars, lectures, or workshops ("व्याख्यान", "संगोष्ठी", "सेमिनार", "कार्यशाला") where VC only gave opening remarks as vc:true!
{chr(10).join(lines)}
Return JSON: {{"photo": {{"<id>": true}}, "vc": {{"<id>": true}}}}""",
            imgs,
        )
        pmap = (resp.get("photo") if isinstance(resp, dict) else {}) or {}
        vmap = (resp.get("vc") if isinstance(resp, dict) else {}) or {}
        for cid, _, hl_only, txt, bbox in batch:
            is_scan, has_large_raster, has_any_raster = _pdf_raster_flags(work_dir, date_str, cid, bbox)
            has_photo = bool(has_large_raster or (bool(pmap.get(cid)) and (is_scan or has_any_raster)))
            is_seminar = bool(re.search(r"व्याख्यान\s*श्रृंखला|होमी\s*भाभा|संगोष्ठी|सेमिनार|कार्यशाला|विशेषज्ञों\s*ने", hl_only or ""))
            vc_strong = bool(VC_STRICT.search(hl_only or "") or re.search(r"जन\s*भवन|जनभवन|राजभवन", f"{hl_only} {txt}"))
            is_vc = bool(vc_strong or (vmap.get(cid) and not is_seminar and (VC_STRICT.search(txt) or has_photo)))
            if is_vc:
                force_entries.append(f"vc:{cid}")
            if has_photo:
                photo_ids.append(cid)
                force_entries.append(cid)
            else:
                force_entries.append(f"-{cid}")

    pf_path = work_dir / "photo-force.json"
    pf_path.write_text(json.dumps(force_entries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[vc_photo] tagged {sum(1 for x in force_entries if x.startswith('vc:'))} VC + {len(photo_ids)} photo clip(s)", flush=True)
    return photo_ids


def auto_reflow_tall_reading_order(work_dir: Path, date_str: str) -> None:
    run_dir = work_dir / "runs" / date_str
    rev_path = run_dir / "collage-review.json"
    rev = json.loads(rev_path.read_text(encoding="utf-8"))
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    pf_path = work_dir / "photo-force.json"
    photo_ids = {
        x for x in (json.loads(pf_path.read_text(encoding="utf-8")) if pf_path.exists() else [])
        if not str(x).startswith("-") and not str(x).startswith("vc:")
    }
    changed = False

    for cid, art in rev.get("articles", {}).items():
        if art.get("headline_presentation"):
            continue
        is_ro = decs.get(cid, {}).get("parts_layout") == "reading_order"
        is_tall_text = (cid not in photo_ids) and not decs.get(cid, {}).get("parts_points")
        if not is_ro and not is_tall_text:
            continue
        sel_png = run_dir / "selected" / f"{cid}.png"
        if not sel_png.exists():
            continue
        im = Image.open(sel_png).convert("RGB")
        w, h = im.size
        if is_ro and h <= max(2200, w * 2.0):
            continue
        if (not is_ro) and h <= w * 1.45:
            continue
        arr = np.asarray(im.convert("L"))
        white = arr.min(axis=1) >= 220
        bands, s = [], None
        for y, is_w in enumerate(white):
            if is_w and s is None:
                s = y
            elif not is_w and s is not None:
                if y - s >= (10 if is_ro else 6):
                    bands.append((s, y - 1, (s + y - 1) // 2))
                s = None
        top_gaps = [b for b in bands if 35 < b[2] < min(420, int(h * 0.24))]
        if not top_gaps:
            continue
        body_start_y = max(top_gaps, key=lambda b: b[1] - b[0])[2]
        # Collect distinct headline line rectangles inside 0..body_start_y (so headline_card straightens them by shirorekha)
        hl_lines = []
        ls = None
        for y in range(0, body_start_y - 2):
            has_ink = bool(arr[y].min() < 205)
            if has_ink and ls is None:
                ls = y
            elif not has_ink and ls is not None:
                if y - ls >= 10:
                    hl_lines.append([0, ls, w, y])
                ls = None
        if ls is not None and (body_start_y - 2 - ls) >= 10:
            hl_lines.append([0, ls, w, body_start_y - 2])
        if not hl_lines or (not is_ro and len(hl_lines) > 4):
            continue
        ncols = 2 if h < w * 2.8 else 3
        targets = [body_start_y + (h - body_start_y) * i / ncols for i in range(1, ncols)]
        splits = []
        for t in targets:
            cand = min((b[2] for b in bands if body_start_y + 50 < b[2] < h - 50), key=lambda y: abs(y - t), default=None)
            if cand and cand not in splits:
                splits.append(cand)
        splits.sort()
        if not splits:
            continue
        hp = {
            "reviewed": True,
            "note": "Auto-reflowed tall column into balanced columns with straight headline.",
            "lines_pixels": hl_lines,
            "body_start_y": body_start_y,
            "scale": min(2.0, max(1.05, len(hl_lines) * 0.65)) if len(hl_lines) > 1 else min(2.2, max(1.15, ncols * 0.85)),
            "body_split_ys": splits,
            "spacing_pixels": 12,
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
        sp_env = dict(
            os.environ,
            PYTHONUTF8="1",
            PYTHONIOENCODING="utf-8",
            PHOTO_ROWS="1",
            UNIFORM="1",
            EVEN_FIRST="1",
            PHOTO_AREA_FIRST="1",
        )
        sp_res = subprocess.run(sp_cmd, cwd=PIPELINE, env=sp_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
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
        decs_fg = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
        pf_set = set(json.loads(pf_path.read_text(encoding="utf-8"))) if pf_path.exists() else set()
        fg_rejects = {}
        for r in rem_list:
            if not isinstance(r, dict):
                continue
            cid = r.get("id")
            issue = str(r.get("issue") or "")
            if cid not in valid_ids:
                continue
            d_item = decs_fg.get(cid, {})
            hl_ev = f"{d_item.get('headline', '')} {(d_item.get('selection_review') or {}).get('evidence', '')}"
            if f"vc:{cid}" in pf_set or VC_STRICT.search(hl_ev) or re.search(r"जन\s*भवन|जनभवन|राजभवन", hl_ev):
                print(f"[final_gate] PROTECT VC/RajBhavan clip {cid} from {issue} removal", flush=True)
                continue
            if issue == "not_ccsu" and CCSU_TOKENS.search(hl_ev) and not POLICY_REJECT_PAT.search(hl_ev):
                print(f"[final_gate] PROTECT verified CCSU clip {cid} from false not_ccsu drop", flush=True)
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
            mechanical_clean(work_dir, args.date)

    deterministic_ocr_ccsu_guard(work_dir, args.date)
    contact_sheet_audit_and_fix(work_dir, args.date)
    detect_photos_for_accepted(work_dir, args.date)
    pack_render_and_final_gate(work_dir, args.date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
