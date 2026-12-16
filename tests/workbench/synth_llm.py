"""A deterministic stand-in for a model. It labels synthetic drafts by looking them up in the bank.

Request JSON on stdin, reply JSON on stdout, as the `exec` backend expects.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.workbench.synth_bank import BY_BODY, REBUTTAL  # noqa: E402

def label(prompt: str) -> dict:
    findings, dropped = [], []
    for block in re.split(r"^(?=DRAFT \S+$)", prompt, flags=re.MULTILINE):
        head = re.match(r"DRAFT (\S+)\n", block)
        if not head:
            continue
        draft = head.group(1)
        bodies = [b.strip() for b in re.findall(r"^- .*\n((?:    .*\n?)+)", block, flags=re.MULTILINE)]
        entry = BY_BODY.get(bodies[0]) if bodies else None
        later = re.findall(r"^later revisions that changed this unit:\n- (\S+)", block, flags=re.MULTILINE)
        if entry is None:
            dropped.append({"draft": draft, "reason": "not understood"})
        elif entry.drop:
            dropped.append({"draft": draft, "reason": entry.drop})
        elif any(b.startswith(REBUTTAL) for b in bodies[1:]):
            dropped.append({"draft": draft, "reason": "the author rebutted the concern and the reviewer accepted it"})
        else:
            findings.append(
                {
                    "cites": [draft],
                    "title": entry.title,
                    "statement": "\n".join(
                        [
                            entry.title,
                            entry.body,
                            f"Trigger: {entry.trigger}.",
                            f"Impact: {entry.impact}.",
                            f"Feasible correction: {entry.fix}.",
                        ]
                    ),
                    "severity": entry.severity,
                    "category": entry.category,
                    "quote": entry.quote,
                    "corrected_by": later[0] if later else None,
                }
            )
    return {"findings": findings, "dropped": dropped}


def verify(prompt: str) -> dict:
    checks = []
    for block in re.split(r"^(?=CLAIM \S+$)", prompt, flags=re.MULTILINE):
        head = re.match(r"CLAIM (\S+)\n", block)
        if not head:
            continue
        weak = any(entry.weak and entry.title in block for entry in BY_BODY.values())
        checks.append(
            {
                "claim": head.group(1),
                "supported": not weak,
                "reason": "the thread does not show the stated impact" if weak else "the thread shows it",
            }
        )
    return {"checks": checks}


if __name__ == "__main__":
    request = json.load(sys.stdin)
    print(json.dumps(label(request["prompt"]) if request["purpose"] == "label" else verify(request["prompt"])))
