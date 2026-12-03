# Complete articles and duplicate scope

Source-page review can recover a real story missed by OCR. Record it in the dated
`candidate-additions.json` with version 1, date and an articles list. Each discovery
requires publication, section, page, a stable lowercase/hyphen key, source_sha256,
headline, exact verified_source_text containing an explicit CCSU alias,
bbox_points, complete_source_page_reviewed=true and a concrete source-page note.
Discovery alone never approves a clip: normal whole-article selection and crop
review must still pass. Changed sources, invalid bounds or incomplete evidence
fail closed. No publisher cache/source bytes are changed by this recovery route.

The owner clarified on 22 October 2026: keep every eligible story from each
newspaper, even if the same event is covered in other newspapers. Remove repeated
captures only within the same newspaper/date. There is no cross-newspaper topic
suppression or one-story-per-paper limit. Same-pixel captures are automatically
compared only within one newspaper/date; other overlap/duplicate decisions require
source-bound review with retained clipping IDs. Distinct factual updates remain.

A publisher rectangle may group independent articles. The reviewer must inspect
the complete page, independent headings, borders, body flow, photos and continuations.
Do not classify a whole group as mixed merely because an independent neighboring
box is negative. Record dated article-boundaries.json parents, exact source hashes,
independent_articles_verified=true, a concrete boundary note, and all child articles
with stable keys, headings and complete source parts. Every child then receives its
own normal policy assessment, including rejection of genuinely adverse articles.
Never remove an adverse passage belonging to the same article to make it eligible.
A changed source invalidates its boundary review.

Source parts default to their printed positions. When that would leave a gap for a
separate neighboring article, reviewed parts may be assembled in reading order.
Use --part for every complete component, --parts-layout reading_order and
--parts-width-points for the verified column width. Preserve original printed text,
headlines, body, photos and continuations. Each component is resized uniformly;
no rewriting or generated text. Components, order and width bind editorial approval,
and the final PNG binds collage review. Inspect the resulting whole story.

The daily report and ready-clips.json contain all selected clippings. Collage pages
continue until every eligible clipping is included. A per-page capacity is not a
reason to discard a story. Inspect and approve each exact page separately; no final
collage set is released until every page and the complete-batch gate pass.
