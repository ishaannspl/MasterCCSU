"""Gemini review pass for agent_run.py (free tier). Used when Claude is switched off on the dashboard, or when Claude has run out of tokens.

It gets the SAME prompt and pictures as a Claude pass. The model cannot open or write files, so it answers with the JSON and this module writes the
OUTPUT FILE named in the prompt.

Free-tier safety (the key is a free key, so it must never go over the free limits):
- every request is reserved in a persistent ledger first (ccsu_pipeline/review_quota.py: requests per minute, requests per rolling 24 hours,
  input tokens per minute); when a limit is reached the call waits or stops, it never "tries anyway";
- a 429 answer starts a cool-down (Retry-After / retryDelay) and the next model is tried; all models share one more ledger (gemini-all);
- models = "auto": the best model of the key is taken from Google's ListModels (newest flash first); if it fails, ALL the other usable models are tried in turn;
- the limits are in gemini-config.json (conservative defaults, below the usual free limits). Change them there if your key shows different numbers.

The key is read from GEMINI_API_KEY in .env (private file); it is never printed or logged.
"""
import base64
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NL = chr(10)
CONFIG_FILE = ROOT / 'gemini-config.json'
DEFAULTS = {
    'models': 'auto',                    # "auto": best model of this key from Google's model list, the others follow as fallback. Or a list of names to try first.
    'max_models_per_call': 8,            # how many different models one pass may try before it gives up
    'global_requests_per_minute': 15,    # all models together (fallback must not multiply the free limits)
    'global_max_requests_per_24h': 600,
    'models_cache_hours': 12,
    'requests_per_minute': 8,            # free tier is about 10 per minute per model: stay below it
    'max_requests_per_24h': 300,         # rolling 24 hours, per model (a review run needs about 10 requests)
    'input_tokens_per_minute': 150000,   # free tier is about 250k per minute
    'max_quota_wait_seconds': 240,
    'max_output_tokens': 30000,
    'timeout_seconds': 300,
    'http_retries': 2,
    'image_max_side': 1800,
    'request_max_mb': 17,                # inline request limit is 20 MB
    'thinking': True,                    # map AGENT_EFFORT low|medium|high to the model's thinking level
}


_BAD = {}     # model -> time until which it is skipped (it answered 5xx / was out of quota)
HEALTH_FILE = ROOT / '.cache' / 'gemini-health.json'      # long skips survive restarts (model gone, no access, free quota 0)
MODELS_FILE = ROOT / '.cache' / 'gemini-models.json'
SKIP_WORDS = ('tts', 'image', 'audio', 'live', 'transcribe', 'embedding', 'embed', 'robotics', 'computer-use', 'research', 'antigravity', 'lyria',
              'omni', 'customtools', 'nano-banana', 'veo', 'imagen', 'aqa', 'learnlm', 'native-audio', 'dialog')


def _health():
    try:
        return json.loads(HEALTH_FILE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def mark_bad(model, seconds, persist=False):
    until = time.time() + seconds
    _BAD[model] = until
    if persist:
        h = {k: v for k, v in _health().items() if v > time.time()}
        h[model] = until
        try:
            HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
            HEALTH_FILE.write_text(json.dumps(h), encoding='utf-8')
        except OSError:
            pass


def is_bad(model):
    return max(_BAD.get(model, 0), _health().get(model, 0)) > time.time()


def rank(name):
    """Sort key, smaller = better: newest stable flash first, then flash-lite, then pro, previews and codenames, gemma last."""
    n = name.lower()
    if n.startswith('gemma'):
        return (9, 0, 0, 0)
    m = re.match(r'gemini-(\d+(?:\.\d+)?)-(flash-lite|flash|pro)(.*)$', n)
    if not m:
        return (7, 0, 0, 0)                      # codenames such as gemini-4-argon
    ver, fam, tail = float(m.group(1)), m.group(2), m.group(3)
    pre = 1 if re.search(r'preview|exp|beta', tail) else 0
    return (pre, -ver, {'flash': 0, 'flash-lite': 1, 'pro': 2}[fam], len(tail))


def list_models(key, cfg):
    """Usable text+picture models of this key, best first (cached; ListModels is not a generation call)."""
    now = time.time()
    try:
        c = json.loads(MODELS_FILE.read_text(encoding='utf-8'))
        if c.get('at', 0) > now - cfg['models_cache_hours'] * 3600 and c.get('models'):
            return c['models']
    except (OSError, ValueError):
        pass
    names, token = [], ''
    try:
        for _ in range(5):
            url = 'https://generativelanguage.googleapis.com/v1beta/models?pageSize=200' + (f'&pageToken={token}' if token else '')
            with urllib.request.urlopen(urllib.request.Request(url, headers={'x-goog-api-key': key}), timeout=30) as r:
                d = json.loads(r.read().decode('utf-8'))
            for m in d.get('models', []):
                n = str(m.get('name', '')).replace('models/', '')
                if 'generateContent' not in (m.get('supportedGenerationMethods') or []):
                    continue
                if not re.match(r'(gemini|gemma)-', n) or any(w in n for w in SKIP_WORDS) or n.endswith('-latest'):
                    continue
                names.append(n)
            token = d.get('nextPageToken') or ''
            if not token:
                break
    except Exception:  # noqa: BLE001
        return []
    names = sorted(set(names), key=rank)
    try:
        MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
        MODELS_FILE.write_text(json.dumps({'at': now, 'models': names}), encoding='utf-8')
    except OSError:
        pass
    return names


def candidate_models(key, cfg):
    """Order of attempts: names set by hand in gemini-config.json first, then every other usable model, best first. Known-bad models are left out."""
    manual = [m for m in cfg['models'] if isinstance(m, str)] if isinstance(cfg['models'], list) else []
    auto = list_models(key, cfg)
    order = manual + [m for m in auto if m not in manual]
    if not order:
        order = manual or ['gemini-3.8-flash', 'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite']
    good = [m for m in order if not is_bad(m)]
    return (good or order)[:max(1, int(cfg['max_models_per_call']))]


class QuotaExhausted(RuntimeError):
    """The free quota is used up (or the wait would be too long): the pass is not sent."""


def load_config():
    cfg = dict(DEFAULTS)
    try:
        user = json.loads(CONFIG_FILE.read_text(encoding='utf-8-sig'))
        if isinstance(user, dict):
            cfg.update({k: v for k, v in user.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return cfg


def api_key():
    key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if key:
        return key
    try:
        for line in (ROOT / '.env').read_text(encoding='utf-8-sig').splitlines():
            if line.startswith('GEMINI_API_KEY='):
                return line.split('=', 1)[1].strip().strip('"\'')
    except OSError:
        pass
    return ''


def available():
    return bool(api_key())


def usage_24h():
    """{model: requests in the last 24 hours} from the ledger, for the dashboard."""
    out = {}
    now = time.time()
    folder = ROOT / '.cache' / 'ai-quota'
    for f in folder.glob('gemini-*.json') if folder.is_dir() else []:
        try:
            ev = json.loads(f.read_text(encoding='utf-8')).get('events', [])
            out[f.stem.replace('gemini-', '', 1)] = sum(1 for e in ev if e.get('at', 0) > now - 86400)
        except (OSError, ValueError):
            pass
    return out


def _governor(model, cfg):
    from ccsu_pipeline.review_quota import RequestGovernor
    return RequestGovernor(dict(
        quota_file=str(ROOT / '.cache' / 'ai-quota' / f'gemini-{model}.json'),
        requests_per_minute=cfg['requests_per_minute'], max_requests_per_24h=cfg['max_requests_per_24h'],
        input_tokens_per_minute=cfg['input_tokens_per_minute'], max_quota_wait_seconds=cfg['max_quota_wait_seconds']))


def _global_governor(cfg):
    from ccsu_pipeline.review_quota import RequestGovernor
    return RequestGovernor(dict(
        quota_file=str(ROOT / '.cache' / 'ai-quota' / 'gemini-all.json'),
        requests_per_minute=cfg['global_requests_per_minute'], max_requests_per_24h=cfg['global_max_requests_per_24h'],
        input_tokens_per_minute=cfg['input_tokens_per_minute'] * 2, max_quota_wait_seconds=cfg['max_quota_wait_seconds']))


def _image_part(path, max_side, quality=85):
    from PIL import Image
    p = Path(path)
    p = p if p.is_absolute() else ROOT / p
    with Image.open(p) as im:
        im = im.convert('RGB')
        if max(im.size) > max_side:
            im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=quality)
    return {'inline_data': {'mime_type': 'image/jpeg', 'data': base64.b64encode(buf.getvalue()).decode('ascii')}}


def _salvage_object(t):
    """The complete "key": value pairs at the start of a JSON object that was cut off (reply hit the token limit)."""
    s = t.find('{')
    if s < 0:
        return None
    dec, out, i, n = json.JSONDecoder(), {}, s + 1, len(t)
    try:
        while True:
            while i < n and t[i] in ' \t\r\n,':
                i += 1
            if i >= n or t[i] == '}':
                break
            key, i = dec.raw_decode(t, i)
            while i < n and t[i] in ' \t\r\n':
                i += 1
            if i >= n or t[i] != ':':
                break
            i += 1
            while i < n and t[i] in ' \t\r\n':
                i += 1
            val, i = dec.raw_decode(t, i)
            out[str(key)] = val
    except ValueError:
        pass
    return out or None


def extract_json(text):
    t = re.sub(r'<think>.*?</think>', '', text or '', flags=re.S).strip()
    t = re.sub(r'^```(?:json)?\s*|\s*```$', '', t).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    starts = [i for i in (t.find('{'), t.find('[')) if i >= 0]
    if not starts:
        return None
    s = min(starts)
    e = t.rfind('}' if t[s] == '{' else ']')
    try:
        if e > s:
            return json.loads(t[s:e + 1])
    except ValueError:
        pass
    return _salvage_object(t[s:]) if t[s] == '{' else None


def _retry_delay(headers, body):
    v = (headers.get('Retry-After') if headers else '') or ''
    if str(v).strip().isdigit():
        return int(v)
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', body or '')
    return int(float(m.group(1))) + 1 if m else 30


EXTRA_RULES = (
    NL + NL + 'How to answer in this run: you cannot open or write files. The pictures named in the text are attached to this message in order, '
    'each after its label (#1, #2, ...). Reply with ONLY the JSON that belongs in the OUTPUT FILE: no explanation, no markdown fences. '
    'Keep every text value SHORT: "headline" at most 10 words, "evidence" at most 12 words (only the words that name CCSU or the Vice-Chancellor), '
    '"note" at most 8 words. Write each id once and never repeat an entry.' + NL +
    'RECALL RULE (owner, strict): no positive or neutral CCSU story may be lost, and no story that names the CCSU Vice-Chancellor '
    '(कुलपति / प्रो. संगीता शुक्ला) may be rejected unless it is clearly negative (complaint, protest, scandal, delay, paper leak). '
    'When you are unsure between accept and reject for a CCSU story, ACCEPT it.'
)


def gemini_pass(label, prompt, images, say, tokens, model=None, effort=None):
    """One review pass. Returns the model text (also writes the OUTPUT FILE), or None when nothing usable came back."""
    key = api_key()
    if not key:
        say(f'{label}: GEMINI_API_KEY is not set in .env; Gemini cannot be used')
        tokens.append((label, None))
        return None
    m = re.search(r'^OUTPUT FILE:\s*(.+?)\s*$', prompt, flags=re.M)
    if not m:
        say(f'{label}: the prompt names no OUTPUT FILE; skipped')
        return None
    outfile = ROOT / m.group(1)
    cfg = load_config()
    prompt += EXTRA_RULES

    side = int(cfg['image_max_side'])
    while True:                       # keep the whole request under the inline limit
        parts, size = [{'text': prompt}], len(prompt)
        for i, img in enumerate(images):
            try:
                part = _image_part(img, side)
            except Exception as e:  # noqa: BLE001
                say(f'{label}: picture #{i + 1} could not be read ({e}); sent without it')
                continue
            parts += [{'text': f'#{i + 1}'}, part]
            size += len(part['inline_data']['data'])
        if size <= cfg['request_max_mb'] * 1e6 or side <= 700:
            break
        side = int(side * .75)
    est_tokens = int(len(prompt) / 2) + 1100 * len(images)

    eff = (effort or os.environ.get('AGENT_EFFORT') or '').strip().lower()
    models = [model] if model else candidate_models(key, cfg)
    gall = _global_governor(cfg)
    say(f'{label}: Gemini models in order: ' + ', '.join(models[:4]) + (' ...' if len(models) > 4 else ''))
    last_err = ''
    for mi, mdl in enumerate(models):
        gov = _governor(mdl, cfg)
        gen = {'temperature': 0, 'responseMimeType': 'application/json', 'maxOutputTokens': int(cfg['max_output_tokens'])}
        if cfg.get('thinking') and eff in ('low', 'medium', 'high'):
            gen['thinkingConfig'] = {'thinkingLevel': eff}
        body = {'contents': [{'role': 'user', 'parts': parts}], 'generationConfig': gen,
                'safetySettings': [{'category': c, 'threshold': 'BLOCK_ONLY_HIGH'} for c in
                                   ('HARM_CATEGORY_HARASSMENT', 'HARM_CATEGORY_HATE_SPEECH', 'HARM_CATEGORY_SEXUALLY_EXPLICIT', 'HARM_CATEGORY_DANGEROUS_CONTENT')]}
        data = json.dumps(body).encode('utf-8')
        url = f'https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent'
        for attempt in range(int(cfg['http_retries']) + 1):
            try:
                gov.reserve(est_tokens)           # waits for a free slot, or raises when the free limit is used up
            except RuntimeError as e:
                last_err = str(e)
                say(f'{label}: Gemini {mdl}: {last_err}')
                break
            try:
                gall.reserve(est_tokens)          # all models together stay inside the free limits
            except RuntimeError as e:
                say(f'{label}: Gemini all-model free limit reached ({e}); no more requests are sent')
                tokens.append((label, None))
                return None
            say(f'{label}: Gemini ({mdl}{", thinking " + eff if "thinkingConfig" in gen else ""}) starts ({len(images)} picture(s), about {est_tokens // 1000}k tokens)')
            t0 = time.time()
            req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
            try:
                with urllib.request.urlopen(req, timeout=int(cfg['timeout_seconds'])) as r:
                    res = json.loads(r.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                detail = ''
                try:
                    detail = e.read().decode('utf-8', errors='replace')
                except Exception:  # noqa: BLE001
                    pass
                detail = detail.replace(key, '***')
                if e.code == 429 or 500 <= e.code <= 599:
                    wait = _retry_delay(e.headers, detail)
                    daily = 'PerDay' in detail or 'per day' in detail.lower()
                    gov.cooldown(3600 if daily else (wait if e.code == 429 else 5))
                    last_err = f'HTTP {e.code}' + (' (daily free quota used up)' if daily else f' (wait {wait} s)' if e.code == 429 else ' (model busy)')
                    say(f'{label}: Gemini {mdl} says {last_err}')
                    if daily or (e.code != 429 and attempt >= 1):      # busy model: one retry, then the next model
                        mark_bad(mdl, 6 * 3600 if daily else 600, persist=daily)
                        break
                    time.sleep(min(wait, 60) if e.code == 429 else 8)
                    continue
                say(f'{label}: Gemini {mdl} request failed: HTTP {e.code} {detail[:240]}')
                last_err = f'HTTP {e.code}'
                if e.code in (403, 404):
                    mark_bad(mdl, 24 * 3600, persist=True)      # not available to this key: skip it for a day
                if e.code == 400 and 'thinking' in detail.lower() and 'thinkingConfig' in gen:
                    cfg['thinking'] = False       # this model does not take the thinking level: retry once without it
                    gen.pop('thinkingConfig', None)
                    body['generationConfig'] = gen
                    data = json.dumps(body).encode('utf-8')
                    continue
                break
            except Exception as e:  # noqa: BLE001
                last_err = str(e).replace(key, '***')[:160]
                say(f'{label}: Gemini {mdl} request failed ({last_err})')
                continue
            cand = (res.get('candidates') or [{}])[0]
            text = ''.join(p.get('text', '') for p in (cand.get('content') or {}).get('parts', []) if not p.get('thought'))
            used = (res.get('usageMetadata') or {}).get('totalTokenCount')
            tokens.append((label, used))
            parsed = extract_json(text)
            if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
                parsed = parsed[0]          # the model sometimes wraps the object in a one-element list
            if cand.get('finishReason') == 'MAX_TOKENS':
                say(f'{label}: the answer was cut off at the token limit; ' + (f'kept {len(parsed)} complete entr{"y" if len(parsed) == 1 else "ies"}' if isinstance(parsed, dict) else 'nothing usable'))
            if parsed is None:
                last_err = 'no readable JSON'
                say(f'{label}: Gemini {mdl} gave no readable JSON: ' + text.strip()[:200])
                if mi + 1 < len(models):
                    break
                tokens.append((label, None))
                return None
            outfile.parent.mkdir(parents=True, exist_ok=True)
            outfile.write_text(json.dumps(parsed, ensure_ascii=False, indent=1), encoding='utf-8')
            say(f'{label}: Gemini {mdl} finished in {int(time.time() - t0)} s, tokens: {used if used is not None else "unknown"}')
            return text
        if mi + 1 < len(models):
            say(f'{label}: Gemini {mdl} could not answer ({last_err}); trying {models[mi + 1]}')
    tokens.append((label, None))
    say(f'{label}: Gemini gave no answer ({last_err or "no model available"}); this pass is skipped')
    return None
