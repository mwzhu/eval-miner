"""An instruction that gets no result (STREAM.md): the expert reads what happened and what to do next, in the page's words."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from evalminer.studio import jobs, sheet, store
from evalminer.workbench.model import Term
from tests.studio.conftest import call, commit, fake, fake_edited, fake_that_fails, judge, new_set
from tests.studio.test_stream import at_slot, edit, folder_of, landed, say, settle, stream
from tests.studio.test_stream_said import a_set

FAILED = "The model command failed with “the model is down”, so nothing was changed. Say it again."
SILENT = "The model command failed, so nothing was changed. Say it again."


def fake_that(folder: Path, then: str) -> str:
    """A model command that runs the statements `then` on an instruction, and is the fake model for every other call."""
    script = folder / "instead.py"
    script.write_text(f"""import json, subprocess, sys, time
raw = sys.stdin.read()
if json.loads(raw)["purpose"] == "studio.instruct":
    {then}
sys.stdout.write(subprocess.run({fake().split()!r}, input=raw, capture_output=True, text=True, check=True).stdout)
""")
    return f"{sys.executable} {script}"


ONE = {
    "the command fails": (lambda folder: fake_that_fails(folder, 'request["purpose"] == "studio.instruct"'), {},
                          "rewrite: shorter", FAILED),
    "the command fails after other lines": (
        lambda folder: fake_that(folder, r'sys.stderr.write("Traceback:\n  line 3 of model.py\nno quota left\n"); sys.exit(1)'),
        {}, "rewrite: shorter", "The model command failed with “no quota left”, so nothing was changed. Say it again."),
    "the command fails with a long line": (
        lambda folder: fake_that(folder, 'sys.stderr.write("x" * 200); sys.exit(1)'), {}, "rewrite: shorter",
        "The model command failed with “" + "x" * 159 + "…”, so nothing was changed. Say it again."),
    "the command fails and says nothing": (lambda folder: fake_that(folder, "sys.exit(3)"), {}, "rewrite: shorter", SILENT),
    "the command fills its error stream": (
        lambda folder: fake_that(folder, 'sys.stderr.write("x" * 1_100_000); sys.stderr.flush(); time.sleep(30)'), {},
        "rewrite: shorter", SILENT),
    "the model is too slow": (lambda folder: fake(sleep=1500), {"limit": 0.2}, "rewrite: shorter",
                              "The model took too long to answer, so nothing was changed. Say it again."),
    "the reply is too long": (lambda folder: fake("huge", only="studio.instruct"), {}, "rewrite: shorter",
                              "The model's answer was too long to read, so nothing was changed. Say it again."),
    "the reply breaks a rule of the ask": (
        lambda folder: fake_edited(folder, 'if request["purpose"] == "studio.instruct": reply["say"] = ""'), {},
        "rewrite: shorter", "The app could not use the model's answer, so nothing was changed. Say it again."),
    "the model wants the example gone": (
        lambda folder: fake(), {}, "drop",
        "The model wanted to take this example out of the set, and an instruction about one example cannot do that. "
        "To take it out, use Leave out."),
    "the model changes nothing": (
        lambda folder: fake(), {}, "append:",
        "The model gave the example back as it is, so nothing was changed. Say what should change in other words."),
}
"""How an instruction about one example ends with no result: the model command, the app's options, the words, the sentence."""


def failed(view) -> list[tuple[str, str]]:
    return [(one.state, one.say) for one in view.said]


@pytest.mark.parametrize("how", ONE)
def test_an_instruction_about_one_example_that_gets_no_usable_answer_says_what_happened_and_what_to_do(
        opening, tmp_path, home, how):
    """Every retry is used up. What the model was told about its reply never reaches the expert."""
    cmd, options, words, sentence = ONE[how]
    studio, project = a_set(opening, cmd(tmp_path), **options)
    before = stream(studio, project)

    say(studio, project, "s1", words, at_slot(before, 2).id)
    after = settle(studio, project)

    assert failed(after) == [("failed", sentence)]
    assert (after.rows, store.revisions(folder_of(home, project))) == (before.rows, [0])


def test_a_rewrite_with_the_text_of_another_example_fails_and_says_so(opening):
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    first, second = at_slot(view, 1), at_slot(view, 2)
    landed(edit(studio, project, first, "e1", input=second.example.input, answer="Said: twin",
                points=list(second.example.points)))

    say(studio, project, "s1", "rewrite: twin", second.id)
    after = settle(studio, project)

    assert failed(after) == [("failed", "The model wrote a text that another example, or an earlier version of this one, "
                                        "already has, so nothing was changed. Say it again in other words, or type the "
                                        "text yourself.")]


@pytest.mark.parametrize("purpose", ["studio.route", "studio.instruct"])
def test_an_instruction_for_the_whole_set_that_no_call_answers_fails_and_says_why(opening, tmp_path, home, purpose):
    """The first call that plans the work fails, or every call about an example does."""
    studio, project = a_set(opening, fake_that_fails(tmp_path, f'request["purpose"] == "{purpose}"'))
    before = stream(studio, project)

    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)

    assert failed(after) == [("failed", FAILED)]
    assert (after.rows, store.revisions(folder_of(home, project))) == (before.rows, [0])


def test_an_instruction_for_the_whole_set_that_lands_counts_the_calls_that_gave_no_answer(opening, tmp_path):
    """The model fails on some examples and answers for the others. The rest lands, and the line says how much did not."""
    studio, project = a_set(opening, fake_that(tmp_path, 'sys.exit(1) if "breaks thirds" in raw else None'))
    marked = sum("[breaks thirds]" in row.example.input + row.example.answer for row in stream(studio, project).rows)

    say(studio, project, "all", "every ; append: checked")
    after = settle(studio, project)

    assert marked == 4
    assert [(one.state, one.changed, one.failed) for one in after.said] == [("landed", 7, 4)]


def test_an_instruction_for_the_whole_set_never_gets_the_sentence_about_one_example(opening, home):
    """The model gives every example back as it is. That has a sentence of its own only when one example was asked about."""
    studio, project = a_set(opening, fake())
    before = stream(studio, project)

    say(studio, project, "all", "every ; append:")
    after = settle(studio, project)

    assert failed(after) == [("failed", "The app could not use the model's answer, so nothing was changed. Say it again.")]
    assert (after.rows, store.revisions(folder_of(home, project))) == (before.rows, [0])


def test_a_result_for_the_whole_set_that_changes_nothing_any_more_fails_and_says_why(opening, home):
    studio, project = a_set(opening, fake(sleep=300))
    view = stream(studio, project)

    say(studio, project, "all", "every ; drop [only breaks thirds]")
    for n in (3, 6, 9, 12):
        judge(project, f"claim:{at_slot(view, n).id}/a", "in")
    after = settle(studio, project)

    assert failed(after) == [("failed", "Every example this would change was changed or judged while the model worked, so "
                                        "nothing was changed. Say it again.")]
    assert ([row.state for row in after.rows if row.state == "kept"], store.revisions(folder_of(home, project))) == (
        ["kept"] * 4, [0])


def test_an_error_of_the_app_while_an_instruction_runs_is_told_without_its_name(opening, home, monkeypatch):
    studio = opening()
    project = new_set(studio)
    second = at_slot(stream(studio, project), 2)

    def breaks(*args, **more):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs, "_made", breaks)

    say(studio, project, "s1", "rewrite: shorter", second.id)
    after = settle(studio, project)

    assert failed(after) == [("failed", "The app hit an error while it worked on this, so nothing was changed. Say it again.")]
    kept = json.loads((folder_of(home, project) / "studio" / "said" / "s1" / "error.json").read_text())
    assert kept["detail"] == "RuntimeError: boom"


def test_a_landing_refused_while_a_lesson_is_contested_says_where_to_settle_it(opening, home):
    """The engine's own sentence speaks of rules and items. The stream says it in its words, for an edit and an instruction."""
    studio = opening()
    project = new_set(studio)
    view = stream(studio, project)
    first, second = at_slot(view, 1), at_slot(view, 2)
    commit(project, add_rules=(sheet.rule([Term(facet="difficulty", values=("easy",))], {}, "too easy"),))
    judge(project, f"claim:{first.id}/a", "in")
    sentence = "A lesson needs your decision first, so nothing was changed. Decide it on the Policy tab, then try again."

    typed = edit(studio, project, second, "e1", answer="A typed ruling.")
    say(studio, project, "s1", "rewrite: shorter", second.id)
    after = settle(studio, project)

    assert call(studio, "GET", f"/p/{project.id}/api/state")[1]["health"]["contested"] == 1
    assert (typed, failed(after)) == ((409, {"say": sentence}), [("failed", sentence)])
    assert store.revisions(folder_of(home, project)) == [0]


def test_an_added_example_whose_answer_check_did_not_run_says_why_in_plain_words(opening, tmp_path):
    studio, project = a_set(opening, fake_that_fails(tmp_path, 'request["purpose"] == "studio.verify"'))

    say(studio, project, "all", "add: 2 about corner cases")
    after = settle(studio, project)

    assert [(one.state, one.added) for one in after.said] == [("landed", 2)]
    assert [(row.state, row.why) for row in after.rows[12:]] == [
        ("out", "The answer check did not run, because the model command failed with “the model is down”.")] * 2
