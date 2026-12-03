# Start here

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


This package contains the five Meerut collectors, local OCR, editorial filtering,
adaptive single-page collage renderer, official newspaper logos, the final CCSU
template, tests, and a local handoff for your existing WhatsApp code.

## Install

Extract the ZIP and open PowerShell in `ccsu-pipeline`. On a new Windows computer,
install Python 3.10+, Node.js 20+ and Microsoft Edge, then run:

```powershell
.\setup.cmd
```

The original machine can keep using its existing installed environment. Private
publisher logins are intentionally excluded from this ZIP. On a new machine or
in a new extracted folder, initialise the private sessions using the login helpers
in README.md. Google sign-in may require you in normal Edge.

## Daily process

The owner restored this chat-agent review workflow on 30 October 2026. No Gemini
key or API review flag is needed. Ordinary daily/review/collage commands ignore
the optional reviewer `.env` settings. This workflow needs the reviewing agent
after collection; it is not fully unattended on a server without a reviewer.

```powershell
.\run.cmd daily --collection-cutoff 06:40 --max-attempts 4 --retry-delay-seconds 300
```

The date defaults to today in India. This command collects and creates the review
queue. **It does not perform the complete semantic/editorial and visual review by
itself.** The Claude review agent reads DAILY-RUNBOOK.md, SELECTION-POLICY.md
and COLLAGE.md to review whole stories, then rebuilds and inspects the collage.
On another installation you must retain that Claude review stage or provide your
own reviewer. A Python-only cron job with this ZIP alone will stop for review.

Use a fresh, creative composition each day: rank the actual articles, adapt sizes,
headings, source columns and neighbour boundaries, keep compact frames with
breathing room, and retain every eligible story on one 3332 x 3744 page. Yesterday's
coordinates must not become fixed slots. A poor fit stays pending.

After the exact final pixels are approved:

```powershell
.\run.cmd handoff
```

This writes `runs/YYYY-MM-DD/delivery/handoff.json` and `collage.png`. It exports
only a complete approved collage and sends nothing. Read WHATSAPP-INTEGRATION.md
for the Python function and attachment contract.

## Included example

`example-output/2026-10-22/` contains the final nine-article collage, its PDF,
original selected clips and a portable handoff. It is an example, not tomorrow's
output. For an intentional historical validation:

```powershell
.\.venv\Scripts\python.exe examples\whatsapp_integration.py example-output\2026-10-22\handoff.json --date 2026-10-22
```

The 22 October selection has one positive story and eight neutral stories. Filters
exclude negative/mixed coverage; same-event coverage in different newspapers is
retained. No WhatsApp account, API token, group identifier or sender is configured.
