"""Builds the ONE file for the developer: ..\\for-senior\\ccsu-server-FULL.zip = the program + the private files.
The zip holds the Claude token and the newspaper logins: send it privately (not in a group chat, not to many people).

Step 1 (same window):  claude setup-token     -> a browser opens, sign in with the company Claude account,
                                                 copy the long token it prints (starts with sk-ant-)
Step 2:                python make-server-zip.py   -> paste the token (hidden), type the WhatsApp group name

Inside the zip, folder ccsu-pipeline/:
    the program (same as build_server_zip.py makes), DEPLOY-CLAUDE.md = the developer's guide
    .env             CLAUDE_CODE_OAUTH_TOKEN + agent settings
    bot-config.json  this PC's bot settings, set for the server: scrape 06:00, post 08:00 IST, auto post on, agent = Claude
    .auth/*.json     the newspaper logins of this PC
"""
import getpass
import json
import secrets
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import build_server_zip as B  # noqa: E402

OUT = ROOT.parent / 'for-senior' / 'ccsu-server-FULL.zip'


def main():
    auth = sorted((ROOT / '.auth').glob('*.json'))
    if not auth:
        sys.exit('No newspaper logins in .auth\\ - log in to the papers on this PC first.')
    token = getpass.getpass('Paste the Claude token from "claude setup-token" (hidden), then Enter: ').strip()
    if not token.startswith('sk-ant-') or len(token) < 40:
        sys.exit('That does not look like a Claude token (it starts with sk-ant-). Run "claude setup-token" again and copy the whole line.')
    gem = getpass.getpass('Paste the Gemini API key for the free fallback (hidden, optional; just Enter to skip): ').strip()
    if gem and (len(gem) < 20 or ' ' in gem):
        sys.exit('That does not look like a Gemini API key.')
    cfg = json.loads((ROOT / 'bot-config.json').read_text(encoding='utf-8-sig'))
    group = input(f'WhatsApp group the collage is posted to [{cfg.get("groupName", "")}]: ').strip() or cfg.get('groupName', '')
    if not group:
        sys.exit('A WhatsApp group name is needed.')
    if group.lower() in ('testbot', 'test'):
        print('Note: this is the TEST group. Run again with the real group name when you go live.')
    model = input('Claude model: claude-sonnet-5-5 (default) / opus (strongest, uses limits faster) [claude-sonnet-5-5]: ').strip().lower() or 'claude-sonnet-5-5'
    if model not in ('sonnet', 'opus', 'haiku') and not model.startswith('claude-'):
        sys.exit('Model must be sonnet, opus, haiku or a full claude-... id.')
    cfg.update(groupName=group, scrapeTime='06:00', postTime='08:00', timezone='Asia/Kolkata', autoPost=True,
               requireApproval=False, pauseDate=None, agentCommand='bash run-agent.sh')
    dash = cfg.setdefault('dashboard', {})
    new_pw = None
    if str(dash.get('password', '')) in ('', 'admin', 'admin123', 'admin@123', 'password'):
        new_pw = secrets.token_urlsafe(12)
        dash['password'] = new_pw
    dash.setdefault('user', 'admin')
    dash['enabled'] = True
    dash['host'] = '0.0.0.0'
    dash.setdefault('port', 3000)
    env = '\n'.join([
        '# CCSU server settings. PRIVATE. Made by make-server-zip.py on the owner PC.',
        '# Claude login of the company account (valid about 1 year; renew with "claude setup-token").',
        f'CLAUDE_CODE_OAUTH_TOKEN={token}',
        '# Gemini (free tier) takes over when Claude runs out of tokens, or when switched on on the dashboard. Optional.',
        f'GEMINI_API_KEY={gem}' if gem else '# GEMINI_API_KEY=  (not set: no Gemini fallback)',
        '# default model when the dashboard Model is "Default": sonnet / opus / haiku',
        f'CLAUDE_MODEL={model}',
        '# most tool steps one Claude pass may take; caps token use',
        'CLAUDE_MAX_TURNS=60',
        '# strict = a collage with too much blank space is NOT posted (owner rule); warn = post it anyway',
        'GAP_CHECK=strict',
        '',
    ])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(OUT, 'w', zipfile.ZIP_DEFLATED) as z:
        n = B.write_code(z)
        B.put(z, '.env', env, 0o100600)
        B.put(z, 'bot-config.json', json.dumps(cfg, ensure_ascii=False, indent=2) + '\n', 0o100600)
        for f in auth:
            B.put(z, '.auth/' + f.name, f.read_bytes(), 0o100600)
    print(f'Written: {OUT}  ({OUT.stat().st_size / 1e6:.1f} MB: {n} program files + token + {len(auth)} newspaper login(s))')
    print(f'Group: {group} | scrape 06:00 | post 08:00 IST | Claude model: {model}')
    if new_pw:
        print(f'New dashboard password (user "{dash["user"]}"): {new_pw}   <- keep it; the old one was a default')
    print('Give this ONE file to the developer privately. Guide inside: ccsu-pipeline/DEPLOY-CLAUDE.md')


if __name__ == '__main__':
    main()
