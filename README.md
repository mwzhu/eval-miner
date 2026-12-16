# Eval miner

You have a workflow you want to improve, and no eval set. Eval miner builds one from the
history of people doing that workflow.

You write a spec that names the workflow, where its history lives, what counts as evidence,
and which eval tool will read the result. Eval miner reads the history, finds past cases where
a person's action shows the right answer, and writes cases and reference answers in that tool's
format.

## Try the studio in five minutes

The studio is the fastest way in. You type a topic, a model writes a first eval set, and you
improve it as the expert. It needs Python 3.11 or later, [uv](https://docs.astral.sh/uv/), and
the Codex CLI signed in (`codex login`) for the model.

```bash
uv sync
```

```bash
uv run evalminer studio --home ~/evalstudio --port 8766 --model-cmd "python -m evalminer.models.codex_cli"
```

Open `http://127.0.0.1:8766/`. Say what to evaluate, check the plan, and let the model write the
set. With no `--model-cmd` the studio still imports a set you have, and lets you review and
export it. "Start an eval set from a topic" below says what each part of the page does.

## The idea

A past occurrence of a workflow is a timeline.

- What existed before a person acted is the case input.
- What the person did is the reference answer.
- What happened afterwards confirms the answer.

A model restates and filters that evidence. It never adds an answer of its own. Code checks
every model reply against the source text before anything is admitted.

## Run it

```bash
uv sync
```

```bash
uv run evalminer run specs/infra-pr-review.yaml --run-dir runs/infra-review-01
```

The first run reads the history and stops with exit code 75 when model answers are needed.
The questions are files under `runs/infra-review-01/llm/pending/`. Each file holds a prompt,
a JSON schema and the path to write the answer to. Any agent or person can answer them. Run
the same command again to continue. When nothing is pending, the eval set is in
`runs/infra-review-01/out/`.

To answer with a command instead of files:

```bash
uv run evalminer run specs/infra-pr-review.yaml --run-dir runs/infra-review-01 --llm exec --llm-cmd "your-command"
```

The command gets the request JSON on stdin and prints the reply JSON on stdout.

Compare a run with a hand-built set. `--expected` takes a folder that holds `cases.jsonl` and
`labels.json`, or a JSON list of cases:

```bash
uv run evalminer compare runs/infra-review-01 --expected path/to/hand-built-set
```

Check an infra review export against GitHub (every pinned commit resolves, every target has an
evidence link, cases of one pull request share a family):

```bash
python3 scripts/check_infra_review_run.py runs/infra-review-01
```

Feed it to the infra review eval app's own `curate` command:

```bash
bash scripts/check_infra_review_export.sh runs/infra-review-01/out path/to/platform-checkout
```

## What a run leaves behind

| File | What it is |
|---|---|
| `out/` | The eval set, in the consumer's format. |
| `ledger.jsonl` | One row per case or skipped episode, with the reason. |
| `report.md` | Counts by status and reason, and a census of every account seen. |
| `llm/pending/` | Model questions still waiting for an answer. |
| `spec.lock.yaml` | The spec this run used. |

Exit codes: 0 done, 75 model answers pending, 4 done but a model question got no acceptable
answer (those pull requests are missing from the set), 3 nothing admitted, 2 bad spec, 1 error.

## Review the set with an expert

A finished run is a draft. The workbench is a local web page where a domain expert improves it.

```bash
uv run evalminer serve --run-dir runs/infra-review-03
```

Open `http://127.0.0.1:8765/`. The page shows five examples at a time with their evidence. The
expert keeps an item, leaves it out, or corrects a field, and says why with one click or a
sentence. The workbench then offers a rule that applies the same judgement to similar items and
shows exactly which items change before anything is applied. Every applied change that alters
the set makes a new version of it. `Next five` passes over the examples on screen that are not finished. They
come back when nothing else is left.

Two promises hold on every change, and tests check them:

- A judgement is never forgotten. Every change is checked against every earlier judgement, and
  the preview names each one it disagrees with. A judged item stays as judged. The one case that
  cannot is an example the expert kept whose claims a rule all leaves out, and the preview says
  so. A rule may disagree with one judgement for every four that agree with it. Past that, a new
  rule is refused and an existing rule is marked as disputed, and the set cannot be exported until
  the expert settles it.
- The rule list stays short. A rule has at most 3 conditions, the list has at most 12 rules,
  and a rule with too many exceptions is disputed.

No model runs while the expert works. Suggestions come from the attributes of the items and the
words of the note.

| Option | Meaning |
|---|---|
| `--port` | Port to listen on. Default 8765. |
| `--reviewer` | Name written on each change. Default is your user name. |
| `--cache` | Where the mined history is cached. Default `~/.cache/evalminer`. |

The workbench writes only under `<run>/workbench/`:

| File | What it is |
|---|---|
| `log.jsonl` | Every change, one line each, in order. This file is the state. Delete it to start over. |
| `exports/v<N>/` | The set at version N, in the consumer's format. Written when the expert exports. `v<N>.json` beside it records what it was made from and a checksum of each file. Start-up removes a `v<N>` export that the review log does not hold. |
| `handoff/` | Notes and rulings for the next mining run, with the command to run. |
| `pool.<hash>.json` | A snapshot of the mined items the review was written against. |

The server listens on `127.0.0.1` only and has no sign-in. The reviewer name is not checked. Run
it on your own machine.

Check an export the same way as a mined set:

```bash
bash scripts/check_infra_review_export.sh runs/infra-review-01/workbench/exports/v1 path/to/platform-checkout
```

`docs/workbench/DESIGN.md` has the full design.

## Start an eval set from a topic

The studio makes an eval set for any topic with no mined records. An expert types what to
evaluate, a model writes a first set, and the expert improves it on one page.

```bash
uv run evalminer studio --home ~/evalstudio --port 8766 --model-cmd "python -m evalminer.models.codex_cli"
```

Open `http://127.0.0.1:8766/`. An empty home shows the three setup steps:

1. Say what to evaluate in one or two sentences. Optionally add an eval set you already have
   (`.csv`, `.json` or `.jsonl`) and material the answers must agree with (text files or
   pasted text).
2. Check the plan the model drafted: the task, the style, up to three tags, and how many
   examples to write.
3. Let the model write the set, then open it.

An imported file needs one column for the input (`input`, `question` or `prompt`) and may have
one for the answer (`answer`, `reference`, `expected` or `output`), one for grading points
(`points`, `rubric` or `criteria`) and a title. A column with two to eight short values becomes
a tag. A file holds at most 2,000 rows and 5 MB.

The set opens as one list of examples with the open example beside it.

- **Judge.** Keep an example or leave it out, and say why with one click or a sentence. The page
  then offers to apply the same judgement to similar examples and shows which ones change first.
- **Edit.** Click the question, the answer or a grading point and type. The edit is saved as a
  new text of the same example.
- **Instruct.** The box at the bottom takes an instruction for the open example or for the whole
  set. The model does it at once, every change is marked where it happened, and each has Undo.
- **Generate.** `+ Generate new examples` asks the model for more, with an optional sentence
  about what they should cover.
- **Policy.** Lessons are rules the set keeps from then on. "The model remembers" lists the
  lasting wishes the model took from your instructions, each with Remove. "What the model is
  told" shows the exact lines sent to the model. Export writes the set as files.

A judgement is never undone by a model change. A set holds at most 12 lessons and 6 checks, and
the lines sent to the model stay under 4,000 characters.

`--model-cmd` is any command that reads one JSON request on standard input and writes one JSON
reply. `evalminer.models.codex_cli` calls the Codex CLI (`EVALMINER_CODEX_MODEL` and
`EVALMINER_CODEX_EFFORT` pick the model and the reasoning effort). With no model command the
studio still imports, reviews and exports, and says why it cannot write. The model sees the
studio's own eval sets only. A mined run opened with `evalminer serve` is never sent to a model.

The server listens on `127.0.0.1` only and has no sign-in. Run it on your own machine. Every
eval set is a folder under `--home`, and that folder is the whole state.

`docs/workbench/studio/DESIGN.md` has the design and the promises the tests check.
`docs/workbench/studio/STREAM.md` has the design of the page with the one list.

## Workflows that ship

| Spec | Task | Evidence | Output format |
|---|---|---|---|
| `specs/infra-pr-review.yaml` | Find the defects in an infrastructure pull request at a pinned revision. | Review threads that an outside person opened, or that a later commit fixed. | The infra review eval app (`cases.jsonl`, `labels.json`). |
| `specs/infra-pr-approval.yaml` | Approve the change or request changes. | The first decisive review by an outside person. | A YAML case list. |

## What the first run produced

The infra review spec, run over four weeks of one infrastructure repository (2026-10-16 to
2026-11-13, 591 closed pull requests):

| Measure | Value |
|---|---|
| Cases written | 89 (79 with reference findings, 10 controls) |
| Reference findings | 125 across cases, 115 distinct (10 appear in both rounds of a pull request). Each links to the review thread it came from. |
| Pull requests with a case | 70 |
| Findings an outside person raised | 22. The other 103 were raised by a review bot or the author, and the labelling model matched each to a later commit that changed the same file. Code checks that the commit is one of those. Nothing checks that it is the fix. |
| Accepted by the eval app's `curate` | Yes, all 89 |
| Against a 15-case hand-built set | 10 of 15 pull requests found. 10 of 10 pins equal. 12 of 19 reference findings restated at the same pin, and one more on a later commit (read by hand by the builder, not blind). Word overlap pairs 9 of 19, one of them wrongly. The hand-built set has 35 findings in total. The other 16 are kind `new_valid`, added after adjudication and not present in review history, so `compare` leaves them out. One of those 16 is also restated by a mined finding, which makes 14 of 35 in both sets. |

The pin rule and the choice of two rounds per pull request were fitted on that hand-built set.
No held-out set has tested them.

The five hand-built cases it did not find: one is in another repository, one was found from a
later fix and has no review thread, and three are clean cases that the control sampler did not
draw (it takes 10 of 403 candidates).

## Known limits

- A defect that was found only after merge is not mined. Only review threads are evidence.
- A finding raised on a later commit is not added to an earlier commit's case, even when the
  defect was already there. A reviewer that finds it early is scored as wrong.
- A concern that nobody fixed and no outside person raised is dropped. The hand-built set keeps
  three of these as unresolved.
- Controls are pull requests that an outside person approved with no review thread, pinned at
  the commit that was approved. Nobody checked that they are free of defects. The eval app
  treats them as unlabelled, not as clean.
- Most findings come from one review bot. An eval built on them rewards agreeing with that bot.
- A diff of 300 or more files cannot be pinned and is rejected.
- The verify step sees at most 8,000 characters of each cited file's diff. In this run 4 of
  125 findings were accepted on the thread's word because the code was cut off.
- The label step and the verify step can be answered by the same model. Nothing records which
  model answered. In the first run two different models answered them, by hand.
- A dropped review thread is never looked at again. The drops and their reasons are in
  `report.md`.
- A review thread on a commit that later left the pull request is dropped.

## Add a workflow

1. Copy a spec. Set `source`, `evidence`, `cut`, `label`, `gates` and `export`.
2. Run it. Read the account census in `report.md`. Mark automation accounts as `system` and
   review bots as `agent` under `actors`.
3. Run it again.

A new history system needs a source in `src/evalminer/sources/`. It maps that system into
`Episode`, `State` and `Event`. A new eval tool needs an exporter in
`src/evalminer/exporters/`. Nothing else changes. To try a workflow without writing a source,
put episodes in a JSON lines file and use the `timeline_jsonl` source.

## Contribute

```bash
uv run pytest -q
```

```bash
node tests/studio/page/check.mjs
```

The first runs the Python tests. The second runs the page checks, which drive the real page
files against a made-up server and need Node 20 or later.

| Path | What is there |
|---|---|
| `src/evalminer/` | The miner (`core`, `sources`, `exporters`), the review engine (`workbench`) and the studio (`studio`). |
| `src/evalminer/workbench/static/` | The page. Plain JavaScript and CSS, with no build step. |
| `tests/` | Python tests and the page checks. All data in them is made up. |
| `scripts/review/` | Lists of planted defects, and the runners that prove the tests catch each one. |
| `docs/` | The designs. Read `docs/workbench/studio/STREAM.md` before you change the studio page. |

Change the page or the studio together with a check that fails without the change. After a
change to the page, run `python scripts/review/mutate_page.py scripts/review/mutations_page.json <empty folder>`
to see that every planted defect is still caught.

## Privacy

Mined text is private. Run directories and the cache (`~/.cache/evalminer`) hold real review
text and diffs. `runs/` is ignored by git. Do not commit a run directory. Tests use made-up
episodes only.

A studio home (`~/evalstudio` above) holds the eval sets you made and the material you gave.
Keep it outside this repository. A studio with a model command sends the examples, your
instructions and your material to that model, so give it only text that may go there.

## More

`docs/design.md` has the rules the core enforces and why.
