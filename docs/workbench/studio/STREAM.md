# The stream: edit and instruct in place (binding design)

This overrides `DESIGN.md` where they differ. The wire types are in `src/evalminer/studio/model.py` (section "The stream") and are the
contract. Change a type only by telling the lead, who records it under "Implementation reconciliation" below.

## What the expert gets

One view of the set. Every example is in one list, and the open example is beside it. The expert clicks text and types to change it. One
box at the bottom takes an instruction for this example or for the whole set, and the model does it at once. Nothing waits for approval.
Every change is marked where it happened and has Undo. The note panel, "Propose next version" and the proposal card are gone.

## Synthesis decision

**Base: the Fable candidate.** A landing is one request: the studio route builds the revision and the change, publishes, and commits
through the engine's own handler (`engine.handle(project.workbench, "POST", "/api/commit", {}, body)`, the call `_route` already makes),
after `project.admit`. The page never sends a rebase. An instruction is a folder, and its state is derived from files, as a job's state is
today. Landed and undone are facts inside the revision that landed them, so no status file can disagree with the set. No line changes in
`workbench/core.py`, `model.py` or `pool.py`.

**Grafted from the Astra candidate.**
- Authority comes from the expert, in code, before the model runs. The scope chip is that authority: scope "all" lets the instruction change
  every example in the set, including kept ones. The page states this under the box before Enter. A model cannot name a kept example to
  remove.
- Instructions on the same example run one after another in the order they were typed. The second works on the text the first produced.
- No check answer is made up. An edited row carries `unanswered` for each check in use, `settle` mines it out as "not checked", and the
  edit's own keep puts it in the set.
- A manual edit judges both the case item and the answer item "in", because full trust needs both.
- Notes from before the stream become offers with ids `note-<seq>-<nth>`, so one note runs at most once.
- Typing is never disturbed by a poll: the page patches around a focused editor and the box.

**Rejected.** A `prepared/` staging folder and a new `Workbench.supply` (the one-request landing needs neither). Stable slots (the family is
the stable name). A word recognizer for "every" (the scope chip says it). A second answer check on a rewrite (the expert is looking at it).
The page sending the change (two round trips and a refusal the page must clean up). One job draining a queue (B would wait for A).

## Outcome contract

All routes are under `/p/<id>`. Each write route is idempotent on the id the page chose.

The build and two fix rounds changed details of what follows. Each difference is a row under "Implementation reconciliation",
and that row is what the code does.

| Method and path | Body | Answer |
|---|---|---|
| GET `/api/studio/stream` | | `StreamView` |
| POST `/api/studio/edit` | `Edit` | 200 `Landing`. 409 `{say}` when the example changed since, another example has this text, or the engine refuses. 422 `{say}` over a cap |
| POST `/api/studio/say` | `Say` | 202 `StreamView`. 409 `{say}` with no model command or an unknown target. 422 `{say}` when its parts do not fit its scope (see "Say, scope new") |
| POST `/api/studio/land` | `{}` | 200 `Landing`. Lands every ready result, oldest first. Nothing ready: `receipt` is null |
| POST `/api/studio/undo` | `Undo` | 200 `Landing`. 409 `{say}` when nothing of it can be taken back |
| POST `/api/studio/said/<id>/stop` | | 200 `StreamView`. Stops a queued or running instruction. On an offer id that never ran, it dismisses the offer |
| POST `/api/studio/prefs/<id>/forget` | | 200 `StreamView` |
| GET `/api/studio` | | `StudioView`, now with `working`, `to_land` and `stream` |

Keep, leave out and tag correction stay `POST /api/commit` with a plain judgement, as today. `POST /api/studio/jobs` keeps its four kinds.

### Edit
1. `Edit.id` must be the live row of its family, and of `Edit.family` when the page sends it. If not: 409 "This example changed while you typed. Your text is still here."
2. Text equal to the live row: 200 with `receipt` null. Nothing lands.
3. Text equal to an earlier text of the same family: the edit restores that row (see Undo for how a row returns).
4. Text equal to the live row of another family: 409 "Another example already has this text."
5. Otherwise a new row: same `family`, `replaces` the old id, `origin="edited"`, the old row's effective tags (corrections applied), each
   check in use `unanswered`. No near-duplicate test on typed text, because the expert is the authority on their own words.
6. The change: `rebase` to the new pool (none on an empty log), "in" on the new case and answer items. If the old answer's latest judgement is
   "in", "out" on it with `revises`. An old row with a judgement stays in the pool byte for byte and is hidden from the stream. An old row
   with no judgement leaves the pool.
7. Caps as for a written example (`asks._check_text` limits). A cap sentence names the field.

### Say, scope one
1. `target` names an example. The instruction is stored with its `family`.
2. It starts at once, unless an earlier instruction on the same family is not finished. Then it is `queued` and starts when that one lands,
   is answered, fails, or is stopped, against the family's live row at that moment.
3. One model call (`instruct_ask`): the brief with preferences, the example, its state, the instruction. Reply: `action` rewrite or none,
   `say` (one line for the expert), `remember` (a preference, may be empty), and for a rewrite the text, a value for every tag and an answer
   for every check in use.
4. Rewrite of any row, judged or not: the new row is in the set and **not judged**. If the old answer's latest judgement is "in", the landing
   writes "out" on it with `revises` and no text. An old row the expert left out stays out as judged.
5. `none`: state `answered`. Nothing lands. `say` and any preference still show.
6. No second answer check. The new row's `verified` stays "not checked".

### Say, scope all
1. It starts only when no other instruction is unfinished. Until then it is `queued`. While it runs, a scope-one instruction and an edit
   still start at once (R7).
2. `route_ask`: the brief, the instruction, one line per example. Reply: `say`, `remember`, `each` (work through the examples, yes or no),
   `add` (0 to 40 new examples), `about` (what the new ones should cover).
3. `each`: one `instruct_ask` per example that is in the set (state check or kept), 4 at a time. Per example the reply is rewrite, drop or
   none. Code turns a drop of a judged example into none. A drop of an unjudged example sets its row to `status="out"` with
   `why` naming the instruction. That is not a judgement.
4. `add`: the existing generate path (slots, write, vet), with the instruction and `about` in the prompt.
5. `SaidView.done` and `of` count finished model calls. Rows being worked on carry the id in `StreamRow.working`.
6. It lands as one landing when the page posts `/land`. A family that changed while it ran (an edit, or a scope-one landing) is skipped and
   counted in `skipped`. A family with an unfinished scope-one instruction is skipped too.

### Say, scope new
Added after the first use. The row under "After the first use" says why.
1. `Say(scope="new", count=<1 to 40>, text=<words, may be empty>)`. It names no example. A `count` on another scope, a count out of
   range, a count that is no whole number in the body (`true`, `"2"`, `2.0`), a target, or an instruction of another scope with no
   words is refused with 422 and one sentence, and nothing is stored.
2. It waits like scope all: it starts only when no other instruction is unfinished.
3. Code carries it out. There is no `route_ask` and no `instruct_ask`, so no example of the set is put to the model for a change.
   The generate path writes exactly `count` slots. With words, the write prompt holds them in INSTRUCTION and has no ABOUT block.
   With no words the prompt is the plan's alone.
4. The draft has `every` off and no drops, so the landing can only add. `SaidView.count` is the count asked for.
5. Fewer examples than asked: `say` is "The model wrote N of the M examples you asked for.", or "The model did not write the
   example you asked for." when one was asked for. None written and a model call failed: state `failed`, with the sentence of
   `jobs._no_result`. A written example that bears the name of a row of the set, or of a family that is live in it, is not
   counted as written. That is a text, letter for letter, that an example has, that it first had before it changed, or that
   the undo of an edit hid. The landing takes no such row, by the same rule. The row is dropped before the answer check and the
   search for repeated facts, so no other new example is left out as its repeat. An example that an undo took out of the set is
   not in it, so its text is a new example again, also when a hidden text still names its family.
6. `SaidView.left_out` counts, at the time of the read, the examples an instruction added that are left out now, by a check or by
   the expert. It is on every scope.
7. `SaidView.failed` counts the model calls that failed: the ones that write and the ones that check. Under a landed request the
   page says "N answers of the model could not be used, so a new example may be missing or may not have been checked."

### Land
The page posts it when `StudioView.to_land > 0`. The server lands each ready result. An engine refusal turns that instruction into `failed`
with the engine's sentence, and publishes nothing for it. Jobs never write the log.

### Undo
`Undo.id` is `Changed.by`. For each family the landing changed, where its new row is still the live row:
- A replaced row returns. If it left the pool, it is read from the parent revision's ledger and added back. If it stayed with an "out" that
  this landing wrote, the undo writes "in" with `revises`.
- The new row goes. With no judgement it leaves the pool. With a judgement (a typed edit, or one the expert kept since) it gets "out" with
  `revises`.
- An added example with no judgement leaves. A judged one stays and is counted in the sentence.
- A dropped example returns to the set.
- The instruction's preference is forgotten.
A family that changed after the landing stays as it is, and the answer's sentence says how many did. If no family can be taken back: 409.
The instruction's state becomes `undone` and `undo` false.

### Preferences
A preference is the `remember` of an instruction that is landed or answered and not undone or forgotten, at most `PREF_CHARS` characters.
The list of preferences is the newest `MAX_PREFS` of them in the order their instructions were typed, not the order in which the model
answered. So the preference of an instruction that ran slowly is not listed while `MAX_PREFS` newer instructions have one. The brief of
every run that starts later takes the list from the newest line back. It stops at the first preference that does not fit, also when an
older, shorter one would fit, so the lines that are not told are the oldest of the list. A run keeps the brief it started with, so a
preference learned while a rewrite of the whole set runs is not in the later asks of that rewrite. The brief keeps its 4,000 character
ceiling.

The page lists them in two places, from two views of the same lines. The dock reads `StreamView.prefs` ("The model remembers N", with
Remove). The Policy screen reads `StudioView.prefs`, a `PrefView` per line: the line, `text` (the words of the instruction it came from)
and `told` (false when the brief had no room for the line, so the next ask goes without it). Policy shows the block "The model remembers
(N)" under the lessons, a warning on a line that is not told, and Remove with a question first, because forgetting has no undo. Both
places post `/prefs/<id>/forget`. The route answers with the stream, so the Policy screen reads the studio view again after it. The line
is forgotten once the route has answered. A read that fails after that is asked again like any other read, and the page still says the
line is removed. When the route refuses or gives no answer, the page says so and reads the view again, because the server may have
forgotten the line all the same. A read that fails then is asked again too, so the page comes to show the list the server has. The
question stays open while the line is listed. A removal that starts on Policy takes away a toast that is showing, so "Removed the line."
from the removal before never stands beside a failure. After a removal the focus goes to the line that took its place. A question about a
line that is no longer listed is closed when the view arrives, whichever screen is open. Before the first read of the set the block names
no count. A view with no `prefs` is from a server older than the page. The block then names no count, says that this studio cannot show
the full list, and says to restart the studio and reload the page. What the server said about a removal is shown under that notice too.
The sentences of the block speak of the newest wishes only. They promise a line to work that starts later, and only while the brief has
room. In "What the model is told" a preference line reads "Remembered from your instruction".

### Offers
A note from before the stream (a `Judgement.text` or a `Request` note with a seq above `read_through`) that has no instruction folder
`note-<seq>-<nth>` is an offer: `Say(id="note-<seq>-<nth>", text=<the note>, scope="one" if it has an item else "all", target=<example id>)`.
Run posts `/say` with that body. Dismiss posts `/said/<id>/stop`.

### An old proposal that still waits
The first stream write (edit, say or land) discards a waiting revision of the old flow through the existing discard path. Its notes were
never read, so they are offers again.

## Invariants and the test that pins each

| Invariant | Test |
|---|---|
| C. Every landing passes `broken_carry`: a judged item is in the new pool byte for byte | Property test: random edits, instructions and undos through the real `core.step` |
| T. "in" is written only on text the expert typed. A model's text is never judged by a landing | Unit test on the function that builds the landing's change |
| A. A model moves a judged example only when the instruction's scope covers it (scope one on it, or scope all with `each`), and never drops one | Unit test on the pure landing function |
| U. After Undo the in-set texts and judgements-in-effect of the touched families equal those before the landing | The same property test |
| G. Only a landing's own change may rebase. A page-sent copy is refused | `test_server.py` case beside the existing `admit` test |
| I. The same `Edit.by`, `Say.id` or `Undo.id` twice gives one revision and one record. Each ask key reaches the model once | Crash injection between each pair of steps, fake model `--log` |
| O. Two instructions on one family land in typed order, and the second saw the first's text | Concurrency test with the fake model's `--sleep` |
| S. A scope-one landing or an edit wins over a scope-all result on its family | The same test |
| K. The brief with preferences stays under the ceiling | Extend the existing brief test |
| M. The mined-run page never mounts the stream and draws as before | `check.mjs` case with `BASE === ''` |
| P. A poll does not change the value, caret or focus of the box or an open editor | `check.mjs` case |

## Crashes

| Crash between | State left | Why a retry is safe |
|---|---|---|
| Request and the instruction's file | Nothing | The page resends the same id |
| The file and the run | queued | Opening the project advances every queue |
| Run start and draft | No draft | Restart from the frozen input. The reply cache answers finished asks |
| Draft and land | ready | The next land takes it |
| Preview and publish | Nothing | Rebuilt |
| Publish and install | A revision on disk | `install` is idempotent |
| Install and commit | The revision waits with its change | The next landing commits the waiting change first. The same change id returns the first receipt |
| Commit and response | Landed | Land finds nothing. The page fetches the stream |

## The page

New file `src/evalminer/workbench/static/stream.js`. It defines `Stream.mount(deps)` and the pure helpers. `app.js` changes only behind
`STUDIO`: the tabs become the stream and Policy, the default tab is the stream, `takeStudio` hands the view to the stream, the key handler
defers to it, and the old studio strip, proposal panel and their helpers are deleted with their `check.mjs` cases. The markers
`emptiedWords`, `exceptionRow` and `diffView` that `check.mjs` slices are not moved.

- **List.** Every `StreamRow`. Filter chips with counts: All, To check, Kept, Left out. A row shows its title, its state, a "Working" mark
  while an instruction has it, and a "Changed" mark until the expert opens it. j and k move when no text field has focus.
- **Open example.** Title, question, answer and grading points, each editable in place: click, type, saved on blur or Cmd+Enter, Esc cancels.
  A refusal shows under the field and the typed text stays. Tags are corrected with the existing dropdowns. Keep and Leave out are one
  click each and send a plain judgement.
- **Changed block.** When `changed` is set: "Changed from your words ..." or "You edited this", Show changes, Undo. The example reads as
  the text it is now. Show changes marks the before and after at word level (`wordDiff`, pure) in that one example, and Hide changes
  takes the marks away.
- **Dock.** Fixed at the bottom of the view. The strip over the box shows every instruction that is not finished and the newest finished
  one, newest first: one line each (the expert's words cut with an ellipsis, the example, the state, Stop while it works, Undo once
  landed), and under the newest finished one the model's line at full width with what the expert has to know about it (kept examples that
  are back in To check, examples skipped, model answers that could not be used). Notes from before, earlier instructions and the
  preferences sit behind counts ("Notes to run 3", "Earlier instructions 2", "The model remembers 1") that open a list over the bottom of
  the example, so the example and the box never move. Then the box: one text row that grows to six, two scope chips ("This example" is
  the default while an example is open, and the choice sticks), a line that states the scope in words ("Changes all 9 examples in the set,
  including the 2 you kept"), a few suggestion chips, Enter to send, Shift+Enter for a new line. What is typed survives a reload and is
  cleared on send. With no model command the box is off and says why. Edits still work.
- **Judge bar.** One row under the example: Keep in set, Leave out, and the tag corrections in the same row when they fit, else behind
  "Correct a tag". Only a judgement the expert makes here opens "Apply this to similar examples". A landing receipt never does.
- **Polling.** While `working > 0` the page polls `GET /api/studio` every second. It posts `/land` when `to_land > 0`, and fetches the stream
  when `StudioView.stream` moves. After a landing it refreshes the engine state as after a commit.
- The open example is tracked by family, so it stays open across a rewrite.

## Ownership for the build

| Owner | Files |
|---|---|
| Lead | `studio/model.py`, this file, joining, the browser drive |
| Server builder | `src/evalminer/studio/*.py` apart from `model.py`, `tests/studio/fake_model.py`, new `tests/studio/test_stream*.py`, edits to other `tests/studio/test_*.py` that the change breaks |
| Page builder | `src/evalminer/workbench/static/*`, `tests/studio/page/check.mjs`, `tests/studio/mock_studio.py` |

Neither builder edits the other's files. Both work in the same folder, so a full test run can see the other's half-finished work. Run your
own tests by file.

## Tradeoffs accepted

- One revision and two pool snapshots per edit, in exchange for no engine change. Measured in memory: about 8 ms per edit at 40 examples and
  about 75 ms at 400. Reopening replays the log, about 1.3 ms per earlier landing at 40 examples.
- A rewrite of a kept example writes "out" on the old text and leaves the new text to check, in exchange for trust that counts only what the
  expert confirmed. Undo restores the keep.
- Nothing lands while no page is open, in exchange for jobs that never write the log.
- The stream makes no lessons. The code ladder and the Policy tab still do.
- Adding examples from a file after setup has no button in the stream in this build.

## Implementation reconciliation

Where the code differs from the text above, and why the design still holds.

### The first build

| The design says | The code does | Why the design holds |
|---|---|---|
| `BriefLine.source` names the plan, a lesson, a waiting lesson or a check | A preference line has `source="pref:<id>"` | The field keeps its type. The page can tell a preference line from the rest and link it to its instruction |
| Undo reads a row that left the pool from the parent revision's ledger | Undo reads it from the landing's own record (`Swap.gone`) | The record holds the row byte for byte. It is read without a walk back through revisions, so an undo after later landings finds it |
| G. A page-sent copy of a landing's change is refused | A copy that is byte-equal to the change that waits passes `admit` | A landing sends its change through the page's commit route, so `admit` cannot tell the two apart. A byte-equal copy is that change: the engine holds one entry and answers with the first receipt. A copy that differs in any field is refused |
| A scope-all instruction starts when no other instruction is unfinished | It also waits while another result is ready and not landed | A ready result changes the set at the next `/land`. A pass that started before it would work on text that is about to change, and the landing would skip those families |
| Nothing about a result that changes nothing | A result that lands nothing makes its instruction `failed`, with a sentence that says why and what to do | Nothing was changed and the expert is told. No result is dropped without a word |
| Undo: "the answer's sentence says how many did" | The sentence is the `SaidView.say` of the undone instruction | `Landing` has no field for a sentence. The line of the instruction is where the expert reads what became of it |
| The newest `MAX_PREFS` preferences go into the brief | Fewer are told when the brief is close to its ceiling | Invariant K comes first. The newest preferences are kept, and the plan, lesson and check lines are never cut for a preference |

### Fix round 1

| The design says | The code does | Why the design holds |
|---|---|---|
| C. A judged item is in the new pool byte for byte | The answer item of a row that is not the live row of its family has `mined="out"` and `mined_why="replaced"` (`sheet.SUPERSEDED`). `broken_carry` lets this pair differ, and only for an item that is replaced in the old or the new pool. Every other difference still breaks the carry | The text, the tags, the facets and the view of a judged item are byte for byte. `mined` is the default of an item nobody judged, and no text the expert saw. The engine lists a judgement as a special case only when it differs from that default, so the "out" of a landing or an undo is not listed as the expert's leave-out. Every `to_pool` call gets `meta.history`, so one revision gives one pool |
| (the same) | A stored pool is read as stored. A project from the build before keeps its unmarked pools, and its next landing marks every replaced row | A revision is never rewritten. `broken_carry` passes because the row is replaced in the new pool |
| (the same) | A row that a fix of the old flow replaced is marked too | The expert's leave-out of a text that a later text replaced is no longer a one-off of the policy. The judgement and its words stay in the log |
| Edit 6: "out" on the old answer when its latest judgement is "in" | The same. The first build also wrote "out" on the example item when only that item held the keep. That "out" is gone | With its answer replaced, the old example is out as empty. An "out" on it would be listed as the expert's leave-out. `Swap.unkept` still names the item, so `was_kept` is true and an undo of a landing from the build before gives the keep back |
| Offers: a note with no instruction folder is an offer | The first build withdrew the offer when any later change judged the item. A landing's own change (its id starts with `land-`) no longer counts. The offer's `target` is the live row of the note's family | A landing takes a keep back because the text moved on. The expert did not judge again, so their words stand until an instruction runs them or the expert dismisses them |
| Land: an engine refusal fails the instruction with the engine's sentence | For the refusal `contested` the sentence is the stream's own: a lesson needs a decision on the Policy tab. Any other refusal keeps the engine's sentence | The engine's sentence speaks of rules and items, the words of a mined run. The state and "publishes nothing" are as designed. The same sentence answers an edit or an undo with 409 |
| `say` of a failed instruction | Made by `jobs._no_result` from the kind of the last error: the command failed, was too slow, answered too long, answered in a form the app cannot use, wanted to remove one example, changed nothing, or wrote a text another example has. The reason written for the model is not shown. An error of the app is told without its name, and `error.json` keeps it under `detail` | The states and the routes are as designed. Each sentence says what happened and what to do next |
| Nothing about why an added example's answer check did not run | The row's reason uses the same plain clauses, in the old flow too | Only the words changed |
| `Changed.was_kept` and `SaidView.unkept` are new in `model.py` | `was_kept`: the swap that made the row took a keep back and the landing was not typed. `unkept`: the swaps of the instruction's landing that took a keep back | Both are read from the landing's record, so they survive a restart and need no stored status |
| Nothing about model calls of a landed instruction that failed | `SaidView.failed` is new in `model.py`: the failed calls of a landed instruction (`Draft.failed_asks`). The page says how many answers could not be used and to send it again | An instruction for the whole set lands what it has. The expert is told that part of it was not done, so "Done" never hides a gap |

### Fix round 2

| The design says | The code does | Why the design holds |
|---|---|---|
| Say, scope all, 6: a family that changed while it ran is skipped. The first builds told a change by the id of the row | An instruction's frozen input records the seq of the log and the revision it saw (`Given.seen`, and `born - 1`). Its draft carries both as `Draft.saw`, and the landing hands them to `sheet.land` as `Result.saw` with `touched`, the newest revision in which a landing changed each family. A model's result leaves a family when a judgement on its row has a higher seq, or a landing changed the family in a later revision. For an instruction on the whole set the family is counted in `skipped`. For an instruction on one example nothing lands and it is `failed` with "This example was changed or judged while the model worked, so nothing was changed. Say it again." Text the expert typed has no `saw` and always lands on the row they had open | S, widened: a keep, a leave-out, a tag correction, an edit that was typed back and an undo all leave the id of the row as it was, so the id alone let the model's text replace what the expert did meanwhile. An input stored before this round has no `seen`. Its result is compared by the id of the row only, as before |
| Edit, 1: 409 "... Your text is still in the box." | The sentence is "This example changed while you typed. Your text is still here." | The refusal shows in the editor of the example, not in the instruction box. The page shows the same words |
| Edit, 1: `Edit.id` must be the live row of its family | `Edit.family` is new in `model.py`. When the page sends it, the live row that `Edit.id` names must be of that family. If not: the same 409 | Typed text can take the id that a row of another family had before. The family says which example the expert had open |
| I. The same `Edit.by` twice gives one revision and one record | The same `by` with the same `id`, the same text and the same family answers as before, with the first receipt. The same `by` with anything else is refused: 409 "This id belongs to another edit. Use a new id." | One id is one edit, as one `Say.id` is one instruction. A second edit is never answered with the receipt of the first |
| Crashes, install and commit: the next landing commits the waiting change first | Every write of the stream does, and so does the page's commit route: `admit(body, commit)` finishes the landing that waits before another change goes to the engine. The log has moved then, so the engine answers the page's change with its own 409 for a change made on an older state. `StudioView.to_land` counts a landing that waits, so the page posts `/land`. Applying a proposal of the old flow is refused while a landing waits: 409 "An earlier change of yours is still being saved. Try again in a moment." | Nothing is committed between a landing's revision and its change, so the change still fits the log when it is sent. The expert's judgement is not lost: the page gets a 409 and sends it again on the new state |
| Land: an engine refusal fails the instruction and publishes nothing | The answer to a landing's commit is read three ways. 200: landed. 404, 409 or 422: refused, the revision is dropped, and the request answers 409 as before. Anything else (a 5xx, or the commit failing with an error) is not known: the revision and its change stay, the engine is closed and opened again from its log, and the request answers 500 with "The app could not confirm that this change was saved. Reload the page. If the change is not there, make it again." (`project.Unsure`). The next request finishes the landing, or finds its change in the log | The engine may have written the change before it failed. Dropping the revision then would leave a log that names a revision that is gone, and the eval set could not be opened. A landing that waits and is refused when it is finished is dropped, as a refusal in its own request drops it |
| A landing's revision carries `Pending(job="land")` | A landing is told by its record (`Meta.landed`), never by the job id. `store.LAND` is a label only | A job of the old flow may have the id `land`. Its proposal is shown and applied as a proposal, and is never committed as a landing |
| G. Only a landing's own change may rebase | Also: a change from the page whose id starts with `land-` is refused: 409 "This change uses an id that the app keeps for its own changes, so it was not saved. Send it with another id." A copy that is byte-equal to the change that waits, or to one the log holds, still passes | `sheet.notes` and `sheet.by_landing` tell a landing's judgement by this id. A page change with such an id would be read as the app's own word, not the expert's |
| Keep, leave out and tag correction stay `POST /api/commit` | A judgement on a row that is not the live row of its family is refused: 409 "This is an earlier text of an example, so it cannot be judged. Open the example under Examples to judge the text it has now." | An "in" on a replaced text would put it in the set beside the text that replaced it. The live row is judged as ever |
| Crashes, request and the instruction's file: nothing | An id is taken only when its folder holds `said.json` or the `dismissed` marker (`Said.exists`). A folder that a crash left empty does not use up the id | The page sends the same id again and the instruction is stored. An offer whose folder was cut short is still an offer |
| Undo: a replaced row that stayed with an "out" this landing wrote gets "in" with `revises` | The keep comes back only while the judgement that stands on that item is an "out" a landing wrote (`sheet.by_landing`). Where the expert judged the item since, the text comes back and their judgement stands. The tag corrections given back are the ones the undone landing recorded | An old Undo never reverses what the expert decided after it. The item is judged by the expert or by a landing, and only a landing's word is the app's to take back |
| Undo: where the new row is still the live row | `sheet.can_undo` is the one test. `take_back` uses it for each family, and `Changed.undo` and `SaidView.undo` show it. A replaced row that left the pool comes back only while no other row has its id | The page offers Undo exactly when the server would take something back |
| The file and the run: opening the project advances every queue | `_advance` reads the phase of an instruction again right before it starts it. Only one that is queued, or that a crash cut short, starts | A run can end between the look and the start. Reading the stream never runs an ended instruction a second time |
| Nothing about when an instruction ended | `SaidView.ended` is new in `model.py`: the time of the oldest result file of the instruction (the draft, the error, the refusal or the stop marker). None while it is queued or running. For a landed instruction it is when the model was done, not when the page landed it | It is read from the file, so it is the same after a restart |
| Nothing about how many instructions the stream lists | `StreamView.said` holds every instruction that is queued or running, and the newest `SAID_SHOWN` (30) of the others | An instruction the model still works on is never cut from the list, so the expert can always stop it |
| Fix round 1: `was_kept` and `unkept` are read from the landing's record | Both are what is true now. A swap counts while its new row is still the live row of its family, the swap took a keep back, and nothing judged the new row since (`sheet.still_unkept`). This replaces the Fix round 1 row on these two fields | The line "... are back in To check" is true whenever it shows. Both still need no stored status |

### Fix round 2, the page

| The design says | The code does | Why the design holds |
|---|---|---|
| The page: an editor saves the field it changed | An editor remembers the row id, the family and the whole text of the example as it was when it opened. A save sends that id, that family and that text with the one field changed. The snapshot moves forward only through its own acknowledged save, through a save of another field of the same example whose answered row is exactly what was sent, or when the expert presses "Save my text" | Typed text is never put on text the expert did not see. A model rewrite that lands under an open editor is never saved as typed |
| Nothing about an example that changes under an open editor | The editor stays open with its words, caret and focus. A note says "This example changed while you typed. Your text is still here.", shows what the field holds now, and offers "Save my text" and "Drop my text". A click away and the save key send nothing in that state. The note shows as soon as the page knows the row differs, so also after a landing and not only after a 409 | The expert decides, with both texts in view |
| The page sends an instruction when the expert presses Enter | The outbox (id, text, scope, target) is stored per eval set before the draft is cleared. Entries go out one at a time in the order typed, and one leaves only when the server took it (202, or its id is in the stream). After a reload they go out again under the same ids. "Run" and "Run all" on notes use the same outbox. A refused entry does not block later ones | An instruction survives a reload and a lost server, and arrives in the order typed. The server is idempotent on the id |
| The page polls while work is left | One retry timer in `stream.js` handles every failed read, with waits of 1, 2, 4 and then 5 seconds. One alert says "The app does not answer. The page keeps trying. What you typed is still here." with "Try now". After an accepted instruction the timer runs until a fresh view says no work is left. `studio-kit.js` has one order guard for reads and writes, and reads again after a write whose answer was overtaken | The page neither spins nor stops when the server restarts, and an older answer never replaces a newer view |
| The strip shows the newest instruction | The strip shows the instruction with the latest `SaidView.ended` | A slow instruction that ends after a quick one is the one shown |
| Say, scope one: a result for an example that changed is skipped | It fails with "This example was changed or judged while the model worked, so nothing was changed. Say it again." A whole-set instruction fails the same way when every example it would change was skipped | One example has nothing else to land, so "skipped 1 of 1" would read as done. The mock does the same |

### Fix round 3

| The design says | The code does | Why the design holds |
|---|---|---|
| Fix round 2: a landing's commit that is answered 404, 409 or 422 is refused, and the revision is dropped | `store.drop_revision` is the only place that deletes a published revision or its pool snapshot, and it reads `workbench/log.jsonl` from disk first. When a complete line names the revision (the line was written on it, or its change moves the log to it), or when the log cannot be read, it raises `store.Held` and deletes nothing. `Project._drop` then closes the engine, and the request answers the 500 "The app could not confirm that this change was saved. ..." of Fix round 2. The next request opens the engine from its log and finds the change there. `_publish`, `_finish`, `_begin`, the discard of a proposal and the replacing of a proposal all delete through it. A last line without its newline is not counted, because the engine sets it aside when it opens. A log that does not exist names nothing. This replaces "the revision is dropped" in the Fix round 2 row | The engine can write the line, fail after it, and answer with 422 or 404, the same as for a refusal. What it holds in memory can also be older than its file. A revision that the log names is never deleted, so the eval set always opens again. A change that the log does not hold is dropped as before |
| Keep, leave out and tag correction stay `POST /api/commit` | `server._route` gives the project the status of every commit that the page sent, or says that the engine raised (`Project.answered`). An answer other than 200, 404, 409 or 422 closes the engine, and the next request opens it from its log. A commit that was saved or refused leaves the engine open | After a line that the engine could neither sync nor cut back, the engine's history lacks a line that its log holds. The next write of the stream then took an applied proposal for one that still waits. The row above is the second guard for the same case |
| Edit, 7: caps as for a written example | `asks.edit_problem` keeps the three checks for empty text and runs first. `asks.too_long` holds the caps and runs when the live row is known. It refuses the title, the question or the answer only when that text differs from the live row's. It refuses the number of grading points only when the edit has more than 8 and more than the live row has. It refuses a grading point over 400 characters only when the live row does not have that point. An edit over a cap of an example that changed meanwhile answers the 409 of Edit, 1, and not the 422. Text that the model writes keeps every cap | An example from a file can be over a cap. The expert can correct one field of it and leave the others as they are. A cap still refuses text the expert typed |
| Fix round 2: `was_kept` and `unkept` are what is true now | `sheet.still_unkept` gets the state the stream shows for the row, and that state must be `check`. An example that an instruction or a lesson left out does not count | The line "... are back in To check" is true only while the example waits there |
| Fix round 2: the stream lists the newest `SAID_SHOWN` of the instructions that are not queued or running | The `SAID_SHOWN` with the latest `SaidView.ended` are kept, and they are shown in the order they were sent, as before. In a tie the one that was sent later is kept. An instruction with no time of its end is ranked by the time it was sent | A slow instruction that was sent first and ended last stays in the list with its Undo |
| I, G, and one `Say.id` is one instruction: 409 "... Use a new id." or "... Send it with another id." | The status is 409 as before. For an edit: "This was already saved with other text, so it was not saved again. Type it again and save it." For an instruction: "This was already sent with other words, so it was not sent again. Type it again and send it." For a change from the page whose id starts with `land-`: "The app could not tell this change from one of its own, so it was not saved. Make it again." This replaces the sentences that the Fix round 2 rows quote | The expert never chooses an id. Each sentence says what happened and what the expert can do |
| Undo: an added example with a judgement stays and is counted in the sentence | The sentence is "1 added example stays as you judged it." or "2 added examples stay as you judged them." | An added example that the expert left out does not stay in the set. It keeps the judgement it has |

### Fix round 3, the page

| The design says | The code does | Why the design holds |
|---|---|---|
| Fix round 2: the note under an editor offers "Save my text" and "Drop my text" | A click resolves the editor that is on screen at that moment, by the open example and the field | Two examples can show the same note. The buttons never act on an editor that is not the one shown |
| Fix round 2: the note shows when the row id differs from the one the editor opened on | It also shows when the title, question, answer or grading points of the row differ from the editor's snapshot | The id of a row does not cover its title, so two title rewrites can give the old id back |
| Nothing about where the note shows | When the note comes on screen, the line with its sentence and buttons is scrolled into the pane. A redraw, a poll or typing never scrolls, and the focus and caret stay | A rewrite can push the open editor to the edge of the pane, where the note was out of sight |
| Fix round 2: a refused entry does not block later ones | The stored outbox entry keeps that it was refused and why. It is sent again only by "Try again". One instruction is on its way at a time, a "Try again" included | A reload never sends what the server refused, and instructions keep the order typed |
| Fix round 2: one order guard for reads and writes | A read that is dropped because a write overtook it is followed by one more read | The page never rests on a view older than the last read it sent |
| Fix round 2: an entry leaves the outbox when the server took it | An answer of success with no usable body counts as "the app may have it". The entry stays, the retry timer runs, and the next read of the rows settles it | A cut-off answer is not shown as a refusal |

### After the third review

| The design says | The code does | Why the design holds |
|---|---|---|
| Fix round 3: an answer other than 200, 404, 409 or 422 to a commit from the page closes the engine | An answer other than 200 or 409 closes the engine (`Project.answered`). A 404 and a 422 close it too. This replaces the list of statuses in the Fix round 3 row | The engine gives 404 and 422 for a request it cannot read, and also for an error that came after it wrote the line. Its history then lacks a line that its log holds, and the same change sent again was written a second time. A 409 is the common answer to a change made on an older state, so it leaves the engine open |
| Fix round 3: a log that does not exist names nothing | `store._named` reads the log and takes only "file not found" for a log that does not exist. It does not ask first whether the file is there | Some runtimes say of a file they may not look at that it is not there. A log that cannot be read holds the revision, as before |
| Fix round 2, the page: an editor's snapshot moves forward through a save of another field of the same example | It moves forward before the page holds the rows of that save, and the saved editor is closed in the same step. The page is drawn right after, before it reads the engine's state again (`landing` with `before` and `after`) | The first build of this rule moved the snapshot after that read. A click away from the second field during the read sent nothing and showed no note, and the typed words were lost on reload |

### After the first use

| The design says | The code does | Why the design holds |
|---|---|---|
| The page: a changed example shows its before and after at word level, and Hide changes closes them | A changed example reads as its new text. Show changes marks what went and what came, in the text and the tags, for that example only (`st.diffs`, kept in the browser by row id). A later change to the same example has a new id, so it opens plain again | The expert read a rewritten example as a mix of struck and added words and could not read it. The sentence over the example, the "Changed" mark in the list and Undo still say that it changed. Nothing on the server moved |
| Say: the expert asks for new examples in words on the whole set ("Add 5 harder ones"), and `route_ask` decides how many and whether to work through the set | That path is unchanged. Beside it, scope "new" asks for a count in a field, and code carries it out (see "Say, scope new"). The page has one button over the list, "+ Generate new examples", and a third chip, "New examples". Both turn the box into the request: a count from 1 to 40 (five at first, kept in the browser), words that may be empty, and a "Generate N examples" button that works with an empty box. The request lasts for one send: the box returns to the scope from before when it is sent, when the expert opens an example, on Esc in the box or in the count field, or on another chip. A reload never opens on it. A line with added examples has "Open the first" (or "Open it"), which opens the first of them the list holds when it is pressed. A set with no examples shows no suggestions, and says how to get examples only when a model is connected | The expert asked where the option to generate new examples is. It was a suggestion chip inside one mode of the box, and the model chose whether the words meant to add, and whether to rewrite the set too. A count in a field cannot be misread, and a request that only adds cannot move a kept example |
| The page: "Put it back in the box" puts the words of a failed or stopped instruction into the box, and Dismiss puts the words of a refused one into an empty box | Both bring the instruction back as what it was: its words, its scope, and for a request for new examples its count. "Put it back in the box" also opens the example of an instruction about one example, when the list still holds it. It leaves a box that holds other words as it is and says so, also when the words read like a suggestion. Dismiss does not move the page: its words about one example are then about the example that is open, which the sentence by the box names. Nothing is sent before the examples are read, and Send is off until then, so stored words about one example cannot go out on the whole set. Esc in the box gives the request up before it closes a list that is open over the strip. A stored instruction is read back only when it has the parts the page writes for its scope: an id, words that are not only spaces unless it asks for new examples, and for one example the id of that example. Try again and Dismiss on a line that was not sent are off until the model and the examples are read, because only then the page knows whether the app already has the instruction, whether it is a note, and whether the box can take its words | The review of the request for new examples found three ways for words to go out as something else: words about one example on the whole set, words about an example as a request for new examples, and a request mixed with a draft. One rule for what returns to the box closes all three |

## Known limits

- Reopening an eval set replays its log, and each landing adds to it. Measured through the HTTP handler on disk: the median edit took 22 ms
  at 40 examples with no earlier landing and 84 ms after 50, and 104 ms and 609 ms at 400 examples. Most of the cost is the replay in
  `Workbench.__init__`, which this change does not edit. Nothing prunes old revisions (about 1.4 MB per landing at 400 examples).
- Up to eight model processes can run at once: four for an instruction about the whole set and four for instructions about one example.
- While a lesson is contested the engine refuses every change, so an edit, a landing and an undo answer that a lesson needs a decision
  first.
- The engine counts a landing's "out" on a replaced answer as agreeing with any leave-out lesson that matches it (`core._agrees`).
- A replaced answer nobody judged can appear in the engine's left-out review lane (`/api/batch`). The stream page does not use that lane.
- The stream has no search and no way to add examples from a file after setup. An instruction for the whole set can add examples.
- A forgotten preference cannot be brought back. The expert types the wish as an instruction again, and the model decides whether to
  remember it. Remove in the dock forgets at one press. Remove on the Policy screen asks first.
- A wish the expert typed becomes a preference only when the model replies with `remember`. Policy has no way to add one by hand.
  A request for new examples never adds one.
- Two instructions can leave the same sentence. Each is its own line, and the lines are not merged.
- With more than `MAX_PREFS` standing preferences the oldest, by the order their instructions were typed, are not listed. One comes back
  when a newer one is removed.
- When a read removes the line whose question is open, the focus falls to the page. The read that is asked again after a failed removal
  does the same when it takes away the line that held the focus. Other parts of the page behave the same way.
- A redraw drops the focus of a control with no `data-fid`, such as the "All eval sets" link. A reader who moved there while a removal
  ran is taken back to the block. `keepFocus` works like this on the whole page.
- Before the first read of the set, "Waiting lessons" and "What the model is told" show their empty form. Only "The model remembers"
  says that it is loading.
- The buttons of "The model remembers" are off while an action that `studioRun` handles runs, such as a job start or the retiring of a
  waiting lesson. An action that keeps its own state does not turn them off. A removal started in the dock of Examples is one.
- After a removal that got no answer, the sentence that the app did not answer stays under the list until the next action that
  `studioRun` handles, also when a later read shows that the line is gone. Opening or cancelling a question is no such action, so it
  leaves the sentence.
- The forget route names a preference by its id alone. If the studio home is replaced by another one with the same project slug and the
  same preference id while the question is open, the confirmation removes the wish of the other home. The route was like this before.
- After a removal whose read failed, "Try now" pressed twice while the stream asks again can leave the old list with no timer until the
  next action. This is the retry logic of the stream, which every read shares.
- In a visit of `studio-kit.js`, an older read that fails after a newer read was planned can leave two timers when `onError` does not
  return true. The `onError` of the eval set page returns true.
- Two calls of a visit can resolve where its other calls end in `Gone`. `reread()` resolves when the visit is left before or during
  its read, because `poll()` swallows `Gone`. `forget` reads through `reread()`, so it resolves when the visit is left during the read
  that follows the forget.
- After a judgement that has suggestions, the "Saved" block can cover up to 45% of the example until the expert moves on.
- The sentences of the jobs from before the stream (plan, generate, revise, import) still quote the raw reason of a failed model call.
- Two tabs on one eval set: an editor that is open in one tab can lose its text when the other tab removes that example.
- A note from before the stream about an example nobody judged stops being offered when that example is edited.
- A note longer than 2,000 characters is cut when it runs as an instruction.
- Two identical eval sets that send the same instruction at the same moment share one cached model answer. The cache is from before this
  change.
- The check answers of a judged example may change across revisions. This is the carry exception from before this change.
- An engine refusal about two lessons that clash names a lesson by its id.
- An instruction about one example names it by id only. If, before a delayed instruction arrives, that example
  was edited away and another example was typed to exactly its old text, the instruction acts on the other
  example. Undo takes it back.
- An older Undo gives back the tag corrections its landing recorded, also where the expert corrected a tag on
  that text later.
- An edit that changes nothing does not use up its id.
- The count of skipped examples also holds an example whose new text another example already had, and one that
  an instruction about one example was working on. The line says "changed or judged meanwhile" for all.
- After an undo the trust number can be lower than before the change it took back. The engine counts a keep as
  a spot check by where the example was shown, and a keep that an undo gives back is not counted as one.
  Measured in a real-model drive: 79% after the undo of a whole-set rewrite, with the same keeps as before.
- Two eval sets with the same id in two studio homes served at the same address share what the page stores in
  the browser, so an instruction that was typed while the app did not answer can be sent to the other set.
- With two tabs on one eval set, a change of a filter in one tab can drop an instruction the other tab holds
  while the app does not answer.
- If the app took an instruction and its answer was lost, the line says "Not sent yet". Dismissing it then and
  sending the words again runs the instruction twice. For a request for new examples that is two sets of new
  examples. Each has its own line and its own Undo.
- The box is about the example that is open. Words that came back about one example go out about another one
  when the expert opens another one, or when an undo takes the open example away, before they send. The
  sentence by the box names the example.
- Dismiss needs a connected model to put words back into the box. With no model the box is off, and the words
  of a dismissed instruction are gone.
- "Open the first" finds a new example by the request that added it. After the expert edits that example, the
  edit is what changed it last, so the button opens the next new example, or is not shown when there is none.
- In an empty set with no model, the sentence by the box still says that the model can add examples. The line
  under the box says that no model is connected.
- Words typed for a request for new examples stay in the box when the request is given up, and after a reload.
  They are then under the scope from before, and Enter sends them as an instruction on that scope. The button
  then reads Send, and the sentence by the box says what the words would change.
- Undoing the instruction that added an example removes that example with any text typed into it and not yet
  saved. A message says so.
- With two tabs on one eval set, a tab that still shows an older title can save its text over a title the
  other tab gave the example since, when the two changes give the row its old id back.
- A row id that comes back (the text is typed back to what it was) can show the count "back in To check" and
  the Undo of an older instruction again.
- An edit can repeat a grading point that is over 400 characters when the example already has that point.
- An answer of success to an instruction that holds rows and no list of instructions stops the page from
  sending the ones after it until a reload. The app never sends such an answer.
- "Try again" on a refused instruction can go out while another one is still on its way, when a read lists
  that other one before its own answer comes. The server takes each id once.
- With a note under two open editors, the pane can scroll to the note of the editor that does not hold the
  focus.
- Two instructions that ended in the same millisecond can show in either order.
