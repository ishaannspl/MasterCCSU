# Positive and neutral CCSU news

> **Claude only (1 Dec 2026):** the review agent is Claude (the `claude` CLI, `CLAUDE_CODE_OAUTH_TOKEN` in `.env`). Codex and the Gemini/OpenAI API reviewer were removed. Mentions of Codex or Gemini below are historical.


The owner revised the policy on 21 October 2026: include positive AND neutral CCSU
coverage; exclude negative and mixed coverage. This supersedes strict-positive v1.
The machine-readable policy is selection-policy.json (positive-neutral-ccsu v2).

Every approved clip requires a complete-article and source-page review, meaningful
direct CCSU involvement, sentiment positive or neutral, no adverse CCSU context,
and explicit evidence. Student notices qualify without an achievement: exam forms,
deadlines, results, fees, datesheets, admissions, course requirements and exam formats.
Ordinary reported fees/deadlines alone do not establish adverse coverage.

Allowed categories: achievement, research, collaboration, meaningful_event,
student_benefit, community_benefit, routine_notice, security_restriction, other.
The last category is for reviewed direct CCSU coverage outside the named topics,
not a bypass of sentiment, relevance or adverse-context checks. A factual security
notice may qualify; a story about an adverse incident or controversy remains out.

Negative and mixed stories, complaints, controversies, adverse incidents and stories
reporting remedial action alongside adverse CCSU coverage remain excluded. General
social problems discussed in beneficial research are not adverse claims about CCSU.
Do not crop away adverse passages. Unknown sentiment/context/role stays pending.
Venue-only, affiliation-only, incidental, unrelated and duplicate coverage stays out.

Codex reads the complete source story and supplies the semantic/visual assessment.
Python enforces the assessment, policy fingerprint, source hash, exact crop binding
and final export gate. This is not a standalone Python sentiment model or word score.
Policy or source/crop changes require renewed assessment; no automatic re-labelling.

Example neutral review (use verified original-page coordinates):

```powershell
.\run.cmd review --date DATE --id ID --decision accept --bbox L T R B --headline "Verified headline" --sentiment neutral --relevance direct_ccsu --category routine_notice --adverse-context none --selection-evidence "The complete article gives CCSU exam-form deadlines and normal fees, with direct university involvement and no adverse university incident." --complete-article-reviewed --note "Complete original article/photo/sidebars checked"
```

Positive stories use --sentiment positive and the appropriate category. Always use
selected/*.png and ready-clips.json for final output. Candidate/proof/history folders
can contain excluded material. A missing newspaper keeps complete-batch delivery
blocked. Local collage generation is configured; no WhatsApp sender is configured.

The 16 and 20 October reports/ZIPs are historical strict-positive snapshots. They
have not been reclassified under this revision; replaying them requires renewed
assessments under v2. Today's report is rebuilt under the revised policy.
