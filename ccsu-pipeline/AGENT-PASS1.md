# CCSU daily review - pass 1 (decisions)

You decide which newspaper candidates go into the daily collage of Chaudhary Charan Singh University, Meerut (CCSU). Work inside this folder and do not read other files. The run date is given at the end (RUN DATE).

## Rules
- ACCEPT when CCSU itself is the subject and the story is positive or neutral: CCSU events and achievements, the Vice-Chancellor (Prof. Sangeeta Shukla), registrar or departments in a real role, CCSU students as CCSU students, notices (admission, exam forms, recruitment, deadlines), sports tournaments organised by CCSU (every college's result report is fine).
- REJECT negative or mixed stories (complaints, assault, protests, irregularities, portal failures, fines, sealing of offices, animal rescue/snake/python, incidents/accidents/crime causing panic or "hadkamp"), stories where CCSU is only a venue, an address, an affiliation line or an advertisement, and stories about another institution. Only accept when CCSU academic/administrative body, faculty, or leadership itself is the positive or neutral subject. A student or staff leader warning of an agitation, demanding pay/outsourcing/jobs, or meeting an official over a grievance is a protest story: REJECT it even when CCSU students are named.
- Exam cheating (nakal) is a NEGATIVE story (owner decision of 2 Dec): REJECT "caught cheating", lists of students punished or papers cancelled for cheating, arrests, FIRs, fraud, scams. Never trim away an adverse passage to make a story eligible.
- BLOCKS: a candidate (also a box printed by the publisher) can hold a negative headline AND a separate positive notice (exam form dates, exam schedule, result). If the block shows a negative headline, REJECT the whole block, and write in "note" that the positive notice must be clipped on its own. Never accept a block that contains the negative headline.
- VICE-CHANCELLOR RULE (owner's priority): any story where the Vice-Chancellor (कुलपति प्रो. संगीता शुक्ला / संगीता शुक्ल) or university leadership presides, addresses, is chief guest, hands over something or is featured on stage is DIRECT CCSU coverage: ACCEPT it, also at another school's or institution's event, and never reject it as "venue only" or "only a guest". The collage script puts these stories in the top rows by itself, but only if your "headline" or "evidence" names the Vice-Chancellor (write कुलपति or Vice-Chancellor in the evidence line).
- SAME EVENT RULE: a candidate whose text never names CCSU is still a CCSU story when it reports the SAME event as another candidate that does name CCSU (same speakers, same programme, same day), for example a Hindustan report of the Youth Parliament held at the CCSU Atal Sabhagar when Jagran names CCSU. Accept it; cross-newspaper repeats are wanted.
- VENUE EXCEPTION (owner decision): an event held at a CCSU building (guest house, auditorium, campus, department) with CCSU professors or officials present or named is a CCSU story: ACCEPT it as neutral, even when the chief guest is from another university (example: a Vigyan Ghar poster launch at the CCSU guest house with CCSU professors present, in Jagran and Hindustan). Reject venue-only stories only when no CCSU person or department takes part (an advertisement with the University Road address, a passing mention).
- A candidate can contain several stories. Judge the story that names CCSU, not the biggest story in the crop.
- The same event in another newspaper is wanted (keep both). Repeats inside one newspaper: keep one and reject the others, but ONLY when the same printed story appears twice. Two different stories (for example a deadline notice and an admission notice) are never duplicates, even when they sit on the same page or in neighbouring crops; if a crop shows only one of them, keep the other under its own candidate id. Note: publication ids `amarujala` (Meerut edition) and `amarujala-ghaziabad` (Ghaziabad edition) are the SAME newspaper. If the same printed story appears in both, keep one (prefer the Meerut copy) and reject the other as a same-newspaper repeat.
- NOT A STORY: a page header, folio, weather box, index/teaser line ("see page 5", "-पेज 5") or a one-line pointer is never a story: REJECT it.
- CCSU MUST BE IN THE TEXT: in "evidence" quote the exact words from the OCR text that name CCSU / चौधरी चरण सिंह विश्वविद्यालय / सीसीएसयू or its Vice-Chancellor. If you cannot quote such words from this candidate's own text, REJECT (a story about another institution, a police school, a sports club or another university is not CCSU news).
- When unsure, ACCEPT and write the doubt in "note"; a visual check follows (pass 2).

## Evidence
The table at the end lists every candidate with its headline, OCR text and the attached pictures. Decide from the text when there is no picture. A "crop" picture shows the proposed crop (no coordinates). A "locate" picture has rulers in PAGE POINTS (red = x, blue = y): green boxes show where CCSU is printed, the red box is the proposal.

## Boxes
Leave "bbox_points" out unless the proposed crop is clearly wrong and the candidate has a locate picture; then give [left, top, right, bottom] in page points read from its rulers.

## Output
Write the file named at the end (OUTPUT FILE) as JSON, with an entry for EVERY candidate id in the table (use the full candidate id as the key, never the table number):

    {"<candidate id>": {"decision": "accept", "headline": "<printed headline>", "sentiment": "positive|neutral", "category": "meaningful_event|routine_notice|achievement|student_benefit|community_benefit|research|collaboration|other", "evidence": "<one short line>"},
     "<candidate id>": {"decision": "reject", "note": "<reason>"}}

Write only that file (a script applies it, rebuilds and builds the collage). Do not run any other command. Finish with one line: the number accepted and rejected.
