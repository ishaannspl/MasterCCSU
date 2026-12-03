# Component mapping and unattended local collage workflow

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


These features are opt-in. Existing daily, manual review, collage, and handoff
commands keep their previous behaviour when the new flags are absent. No login,
subscription, scheduler, delivery integration or saved editorial policy was changed.

## What changed

--component-mapping builds a source-bound local catalog of OCR text lines and
publisher regions. Large horizontal gaps split falsely combined OCR lines.
Janwani's individual HTML map regions are preserved alongside its legacy merged
box. Optional Paddle layout detection adds photo, caption and other layout boxes.
The API proposer selects component IDs and headline component IDs. It has no crop
coordinate fields in this mode; Python resolves exact original-page rectangles.

A broad selected region cannot silently contain an unassigned OCR line. Every
covered line must be explicitly accounted for. Full-source and exact-crop visual
verification still follow, including photos, sidebars, sentiment and direct CCSU
involvement. Unknown IDs, changed catalog/source hashes, missing photo coverage,
unresolved continuations and uncertain grouping remain pending. Choosing IDs does
not by itself prove that the semantic grouping is correct.

Catalogs, normalized source images and their hashes are immutable versioned files
under runs/DATE/component-maps/. Rebuilding a different catalog does not overwrite
a catalog bound to an earlier approval. The latest index selects maps for new
reviews. A failed requested backend is recorded and never silently falls back to
an older map. Invalid off-page publisher hints are reported and ignored; they
are not treated as authoritative article bounds. Source-page content is retained.

--auto-collage ranks the approved complete stories through the configured reviewer,
generates original-pixel headline/card variants, builds the adaptive one-page
layout, and requests a per-article visual check of originals, full canvas tiles
and reduced preview. Headline and optional column-break positions are selected
from locally detected ink bands and genuinely blank rows, not model coordinates.
The existing headline renderer rejects dropped prefix text and cuts through ink.
Ordinary body-size estimates must reference local ink-height probes; Python caps
the estimate by the selected probe heights. The model still has to identify genuine
body text rather than a heading or photo, and final visual review checks that choice.
If safe headline isolation is unavailable, the intact source is retained; a failed
visual/readability check stays pending rather than fabricating a replacement title.

All trials live in runs/DATE/auto-collage/RUN_ID/DATE/. Human collage-review.json is
preserved. A failed trial does not replace the dated collage. A successful apply
uses auto-collage-review.json, rebuilds through the existing renderer, requires the
committed PNG hash to match the inspected sandbox PNG, then runs source/collage
replay before calling the existing exact-pixel approval gate. An already approved
unchanged dated collage is verified and retained without new API calls.

## Deterministic mapping proof

```bash
python -m ccsu_pipeline verify-mapping --date 2026-10-22
```

This regenerates each selected clipping from the original cached source bytes and
reviewed parts (including reading-order parts), then compares actual pixels. When
a collage exists, it replays the bound template, date, logos, source cards and
placements in temporary storage and compares the whole canvas pixel-for-pixel.
The trace records source SHA/page/parts, selected PNG SHA, component IDs, optional
headline transformations, collage image/frame positions, scale and logo state.
Every eligible story must occur once. Repeated detail panels are not accepted in
this one-page trace. A mismatched crop cannot be rescued by model approval.

mapping-trace.json records the complete chain. source-trace.json is a crop-only
trace used before automatic collage trials. Pixel replay proves provenance and
reproducibility; it does NOT prove sentiment, complete article grouping or that a
tiny body-size estimate is correct. Those still need live-model evaluation.

## Run modes

Map existing cached sources locally (no AI API required):

```bash
python -m ccsu_pipeline map-components --date 2026-10-27
# Optional --id CANDIDATE_ID maps one source page.
```

Review existing candidates using component IDs, without changing decisions:

```bash
python -m ccsu_pipeline auto-review --date 2026-10-27 --component-mapping --reviewer-mode shadow
```

Test collage ranking/rendering/verification on existing selected clips without
replacing the current collage:

```bash
python -m ccsu_pipeline auto-collage --date 2026-10-27 --reviewer-mode shadow
```

After live shadow validation, an unattended invocation can collect, scan, map,
review, rebuild clips, compose and review the local collage:

```bash
python -m ccsu_pipeline daily --auto-review --component-mapping --auto-collage --reviewer-mode apply --layout-backend paddle --collection-cutoff 06:40 --max-attempts 4 --retry-delay-seconds 300
```

On Windows, use run.cmd with the same arguments. The ordinary commands still use
their old path without these flags. API work is incompatible with --offline.
All review stages share the same provider instance, per-run budget and persistent
Gemini quota ledger. Extra collage ranking, correction and visual calls count too.
No sender runs and no scheduler is installed or changed.

## Optional layout dependency and server setup

OCR/publisher mode uses the already installed dependencies and local OCR cache.
It can miss photographic components; such stories must stay pending if no catalog
region safely covers them. For photo-rich full-page automation, install and validate
the optional Paddle backend in a separate environment before enabling it:

```bash
python3 -m venv .venv-layout
.venv-layout/bin/python -m pip install -r requirements.txt -r requirements-layout.txt
.venv-layout/bin/python -m playwright install chromium
# Install Node.js and npm dependencies per the existing setup documentation.
```

Paddle's first explicit use downloads its local model weights. This is a local
layout detector, not a hosted AI API. The optional environment is not bundled or
installed into the working environment by this change. CPU/RAM/latency and Hindi
newspaper accuracy need deployment tests; general document detectors are not
guaranteed to group these newspapers correctly.

Use the Ubuntu example configs with --config config.ubuntu.example.json and
--collage-config collage-config.ubuntu.example.json on Ubuntu. They select
Playwright Chromium and Linux date fonts. The existing Windows configs are left
unchanged. Install the configured fonts and browser system dependencies on the
server. Publisher-only saved sessions must be provisioned separately; Windows
browser profiles, passwords and sessions are not included in the source ZIP.

Gemini key, project quotas and access still need secure server configuration.
The shipped model is a starting configuration, not an accuracy certification.
There is no live API key or live Gemini/Paddle accuracy validation in this package.
See AUTO-REVIEW.md for environment variables and request/token budgets.

## Validation and limits

The saved 22 October nine-article edition was copied into a QA folder. All nine
source crops and the complete collage replayed exactly, and checksums confirmed
that the original selected/collage files were unchanged. All fourteen saved
23 October source crops also replayed exactly. Cached OCR mapping was exercised
on real Janwani and Amar Ujala pages without contacting publishers or an AI API.

These are regression/provenance checks, not proof of new-day semantic accuracy.
Live Gemini calls and actual Paddle inference remain unvalidated. Difficult
headlines, missing detection components, continuations and poor single-page fit
still produce an exception queue. A bad layout cannot lower the existing 26px
body-text, 90% fill, complete-coverage or sentiment requirements. No fully
unattended method can guarantee a correct semantic crop for every changing page.
