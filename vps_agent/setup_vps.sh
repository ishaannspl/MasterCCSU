#!/usr/bin/env bash
set -euo pipefail

# One-shot Ubuntu 22.04 / 24.04 VPS setup for CCSU Daily Collage (Option 2: Headless Antigravity CLI)
REPO_DIR="${1:-/opt/MasterCCSU}"
RUN_USER="${SUDO_USER:-$USER}"
USER_HOME="$(eval echo "~$RUN_USER")"

echo "==> 1. Installing system dependencies..."
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  git curl ca-certificates python3 python3-venv python3-pip \
  nodejs npm tesseract-ocr tesseract-ocr-hin tesseract-ocr-eng \
  poppler-utils fonts-dejavu-core fonts-noto-core jq cron

echo "==> 2. Installing Antigravity CLI (agy)..."
if [ "$RUN_USER" != "$USER" ]; then
  sudo -u "$RUN_USER" bash -c 'curl -fsSL https://antigravity.google/cli/install.sh | bash'
else
  curl -fsSL https://antigravity.google/cli/install.sh | bash
fi

echo "==> 3. Setting up Python virtualenv & pipeline dependencies..."
cd "$REPO_DIR/ccsu-pipeline"
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
npm install --no-save tesseract.js || true

echo "==> 4. Preparing vps_agent/.env..."
if [ ! -f "$REPO_DIR/vps_agent/.env" ]; then
  cp "$REPO_DIR/vps_agent/env.example" "$REPO_DIR/vps_agent/.env"
  chmod 600 "$REPO_DIR/vps_agent/.env"
fi

echo "==> 5. Installing systemd 24/7 Telegram bot service (ccsu-agy-bot)..."
sudo tee /etc/systemd/system/ccsu-agy-bot.service >/dev/null <<EOF
[Unit]
Description=CCSU Daily Collage Antigravity Telegram Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$REPO_DIR
Environment="HOME=$USER_HOME"
Environment="PATH=$USER_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=$REPO_DIR/ccsu-pipeline/.venv/bin/python $REPO_DIR/vps_agent/telegram_agy_bot.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

echo "==> 6. Installing exact 06:45 AM IST daily cron..."
sudo tee /etc/cron.d/ccsu-agy-daily >/dev/null <<EOF
CRON_TZ=Asia/Kolkata
PATH=$USER_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin
45 6 * * * $RUN_USER cd $REPO_DIR && $REPO_DIR/ccsu-pipeline/.venv/bin/python $REPO_DIR/vps_agent/run_daily_agy.py >> $REPO_DIR/vps_agent/daily.log 2>&1
EOF
sudo chmod 644 /etc/cron.d/ccsu-agy-daily
sudo systemctl daemon-reload

echo ""
echo "Setup complete! Ab sirf ye 3 chhote steps bache hain:"
echo "  1) Credentials daalo: nano $REPO_DIR/vps_agent/.env"
echo "  2) Ek baar Antigravity login karo: $USER_HOME/.local/bin/agy"
echo "     (URL browser mein khol kar auth code paste karo, phir /exit likho)"
echo "  3) Bot start karo: sudo systemctl enable --now ccsu-agy-bot"
