# Astra review of the studio backend (round 1)

Reviewer: gpt-6.3-astra, read-only. 14 findings confirmed by running code against an in-memory file system, 1 partly plausible. The reviewer could
not run the full suite or check real disk durability. Line numbers are from the tree before any fix.

Each entry: the defect, where, how it was triggered, and the reviewer's smallest fix. The orchestrator's decision follows in *italics* where it
pins the fix.

## Findings

1. **Critical. Retrying a failed install can destroy the first judgement pool.** `studio/project.py:152-159, 449-462, 636-639`, `studio/store.py:337-363`.
   Generate a set, commit a judgement, then make the install of the proposed revision's root `ledger.jsonl` raise `OSError`. The server answers 500
   and leaves `_wb = None`. Posting the same offer again enters `_first()`, which replaces revision 0000 and deletes its pool snapshot. Restart then
   raises `FileNotFoundError` for the fingerprint the log names. Fix: tell an unopened project from a failed reopen, refuse further writes until
   recovery works, and never let `_first()` replace an existing revision zero.

2. **High. A stale draft can reverse an active check, on judged examples too.** `studio/project.py:470-501`, `studio/sheet.py:203-205, 311-323`.
   Finish draft A that proposes check `thirds` with `yes` as the bad answer. Before applying A, change the note and finish draft B that defines
   `thirds` the other way round. Apply A, then offer B and accept only its new examples. B replaces the check's definition and the stored answers
   although its lesson is unticked. A judged answer flips from `yes` to `no`, `broken_carry()` returns `[]`, and three examples that break A's
   lesson ship. Fix: compare each check with the draft's frozen plan, refuse a different definition, and never overwrite a recorded check answer.

3. **High. The plain commit route goes around locked lessons and the studio preview.** `studio/server.py:74-83`, `workbench/session.py:267-277, 315-318, 375-387`.
   Accept a waiting lesson, generate two matching examples with `fake_model.py --mode stubborn`. The proposal holds a locked lesson and previews
   12 to 12. A plain `Change` with the fingerprint from `/api/state` and no `add_rules`, posted to `/api/commit`, commits as 12 to 14. The waiting
   lesson is gone and neither example is left out. Fix: on a studio project, a commit that rebases must equal the pending proposal's whole
   `Change`. Exact retries of a committed change still work.
   *Pinned: do this in the studio layer, not in the engine. Answer 409 with a plain sentence otherwise.*

4. **High. Imported tag values can break a project for good and pass bound K.** `studio/sheet.py:295-297, 422-432, 506-524`, `studio/project.py:455-462, 485-494`.
   Map a 4,200-character CSV cell to the existing `area` tag. The first offer publishes the revision before `brief()` raises `ValueError`, views
   keep failing after a reopen, and putting the old plan back is refused because it would remove a tag value. Also: importing eight new values
   into a three-value tag gives 11 editable values in the pool and in the next `studio.read` prompt while the plan lists eight. Fix: validate the
   whole merged plan and every incoming tag value against the final vocabulary before publishing any revision. Refuse overflow.

5. **High. Restarting a discarded job shows its old draft while the retry runs.** `studio/jobs.py:493-519, 584-592`, `studio/project.py:620-639`.
   Generate two examples with the fake verifier broken, discard the draft, restart the same job id with a working slow fake model and offer at
   once. The old draft opens a set with zero admitted examples. The retry later reads `used` with two written, and offers still return the empty
   set. Fix: remove or set aside the old draft before clearing the cancel mark, make `draft()` refuse a running attempt, and tie a published draft
   to its attempt.

6. **High. A waiting lesson lets its first matching example through.** `studio/project.py:518-530`, `workbench/core.py:411-413`.
   Accept a waiting check lesson with no match, then generate exactly one matching example with the stubborn fake model. The engine refuses to
   activate a rule that matches one item, the studio keeps the lesson waiting and admits the example: 12 to 13.
   *Pinned: a new, unjudged candidate that matches a waiting leave-out lesson the engine cannot activate yet is held out by the builder, with the
   lesson's sentence as the reason and `can_include=True`, so one click keeps it. The lesson stays waiting. Invariant L then holds for waiting
   lessons too. Do not change the engine.*

7. **High. An import with one distinct tag value goes around an existing tag lesson.** `studio/store.py:183-189, 245-261`, `studio/sheet.py:267-271`.
   With an active lesson that leaves out `difficulty=easy`, import two questions both tagged `easy`. The guesser calls the column `ignore` because
   it has one value, both rows get `difficulty=unset` and ship. Fix: match the plan's existing tags before the two-value test for new tags, and
   keep existing values even for a one-row import.

8. **High. Retired and unticked checks still leave candidates out.** `studio/jobs.py:195-213, 396-425`, `studio/project.py:214-230, 568-576`.
   Retire the last rule that uses check `thirds`, reopen with no model, import a valid row: it is marked `not checked` for good because of the
   retired check. Also: a proposed check fails on three new examples; unticking that lesson still leaves all three out although the committed
   plan has no checks. Fix: derive the checks in use from the active and waiting rules before each job, record each check's failures apart, and
   decide left-out status against the checks that were accepted.

9. **High. Export then import can swap reference answers for tag values.** `exporters/examples.py:29-33`, `studio/store.py:161-167, 172-189`.
   A plan with a tag named `answer` (values `easy`, `hard`). Export and import `examples.jsonl`: the importer takes the nested tag as the answer
   and treats `reference_answer` as a tag. Both ids change. Also: near-duplicates the expert kept are dropped again on import. Fix: recognise the
   studio's own export shape, keep nested tags and the real answer fields, and keep the admitted examples as they are on a round trip.

10. **High. Unticking an import marks the file as read for good.** `studio/project.py:478-482`, `studio/jobs.py:301-310`.
    Add a CSV to an open project, run `generate`, commit only the `write` part. The revision records the CSV's digest although no row came in. A
    later import answers 409 "There is no new eval set file to read." Fix: record `draft.files` on the revision only when the import part is
    accepted, and take inherited tags from accepted content only.

11. **High. Note accounting loses notes.** `studio/sheet.py:484-503`, `studio/jobs.py:337-341, 432-434`.
    (a) A judgement with a note, then a changed judgement on the same item with empty text: unread notes go from one to zero and the first note is
    never accounted. (b) Two `Request`s in one `Change` with the same text and target count as two unread notes and one note in the proposal; the
    final check passes because it compares sets of seq numbers. (c) A failed rewrite plus a successful lesson puts one note both in a part and in
    "Not acted on". Fix: give each note a stable identity (entry seq plus request id or judgement index), check coverage and disjointness by it,
    and account for superseded notes in words.
    *Pinned: you may add one optional field to `NoteRef` in the contract for this identity, with a default, and list it under reconciliation.*

12. **Medium. The 40-note limit can be passed by any amount.** `studio/project.py:392-397`.
    One change with 44 note requests sends 44. 39 notes then a change with three sends 42. Fix: cut before the entry that crosses the limit, and
    keep a cursor inside an entry for one change with more than 40 notes.

13. **Medium. Two projects race on the shared reply cache.** `studio/jobs.py:119-128`, `llm.py:172-175`, `src/evalminer/store.py:18-23`.
    Two projects run the same plan ask; both writes use the same PID-based temporary name; one job fails with `FileNotFoundError`. Fix: a unique
    temporary file per write in the destination folder, then `os.replace()`.

14. **Medium. The bounded runner still allows unbounded stderr and surviving children.** `src/evalminer/llm.py:243-274`.
    Confirmed: 2 MB of stderr is read whole before it is cut to 300 characters, and stderr on disk is unbounded while the command runs.
    Plausible: a command that exits after starting a child leaves that child alive, because the poll loop ends without killing the process group.
    Fix: bound stderr, read only its tail, kill the process group on every exit path, and bound the final stdout read too.

15. **Medium. Repeated passage ids turn a small reply into a large pool.** `studio/asks.py:157-167`, `studio/sheet.py:281-282`.
    A valid 15 KB reply that names the same 1,200-character passage 1,000 times gives a one-example pool of 1.34 MB. Fix: refuse duplicate passage
    ids and cap the citations per example.

16. **Test gap.** `tests/studio/test_jobs.py:128-136`. The "failed batch" fixture succeeds on retry and asserts zero failed asks, so it would
    pass if a job were thrown away whenever one batch truly ran out of retries. Fix: one batch that always fails beside one that succeeds, and
    assert that the successful rows survive.

## Held up under test (the reviewer's list)

Ordinary carry and recovery at each install stage when the project is reopened at once. Unchanged offers give the same proposal; a superseded
fingerprint is refused; committing the exact proposal matches its preview; a commit retry after reopen returns the same receipt. 41 notes in
separate changes go as 40 then 1. `shlex.split` with no shell; time limit, cancel, oversized stdout, bad JSON, retry and restart of an
interrupted job. Project and job id checks, static path traversal, Host check, JSON content type, body length. Quoted CSV newlines, numbers,
grading-point arrays, the 2,000-row and 20,000-character caps. No shell or HTML sink found; multiline material and notes cannot add `===` blocks.

Noted, not defects: the model command inherits the server's environment. There is no explicit Origin check; the JSON-only rule and refused
preflights limit cross-origin posts. Duplicate CSV headers take the last value. A BOM in JSON or JSONL is refused.
