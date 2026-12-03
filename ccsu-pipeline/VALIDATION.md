# Adaptive daily collage and local handoff — latest revision, 22 October 2026

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


121 tests pass. The standing daily approach adapts the layout to the actual
articles and priorities; dated coordinates are not a fixed grid. All nine complete
stories fit on one 3332 x 3744 page, with 16px border insets, enlarged original
headlines and nine subtle official publisher logos. Minimum body-glyph estimate
is 26px. Image fill is 94.12% of usable space after reserved logo/padding areas;
the least-filled article frame is 93.18%. Raw image occupancy is 81.21% and is
reported separately. No complete story, source body block or photo is omitted.

The date is now 72px (previously 50px), left aligned after DATE on baseline y686.
Pixel comparison confirms the article area is unchanged by the date revision.
The final one-page PDF losslessly embeds the inspected PNG. Local browser checks
load nine filtered images, nine report images and one collage, with no broken images.

The new local handoff checks complete coverage, current source/policy/review/config
hashes and exact collage pixels before exporting one PNG plus JSON. Tests reject
incomplete or unreviewed runs, changed images/inputs, wrong dates and escaping paths.
It sends nothing. Code bundles exclude private sessions and installed dependencies.
The Codex editorial and visual review stage is still required on future days.

Earlier layouts and test counts below are historical, superseded snapshots.

# One-page collage — earlier revision, 22 October 2026

The owner requires one 3332 × 3744 page for all news. Nine complete articles now fit
with close-set larger printed headings, prioritised sizing, subtle article borders
and no duplicated detail excerpts. Minimum body-glyph estimate remains above 26px;
image occupancy is above 90%. Editorial filters and all nine source clips are
unchanged. The two-page results below are historical, superseded deliverables.

# Final template and enlarged headlines — 22 October 2026

101 tests pass. The owner's final PDF replaces the small preview. All nine currently
approved articles retain their original printed headline pixels, enlarged once,
with complete body text and photographs. Hindustan and Jagran LLM bodies flow into
reviewed columns; their source rows are retained unchanged. Exact body/photo pixel
comparisons and every rendered panel comparison passed. Both final pages are
3332 × 3744. Current selection filters and owner exclusions are unchanged.
Historical verification below describes earlier layouts/assets.

# Team comparison and owner sports exclusion - 22 October 2026

The owner declined the RGPG basketball win/CCSU runner-up report. It and all
related photo details are removed from selected output and both final collage pages.
Nine complete clippings remain: Hindustan 4, Janwani 3, Jagran 1, Amar Ujala 1;
one positive and eight neutral. Every retained clipping occurs once across two
approved pages with no space omission. Source hashes, crop/policy bindings, every
placed image pixel and local browser image loading checked. Code is unchanged
since the 96-test pass; this revision changes reviewed data and preferences only.

The manual reference has 11 panels, ten after the same sports exclusion. Eight
main panels match. Two whole panels are intentionally excluded: Hindustan ANPR
security (mixed context) and Janwani NAS College history examinations (affiliation
alone). The separate Botany notice already appears inside the manual LLM panel;
it is not extra unique news. Independent adverse/generic neighboring items in
manual/publisher groups remain filtered. See the dated manual-comparison index.
Earlier dated states below are historical.

---

# Every qualifying newspaper clipping retained - 22 October 2026

96 tests pass. Same-story coverage from different newspapers is retained.
Repeated same-paper/date captures are removed, with explicit retained-ID checks.
Independent source-bound article splitting separates Hindustan and Jagran LLM
notices from separately headed adverse briefs; Hindustan Botany notice also qualifies.
The final set has 10 complete selected clippings: Hindustan 5, Janwani 3, Jagran 1,
Amar Ujala 1; iNext has no approved clipping. One positive and nine neutral.
All 92 pages processed and source hashes verified; no pending reviews or missing paper.

Two visually approved 3332 x 3744 collage pages each contain five full articles;
every eligible article appears once. Image occupancy is 93.10% and 93.31%;
estimated minimum body glyph height is 31.54 and 36.19 output pixels. One reviewed
same-story full photograph detail fills spare space; no duplicate full story,
extra logo on a detail, duplicate article headline or explanatory collage caption.
Every placed article/detail matches the selected source pixels after uniform scaling.
Both pages require exact-hash inspection before release; stale extra pages are removed.
Local report/preview images load, all previous seven clips retain their original pixels.
No WhatsApp delivery or scheduler/account changes. University template remains soft.

This is a filtered-output correction to the same dated run. Prior decisions and
collage are retained under the dated history folder. Earlier states below are historical.

---

# CCSU-only shortlist and complete daily run - 22 October 2026

87 tests pass, including regressions for generic university names, unrelated
Charan Singh references, explicit CCSU variants, OCR discovery and cached text replay.
The former 43-candidate shortlist is now 14; 29 broad matches are removed.
All five Meerut editions were collected, with 92 pages processed and source hashes
verified. Seven complete clips qualify: one positive and six neutral. Negative/mixed
stories and duplicate crop proposals are excluded; no candidate or page review is pending.

The approved 3332 x 3744 collage retains six complete articles with 91.49% image
occupancy, estimated minimum body glyph height 29.34 output px, and three small
centred publisher logos where branding was absent. Janwani bylines already identify
the paper. One lower-priority CCSU runner-up sports report is omitted for space
and remains available as a selected clip. No extra headlines/captions or detail panels.
Full and reduced previews inspected; all article pixels checked against their
complete selected sources; local report and collage images load in headless Edge.
The 292 x 329 university template remains soft. No external delivery occurred.

This heartbeat arrived at 10:47 IST, after the 07:00 target; collection began around
10:49. The 07:00 target was not met. Cause of the late trigger is unestablished and
the schedule is unchanged. The initial collection plus scan took 1674.13 seconds;
the final cached rebuild took 25.74 seconds, excluding editorial and layout review.
Dated verification and collection history are preserved under runs/2026-10-22.

Earlier dated validation below records previous states.

---

# Adaptive collage validation — 21 October 2026

83 tests pass. Today’s local 3332x3744 collage includes two complete clippings and
three labelled source-detail panels, with subtle centred official newspaper logos. Original
article proportions and full story content are preserved. Ranked layout fills
95.40% of the article area with images; labels and narrow spacing occupy most of
the remainder. Estimated minimum full-story body glyph height is 28.53 output px.
The one-article case uses an intact enlarged story plus source excerpts with provenance in the manifest
and reaches 96.71% image occupancy. Crowded layout tests verify ranked omissions,
strong-story prominence, preserved aspect ratios, stale pixels/input rejection,
negative/mixed exclusion and incomplete-coverage release blocking.

Full/reduced previews were visually checked; the local HTML preview loaded. The
existing 06:15 task now includes ranking, collage rendering and exact-image visual
approval; schedule unchanged. Janwani is still unavailable, so the collage is a
reviewed preview with posting disabled. No messages were sent. The template is a
292x329 source preview; full output dimensions cannot restore its branding detail.
See COLLAGE.md, collage-config.json and dated collage/verification.json.

Earlier validation below records prior stages and their then-current test counts.

---

# Adaptive collage validation — 21 October 2026

82 tests pass. Today’s local 3332x3744 collage includes two complete clippings and
three labelled source-detail panels, with subtle centred official newspaper logos. Original
article proportions and full story content are preserved. Ranked layout fills
92.69% of the article area with images; labels and narrow spacing occupy most of
the remainder. Estimated minimum full-story body glyph height is 28.53 output px.
The one-article case uses an intact enlarged story plus source excerpts with provenance in the manifest
and reaches 95.25% image occupancy. Crowded layout tests verify ranked omissions,
strong-story prominence, preserved aspect ratios, stale pixels/input rejection,
negative/mixed exclusion and incomplete-coverage release blocking.

Full/reduced previews were visually checked; the local HTML preview loaded. The
existing 06:15 task now includes ranking, collage rendering and exact-image visual
approval; schedule unchanged. Janwani is still unavailable, so the collage is a
reviewed preview with posting disabled. No messages were sent. The template is a
292x329 source preview; full output dimensions cannot restore its branding detail.
See COLLAGE.md, collage-config.json and dated collage/verification.json.

Earlier validation below records prior stages and their then-current test counts.

---

# Adaptive collage validation — 21 October 2026

81 tests pass. Today’s local 3332x3744 collage includes two complete clippings and
three labelled source-detail panels, with subtle centred newspaper names. Original
article proportions and full story content are preserved. Ranked layout fills
92.69% of the article area with images; labels and narrow spacing occupy most of
the remainder. Estimated minimum full-story body glyph height is 28.53 output px.
The one-article case uses an intact enlarged story plus labelled source excerpts
and reaches 95.25% image occupancy. Crowded layout tests verify ranked omissions,
strong-story prominence, preserved aspect ratios, stale pixels/input rejection,
negative/mixed exclusion and incomplete-coverage release blocking.

Full/reduced previews were visually checked; the local HTML preview loaded. The
existing 06:15 task now includes ranking, collage rendering and exact-image visual
approval; schedule unchanged. Janwani is still unavailable, so the collage is a
reviewed preview with posting disabled. No messages were sent. The template is a
292x329 source preview; full output dimensions cannot restore its branding detail.
See COLLAGE.md, collage-config.json and dated collage/verification.json.

Earlier validation below records prior stages and their then-current test counts.

---

# Current validation: positive and neutral CCSU news (v2)

The owner revised the rule on 21 October: include positive and neutral CCSU news,
including exam forms/results/deadlines and factual student notices. Negative and
mixed coverage remains excluded; unclear cases stay pending. See SELECTION-POLICY.md.

73 regression tests pass. The actual CLI accepted the reviewed neutral notice and
positive event, and blocked a negative acceptance without changing decisions.
Today's offline rebuild: 66 pages, 2 selected (1 positive iNext event, 1 neutral
Amar Ujala exam-form notice), 20 exclusions, no pending reviews. Source hashes,
crop/policy bindings and both report images verified. Janwani is missing, so the
batch remains incomplete with delivery disabled. The existing 06:15 task now uses
the revised policy; timing is unchanged. Today's ZIP and the code ZIP were refreshed.

The older validation below describes strict-positive v1 historical snapshots.
The 16/20 October reports/ZIPs have not been reclassified under v2.

---

# Strict positive selection validation — 21 October 2026

The owner selected **Strict positive CCSU news**. **68 regression tests pass.**
Keyword/OCR hits remain candidates. A complete-article assessment must establish
positive meaning and direct CCSU involvement before an image enters selected/.
See POSITIVE-SELECTION.md and selection-policy.json.

| Newspaper | 16 October pages | Positive clips | Excluded candidates |
| --- | ---: | ---: | ---: |
| Hindustan Hindi | 24 | 3 | 4 |
| Janwani | 12 | 0 | 5 |
| Dainik Jagran | 30 | 1 | 13 |
| iNext | 14 | 0 | 7 |
| Amar Ujala | 28 | 2 | 30 |
| Total | 108 | 6 | 59 |

All 65 archive candidates and all page reviews are resolved. The complete-batch
gate is true, with six positive article clips. The earlier 14-image broad selection
has been superseded. Routine exam notices, security coverage and venue-only event
listings were removed. Source/crop history remains under policy-history/ for audit.

20 October Janwani: 12 pages, one positive research clip, four exclusions, no pending
review. Its selected-publication diagnostic gate remains false. The Brazil congress
story qualifies: CCSU research on AI risks is not adverse coverage about CCSU.

21 October: 66 pages, one positive iNext Dandiya event clip, 21 exclusions and no
pending review. The batch remains incomplete because Janwani's correct archive
viewer returned zero pages. The legal-aid venue listing and exam-form notice no
longer qualify. Older dates are never substituted for today.

Eight selected images across three dates passed source/crop hash and policy-binding
checks; all report images loaded with the positive-policy banner visible. The final
manifest and image-export boundaries independently enforce selection assessments.
Changing source bytes, crop parts or policy invalidates approval. A live CLI test
confirmed that neutral acceptance is rejected without altering saved decisions.

The active daily task now follows this policy, starts at 06:15 Indian time, stops
starting edition retries at 06:40 and targets local output by 07:00. Its first
scheduled morning execution is still unobserved. Keep the computer and Codex app
running. Unclear meaning/role stays pending; missing editions and access failures
remain incomplete. Python prepares OCR/proofs and enforces gates; scheduled Codex
provides the semantic/visual review. No external sentiment/OCR API is configured.

Earlier live tests verified bounded unavailable-edition retries and a single-attempt
stop on an empty Amar publisher session. Valid subscribed Hindustan and Amar session
reuse also passed. No daily Google credential submission is required.

The earlier 108-page processing pass took 722.51 seconds with some OCR already
cached. This is not a cold full collection/OCR/semantic-review benchmark or a 7 a.m.
guarantee. Image-only OCR can still miss relevant stories.

Current final images are selected/*.png and ready-clips.json, not the candidate
folders or old historical proof ZIP. PDF clips use 300 DPI; Amar retains native
publisher pixels. WhatsApp/collage integration is deferred; no messages were sent.
