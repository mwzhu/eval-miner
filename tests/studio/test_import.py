"""Import of csv, json and jsonl: column roles are guessed, the expert can map them, and every cap answers in a sentence."""

from __future__ import annotations

import json

from evalminer.studio.model import JobRequest, NewProject, Offer, StudioView, Upload
from evalminer.workbench.model import Term
from tests.studio.conftest import PLAN, answers, call, new_set, note, run_job, wait

CSV = (
    "Question,Expected answer,Rubric,Difficulty,Title,Notes\n"
    '"How many tiles does a player draw?","Three tiles.","- States three\n- Names the bag",easy,Drawing,'
    '"A long remark that is well over forty characters in length."\n'
    '"Can a tarn tile touch a ridge?","No. A tarn tile needs open ground.","States no",hard,Placing,'
    '"Another long remark that is well over forty characters, too."\n'
    '"Who moves first?","The youngest player.","",easy,,"x"\n'
    '"","An answer with no question.","",easy,Orphan,"y"\n'
    '"A question with no answer?","","",hard,Empty,"z"\n'
)


def project_of(studio, sentence: str = "Rulings for the invented board game Tarn."):
    return studio.project(studio.create(NewProject(sentence=sentence)).id)


def upload(studio, project, **fields: object):
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/files", Upload(**fields))
    return status, body


def roles(body: dict, name: str) -> dict[str, str]:
    file = next(f for f in StudioView.model_validate(body).files if f.name == name)
    return {column.name: column.role for column in file.columns}


def imported(studio, project) -> StudioView:
    status, _, _ = call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="imp", kind="import"))
    assert status == 202
    view = wait(project)
    assert view.job.state == "ready", view.job
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="imp"))
    assert status == 200
    return StudioView.model_validate(body)


def examples(studio, project) -> list[tuple]:
    """(title, input, answer, points, tags) of every example in the set, by title, read from the engine's cards."""
    found = []
    for row in answers(project, decision="in"):
        status, card, _ = call(studio, "GET", f"/p/{project.id}/api/card/{row.card}")
        assert status == 200
        answer = next(part for part in card["parts"] if part["key"] == row.key)
        texts = answer["view"]["texts"]
        found.append((card["title"], card["input"], texts["answer"], texts.get("grading points", ""), answer["fields"]))
    return sorted(found)


def test_a_csv_is_read_with_guessed_column_roles_and_bad_rows_are_named(opening):
    studio = opening(None)
    project = project_of(studio)

    status, body = upload(studio, project, role="set", name="tarn.csv", text=CSV)

    file = StudioView.model_validate(body).files[0]
    assert (status, file.role, file.rows) == (200, "set", 3)
    assert roles(body, "tarn.csv") == {"Question": "input", "Expected answer": "answer", "Rubric": "points",
                                       "Difficulty": "tag", "Title": "title", "Notes": "ignore"}
    assert file.problems == ("Row 4 has no question, so it is left out.",
                             "Row 5 has no answer and no grading points, so it is left out.")
    view = imported(studio, project)
    assert (view.project.stage, view.project.version, view.project.examples, view.proposal) == ("open", 0, 3, None)
    assert [(axis.name, axis.values) for axis in view.plan.axes] == [("Difficulty", ("easy", "hard"))]
    assert examples(studio, project) == [
        ("Drawing", "How many tiles does a player draw?", "Three tiles.", "- States three\n- Names the bag",
         {"Difficulty": "easy"}),
        ("Placing", "Can a tarn tile touch a ridge?", "No. A tarn tile needs open ground.", "- States no",
         {"Difficulty": "hard"}),
        ("Who moves first?", "Who moves first?", "The youngest player.", "", {"Difficulty": "easy"}),
    ]


def test_a_json_array_is_read_and_a_mapping_from_the_expert_replaces_the_guess(opening):
    studio = opening(None)
    project = project_of(studio)
    rows = [
        {"prompt": "house rules", "body": "May two players share a boat?", "output": "Yes, on a lake tile.", "kind": "boats"},
        {"prompt": "house rules", "body": "Does a boat count as a tile?", "output": "No.", "kind": "boats"},
        {"prompt": "base game", "body": "How long is a turn?", "output": "One action.", "kind": "turns"},
    ]
    text = json.dumps(rows)

    status, body = upload(studio, project, role="set", name="tarn.json", text=text)
    assert (status, roles(body, "tarn.json")) == (200, {"prompt": "input", "body": "tag", "output": "answer",
                                                         "kind": "ignore"})
    status, body = upload(studio, project, role="set", name="tarn.json", text=text,
                          mapping={"prompt": "tag", "body": "input", "kind": "tag"})

    assert (status, len(body["files"])) == (200, 1)
    assert roles(body, "tarn.json") == {"prompt": "tag", "body": "input", "output": "answer", "kind": "tag"}
    assert body["files"][0]["problems"] == [
        "The column kind cannot be a tag, because the workbench uses that name. Rename the column."]
    view = imported(studio, project)
    assert [(axis.name, axis.values) for axis in view.plan.axes] == [("prompt", ("house rules", "base game"))]
    assert examples(studio, project) == [
        ("Does a boat count as a tile?", "Does a boat count as a tile?", "No.", "", {"prompt": "house rules"}),
        ("How long is a turn?", "How long is a turn?", "One action.", "", {"prompt": "base game"}),
        ("May two players share a boat?", "May two players share a boat?", "Yes, on a lake tile.", "",
         {"prompt": "house rules"}),
    ]


def test_a_jsonl_file_keeps_listed_grading_points_and_nested_tags(opening):
    studio = opening(None)
    project = project_of(studio)
    lines = [
        {"input": "What ends the game?", "reference_answer": "The last tarn tile.",
         "grading_points": ["Names the tarn tile", "Says it is the last one"], "tags": {"phase": "end"}},
        {"input": "What starts the game?", "reference_answer": "The first draw.", "grading_points": [],
         "tags": {"phase": "start"}},
    ]

    status, body = upload(studio, project, role="set", name="tarn.jsonl",
                          text="".join(json.dumps(line) + "\n" for line in lines))

    assert (status, roles(body, "tarn.jsonl")) == (200, {"input": "input", "reference_answer": "answer",
                                                          "grading_points": "points", "phase": "tag"})
    imported(studio, project)
    assert examples(studio, project) == [
        ("What ends the game?", "What ends the game?", "The last tarn tile.",
         "- Names the tarn tile\n- Says it is the last one", {"phase": "end"}),
        ("What starts the game?", "What starts the game?", "The first draw.", "", {"phase": "start"}),
    ]


def test_a_column_with_more_than_eight_values_or_long_values_is_not_a_tag(opening):
    studio = opening(None)
    project = project_of(studio)
    text = "question,answer,seat,size\n" + "".join(f"Question {n}?,Answer {n}.,seat {n},{'big' if n % 2 else 'small'}\n"
                                                    for n in range(9))

    status, body = upload(studio, project, role="set", name="seats.csv", text=text)

    assert (status, roles(body, "seats.csv")) == (200, {"question": "input", "answer": "answer", "seat": "ignore",
                                                         "size": "tag"})


def test_every_cap_answers_422_with_a_sentence_and_stores_nothing(opening):
    studio = opening(None)
    project = project_of(studio)
    header = "question,answer\n"
    cases = [
        (dict(role="set", name="rows.csv", text=header + "q,a\n" * 2001),
         "rows.csv has 2001 rows. An eval set file can hold at most 2000."),
        (dict(role="set", name="big.csv", text=header + "q,a\n" + "x" * 5_000_000),
         "big.csv is over 5 MB. Split it into smaller files."),
        (dict(role="set", name="cell.csv", text=header + "q," + "a" * 20_001 + "\n"),
         "cell.csv has a cell of 20001 characters in answer. A cell can hold at most 20000."),
        (dict(role="set", name="sheet.xlsx", text=header + "q,a\n"),
         "An eval set must be a .csv, .json or .jsonl file."),
        (dict(role="set", name="one.json", text='{"question": "q", "answer": "a"}'),
         "one.json must hold one object per example: a CSV with a header row, a JSON array of objects, or one JSON "
         "object per line."),
        (dict(role="set", name="cut.json", text='[{"question": "q"'),
         "cut.json could not be read as JSON: Expecting ',' delimiter: line 1 column 18 (char 17)."),
        (dict(role="material", name="rules.pdf", text="%PDF-1.7"),
         "Material must be text: a .txt, .md, .csv or .json file, or pasted text."),
        (dict(role="material", name="rules.txt", text="r" * 1_000_001),
         "The material of one eval set can hold 1 MB of text in total. Send a shorter file."),
        (dict(role="material", name="", text="rules"), "Send a named text file."),
    ]

    for fields, say in cases:
        assert upload(studio, project, **fields) == (422, {"say": say})

    assert project.view().files == ()
    status, body = upload(studio, project, role="material", name="rules.txt", text="r" * 600_000)
    assert (status, [f["chars"] for f in body["files"]]) == (200, [600_000])
    assert upload(studio, project, role="material", name="more.txt", text="m" * 400_001) == (
        422, {"say": "The material of one eval set can hold 1 MB of text in total. Send a shorter file."})


def test_a_file_with_no_question_column_says_so_and_cannot_be_imported(opening):
    studio = opening(None)
    project = project_of(studio)

    status, body = upload(studio, project, role="set", name="odd.csv", text="first,second\nalpha,beta\ngamma,delta\n")

    file = StudioView.model_validate(body).files[0]
    assert (status, file.rows, file.problems) == (
        200, 0, ("No column looks like the question. Choose the column that holds it.",))
    assert call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="imp", kind="import"))[:2] == (
        409, {"say": "There is no new eval set file to read. Add a file first."})

    status, body = upload(studio, project, role="set", name="odd.csv", text="first,second\nalpha,beta\ngamma,delta\n",
                          mapping={"first": "input", "second": "answer"})
    assert (status, body["files"][0]["rows"], body["files"][0]["problems"]) == (200, 2, [])
    assert imported(studio, project).project.examples == 2


def test_a_file_added_to_an_open_set_is_a_proposal_and_a_row_the_set_has_is_not_doubled(opening):
    studio = opening(None)
    project = project_of(studio)
    upload(studio, project, role="set", name="tarn.csv", text=CSV)
    imported(studio, project)
    first = answers(project)[0]
    status, _, _ = call(studio, "POST", f"/p/{project.id}/api/commit",
                        {"id": "keep-1", "base": 0, "judgements": [{"item": first.key, "decision": "in"}]})
    assert status == 200
    more = ("question,answer,Difficulty\n"
            "How many tiles does a player draw?,Three tiles.,easy\n"
            "What is a ridge?,A row of three hill tiles.,hard\n"
            "Who moves first?,The youngest player.,easy\n")
    assert upload(studio, project, role="set", name="more.csv", text=more)[0] == 200

    call(studio, "POST", f"/p/{project.id}/api/studio/jobs", JobRequest(id="more", kind="import"))
    view = wait(project)
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="more"))
    proposal = StudioView.model_validate(body).proposal

    assert (view.job.say, status) == ("2 examples read from your file.", 200)
    assert [(part.id, part.kind, part.say, [after.input for after in part.after]) for part in proposal.parts] == [
        ("import", "new", "2 examples from your file.", ["How many tiles does a player draw?", "What is a ridge?"])]
    assert (proposal.diff.cases_in, project.view().project.examples) == ((3, 4), 3)
    status, receipt, _ = call(studio, "POST", f"/p/{project.id}/api/commit", proposal.change)
    assert (status, receipt["diff"]["cases_in"], project.view().project.version) == (200, [3, 4], 1)
    assert [row[0] for row in examples(studio, project)] == ["Drawing", "Placing", "What is a ridge?", "Who moves first?"]
    left_out = answers(project, decision="out")
    assert [(row.heading, row.outcome.by) for row in left_out] == [("Answer · How many tiles does a player draw?", "mined")]
    _, card, _ = call(studio, "GET", f"/p/{project.id}/api/card/{left_out[0].card}")
    assert (card["parts"][1]["mined"], card["parts"][1]["can_include"]) == (
        {"decision": "out", "why": "near-duplicate"}, True)
    assert next(row for row in answers(project) if row.key == first.key).outcome.by == "judgement"


def test_a_column_named_like_a_tag_of_the_set_is_that_tag_even_with_one_value(opening):
    """The set leaves out every easy example. Rows that a file tags easy must meet that lesson."""
    studio = opening()
    project = new_set(studio)
    note(project, "lesson: difficulty=easy")
    run_job(project, "revise", id="notes")
    lesson = project.offer(Offer(job="notes")).proposal.change
    project.workbench.commit(lesson)

    status, body = upload(studio, project, role="set", name="easy.csv", text=(
        "question,answer,difficulty\nWhat is a ridge?,A row of three hill tiles.,easy\nWho moves first?,The youngest player.,easy\n"))
    _, cased = upload(studio, project, role="set", name="cased.csv", text=(
        "question,answer,Difficulty\nHow long is a turn?,One action.,easy\n"))
    run_job(project, "import", id="imp")
    proposal = project.offer(Offer(job="imp")).proposal
    receipt = project.workbench.commit(proposal.change)

    assert (status, roles(body, "easy.csv")) == (200, {"question": "input", "answer": "answer", "difficulty": "tag"})
    assert roles(cased, "cased.csv") == {"question": "input", "answer": "answer", "Difficulty": "tag"}
    assert (len(proposal.parts[0].after), receipt.diff.cases_in) == (3, (8, 8))
    new = [row for row in answers(project) if row.facets["born"] == "2"]
    assert [(row.facets["difficulty"], row.outcome.decision, row.outcome.by) for row in new] == [
        ("easy", "out", f"rule:{lesson.add_rules[0].id}")] * 3
    assert [axis.name for axis in project.view().plan.axes] == ["difficulty", "area"]


def test_tag_values_that_the_plan_cannot_take_are_refused_before_anything_is_installed(opening, home):
    studio = opening()
    project = project_of(studio)
    project.set_plan(PLAN)
    long = "question,answer,area\nWhat is a ridge?,A row of three hill tiles.," + "n" * 4200 + "\n"
    upload(studio, project, role="set", name="long.csv", text=long, mapping={"area": "tag"})
    run_job(project, "import", id="long")

    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="long"))

    assert (status, body) == (409, {"say": (
        "The tag area has a value that is not one line of at most 40 characters: “nnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnnn…”. "
        "Shorten it, or set that column of the file to ignore.")})
    assert not (home / "projects" / project.id / "studio" / "rev").exists()
    status, body, _ = call(studio, "GET", f"/p/{project.id}/api/studio")
    assert (status, body["project"]["stage"]) == (200, "setup")

    project = new_set(studio, sentence="A second Tarn set.")
    judge_in = {"id": "keep", "base": 0, "judgements": [{"item": answers(project, decision="in")[0].key, "decision": "in"}]}
    call(studio, "POST", f"/p/{project.id}/api/commit", judge_in)
    rows = "".join(f"Question {n}?,Answer {n}.,level {n}\n" for n in range(8))
    upload(studio, project, role="set", name="many.csv", text="question,answer,difficulty\n" + rows)
    run_job(project, "import", id="many")
    status, body, _ = call(studio, "POST", f"/p/{project.id}/api/studio/proposal", Offer(job="many"))

    assert (status, body) == (409, {"say": "These examples would give the tag difficulty 11 values, and a tag can have "
                                           "at most 8. Leave that part out, or set that column of the file to ignore."})
    assert project.view().proposal is None

    upload(studio, project, role="set", name="many.csv", text="question,answer,difficulty\n" + "".join(rows.splitlines(True)[:5]))
    run_job(project, "import", id="five")
    proposal = project.offer(Offer(job="five")).proposal
    project.workbench.commit(proposal.change)
    values = ("easy", "medium", "hard", "level 0", "level 1", "level 2", "level 3", "level 4")
    assert project.view().plan.axes[0].values == values
    assert next(facet.values for facet in project.workbench.state().facets["claim"] if facet.name == "difficulty") == values
