"""One-command editor for a local CCSU collage run: list, drop, restore, or toggle photo band,
then rebuild, re-pack, re-render, gapcheck, and approve in one shot.

Examples:
    python edit_collage.py --date 2026-12-03 --list
    python edit_collage.py --date 2026-12-03 --drop 3 7
    python edit_collage.py --date 2026-12-03 --drop "यातायात"
    python edit_collage.py --date 2026-12-03 --restore 7
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo

BOT_DIR = Path(__file__).resolve().parent
ROOT = BOT_DIR.parent
PIPELINE = ROOT / "ccsu-pipeline"
PY_WIN = PIPELINE / ".venv" / "Scripts" / "python.exe"
PY_NIX = PIPELINE / ".venv" / "bin" / "python"
PY_EXE = str(PY_WIN if PY_WIN.exists() else (PY_NIX if PY_NIX.exists() else sys.executable))
LAYOUT_CFG = PIPELINE / "collage-config.simple.json"

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def ist_today() -> str:
    return datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")


def find_work_dir(date_str: str, explicit_dir: str | None) -> Path:
    if explicit_dir:
        return Path(explicit_dir).resolve()
    d = datetime.strptime(date_str, "%Y-%m-%d")
    tag = f"collage-{d.day}{d.strftime('%b').lower()}"
    candidates = [
        BOT_DIR / "work" / tag,
        ROOT / tag,
        BOT_DIR / "work" / f"collage-{date_str}",
        ROOT / f"collage-{date_str}",
    ]
    for c in candidates:
        if (c / "runs" / date_str).exists():
            return c
    raise FileNotFoundError(f"Could not find run directory for {date_str} in {candidates}")


def load_items(run_dir: Path) -> list[dict]:
    man = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    decs = json.loads((run_dir / "decisions.json").read_text(encoding="utf-8"))
    # Sort accepted items in visual collage reading order (top-to-bottom row band, then left-to-right)
    pos_map: dict[str, tuple[int, int, str]] = {}
    cman_path = run_dir / "collage" / "manifest.json"
    if cman_path.exists():
        cman = json.loads(cman_path.read_text(encoding="utf-8"))
        for p in cman.get("layout", {}).get("placements", []):
            if p.get("type") == "article" and p.get("frame"):
                l, t, r, b = p["frame"]
                band = "Top" if t < 1800 else "Bottom"
                pos_map[p["article_id"]] = (round(t / 250), l, band)

    out = []
    for c in man.get("candidates", []):
        cid = c["id"]
        d = decs.get(cid, {})
        pos = pos_map.get(cid)
        out.append({
            "id": cid,
            "publication": c.get("publication"),
            "page": c.get("page"),
            "decision": d.get("decision", "pending"),
            "headline": d.get("headline") or c.get("headline") or "",
            "note": d.get("note") or "",
            "pos": pos[2] if pos else "",
            "_sort": (0 if d.get("decision") == "accept" else 1, pos[0] if pos else 999, pos[1] if pos else 9999, cid),
        })
    out.sort(key=lambda x: x["_sort"])
    return out


def match_targets(tokens: list[str], items: list[dict], accepted_only: bool) -> list[dict]:
    pool = [x for x in items if x["decision"] == "accept"] if accepted_only else items
    matched = []
    for tok in tokens:
        if tok.isdigit():
            idx = int(tok)
            if 1 <= idx <= len(pool):
                matched.append(pool[idx - 1])
                continue
        hits = [x for x in pool if tok == x["id"] or tok in x["id"] or (x["headline"] and tok in x["headline"])]
        if not hits:
            raise ValueError(f"No matching article for '{tok}'")
        if len(hits) > 1:
            raise ValueError(f"Ambiguous query '{tok}' matched {len(hits)} articles: {[h['id'] for h in hits]}")
        matched.append(hits[0])
    return matched


def run_step(cmd: list[str], cwd: Path = PIPELINE, ok_codes: tuple[int, ...] = (0,)) -> str:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode not in ok_codes:
        raise RuntimeError(f"Command failed (exit {r.returncode}: {' '.join(cmd)}):\n{r.stdout}\n{r.stderr}")
    return r.stdout


def rebuild_and_approve(work_dir: Path, date_str: str, preserved_hp: dict) -> None:
    run_dir = work_dir / "runs" / date_str
    cfg_path = work_dir / "config.json"
    runs_dir = work_dir / "runs"
    photo_force = work_dir / "photo-force.json"

    run_step([PY_EXE, "-m", "ccsu_pipeline", "daily", "--offline", "--date", date_str, "--config", str(cfg_path)])
    run_step([PY_EXE, "quick_review.py", "rank", "--date", date_str, "--runs-dir", str(runs_dir)])

    if preserved_hp:
        rev_path = run_dir / "collage-review.json"
        rev = json.loads(rev_path.read_text(encoding="utf-8"))
        for cid, hp_info in preserved_hp.items():
            if cid in rev.get("articles", {}):
                rev["articles"][cid]["headline_presentation"] = hp_info["hp"]
                if hp_info.get("body_text_pixels"):
                    rev["articles"][cid]["body_text_pixels"] = hp_info["body_text_pixels"]
        rev_path.write_text(json.dumps(rev, ensure_ascii=False, indent=1), encoding="utf-8")

    sp_args = [PY_EXE, "layout/simplepack.py", str(run_dir), str(LAYOUT_CFG)]
    if photo_force.exists():
        sp_args += [str(photo_force), "7"]
    sp_env = dict(
        os.environ,
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        PHOTO_ROWS="1",
        UNIFORM="1",
        EVEN_FIRST="1",
        PHOTO_AREA_FIRST="1",
    )
    sp_res = subprocess.run(sp_args, cwd=PIPELINE, env=sp_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print((sp_res.stdout or sp_res.stderr).strip())
    if sp_res.returncode != 0:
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

    col_out = run_step([PY_EXE, "-m", "ccsu_pipeline", "collage", "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG)], ok_codes=(0, 3))
    print(col_out.strip())
    gap_out = run_step([PY_EXE, "layout/gapcheck.py", str(run_dir)], ok_codes=(0, 3))
    print(gap_out.strip())

    info = json.loads(col_out.strip().splitlines()[-1])
    sha = info.get("image_sha256")
    if info.get("status") == "visual_review_required" and sha:
        app_out = run_step([
            PY_EXE, "-m", "ccsu_pipeline", "collage-approve",
            "--date", date_str, "--config", str(cfg_path), "--collage-config", str(LAYOUT_CFG),
            "--image-sha256", sha, "--note", "Updated via edit_collage.py"
        ])
        print(app_out.strip())

    d = datetime.strptime(date_str, "%Y-%m-%d")
    preview = run_dir / "collage" / "collage-preview.png"
    final_named = work_dir / f"collage-{d.day}{d.strftime('%b').lower()}-final.png"
    shutil.copy2(preview, final_named)
    shutil.copy2(preview, work_dir / f"collage-{date_str}-layout.png")
    print(f"Updated final collage: {final_named}")


def main() -> int:
    ap = argparse.ArgumentParser(description="One-command editor for daily CCSU collage.")
    ap.add_argument("--date", default=ist_today(), help="Date YYYY-MM-DD (default: today IST)")
    ap.add_argument("--dir", help="Explicit collage folder path")
    ap.add_argument("--list", action="store_true", help="List accepted and rejected stories")
    ap.add_argument("--drop", nargs="+", help="Drop accepted stories by #number, ID, or headline substring")
    ap.add_argument("--restore", nargs="+", help="Restore rejected stories by ID or headline substring")
    ap.add_argument("--photo-on", nargs="+", help="Force story into top photo band")
    ap.add_argument("--photo-off", nargs="+", help="Force story out of top photo band")
    args = ap.parse_args()

    work_dir = find_work_dir(args.date, args.dir)
    run_dir = work_dir / "runs" / args.date
    items = load_items(run_dir)

    if args.list or not any([args.drop, args.restore, args.photo_on, args.photo_off]):
        acc = [x for x in items if x["decision"] == "accept"]
        rej = [x for x in items if x["decision"] != "accept"]
        print(f"=== ACCEPTED ({len(acc)}) for {args.date} ===")
        for i, x in enumerate(acc, 1):
            print(f" {i:2d}. [{x['id']}] ({x['publication']} p.{x['page']}) {x['headline']}")
        print(f"\n=== REJECTED/OTHER ({len(rej)}) ===")
        for x in rej:
            print(f"  -  [{x['id']}] ({x['publication']} p.{x['page']}) {x['headline'] or x['note'][:80]}")
        return 0

    dec_path = run_dir / "decisions.json"
    decs = json.loads(dec_path.read_text(encoding="utf-8"))
    shutil.copy2(dec_path, run_dir / "decisions.before-edit.json")

    rev_path = run_dir / "collage-review.json"
    preserved_hp = {}
    if rev_path.exists():
        rev = json.loads(rev_path.read_text(encoding="utf-8"))
        for cid, a in rev.get("articles", {}).items():
            if a.get("headline_presentation"):
                preserved_hp[cid] = {"hp": a["headline_presentation"], "body_text_pixels": a.get("body_text_pixels")}

    if args.drop:
        targets = match_targets(args.drop, items, accepted_only=True)
        for t in targets:
            decs[t["id"]]["decision"] = "reject"
            decs[t["id"]]["note"] = "Removed via edit_collage.py"
            print(f"Dropped: {t['id']} | {t['headline']}")

    if args.restore:
        targets = match_targets(args.restore, items, accepted_only=False)
        for t in targets:
            if "selection_review" not in decs.get(t["id"], {}):
                raise RuntimeError(f"Cannot restore {t['id']}: missing prior selection_review; add via batch_decisions.json")
            decs[t["id"]]["decision"] = "accept"
            print(f"Restored: {t['id']} | {t['headline']}")

    dec_path.write_text(json.dumps(decs, ensure_ascii=False, indent=2), encoding="utf-8")

    pf_path = work_dir / "photo-force.json"
    pf = json.loads(pf_path.read_text(encoding="utf-8")) if pf_path.exists() else []
    if args.photo_on:
        for t in match_targets(args.photo_on, items, accepted_only=True):
            cid = t["id"]
            pf = [x for x in pf if x not in (cid, "-" + cid)] + [cid]
            print(f"Photo ON: {cid}")
    if args.photo_off:
        for t in match_targets(args.photo_off, items, accepted_only=True):
            cid = t["id"]
            pf = [x for x in pf if x not in (cid, "-" + cid)] + ["-" + cid]
            print(f"Photo OFF: {cid}")
    if args.photo_on or args.photo_off:
        pf_path.write_text(json.dumps(pf, ensure_ascii=False, indent=2), encoding="utf-8")

    rebuild_and_approve(work_dir, args.date, preserved_hp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
