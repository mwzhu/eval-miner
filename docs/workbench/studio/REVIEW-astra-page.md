# Astra review of the studio page (round 1)

Reviewer: gpt-6.3-astra, read-only. Most findings were confirmed by running the page scripts in a Node harness with a fake page and fake server
replies. Nothing was tested in a real browser. Paths are relative to `src/evalminer/workbench/static/` unless shown in full. Line numbers are from
the tree before any fix.

## High

1. **An action still running can write to a different project.** `studio.js:67-81, 131-142, 242-246, 904-915`. Start a file upload in project A,
   go back to the list and open project B before the read finishes: A's CSV is posted to `/p/b/api/studio/files`. A delayed plan save also
   started a job on B. Fix: capture the project and a navigation ticket when the action starts; check the ticket after every await, before any
   write and before changing shared state.
2. **"Choose another file" can import both files without saying so.** `app.js:3439-3468, 3519-3532`. Choose A.csv (7 rows), then B.csv (3 rows):
   the page shows only B and offers "Add 3 examples", but the server keeps both files (also for "Write more examples"), and on an empty log both
   install at once. Fix: upload only when the choice is final, or list every pending file with the total, and let the person remove one.
   *Pinned route for removal, which the orchestrator will make sure the server has:* `POST /p/{id}/api/studio/files/{file_id}/remove` answers a
   `StudioView`, 404 `{say}` for an unknown file, 409 `{say}` for a file that is already part of a version.
3. **Saving a judgement can leave a proposal that can never be applied.** `app.js:3143-3147, 3284-3287, 3335-3376`. Open a one-part proposal,
   save another judgement: the engine answers `diff.refused.reason === "stale"`, Apply and the only checkbox are disabled, Discard is the only
   action left, and a reload changes nothing. Fix: "Recalculate" posts the offer again with the current selection.
4. **A valid imported tag can crash Review and Dataset.** `app.js:339, 1239, 2142, 2890`. A CSV column named `constructor`, `toString` or
   `__proto__` with two values: `STUDIO_LABEL[facet.label]` finds the inherited function and the page throws `text.charAt is not a function`.
   Fix: `Object.hasOwn` or a `Map` for every lookup keyed by server text.
5. **An Apply conflict between two tabs throws.** `app.js:104-109, 1636-1645, 3148-3150`. Open one proposal in two tabs, discard in A, Apply in
   B: the studio's 409 `{say}` is read as an engine refusal and `refusal.ways_out.flatMap` throws; no message shows. Fix: tell the two reply
   shapes apart, show the sentence, reload the proposal.
6. **A lesson that will be kept is shown as rejected.** `app.js:3017-3021, 3282-3311, 3583-3594`, `studio.css:205-206`. A lesson with no effect
   yet is saved to `Plan.waiting` when the person applies, but the page shows it unticked and struck through with "This part cannot be applied."
   The page also sends the person to Policy to retire a locked lesson, which the real plan route refuses with 409 while a proposal waits (only
   the mock allows it). Fix: show waiting lessons apart from refused parts, in words that say they are kept and wait; turn retirement off while
   a proposal waits and say why.
7. **A mid-size CSV can crash setup on every render.** `studio-kit.js:6, 151-169, 199-233`. A 1.2 MB CSV with one row and 150,000 columns:
   `Math.max(0, ...spread)` throws a RangeError, and it repeats because the file is already in the project. Also, the size check before reading
   accepts 15 MB and 18 MB while the server limits are 5 MB (a set) and 1 MB (material in total). Fix: per-role limits before reading, a cap on
   columns shown, a loop in place of the spread.

## Medium

8. **A reload while a plan is drafted can bring back the old plan.** `studio.js:100-109, 897-901, 938-946`. After the reload `state.awaiting` is
   null, so when the job ends "Write" posts the old form. With no earlier plan there is no Continue button.
9. **An older GET can stop polling for a new job.** `app.js:3006-3015, 3029-3034, 3706-3713`. A delayed "no job" reply arrives after a new job
   starts and the poll count drops to zero.
10. **Two columns can both hold the answer role.** `studio.js:145-147`, `app.js:3451-3454`, `tests/studio/mock_studio.py:670-679`. The real
    server takes the last such column, the mock the first, and nothing warns the person.
11. **Dataset tag counts ignore saved corrections.** `app.js:3388-3395, 3401-3418`. After a correction from easy to hard the counts still show
    easy 1, hard 0. (The expert run hit the same thing: the screen said Accurate 11, the export 10.)
12. **"Skip to the content" erases unsaved setup work.** `studio.html:16`, `studio.js:904-918, 949`. The link sets the address to `#main`, which
    runs `boot()` again, clears the form and goes Home.
13. **Edits typed while a save runs are lost or differ from what was sent.** `studio.js:114-127, 175-188, 233-246, 346-357, 461-499, 530-543,
    602-620`. The count changed from 40 to 80 during a save shows 80 while the server got 40.
14. **The import preview pairs questions with answers from other rows.** `studio-kit.js:199-232`, `tests/studio/mock_studio.py:690`. The real
    parser samples each column on its own; the mock keeps empty cells, which hides it.
15. **The mock loses notes written during a job and gives two notes one identity.** `tests/studio/mock_studio.py:776-785, 883, 1021`. The mock
    gives `nth` (1,0) to both notes where the real server gives (1,0) and (1,1), and it moves `read_through` past notes written during the job.

## Held up (the reviewer's list)

The CSP meta is the same in both pages; no HTML-string insertion, `document.write`, eval or inline handler; evidence links refuse `javascript:`,
`data:` and protocol-relative addresses. In the old mode at `/`, Review, Dataset and Policy make no studio call (but `index.html:11-12` always
loads the two shared studio files). Project ids with spaces, slashes, `?`, `#`, `+`, `%` and Unicode are encoded correctly. "Open the set" blocks
a second submit; Apply is disabled while it runs and resends the same change after a 500; an install on an empty log refreshes without asking for
a proposal. Polling stops when a job completes on all three screens; note text survives a redraw; an interrupted job restarts with its first id;
422 sentences show in the error area. Field names and nesting match the wire types; `plan.waiting` and the checks are posted back unchanged.
