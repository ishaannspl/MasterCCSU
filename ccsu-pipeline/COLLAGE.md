# Daily newspaper collage

The owner authorised local collage generation on 21 October 2026. WhatsApp/group
delivery remains deferred. Canvas: **3332 × 3744**, with the supplied university
header/footer preserved and the current issue date inserted. Each unique article gets at most one small official newspaper logo, centred above
the full clipping when a readable publisher masthead/logo is absent above that clipping.
A small publisher name inside the byline does not replace the newspaper heading.
Record the source-bound `masthead_present` boolean and `masthead_review_note`;
retain `branding_present` as the broader fact about any publisher mention.
Do not add another logo if a readable masthead already exists in the source.
Do not repeat the logo above photo/text detail panels. Preserve the original news
headline; never add a duplicate headline. The owner requests no
written newspaper label and no text underneath the logo. Same-article detail
provenance remains in the manifest, without extra captions on the collage.

`collage-config.json` controls template path, article area, logo size, spacing,
ranking weights and layout limits. `header_style: logo_once` applies the missing-brand
rule; `none` adds no external header. Logo height is reserved only where a logo is
actually needed, so duplicated headers do not consume article space. The owner supplied
`assets/CCSU-collage-template.pdf` on 22 October 2026. Its page is rendered to
`assets/collage-template-final.png` at the exact 3332 × 3744 canvas; the final PDF
replaces the earlier 292 × 329 preview. The supplied PDF includes raster artwork,
so its embedded university crest/photos retain their supplied detail. The empty
date field is filled directly, preserving the template background.

## Larger printed article headlines

The owner requested larger headlines matching the team's manual collage. Record
`headline_presentation` for every current article in `collage-review.json`, bound
to the already verified source/image/policy hashes. Review `lines_pixels` as the
original printed headline bands, `body_start_y`, a headline `scale` (0.35–3.5),
and a concrete `note` with `reviewed: true`. Source headline pixels are rewrapped
only at white gaps and printed once. No OCR transcription, generated headline or
font substitution is used. Inspect the result for complete Devanagari marks.

When needed, `card_width_pixels` provides room for an enlarged heading. Optional
`body_split_y` (or a reviewed `body_split_ys` list) moves the complete source body into columns in reading order,
left then right; every cut must be a verified blank source row, outside photos/text.
All body rows, subheadings, bylines and photos are retained without alteration.
Original selected clippings remain unchanged. Presentation cards are separate
`collage/article-cards/` files with source and output hashes recorded in the
collage manifest. The headline/body boundary check fails if it would discard any
other source text. Inspect title attributions that share a line with body text.

The geometry uses the resulting card size and a source-based body-glyph estimate.
An optional reviewed `standfirst` block can enlarge an unusually small printed
bullet-summary block once. Record its original rectangle, uniform scale, source
glyph size, remaining-body glyph size and note. The entire block is retained;
all remaining body rows/photos are retained unchanged. Source/output rectangles
and the effective minimum glyph size are recorded in the presentation manifest.
Optional detail coordinates always refer to the original selected PNG, never the
reflowed card. Details carry no second headline, newspaper logo or caption.

## Ranking and layout

Only current policy-approved positive/neutral clips in ready-clips.json can enter.
Negative/mixed/uncertain, stale-source or changed-pixel clips cannot bypass the gate.
The reviewer scores importance, positivity, urgency and newspaper prominence 0–5,
with a specific reason. Weights: **40 / 30 / 20 / 10**. Neutral positivity is zero;
important urgent notices can still outrank minor positive events. Scores are editorial
judgments, not probabilities. Suggested anchors: importance 1 = minor mention,
3 = material department/student impact, 5 = major university-wide achievement or
decision; positivity 1 = modest benefit, 3 = clear beneficial development, 5 = major
achievement; urgency 0 = no action deadline, 2 = approaching date, 5 = immediate
action; prominence 1 = small brief, 3 = substantive story, 5 = lead/front-page feature.

The solver tries aspect-aware rows/columns and a large leading story with a nested
supporting grid. Complete clippings retain all approved content. Original body/photo pixels are preserved;
reviewed headline enlargement and column reflow follow the rules above. A score of 80+, importance 5 or positivity 5 requests a dominant story; at least 40% of the
unique full-article area goes to it when there are multiple articles. Shape and
readability determine upper/left placement; a large lead need not be geometrically
centred. Strong stories are prioritised before space is allocated.

The owner now requires exactly **one collage page containing all eligible news**.
The default `overflow: single_page` keeps every article in the layout and never
creates a second page or silently drops a lower-ranked article. `max_articles: 12`
is the configured design capacity; today's nine stories fit on one 3332 × 3744 page.
The ranking weights remain 40/30/20/10 and the editorial filters are unchanged.
Urgent lead stories get more space; the positive faculty research story is placed
alongside the compact Botany notice. Same-event coverage from different newspapers remains separate.

Nested tile layouts and adjustment of shared tile edges balance shape, priority,
body readability and occupancy. Small subtle borders separate articles. The
current single-page layout uses no repeated body/photo excerpts. Its headline
bands are tightly trimmed and use a four-source-pixel gap before the article body;
original printed headings appear once, at a prominent size relative to body text.
A source headline that was already disproportionately huge can be normalised
(`scale` 0.35–3.5); smaller print is enlarged. Use source-based, visually checked
column breaks to retain all text/photos compactly, never summaries or omissions.

The minimum ordinary body-glyph height remains 26 output pixels. Intentional inner
padding and the publisher-heading band are reserved before fitting images.
`image_fill_of_available_space` must reach 90% after those reserved areas; raw
`image_occupancy` and `reserved_spacing_fraction` are recorded separately. The
16px inset keeps every article and logo away from its border. Cards align at
the top so the publisher heading stays close to the story. Publisher logo height
is now up to 44px (previously 32px), improving Hindustan readability. These checks
are supported by full-size visual review. An unworkable
batch must remain `layout_adjustment_required`, with all articles retained in its
one-page draft. Do not lower the readability gate, force approval, drop stories
or produce another page to bypass the owner's requirement.

Short notices must not sit inside oversized empty frames. `min_article_fill: 0.9`
requires every complete article image to fill at least 90% of its own usable frame,
after the logo band and inner padding. Check the source image visually too: a
large white area baked into an image cannot be justified by its bounding box.
Move neighbouring boundaries, enlarge the original heading where useful, or
reflow complete source body blocks at verified blank rows. Preserve reading order.
Reviewed `keep_together_boxes` inside headline bands keep date digits together.

For difficult mixtures, the reviewer can supply `layout_presentation` in the dated
review: `reviewed: true`, a concrete `note`, `config_fingerprint` of the loaded
configuration, `article_cards` mapping every article ID to its exact presentation
PNG hash, and `frames` mapping the same IDs to integer `[left,top,right,bottom]`
rectangles. This is a source-bound composition, not a fixed template for future
days. Missing stories, changed cards/configuration, overlap, tiny type, oversized
blank frames or a failed prominence gate block it. All ordinary release checks
still apply; inspect and approve only the newly rendered pixels.

This adaptive process is the standing daily design approach, not a one-day fix.
Use the actual story lengths, photographs and priorities to devise each day's
composition. Preserve the principles and review gates, not yesterday's tile
coordinates. The current date value is 72px, left aligned after the template's
`DATE:` label with the same baseline (y=686); these settings are configurable.

For sparse days, source-bound photo/body-text detail excerpts can fill the
remaining region, always alongside the complete article. Record excerpt identity in the manifest;
do not add explanatory captions to the collage. Never synthesise,
rewrite, distort or selectively remove adverse article content. Details are optional
and must be visually verified; a poor fit without useful details stays pending.
Zero eligible articles produces no invented collage. With `overflow: single_page`, all eligible stories must fit on that exact page.
Any failed fit blocks approval; another page is not an acceptable fallback.

## Daily review sequence

1. Finish editorial/crop review and rebuild the dated run offline.
2. Run `.\run.cmd collage --date DATE`. This writes `collage-request.json` and,
   if scores are missing, stops at `ranking_required` without a final image.
3. Save `runs/DATE/collage-review.json` using the request structure. Keep date,
   policy identity/fingerprint, source and image hashes. Fill scores, reason, `branding_present` (true/false after inspecting the full
   selected clipping for existing newspaper branding), and `body_text_pixels` (ordinary glyph height in the ORIGINAL selected PNG).
   For optional details use `box_pixels: [left, top, right, bottom]` in selected-PNG
   coordinates, `description` and `reviewed: true`. Review the actual excerpt first.
4. Run `collage` again. Inspect `collage/collage-preview.png` at full size and the
   reduced preview. Verify all full stories, official logos, original publisher captions, detail panels, date,
   header/footer, readability and omissions. If `layout_adjustment_required`, revise
   useful details/scores or justified layout settings and rebuild; never force approval.
5. Approve the exact inspected pixels:

```powershell
.\run.cmd collage-approve --date DATE --image-sha256 INSPECTED_PREVIEW_HASH --note "Complete stories, subtle centred official newspaper logos, without text underneath, date, proportions, detail excerpts and readability visually checked."
```

`collage/manifest.json` records rankings, layout bounds, scaling, omissions and image
hashes. Template, logo artwork, configuration, scores, selected clips or upstream changes require
a new build/review. New upstream clipping output invalidates an older final collage.
Historical multi-page configurations still require `--collage-page NUMBER`.
The current default allows exactly one page, so no second page should be produced.
Every page must pass exact-pixel review before final images are released. Final
images are `collage.png`, `collage-02.png`, and so on. Only a visually approved
complete set with full newspaper coverage becomes final output
with `posting_allowed: true`. Incomplete coverage can produce a reviewed local
`collage-preview.png`; it remains blocked for complete-batch posting. See the dated
`collage/index.html`. No uploading or sending occurs.
