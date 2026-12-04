"""24/7 Telegram Polling Bot powered directly by Antigravity CLI ('agy') on VPS.

No Cloudflare Worker or public webhook URL required.
Any /run command, Hinglish instruction, or marked screenshot + caption sent to your
Telegram bot resumes today's Antigravity conversation (--conversation <id>) so
Antigravity edits, verifies, and sends back the exact updated 3332x3744 PNG.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

VPS_DIR = Path(__file__).resolve().parent
ROOT = VPS_DIR.parent
BOT_DIR = ROOT / "telegram_bot"

sys.path.insert(0, str(BOT_DIR))
sys.path.insert(0, str(VPS_DIR))
import run_daily_agy as RDA  # noqa: E402
import telegram_notify as TN  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def tg_get(token: str, method: str, timeout: int = 45) -> dict:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        headers={"Connection": "close"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def download_tg_file(token: str, file_id: str, dest_dir: Path, name_hint: str) -> Path:
    info = tg_get(token, f"getFile?file_id={file_id}", timeout=30)
    fpath = info["result"]["file_path"]
    ext = Path(fpath).suffix or ".jpg"
    dest_dir.mkdir(parents=True, exist_ok=True)
    out = dest_dir / f"{name_hint}{ext}"
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{token}/{fpath}", timeout=60) as r:
        out.write_bytes(r.read())
    return out


def handle_edit_with_agy(
    token: str,
    chat_id: str,
    date_str: str,
    instruction: str,
    uploaded_file: Path | None,
) -> None:
    work_dir = RDA.work_dir_for(date_str)
    final_png = RDA.final_png_for(work_dir, date_str)
    conv_file = work_dir / "agy_conversation.json"
    conv_id = ""
    if conv_file.exists():
        try:
            conv_id = str(json.loads(conv_file.read_text(encoding="utf-8")).get("conversation_id") or "")
        except Exception:
            pass

    attach_note = (
        f"\nUser also uploaded an attachment saved at: {uploaded_file} (read/inspect it directly)."
        if uploaded_file
        else ""
    )
    prompt = f"""Owner sent an edit instruction on Telegram for CCSU collage {date_str}:
INSTRUCTION: "{instruction}"{attach_note}

CURRENT FILES:
- Collage folder: {work_dir}
- Final collage PNG: {final_png}
- Raw downloaded PDFs: {work_dir / 'runs' / date_str / 'raw_pages'}

TASK:
1. Carry out the user's exact change cleanly (replace/re-crop/re-align headline/reorder rows/add or drop story), keeping exact size **3332 x 3744**, tight cutout padding, photo-first top rows, and readable text. Do NOT run any external cloud workflow.
2. Save updated PNG to BOTH `{final_png}` and `{work_dir / 'runs' / date_str / 'collage' / 'collage-preview.png'}`.
3. Visually inspect `{final_png}` with `read_file` to verify zero clipped text or layout flaws.
4. Reply briefly in Hinglish confirming what you fixed."""

    agy = RDA.find_agy_bin()
    cmd = [agy]
    if conv_id:
        cmd += ["--conversation", conv_id]
    cmd += [
        "-p", prompt,
        "--dangerously-skip-permissions",
        "--add-dir", str(ROOT),
        "--output-format", "json",
    ]
    model = os.environ.get("AGY_MODEL", "").strip()
    if model:
        cmd += ["--model", model]

    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 and conv_id:
        # Fallback cleanly to a fresh session if saved conversation could not resume
        cmd = [agy, "-p", prompt, "--dangerously-skip-permissions", "--add-dir", str(ROOT), "--output-format", "json"]
        if model:
            cmd += ["--model", model]
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}")[-900:]
        TN.send_text(token, chat_id, f"Edit fail ho gaya:\n{err}")
        return

    summary = proc.stdout.strip()
    new_conv_id = conv_id
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        new_conv_id = str(payload.get("conversation_id") or conv_id)
        summary = str(payload.get("response") or summary)
    except Exception:
        pass
    if new_conv_id:
        work_dir.mkdir(parents=True, exist_ok=True)
        conv_file.write_text(
            json.dumps({"date": date_str, "conversation_id": new_conv_id, "final_png": str(final_png)}, indent=2),
            encoding="utf-8",
        )

    if final_png.exists():
        TN.send_photo(token, chat_id, final_png, f"Updated CCSU Collage ({date_str})")
    if summary.strip():
        TN.send_text(token, chat_id, summary.strip()[:4000])


def main() -> int:
    RDA.load_dotenv(VPS_DIR / ".env")
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    allowed_chat = os.environ["TELEGRAM_CHAT_ID"].strip()

    # Clear any old webhook so long-polling getUpdates works cleanly without 409 Conflict
    tg_get(token, "deleteWebhook?drop_pending_updates=false", timeout=20)
    print(f"VPS Antigravity Telegram Bot started (chat={allowed_chat})", flush=True)

    offset = 0
    while True:
        try:
            res = tg_get(token, f"getUpdates?offset={offset}&timeout=30", timeout=45)
            for upd in res.get("result", []):
                offset = max(offset, upd["update_id"] + 1)
                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id") or "")
                if chat_id != allowed_chat:
                    continue

                text = (msg.get("text") or msg.get("caption") or "").strip()
                photo_id = ""
                if msg.get("photo"):
                    photo_id = msg["photo"][-1]["file_id"]
                elif msg.get("document"):
                    photo_id = msg["document"]["file_id"]

                if photo_id and not text:
                    TN.send_text(token, chat_id, 'File mil gayi! Caption likh kar dubara bhejo (jaise "amar ujala replace kro" ya "ye hata do").')
                    continue
                if not text and not photo_id:
                    continue

                if not photo_id and re.match(r"^/(help|start)\b", text, re.I):
                    TN.send_text(
                        token,
                        chat_id,
                        "VPS Antigravity Bot ready hai!\n"
                        "- /run -> aaj ka naya collage main khud bana kar bhejunga\n"
                        "- Koi bhi Hinglish message ya PDF/screenshot + caption bhejo -> main khud edit karke naya 3332x3744 PNG bhejunga!",
                    )
                    continue

                if not photo_id and re.match(r"^/run\b", text, re.I):
                    m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text)
                    date_str = m.group(1) if m else RDA.ist_today()
                    TN.send_text(token, chat_id, f"Samajh gaya! {date_str} ke pages fetch karke khud best collage bana raha hoon (2-4 min lagenge)...")
                    cmd = [RDA.py_exe(), str(VPS_DIR / "run_daily_agy.py"), "--date", date_str]
                    if "skip-fetch" in text.lower():
                        cmd.append("--skip-fetch")
                    subprocess.run(cmd, cwd=ROOT)
                    continue

                date_str = RDA.ist_today()
                work_dir = RDA.work_dir_for(date_str)
                uploaded = None
                if photo_id:
                    uploaded = download_tg_file(token, photo_id, work_dir / "telegram_uploads", f"tg_{msg.get('message_id', int(time.time()))}")

                TN.send_text(token, chat_id, "Samajh gaya! Main khud dekh kar update kar raha hoon...")
                handle_edit_with_agy(token, chat_id, date_str, text, uploaded)
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            print("Poll error:", exc, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
