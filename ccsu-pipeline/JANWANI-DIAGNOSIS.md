# Janwani date selection — 21 October 2026

Two separate problems were confirmed using Python Playwright and the public
Meerut viewer. No login or desktop automation was required.

## Adapter bug: missing archive mode

The old collector requested `index.php?mod=1&pgnum=1&edcode=71&pagedate=DATE`.
Requests for 16, 20 and 21 October all returned an actual 20 October image and
`pgdate1=2026-10-20`. Some other date inputs echoed the requested date, which
was misleading. Our actual-image/date validation rejected the mismatch.

Following Archive → 16 October → GO navigated to
`index.php?pagedate=2026-10-16&edcode=71&subcode=71&mod=1&pgnum=1&type=a`.
Selecting page 2 then navigated to
`epaper_1_2_71_2026-10-16_a.html` and returned the correct 16 October page 2.
The missing archive mode was the cause of incorrect older-date selection.

The collector now uses that dated archive route for every page. It validates the
actual date, edition, page, positive page count and dated image path before any
PDF request. Report source links use the same working route.

## Today's requested edition is separately unavailable

| Requested date | Correct archive route result |
| --- | --- |
| 16 October | Correct date and image; 12 pages |
| 20 October | Correct date and image; 12 pages |
| 21 October | Requested date echoed; **zero pages and no page image** |

The viewer's `retedition.php?edcode=71` response was `2026-10-20`. Its Archive
calendar's registered-date list also ended at 20 October. This supports reporting
21 October as unavailable through the tested viewer at the time of checking.
It does not establish why the publisher has no registered edition for that date.

The corrected collector stops with: “Janwani Meerut edition unavailable for
2026-10-21: archive viewer returned zero pages”. It does not substitute 20 October,
start OCR on an empty edition, or release the incomplete five-paper batch.

Raw diagnostic responses and route observations remain locally under
`work/janwani-diagnosis/` in the workspace.
