"""Written examples as plain rows: examples.jsonl, examples.csv for a spreadsheet, and dataset.json with the counts.

examples.jsonl can be imported into the studio again and gives the same examples back.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from pathlib import Path
from typing import Sequence

from pydantic import JsonValue

from evalminer.cases import Admitted, Case, Written
from evalminer.exporters import Expected
from evalminer.spec import SpecError


def _rows(admitted: Sequence[Admitted]) -> list[dict[str, JsonValue]]:
    rows = []
    for one in admitted:
        answer = next((claim for claim in one.claims if isinstance(claim, Written)), None)
        if answer is None:
            raise SpecError(f"{one.case.id}: the examples export needs a written answer on every example")
        attrs = one.case.attrs
        rows.append({
            "id": one.case.id, "title": attrs.get("title", ""), "input": attrs["input"], "reference_answer": answer.text,
            "grading_points": list(answer.points), "tags": dict(answer.model_extra or {}),
            "origin": attrs.get("origin", ""), "revision": attrs.get("born", 0),
        })
    return rows


class Examples:
    def __init__(self, options: dict[str, JsonValue]) -> None:
        if options:
            raise SpecError(f"the examples export takes no options, got {sorted(options)}")

    def render_input(self, case: Case) -> str:
        return str(case.attrs["input"])

    def write(self, admitted: Sequence[Admitted], out_dir: Path, run_info: dict[str, JsonValue]) -> dict[str, Path]:
        rows = _rows(admitted)
        tags = sorted({name for row in rows for name in row["tags"]})
        table = io.StringIO()
        writer = csv.writer(table, lineterminator="\n")
        writer.writerow(["id", "title", "input", "reference_answer", "grading_points", *tags, "origin", "revision"])
        for row in rows:
            writer.writerow([row["id"], row["title"], row["input"], row["reference_answer"],
                             "\n".join(row["grading_points"]), *(row["tags"].get(name, "") for name in tags),
                             row["origin"], row["revision"]])
        counts = {name: dict(sorted(Counter(row["tags"][name] for row in rows if name in row["tags"]).items()))
                  for name in tags}
        files = {
            "examples.jsonl": "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            "examples.csv": table.getvalue(),
            "dataset.json": json.dumps({**run_info, "examples": len(rows), "tags": counts}, indent=2, sort_keys=True,
                                       ensure_ascii=False) + "\n",
        }
        paths = {}
        for name, text in files.items():
            paths[name] = out_dir / name
            paths[name].write_text(text, encoding="utf-8")
        return paths

    def parse_expected(self, path: Path) -> list[Expected]:
        expected = []
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                expected.append(Expected(episode_id=row["id"], pin={},
                                         statements=(row["reference_answer"], *row["grading_points"])))
        return expected
