"""What the studio keeps on disk: the home folder, uploaded files and their parsing, and revisions.

    <home>/.lock                       one process per home
    <home>/cache/llm/<ask key>.json    model replies, shared by all projects
    <home>/projects/<id>/              a run folder that the workbench opens
        spec.lock.yaml, episodes.json, ledger.jsonl     a copy of the newest revision
        workbench/                     the engine's: log.jsonl, pool.<fingerprint>.json, exports/
        studio/topic.json, plan.json, files/, rev/<n>/, jobs/<id>/, said/<id>/

A revision is written whole in a scratch folder and published with one rename. `install` copies its three run
files to the project root. It is idempotent, so start-up finishes a copy that a crash cut short.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from evalminer.spec import WorkflowSpec
from evalminer.studio import sheet
from evalminer.studio.model import MAX_VALUES, ColumnRole, ColumnView, FileView, Plan, Proposed, Unread, Upload
from evalminer.studio.sheet import Example
from evalminer.timeline import Frozen
from evalminer.workbench.model import Change, Entry
from evalminer.workbench.pool import fingerprint

RUN_FILES = ("spec.lock.yaml", "episodes.json", "ledger.jsonl")
SET_BYTES = 5_000_000
SET_ROWS = 2000
CELL_CHARS = 20_000
MATERIAL_BYTES = 1_000_000
"""All material of one project together."""
PROBLEMS_SHOWN = 20
ROLE_WORDS: dict[ColumnRole, tuple[str, ...]] = {
    "input": ("input", "question", "prompt"),
    "answer": ("answer", "reference", "expected", "output"),
    "points": ("points", "rubric", "criteria"),
    "title": ("title",),
}
"""Column names that give a column its role, in the order the roles are filled."""
NOT_TAGS = frozenset({"revision", *sheet.RESERVED})
TEXT_NAMES = (".txt", ".md", ".csv", ".json", ".jsonl")


class BadFile(Exception):
    """An upload the studio cannot take. The message is one sentence for the person."""


class Meta(Frozen):
    """episodes.json of a revision. `ids` is the field the engine's fingerprint and funnel expect."""

    ids: tuple[str, ...]
    n: int
    plan: Plan
    job: str | None = None
    accepted: tuple[str, ...] = ()
    read_through: int = 0
    read_within: int | None = None
    """How far the notes were read when this revision was made: all of change `read_through`, or with a number here
    only its notes up to that `NoteRef.nth`. See `sheet.read_to`."""
    parent: str | None = None
    files: tuple[str, ...] = ()
    """Digests of the set files whose rows are in the set."""
    landed: tuple[sheet.Landed, ...] = ()
    """The landings that made this revision from its parent: edits, instructions and undos. See STREAM.md."""
    history: tuple[str, ...] = ()
    """Rows that are in the ledger and are not the live row of their family. The stream does not show them."""


LAND = "land"
"""`Pending.job` of a revision that a landing made. A label only: a landing is told by `Meta.landed`, because a job
of the old flow may carry this id."""


class Pending(Frozen):
    """proposal.json of a revision the expert has not confirmed yet, or of a landing with the change it sent."""

    job: str
    parts: tuple[Proposed, ...] = ()
    accepted: tuple[str, ...] = ()
    unread: tuple[Unread, ...] = ()
    change: Change


class Revision(Frozen):
    n: int
    fingerprint: str
    meta: Meta
    rows: tuple[Example, ...]
    pending: Pending | None = None


class Head(Frozen):
    """A revision without its rows. One landing makes one revision, so a project holds many of them."""

    n: int
    fingerprint: str
    meta: Meta
    pending: Pending | None = None


class Stored(Frozen):
    """One uploaded file: studio/files/<id>.json."""

    view: FileView
    """As the file was read when it came. `shown` reads a set again against the tags the plan has now."""
    text: str
    mapping: dict[str, ColumnRole] = {}
    """The roles the expert chose. Every other column is guessed again whenever the file is read."""
    digest: str


def put(path: Path, data: bytes) -> None:
    """Replace a file with one rename, after its bytes reached the drive."""
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with scratch.open("wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(scratch, path)


def slug(text: str, taken: Sequence[str]) -> str:
    base = "-".join(re.findall(r"[a-z0-9]+", text.lower())[:6])[:40].strip("-") or "set"
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}-{n}"
    return name


# ---------------------------------------------------------------- uploaded files


Cell = str | list[str]
"""A list is kept as a list, so grading points given as a JSON array read back exactly."""


def _text(cell: Cell) -> str:
    return "\n".join(cell) if isinstance(cell, list) else cell


def _cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value) if isinstance(value, (int, float)) else json.dumps(value, ensure_ascii=False)


EXPORTED: dict[str, ColumnRole] = {
    "id": "ignore", "title": "title", "input": "input", "reference_answer": "answer", "grading_points": "points",
    "origin": "ignore", "revision": "ignore",
}
"""The columns of the studio's own examples.jsonl, beside `tags`. `exporters/examples.py` writes them."""


@dataclass(frozen=True)
class _Table:
    rows: list[dict[str, Cell]]
    """Column -> text."""
    nested: dict[str, str]
    """A column that came from a key of a nested object -> that key, which is the tag it names."""
    exported: bool
    """The studio wrote this file. So the role of each column is known, and an expert kept every row."""


def _exported(raw: Sequence[Mapping[str, object]]) -> bool:
    return bool(raw) and all(
        row.keys() == {*EXPORTED, "tags"} and isinstance(row["input"], str) and isinstance(row["reference_answer"], str)
        and isinstance(row["grading_points"], list) and isinstance(row["tags"], dict) for row in raw)


def _records(name: str, text: str) -> _Table:
    """The rows of a set file. A nested object gives one column per key, named by the key.

    Such a column never takes the name of a top-level column: it is named `<object>.<key>` then.
    """
    lower = name.lower()
    try:
        if lower.endswith(".jsonl"):
            raw = [json.loads(line) for line in text.splitlines() if line.strip()]
        elif lower.endswith(".json"):
            raw = json.loads(text)
        else:
            raw = list(csv.DictReader(io.StringIO(text)))
    except (ValueError, csv.Error) as error:
        raise BadFile(f"{name} could not be read as {'JSON' if lower.endswith(('.json', '.jsonl')) else 'CSV'}: {error}.") from None
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise BadFile(f"{name} must hold one object per example: a CSV with a header row, a JSON array of objects, "
                      "or one JSON object per line.")
    if len(raw) > SET_ROWS:
        raise BadFile(f"{name} has {len(raw)} rows. An eval set file can hold at most {SET_ROWS}.")
    top = {str(key) for row in raw for key, value in row.items() if key is not None and not isinstance(value, dict)}
    rows, nested = [], {}
    for row in raw:
        flat: dict[str, Cell] = {}
        for key, value in row.items():
            if key is None:
                continue
            if not isinstance(value, dict):
                flat[str(key)] = [_cell(v) for v in value] if isinstance(value, list) else _cell(value)
                continue
            for inner, cell in value.items():
                column = str(inner)
                while column in top:
                    column = f"{key}.{column}"
                nested[column] = str(inner)
                flat.setdefault(column, [_cell(v) for v in cell] if isinstance(cell, list) else _cell(cell))
        rows.append(flat)
    return _Table(rows, nested, _exported(raw))


def guess(
    columns: Mapping[str, Sequence[str]], tags: Sequence[str] = (), nested: Mapping[str, str] = {},
) -> dict[str, ColumnRole]:
    """Each column's role, from its name. A column named like one of `tags`, the tags of the plan, is that tag.

    Any other column with a few short values becomes a tag. `nested` gives the tag a column of a nested object names.
    """
    roles: dict[str, ColumnRole] = {}
    names = {column: re.sub(r"[^a-z]+", " ", column.lower()).strip() for column in columns}
    for role, words in ROLE_WORDS.items():
        free = [c for c in columns if c not in roles]
        exact = [c for c in free if names[c] in words]
        partial = [c for c in free if any(word in names[c].split() for word in words)]
        loose = [c for c in free if any(word in names[c] for word in words)]
        for column in (exact or partial or loose)[:1]:
            roles[column] = role
    for column, values in columns.items():
        if column in roles:
            continue
        if sheet.tag_named(nested.get(column, column), tags):
            # Whatever its values are: a lesson on that tag must meet these rows, and `sheet.fit` judges the values.
            roles[column] = "tag"
            continue
        distinct = {v for v in values if v.strip()}
        short = all(len(v) <= sheet.NAME_CHARS and "\n" not in v for v in distinct)
        tag = column.lower() not in NOT_TAGS and 2 <= len(distinct) <= MAX_VALUES and short
        roles[column] = "tag" if tag else "ignore"
    return roles


def _points(cell: Cell) -> tuple[str, ...]:
    """A list as it is. Text is one point per line, without its list bullet."""
    if isinstance(cell, list):
        return tuple(point.strip() for point in cell if point.strip())
    lines = (re.sub(r"^\s*[-*•]\s+", "", line).strip() for line in cell.splitlines())
    return tuple(line for line in lines if line)


def parse_set(upload: Upload, tags: Sequence[str] = ()) -> tuple[FileView, _Table, dict[str, ColumnRole]]:
    """The file's view, its rows, and the role of each column. `tags` are the tags of the plan. Raises BadFile over a cap."""
    if len(upload.text.encode()) > SET_BYTES:
        raise BadFile(f"{upload.name} is over {SET_BYTES // 1_000_000} MB. Split it into smaller files.")
    table = _records(upload.name, upload.text)
    rows = table.rows
    columns: dict[str, list[str]] = {}
    for row in rows:
        for column, cell in row.items():
            value = _text(cell)
            if len(value) > CELL_CHARS:
                raise BadFile(f"{upload.name} has a cell of {len(value)} characters in {column}. "
                              f"A cell can hold at most {CELL_CHARS}.")
            columns.setdefault(column, []).append(value)
    # Nothing of the studio's own file is guessed: a tag named "answer" would take the place of the answer.
    known = ({column: EXPORTED.get(column, "tag") for column in columns} if table.exported
             else guess(columns, tags, table.nested))
    roles = {**known, **{c: role for c, role in upload.mapping.items() if c in columns}}
    by_role = {role: column for column, role in roles.items() if role != "tag" and role != "ignore"}
    problems = []
    if "input" not in by_role:
        problems.append("No column looks like the question. Choose the column that holds it.")
    usable = 0
    for n, row in enumerate(rows, 1):
        if "input" not in by_role:
            break
        if not _text(row.get(by_role["input"], "")).strip():
            problems.append(f"Row {n} has no question, so it is left out.")
        elif not any(_text(row.get(by_role.get(role, ""), "")).strip() for role in ("answer", "points")):
            problems.append(f"Row {n} has no answer and no grading points, so it is left out.")
        else:
            usable += 1
    if len(problems) > PROBLEMS_SHOWN:
        problems = [*problems[:PROBLEMS_SHOWN], f"And {len(problems) - PROBLEMS_SHOWN} more rows are left out."]
    problems += [f"The column {column} cannot be a tag, because the workbench uses that name. Rename the column."
                 for column, role in roles.items() if role == "tag" and table.nested.get(column, column) in sheet.RESERVED]
    shown = tuple(ColumnView(name=column, role=roles[column], sample=tuple(v for v in values if v.strip())[:3])
                  for column, values in columns.items())
    file_id = "s" + hashlib.sha256(upload.name.encode()).hexdigest()[:8]
    file = FileView(id=file_id, role="set", name=upload.name, chars=len(upload.text), rows=usable, columns=shown,
                    problems=tuple(problems))
    return file, table, roles


def _upload(stored: Stored) -> Upload:
    return Upload(role="set", name=stored.view.name, text=stored.text, mapping=stored.mapping)


def examples(stored: Stored, at: datetime, born: int, tags: Sequence[str] = ()) -> list[Example]:
    """The usable rows of a set file as examples, read against `tags`, the tags of the plan.

    A column that names a tag of the plan gives that tag. Every other tag column is kept under its own name: the
    plan decides which become tags.
    """
    _, table, roles = parse_set(_upload(stored), tags)
    by_role = {role: column for column, role in roles.items() if role not in ("tag", "ignore")}
    named = {column: sheet.tag_named(name, tags) or name
             for column, name in ((column, table.nested.get(column, column)) for column, role in roles.items() if role == "tag")}
    found = []
    def cell(row: Mapping[str, Cell], column: str | None) -> str:
        return _text(row.get(column or "", "")).strip()

    for row in table.rows:
        text = cell(row, by_role.get("input"))
        answer = cell(row, by_role.get("answer"))
        points = _points(row.get(by_role.get("points", ""), ""))
        if not text or not (answer or points):
            continue
        title = cell(row, by_role.get("title")) or text.splitlines()[0][:80]
        name = sheet.example_id(text, answer, points)
        found.append(Example(id=name, title=title, input=text, answer=answer, points=points,
                             tags={tag: cell(row, column) for column, tag in named.items() if cell(row, column)},
                             origin="imported", born=born, family=name, at=at, kept=table.exported))
    return found


def _files(project: Path) -> Path:
    return project / "studio" / "files"


def files(project: Path) -> list[Stored]:
    folder = _files(project)
    stored = [Stored.model_validate_json(p.read_bytes()) for p in sorted(folder.glob("*.json"))] if folder.is_dir() else []
    return sorted(stored, key=lambda s: (s.view.role, s.view.name, s.view.id))


def shown(stored: Stored, tags: Sequence[str]) -> Stored:
    """A set file with the view it has against `tags`, the tags the plan has now."""
    return stored if stored.view.role != "set" else stored.model_copy(update={"view": parse_set(_upload(stored), tags)[0]})


def add_file(project: Path, upload: Upload, tags: Sequence[str] = ()) -> FileView:
    """Cap, parse, guess roles, store. A set sent again replaces the file. Raises BadFile."""
    if not upload.name.strip() or "\0" in upload.text:
        raise BadFile("Send a named text file.")
    if upload.role == "set":
        if not upload.name.lower().endswith((".csv", ".json", ".jsonl")):
            raise BadFile("An eval set must be a .csv, .json or .jsonl file.")
        file, _, roles = parse_set(upload, tags)
        digest = hashlib.sha256(json.dumps([upload.text, sorted(roles.items())]).encode()).hexdigest()[:16]
        chosen = {column: role for column, role in upload.mapping.items() if column in roles}
        stored = Stored(view=file, text=upload.text, mapping=chosen, digest=digest)
    else:
        if "." in upload.name and not upload.name.lower().endswith(TEXT_NAMES):
            raise BadFile("Material must be text: a .txt, .md, .csv or .json file, or pasted text.")
        digest = hashlib.sha256(upload.text.encode()).hexdigest()[:16]
        have = [s for s in files(project) if s.view.role == "material"]
        same = next((s for s in have if s.digest == digest), None)
        if same:
            return same.view
        if sum(len(s.text.encode()) for s in have) + len(upload.text.encode()) > MATERIAL_BYTES:
            raise BadFile(f"The material of one eval set can hold {MATERIAL_BYTES // 1_000_000} MB of text in total. "
                          "Send a shorter file.")
        file = FileView(id="m" + digest[:8], role="material", name=upload.name, chars=len(upload.text))
        stored = Stored(view=file, text=upload.text, digest=digest)
    put(_files(project) / f"{file.id}.json", stored.model_dump_json().encode())
    return file


def remove_file(project: Path, file_id: str) -> bool:
    """Forget one uploaded file. False when no stored file has this id."""
    for stored in files(project):
        if stored.view.id == file_id:
            # The path is built from an id this module made, never from the request.
            (_files(project) / f"{stored.view.id}.json").unlink()
            return True
    return False


# ---------------------------------------------------------------- revisions


NUMBERED = re.compile(r"\d{4,}")
"""The name of a published revision. Every landing makes one, so the number can pass four digits."""


def _revs(project: Path) -> Path:
    return project / "studio" / "rev"


def revisions(project: Path) -> list[int]:
    folder = _revs(project)
    return sorted(int(p.name) for p in folder.iterdir() if NUMBERED.fullmatch(p.name)) if folder.is_dir() else []


def read_head(project: Path, n: int) -> Head:
    folder = _revs(project) / f"{n:04d}"
    meta = Meta.model_validate_json((folder / "episodes.json").read_bytes())
    proposal = folder / "proposal.json"
    pending = Pending.model_validate_json(proposal.read_bytes()) if proposal.exists() else None
    return Head(n=n, fingerprint=fingerprint(folder), meta=meta, pending=pending)


def read_revision(project: Path, n: int) -> Revision:
    head = read_head(project, n)
    ledger = _revs(project) / f"{n:04d}" / "ledger.jsonl"
    rows = tuple(Example.model_validate_json(line) for line in ledger.read_bytes().splitlines() if line)
    return Revision(n=n, fingerprint=head.fingerprint, meta=head.meta, rows=rows, pending=head.pending)


class Scratch:
    """A revision being written. Nothing of it is visible until `publish`."""

    def __init__(self, project: Path, spec: WorkflowSpec, meta: Meta, rows: Sequence[Example]) -> None:
        self._project = project
        self.meta = meta
        _revs(project).mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix="writing-", dir=_revs(project)))
        put(self.folder / "spec.lock.yaml", yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False,
                                                           allow_unicode=True).encode())
        put(self.folder / "episodes.json", meta.model_dump_json().encode())
        put(self.folder / "ledger.jsonl", "".join(row.model_dump_json() + "\n" for row in rows).encode())
        self.fingerprint = fingerprint(self.folder)

    def publish(self, pool_json: str, pending: Pending | None = None, *, replace: bool = False) -> None:
        """One rename. With `replace`, a revision of the same number that was never confirmed goes first.

        Without it the rename fails on a revision that exists, so a revision the log is on cannot be lost. With it,
        `drop_revision` raises `Held` for a revision the log names.
        """
        put(self.folder / "pool.json", pool_json.encode())
        if pending:
            put(self.folder / "proposal.json", pending.model_dump_json().encode())
        if replace:
            drop_revision(self._project, self.meta.n)
        self.folder.rename(_revs(self._project) / f"{self.meta.n:04d}")

    def discard(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def set_pending(project: Path, n: int, pending: Pending) -> None:
    put(_revs(project) / f"{n:04d}" / "proposal.json", pending.model_dump_json().encode())


class Held(Exception):
    """The log names this revision, or the log could not be read to rule that out. Nothing was deleted."""


def _named(project: Path) -> set[str]:
    """Every revision the log on disk names: the one each line was written on, and the one its change moves to."""
    # Only a log that is not there names nothing. One that cannot be looked at is not known to be absent.
    try:
        log = (project / "workbench" / "log.jsonl").read_bytes()
    except FileNotFoundError:
        return set()
    # A last line without its newline is a write that was cut off. The engine sets it aside when it opens.
    entries = [Entry.model_validate_json(line) for line in log.split(b"\n")[:-1]]
    return {name for entry in entries for name in (entry.fingerprint, entry.change.rebase) if name}


def drop_revision(project: Path, n: int) -> None:
    """Remove a revision and its pool snapshot. The only place where a published revision is deleted.

    Raises `Held`, with nothing deleted, when a line of the log on disk names the revision or the log cannot be
    read. The engine opens only a log whose every revision it finds. What the engine answered is no proof that the
    log lacks a line: it can fail after it wrote the line, and what it holds in memory can be older than its file.
    """
    folder = _revs(project) / f"{n:04d}"
    if not folder.is_dir():
        return
    stamp = fingerprint(folder)
    try:
        held = stamp in _named(project)
    except (OSError, ValueError) as error:
        raise Held(n) from error
    if held:
        raise Held(n)
    gone = folder.with_name(f"dropped-{n:04d}-{os.getpid()}")
    folder.rename(gone)
    shutil.rmtree(gone, ignore_errors=True)
    (project / "workbench" / f"pool.{stamp}.json").unlink(missing_ok=True)


def install(project: Path) -> str | None:
    """Root files := the newest revision. Idempotent. Returns its fingerprint, or None when there is no revision."""
    folder = _revs(project)
    if folder.is_dir():
        for leftover in folder.iterdir():
            if not NUMBERED.fullmatch(leftover.name):
                shutil.rmtree(leftover, ignore_errors=True)
    numbers = revisions(project)
    if not numbers:
        return None
    source = folder / f"{numbers[-1]:04d}"
    stamp = fingerprint(source)
    snapshot = project / "workbench" / f"pool.{stamp}.json"
    if not snapshot.exists():
        put(snapshot, (source / "pool.json").read_bytes())
    for name in RUN_FILES:
        data = (source / name).read_bytes()
        target = project / name
        if not target.exists() or target.read_bytes() != data:
            put(target, data)
    return stamp
