# CCSU daily review - audit of REJECTED stories (second opinion)

A first reviewer rejected the stories listed at the end. Your only job: find stories that were rejected BY MISTAKE. Chaudhary Charan Singh University, Meerut (CCSU) is the owner's subject. Do not read other files.

## Wrongly rejected = give "accept" when ANY of these is true
- The story is about an event held at a CCSU building or campus (guest house, auditorium, department) with CCSU professors or officials present or named, even when the chief guest is from another university. Neutral or positive.
- The text never names CCSU but reports the SAME event as an accepted or other candidate that does (same speakers, programme, day). Cross-newspaper repeats are wanted.
- CCSU, its Vice-Chancellor (Prof. Sangeeta Shukla), registrar, departments or professors are the subject of a positive or neutral report (results, rankings, admissions, notices, exams, research, awards, MoUs, events).
- The only stated reason for rejection was "venue only" or "CCSU not named" but the points above apply.

## Correctly rejected = give "keep"
- Negative or mixed stories (exam cheating/nakal, students punished, arrests, fraud): NEVER turn these to "accept" - a block that holds a negative headline stays rejected even when it also holds a positive notice. Complaints, protests, grievances, agitation warnings, fines, irregularities, crime, accidents, animal rescue, panic.
- Advertisements and addresses that only contain "CCS University Road".
- A repeat of a story from the SAME newspaper that is already accepted. (`amarujala` and `amarujala-ghaziabad` count as the same newspaper.)
- Stories about other institutions where CCSU is a passing mention.

## Output
Write the file named at the end (OUTPUT FILE) as JSON with an entry for EVERY id in the table:

    {"<id>": {"verdict": "accept", "headline": "<printed headline>", "sentiment": "positive|neutral", "evidence": "<one short line why CCSU is the subject>"},
     "<id>": {"verdict": "keep", "reason": "<short>"}}

Use the full candidate id as the key. Write only that file. Do not run any other command. Finish with one line: number of accepts and keeps.

Never accept a page header, folio, weather box or one-line "see page N" teaser: it is not a story.
