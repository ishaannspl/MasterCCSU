"""Resolve a natural Hinglish Telegram message and/or screenshot/marked photo
into exact candidate IDs, then apply edit_collage.py.

Requires: GEMINI_API_KEY, TELEGRAM_BOT_TOKEN (when --photo-file-id is set).
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request
from zoneinfo import ZoneInfo

from PIL import Image

BOT_DIR = Path(__file__).resolve().parent
ROOT = BOT_DIR.parent
PIPELINE = ROOT / "ccsu-pipeline"
PY_WIN = PIPELINE / ".venv" / "Scripts" / "python.exe"
PY_NIX = PIPELINE / ".venv" / "bin" / "python"
PY_EXE = str(PY_WIN if PY_WIN.exists() else (PY_NIX if PY_NIX.exists() else sys.executable))

sys.path.insert(0, str(BOT_DIR))
import cloud_collage_runner as CCR  # noqa: E402
import edit_collage as EC  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def download_telegram_file(token: str, file_id: str) -> Image.Image:
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getFile?file_id={file_id}", timeout=30) as r:
        info = json.loads(r.read().decode("utf-8"))
    fpath = info["result"]["file_path"]
    url = f"https://api.telegram.org/file/bot{token}/{fpath}"
    with urllib.request.urlopen(url, timeout=60) as r:
        from io import BytesIO
        return Image.open(BytesIO(r.read())).convert("RGB")


def main() -> int:
    ap = argparse.ArgumentParser(description="Resolve Telegram photo/Hinglish edit into edit_collage.py call.")
    ap.add_argument("--date", default=ist_today())
    ap.add_argument("--dir")
    ap.add_argument("--instruction", required=True, help="User text or photo caption (Hindi/Hinglish/English)")
    ap.add_argument("--photo-file-id", default="", help="Telegram file_id of user's screenshot/marked collage")
    args = ap.parse_args()

    work_dir = EC.find_work_dir(args.date, args.dir)
    run_dir = work_dir / "runs" / args.date
    items = EC.load_items(run_dir)

    acc = [x for x in items if x["decision"] == "accept"]
    rej = [x for x in items if x["decision"] != "accept"]

    story_lines = ["ACCEPTED STORIES (currently in collage):"]
    for i, x in enumerate(acc, 1):
        story_lines.append(f"#{i} id={x['id']} | {x['publication']} p.{x['page']} | {x['headline']}")
    story_lines.append("\nREJECTED / REMOVED STORIES:")
    for x in rej:
        story_lines.append(f"- id={x['id']} | {x['publication']} p.{x['page']} | {x['headline'] or x['note'][:80]}")

    images: list[Image.Image] = []
    photo_note = ""
    if args.photo_file_id.strip():
        token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
        user_img = download_telegram_file(token, args.photo_file_id.strip())
        images.append(user_img)
        preview = run_dir / "collage" / "collage-preview.png"
        if preview.exists():
            images.append(Image.open(preview).convert("RGB"))
            photo_note = (
                "Image #1 is the user's attached screenshot/photo (which may show a specific clipping, "
                "or the collage with a circle/arrow/mark on a story). Image #2 is the current full collage."
            )
        else:
            photo_note = "Image #1 is the user's attached screenshot/photo showing the story they refer to."

    prompt = f"""You are helping the owner edit today's CCSU newspaper collage based on their Telegram message.
{photo_note}

USER MESSAGE: "{args.instruction}"

{chr(10).join(story_lines)}

Decide what action to take and return STRICT JSON:
{{
  "action": "drop" | "restore" | "photo_on" | "photo_off",
  "ids": ["exact_candidate_id_1", ...],
  "reason": "short Hinglish/English summary of what is being changed"
}}
Rules:
- Use "drop" when the user wants to remove/delete/hide stories ("hata do", "nikal do", "remove", "drop").
- Use "restore" when the user wants to bring back a rejected story ("wapas lao", "add back", "restore").
- Use "photo_on" when the user wants a story moved into the top photo row ("photo mein daalo", "upar karo").
- Use "photo_off" when the user wants a story moved out of the top photo row ("niche karo", "text mein daalo").
- Match ONLY exact IDs from the list above. If unsure or no match exists, return {{"action": "none", "ids": [], "reason": "Could not match story"}}."""

    res = CCR.call_gemini_json(prompt, images)
    action = str(res.get("action") or "").strip()
    ids = [str(x).strip() for x in (res.get("ids") or []) if str(x).strip()]
    reason = str(res.get("reason") or "")
    print(f"Smart edit resolved: action={action} ids={ids} reason={reason}")

    if action not in ("drop", "restore", "photo_on", "photo_off") or not ids:
        raise RuntimeError(f"Could not resolve edit request '{args.instruction}': {reason}")

    flag = {"drop": "--drop", "restore": "--restore", "photo_on": "--photo-on", "photo_off": "--photo-off"}[action]
    cmd = [PY_EXE, str(BOT_DIR / "edit_collage.py"), "--date", args.date, "--dir", str(work_dir), flag, *ids]
    proc = subprocess.run(cmd, cwd=BOT_DIR, text=True, encoding="utf-8", errors="replace")
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
