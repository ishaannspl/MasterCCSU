# CCSU collage bot: server install (Claude version)

The bot downloads the Meerut newspapers every morning, finds the CCSU news, and has Claude review the
clippings. It builds the collage with the owner's fixed layout (VC stories biggest at the top) and posts it
to the WhatsApp group at **08:00 IST**. Nobody has to be online.

## You get ONE file

`ccsu-server-FULL.zip` holds the program and the private files: the Claude login token, the newspaper
logins and the bot settings. Keep it private. Never put it in git, a chat group or a mailing list. Delete the
zip from your own PC after the install.

## Server needed

- Ubuntu 22.04 or 24.04, 2 CPU, 4 GB RAM, 30 GB free disk, internet access out.
- A normal user with sudo (below: `deploy`). **Not root**: Claude refuses to run unattended as root.
- If the old Codex bot already runs on this server, stop it first (`pm2 delete ccsu-bot` or stop its Docker
  container). Copy its `whatsapp-login/` folder into the new `ccsu-pipeline/` to keep the WhatsApp link.

## Install (about 15 minutes, one command)

From your PC (change `SERVER_IP`):

```bash
scp ccsu-server-FULL.zip deploy@SERVER_IP:~/
```

On the server:

```bash
cd ~ && unzip -o ccsu-server-FULL.zip && rm ccsu-server-FULL.zip && cd ccsu-pipeline
bash server-setup.sh
```

The script installs Python, Node 20, the Chromium browser, Claude Code and pm2. It unpacks the private files
and runs the deploy check, which also sends one tiny test message to Claude. Then it starts the bot under
pm2, so the bot keeps running after a reboot. It stops with a clear message if anything is wrong. Fix that
and run the same command again.

## One-time WhatsApp link (needs the owner for about 1 minute)

1. Open `http://SERVER_IP:3000`. The user and password are in `bot-config.json` → `dashboard`.
2. The owner scans the QR code with the WhatsApp phone that is in the group.

Allow port 3000 in the firewall **only from the office IP** (for example `sudo ufw allow from OFFICE_IP to any port 3000`).

## Test one day by hand (recommended, once)

```bash
cd ~/ccsu-pipeline
./run.sh daily --date $(TZ=Asia/Kolkata date +%F)
CCSU_DATE=$(TZ=Asia/Kolkata date +%F) bash run-agent.sh
```

The last lines show the VC check, the layout numbers, the gap check, `approve:` (or why not) and
`tokens per pass`. The collage is `runs/<date>/collage/collage-preview.png`.

## Daily (automatic)

| Time (IST) | What happens |
|---|---|
| 06:00 | Download all papers, read them (OCR), find CCSU stories |
| after that | Claude reviews the clippings, checks VC stories and photos, builds the collage with the fixed layout, gap check |
| 08:00 | Posts to the WhatsApp group, **only if** every check passed and the collage was approved. If the build finishes after 08:00, it posts as soon as it is ready. |

If a check fails, nothing is posted and the log says why. The owner can then approve on the dashboard.

## Where to look

- `pm2 logs ccsu-bot`: live log (lines with `[Agent]` are Claude's review run)
- `pm2 status`: is it running
- `runs/<date>/`: everything of one day

## Maintenance (rare)

| When | What |
|---|---|
| About once a year, or the log says "Claude login problem" | The owner makes a new FULL zip (`claude setup-token`, then `python make-server-zip.py`). On the server: `cd ~ && unzip -o ccsu-server-FULL.zip && cd ccsu-pipeline && bash server-setup.sh` |
| A paper says "access denied" / its pages are missing | The newspaper login expired. The owner logs in again on their PC and makes a new FULL zip. Same command. |
| Code update | Same: the owner sends a new FULL zip, same command. The WhatsApp link (`whatsapp-login/`) and old runs are kept. |

## Settings (`.env`, private)

| Name | Default | Meaning |
|---|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | (from owner) | Claude login of the company account |
| `GEMINI_API_KEY` | (optional) | Free Gemini key. Gemini takes over when Claude runs out of tokens, or when you switch Claude off on the dashboard (Run tab → Review agent). Limits are kept below the free tier by `gemini-config.json` |
| `CLAUDE_MODEL` | `claude-sonnet-5-5` (effort medium) | Used when the dashboard Model is "Default". The dashboard (Review agent → Model) can switch to Opus or Haiku at any time, without a restart |
| `CLAUDE_MAX_TURNS` | `60` | Most steps one Claude pass may take (caps token use) |
| `GAP_CHECK` | `strict` | `strict`: a collage with too much blank space is not posted (owner rule). `warn`: post anyway |

Do not add `ANTHROPIC_API_KEY`. The owner's Claude login is used, and the run script ignores an API key.

## Claude first, Gemini as the free backup

- Default: Claude reviews. If a Claude call fails with a usage limit / login error and the dashboard box "If Claude runs out of tokens, continue with Gemini" is ticked, the same pass and the rest of the run use Gemini. The next runs skip Claude for 3 hours (pressing **Claude** on the dashboard clears this).
- Manual: **Gemini (Claude off)** on the dashboard runs everything with Gemini and never calls Claude.
- Free limits: every Gemini request is reserved in `.cache/ai-quota/` first (8 per minute, 300 per rolling 24 hours, 150k tokens per minute per model by default, `gemini-config.json`). When a limit is reached the call waits or stops; it never goes over. All models together also share one ledger (15 per minute, 600 per 24 h). Model choice is automatic (`"models": "auto"`): the best model of the key is read from Google's model list (newest flash first); if it is busy, gone or out of quota, ALL other usable models are tried in turn (up to 8 per pass). Models that are gone or out of quota are skipped for a while (`.cache/gemini-health.json`).
- Safety net (any provider): a story that names the CCSU Vice-Chancellor (Prof. Sangeeta Shukla) is put back if the model rejected it and its words are not clearly negative (`recall_guard` in `agent_run.py`); the final review cannot remove such a story either.
- Google may use free-tier content to improve its products; the papers are public, but keep this in mind.

## Archive page (`/archive` on the dashboard)
After each review run `agent_run.py` calls `archive_day.py`. It saves, inside `runs/<date>/delivery/archive/` (the daily cleanup keeps `delivery/`):
- `cutouts/`: every accepted story re-rendered from the original page PDF at 576 dpi, named `<paper>_p<page>_<id>.png`;
- `pages/`: the full newspaper page of each of them as a PDF;
- `index.json`: paper, page, headline, VC/photo flags.
The dashboard button **Archive: cut-outs & pages** opens `/archive`: stories grouped by paper (every card shows paper name + page), single downloads, and zips (cut-outs / pages / everything, streamed on demand). An older day can be built from the page only while its downloaded papers are still in `.cache` (before the cleanup).
