#!/usr/bin/env bash
# One-command install of the CCSU collage bot on Ubuntu 22.04 / 24.04, run as a NORMAL user with sudo (not root).
#   unzip ccsu-server-FULL.zip && cd ccsu-pipeline && bash server-setup.sh
# (the private files .env, bot-config.json and .auth/ come inside the same zip; an optional argument can
#  point to a newer zip of private files, e.g. after the owner renewed the Claude token)
# Safe to run again (it skips what is already done). Ends with the deploy check and starts the bot with pm2.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"
SECRETS="${1:-}"
say() { printf '\n==> %s\n' "$*"; }
[ "$(id -u)" -ne 0 ] || { echo "Run this as a normal user (with sudo rights), not as root. Claude refuses to run unattended as root."; exit 1; }

say "1/8 System packages"
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip curl ca-certificates unzip fonts-dejavu-core fonts-noto-core

say "2/8 Node.js 20+"
if ! command -v node >/dev/null 2>&1 || [ "$(node -p 'process.versions.node.split(".")[0]')" -lt 20 ]; then
  curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi
node --version

say "3/8 Python packages"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python -m pip install -r requirements.txt -q

say "4/8 Node packages and the scraping browser"
if [ -f package-lock.json ]; then npm ci --omit=dev; else npm install --omit=dev; fi
sudo .venv/bin/python -m playwright install-deps chromium
.venv/bin/python -m playwright install chromium

say "5/8 Claude Code CLI and pm2 (installed for this user, no sudo)"
mkdir -p "$HOME/.npm-global"
npm config set prefix "$HOME/.npm-global"
export PATH="$HOME/.npm-global/bin:$PATH"
grep -q 'npm-global/bin' "$HOME/.bashrc" 2>/dev/null || echo 'export PATH="$HOME/.npm-global/bin:$PATH"' >> "$HOME/.bashrc"
npm install -g @anthropic-ai/claude-code pm2
claude --version

say "6/8 Private files (newspaper logins, Claude token, bot settings)"
if [ -n "$SECRETS" ]; then
  [ -f "$SECRETS" ] || { echo "Secrets file not found: $SECRETS"; exit 1; }
  # a FULL zip has everything under ccsu-pipeline/; take only the private files from it
  TMP="$(mktemp -d)"; unzip -o -q "$SECRETS" -d "$TMP"
  SRC="$TMP"; [ -d "$TMP/ccsu-pipeline" ] && SRC="$TMP/ccsu-pipeline"
  for f in .env bot-config.json; do
    if [ -f "$SRC/$f" ]; then cp "$SRC/$f" "$DIR/$f"; fi
  done
  if [ -d "$SRC/.auth" ]; then mkdir -p "$DIR/.auth"; cp "$SRC/.auth/"*.json "$DIR/.auth/"; fi
  rm -rf "$TMP"
fi
[ -f .env ] && [ -f bot-config.json ] && [ -d .auth ] || { echo "Missing .env / bot-config.json / .auth: unzip the FULL zip from the owner (it contains them) and run again."; exit 1; }
sed -i 's/\r$//' .env
chmod 700 .auth; chmod 600 .auth/* .env bot-config.json
chmod +x ./*.sh
mkdir -p logs runs .cache

say "7/8 Deploy check (sends one tiny test message to Claude)"
set +e
.venv/bin/python check-deploy.py --live
CHECK=$?
set -e
[ "$CHECK" -eq 0 ] || { echo; echo "Fix every [FAIL] above, then run this script again."; exit 1; }

say "8/8 Start the bot (24/7, restarts after a reboot)"
pm2 delete ccsu-bot >/dev/null 2>&1 || true
pm2 start ecosystem.config.cjs
pm2 save
sudo env PATH="$PATH" "$(command -v pm2)" startup systemd -u "$USER" --hp "$HOME" >/dev/null
pm2 save
echo
echo "DONE. The bot scrapes at 06:00 and posts at 08:00 IST (Asia/Kolkata), every day."
echo "One-time step left: open http://<server-ip>:3000 (dashboard login is in bot-config.json),"
echo "and let the owner scan the WhatsApp QR code with the phone that is in the group."
echo "Logs: pm2 logs ccsu-bot     Status: pm2 status"
