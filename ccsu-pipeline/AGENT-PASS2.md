# CCSU daily review - pass 2 (visual check of the finished clips)

The clips in the table were cut from the newspaper pages and are shown on the attached contact sheets, six per sheet, left to right then top to bottom, labelled #1, #2, ... in the same order as the table. Check each clip, and check the list of CCSU mentions that no clip covers. Do not read other files.

## For every clip: OK, or one problem
- wrong_story: the picture shows a different story from the headline.
- neighbour: another story, an advertisement, a notice, or a different headline/text at the bottom or side of the clip (a headline or column of the next story at the bottom counts).
- cut: the headline, a column, a photo or the last lines are missing. Look at the BOTTOM of every clip: a half-visible last line, or one column running longer than the other, means it is cut.
- negative: the story is negative or mixed about CCSU (complaint, protest, assault, irregularity, portal failure, fine, sealing).
- not_ccsu: CCSU is not the subject (venue only, affiliation line, another institution). A story where the Vice-Chancellor or university leadership is featured is NOT this problem; never flag it.
Do NOT report small white margins or thin marks at an edge: a script already trimmed those.

## Uncovered CCSU mentions (the second list)
Big map regions can hide a second story. For each entry say "skip" if it belongs to a story that is correctly rejected or is not CCSU news, or "add" if it is a positive or neutral CCSU story that was swallowed by a rejected or wrongly bounded region. For "add" name the carrier: a candidate id from the "region of ..." lines under that entry.

## Output
Write the file named at the end (OUTPUT FILE) as JSON, then stop (run nothing):

    {"problems": [{"n": 3, "issue": "neighbour"}], "recover": [{"n": 2, "action": "add", "carrier": "<candidate id>"}, {"n": 1, "action": "skip"}]}

"n" is the number in the table (problems) or in the coverage list (recover). Use empty lists when all is well. Finish with one line.
