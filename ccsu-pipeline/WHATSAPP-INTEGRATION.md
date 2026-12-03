# Connect your existing WhatsApp sender

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


The boundary is a local JSON file plus one final PNG. This package does not choose
a WhatsApp provider or send a message. Keep your existing sending/collage workflow
and pass the validated final image to its attachment function.

## Export after review

From the pipeline folder:

```powershell
.\run.cmd handoff --date 2026-10-22
```

Omit `--date` for today's Indian date. An optional `--handoff-dir PATH` changes the
destination. Default: `runs/YYYY-MM-DD/delivery/`.

Require exit code 0. Export checks complete newspaper coverage, all selected
positive/neutral article reviews, current policy/configuration/template/review
hashes, one visually approved page, no omitted articles, and exact final image
checksums. A failed export replaces the destination's old handoff manifest with
`status: blocked`, `delivery_allowed: false` and no files. Do not fall back to an
older collage, candidate image or preview.

## Consume from Python

Run with the pipeline folder available on Python's import path:

```python
from ccsu_pipeline.handoff import read_handoff

image_path, manifest = read_handoff(
    r"runs\2026-10-22\delivery\handoff.json"
)
# Pass str(image_path) to your existing image attachment/sending function.
```

`read_handoff` requires a ready manifest, today's date in Asia/Kolkata, exactly one
3332 x 3744 PNG inside the handoff directory, and its matching SHA-256 checksum.
It raises an exception on a blocked, stale or modified handoff. For an intentional
historical test, explicitly pass `expected_date="2026-10-22"`. The runnable
`examples/whatsapp_integration.py` demonstrates this without sending anything.

The JSON has schema version 1, date, edition, status, `delivery_allowed`, article
and sentiment counts, article IDs/headlines/publications, policy fingerprint and
`files`. Each file entry has a relative `path`, `media_type`, `width`, `height`
and `sha256`. It contains no publisher sessions, passwords or signed source URLs.

Your sender should record a successful-send receipt keyed by `(date, sha256)` and
check it before retrying, so the same collage is not sent twice. Record failures
in that sending layer. The handoff's `external_delivery_performed: false` describes
this exporter; it is not a delivery receipt.

## Daily review dependency

Collection/OCR run in Python Playwright. Whole-story sentiment, direct CCSU role,
crop boundaries and creative layout still need the Codex reviewer described in
DAILY-RUNBOOK.md. `daily` alone does not approve stories or produce a sendable
collage. Keep that review stage when connecting your sender on another machine.
