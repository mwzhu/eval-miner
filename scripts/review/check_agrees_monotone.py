"""Exhaustive check on the synthetic pool: against the plain reading of a judgement (no corrections at all), the
engine's reading differs only by turning an exception into "says nothing". A confirm is never lost or gained."""
import sys, pathlib, tempfile
sys.path.insert(0, ".")
from collections import Counter
from itertools import product
from evalminer.workbench import core
from evalminer.workbench.model import Judgement, Rule, Term
from evalminer.workbench.pool import build_pool
from tests.workbench.synth import build_findings_run

tmp = pathlib.Path(tempfile.mkdtemp())
pool = build_pool(build_findings_run(tmp / "run"), tmp / "cache")

def plain(item, j, rule):
    if j.decision == "out":
        return True if rule.effect == "out" else None
    if rule.effect == "out":
        return False
    return all(j.edits.get(k, item.facets.get(k)) == v for k, v in rule.edits.items())

seen = Counter()
for kind in ("claim", "case"):
    editable = {f.name: f.values for f in pool.facets[kind] if f.editable}
    whens = [(Term(facet=f.name, values=(v,)),) for f in pool.facets[kind] for v in f.values]
    whens += [a + b for a, b in product(whens, whens) if a[0].facet < b[0].facet][:400]
    effects = [{}] + [{name: v} for name, values in editable.items() for v in values]
    rules = [Rule(id="r", kind=kind, effect="edit" if e else "out", edits=e, when=w) for w in whens for e in effects]
    choices = [[(name, None)] + [(name, v) for v in values] for name, values in editable.items()]
    edit_sets = [{n: v for n, v in combo if v is not None} for combo in product(*choices)] if choices else [{}]
    for item in (i for i in pool.items.values() if i.kind == kind):
        judgements = [Judgement(item=item.key, decision="out")] + [Judgement(item=item.key, decision="in", edits=e) for e in edit_sets]
        for rule in rules:
            if not core._applies(item, rule):
                continue
            for j in judgements:
                old, new = plain(item, j, rule), core._agrees(pool, item, j, rule)
                seen[old, new] += 1
print({f"{old} -> {new}": n for (old, new), n in sorted(seen.items(), key=str)})
bad = {k: n for k, n in seen.items() if k[0] != k[1] and k != (False, None)}
print("readings that break replay:", bad)
sys.exit(1 if bad else 0)
