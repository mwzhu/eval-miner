"""A stand-in for a model command. Reads the request on stdin, prints a reply.

Modes: good answers correctly. bad always answers with something invalid. flaky answers badly
until it is told what was wrong, which proves `previous_error` reaches the command.
"""

import json
import re
import sys

QUOTE = "retry loop never backs off, so a failing dependency gets hammered"
STATEMENT = "\n".join(
    [
        "Retry loop has no backoff",
        "The retry loop re-sends immediately after every failure.",
        "Trigger: the dependency returns errors for more than a few seconds.",
        "Impact: the dependency is overloaded and the outage grows.",
        "Feasible correction: add exponential backoff with jitter.",
    ]
)

request = json.load(sys.stdin)
mode = sys.argv[1] if len(sys.argv) > 1 else "good"
if mode == "bad" or (mode == "flaky" and not request["previous_error"]):
    print("this is not json")
    sys.exit(0)

prompt = request["prompt"]
if request["purpose"] == "label":
    cites = re.findall(r"^DRAFT (\S+)$", prompt, flags=re.MULTILINE)
    reply = {
        "findings": [
            {
                "cites": cites,
                "title": STATEMENT.splitlines()[0],
                "statement": STATEMENT,
                "severity": "high",
                "category": "correctness",
                "quote": QUOTE,
                "corrected_by": None,
            }
        ],
        "dropped": [],
    }
else:
    ids = re.findall(r"^CLAIM (\S+)$", prompt, flags=re.MULTILINE)
    reply = {"checks": [{"claim": i, "supported": True, "reason": "the thread shows it"} for i in ids]}
print(json.dumps(reply))
