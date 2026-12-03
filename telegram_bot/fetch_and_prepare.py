"""Download today's page PDFs from ccsuautomation.beforelive.in (/api/archive/<date>/zip/pages),
set up a local collage run folder, and run offline OCR preparation.

Usage:
    python fetch_and_prepare.py                  # today (IST)
    python fetch_and_prepare.py --date 2026-12-03
    python fetch_and_prepare.py --zip path/to/pages.zip --date 2026-12-03
"""
import argparse
from datetime import datetime
import getpass
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from zoneinfo import ZoneInfo

BOT_DIR = Path(__file__).resolve().parent
ROOT = BOT_DIR.parent
PIPELINE = ROOT / "ccsu-pipeline"
PY_WIN = PIPELINE / ".venv" / "Scripts" / "python.exe"
PY_NIX = PIPELINE / ".venv" / "bin" / "python"
PY_EXE = str(PY_WIN if PY_WIN.exists() else (PY_NIX if PY_NIX.exists() else sys.executable))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, str(PIPELINE))
from ccsu_pipeline.common import EDITIONS, NAMES, edition_name, paper_name  # noqa: E402


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def default_dir_for(date_str: str) -> Path:
    d = datetime.strptime(date_str, "%Y-%m-%d")
    mon = d.strftime("%b").lower()
    return BOT_DIR / "work" / f"collage-{d.day}{mon}"


def load_credentials() -> tuple[str, str, str]:
    cfg_path = BOT_DIR / "site-sync.local.json"
    if not cfg_path.exists():
        cfg_path = ROOT / "site-sync.local.json"
    cfg = {}
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    url = (os.environ.get("CCSU_SITE_URL") or cfg.get("site_url") or "https://ccsuautomation.beforelive.in").rstrip("/")
    user = os.environ.get("CCSU_SITE_USER") or cfg.get("username") or ""
    pw = os.environ.get("CCSU_SITE_PASS") or cfg.get("password") or ""
    if not user or user == "YOUR_DASHBOARD_USERNAME":
        user = input(f"Dashboard username for {url}: ").strip()
    if not pw or pw == "YOUR_DASHBOARD_PASSWORD":
        pw = getpass.getpass(f"Dashboard password for {url}: ")
    return url, user, pw


def make_opener(base_url: str, username: str, password: str):
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/api/login",
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "CCSU-LocalSync/1.0"},
    )
    try:
        with opener.open(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if not body.get("success"):
                raise RuntimeError(f"Login rejected: {body}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Login failed ({exc.code}). Check D:\\MASTER-CCSU\\site-sync.local.json") from exc
    return opener


def download_archive_zip(base_url: str, opener, date_str: str, dest_zip: Path, index_out: Path, build_if_missing: bool) -> None:
    def get_index():
        with opener.open(f"{base_url}/api/archive/{date_str}", timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        idx = get_index()
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and build_if_missing:
            print(f"Archive missing for {date_str}; triggering /api/archive/{date_str}/build ...")
            req = urllib.request.Request(f"{base_url}/api/archive/{date_str}/build", data=b"{}", method="POST")
            with opener.open(req, timeout=300) as r:
                print(r.read().decode("utf-8"))
            idx = get_index()
        else:
            raise RuntimeError(f"No archive found on {base_url} for {date_str} (HTTP {exc.code})") from exc

    index_out.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Downloading pages.zip from {base_url}/api/archive/{date_str}/zip/pages ...")
    with opener.open(f"{base_url}/api/archive/{date_str}/zip/pages", timeout=180) as r:
        dest_zip.write_bytes(r.read())
    print(f"Saved {dest_zip} ({dest_zip.stat().st_size:,} bytes)")


def parse_archive_pdf_name(filename: str) -> tuple[str, str, int]:
    """Parse archive_day.py filenames: <pub>_p<NN>.pdf or <pub>_<section>_p<NN>.pdf."""
    stem = Path(filename).stem
    m = re.fullmatch(r"([a-z0-9-]+?)(?:_([a-z0-9-]+?))?_p(\d+)", stem)
    if not m:
        raise ValueError(f"Unrecognized archive PDF filename: {filename}")
    pub, section, page_num = m.group(1), m.group(2) or "main", int(m.group(3))
    known = set(NAMES) | set(EDITIONS)
    if pub not in known:
        raise ValueError(f"Unknown publication slug '{pub}' in {filename}")
    return pub, section, page_num


def setup_run_from_zip(zip_path: Path, date_str: str, work_dir: Path) -> None:
    raw_dir = work_dir / "raw_pages"
    cache_dir = work_dir / ".cache"
    runs_dir = work_dir / "runs"
    raw_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    runs_dir.mkdir(parents=True, exist_ok=True)

    dst_models = cache_dir / "ocr-models"
    src_models = BOT_DIR / "ocr-models"
    if not src_models.exists():
        src_models = PIPELINE / ".cache" / "ocr-models"
    if not dst_models.exists() and src_models.exists():
        shutil.copytree(src_models, dst_models)

    by_pub: dict[str, list[dict]] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir() or not info.filename.lower().endswith(".pdf"):
                continue
            fname = Path(info.filename).name
            out_pdf = raw_dir / fname
            out_pdf.write_bytes(zf.read(info))
            pub, section, page_num = parse_archive_pdf_name(fname)
            by_pub.setdefault(pub, []).append({"page": page_num, "section": section, "src": out_pdf})

    if not by_pub:
        raise RuntimeError(f"No PDF files found inside {zip_path}")

    for pub, entries in sorted(by_pub.items()):
        pdir = cache_dir / pub / date_str
        pdir.mkdir(parents=True, exist_ok=True)
        entries.sort(key=lambda x: (x["section"], x["page"]))
        pages_meta = []
        for item in entries:
            dst_pdf = pdir / f"page-{item['page']:02d}.pdf"
            shutil.copy2(item["src"], dst_pdf)
            pages_meta.append({
                "page": item["page"],
                "section": item["section"],
                "pdf": dst_pdf.name,
                "regions": [],
                "source_url": f"archive://{item['src'].name}",
                "source_page": f"archive://{item['src'].name}",
            })
        meta = {
            "publication": pub,
            "name": paper_name(pub),
            "date": date_str,
            "edition": edition_name(pub),
            "status": "collected",
            "pages": pages_meta,
        }
        (pdir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def auth_path(name: str) -> str:
        real = PIPELINE / ".auth" / f"{name}.json"
        if real.exists():
            return real.as_posix()
        dummy = work_dir / f"dummy-auth-{name}.json"
        if not dummy.exists():
            dummy.write_text("{}", encoding="utf-8")
        return dummy.as_posix()

    cfg = {
        "edition": "Meerut",
        "publications": sorted(by_pub.keys()),
        "browser_channel": "msedge",
        "request_interval_seconds": 1.5,
        "ocr_workers": min(4, max(2, os.cpu_count() or 2)),
        "cache": cache_dir.as_posix(),
        "output": runs_dir.as_posix(),
        "selection_policy": (PIPELINE / "selection-policy.json").as_posix(),
        "states": {k: auth_path(k) for k in ("hindustan", "amarujala", "jagran", "inext")},
        "amarujala_sections": ["main", "my-city"],
        "ocr_prewarm": False,
    }
    (work_dir / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    print(f"Prepared {sum(len(v) for v in by_pub.values())} page(s) across {len(by_pub)} publication(s) in {work_dir}")


def run_offline_ocr(date_str: str, work_dir: Path) -> None:
    cmd = [PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(work_dir / "config.json")]
    print("Running offline OCR scan (this can take 2-5 minutes on first run)...")
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    log_path = work_dir / "daily-ocr.log"
    with log_path.open("w", encoding="utf-8") as logf:
        proc = subprocess.run(cmd, cwd=PIPELINE, env=env, stdout=logf, stderr=subprocess.STDOUT, text=True)
    tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
    print("\n".join(tail))
    if proc.returncode not in (0, 3):
        raise RuntimeError(f"Offline OCR failed (exit {proc.returncode}). See {log_path}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch archive pages from ccsuautomation.beforelive.in and prepare local collage run.")
    ap.add_argument("--date", default=ist_today(), help="Run date YYYY-MM-DD (default: today IST)")
    ap.add_argument("--dir", help="Target collage directory (default: D:\\MASTER-CCSU\\collage-<d><mon>)")
    ap.add_argument("--zip", help="Use an already downloaded pages.zip instead of fetching from server")
    ap.add_argument("--build-archive", action="store_true", help="Call /api/archive/<date>/build if archive is missing")
    ap.add_argument("--skip-ocr", action="store_true", help="Only download and prepare cache without running OCR")
    args = ap.parse_args()

    work_dir = (Path(args.dir) if args.dir else default_dir_for(args.date)).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    zip_path = work_dir / "pages.zip"

    if args.zip:
        shutil.copy2(args.zip, zip_path)
    else:
        base_url, user, pw = load_credentials()
        opener = make_opener(base_url, user, pw)
        download_archive_zip(base_url, opener, args.date, zip_path, work_dir / "archive-index.json", args.build_archive)

    setup_run_from_zip(zip_path, args.date, work_dir)
    if not args.skip_ocr:
        run_offline_ocr(args.date, work_dir)
        sum_cmd = [PY_EXE, "quick_review.py", "summary", "--date", args.date, "--runs-dir", str(work_dir / "runs")]
        res = subprocess.run(sum_cmd, cwd=PIPELINE, capture_output=True, text=True, encoding="utf-8", errors="replace")
        (work_dir / "summary.txt").write_text(res.stdout + res.stderr, encoding="utf-8")
        print(f"Summary written to {work_dir / 'summary.txt'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
