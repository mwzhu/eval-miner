# What the first expert run found (round 2 work list)

The orchestrator played the NBA expert in a real browser against the real server and the real model (`evalminer studio` on a scratch home, the
Codex adapter, a clean environment). The loop works end to end: plan in under 16 s, 40 examples in under 52 s, judgements, an offered rule, a tag
correction, four notes, a model-written next version in 32 s, apply, 10 more examples in 49 s, export of the set. These are the gaps an expert hits
first. Each has an owner.

The topic sentence used: "I want to test whether an assistant answers NBA questions the way a knowledgeable fan who checks facts would. Each example
is one question about NBA history, players, teams, awards, the playoffs or on-court rules, with a short correct answer and the two or three facts a
correct answer must state. Cover 1980 through the 2023-24 season. Mix easy, medium and hard, and include some questions with a false premise that
the answer must correct." The plan the model drafted had three tags: Topic (6 values), Difficulty (Easy, Medium, Hard), Premise (Accurate, False).

## Backend

- **G1. A note that asks for more examples by two tags is not acted on.** The note "Add more hard questions about the playoffs." came back under
  "Not acted on" with "The request combines Difficulty and Topic, which cannot be expressed as a request for one tag value." This is the most
  natural growth note an expert writes. Wanted: a growth request names up to 3 tag terms (or none, for "more of everything") and a count, with a
  bound per request. The proposal part then says "8 new examples where Topic is Playoffs and Finals and Difficulty is Hard".
- **G2. A rewrite keeps the tags of the example it replaces.** The note "Too easy. Every fan knows this one." gave a harder question that still
  carried Difficulty Easy, so the expert's own rule "Leave out every answer where Difficulty is Easy and Premise is Accurate" left the rewrite out
  again. Wanted: the rewrite reply carries the tags of the new example, chosen from the plan's values, and code checks them. The proposal's
  `after` then shows the new tags.
- **G3. The project is named from the first words of the sentence.** The header and the home list read "I want to test whether an". Wanted: the
  plan ask also returns a short name (a few words, for example "NBA fact-check questions"), used when the expert gave none. With no model the
  current fallback stays. The address of a project does not need to change.
- **G4. An example can contradict its own tags.** One of 40 examples was written in a slot tagged Premise Accurate with a question that has a false
  premise ("Which three NBA teams finished tied for second in the Central Division in 2002-03", answer "There wasn't a three-way tie"). Wanted: an
  example whose text contradicts its tags does not ship under those tags. The answer check already reads every example once; let it also say
  whether each tag fits and what the right value is, and let code take a value from the plan's vocabulary or leave the example out with the reason.
- **G5. The same fact is tested twice.** In 40 examples, about nine facts had two or three questions each (for example three on the 1995 Canadian
  expansion, three on Denver over Seattle in 1994, two on Scott Skiles' 30 assists), and two questions were near copies that the word-overlap test
  let through ("Which two Canadian teams joined the NBA for the 1995-96 season?" and "... joined the NBA as expansion franchises for the 1995-96
  season?"). The four parallel writers cannot see each other's output. Wanted: after writing, one ask groups the new examples that test the same
  fact (also against the titles already in the set); all but the first of each group are left out with the reason "Tests the same fact as
  <title>" and `can_include=True`, so one click keeps one. Bound the ask. This runs for the first set and for every later generation.
- **G6. A derived facet reads as code.** Cards and offered rules say "points is 2" ("Leave out every answer where Difficulty is Easy and points is
  2"). Wanted: names a person would use, for example "grading points is 2", for every derived facet (`points`, `origin`, `born`, `answer check`).
- **Contract.** `StudioView.notes` is new (the orchestrator added it): the unread notes, oldest first. Fill it.

## Page

- **G7. The counts by tag on the Dataset screen ignore a tag correction.** After correcting one example's Premise from Accurate to False, the
  screen showed Accurate 11, False 16 while the export's `dataset.json` had Accurate 10, False 17. The screen must count the corrected value.
- **G8. A reason chip keeps the old tag after a correction.** The card's "Because" row still showed "Premise is Accurate" after the correction to
  False.
- **G9. The expert cannot see their notes before asking the model.** The Review screen says "Propose next version (4 notes)" but lists none of
  them. Wanted: a short list of what the next job will read, from `StudioView.notes`, next to the button. A note on an example names the example.
- **G10. Changed tags in a rewrite.** When G2 lands, a fix's `after` can carry tags that differ from `before`. Show which tag changed.
