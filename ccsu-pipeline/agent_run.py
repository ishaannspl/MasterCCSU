"""Multi-pass review run for one date: the script does every mechanical step, the agent (Claude) only makes the judgements (few tokens).

    python agent_run.py --date 2026-11-04

 prepare (script)  -> pass 1: Claude decides every candidate from the text (+ a few pictures)       -> apply
 trim, duplicates, rebuild (waits as long as needed), crop check, uncovered-mention check, contact sheets (script)
                   -> pass 2: Claude looks at the FINISHED clips and the uncovered mentions          -> reject / list fixes
 ruler pictures of the problem spots (script)
                   -> pass 3: Claude draws the right boxes (only when pass 2 found something)         -> apply, rebuild
 VC and photo check: Claude tags VC clips and real photos (Hindustan clips have no OCR text)
 rank, fixed owner layout (layout/simplepack.py), collage, gap check, approval only when every gate passes (script)

The bot (bot.js) runs this through run-agent.cmd / run-agent.sh and then exports the approved collage.
Environment: AGENT_EFFORT (low|medium|high, default medium), AGENT_MODEL / CLAUDE_MODEL (optional Claude model: sonnet|opus|haiku|claude-...), CCSU_DATE.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import agent_tools as T  # noqa: E402

NL = chr(10)
EFFORT = os.environ.get('AGENT_EFFORT') or 'medium'
VALID_CATEGORIES = {'achievement', 'collaboration', 'community_benefit', 'meaningful_event', 'other', 'research', 'routine_notice', 'security_restriction', 'student_benefit'}
TOKENS = []


def say(msg):
    print(f'[Agent] {msg}', flush=True)


def child_env():
    env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    venv = ROOT / ('.venv/Scripts' if sys.platform == 'win32' else '.venv/bin')
    if venv.is_dir():
        env['PATH'] = str(venv) + os.pathsep + env.get('PATH', '')
    return env


def run(args, quiet=True):
    r = subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', errors='replace', env=child_env())
    return r.returncode, (r.stdout or '') + (r.stderr or '')


def pipeline(*a, collage_config=None):
    cmd = [sys.executable, '-m', 'ccsu_pipeline', *a]
    if sys.platform != 'win32' and (ROOT / 'config.server.json').exists():
        cmd += ['--config', 'config.server.json', '--collage-config', collage_config or 'collage-config.server.json']
    elif collage_config:
        cmd += ['--collage-config', collage_config]
    return run(cmd)


def last_json(text):
    for line in reversed(text.splitlines()):
        if line.strip().startswith('{') and '"status"' in line:
            try:
                return json.loads(line[line.index('{'):])
            except ValueError:
                continue
    return {}


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if sys.platform == 'win32':
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259                  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def clear_stale_lock(date):
    """A run killed half-way leaves .cache/locks/DATE.lock and the pipeline then refuses every later run of that date."""
    lock = ROOT / '.cache' / 'locks' / f'{date}.lock'
    if not lock.exists():
        return
    pid = (T.read_json(lock, {}) or {}).get('pid')
    if pid and pid_alive(pid):
        say(f'a pipeline run for {date} is still working (process {pid}); waiting for it is not possible from here, stopping.')
        raise SystemExit(4)
    lock.unlink(missing_ok=True)
    say(f'removed a stale pipeline lock for {date} (process {pid} is gone)')


# ------------------------------------------------------------------------------------------------ agent CLI
# The review agent is Claude only (the `claude` CLI, logged in with CLAUDE_CODE_OAUTH_TOKEN from .env). Every pass below calls agent_pass(),
# which gets the prompt and the pictures and runs claude_pass().
CLAUDE_MAX_TURNS = os.environ.get('CLAUDE_MAX_TURNS') or '60'
CLAUDE_TIMEOUT = int(os.environ.get('CLAUDE_PASS_TIMEOUT') or '1800')


def claude_model(name):
    """Only Claude model names are used; any other name left in agent-settings.json is ignored."""
    n = (name or '').strip()
    return n if n in ('sonnet', 'opus', 'haiku') or n.startswith('claude-') else None


def claude_pass(label, prompt, images, model=None, effort=None):
    claude = shutil.which('claude')
    if not claude:
        say('The "claude" CLI is not installed on PATH (npm install -g @anthropic-ai/claude-code).')
        return None
    model = claude_model(model) or claude_model(os.environ.get('AGENT_MODEL')) or claude_model(os.environ.get('CLAUDE_MODEL')) or 'claude-sonnet-5-5'
    if images:
        prompt += NL + NL + 'PICTURES (in this order, #1 first). Open EVERY one with the Read tool before you answer. Call Read for ALL of them in ONE turn (parallel tool calls), not one after another:' + NL
        prompt += NL.join(f'#{i + 1}: {(ROOT / img).resolve()}' for i, img in enumerate(images))
    prompt += (NL + NL + 'Rules for this run: you may only Read files and Write the OUTPUT FILE named above '
               '(path relative to ' + str(ROOT) + '). Do not run commands and do not change any other file. Reply DONE when the file is written.')
    cmd = [claude, '-p', '--model', model, '--output-format', 'json', '--max-turns', CLAUDE_MAX_TURNS,
           '--allowedTools', 'Read,Write', '--disallowedTools', 'Bash,Edit,WebFetch,WebSearch,Task',
           '--permission-mode', 'acceptEdits', '--strict-mcp-config']
    # dashboard Effort (AGENT_EFFORT from agent-settings.json); the final check passes its own effort
    eff = (effort or os.environ.get('AGENT_EFFORT') or os.environ.get('CLAUDE_EFFORT') or 'medium').strip().lower()
    if eff in ('low', 'medium', 'high'):
        cmd += ['--effort', eff]
    say(f'{label}: Claude ({model}{", effort " + eff if eff else ""}) starts ({len(images)} picture(s))')
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=ROOT, input=prompt.encode('utf-8'), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=child_env(), timeout=CLAUDE_TIMEOUT)
    except subprocess.TimeoutExpired:
        say(f'{label}: Claude did not finish in {CLAUDE_TIMEOUT} s; this pass is skipped')
        TOKENS.append((label, None))
        return None
    out = p.stdout.decode('utf-8', errors='replace')
    err = p.stderr.decode('utf-8', errors='replace')
    try:
        res = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    except ValueError:
        res = {}
    u = res.get('usage') or {}
    n = sum(int(u.get(k) or 0) for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')) or None
    TOKENS.append((label, n))
    text = str(res.get('result') or '') if res else (out + err)
    if p.returncode != 0 or res.get('is_error'):
        low = (text + err).lower()
        if any(w in low for w in ('login', 'oauth', 'unauthorized', 'invalid api key', 'authentication', 'expired')):
            say('Claude login problem: ' + (text or err).strip()[:200] + '  (make a new token on the owner PC with "claude setup-token" and put it in .env as CLAUDE_CODE_OAUTH_TOKEN)')
            block_claude('login problem: ' + (text or err).strip()[:120])
        elif any(w in low for w in ('limit', 'quota', 'credit', 'billing', 'usage')):
            say('Claude usage limit reached: ' + (text or err).strip()[:200])
            block_claude('usage limit: ' + (text or err).strip()[:120])
        else:
            say(f'{label}: Claude says: ' + (text or err).strip()[:240])
    say(f'{label}: Claude finished in {int(time.time() - t0)} s, {res.get("num_turns", "?")} turn(s), tokens used: {n if n is not None else "unknown"}')
    return text


# ------------------------------------------------------------------------------------------------ provider: Claude (default) or Gemini
# Claude is the default. Gemini (free tier, gemini_agent.py) answers when (a) the dashboard switches Claude off (agent-settings.json "provider": "gemini",
# passed as AGENT_PROVIDER), or (b) Claude has run out of tokens / its login failed and the dashboard fallback is on (AGENT_GEMINI_FALLBACK).
try:
    import gemini_agent as GA
except Exception:  # noqa: BLE001
    GA = None
STATE = {'claude_blocked': None}
STATE_FILE = ROOT / 'agent-state.json'
BLOCK_HOURS = 3     # after a usage limit the next runs skip Claude for this long (the dashboard "Claude" switch clears it)


def agent_settings():
    return T.read_json(ROOT / 'agent-settings.json', {}) or {}


def provider():
    p = (os.environ.get('AGENT_PROVIDER') or agent_settings().get('provider') or 'claude').strip().lower()
    return 'gemini' if p == 'gemini' else 'claude'


def gemini_ready():
    return bool(GA and GA.available())


def gemini_fallback_on():
    env = (os.environ.get('AGENT_GEMINI_FALLBACK') or '').strip()
    if env:
        return env != '0'
    return agent_settings().get('geminiFallback') is not False


def block_claude(reason):
    STATE['claude_blocked'] = reason
    try:
        STATE_FILE.write_text(json.dumps({'claudeBlockedUntil': time.time() + BLOCK_HOURS * 3600, 'reason': reason[:200],
                                          'at': time.strftime('%Y-%m-%d %H:%M:%S')}), encoding='utf-8')
    except OSError:
        pass


def load_claude_block():
    st = T.read_json(STATE_FILE, {}) or {}
    if st.get('claudeBlockedUntil', 0) > time.time() and provider() == 'claude':
        STATE['claude_blocked'] = st.get('reason') or 'Claude limit reached earlier'
        return True
    STATE_FILE.unlink(missing_ok=True) if st else None
    return False


def pack_sheets(label, images, per=4, cell=(1000, 1250)):
    """Claude opens every picture with its Read tool, one turn each, and every turn re-counts the whole context. So many pictures are packed
    into a few numbered sheets (the number is printed on each tile). Returns (sheet paths, note for the prompt) or (None, '') when packing is not possible."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:  # noqa: BLE001
        return None, ''
    out_dir = ROOT / '.cache' / 'packed'
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        font = ImageFont.truetype('arialbd.ttf', 46)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    safe = re.sub(r'\W+', '-', label).strip('-')
    sheets = []
    for g, start in enumerate(range(0, len(images), per)):
        chunk = images[start:start + per]
        cols = 2 if len(chunk) > 1 else 1
        rows = (len(chunk) + cols - 1) // cols
        sheet = Image.new('RGB', (cols * (cell[0] + 12) + 12, rows * (cell[1] + 72) + 12), (255, 255, 255))
        for i, img in enumerate(chunk):
            pth = Path(img)
            pth = pth if pth.is_absolute() else ROOT / pth
            with Image.open(pth) as im:
                im = im.convert('RGB')
                im.thumbnail(cell)
                x, y = 12 + (i % cols) * (cell[0] + 12), 12 + (i // cols) * (cell[1] + 72)
                sheet.paste(im, (x, y + 60))          # the number sits in its own strip above the picture, never on the text
            d = ImageDraw.Draw(sheet)
            tag = f'#{start + i + 1}'
            w = d.textlength(tag, font=font)
            d.rectangle([x, y, x + w + 16, y + 56], fill=(200, 0, 0))
            d.text((x + 8, y + 3), tag, fill=(255, 255, 255), font=font)
        f = out_dir / f'{safe}-{g + 1}.jpg'
        sheet.save(f, 'JPEG', quality=88)
        sheets.append(f)
    note = (NL + NL + f'NOTE: the {len(images)} pictures #1 to #{len(images)} are packed into {len(sheets)} sheet(s) (up to {per} per sheet). '
            'The number printed in the red box in the top-left corner of each tile is the picture number used in the LIST. Answer for every number.')
    return sheets, note


def agent_pass(label, prompt, images, model=None, effort=None, pack=0):
    if provider() == 'gemini' or STATE['claude_blocked']:
        if not gemini_ready():
            say(f'{label}: Gemini is selected but GEMINI_API_KEY is missing in .env; this pass is skipped')
            return None
        if provider() != 'gemini' and not gemini_fallback_on():
            say(f'{label}: Claude is out of tokens and the Gemini fallback is switched off on the dashboard; this pass is skipped')
            return None
        return GA.gemini_pass(label, prompt, images, say, TOKENS, effort=effort)
    c_prompt, c_images = prompt, images
    if pack and len(images) > 2:
        sheets, note = pack_sheets(label, list(images), per=pack)
        if sheets:
            c_prompt, c_images = prompt + note, sheets
            say(f'{label}: {len(images)} pictures packed into {len(sheets)} sheet(s) for Claude (fewer turns, fewer tokens)')
    text = claude_pass(label, c_prompt, c_images, model, effort)
    if STATE['claude_blocked']:
        if gemini_fallback_on() and gemini_ready():
            say(f'{label}: Claude has no tokens left ({STATE["claude_blocked"][:90]}). This pass and the rest of the run use Gemini (free limits are kept).')
            return GA.gemini_pass(label, prompt, images, say, TOKENS, effort=effort)
        say(f'{label}: Claude has no tokens left and Gemini is not available (' + ('fallback switched off' if gemini_ready() else 'no GEMINI_API_KEY') + '); pass skipped')
    return text


# ------------------------------------------------------------------------------------------------ recall safety net (no model)
# Owner rule: no positive/neutral CCSU story may be lost, and a story naming the CCSU Vice-Chancellor must never be lost. A weaker or busy model can
# reject such a story by mistake, so this script puts it back unless its own words are clearly negative.
VC_STRICT = re.compile(r'संगीता\s*शुक्ल|संगीता\s*शुक्ला|Sangeeta\s*Shukla|Sangita\s*Shukla|सीसीएसयू\s*(?:की|के|कि)?\s*कुलपति|कुलपति\s*प्रो\.?\s*संगीता|CCSU\s*(?:VC|Vice[- ]?Chancellor)', re.I)
NEG_WORDS = re.compile(r'विरोध|धरना|घोटाल|आरोप|धांधली|पेपर\s*लीक|नकल|हंगामा|उत्पीड़न|अव्यवस्था|लापरवाही|गिरफ्तार|मुकदमा|एफआईआर|खदेड़|दुर्घटना|निधन|फर्जी|अनियमितता', re.I)
KEEP_REJECT_NOTES = ('same-paper', 'auto-rejected', 'owner review', '(wrong_story)', 'duplicate')


def cand_text(c):
    return ' '.join(str(c.get(k) or '') for k in ('headline', 'crop_text', 'context_text', 'evidence'))


def recall_guard(date):
    """Re-accepts a rejected candidate that names the CCSU Vice-Chancellor and has no clearly negative word. Returns True when something changed."""
    cands = manifest_cands(date)
    held = decisions(date)
    specs = {}
    for cid, c in cands.items():
        dec = held.get(cid) or {}
        if dec.get('decision') != 'reject' or dec.get('duplicate_of'):
            continue
        note = str(dec.get('note') or '').lower()
        if any(k in note for k in KEEP_REJECT_NOTES):
            continue
        text = cand_text(c)
        if not VC_STRICT.search(text) or NEG_WORDS.search(text):
            continue
        specs[cid] = {'decision': 'accept', 'headline': str(c.get('headline') or dec.get('headline') or cid).strip() or cid,
                      'sentiment': 'positive', 'category': 'meaningful_event',
                      'evidence': 'VC safety net: the printed text names the CCSU Vice-Chancellor (Prof. Sangeeta Shukla); no negative wording found.'}
    if not specs:
        return False
    apply_specs(date, specs, 'vc-safety-net.json')
    say(f'VC safety net: {len(specs)} story(ies) naming the Vice-Chancellor were put back after the model rejected them: ' + ', '.join(k[-30:] for k in specs))
    return True



def read_out(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------ helpers
def decisions(date):
    return T.read_json(T.run_dir(date) / 'decisions.json', {}) or {}


def manifest_cands(date):
    m = T.read_json(T.run_dir(date) / 'manifest.json', {}) or {}
    return {c['id']: c for c in m.get('candidates', [])}


def apply_specs(date, specs, name):
    if not specs:
        return
    f = T.agent_dir(date) / name
    f.write_text(json.dumps(specs, ensure_ascii=False, indent=1), encoding='utf-8')
    code, out = run([sys.executable, 'quick_review.py', 'apply', '--date', date, '--file', f])
    for line in out.splitlines():
        if line.startswith('Error') or line.startswith('Warning') or line.startswith('Successfully'):
            say('apply: ' + line[:220])


try:
    from ccsu_pipeline.common import family as _family
except Exception:
    _family = lambda k: str(k).replace('-ghaziabad', '')


def has_publisher_box(cand):
    """Hindustan prints each story's own region: that box is used as it is (script tidies it), Claude never redraws it. (Jagran regions can span several pieces, so Claude still refines those inside the publisher region.)"""
    pub = str(cand.get('publication') or '')
    return bool(cand.get('bbox_points')) and _family(pub) == 'hindustan' and str(cand.get('layout_method') or '').startswith('publisher')


def remap_numbered(raw, table, cands):
    """The agent sometimes keys its answer by the table number (1, 2, 3 ...) instead of the candidate id: map those back."""
    if not isinstance(raw, dict):
        return raw
    nums = {}
    for m in re.finditer(r'^\s*(\d+)\.\s+(\S+)\s+\|', table or '', re.M):
        nums[m.group(1)] = m.group(2)
    out = {}
    for k, v in raw.items():
        ks = str(k).strip().lstrip('#')
        if ks in cands:
            out[ks] = v
        elif ks in nums and nums[ks] in cands:
            out[nums[ks]] = v
        else:
            out[k] = v
    return out


def normalise_pass1(date, raw, cands):
    """Fix the usual slips in the agent's file (unknown category, missing headline) before applying it."""
    specs, missing = {}, []
    for cid, c in cands.items():
        v = raw.get(cid)
        if not isinstance(v, dict) or v.get('decision') not in ('accept', 'reject'):
            missing.append(cid)
            continue
        if v['decision'] == 'reject':
            specs[cid] = {'decision': 'reject', 'note': str(v.get('note') or 'Rejected by the review agent')[:300]}
            continue
        head = str(v.get('headline') or c.get('headline') or '').strip() or cid
        cat = v.get('category') if v.get('category') in VALID_CATEGORIES else 'meaningful_event'
        sent = v.get('sentiment') if v.get('sentiment') in ('positive', 'neutral') else 'neutral'
        spec = {'decision': 'accept', 'headline': head, 'sentiment': sent, 'category': cat,
                'evidence': str(v.get('evidence') or 'CCSU is named as the institution behind the reported event.')[:400]}
        if isinstance(v.get('bbox_points'), list) and len(v['bbox_points']) == 4 and not has_publisher_box(c):
            spec['bbox_points'] = [float(x) for x in v['bbox_points']]
        if isinstance(v.get('parts_points'), list) and v['parts_points']:
            spec['parts_points'] = [[float(x) for x in p] for p in v['parts_points']]
        specs[cid] = spec
    return specs, missing


def rebuild(date):
    """Returns the pipeline's status dict, or None when the rebuild did not run at all (then nothing is changed)."""
    t0 = time.time()
    clear_stale_lock(date)
    code, out = pipeline('daily', '--offline', '--date', date)
    st = last_json(out)
    if not st:
        err = [l for l in out.splitlines() if l.strip()][-1:] or ['(no output)']
        say('rebuild did not run: ' + err[0][:200])
        return None
    say(f'rebuild: status {st.get("status")}, approved clips {(st.get("counts") or {}).get("approved_clips")}, {int(time.time() - t0)} s')
    try:
        fp = (T.read_json(T.run_dir(date) / 'manifest.json', {}) or {}).get('failed_pages') or []
        for p in fp:
            say(f'WARNING page failed: {p["publication"]} p{p["page"]}: {p.get("error")} (its stories are not in the collage)')
    except Exception:
        pass
    return st


def repair_failed_pages(date):
    """A box that breaks the rebuild of its page makes every clip of that page vanish. Take such decisions back so the page builds."""
    code, out = run([sys.executable, 'quick_review.py', 'check', '--date', date])
    if 'FAILED PAGE' not in out:
        return []   # clips are missing for another reason (for example the rebuild did not run): never take decisions back for that
    broken = re.findall(r'NO CLIP for accepted (\S+)', out)
    failed_pages = re.findall(r'FAILED PAGE: (\w+) page (\d+)', out)
    if not broken:
        return []
    pages = {(p, int(n)) for p, n in failed_pages}
    drop = [b for b in broken if (T.parse_id(b)[0], T.parse_id(b)[2]) in pages] or broken
    path = T.run_dir(date) / 'decisions.json'
    d = T.read_json(path, {})
    shutil.copy(path, T.agent_dir(date) / 'decisions-before-repair.json')
    respec = {}
    try:
        from ccsu_pipeline.common import page_size_points, clamp_box
        for b in drop:
            v = d.get(b) or {}
            pub, section, page = T.parse_id(b)
            if v.get('decision') == 'accept' and v.get('bbox_points') and not v.get('parts_points') and pub:
                box = clamp_box(v['bbox_points'], page_size_points(T.ROOT, date, pub, section, page))
                if [round(x, 2) for x in box] != [round(float(x), 2) for x in v['bbox_points']]:
                    sr = v.get('selection_review') or {}
                    respec[b] = {'decision': 'accept', 'headline': v.get('headline') or '', 'sentiment': sr.get('sentiment') or 'positive',
                                 'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU named as the institution.',
                                 'bbox_points': box, 'note': (v.get('note') or '') + ' (box pulled back inside the page)'}
    except Exception:
        respec = {}
    for b in drop:
        d.pop(b, None)
    path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding='utf-8')
    say(f'repair: {len(drop)} decision(s) took a page down and were taken back: ' + ', '.join(x[-12:] for x in drop))
    rebuild(date)
    if respec:
        apply_specs(date, respec, 'repair-reapply.json')
        say(f'repair: {len(respec)} of them were only past the page edge; re-applied inside the page')
        rebuild(date)
    return drop


def edge_guard(date):
    """Last safety net: an edge that slices through a column of printed words is moved back to a clean gutter."""
    rc, out = run([sys.executable, 'agent_tools.py', 'edgeguard', '--date', date])
    moved = [l for l in out.splitlines() if l.startswith('EDGEGUARD')]
    for line in moved:
        say(line[:260])
    if moved:
        rebuild(date)
    return bool(moved)


def neg_guard(date):
    """Owner rule: no negative story (cheating caught, arrest, fraud, punishment) in the collage, whatever the reviewer said."""
    rc, out = run([sys.executable, 'agent_tools.py', 'negguard', '--date', date])
    hit = [l for l in out.splitlines() if l.startswith('NEGGUARD')]
    for line in hit:
        say(line[:260])
    if hit:
        rebuild(date)
    return bool(hit)


def crop_flags(date):
    code, out = run([sys.executable, 'crop_check.py', '--date', date])
    flags = {}
    cur = None
    for line in out.splitlines():
        m = re.match(r'\[LOOK\] (\S+)', line)
        if m:
            cur = m[1]
            flags[cur] = []
        elif cur and re.match(r'\s+(HEADLINE_CUT|EDGE_CUT|UNVERIFIED_BOX|MISSING_CLIP|HEADLINE_NOT_IN_CLIP)', line):
            flags[cur].append(line.split(':')[0].strip())
    return flags


def ack_all(date, ids, note):
    flags = crop_flags(date)
    safe_ids = [i for i in ids if not any(f == 'HEADLINE_NOT_IN_CLIP' for f in flags.get(i, []))]
    for i in safe_ids:
        run([sys.executable, 'crop_check.py', '--date', date, '--ack', i, '--note', note])


def refresh_stale(date):
    """After pages were rebuilt from other PDF pages the saved decisions carry an old source hash and are ignored. Re-apply them as they are."""
    cands, d = manifest_cands(date), decisions(date)
    spec = {}
    for cid, c in cands.items():
        v = d.get(cid)
        if not v or v.get('source_sha256') == c.get('source_sha256'):
            continue
        s_ = {'decision': v['decision'], 'note': v.get('note') or 'reapplied after page remap', 'headline': v.get('headline', '')}
        if v['decision'] == 'accept':
            sr = v.get('selection_review') or {}
            s_.update(sentiment=sr.get('sentiment') or 'positive', category=sr.get('category') or 'meaningful_event', evidence=sr.get('evidence') or 'CCSU news (reapplied after page remap).', bbox_points=v.get('bbox_points'))
            if v.get('parts_points'):
                s_['parts_points'] = v['parts_points']
        spec[cid] = s_
    if spec:
        apply_specs(date, spec, 'refresh-stale.json')
        say(f'{len(spec)} earlier decision(s) re-applied after the page remap')
        rebuild(date)


def apply_manual_overrides(date, cands=None):
    overrides_file = T.run_dir(date) / 'manual-overrides.json'
    overrides = T.read_json(overrides_file, {}) or {}
    if not overrides:
        return
    if cands is None:
        cands = manifest_cands(date)
    d = decisions(date)
    specs = {}
    for cid, forced in overrides.items():
        if cid not in cands:
            continue
        c = cands[cid]
        cur_dec = d.get(cid, {}).get('decision')
        if forced == 'reject' and cur_dec != 'reject':
            specs[cid] = {'decision': 'reject', 'note': 'Rejected via dashboard manual override'}
        elif forced == 'accept' and cur_dec != 'accept':
            head = d.get(cid, {}).get('headline') or c.get('headline') or 'CCSU News Notice'
            spec = {'decision': 'accept', 'headline': head, 'sentiment': 'neutral', 'category': 'meaningful_event',
                    'evidence': 'Accepted via dashboard manual override.'}
            bbox = d.get(cid, {}).get('bbox_points') or c.get('crop_bbox_points') or c.get('bbox_points')
            if bbox:
                spec['bbox_points'] = bbox
            parts = d.get(cid, {}).get('parts_points') or c.get('parts_points')
            if parts:
                spec['parts_points'] = parts
            specs[cid] = spec
    if specs:
        say(f'applying {len(specs)} dashboard manual override(s)...')
        apply_specs(date, specs, 'manual-overrides-batch.json')


# ------------------------------------------------------------------------------------------------ the passes
def pass1(date, note):
    cands = manifest_cands(date)
    d = decisions(date)
    pending = [k for k in cands if d.get(k, {}).get('decision') in (None, 'pending')]
    if not pending:
        say('pass 1: every candidate is already decided; skipped')
        apply_manual_overrides(date, cands)
        return True
    code, out = run([sys.executable, 'prepare_review.py', '--date', date, '--light'])
    table = (T.run_dir(date) / 'prepare-table.txt').read_text(encoding='utf-8') if (T.run_dir(date) / 'prepare-table.txt').exists() else out
    images = [l.strip() for l in (T.run_dir(date) / 'prepared-images.txt').read_text(encoding='utf-8').splitlines() if l.strip()] if (T.run_dir(date) / 'prepared-images.txt').exists() else []
    outfile = T.agent_dir(date) / 'pass1.json'
    outfile.unlink(missing_ok=True)
    prompt = (ROOT / 'AGENT-PASS1.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL
    if note:
        prompt += NL + 'Extra instructions from the owner for today (they add to the rules and never relax them):' + NL + note + NL
    prompt += NL + 'CANDIDATE TABLE (pictures are attached in the order of their numbers, #1 first):' + NL + table
    text = agent_pass('pass 1', prompt, images)
    raw = read_out(outfile)
    if raw is None:
        say('pass 1 produced no decisions file (see the Claude output above); stopping.')
        return False
    raw = remap_numbered(raw, table, {k: cands[k] for k in pending})
    specs, missing = normalise_pass1(date, raw, {k: cands[k] for k in pending})
    apply_specs(date, specs, 'pass1-batch.json')
    apply_manual_overrides(date, cands)
    if missing:
        say(f'pass 1 left {len(missing)} candidate(s) undecided; they stay out of the collage: ' + ', '.join(m[-12:] for m in missing))
    return True


def mechanical(date):
    rc, out = run([sys.executable, 'agent_tools.py', 'snap', '--date', date])
    for line in out.splitlines()[:12]:
        say('snap: ' + line[:200])
    rc, out = run([sys.executable, 'agent_tools.py', 'trim', '--date', date])
    for line in out.splitlines()[:12]:
        say('trim: ' + line[:200])
    if rebuild(date) is None:
        raise SystemExit(5)
    return repair_failed_pages(date)


def clip_table(date, flags):
    acc = T.accepted(date)
    sheets = T.read_json(T.agent_dir(date) / 'sheets.json', {}) or {}
    order = sheets.get('order') or list(acc)
    lines = []
    for i, k in enumerate(order, 1):
        v = acc.get(k) or {}
        sr = v.get('selection_review') or {}
        pub, section, page = T.parse_id(k)
        lines.append(f'#{i} {k} | {pub} p{page} | {(v.get("headline") or "")[:70]} | {sr.get("sentiment", "")}' + (f' | script flags: {",".join(flags[k])}' if k in flags else ''))
    return order, NL.join(lines)


def pass2(date):
    flags = crop_flags(date)
    rc, out = run([sys.executable, 'agent_tools.py', 'sheets', '--date', date])
    rc, cov = run([sys.executable, 'agent_tools.py', 'coverage', '--date', date])
    order, table = clip_table(date, flags)
    sheets = (T.read_json(T.agent_dir(date) / 'sheets.json', {}) or {}).get('sheets') or []
    if not order:
        say('pass 2: no accepted clips to check')
        return {}, order, flags
    outfile = T.agent_dir(date) / 'pass2.json'
    outfile.unlink(missing_ok=True)
    prompt = (ROOT / 'AGENT-PASS2.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL
    prompt += NL + 'CLIP TABLE (#n = position on the contact sheets):' + NL + table + NL
    prompt += NL + 'UNCOVERED CCSU MENTIONS (coverage list):' + NL + cov + NL
    agent_pass('pass 2', prompt, sheets)
    res = read_out(outfile)
    if res is None:
        say('pass 2 produced no file; the clips are used as they are (crop-check flags stay open).')
        return {}, order, flags
    return res, order, flags


def pass3(date, items):
    """items: list of dicts {kind, id, carrier, region, headline, note}. Returns True when fixes were applied."""
    cm = manifest_cands(date)
    kept = [it for it in items if it.get('kind') == 'RECOVER' or not has_publisher_box(cm.get(it['id']) or {})]
    if len(kept) != len(items):
        say(f'pass 3: {len(items) - len(kept)} box(es) from the publisher are kept as printed (not redrawn by Claude)')
    items = kept
    if not items:
        return False
    images, parts = [], []
    for n, it in enumerate(items, 1):
        pub, section, page = T.parse_id(it['id'])
        region = it['region']
        img = T.ruler_image(date, pub, section, page, region)
        if img is None:
            continue
        p = T.agent_dir(date) / f'p3-{n}.jpg'
        img.convert('RGB').save(p, quality=82)
        images.append(p.relative_to(ROOT))
        lines = []
        words = T.ocr_words(date, pub, section, page)
        if words:
            for y0, y1, x0, x1, t in T.text_lines(words, region)[:34]:
                lines.append(f'  y {y0:.0f}-{y1:.0f} x {x0:.0f}-{x1:.0f} | {t[:60]}')
        parts.append(f'ITEM {n} [{it["kind"]}] id to use: {it["id"]}  ({pub} page {page})' + NL + f'  picture #{len(images)} shows page points x {region[0]:.0f}-{region[2]:.0f}, y {region[1]:.0f}-{region[3]:.0f}' + NL
                     + (f'  current box: {it["box"]}' + NL if it.get('box') else '') + (f'  problem: {it["note"]}' + NL if it.get('note') else '')
                     + (f'  story: {it["headline"]}' + NL if it.get('headline') else '') + (NL.join(lines) + NL if lines else '  (no OCR lines for this page)' + NL))
    outfile = T.agent_dir(date) / 'pass3.json'
    outfile.unlink(missing_ok=True)
    prompt = (ROOT / 'AGENT-PASS3.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL + NL + NL.join(parts)
    agent_pass('pass 3', prompt, images)
    res = read_out(outfile)
    if not res or not isinstance(res.get('fixes'), list):
        say('pass 3 produced no boxes; those items stay as they are.')
        return False
    d = decisions(date)
    specs = {}
    for f in res['fixes']:
        cid = f.get('id')
        if cid not in d:
            continue
        if f.get('reject'):
            specs[cid] = {'decision': 'reject', 'note': str(f.get('note') or 'Rejected in the visual check')[:300]}
            continue
        old = d[cid]
        sr = old.get('selection_review') or {}
        spec = {'decision': 'accept', 'headline': str(f.get('headline') or old.get('headline') or cid), 'sentiment': sr.get('sentiment') or 'neutral',
                'category': sr.get('category') or 'meaningful_event', 'evidence': sr.get('evidence') or 'CCSU is named as the institution behind the reported story (box set in the visual check).'}
        if isinstance(f.get('bbox_points'), list) and len(f['bbox_points']) == 4:
            raw_box = [float(x) for x in f['bbox_points']]
            pub, section, page = T.parse_id(cid)
            words = T.ocr_words(date, pub, section, page) if pub else None
            cand = manifest_cands(date).get(cid, {})
            h_text = str(f.get('headline') or old.get('headline') or cand.get('headline') or '')
            s_text = cand.get('text') or ''
            snapped = T.snap_box_to_text(words, headline=h_text, story_text=s_text, rough_box=raw_box, margin=3.0) if words else raw_box
            spec['bbox_points'] = snapped
            ob = old.get('bbox_points')
            if old.get('decision') == 'accept' and ob:
                a_old = max(1.0, (ob[2] - ob[0]) * (ob[3] - ob[1]))
                a_new = max(1.0, (snapped[2] - snapped[0]) * (snapped[3] - snapped[1]))
                if not (0.75 <= a_new / a_old <= 1.3):
                    say(f'pass 3: new box for {cid[-30:]} changes the clip size by {a_new / a_old:.2f}x: kept the earlier box')
                    continue
        if isinstance(f.get('parts_points'), list) and f['parts_points']:
            spec['parts_points'] = [[float(x) for x in p] for p in f['parts_points']]
        if old.get('decision') == 'reject' and spec.get('bbox_points'):
            # a story recovered from a reject must name CCSU inside its own box (the page-level alias match is not enough)
            pub2, section2, page2 = T.parse_id(cid)
            words2 = T.ocr_words(date, pub2, section2, page2) if pub2 else None
            bx = spec['bbox_points']
            inside = ' '.join(w['text'] for w in (words2 or []) if bx[0] - 2 <= (w['bbox'][0] + w['bbox'][2]) / 2 <= bx[2] + 2 and bx[1] - 2 <= (w['bbox'][1] + w['bbox'][3]) / 2 <= bx[3] + 2)
            if words2 and not re.search(r'सीसीएसयू|चौधरी\s*चरण\s*सिंह\s*वि|सी\.?सी\.?एस\.?यू|CCSU|संगीता\s*शुक्ल', inside, re.I):
                say(f'pass 3: {cid[-30:]} recovered but its own text never names CCSU: kept rejected')
                specs[cid] = {'decision': 'reject', 'note': 'Recovery refused: the box text does not name CCSU or its Vice-Chancellor.'}
                continue
        specs[cid] = spec
    apply_specs(date, specs, 'pass3-batch.json')
    return bool(specs)


def audit_rejects(date):
    """Second opinion on rejected CCSU-mentioning stories (fresh Claude call). Only stories that carry the publisher's own box are re-accepted by the script."""
    rc, out = run([sys.executable, 'agent_tools.py', 'auditrejects', '--date', date])
    m = re.search(r'AUDITREJECTS (\d+)', out)
    if not m or int(m.group(1)) == 0:
        say('audit of rejects: nothing to re-check')
        return False
    table = (T.agent_dir(date) / 'audit-rejects-table.txt').read_text(encoding='utf-8')
    outfile = T.agent_dir(date) / 'audit-rejects.json'
    outfile.unlink(missing_ok=True)
    prompt = (ROOT / 'AGENT-AUDIT-REJECTS.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL + NL + 'REJECTED STORIES:' + NL + table
    agent_pass('audit rejects', prompt, [])
    raw = read_out(outfile)
    if not isinstance(raw, dict):
        say('audit of rejects: no answer file; skipped')
        return False
    cands = manifest_cands(date)
    specs = {}
    held = decisions(date)
    for cid, v in raw.items():
        c = cands.get(cid)
        if 'owner review' in str((held.get(cid) or {}).get('note') or '') or '(wrong_story)' in str((held.get(cid) or {}).get('note') or ''):
            continue
        if not c or not isinstance(v, dict) or v.get('verdict') != 'accept':
            continue
        if not (c.get('bbox_points') and c.get('layout_method') != 'ocr_block_proposal' and c.get('region_type') != 'proposal'):
            say(f'audit of rejects: {cid[-30:]} looks wrongly rejected but has no publisher box - check by hand: {str(v.get("headline"))[:60]}')
            continue
        sent = v.get('sentiment') if v.get('sentiment') in ('positive', 'neutral') else 'positive'
        specs[cid] = {'decision': 'accept', 'headline': str(v.get('headline') or c.get('headline') or cid).strip(), 'sentiment': sent, 'category': 'meaningful_event',
                      'evidence': str(v.get('evidence') or 'CCSU is the subject (second review).')[:400]}
    if not specs:
        say('audit of rejects: no wrong rejects found')
        return False
    apply_specs(date, specs, 'audit-rejects-batch.json')
    say(f'audit of rejects: {len(specs)} story(ies) accepted after the second look: ' + ', '.join(k[-12:] for k in specs))
    return True


def risky_clips(date):
    """Accepted clips worth a Claude look: no publisher box (Jagran/Janwani/iNext/Amar Ujala) or a crop-check flag. Clips with the publisher's own box and no flag are skipped."""
    cands, d, flags = manifest_cands(date), decisions(date), crop_flags(date)
    return [k for k, v in d.items() if v.get('decision') == 'accept' and k in cands and (not has_publisher_box(cands[k]) or k in flags)]


def audit_crops(date, rounds=int(os.environ.get('AUDIT_ROUNDS') or 1)):
    """The loop a human reviewer follows: look at every finished clip, fix the edges, render again, look again (only at the clips that changed), up to `rounds` times."""
    todo = risky_clips(date)
    if not todo:
        say('audit of crops: every clip has a publisher box and no flag; nothing to look at (no tokens used)')
        return False
    say(f'audit of crops: {len(todo)} clip(s) need a look (publisher-box clips are skipped)')
    for rnd in range(1, rounds + 1):
        arg = ['--only', ','.join(todo)]
        rc, out = run([sys.executable, 'agent_tools.py', 'auditclips', '--date', date] + arg)
        order = T.read_json(T.agent_dir(date) / 'audit-clips.json', []) or []
        if not order:
            return False
        bad_all = {}
        for start in range(0, len(order), 8):
            chunk = order[start:start + 8]
            imgs = [(T.agent_dir(date) / f'audit-{start + i + 1:02d}.jpg').relative_to(ROOT) for i in range(len(chunk))]
            outfile = T.agent_dir(date) / f'audit-crops-r{rnd}-{start // 8 + 1}.json'
            outfile.unlink(missing_ok=True)
            lines = [f'#{i + 1}: {cid}' for i, cid in enumerate(chunk)]
            prompt = (ROOT / 'AGENT-AUDIT-CROPS.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL + NL + 'LIST (pictures attached in this order):' + NL + NL.join(lines)
            agent_pass(f'audit crops round {rnd}', prompt, imgs)
            raw = read_out(outfile)
            if not isinstance(raw, dict):
                say('audit of crops: no answer file for this batch; skipped')
                continue
            bad_all.update({k: v for k, v in raw.items() if isinstance(v, dict) and v.get('issue') not in (None, 'ok')})
        if not bad_all:
            say(f'audit of crops round {rnd}: every clip looks complete and clean')
            return rnd > 1
        say(f'audit of crops round {rnd} found: ' + '; '.join(f'{k[-14:]} {v.get("issue")}' for k, v in bad_all.items()))
        ws = {k: {'decision': 'reject', 'note': 'Rejected in the crop audit (wrong_story): ' + str(v.get('note') or '')[:100]} for k, v in bad_all.items() if v.get('issue') == 'wrong_story'}
        if ws:
            apply_specs(date, ws, 'audit-wrong-story.json')
            say('audit of crops: removed ' + ', '.join(k[-14:] for k in ws))
            rebuild(date)
            bad_all = {k: v for k, v in bad_all.items() if k not in ws}
            if not bad_all:
                return True
        fp = T.agent_dir(date) / f'audit-crops-r{rnd}-fix.json'
        fp.write_text(json.dumps(bad_all, ensure_ascii=False), encoding='utf-8')
        rc, o = run([sys.executable, 'agent_tools.py', 'nudge', '--date', date, '--file', fp, '--step', str(5.0 * rnd)])
        for line in o.splitlines():
            if line.startswith(('NUDGE', 'AUDIT')):
                say(line[:260])
        if 'NUDGE' not in o:
            say('audit of crops: nothing more the script can move; the rest needs a look by hand')
            return rnd > 1
        rebuild(date)
        todo = [k for k in bad_all if any(l.startswith('NUDGE') and k[-30:] in l for l in o.splitlines())]
        if not todo:
            return True
    say('audit of crops: still some problems after the last round; look at the final collage by hand')
    return True


# ------------------------------------------------------------------------------------------------ owner's fixed layout
# Owner rule (26 Nov 2026): the layout is never searched or guessed. VC photo stories are the biggest tiles at the top,
# other photo stories in the top band, VC text stories under them, text-only stories in columns at the bottom,
# big logos (collage-config.simple.json). layout/simplepack.py places the tiles, layout/gapcheck.py checks blank space.
LAYOUT_CFG = 'collage-config.simple.json'


def force_file(date):
    f = T.agent_dir(date) / 'photo-force.json'
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('[]', encoding='utf-8')
    return f


def vc_check(date):
    """Claude looks at every clip of the collage once: does it name the VC (Hindustan clips have no OCR text) and does it
    hold a real photo (the detector takes some tables for photos). The answers go to photo-force.json for simplepack."""
    run([sys.executable, 'quick_review.py', 'rank', '--date', date])
    rc, out = run([sys.executable, 'layout/vc_list.py', T.run_dir(date)])
    try:
        items = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        say('VC check: could not list the clips; layout uses the OCR tags only')
        return False
    if not items:
        return False
    outfile = T.agent_dir(date) / 'vc-check.json'
    outfile.unlink(missing_ok=True)
    lines = [f'#{i + 1}: {x["id"]} | {x.get("headline") or ""}' for i, x in enumerate(items)]
    prompt = (ROOT / 'AGENT-VC.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL + NL + 'LIST:' + NL + NL.join(lines)
    agent_pass('VC and photo check', prompt, [Path(x['image_path']) for x in items], pack=4)
    raw = read_out(outfile)
    if not isinstance(raw, dict):
        say('VC check: no answer file; layout uses the OCR tags only')
        return False
    force = []
    for x in items:
        v = raw.get(x['id'])
        if not isinstance(v, dict):
            continue
        if v.get('vc') is True and not x.get('is_vc'):
            force.append('vc:' + x['id'])
        if v.get('photo') is True and not x.get('has_photo'):
            force.append(x['id'])
        elif v.get('photo') is False and x.get('has_photo'):
            force.append('-' + x['id'])
    force_file(date).write_text(json.dumps(force, ensure_ascii=False), encoding='utf-8')
    vcs = [x['id'] for x in items if x.get('is_vc') or (isinstance(raw.get(x['id']), dict) and raw[x['id']].get('vc') is True)]
    say(f'VC check: {len(vcs)} VC stor{"y" if len(vcs) == 1 else "ies"}, {len(force)} tag fix(es): ' + (', '.join(f[-34:] for f in force) or 'none'))
    return True


def build_layout(date):
    """rank -> simplepack (fixed placement) -> collage with the big-logo config. Returns the collage command output."""
    run([sys.executable, 'quick_review.py', 'rank', '--date', date])
    rc, out = run([sys.executable, 'layout/simplepack.py', T.run_dir(date), LAYOUT_CFG, force_file(date), '7'])
    for line in out.splitlines():
        if line.strip().startswith(('CHOSEN', 'VC stories', 'Traceback', 'Error')) or 'failed' in line:
            say('layout: ' + line.strip()[:220])
    if rc != 0:
        say('layout: fixed placement failed (exit %d); the pipeline layout is used instead' % rc)
        return pipeline('collage', '--date', date)
    return pipeline('collage', '--date', date, collage_config=LAYOUT_CFG)


def gap_ok(date):
    """GAP_CHECK=strict (default, owner rule: a collage with blank space is not sent) or warn (log it, still approve)."""
    rc, out = run([sys.executable, 'layout/gapcheck.py', T.run_dir(date)])
    for line in out.splitlines():
        if line.strip():
            say('gap check: ' + line.strip()[:200])
    if rc != 0 and (os.environ.get('GAP_CHECK') or 'strict').strip().lower() == 'warn':
        say('gap check: blank space above the limit, but GAP_CHECK=warn so the collage may still be approved')
        return True
    return rc == 0


def final_review(date):
    """One picture of the whole collage, one call (AGENT_FINAL_MODEL optional stronger model): removes non-stories and non-CCSU stories, reports bad crops."""
    build_layout(date)
    cdir = ROOT / 'runs' / date / 'collage'
    man = T.read_json(cdir / 'manifest.json', {}) or {}
    img = cdir / 'preview-small.jpg'
    sel = man.get('selected') or []
    if not img.exists() or not sel:
        return False
    outfile = T.agent_dir(date) / 'final-review.json'
    outfile.unlink(missing_ok=True)
    lines = [f'#{i + 1}: {x["id"]} | {x.get("headline")}' for i, x in enumerate(sel)]
    prompt = (ROOT / 'AGENT-FINAL.md').read_text(encoding='utf-8') + NL + f'RUN DATE: {date}' + NL + f'OUTPUT FILE: {outfile.relative_to(ROOT)}' + NL + NL + 'LIST:' + NL + NL.join(lines)
    agent_pass('final review', prompt, [img.relative_to(ROOT)], os.environ.get('AGENT_FINAL_MODEL'), os.environ.get('AGENT_FINAL_EFFORT') or 'high')
    raw = read_out(outfile)
    if not isinstance(raw, dict):
        say('final review: no answer file; skipped')
        return False
    cands = manifest_cands(date)
    rej = {}
    for cid, v in raw.items():
        issue = v.get('issue') if isinstance(v, dict) else None
        if issue in ('not_story', 'negative') and cid in cands and not VC_STRICT.search(cand_text(cands[cid])):
            rej[cid] = {'decision': 'reject', 'note': f'Rejected in the final collage review ({issue}): {str(v.get("note") or "")[:120]}'}
        elif issue == 'not_ccsu':
            say(f'final review: {cid[-30:]} may not be CCSU news ({str(v.get("note") or "")[:100]}): check it yourself, it was kept')
        elif issue == 'bad_crop':
            say(f'final review: bad crop in {cid[-30:]} ({str(v.get("note") or "")[:100]}): check it in the editor')
    if not rej:
        say('final review: no story removed')
        return False
    apply_specs(date, rej, 'final-rejects.json')
    say('final review: removed ' + ', '.join(k[-30:] for k in rej))
    rebuild(date)
    return True


def finish(date):
    code, out = build_layout(date)
    st = last_json(out)
    lm = st.get('layout_metrics') or {}
    say(f'collage: status {st.get("status")}, {st.get("selected_articles")} article(s), smallest body text {lm.get("min_body_text_pixels")} px')
    flags = crop_flags(date)
    fatal = [k for k, fl in flags.items() if 'HEADLINE_NOT_IN_CLIP' in fl or 'MISSING_CLIP' in fl]
    if fatal:
        say(f'approval BLOCKED: fatal headline/clip errors in: {", ".join(fatal)}')
        status_path = ROOT / 'runs' / date / 'daily-status.json'
        st_data = T.read_json(status_path, {})
        if st_data:
            st_data['review_status'] = 'needs_manual'
            st_data['manual_reason'] = f'Clips failed headline OCR verification: {", ".join(fatal)}'
            status_path.write_text(json.dumps(st_data, ensure_ascii=False, indent=2), encoding='utf-8')
        return False
    layout_ok = not (T.read_json(ROOT / 'runs' / date / 'collage' / 'manifest.json', {}) or {}).get('layout_warning')
    if st.get('status') == 'visual_review_required' and not gap_ok(date):
        say('NOT approved: the gap check found too much blank space (numbers above). Nothing is posted; fix it in the editor and approve on the dashboard.')
        return False
    if st.get('status') == 'visual_review_required' and not layout_ok:
        say('collage is ready to view and approve in the dashboard, but the layout gates are not met (' + str(lm.get('image_occupancy')) + ' image occupancy): NOT auto-approved, adjust in the editor if needed')
        return False
    if st.get('status') == 'visual_review_required' and not flags and st.get('image_sha256'):
        code, out = pipeline('collage-approve', '--date', date, '--image-sha256', st['image_sha256'], '--note',
                             'Approved by the review agent: clips checked on contact sheets in pass 2, crop check clean, layout gates passed')
        say('approve: ' + (out.strip().splitlines() or ['(no output)'])[-1][:160])
        return True
    say('not approved: ' + (f'crop check still lists {len(flags)} clip(s)' if flags else f'collage status is {st.get("status")}'))
    return False


def archive_hook(date):
    rc, out = run([sys.executable, 'archive_day.py', '--date', date])
    say((out.strip().splitlines() or ['archive: no output'])[-1][:200])
    return False


def safe_step(label, fn, date):
    """An optional check must never stop the collage: a missing prompt file or any error is logged and the run goes on."""
    try:
        return fn(date)
    except Exception as e:
        say(f'{label} skipped ({type(e).__name__}: {str(e)[:150]}); the collage is built without it')
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--date', default=os.environ.get('CCSU_DATE'))
    a = ap.parse_args()
    date = a.date
    if not date or not (T.run_dir(date) / 'manifest.json').exists():
        say(f'no manifest for {date}: run the scraper first')
        return 2
    clear_stale_lock(date)
    (T.agent_dir(date) / 'verify-origin.json').unlink(missing_ok=True)
    if provider() == 'gemini':
        say('review agent: GEMINI (switched on on the dashboard; Claude is off). Free limits are kept by gemini_agent.py.')
        if not gemini_ready():
            say('GEMINI_API_KEY is missing in .env; stopping.')
            return 2
    else:
        if load_claude_block():
            say(f'review agent: Claude hit a limit earlier ({STATE["claude_blocked"][:80]}); this run starts with Gemini' if (gemini_fallback_on() and gemini_ready())
                else 'review agent: Claude hit a limit earlier and Gemini is not available; trying Claude again')
            if not (gemini_fallback_on() and gemini_ready()):
                STATE['claude_blocked'] = None
        else:
            say('review agent: Claude' + (' (Gemini takes over if Claude runs out of tokens)' if gemini_fallback_on() and gemini_ready() else ''))
    rc, hp = run([sys.executable, 'agent_tools.py', 'hpages', '--date', date])
    if 'HPAGES' in hp:
        say('Hindustan page mapping fixed (the full PDF skips some web pages): ' + hp.strip().splitlines()[-1][:300])
        say('rebuilding the pages once so the Hindustan clips come from the right pages ...')
        rebuild(date)
        refresh_stale(date)
    cands = manifest_cands(date)
    if not cands:
        say(f'no CCSU candidates for {date}: nothing to review (no tokens used)')
        return 0
    note_file = T.run_dir(date) / 'agent-instructions.txt'
    note = note_file.read_text(encoding='utf-8').strip() if note_file.exists() else ''
    say(f'review of {date}: {len(cands)} candidate(s)')

    if not pass1(date, note):
        return 1
    safe_step('negative story guard', neg_guard, date)
    safe_step('VC safety net', recall_guard, date)
    broken = mechanical(date)

    verdict, order, flags = pass2(date)
    d = decisions(date)
    reject_now, fix_items = {}, []
    problems = verdict.get('problems') if isinstance(verdict, dict) else None
    bad = set()
    for pr in problems or []:
        n = pr.get('n')
        cid = pr.get('id') or (order[n - 1] if isinstance(n, int) and 1 <= n <= len(order) else None)
        if not cid or cid not in d:
            continue
        issue = str(pr.get('issue') or 'other')
        bad.add(cid)
        if issue in ('negative', 'not_ccsu'):
            reject_now[cid] = {'decision': 'reject', 'note': f'Rejected in the visual check ({issue.replace("_", " ")}).'}
        else:
            v = d[cid]
            box = v.get('bbox_points')
            pub, section, page = T.parse_id(cid)
            if box:
                region = [max(0, box[0] - 50), max(0, box[1] - 70), box[2] + 50, box[3] + 70]
                fix_items.append({'kind': 'FIX', 'id': cid, 'region': region, 'box': [round(x) for x in box], 'headline': v.get('headline'), 'note': issue.replace('_', ' ')})
    cov = T.read_json(T.agent_dir(date) / 'coverage.json', []) or []
    used = {i['id'] for i in fix_items} | {c for c, s in reject_now.items()}
    for rc in (verdict.get('recover') if isinstance(verdict, dict) else None) or []:
        n = rc.get('n')
        if rc.get('action') != 'add' or not isinstance(n, int) or not (1 <= n <= len(cov)):
            continue
        hit = cov[n - 1]
        carrier = rc.get('carrier')
        valid = [c[0] for c in hit.get('carriers', []) if c[1] == 'reject' and c[0] not in used]
        if carrier not in valid:
            carrier = valid[0] if valid else None
        if not carrier:
            say(f'coverage #{n}: no free candidate id covers it, so it cannot be added (owner: check page {hit["page"]} of {hit["pub"]} by hand)')
            continue
        used.add(carrier)
        b = hit['hit']
        region = [max(0, b[0] - 250), max(0, b[1] - 200), b[2] + 250, b[3] + 330]
        fix_items.append({'kind': 'RECOVER', 'id': carrier, 'region': region, 'headline': hit.get('headline_guess'), 'note': 'positive/neutral CCSU story missed; box it'})
    for b in broken:
        cand = cands.get(b) or {}
        if cand.get('bbox_points') and b not in {i['id'] for i in fix_items}:
            r = cand['bbox_points']
            fix_items.append({'kind': 'FIX', 'id': b, 'region': [max(0, r[0] - 30), max(0, r[1] - 30), r[2] + 30, r[3] + 30], 'headline': cand.get('headline'), 'note': 'the earlier box broke the rebuild of this page'})
    if reject_now:
        apply_specs(date, reject_now, 'pass2-rejects.json')
    # clips the checker found fine: their crop-check flags are settled
    ok = [k for k in order if k not in bad and k in flags]
    if ok:
        ack_all(date, ok, 'Checked on the pass-2 contact sheet by the review agent: complete clip, no neighbouring story.')
    if fix_items:
        if pass3(date, fix_items):
            rebuild(date)
            repair_failed_pages(date)
            rc, out = run([sys.executable, 'agent_tools.py', 'trim', '--date', date])
            rebuild(date) if 'TRIM' in out or 'DUPLICATE' in out else None
            ok2 = [k for k in crop_flags(date)]
            ack_all(date, [k for k in ok2 if k in {i['id'] for i in fix_items}], 'Box drawn from a ruler picture by the review agent in pass 3.')
    elif reject_now:
        rebuild(date)
    if safe_step('audit of rejects', audit_rejects, date):
        rebuild(date)
    safe_step('negative story guard', neg_guard, date)      # the audit may have taken a rejected negative story back
    if safe_step('VC safety net', recall_guard, date):     # after pass 2 and the audit: the visual check may have rejected a VC story too
        rebuild(date)
    # script-side check of every box against the printed words (cut column/line, neighbour line, 2nd story in one box); up to 3 rounds
    for _round in range(3):
        rc, t_out = run([sys.executable, 'agent_tools.py', 'trim', '--date', date])
        rc, out = run([sys.executable, 'agent_tools.py', 'verify', '--date', date])
        for line in (t_out + NL + out).splitlines():
            if line.startswith(('VERIFY', 'SPLIT', 'MERGE', 'DUPLICATE', 'TRIM')):
                say(line[:260])
        if not any(x in (t_out + out) for x in ('VERIFY', 'SPLIT ', 'MERGE', 'DUPLICATE', 'TRIM')):
            break
        rebuild(date)
    safe_step('audit of crops', audit_crops, date)
    safe_step('page repair', repair_failed_pages, date)
    safe_step('VC and photo check', vc_check, date)
    safe_step('final review', final_review, date)
    safe_step('edge guard', edge_guard, date)
    safe_step('page repair', repair_failed_pages, date)
    try:
        rc, pr = run([sys.executable, 'agent_tools.py', 'pagereviews', '--date', date])
        for line in pr.splitlines():
            if line.startswith(('PAGEREVIEWS', '  accepted', '  PENDING')):
                say('page review: ' + line.strip()[:200])
        if 'accepted=0' not in pr and 'PAGEREVIEWS' in pr:
            rebuild(date)
    except Exception as e:
        say(f'page review skipped: {e}')
    done = finish(date)
    safe_step('archive of cut-outs and pages', archive_hook, date)      # before the daily cleanup deletes the downloaded pages
    try:
        rc, rl = run([sys.executable, 'agent_tools.py', 'reviewlist', '--date', date])
        for line in rl.splitlines():
            if line.startswith(('HEADERS', 'REVIEWLIST', '  [')):
                say('human check list: ' + line[:230])
        if 'HEADERS' in rl:
            rebuild(date)
            finish(date)
    except Exception as e:
        say(f'human check list skipped: {e}')
    say('tokens per pass: ' + ', '.join(f'{l}: {n if n is not None else "?"}' for l, n in TOKENS) + f' | total {sum(n or 0 for _, n in TOKENS)}')
    return 0 if done else 3


if __name__ == '__main__':
    sys.exit(main())
