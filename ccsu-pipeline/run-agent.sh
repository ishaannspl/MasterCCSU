#!/usr/bin/env bash
# Review run for the date in CCSU_DATE (set by bot.js after the morning scrape).
# Review agent: Claude (CLAUDE_CODE_OAUTH_TOKEN in .env) by default; Gemini (GEMINI_API_KEY in .env, free limits) when switched on or as a fallback.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"
export PYTHONUTF8=1 PYTHONIOENCODING=utf-8
[ -d "$DIR/.venv/bin" ] && export PATH="$DIR/.venv/bin:$PATH"
for d in "$HOME/.npm-global/bin" "$HOME/.local/bin"; do [ -d "$d" ] && export PATH="$d:$PATH"; done
# .env holds CLAUDE_CODE_OAUTH_TOKEN and the agent settings; loaded here, never printed
if [ -f "$DIR/.env" ]; then set -a; . <(tr -d '\r' < "$DIR/.env"); set +a; fi
[ -n "$CCSU_DATE" ] || { echo "CCSU_DATE is not set."; exit 2; }
# Provider: Claude (default). AGENT_PROVIDER=gemini (dashboard switch) uses the free Gemini key instead; Gemini also takes over inside agent_run.py when Claude runs out of tokens.
if [ "${AGENT_PROVIDER:-claude}" = "gemini" ]; then
  [ -n "$GEMINI_API_KEY" ] || { echo "GEMINI_API_KEY is missing in .env (Gemini is switched on on the dashboard)."; exit 3; }
else
  if ! command -v claude >/dev/null 2>&1 || [ -z "$CLAUDE_CODE_OAUTH_TOKEN" ]; then
    if [ -n "$GEMINI_API_KEY" ] && [ "${AGENT_GEMINI_FALLBACK:-1}" != "0" ]; then
      echo "Claude is not available here (CLI or CLAUDE_CODE_OAUTH_TOKEN missing); the run will use Gemini."
    else
      command -v claude >/dev/null 2>&1 || { echo "The 'claude' CLI is not installed on PATH. Install it: npm install -g @anthropic-ai/claude-code"; exit 127; }
      echo "CLAUDE_CODE_OAUTH_TOKEN is missing in .env (make it on the owner PC with: claude setup-token)."; exit 3
    fi
  fi
  unset ANTHROPIC_API_KEY   # an API key would win over the owner's Claude login
fi
mkdir -p "$DIR/logs"
exec python3 agent_run.py --date "$CCSU_DATE"
