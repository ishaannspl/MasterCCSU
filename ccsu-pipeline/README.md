# CCSU clipping pipeline — Meerut

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


Python + Playwright collectors for **Hindustan Hindi, Janwani, Dainik Jagran,
iNext and Amar Ujala**, with a common local OCR engine, review report and clip
manifest. Local adaptive collage rendering is included; see `COLLAGE.md`.
The review agent is **Claude** (`agent_run.py`, the `claude` CLI logged in with `CLAUDE_CODE_OAUTH_TOKEN` in `.env`): it makes the editorial/visual
judgements, Python does collection, OCR, crops, layout and the gap check. Group delivery remains deferred; no sender is included.

For the complete downloadable package, begin with **START-HERE.md**. The local
`run.cmd handoff` command exports a validated final collage for your existing
sender; see **WHATSAPP-INTEGRATION.md**. The Claude editorial/visual review stage
is required after collection;
final collage visual review remains a separate gate, with an optional sandboxed
API workflow described in COMPONENT-WORKFLOW.md. A fresh installation does not include private
publisher sessions.

**Selection includes positive and neutral CCSU news.** Read `SELECTION-POLICY.md`
and `selection-policy.json`. Complete-article review and direct CCSU involvement
are required. Exam forms, deadlines, results, fees and other factual student notices
qualify. Negative/mixed coverage and venue-only mentions stay excluded. Previous
policy approvals require reassessment; old dated snapshots retain their old policy.

Candidate discovery now uses **explicit CCSU institutional names and abbreviations only**.
Generic university terms, CCS alone and Charan Singh alone do not create candidates.
This applies to new collection and cached replay; complete-story editorial review
still checks direct university involvement before approval.

Every eligible article from **every newspaper is retained**, even when another
newspaper covers the same event. Deduplication is limited to repeated captures
within the same newspaper/date. Independently headed notices in a publisher group
can receive source-bound separate reviews; adverse content inside the same article
must never be removed. See `ARTICLE-BOUNDARIES.md`. The current collage policy
requires one 3332 x 3744 page with all eligible stories. An unreadable fit stays
pending; it cannot discard news or silently create extra pages.

## Run on this computer

Open PowerShell in this folder:

```powershell
.\run.cmd run
```

The launcher uses this folder's virtual environment, or the existing installed
`../inext-extractor/.venv` environment. It works with the desktop locked; it does
not use desktop computer automation. The computer must be running and online.

For a new computer, install Python 3.10+, Node.js 20+ and Microsoft Edge, then:

```powershell
.\setup.cmd
```

If Python is not on PATH, supply `-PythonExe 'C:\path\to\python.exe'` to setup.
The CMD wrapper uses a process-only PowerShell execution policy and does not
change the saved Windows policy. The first fresh OCR run downloads Hindi/English
models. Newspaper images remain local.

## Dated runs, caching and configuration

```powershell
.\run.cmd run --date 2026-10-21
.\run.cmd collect --date 2026-10-21
.\run.cmd run --date 2026-10-21 --offline
.\run.cmd run --date 2026-10-20 --publications janwani --offline
.\run.cmd daily --collection-cutoff 06:40
```

`config.json` paths resolve relative to that config file, independent of the
terminal's working directory. The default date uses Indian time. The configuration
selects publications, saved sessions, OCR workers, cache and output folders.
Amar Ujala includes **main and My City**. Other Amar supplements are excluded
unless explicitly configured; the report records section names for every page.
These adapters implement Meerut only.
Janwani uses its dated Archive route; the plain `index.php?pagedate=...` query
can silently return its latest edition. A zero-page archive is unavailable, not
an empty newspaper successfully scanned. See `JANWANI-DIAGNOSIS.md`.
Page numbers are viewer sequences; printed numbers can differ because of jackets
and advertising inserts. Section names distinguish main and My City pages.

Collectors validate requested dates and edition/page metadata. They never silently
substitute yesterday's newspaper. Missing/unpublished editions, denied access and
failed pages make the batch incomplete. A 401/403 stops further asset requests in
that publisher's request stream. Temporary server/rate-limit failures have bounded
backoff; this is not an aggressive retry loop.

Collection resumes using previously downloaded PDFs/images and article JSON.
`--offline` replays only a validated complete collection, with no newspaper calls.
OCR is cached by source-image hash. Keep one active run per date/cache; a lock
prevents overlapping processes. If a crashed job leaves `.cache/locks/DATE.lock`,
check the recorded process ID is no longer running before removing that exact file.
Use a fresh cache folder when intentionally fetching a corrected edition.

The default two OCR workers are shared across publications. Full-page OCR finds
Hindi/English CCSU aliases; strong crop matches are OCR-checked again. Hindustan
searches publisher story text and linked-picture maps, with OCR for pages lacking
story text. Local OCR can miss degraded text and stories using only a person's or
department's name. Zero recognized aliases is not proof of no coverage.

## Authentication

Session files are credentials. `.auth/`, browser profiles and caches are excluded
from Git and downloadable code packages. Never put passwords in `config.json`.
Daily collection never submits Google credentials.

Amar Ujala: use `amarujala_session.py open-login` with the Python environment to
open normal Edge. Complete Google sign-in yourself, return to the publisher and
close that dedicated window. Then run `amarujala_session.py verify`. It tests the
edition and full page-3 image twice and exports only publisher state. Use
`amarujala_session.py check` for a later health check. On this computer, a verified
publisher state has already been copied into `.auth/amarujala.json`.

Hindustan: the copied OTP session worked in the 21 October collection. To renew,
run `.venv\Scripts\python.exe publisher_login.py hindustan` (or use the sibling
iNext virtual environment). Sign in with the publisher email/OTP controls and
press Enter in the terminal after completion. The same helper supports Jagran and
iNext if those publishers require sign-in. Access must still pass collection;
saving cookies alone is not proof of a valid subscription.

Expiry or subscription failure stops that publisher's collection and is visible
in the combined manifest. Publisher changes/CDN policies may require an adapter
update even when login works.

## Review and high-quality output

```text
runs/YYYY-MM-DD/
  manifest.json          # all requested publications and candidate records
  ready-clips.json       # approved clips only, with explicit delivery gate
  report.html            # crop cards and full-page preview links
  decisions.json        # source-bound review decisions
  selected/*.png        # current approved positive/neutral clips only
  selection-audit.json  # policy, assessments and selection reasons
  PUBLICATION/
    collection.json
    manifest.json
    candidates/*.png
    pages/*.jpg
```

PDF clips render at 300 DPI. Amar Ujala clips retain original publisher image
pixels; upscaling is not described as extra resolution. The viewer sometimes
returns WebP under a JPG URL; the pipeline normalizes it losslessly for OCR.

Publisher rectangles can be wrong, split titles from bodies, contain multiple
stories or omit sidebars and continuations. Janwani joins title/body regions;
Jagran joins adjacent split headings. Tall overlapping sidebar maps are treated
as unreliable. Where no reliable map exists, OCR proposes a region and explicitly
requires review. **An OCR block is not guaranteed to be a whole article.**

For initial validation, every candidate starts pending review. Compare the crop
with its full page, include associated photographs/sidebars and inspect continuation
notices. Exclude incidental location mentions and unrelated universities.

```powershell
.\run.cmd review --date 2026-10-21 --id CANDIDATE_ID --decision accept --bbox 100 200 400 700 --headline "Verified headline" --sentiment positive --relevance direct_ccsu --category research --adverse-context none --selection-evidence "CCSU researchers produced the reported research outcome; the complete article establishes their role." --complete-article-reviewed --note "Complete article and photograph checked"
.\run.cmd review --date 2026-10-21 --id CANDIDATE_ID --decision reject --note "Unrelated university"
.\run.cmd run --date 2026-10-21 --offline
```

Crop coordinates are PDF points, including Amar's virtual 180-DPI image page.
The exported candidate records include current bounds and original-source SHA256.
`review-packet.json` groups pending candidates and low-confidence pages with their
original source files. `proof --date DATE --id ID` generates full-resolution review
images and the exact pixel-to-point coordinate scale. Repeated `review --part`
rectangles support an irregular story footprint without including a neighboring
article; the selected parts retain their original positions on a white background.
Approvals bind the exact reviewed bounds and source hash. If source bytes change,
old decisions are invalidated. Low-confidence/empty OCR pages also require a
whole-page review; use their `review_id` from the publisher manifest with the
same review command and `--decision accept` after inspection. Failed downloads
or failed page processing cannot be overridden as successful by a review decision.

The pipeline does not claim fully unattended article segmentation. Keep review
enabled until accuracy and crop completeness have been validated over representative
editions. Fully automatic release needs an agreed error tolerance and additional
layout validation, especially for image-only Amar Ujala pages.

## Exit codes and future collage handoff

Exit `0`: requested run complete with no pending review. Exit `3`: processing
completed but review is pending. Exit `2`: incomplete collection/processing.
Diagnostic runs selecting fewer than all configured papers always have
`delivery_allowed: false`, even if their individual processing is complete.

The eventual collage integration should read `ready-clips.json`, check
`delivery_allowed`, then resolve each clip's `image_file` relative to that manifest.
Records include publication, edition, date, section, page, source/crop hashes,
coordinates and review status. Deduplicate sends by date + publication + section
+ candidate ID, and record a delivery receipt only after sending succeeds.
No messages are sent by this package.

The local morning workflow starts collection before the 7 a.m. target, with bounded
retries until 06:40 and a visual-review pass. See `DAILY-RUNBOOK.md`. It prepares local
clips and reports only. WhatsApp/collage integration remains deferred. A publisher
delay or unresolved crop keeps the result incomplete rather than forcing release.

## Tests

```powershell
..\inext-extractor\.venv\Scripts\python.exe -m unittest discover -v
```

83 tests cover date/edition parsing, aliases and Unicode spacing, actual Tesseract
TSV shapes, publisher geometry, wrong-date rejection, WebP/JPG response handling,
empty OCR review, source-bound approvals, incomplete/selected batch delivery gates
and duplicate-run locks, bounded daily retries, access-failure stops, cutoff handling,
source-resolution proofs, multipart crops and positive/neutral selection and negative/mixed export gates. See the dated validation report for live-run results.

## Local adaptive collage

See COLLAGE.md and collage-config.json. Run `run.cmd collage --date DATE`, fill the
source-bound collage-review.json ranks/details, rebuild and inspect, then approve
the exact preview hash with `collage-approve`. The Claude review agent now
performs those steps after clipping review. A small centred newspaper logo is added at most once per article, only if a readable publisher masthead
is absent above the original clipping. A small byline alone is insufficient. Detail panels get no repeated headers,
and no duplicate news headline or extra caption is added. Layouts use intact
images plus source details whose provenance remains in the manifest;
space omissions do not change editorial approval. Only complete, reviewed batches
produce collage.png; incomplete days remain local previews. No sender is configured.
The final owner-supplied PDF template replaces the earlier 292x329 preview.
Its embedded artwork retains the resolution supplied in that original.

## Final collage template and headings (22 October 2026)

The default collage now uses the owner's final PDF template rendered to 3332 × 3744.
COLLAGE.md documents reviewed original-pixel headline enlargement and optional
complete-body column reflow. All nine articles fit on one page, with
unchanged positive/neutral filters.

## Single-page collage requirement (22 October 2026)

The latest owner requirement supersedes pagination: exactly one template/page with
all eligible news, priority-based sizing, close-set larger printed headings and
subtle article borders. Default `overflow: single_page`, no repeated details.
All nine current articles fit; regression tests cover the one-page release gate
and historical multi-page compatibility. No articles or full body text are omitted.

The latest newspaper-heading correction adds a clear Janwani masthead above its
byline-only clips, enlarges publisher logos (including Hindustan), gives all
articles a 16px border inset, and keeps the story immediately under its heading.
No article selection or complete body/photo content is removed.

Short notices now use compact frames instead of large empty cards. Every article
must fill at least 90% of its usable frame, while keeping 16px inner padding and
consistent gutters. Complete source columns, original printed headings and
source-bound reviewed compositions provide flexibility without dropping news.
