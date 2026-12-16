"""Score a mined run against a hand-built set. Counting and token overlap only, no model calls."""

from __future__ import annotations

import re
from pathlib import Path

from pydantic import ValidationError

from evalminer.cases import Finding, LedgerRow
from evalminer.exporters import make_exporter
from evalminer.spec import load_spec
from evalminer.timeline import Frozen

LANDED = ("admitted", "control")
MATCH_AT = 0.2
PREVIEW_CHARS = 80
NOT_DISCOVERED = "not discovered"


class Pair(Frozen):
    expected: str
    """First 80 characters of the expected statement."""
    mined: str
    """Title or value of the best mined claim in the same episode, empty when it has none."""
    score: float


class Missing(Frozen):
    episode_id: str
    status: str
    """The ledger status of the episode's first row, or `not discovered` when it has no row."""
    reason: str = ""


class CompareReport(Frozen):
    expected_total: int
    recalled: int
    episode_recall: float
    pin_matched: int
    pin_match: float
    statements_total: int
    statements_matched: int
    statement_recall: float
    pairs: tuple[Pair, ...]
    missing: tuple[Missing, ...]
    extra: int
    """Admitted rows whose episode is not in the expected set."""


def _ratio(part: int, whole: int) -> float:
    return part / whole if whole else 0.0


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _jaccard(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    return len(a & b) / len(a | b) if a | b else 0.0


def _read_ledger(path: Path) -> list[LedgerRow]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(LedgerRow.model_validate_json(line))
        except ValidationError as error:
            first = error.errors(include_input=False, include_url=False)[0]
            raise ValueError(f"{path}:{number}: {first['loc']}: {first['msg']}") from error
    return rows


def _best_pair(statement: str, claims: list[tuple[str, str]]) -> Pair:
    """`claims` holds (label shown, text compared) per mined claim. The first of equal scores wins."""
    best_label, best_score = "", 0.0
    for label, text in claims:
        score = _jaccard(statement, text)
        if score > best_score:
            best_label, best_score = label, score
    return Pair(expected=statement[:PREVIEW_CHARS], mined=best_label, score=best_score)


def compare(run_dir: Path, expected: Path) -> CompareReport:
    spec = load_spec(run_dir / "spec.lock.yaml")
    wanted = make_exporter(spec.export).parse_expected(expected)
    rows = _read_ledger(run_dir / "ledger.jsonl")

    by_episode: dict[str, list[LedgerRow]] = {}
    for row in rows:
        by_episode.setdefault(row.episode_id, []).append(row)

    recalled = pin_matched = 0
    pairs: list[Pair] = []
    missing: list[Missing] = []
    for item in wanted:
        episode_rows = by_episode.get(item.episode_id, [])
        landed = [row for row in episode_rows if row.status in LANDED]
        on_pin = [row for row in landed if all(row.pin.get(key) == value for key, value in item.pin.items())]
        claims = [
            (claim.title, claim.statement) if isinstance(claim, Finding) else (claim.value, claim.value)
            for row in on_pin or landed
            for claim in row.claims
        ]
        pairs.extend(_best_pair(statement, claims) for statement in item.statements)
        if landed:
            recalled += 1
            pin_matched += bool(on_pin)
        elif episode_rows:
            missing.append(
                Missing(
                    episode_id=item.episode_id,
                    status=episode_rows[0].status,
                    reason=episode_rows[0].reason,
                )
            )
        else:
            missing.append(Missing(episode_id=item.episode_id, status=NOT_DISCOVERED))

    known = {item.episode_id for item in wanted}
    matched = sum(1 for pair in pairs if pair.score >= MATCH_AT)
    return CompareReport(
        expected_total=len(wanted),
        recalled=recalled,
        episode_recall=_ratio(recalled, len(wanted)),
        pin_matched=pin_matched,
        pin_match=_ratio(pin_matched, recalled),
        statements_total=len(pairs),
        statements_matched=matched,
        statement_recall=_ratio(matched, len(pairs)),
        pairs=tuple(pairs),
        missing=tuple(missing),
        extra=sum(1 for row in rows if row.status == "admitted" and row.episode_id not in known),
    )


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def render(report: CompareReport) -> str:
    lines = [
        "# Compare report",
        "",
        f"- Episode recall: {report.recalled} of {report.expected_total} ({report.episode_recall:.1%})",
        f"- Pin match: {report.pin_matched} of {report.recalled} recalled ({report.pin_match:.1%})",
        f"- Statement recall: {report.statements_matched} of {report.statements_total}"
        f" ({report.statement_recall:.1%}), matched at token overlap {MATCH_AT}."
        " Word overlap misses paraphrases and can pair unrelated findings. Read the pairs below."
        " A statement is paired with the round on the expected pin when there is one.",
        f"- Extra admitted rows with no expected episode: {report.extra}",
        "",
        "## Missing episodes",
        "",
    ]
    if report.missing:
        for entry in report.missing:
            detail = f"{entry.status}: {entry.reason}" if entry.reason else entry.status
            lines.append(f"- `{entry.episode_id}`: {detail}")
    else:
        lines.append("None.")
    if report.pairs:
        lines += ["", "## Statement pairs", "", "| Expected | Best mined | Score |", "|---|---|---|"]
        lines += [
            f"| {_cell(pair.expected)} | {_cell(pair.mined) or '-'} | {pair.score:.2f} |"
            for pair in report.pairs
        ]
    return "\n".join(lines) + "\n"
