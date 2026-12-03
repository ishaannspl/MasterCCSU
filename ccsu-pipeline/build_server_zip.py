"""Builds ..\\for-senior\\ccsu-server-code.zip: the program for the Linux server, from an explicit allowlist.
No secrets (.env, .auth, bot-config.json, whatsapp-login), no runs, no caches except the OCR language files, no backups.
Shell scripts get Linux line endings and the executable bit.   usage: python build_server_zip.py"""
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT.parent / 'for-senior' / 'ccsu-server-code.zip'
TOP = 'ccsu-pipeline/'

FILES = [
    # Python program
    'agent_run.py', 'agent_tools.py', 'quick_review.py', 'prepare_review.py', 'crop_check.py', 'alias_locate.py',
    'dhara_scan.py', 'editor_background.py', 'publisher_login.py', 'amarujala_session.py', 'check-deploy.py', 'cleanup.py', 'archive_day.py', 'gemini_agent.py', 'gemini-config.json',
    'requirements.txt',
    # bot and dashboard
    'bot.js', 'dashboard.js', 'dashboard-review.js', 'dashboard-server.js', 'editor-api.js', 'agent-test.js',
    'ecosystem.config.cjs', 'package.json', 'package-lock.json',
    # settings without secrets
    'config.json', 'config.server.json', 'collage-config.json', 'collage-config.server.json', 'collage-config.simple.json',
    'selection-policy.json', 'editorial-preferences.json', 'editions-catalog.json',
    # agent prompts (the owner's rules)
    'AGENT-PASS1.md', 'AGENT-PASS2.md', 'AGENT-PASS3.md', 'AGENT-FINAL.md', 'AGENT-AUDIT-CROPS.md',
    'AGENT-AUDIT-REJECTS.md', 'AGENT-VC.md', 'AGENT-PROMPT.md',
    # scripts and docs
    'run.sh', 'run-agent.sh', 'start-linux.sh', 'server-setup.sh',
    'DEPLOY-CLAUDE.md', 'HANDOVER-FOR-SENIOR.md', 'DAILY-RUNBOOK.md', 'README.md', '.env.example', '.gitignore',
]
DIRS = {  # folder: allowed suffixes
    'ccsu_pipeline': ('.py', '.cjs'),
    'layout': ('.py',),
    'assets': ('.png', '.pdf', '.json', '.ttf', '.txt', '.svg'),
    'public': ('.html', '.js', '.css', '.png', '.svg', '.ico'),
    '.cache/ocr-models': ('.traineddata',),
}
SECRET_NAMES = {'.env', 'bot-config.json', 'auth.json'}
SECRET_PARTS = {'.auth', 'whatsapp-login', 'runs', '__pycache__', 'node_modules', '.venv'}


def collect():
    files = {}
    for name in FILES:
        p = ROOT / name
        if not p.is_file():
            sys.exit(f'missing: {name}')
        files[name] = p
    for d, suffixes in DIRS.items():
        for p in sorted((ROOT / d).rglob('*')):
            rel = p.relative_to(ROOT).as_posix()
            if p.is_file() and p.suffix.lower() in suffixes and '.bak' not in p.name and not set(Path(rel).parts) & SECRET_PARTS:
                files[rel] = p
    for rel in files:
        if Path(rel).name in SECRET_NAMES or set(Path(rel).parts) & SECRET_PARTS:
            sys.exit(f'refusing to package a private file: {rel}')
    return files


def put(z, rel, data, mode=0o100644):
    info = zipfile.ZipInfo(TOP + rel, date_time=(2026, 11, 26, 8, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = mode << 16
    z.writestr(info, data)


def write_code(z):
    """Writes the program (no secrets) into an open ZipFile; returns the number of files."""
    files = collect()
    for rel, p in sorted(files.items()):
        data = p.read_bytes()
        if rel.endswith('.sh'):
            put(z, rel, data.replace(b'\r\n', b'\n'), 0o100755)
        else:
            put(z, rel, data)
    # agent-settings.json is NOT shipped: the dashboard writes it on the server (no file = model from CLAUDE_MODEL in .env),
    # so an update never resets the model chosen on the dashboard
    for d in ('logs/', 'runs/', '.cache/locks/'):
        info = zipfile.ZipInfo(TOP + d, date_time=(2026, 11, 26, 8, 0, 0))
        info.external_attr = (0o40755 << 16) | 0x10
        z.writestr(info, b'')
    return len(files)


def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED) as z:
        n = write_code(z)
    print(f'Written: {OUT}  {n} files, {OUT.stat().st_size / 1e6:.1f} MB (code only, no secrets)')


if __name__ == '__main__':
    main()
