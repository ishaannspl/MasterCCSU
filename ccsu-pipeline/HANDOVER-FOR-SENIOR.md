# CCSU Daily Newspaper Collage: Handover for Deployment

The automation has been updated and is now configured with Claude (Claude Code CLI, `claude-sonnet-5-5`, medium effort). The earlier Codex and local-model setups are removed.

## 1. What it does
- Downloads the Meerut e-papers every morning (Hindustan, Dainik Jagran, Amar Ujala, Janwani, i Next, Dhara News, plus Ghaziabad editions).
- Finds stories about Chaudhary Charan Singh University (CCSU) and has an AI reviewer check them.
- Builds one collage image with a fixed layout (Vice-Chancellor stories largest, at the top).
- Posts the collage to a WhatsApp group at 08:00 IST.
- Saves high-quality cut-outs and the full newspaper pages of accepted stories (dashboard page `/archive`).

## 2. Tech stack
- **Languages / runtime:** Python 3.10+ (pipeline), Node.js 20+ (bot and dashboard)
- **Process manager:** pm2 (auto-start after reboot)
- **Scraping:** Playwright with Chromium, saved publisher login sessions (`.auth/`)
- **PDF and images:** PyMuPDF, Pillow, NumPy (pages rendered at 300 to 576 dpi)
- **OCR:** Tesseract language data (bundled in `.cache/ocr-models`), run by parallel workers
- **AI review (default):** Claude Code CLI (`claude -p`), model `claude-sonnet-5-5`, effort medium, using the company subscription token
- **AI backup:** Google Gemini free-tier REST API, used only if Claude runs out of tokens or is switched off on the dashboard (model chosen automatically, other models tried on failure, local rate-limit ledger keeps it inside free limits)
- **Layout:** own deterministic layout engine (`layout/simplepack.py`) and blank-space check (`layout/gapcheck.py`)
- **Dashboard / bot:** Express (port 3000), Baileys (WhatsApp Web), node-cron
- **Storage:** plain files under `runs/<date>/`, no database

## 3. Server requirements
- Ubuntu 22.04 or 24.04, 2 CPU, 4 GB RAM, 30 GB free disk, outbound internet
- A normal user with sudo (not root: the Claude CLI refuses to run unattended as root)
- Port 3000 open only to the office IP

## 4. Dependencies (all installed automatically by `server-setup.sh`)
- **System (apt):** python3, python3-venv, python3-pip, curl, ca-certificates, unzip, fonts-dejavu-core, fonts-noto-core, plus Chromium system libraries
- **Node.js 20** (from NodeSource)
- **Python packages (`requirements.txt`):** playwright, beautifulsoup4, Pillow, PyMuPDF, numpy
- **Node packages (`package.json`):** @whiskeysockets/baileys, express, fabric, node-cron, pino, qrcode, qrcode-terminal, tesseract.js
- **Global npm packages:** @anthropic-ai/claude-code, pm2
- **Browser:** Chromium via `playwright install chromium`

Nothing needs to be downloaded manually.

## 5. Secrets (included in this FULL zip)
This zip contains private files: `.env` (Claude token, Gemini key, model), `bot-config.json` (dashboard login, WhatsApp group, schedule) and `.auth/` (newspaper logins). Treat the zip as confidential: do not put it in git, a chat group or email lists, and delete it after installation. Do not set `ANTHROPIC_API_KEY`; the company Claude login is used.

## 6. Commands
```bash
cd ~ && unzip -o ccsu-server-FULL.zip && cd ccsu-pipeline
bash server-setup.sh     # installs everything, runs the deploy check, starts the bot with pm2
```
The script is safe to run again.

One-time WhatsApp link: open `http://SERVER_IP:3000`, log in with the dashboard user/password from `bot-config.json`, and have the owner scan the QR code.

Test one day by hand:
```bash
cd ~/ccsu-pipeline
python3 check-deploy.py
./run.sh daily --date $(TZ=Asia/Kolkata date +%F)
CCSU_DATE=$(TZ=Asia/Kolkata date +%F) bash run-agent.sh
```

Daily operation:
```bash
pm2 status            # is the bot running
pm2 logs ccsu-bot     # live log ([Agent] lines = AI review)
pm2 restart ccsu-bot  # after a settings or code change
```

## 7. Schedule (IST, configurable on the dashboard)
- 06:00 download, OCR, AI review, build collage
- 08:00 post to WhatsApp (only if every check passed; otherwise approve on the dashboard)
- 13:00 cleanup: removes downloaded papers and all run files except the final PNG and the archive

## 8. Updating
The owner sends a new zip. Run `unzip -o <zip> && cd ccsu-pipeline && bash server-setup.sh`. Settings, the WhatsApp link and old results are kept.

## 9. Troubleshooting
- "Claude login problem": the token expired; the owner creates a new one (`claude setup-token`).
- A paper's pages are missing or "access denied": its saved login expired; the owner logs in again and sends new `.auth/`.
- Nothing posted: the log shows which check failed; approve manually on the dashboard if the collage looks fine.
