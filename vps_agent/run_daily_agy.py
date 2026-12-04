"""Daily headless Antigravity CLI ('agy -p') runner for CCSU collage on Ubuntu VPS.

1. Loads credentials from vps_agent/.env
2. Fetches today's archive pages from ccsuautomation.beforelive.in (unless --skip-fetch)
3. Runs 'agy -p ... --dangerously-skip-permissions --output-format json' so Antigravity
   visually reads every PDF page, crops cleanly, packs the 3332x3744 layout, verifies
   visually with read_file, and writes collage-<d><mon>-final.png
4. Sends preview JPEG + full-res PNG document + summary to Telegram.
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo

VPS_DIR = Path(__file__).resolve().parent
ROOT = VPS_DIR.parent
PIPELINE = ROOT / "ccsu-pipeline"
BOT_DIR = ROOT / "telegram_bot"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ and v:
            os.environ[k] = v


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def work_dir_for(date_str: str) -> Path:
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return BOT_DIR / "work" / f"collage-{d.day}{d.strftime('%b').lower()}"


def final_png_for(work_dir: Path, date_str: str) -> Path:
    d = datetime.strptime(date_str, "%Y-%m-%d")
    return work_dir / f"collage-{d.day}{d.strftime('%b').lower()}-final.png"


def py_exe() -> str:
    for cand in (PIPELINE / ".venv" / "bin" / "python", PIPELINE / ".venv" / "Scripts" / "python.exe"):
        if cand.exists():
            return str(cand)
    return sys.executable


def find_agy_bin() -> str:
    env_bin = os.environ.get("AGY_BIN", "").strip()
    if env_bin and shutil.which(env_bin):
        return env_bin
    for cand in (
        Path.home() / ".local" / "bin" / "agy",
        Path("/usr/local/bin/agy"),
        Path("/usr/bin/agy"),
    ):
        if cand.exists():
            return str(cand)
    return shutil.which("agy") or "agy"


def build_daily_prompt(date_str: str, work_dir: Path, final_png: Path) -> str:
    return f"""Build today's CCSU newspaper collage for DATE={date_str} completely from the fetched PDFs.

WORKSPACE & INPUTS:
- Work folder: {work_dir}
- Raw downloaded newspaper PDFs: {work_dir / 'runs' / date_str / 'raw_pages'}
- Instructions & selection rules: {ROOT / '.agent' / 'skills' / 'daily-ccsu-collage' / 'SKILL.md'} and {PIPELINE / 'AGENT-PROMPT.md'}
- Template canvas & header/footer reference: {PIPELINE / 'assets' / 'collage-template-final.png'} (exact 3332x3744 PNG, red DD.MM.YYYY date box [2150,690,3150,880], date format {datetime.strptime(date_str, '%Y-%m-%d').strftime('%d.%m.%Y')})

STRICT QUALITY & DESIGN RULES (MUST FOLLOW):
1. Visually inspect EVERY PDF in raw_pages/ (render clean PNG previews with PyMuPDF and open with read_file) so NO genuine positive/neutral CCSU story is missed (especially Amar Ujala / Amar Ujala Ghaziabad / Hindustan / Jagran / Janwani).
2. Enforce selection policy strictly:
   - Keep cross-newspaper coverage (do NOT drop Jagran/Janwani/Hindustan/Amar Ujala for covering the same event). Only deduplicate within the same newspaper family (`amarujala` and `amarujala-ghaziabad` count as the same newspaper; keep the fuller story).
   - VC (`कुलपति प्रो. संगीता शुक्ला`) stories get highest prominence.
   - Reject cheating/UFM penalty lists (`नकल`), protests/gherao (`हंगामा`/`घेराव`), degree error complaints, tender ads (`निविदा`), and school/unrelated city briefs (`शहर 30s`).
3. Clean cutouts ONLY — ZERO sloppy bleed:
   - Do NOT include colored newspaper section header bars (`city sports`, `my city`), separated adjacent teasers (`खेल डायरी`), bottom printer CMYK circle bars (Janwani), or neighbour columns.
   - Never slice mid-character or drop headline lines.
4. Layout & Exact Output Size:
   - Output MUST be exact **3332 x 3744** pixels, saved to BOTH `{final_png}` and `{work_dir / 'runs' / date_str / 'collage' / 'collage-preview.png'}`.
   - Put image/photo stories prominently in the **top rows** (larger tiles, readable text & photos).
   - Put text-only stories in compact, tight-padding cards alongside/below (`5-10px` inner padding), reflowing tall/narrow 1-col or 2-col stories into balanced columns with shirorekha-aligned **straight 1-line headlines** when helpful so EVERY word is sharp & readable.
   - Do NOT run `telegram_notify.py` yourself — just save `{final_png}`, visually inspect `{final_png}` with `read_file` to verify zero cut text, zero leftover artifacts, and crisp readability, then return a concise numbered list of the included stories."""


def send_telegram_collage(final_png: Path, summary: str, date_str: str, work_dir: Path) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Skipping Telegram send: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing.", flush=True)
        return
    sys.path.insert(0, str(BOT_DIR))
    import telegram_notify as TN

    TN.send_photo(token, chat_id, final_png, f"CCSU Collage {date_str} Ready (Antigravity Agent)")
    try:
        dec_path = work_dir / "runs" / date_str / "decisions.json"
        if dec_path.exists():
            decs = json.loads(dec_path.read_text(encoding="utf-8"))
            acc_cnt = sum(1 for k, v in decs.items() if not str(k).startswith("page:") and v.get("decision") == "accept")
            if acc_cnt > 0:
                msg = TN.build_story_list(work_dir, date_str)
                TN.send_text(token, chat_id, msg[:4000])
                return
    except Exception:
        pass
    if summary.strip():
        footer = (
            "\n\nReply mein Hinglish likho ya screenshot bhej kar bolo "
            "(jaise: 'amar ujala wala replace kro' / 'heading straight line me kro' / '/run')."
        )
        TN.send_text(token, chat_id, (summary.strip()[:3700] + footer)[:4096])


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Antigravity CLI headless to generate daily CCSU collage.")
    ap.add_argument("--date", default=ist_today(), help="Date YYYY-MM-DD (default: today IST)")
    ap.add_argument("--dir", help="Explicit collage work directory")
    ap.add_argument("--skip-fetch", action="store_true", help="Skip downloading pages from site if already present")
    ap.add_argument("--no-telegram", action="store_true", help="Do not send final collage to Telegram")
    ap.add_argument("--print-timeout", default="900s", help="Headless agy print timeout (default: 900s)")
    args = ap.parse_args()

    load_dotenv(VPS_DIR / ".env")
    date_str = args.date
    work_dir = Path(args.dir).resolve() if args.dir else work_dir_for(date_str)
    final_png = final_png_for(work_dir, date_str)
    work_dir.mkdir(parents=True, exist_ok=True)

    if not args.skip_fetch or not (work_dir / "runs" / date_str / "raw_pages").exists():
        fetch_cmd = [
            py_exe(),
            str(BOT_DIR / "fetch_and_prepare.py"),
            "--date", date_str,
            "--dir", str(work_dir),
            "--build-archive",
        ]
        print("Fetching pages:", " ".join(fetch_cmd), flush=True)
        subprocess.run(fetch_cmd, cwd=ROOT, check=True)

    agy = find_agy_bin()
    prompt = build_daily_prompt(date_str, work_dir, final_png)
    explicit_model = os.environ.get("AGY_MODEL", "").strip()
    if not explicit_model:
        try:
            m_res = subprocess.run([agy, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
            print("Available agy models:\n" + (m_res.stdout or m_res.stderr or "")[:800], flush=True)
        except Exception:
            pass

    # On Free Tier AI Studio keys, default gemini-3.1-pro hits 429; try agy's Hydrogen/Flash model IDs cleanly
    model_candidates = (
        [explicit_model]
        if explicit_model
        else [
            "gemini-4-hydrogen-medium",
            "gemini-3.8-flash-medium",
            "gemini-3.7-flash-medium",
            "gemini-3.6-flash-medium",
            "gemini-4-neon-medium",
            "",
        ]
    )

    # Try GEMINI_API_KEY (and GEMINI_API_KEY_2 if present) or cached OAuth session
    k1 = os.environ.get("GEMINI_API_KEY", "").strip()
    k2 = os.environ.get("GEMINI_API_KEY_2", "").strip()
    key_attempts = [k for k in (k1, k2) if k] or [""]
    proc = None
    succeeded = False
    for m_name in model_candidates:
        if succeeded:
            break
        cmd_try = [
            agy,
            "-p", prompt,
            "--dangerously-skip-permissions",
            "--add-dir", str(ROOT),
            "--print-timeout", args.print_timeout,
            "--output-format", "json",
        ]
        if m_name:
            cmd_try += ["--model", m_name]
        for idx, key in enumerate(key_attempts, 1):
            env_run = dict(os.environ)
            if key:
                env_run["GEMINI_API_KEY"] = key
            print(f"Launching headless agy for {date_str} (model={m_name or 'default'}, key {idx}/{len(key_attempts)})...", flush=True)
            proc = subprocess.run(cmd_try, cwd=ROOT, env=env_run, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode == 0 and final_png.exists():
                succeeded = True
                break
            err_snip = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[-800:]
            print(f"agy attempt (model={m_name or 'default'}, key {idx}) failed: {err_snip}", file=sys.stderr, flush=True)
            if re.search(r"not recognized|unknown model|not found|invalid model|unsupported model", err_snip, re.I):
                break  # Skip remaining keys for an unrecognized model ID

    assert proc is not None
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[-1500:]
        print("agy failed:", err_msg, file=sys.stderr, flush=True)
        return proc.returncode

    conv_id = ""
    summary = proc.stdout.strip()
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        conv_id = str(payload.get("conversation_id") or "")
        summary = str(payload.get("response") or summary)
    except Exception:
        pass

    conv_file = work_dir / "agy_conversation.json"
    conv_file.write_text(
        json.dumps({"date": date_str, "conversation_id": conv_id, "final_png": str(final_png)}, indent=2),
        encoding="utf-8",
    )
    print(f"Saved conversation state -> {conv_file} (id={conv_id})", flush=True)

    if not final_png.exists():
        alt = work_dir / "runs" / date_str / "collage" / "collage-preview.png"
        if alt.exists():
            shutil.copy2(alt, final_png)
        else:
            print(f"Expected output collage not found at {final_png}", file=sys.stderr, flush=True)
            return 2

    if not args.no_telegram:
        send_telegram_collage(final_png, summary, date_str, work_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
