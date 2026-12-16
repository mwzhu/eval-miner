"""A model command for the studio tests. Request JSON on stdin, reply JSON on stdout. No clock or randomness in a reply.

It builds each reply from the plain blocks of the prompt (`=== SLOT 3`, `=== EXAMPLE x-...`, `=== NOTE 2`,
`=== CHECK name`). A note that starts with `fix:`, `lesson:`, `check:` or `more:` gets that kind of part, and any
other note is not acted on. A note can ask for two things, joined by ` ; `:

    fix: <what the answer should say>                    fix: <what it should say> [difficulty=hard]
    lesson: difficulty=easy            lesson: difficulty=easy -> area=north
    check: <name> | <question> | <the answer that breaks the rule>
    more: area=north 4                 more: area=north,difficulty=hard 4                 more: 4

The tagger answers the bad value when an example holds `[breaks <check name>]`. The answer check disagrees when an
example holds `[wrong]`. It says a tag does not fit for `[fits <tag>=<value>]`, and that no value fits for
`[fits no <tag>]`. Examples that hold the same `[fact <name>]` mark test the same fact. In `plain` mode every third
slot holds `[breaks thirds]` and slot 7 holds `[wrong]`.

An instruction of the stream (`studio.instruct` for one example, `studio.route` for the whole set) is read by its
words, parts joined by ` ; `. Anything else is a question: the reply changes nothing and says so.

    rewrite: <answer>          the answer becomes `Said: <answer>`
    append: <words>            the answer gets the words at its end, so the reply shows which text the model saw
    retitle: <title>           only the title changes
    drop                       the example should go. About one example the studio refuses that reply
    every                      route: work through every example. Each example then gets the other parts
    add: 3 about <what>        route: three new examples. The writer gets the instruction and <what>
    [only <word>]              the part is for the examples whose text holds the word. The others are not changed
    [difficulty=hard]          a rewrite gets this tag value
    [remember <sentence>]      the reply's `remember`

A rewrite answers a check `yes` when the example it wrote holds `[yes <check name>]`, and `no` otherwise.

Modes: `stubborn` writes every example with `[breaks thirds]` and a mark for every check of the brief, so it ignores
all lessons. `sloppy` gives a wrong reply on attempt 0. `broken` exits 1. `huge` prints over 1 MB. `--only PURPOSE`
limits the mode to one purpose. `--sleep MS` waits first. `--log FILE` records each call with its start and end.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

PLAN = {
    "name": "Tarn referee rulings",
    "task": "Answer questions about the invented board game Tarn the way a referee would.",
    "input_style": "One question a player would ask.",
    "answer_style": "A short ruling and the facts it must state.",
    "guidance": "",
    "axes": [{"name": "difficulty", "values": ["easy", "medium", "hard"]},
             {"name": "area", "values": ["north", "south", "east", "west"]}],
}


def blocks(prompt: str) -> list[tuple[str, str, str]]:
    """(kind, rest of the head line, body) for each block."""
    found = []
    for part in re.split(r"^=== ", prompt, flags=re.M)[1:]:
        head, _, body = part.partition("\n")
        kind = next((k for k in ("LEFT OUT", "TITLES IN THE SET") if head.startswith(k)), head.split(" ")[0])
        found.append((kind, head[len(kind):].strip(), body))
    return found


def field(body: str, name: str) -> str:
    return next((line[len(name) + 2:] for line in body.splitlines() if line.startswith(name + ": ")), "")


def words(seed: str, n: int = 8) -> list[str]:
    return ["w" + hashlib.sha256(f"{seed}/{i}".encode()).hexdigest()[:7] for i in range(n)]


def write(prompt: str, stubborn: bool) -> dict:
    salt = hashlib.sha256(prompt.encode()).hexdigest()[:6]
    parts = blocks(prompt)
    brief = next((body for kind, _, body in parts if kind == "BRIEF"), "")
    checks = re.findall(r"^Check (.+?): ", brief, flags=re.M)
    passage = next((rest for kind, rest, _ in parts if kind == "PASSAGE"), None)
    examples = []
    for kind, rest, _ in parts:
        if kind != "SLOT":
            continue
        n = int(rest)
        mine = words(f"{salt}/{n}")
        marks = [f"[breaks {name}]" for name in checks] + ["[breaks thirds]"] if stubborn else []
        if not stubborn and n % 3 == 0:
            marks.append("[breaks thirds]")
        if not stubborn and n % 10 == 7:
            marks.append("[wrong]")
        examples.append({
            "slot": n, "title": f"Example {salt}-{n}", "input": " ".join(["Rule on", *mine, *marks]) + "?",
            "answer": f"Ruling {salt}-{n}.", "points": [f"It states {mine[0]}.", f"It states {mine[1]}."],
            "passages": [passage] if passage else [],
        })
    return {"examples": examples}


def rewrite(prompt: str) -> dict:
    parts = blocks(prompt)
    body = next(body for kind, _, body in parts if kind == "EXAMPLE")
    note = next(body for kind, _, body in parts if kind == "NOTE")
    tags = []
    for kind, name, values in parts:
        if kind == "TAG":
            asked = re.search(rf"\[{re.escape(name)}=(.+?)\]", note)
            tags.append({"tag": name, "value": asked[1] if asked else field(body, name) or values.splitlines()[0]})
    return {"title": field(body, "title"), "input": field(body, "question").replace(" [wrong]", ""),
            "answer": "Fixed: " + note.strip().removeprefix("fix:").strip(),
            "points": [line[7:] for line in body.splitlines() if line.startswith("point: ")], "passages": [], "tags": tags}


def verify(prompt: str) -> dict:
    def misfits(body: str) -> list[dict]:
        found = [{"tag": tag, "value": value} for tag, value in re.findall(r"\[fits ([^\]=]+)=([^\]]+)\]", body)]
        found += [{"tag": tag, "value": ""} for tag in re.findall(r"\[fits no ([^\]]+)\]", body)]
        return [{**one, "why": "The mark says so."} for one in found]

    return {"checks": [{"claim": rest, "supported": "[wrong]" not in body,
                        "reason": "It holds the wrong mark." if "[wrong]" in body else "It reads right.",
                        "misfits": misfits(body)}
                       for kind, rest, body in blocks(prompt) if kind == "EXAMPLE"]}


def same(prompt: str) -> dict:
    marked: dict[str, list[str]] = {}
    full = set()
    for kind, rest, body in blocks(prompt):
        if kind == "EXAMPLE":
            full.add(rest)
            shown = [(rest, body)]
        elif kind == "OTHER":
            shown = [tuple(line.split(": ", 1)) for line in body.splitlines()]
        else:
            continue
        for name, text in shown:
            for fact in sorted(set(re.findall(r"\[fact ([^\]]+)\]", text))):
                marked.setdefault(fact, []).append(name)
    return {"groups": [{"fact": f"Both hold the mark {fact}.", "examples": names}
                       for fact, names in marked.items() if len(names) > 1 and full.intersection(names)]}


def tag(prompt: str) -> dict:
    parts = blocks(prompt)
    name, body = next((rest, body) for kind, rest, body in parts if kind == "CHECK")
    bad = field(body, "breaks the rule")
    good = "no" if bad == "yes" else "yes"
    return {"answers": [{"example": rest, "answer": bad if f"[breaks {name}]" in text else good}
                        for kind, rest, text in parts if kind == "EXAMPLE"]}


def _terms(text: str) -> list[dict]:
    return [{"facet": pair.split("=")[0].strip(), "values": [pair.split("=")[1].strip()]} for pair in text.split(",")]


def read(prompt: str, drop_last: bool) -> dict:
    reply: dict[str, list] = {"fixes": [], "lessons": [], "checks": [], "more": [], "skipped": []}
    notes = [(int(rest), body) for kind, rest, body in blocks(prompt) if kind == "NOTE"]
    for n, body in notes[:-1] if drop_last else notes:
        about = field(body, "about").split(",")[0]
        acted = False
        for text in field(body, "text").split(" ; "):
            acted = True
            if text.startswith("fix:") and about.startswith("x-"):
                reply["fixes"].append({"note": n, "example": about})
            elif text.startswith("lesson:"):
                when, _, then = text.removeprefix("lesson:").partition("->")
                tag_name, _, value = then.strip().partition("=")
                reply["lessons"].append({"note": n, "when": _terms(when), "set_tag": tag_name.strip(),
                                         "set_value": value.strip()})
            elif text.startswith("check:"):
                name, question, bad = (part.strip() for part in text.removeprefix("check:").split("|"))
                reply["checks"].append({"note": n, "name": name, "question": question, "bad": bad, "when": []})
            elif text.startswith("more:"):
                *pairs, count = text.removeprefix("more:").split()
                where = [dict(zip(("tag", "value"), pair.split("="))) for pair in " ".join(pairs).split(",") if pair]
                reply["more"].append({"note": n, "where": where, "count": int(count)})
            else:
                acted = False
        if not acted:
            reply["skipped"].append({"note": n, "why": "The note asks for no change to the set."})
    return reply


MARKS = r"\s*\[(?:only|remember) [^\]]*\]|\s*\[[^\]\s=]+=[^\]]+\]"


def _said(prompt: str) -> tuple[str, list[tuple[str, str]], str]:
    """The instruction, its parts as (verb, rest) without the marks, and the sentence to remember."""
    said = next(body for kind, _, body in blocks(prompt) if kind == "INSTRUCTION").strip()
    parts = [part.partition(":") for part in re.sub(MARKS, "", said).split(" ; ")]
    remember = re.search(r"\[remember ([^\]]+)\]", said)
    return said, [(verb.strip(), rest.strip()) for verb, _, rest in parts], remember[1] if remember else ""


def instruct(prompt: str) -> dict:
    said, asked, remember = _said(prompt)
    parts = blocks(prompt)
    body = next(body for kind, _, body in parts if kind == "EXAMPLE")
    reply = {"action": "none", "say": f"Nothing to change: {said[:60]}", "remember": remember, "title": "", "input": "",
             "answer": "", "points": [], "tags": [], "checks": []}
    only = re.search(r"\[only ([^\]]+)\]", said)
    if only and only[1] not in body:
        return reply
    for verb, rest in asked:
        if verb == "drop":
            return {**reply, "action": "drop", "say": "This example should go."}
        if verb not in ("rewrite", "append", "retitle"):
            continue
        title, text = field(body, "title"), field(body, "answer")
        title, text = (rest, text) if verb == "retitle" else (title, f"Said: {rest}" if verb == "rewrite" else f"{text} {rest}")
        tags = []
        for kind, name, values in parts:
            if kind == "TAG":
                asked_for = re.search(rf"\[{re.escape(name)}=(.+?)\]", said)
                tags.append({"tag": name, "value": asked_for[1] if asked_for else field(body, name) or values.splitlines()[0]})
        question = field(body, "question")
        checks = [{"check": name, "answer": "yes" if f"[yes {name}]" in f"{title} {question} {text}" else "no"}
                  for kind, name, _ in parts if kind == "CHECK"]
        return {**reply, "action": "rewrite", "say": f"Done: {verb} {rest}"[:200], "title": title, "input": question,
                "answer": text, "points": [line[7:] for line in body.splitlines() if line.startswith("point: ")],
                "tags": tags, "checks": checks}
    return reply


def route(prompt: str) -> dict:
    said, asked, remember = _said(prompt)
    reply = {"say": "", "remember": remember, "each": False, "add": 0, "about": ""}
    for verb, rest in asked:
        if verb == "every":
            reply["each"] = True
        if verb == "add":
            count, _, about = rest.partition(" about ")
            reply["add"], reply["about"] = int(count), about.strip() or "More of the same."
    told = ["Going through every example."] if reply["each"] else []
    told += [f"Writing {reply['add']} new examples."] if reply["add"] else []
    return {**reply, "say": " ".join(told) or f"Nothing to change: {said[:60]}"}


def answer(request: dict, mode: str) -> dict:
    purpose, prompt = request["purpose"], request["prompt"]
    sloppy = mode == "sloppy" and request.get("attempts") == 0
    if purpose == "studio.read":
        return read(prompt, drop_last=sloppy)
    if sloppy:
        return {}
    if purpose == "studio.plan":
        return PLAN
    if purpose == "studio.write":
        return write(prompt, mode == "stubborn")
    if purpose == "studio.rewrite":
        return rewrite(prompt)
    if purpose == "studio.verify":
        return verify(prompt)
    if purpose == "studio.same":
        return same(prompt)
    if purpose == "workbench.tag":
        return tag(prompt)
    if purpose == "studio.instruct":
        return instruct(prompt)
    if purpose == "studio.route":
        return route(prompt)
    raise SystemExit(f"unknown purpose {purpose}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", default="plain", choices=["plain", "stubborn", "sloppy", "broken", "huge"])
    parser.add_argument("--only")
    parser.add_argument("--sleep", type=int, default=0)
    parser.add_argument("--log")
    args = parser.parse_args()
    request = json.load(sys.stdin)
    mode = args.mode if args.only in (None, request["purpose"]) else "plain"

    def log(event: str) -> None:
        if args.log:
            line = {"event": event, "purpose": request["purpose"], "key": request["key"], "attempts": request["attempts"],
                    "at": time.time(), "pid": os.getpid()}
            if event == "start":
                line["prompt"] = request["prompt"]
            with open(args.log, "a") as out:
                out.write(json.dumps(line) + "\n")

    log("start")
    time.sleep(args.sleep / 1000)
    if mode == "broken":
        print("the model is down", file=sys.stderr)
        log("end")
        return 1
    if mode == "huge":
        sys.stdout.write(json.dumps({"filler": "x" * 1_100_000}))
    else:
        sys.stdout.write(json.dumps(answer(request, mode)))
    log("end")
    return 0


if __name__ == "__main__":
    sys.exit(main())
