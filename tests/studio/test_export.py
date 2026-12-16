"""Export through the engine writes plain files, and the exported examples.jsonl imports as the same examples."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from evalminer.studio.model import JobRequest, NewProject, Offer, Upload
from tests.studio.conftest import answers, commit, judge, new_set, wait


def exported(project) -> dict[str, Path]:
    receipt = commit(project, export=True)
    return {name: Path(path) for name, path in receipt.export.files.items()}


def test_export_writes_the_three_files_with_the_set_as_the_expert_left_it(opening):
    studio = opening()
    project = new_set(studio)
    rows = answers(project, decision="in")
    left_out, corrected = rows[0], rows[1]
    judge(project, left_out.key, "out", "too easy")
    judge(project, corrected.key, "in", edits={"difficulty": "hard"})

    files = exported(project)

    assert sorted(files) == ["dataset.json", "examples.csv", "examples.jsonl"]
    lines = [json.loads(line) for line in files["examples.jsonl"].read_text().splitlines()]
    assert len(lines) == 10
    assert sorted(lines[0]) == ["grading_points", "id", "input", "origin", "reference_answer", "revision", "tags", "title"]
    ids = [line["id"] for line in lines]
    assert left_out.card.removeprefix("case:") not in ids
    fixed = next(line for line in lines if line["id"] == corrected.card.removeprefix("case:"))
    assert (corrected.facets["difficulty"], fixed["tags"]["difficulty"], fixed["origin"], fixed["revision"]) == (
        "easy", "hard", "generated", 0)
    table = list(csv.DictReader(io.StringIO(files["examples.csv"].read_text())))
    assert list(table[0]) == ["id", "title", "input", "reference_answer", "grading_points", "area", "difficulty", "origin",
                              "revision"]
    assert [row["id"] for row in table] == ids
    assert [(row["input"], row["reference_answer"], row["grading_points"].split("\n")) for row in table] == [
        (line["input"], line["reference_answer"], line["grading_points"]) for line in lines]
    dataset = json.loads(files["dataset.json"].read_text())
    assert (dataset["examples"], dataset["cases"], dataset["workbench_version"]) == (10, 10, 2)
    assert dataset["tags"] == {"area": {"east": 2, "north": 2, "south": 3, "west": 3},
                               "difficulty": {"easy": 2, "hard": 5, "medium": 3}}


def test_the_exported_examples_file_imports_as_the_same_examples(opening, tmp_path):
    studio = opening()
    project = new_set(studio)
    files = exported(project)
    original = [json.loads(line) for line in files["examples.jsonl"].read_text().splitlines()]

    again = studio.project(studio.create(NewProject(sentence="The Tarn set, read back.")).id)
    again.add_file(Upload(role="set", name="examples.jsonl", text=files["examples.jsonl"].read_text()))
    again.start(JobRequest(id="imp", kind="import"))
    assert wait(again).job.say == "11 examples read from your file."
    again.offer(Offer(job="imp"))
    back = [json.loads(line) for line in exported(again)["examples.jsonl"].read_text().splitlines()]

    def text(rows: list[dict]) -> list[dict]:
        return sorted(({k: row[k] for k in ("id", "title", "input", "reference_answer", "grading_points", "tags")}
                       for row in rows), key=lambda row: row["id"])

    assert len(original) == 11
    assert text(back) == text(original)
    assert {row["origin"] for row in back} == {"imported"}


TWINS = (
    "question,solution,answer\n"
    '"How many tiles does a player draw at the start of a turn?","Three tiles.",easy\n'
    '"How many tiles does a player draw at the start of a round?","Three tiles, as in a turn.",hard\n'
    '"Can a tarn tile touch a ridge?","No. A tarn tile needs open ground.",hard\n'
)
MAPPING = {"solution": "answer", "answer": "tag"}


def lines_of(path: Path) -> list[dict]:
    return sorted((json.loads(line) for line in path.read_text().splitlines()), key=lambda row: row["input"])


def read_back(studio, text: str):
    """A new project whose first set is the import of an exported examples.jsonl."""
    again = studio.project(studio.create(NewProject(sentence="The Tarn set, read back.")).id)
    again.add_file(Upload(role="set", name="examples.jsonl", text=text))
    again.start(JobRequest(id="imp", kind="import"))
    assert wait(again).job.state == "ready"
    again.offer(Offer(job="imp"))
    return again


def test_a_tag_named_answer_reads_back_as_that_tag_and_the_answers_stay_the_answers(opening):
    studio = opening(None)
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.add_file(Upload(role="set", name="tarn.csv", text=TWINS, mapping=MAPPING))
    project.start(JobRequest(id="imp", kind="import"))
    wait(project)
    project.offer(Offer(job="imp"))
    file = exported(project)["examples.jsonl"]
    original = lines_of(file)
    assert [(row["reference_answer"], row["tags"]) for row in original] == [
        ("No. A tarn tile needs open ground.", {"answer": "hard"}),
        ("Three tiles.", {"answer": "easy"}),
    ]

    again = read_back(studio, file.read_text())

    columns = {column.name: column.role for column in again.view().files[0].columns}
    assert columns == {"id": "ignore", "title": "title", "input": "input", "reference_answer": "answer",
                       "grading_points": "points", "answer": "tag", "origin": "ignore", "revision": "ignore"}
    back = lines_of(exported(again)["examples.jsonl"])
    assert [(row["id"], row["reference_answer"], row["tags"]) for row in back] == [
        (row["id"], row["reference_answer"], row["tags"]) for row in original]


def test_a_near_duplicate_that_the_expert_kept_is_still_in_the_set_when_the_export_is_read_back(opening):
    studio = opening(None)
    project = studio.project(studio.create(NewProject(sentence="Rulings for the invented board game Tarn.")).id)
    project.add_file(Upload(role="set", name="tarn.csv", text=TWINS, mapping=MAPPING))
    project.start(JobRequest(id="imp", kind="import"))
    wait(project)
    project.offer(Offer(job="imp"))
    (twin,) = answers(project, decision="out")
    assert twin.heading == "Answer · How many tiles does a player draw at the start of a round?"
    judge(project, twin.key, "in")
    file = exported(project)["examples.jsonl"]
    assert [row["input"] for row in lines_of(file)] == [
        "Can a tarn tile touch a ridge?",
        "How many tiles does a player draw at the start of a round?",
        "How many tiles does a player draw at the start of a turn?",
    ]

    again = read_back(studio, file.read_text())

    assert [row["input"] for row in lines_of(exported(again)["examples.jsonl"])] == [
        "Can a tarn tile touch a ridge?",
        "How many tiles does a player draw at the start of a round?",
        "How many tiles does a player draw at the start of a turn?",
    ]
