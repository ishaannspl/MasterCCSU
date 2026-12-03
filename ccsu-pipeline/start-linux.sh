#!/usr/bin/env bash
# CCSU Newspaper Pipeline & WhatsApp Bot - Linux Server Runner
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

echo "=========================================================="
echo "📰 CCSU Newspaper Pipeline & Delivery Bot - Linux Server"
echo "=========================================================="

# Check Node.js
if ! command -v node &> /dev/null; then
    echo "❌ Node.js is not installed! Please run:"
    echo "   curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -"
    echo "   sudo apt-get install -y nodejs"
    exit 1
fi

# Check Python
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 is not installed! Please run:"
    echo "   sudo apt-get install -y python3 python3-pip python3-venv"
    exit 1
fi

# Check node_modules
if [ ! -d "node_modules" ]; then
    echo "📦 Installing Node.js dependencies..."
    npm install --omit=dev
fi

# Check virtual environment
if [ ! -d ".venv" ]; then
    echo "📦 Creating Python virtual environment..."
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -r requirements.txt
    # system libraries need sudo; the browser itself goes to this user's cache (never root's)
    if command -v sudo >/dev/null 2>&1; then
        sudo .venv/bin/python -m playwright install-deps chromium || true
    fi
    .venv/bin/python -m playwright install chromium
fi

export TZ="Asia/Kolkata"

echo "🚀 Starting WhatsApp Delivery Bot & Mission Control on port 3000..."
node bot.js
