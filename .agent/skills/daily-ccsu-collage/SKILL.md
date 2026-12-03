---
name: daily-ccsu-collage
description: Fetch today's archive pages from ccsuautomation.beforelive.in, review all CCSU stories per owner rules, fix crops/non-rectangular splits, build the single-page collage, verify visually, and approve.
---

# Daily CCSU Collage Automation (Local Companion to ccsuautomation.beforelive.in)

Follow this exact procedure whenever building today's CCSU collage from `https://ccsuautomation.beforelive.in` without modifying the server:

1. **Fetch & OCR-scan today's pages**:
   ```powershell
   D:\MASTER-CCSU\fetch-today.cmd
   ```
   (Or `python D:\MASTER-CCSU\fetch_and_prepare.py --date YYYY-MM-DD`).
   This logs into `ccsuautomation.beforelive.in` using `D:\MASTER-CCSU\site-sync.local.json`, downloads `/api/archive/<date>/zip/pages`, sets up `D:\MASTER-CCSU\collage-<d><mon>`, and runs offline OCR.

2. **Visual audit of all pages (`raw_pages/*.pdf`)**:
   - Render previews of every PDF in `raw_pages/` and inspect them visually so OCR misses (especially Amar Ujala & Hindustan) are caught and added to `runs/<date>/candidate-additions.json`.
   - Enforce owner selection rules from `D:\MASTER-CCSU\ccsu-pipeline\AGENT-PROMPT.md` and `AGENT-PASS1.md`:
     - Keep every distinct positive/neutral CCSU story across newspapers (never drop cross-newspaper coverage; only drop same-newspaper duplicates, where `amarujala` and `amarujala-ghaziabad` count as the same newspaper).
     - Priority: Vice-Chancellor (`कुलपति प्रो. संगीता शुक्ला`) stories are always kept and placed prominently at the top.
     - Reject exam cheating (`नकल` / UFM penalty lists), complaints/protests (`हंगामा`, `घेराव`, `आरोप`), degree errors, and venue-only mentions with no CCSU role.
     - Keep CCSU-organized inter-college tournaments (`अंतर महाविद्यालय` athletics/cricket etc.), excluding any neighbouring non-CCSU box/photo (such as ITI Saket or unrelated sports).

3. **Ruler-verified crops & zero blank holes**:
   - Render coordinate rulers (`x` red, `y` blue in PDF points) around every accepted story and write exact `bbox_points` in `batch_decisions.json`.
   - If an accepted story wraps around a rejected box/photo (L/U-shape), use `parts_points` + `parts_layout: "reading_order"` and (if multi-column) `headline_presentation` (`lines_pixels`, `body_start_y`, `body_split_ys`) so zero large white holes appear.
   - Apply decisions with `quick_review.py apply`, rebuild via `daily --offline`, and visually inspect EVERY `selected/*.png` clip edge-by-edge before packing.

4. **Pack, render, verify, and approve**:
   - Write `photo-force.json` listing exact IDs containing real photographs (and `-<id>` for text-only stories).
   - Run `quick_review.py rank`, `layout/simplepack.py`, sync `article-cards` SHA-256s if `headline_presentation` was used, run `ccsu_pipeline collage`, `layout/gapcheck.py` (must exit 0: `fill >= 0.97`, `min tile >= 0.93`), visually inspect `collage/collage-preview.png`, then run `ccsu_pipeline collage-approve` and copy to `collage-<d><mon>-final.png`.

5. **Quick one-command edits**:
   To drop, restore, or adjust photo placement after approval:
   ```powershell
   D:\MASTER-CCSU\edit-collage.cmd --date YYYY-MM-DD --list
   D:\MASTER-CCSU\edit-collage.cmd --date YYYY-MM-DD --drop <num_or_headline>
   ```
