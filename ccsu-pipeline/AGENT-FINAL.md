# CCSU daily review - final look at the finished collage

You get ONE picture of the finished collage (a page of newspaper clippings) and a numbered list of the clippings in it (id and printed headline). Look at the picture once, then judge each listed clipping. Do not read other files.

Problem codes (one per clipping, the worst):
ok | not_story | not_ccsu | bad_crop | negative

- not_story: it is a page header, folio, weather box, index or "see page N" teaser, not a news story.
- not_ccsu: the visible text is about another institution or person and does not name Chaudhary Charan Singh University (चौधरी चरण सिंह विश्वविद्यालय / सीसीएसयू / CCSU) or its Vice-Chancellor.
- bad_crop: the clipping cuts its headline or a column, or clearly shows a piece of a different story (a headline or text block of another story at an edge).
- negative: a clipping whose headline is about cheating (nakal), arrest, fraud or punishment of students: say negative.
- ok: everything else. When unsure, say ok: a wrong alarm removes a good story.

## Output
Write the file named at the end (OUTPUT FILE) as JSON with an entry for EVERY id in the list, full id as the key:

    {"<id>": {"issue": "ok"}, "<id>": {"issue": "not_story", "note": "page header"}}

Write only that file. Do not run any other command. Finish with one line: how many ok, how many with a problem.
