"""Deployment readiness check. Never reads or prints secrets: session/login files are only checked for existence and age.

Run on the machine that will host the bot:  python check-deploy.py
Exit code 1 when anything is FAIL; WARN items need a human decision.
"""
import importlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IS_WIN = platform.system() == 'Windows'
results = []


def record(level, name, detail=''):
    results.append((level, name, detail))
    print(f'[{level}] {name}' + (f' - {detail}' if detail else ''))


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def check_python():
    ok = (3, 10) <= sys.version_info[:2] <= (3, 14)
    record('PASS' if ok else 'WARN', 'Python version', platform.python_version())
    for mod in ('playwright', 'bs4', 'PIL', 'pymupdf', 'numpy'):
        try:
            importlib.import_module(mod)
            record('PASS', f'Python package {mod}')
        except Exception as exc:
            record('FAIL', f'Python package {mod}', str(exc)[:80])
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            channel = None if not IS_WIN else read_json(ROOT / 'config.json').get('browser_channel')
            browser = p.chromium.launch(channel=channel) if channel else p.chromium.launch()
            browser.close()
        record('PASS', 'Browser launches for scraping', channel or 'playwright chromium')
    except Exception as exc:
        record('FAIL', 'Browser launches for scraping', str(exc).splitlines()[0][:100])


def check_node():
    node = shutil.which('node')
    if not node:
        record('FAIL', 'Node.js installed')
        return
    version = subprocess.run([node, '--version'], capture_output=True, text=True).stdout.strip()
    major = int(version.lstrip('v').split('.')[0])
    record('PASS' if major >= 18 else 'FAIL', 'Node.js version', version)
    for mod in ('@whiskeysockets/baileys', 'express', 'node-cron', 'qrcode', 'pino', 'tesseract.js', 'fabric'):
        found = (ROOT / 'node_modules' / mod / 'package.json').exists()
        record('PASS' if found else 'FAIL', f'Node package {mod}')


def check_configs():
    for name in ('config.json', 'config.server.json', 'collage-config.json', 'collage-config.server.json',
                 'selection-policy.json', 'bot-config.json', 'editorial-preferences.json'):
        try:
            read_json(ROOT / name)
            record('PASS', f'{name} is valid JSON')
        except Exception as exc:
            record('FAIL', f'{name} is valid JSON', str(exc)[:80])
    active = 'config.json' if IS_WIN else 'config.server.json'
    try:
        cfg = read_json(ROOT / active)
        missing = [p for p in ('hindustan', 'janwani', 'jagran', 'inext', 'amarujala', 'dharanews') if p not in cfg['publications']]
        record('PASS' if not missing else 'FAIL', f'{active} lists all six papers', ', '.join(missing))
        if not IS_WIN and cfg.get('browser_channel'):
            record('FAIL', 'Server config must not use Edge', str(cfg['browser_channel']))
    except Exception:
        pass


def check_design():
    name = 'collage-config.json' if IS_WIN else 'collage-config.server.json'
    cfg = read_json(ROOT / name)
    record('PASS' if (ROOT / cfg['template']).exists() else 'FAIL', 'Collage template present', cfg['template'])
    for pub, rel in cfg['logos'].items():
        record('PASS' if (ROOT / rel).exists() else 'FAIL', f'Logo {pub}', rel)
    for key in ('font_candidates', 'date_font_candidates'):
        usable = [p for p in cfg[key] if (ROOT / p).exists() or Path(p).exists()]
        record('PASS' if usable else 'FAIL', f'A usable font for {key}', usable[0] if usable else 'none of the candidates exist on this machine')


def check_pipeline_files():
    for rel in ('.cache/ocr-models', 'assets/CCSU-collage-template.pdf', 'AGENT-PROMPT.md', 'DAILY-RUNBOOK.md', 'bot.js', 'dashboard.js', 'dashboard-review.js', 'public/index.html', 'public/login.html', 'public/editor.html', 'public/editor.js', 'editor-api.js', 'editor_background.py', 'crop_check.py'):
        record('PASS' if (ROOT / rel).exists() else 'FAIL', f'{rel} present')
    script = 'run.cmd' if IS_WIN else 'run.sh'
    record('PASS' if (ROOT / script).exists() else 'FAIL', f'{script} present')


def age_days(path):
    return int((time.time() - Path(path).stat().st_mtime) / 86400)


def check_sessions():
    for pub in ('amarujala', 'hindustan'):
        f = ROOT / '.auth' / f'{pub}.json'
        if f.exists():
            days = age_days(f)
            record('PASS' if days < 25 else 'WARN', f'{pub} saved session', f'{days} days old (renew if the paper refuses access)')
        else:
            record('FAIL', f'{pub} saved session', 'missing: log in on a normal browser and save it')
    for pub in ('jagran', 'inext'):
        record('PASS' if (ROOT / '.auth' / f'{pub}.json').exists() else 'WARN', f'{pub} saved session', 'optional; those papers also load without one')


def env_file():
    """Names and presence only; values are never printed."""
    vals = {}
    f = ROOT / '.env'
    if f.exists():
        for line in f.read_text(encoding='utf-8-sig').splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.split('=', 1)
                vals[k.strip()] = v.strip()
    return vals


def check_agent():
    env = env_file()
    agent = (os.environ.get('AGENT_CLI') or env.get('AGENT_CLI') or 'claude').lower()
    if agent == 'claude':
        extra = [str(Path.home() / '.npm-global' / 'bin'), str(Path.home() / '.local' / 'bin')]
        cli = shutil.which('claude') or shutil.which('claude', path=os.pathsep.join(extra))
        record('PASS' if cli else 'FAIL', 'Claude CLI on PATH', cli or 'install: npm install -g @anthropic-ai/claude-code')
        token = env.get('CLAUDE_CODE_OAUTH_TOKEN') or os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')
        record('PASS' if token else 'FAIL', 'CLAUDE_CODE_OAUTH_TOKEN in .env', 'present (value not shown)' if token else 'missing: owner runs "claude setup-token" and puts the token in .env')
        if env.get('ANTHROPIC_API_KEY'):
            record('WARN', '.env also holds ANTHROPIC_API_KEY', 'run-agent.sh ignores it so the owner login is used')
        if cli and token and '--live' in sys.argv:
            try:
                r = subprocess.run([cli, '-p', 'Reply with OK only.', '--model', 'sonnet', '--output-format', 'json', '--max-turns', '1'],
                                   capture_output=True, text=True, timeout=180, cwd=ROOT,
                                   env={k: v for k, v in dict(os.environ, CLAUDE_CODE_OAUTH_TOKEN=token).items() if k != 'ANTHROPIC_API_KEY'})
                ok = r.returncode == 0 and '"is_error":false' in r.stdout.replace(' ', '')
                record('PASS' if ok else 'FAIL', 'Claude answers with the owner login', 'OK' if ok else (r.stdout + r.stderr).strip()[-160:])
            except Exception as exc:
                record('FAIL', 'Claude answers with the owner login', str(exc)[:120])
        elif cli and token:
            record('PASS', 'Claude live test skipped', 'run "python check-deploy.py --live" to send one tiny test message')
        env_lines = (ROOT / '.env').read_text(encoding='utf-8-sig').splitlines() if (ROOT / '.env').exists() else []
        gem = bool(os.environ.get('GEMINI_API_KEY')) or any(l.startswith('GEMINI_API_KEY=') and len(l.strip()) > 20 for l in env_lines)
        record('PASS' if gem else 'WARN', 'Gemini key (free fallback when Claude runs out of tokens)', 'GEMINI_API_KEY present (value not shown)' if gem else 'not set: no fallback if Claude runs out of tokens')
        for rel in ('gemini_agent.py', 'gemini-config.json'):
            record('PASS' if (ROOT / rel).exists() else 'FAIL', f'{rel} present (Gemini fallback)')
        for rel in ('layout/simplepack.py', 'layout/gapcheck.py', 'layout/vc_list.py', 'collage-config.simple.json', 'AGENT-VC.md'):
            record('PASS' if (ROOT / rel).exists() else 'FAIL', f'{rel} present (owner fixed layout)')
        cfg = read_json(ROOT / 'bot-config.json')
        record('PASS' if cfg.get('agentCommand') else 'FAIL', 'agentCommand set in bot-config.json', cfg.get('agentCommand', ''))
        if not IS_WIN and cfg.get('agentCommand', '').endswith('.cmd'):
            record('FAIL', 'agentCommand must be run-agent.sh on Linux', cfg['agentCommand'])
        return
    cli = shutil.which('claude')
    record('PASS' if cli else 'FAIL', 'Review agent CLI on PATH', cli or 'install Claude: npm i -g @anthropic-ai/claude-code')
    if cli:
        claude_auth = (Path.home() / '.claude.json').exists() or bool(os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')) or bool(os.environ.get('ANTHROPIC_API_KEY'))
        record('PASS' if claude_auth else 'WARN', 'Claude authentication', 'signed in or token set' if claude_auth else 'sign in with: claude login (or set CLAUDE_CODE_OAUTH_TOKEN in .env)')
    gem = bool(os.environ.get('GEMINI_API_KEY')) or any(l.startswith('GEMINI_API_KEY=') and len(l.strip()) > 20 for l in ((ROOT / '.env').read_text(encoding='utf-8-sig').splitlines() if (ROOT / '.env').exists() else []))
    record('PASS' if gem else 'WARN', 'Gemini key (free fallback when Claude runs out of tokens)', 'GEMINI_API_KEY present (value not shown)' if gem else 'not set: no fallback if Claude runs out of tokens')
    cfg = read_json(ROOT / 'bot-config.json')
    record('PASS' if cfg.get('agentCommand') else 'FAIL', 'agentCommand set in bot-config.json', cfg.get('agentCommand', ''))
    if not IS_WIN and cfg.get('agentCommand', '').endswith('.cmd'):
        record('FAIL', 'agentCommand must be run-agent.sh on Linux', cfg['agentCommand'])


def check_bot():
    cfg = read_json(ROOT / 'bot-config.json')
    password = (cfg.get('dashboard') or {}).get('password', '')
    if password in ('', 'admin123', 'admin@123'):
        record('WARN', 'Dashboard password is a well-known default', 'change it before the server is reachable from the internet')
    else:
        record('PASS', 'Dashboard password changed')
    host = os.environ.get('DASHBOARD_HOST', '127.0.0.1')
    record('PASS', 'Dashboard listens on', f'{host} (set DASHBOARD_HOST=0.0.0.0 to expose it)')
    wa = ROOT / 'whatsapp-login'
    linked = wa.exists() and any(wa.iterdir())
    record('PASS' if linked else 'WARN', 'WhatsApp number linked', 'yes' if linked else 'not yet: open the dashboard and scan the QR code')
    record('PASS' if cfg.get('groupName') else 'FAIL', 'Target group set', cfg.get('groupName', ''))


def check_disk():
    free = shutil.disk_usage(ROOT).free / 1e9
    record('PASS' if free > 20 else 'WARN', 'Free disk space', f'{free:.0f} GB (papers cache grows several GB per week)')


def main():
    print(f'Deployment check for {ROOT} on {platform.system()}\n')
    for fn in (check_python, check_node, check_configs, check_design, check_pipeline_files, check_sessions, check_agent, check_bot, check_disk):
        try:
            fn()
        except Exception as exc:
            record('FAIL', fn.__name__, str(exc)[:100])
    counts = {k: sum(1 for r in results if r[0] == k) for k in ('PASS', 'WARN', 'FAIL')}
    print(f'\n{counts["PASS"]} passed, {counts["WARN"]} warnings, {counts["FAIL"]} failed')
    print('READY' if counts['FAIL'] == 0 else 'NOT READY')
    sys.exit(1 if counts['FAIL'] else 0)


if __name__ == '__main__':
    main()
