"""Checks an exported infra-review eval set against the facts a consumer relies on.

Usage: check_infra_review_run.py <run_dir> [--min-cases N]

Fails when a pinned commit does not resolve on GitHub, a target does not link to a review thread
in its own pull request, two cases of one pull request sit in different families, or fewer than
N cases carry targets. Needs the `gh` CLI signed in with read access to the repositories.
"""

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path


def resolves(repo: str, sha: str) -> bool:
    done = subprocess.run(
        ["gh", "api", f"repos/{repo}/git/commits/{sha}", "--jq", ".sha"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0 and done.stdout.strip() == sha


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--min-cases", type=int, default=25)
    args = parser.parse_args()

    out = args.run_dir / "out"
    cases = [json.loads(line) for line in (out / "cases.jsonl").read_text().splitlines() if line.strip()]
    targets = {row["case_id"]: row["targets"] for row in json.loads((out / "labels.json").read_text())["cases"]}
    problems: list[str] = []

    if {case["id"] for case in cases} != set(targets):
        problems.append("cases.jsonl and labels.json name different case ids")

    pins = {
        (case["input"]["repository"]["repo"], case["input"]["repository"][key])
        for case in cases
        for key in ("head_sha", "base_sha")
    }
    unresolved = sorted(sha for repo, sha in pins if not resolves(repo, sha))
    problems += [f"pin does not resolve on GitHub: {sha}" for sha in unresolved]

    all_targets = [target for rows in targets.values() for target in rows]
    unlinked = []
    for case_id, rows in targets.items():
        owner, name, number = case_id.split("--")[:3]
        thread = f"https://github.com/{owner}/{name}/pull/{number}#discussion_r"
        unlinked += [t["id"] for t in rows if not str(t.get("evidence_url", "")).startswith(thread)]
    problems += [f"target has no review thread link in its own pull request: {target_id}" for target_id in unlinked]

    families: dict[str, set[str]] = {}
    for case in cases:
        pull = "--".join(case["id"].split("--")[:3])
        families.setdefault(pull, set()).add(case["metadata"]["family_id"])
    problems += [f"cases of {pull} sit in {len(ids)} families" for pull, ids in families.items() if len(ids) > 1]

    labelled = [case_id for case_id, rows in targets.items() if rows]
    if len(labelled) < args.min_cases:
        problems.append(f"only {len(labelled)} cases carry targets; {args.min_cases} are required")

    ledger = [json.loads(line) for line in (args.run_dir / "ledger.jsonl").read_text().splitlines() if line.strip()]
    backing = Counter(claim["backing"] for row in ledger if row["status"] == "admitted" for claim in row["claims"])

    print(f"cases: {len(cases)} ({len(labelled)} with targets, {len(cases) - len(labelled)} controls)")
    print(f"pull requests: {len(families)}")
    distinct = len({target["id"] for target in all_targets})
    print(f"targets: {len(all_targets)} ({distinct} distinct findings, {len(all_targets) - len(unlinked)} linked to a thread)")
    print(f"target backing: {dict(backing)}")
    print(f"pinned commits: {len(pins)} ({len(pins) - len(unresolved)} resolve on GitHub)")
    for problem in problems:
        print(f"PROBLEM: {problem}")
    print("OK" if not problems else f"{len(problems)} problems")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
