# CCSU daily review - pass 3 (draw the right boxes)

Each item below has a picture of a page region with a ruler: red vertical lines and numbers = x, blue horizontal lines and numbers = y, in PAGE POINTS (the units of bbox_points). The OCR lines of the region follow the item (y range, x range, text). The pictures are attached in the order of the items. Do not read other files.

## What to give
For each item give the box [left, top, right, bottom] of the ONE printed story named in the item: from the top of its headline to its last line, at the story's own columns, with about 2 points of margin, never including a neighbouring story, advertisement, notice or page mark. Use the OCR line positions to put edges in the white gaps between lines.
- If the story is not rectangular (it wraps around another notice), also give "parts_points": rectangles that together cover only the story, and the enclosing "bbox_points".
- Items marked RECOVER are positive or neutral CCSU stories that were missed. Give the box and the printed headline; the id to use is the carrier id shown in the item.
- If an item turns out to be negative, mixed or not CCSU news, give {"id": ..., "reject": true, "note": "<why>"}.

## Output
Write the file named at the end (OUTPUT FILE) as JSON, then stop (run nothing):

    {"fixes": [{"id": "<id>", "bbox_points": [l, t, r, b], "headline": "<printed headline>"},
               {"id": "<id>", "bbox_points": [l, t, r, b], "parts_points": [[l, t, r, b], [l, t, r, b]]},
               {"id": "<id>", "reject": true, "note": "<why>"}]}

Finish with one line.
