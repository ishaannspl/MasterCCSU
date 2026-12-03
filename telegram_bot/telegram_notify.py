"""Send the finished collage PNG + numbered story list (or a status message) to Telegram.

Requires env vars: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request
import uuid
from zoneinfo import ZoneInfo

BOT_DIR = Path(__file__).resolve().parent
ROOT = BOT_DIR.parent

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def find_work_dir(date_str: str, explicit_dir: str | None) -> Path:
    if explicit_dir:
        return Path(explicit_dir).resolve()
    d = datetime.strptime(date_str, "%Y-%m-%d")
    tag = f"collage-{d.day}{d.strftime('%b').lower()}"
    cand = BOT_DIR / "work" / tag
    return cand if (cand / "runs" / date_str).exists() else (ROOT / tag)


def tg_call(token: str, method: str, data: bytes, content_type: str) -> dict:
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/{method}",
                data=data,
                headers={"Content-Type": content_type, "Connection": "close"},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(2.5 * (attempt + 1))
    raise last_err  # type: ignore[misc]


def send_text(token: str, chat_id: str, text: str) -> None:
    payload = json.dumps({"chat_id": chat_id, "text": text, "disable_web_page_preview": True}).encode("utf-8")
    tg_call(token, "sendMessage", payload, "application/json")


def send_photo(token: str, chat_id: str, photo_path: Path, caption: str) -> None:
    """Send a compressed JPEG preview (under Telegram's 10MB photo limit) plus the full-res PNG as document."""
    from PIL import Image
    import io
    buf = io.BytesIO()
    with Image.open(photo_path) as im:
        im.convert("RGB").save(buf, format="JPEG", quality=88)
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", chat_id), ("caption", caption[:1024])):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"preview.jpg\"\r\nContent-Type: image/jpeg\r\n\r\n".encode("utf-8")
        + buf.getvalue()
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    tg_call(token, "sendPhoto", b"".join(parts), f"multipart/form-data; boundary={boundary}")

    doc_boundary = uuid.uuid4().hex
    doc_parts = [
        f"--{doc_boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n".encode("utf-8"),
        f"--{doc_boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{photo_path.name}\"\r\nContent-Type: image/png\r\n\r\n".encode("utf-8")
        + photo_path.read_bytes()
        + f"\r\n--{doc_boundary}--\r\n".encode("utf-8"),
    ]
    tg_call(token, "sendDocument", b"".join(doc_parts), f"multipart/form-data; boundary={doc_boundary}")


def build_story_list(work_dir: Path, date_str: str) -> str:
    sys.path.insert(0, str(BOT_DIR))
    import edit_collage as EC
    run_dir = work_dir / "runs" / date_str
    items = EC.load_items(run_dir)
    acc = [x for x in items if x["decision"] == "accept"]
    lines = [f"CCSU Collage {date_str} — {len(acc)} stories (visual order):", ""]
    for i, x in enumerate(acc, 1):
        pos = f"[{x['pos']}] " if x.get("pos") else ""
        lines.append(f"{i}. {pos}({x['publication']} p.{x['page']}) {x['headline'] or x['id']}")
    lines += [
        "",
        "Reply kaise karein (koi bhi tareeka):",
        "1) Number se: /drop 3 7  (ya '3 7 hata do')",
        "2) Hindi/Hinglish se: 'amar ujala ki 10 december wali hata do'",
        "3) Photo/Screenshot bhej kar: news par circle karke ya crop bhejein aur caption likhein 'ye hata do'",
        "4) /restore <num>, /photo <num>, /list, /run",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=ist_today())
    ap.add_argument("--dir")
    ap.add_argument("--text", help="Send a plain status message instead of collage")
    ap.add_argument("--list-only", action="store_true")
    args = ap.parse_args()

    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    chat_id = os.environ["TELEGRAM_CHAT_ID"].strip()

    if args.text:
        send_text(token, chat_id, args.text)
        return 0

    work_dir = find_work_dir(args.date, args.dir)
    text = build_story_list(work_dir, args.date)
    if args.list_only:
        send_text(token, chat_id, text)
        return 0

    d = datetime.strptime(args.date, "%Y-%m-%d")
    final_png = work_dir / f"collage-{d.day}{d.strftime('%b').lower()}-final.png"
    if not final_png.exists():
        final_png = work_dir / "runs" / args.date / "collage" / "collage-preview.png"
    send_photo(token, chat_id, final_png, f"CCSU Collage {args.date} Ready")
    send_text(token, chat_id, text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
