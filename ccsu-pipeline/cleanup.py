"""Daily cleanup for the server: deletes the downloaded newspapers (cache) and, optionally, everything in runs/<date> except the final PNG.

    python cleanup.py                      # --keep-days 0 (default): clean every day, today's too
    python cleanup.py --keep-days 2        # keep the last 2 days (today and yesterday), clean older ones
    python cleanup.py --date 2026-12-01    # clean exactly one day
    python cleanup.py --dry-run            # only report what would be deleted
    python cleanup.py --runs-mode png-only --runs-keep-days 1
                                           # ALSO empty runs/<date> of finished days, keeping only runs/<date>/delivery/ (final collage.png + posted marker)

What it deletes:   <cache>/<newspaper>/<YYYY-MM-DD>/   (page PDFs/images, regions, OCR cache of that day)
With --runs-mode png-only it also deletes, inside <runs>/<date>/, everything except the delivery/ folder (decisions, clips, page previews, collage
preview ...). delivery/ stays: it holds the final collage.png, the posted.json marker the bot uses to never post a day twice, and delivery/archive/ (cut-outs and page PDFs for the dashboard page /archive).
What it NEVER touches: <cache>/ocr-models, <cache>/locks, <runs>/post-history.json, <runs>/cleanup-history.json, logins (.auth), whatsapp-login.

Safety:
- A day whose run lock is held by a live process (scraper / review still working on it) is skipped.
- With the default `--require-collage`, a day of the last two days is only cleaned when its collage exists
  (runs/<date>/delivery/collage.png); otherwise the downloads are kept so the collage can still be rebuilt.
  Older days are always cleaned. Use --no-require-collage to clean regardless.
- runs/<date> is only emptied when delivery/collage.png exists (the final PNG is safe) and the day was posted (delivery/posted.json) or is
  at least 2 days old, so a collage that is still waiting for approval or posting is never lost.

The bot (bot.js) runs this every day at the "Cache cleanup at" time set on the dashboard (default 13:00 IST).
Every run is appended to <runs>/cleanup-history.json (the dashboard shows the last one).
"""
import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
KEEP_DIRS = {'locks', 'ocr-models', 'ai-quota'}   # never treated as a newspaper folder


def resolve(base, value, default):
    p = Path(value or default)
    return p if p.is_absolute() else base / p


def lock_alive(lock):
    """True when the run lock belongs to a process that is still running."""
    try:
        pid = json.loads(lock.read_text(encoding='utf-8')).get('pid')
    except (OSError, ValueError):
        return False
    if not pid:
        return False
    try:
        if os.name == 'nt':
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))
            if h:
                ctypes.windll.kernel32.CloseHandle(h)
                return True
            return False
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def tree_size(path):
    total = 0
    for dirpath, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def main():
    ap = argparse.ArgumentParser(description='Delete the downloaded newspaper cache of finished days.')
    ap.add_argument('--config', default=str(ROOT / 'config.json'))
    ap.add_argument('--cache', help='cache folder (default: "cache" from the config)')
    ap.add_argument('--runs', help='runs/output folder (default: "output" from the config)')
    ap.add_argument('--keep-days', type=int, default=0, help='days of downloads to keep, counting today (0 = clean today too, 1 = keep only today, 2 = today and yesterday)')
    ap.add_argument('--date', help='clean exactly this day (YYYY-MM-DD)')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--runs-mode', choices=['keep', 'png-only'], default='keep', help='png-only: also empty runs/<date>, keeping only delivery/')
    ap.add_argument('--runs-keep-days', type=int, default=1, help='days of full runs/<date> to keep, counting today (default 1 = only today stays complete)')
    ap.add_argument('--no-require-collage', action='store_true', help='also clean recent days that have no collage yet')
    args = ap.parse_args()
    if args.keep_days < 0 or args.keep_days > 60:
        ap.error('--keep-days must be 0 to 60')
    if args.date and not DATE_RE.match(args.date):
        ap.error('--date must be YYYY-MM-DD')
    if args.runs_keep_days < 0 or args.runs_keep_days > 60:
        ap.error('--runs-keep-days must be 0 to 60')

    try:
        cfg = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        cfg = {}
    cache = resolve(ROOT, args.cache or cfg.get('cache'), '.cache')
    runs = resolve(ROOT, args.runs or cfg.get('output'), 'runs')
    if not cache.is_dir():
        print(f'CLEANUP nothing to do: cache folder {cache} does not exist')
        return 0

    today = datetime.now(IST).date()
    cutoff = today - timedelta(days=args.keep_days)
    freed = 0
    cleaned, skipped = {}, []
    for pub in sorted(p for p in cache.iterdir() if p.is_dir() and p.name not in KEEP_DIRS):
        for day in sorted(d for d in pub.iterdir() if d.is_dir() and DATE_RE.match(d.name)):
            if args.date and day.name != args.date:
                continue
            try:
                when = datetime.strptime(day.name, '%Y-%m-%d').date()
            except ValueError:
                continue
            if not args.date and when > cutoff:
                continue
            if lock_alive(cache / 'locks' / f'{day.name}.lock'):
                skipped.append(f'{pub.name}/{day.name}: a run for this day is still working')
                continue
            recent = (today - when).days <= 1
            if recent and not args.no_require_collage and not (runs / day.name / 'delivery' / 'collage.png').exists():
                skipped.append(f'{pub.name}/{day.name}: no collage yet, downloads kept so it can still be built')
                continue
            size = tree_size(day)
            if args.dry_run:
                print(f'CLEANUP would delete {pub.name}/{day.name} ({size / 1e6:.0f} MB)')
            else:
                try:
                    shutil.rmtree(day)
                except OSError as e:
                    skipped.append(f'{pub.name}/{day.name}: could not delete ({e})')
                    continue
            freed += size
            cleaned.setdefault(day.name, []).append(pub.name)

    # ---- runs/<date>: keep only delivery/ (final PNG + posted marker)
    runs_freed, runs_days = 0, []
    if args.runs_mode == 'png-only' and runs.is_dir():
        runs_cutoff = today - timedelta(days=args.runs_keep_days)
        for day in sorted(d for d in runs.iterdir() if d.is_dir() and DATE_RE.match(d.name)):
            if args.date and day.name != args.date:
                continue
            try:
                when = datetime.strptime(day.name, '%Y-%m-%d').date()
            except ValueError:
                continue
            if not args.date and when > runs_cutoff:
                continue
            if lock_alive(cache / 'locks' / f'{day.name}.lock'):
                skipped.append(f'runs/{day.name}: a run for this day is still working')
                continue
            delivery = day / 'delivery'
            if not (delivery / 'collage.png').exists():
                skipped.append(f'runs/{day.name}: no final collage.png, nothing deleted')
                continue
            if not (delivery / 'posted.json').exists() and (today - when).days < 2:
                skipped.append(f'runs/{day.name}: final collage not posted yet, kept')
                continue
            extra = [e for e in day.iterdir() if e.name != 'delivery']
            size = sum(tree_size(e) if e.is_dir() else e.stat().st_size for e in extra)
            if not extra:
                continue
            if args.dry_run:
                print(f'CLEANUP would empty runs/{day.name} ({size / 1e6:.0f} MB, keeps delivery/)')
            else:
                failed = False
                for e in extra:
                    try:
                        shutil.rmtree(e) if e.is_dir() else e.unlink()
                    except OSError as err:
                        skipped.append(f'runs/{day.name}/{e.name}: could not delete ({err})')
                        failed = True
                if failed:
                    continue
            runs_freed += size
            runs_days.append(day.name)

    # finished days: drop their stale run lock too
    if not args.dry_run:
        for day in cleaned:
            lock = cache / 'locks' / f'{day}.lock'
            if lock.exists() and not lock_alive(lock):
                lock.unlink(missing_ok=True)

    for s in skipped:
        print('CLEANUP skipped ' + s)
    days = sorted(cleaned)
    verb = 'would free' if args.dry_run else 'freed'
    print(f'CLEANUP {verb} {freed / 1e6:.0f} MB, {sum(len(v) for v in cleaned.values())} newspaper folder(s), days: {", ".join(days) or "none"}'
          f' (keep-days {args.keep_days}, skipped {len(skipped)})')
    if args.runs_mode == 'png-only':
        print(f'CLEANUP runs {verb} {runs_freed / 1e6:.0f} MB, {len(runs_days)} day(s) emptied (only delivery/ kept): {", ".join(runs_days) or "none"}'
              f' (runs-keep-days {args.runs_keep_days})')

    if not args.dry_run:
        history = runs / 'cleanup-history.json'
        try:
            data = json.loads(history.read_text(encoding='utf-8')) if history.exists() else []
            if not isinstance(data, list):
                data = []
        except (OSError, ValueError):
            data = []
        data.append({'at': datetime.now(IST).isoformat(timespec='seconds'), 'freedMB': round((freed + runs_freed) / 1e6), 'cacheMB': round(freed / 1e6),
                     'runsMB': round(runs_freed / 1e6), 'folders': sum(len(v) for v in cleaned.values()), 'days': days, 'runsDays': runs_days,
                     'keepDays': args.keep_days, 'runsMode': args.runs_mode, 'skipped': skipped[:10]})
        try:
            runs.mkdir(parents=True, exist_ok=True)
            history.write_text(json.dumps(data[-30:], ensure_ascii=False, indent=1), encoding='utf-8')
        except OSError:
            pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
