# CCSU daily review - audit of finished crops

You get one picture per finished newspaper clipping, numbered in the order of the list at the end (#1 first). Look at each picture itself, carefully, edge by edge. Do not read other files.

A clipping is GOOD only when all of these are true:
- Its headline is fully visible (no letters cut at the top).
- All columns of the story are present: the first and last column are not cut at the left or right edge, and no column is missing.
- The last line of the story is complete (not half-visible at the bottom).
- No line, headline, photo or text of a DIFFERENT story is visible at the top, bottom, left or right (a half-visible line of text at an edge is a neighbour line).
- It shows ONE story. Two stories with two headlines in one picture is a problem ("two_stories").

## Issue codes (use the nearest one, one per picture, the worst problem)
ok | neighbour_top | neighbour_bottom | neighbour_left | neighbour_right | cut_top | cut_bottom | cut_left | cut_right | two_stories | wrong_story

A visible sliver (even a few pixels) of another story's text at any edge counts as a neighbour problem. Also use "wrong_story" if the picture is a page header, teaser line or has no CCSU/चौधरी चरण सिंह विश्वविद्यालय/सीसीएसयू in its text. Say "ok" only when the picture is clean; when truly unsure, say "ok".

## Output
Write the file named at the end (OUTPUT FILE) as JSON with an entry for EVERY id in the list:

    {"<id>": {"issue": "ok"}, "<id>": {"issue": "neighbour_bottom", "note": "half line of another story at the bottom"}}

Use the full id as the key. Write only that file. Do not run any other command. Finish with one line: how many ok and how many with a problem.
