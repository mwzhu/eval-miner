"""Passing over a card: the reviewer asks for the next five without judging the ones on screen."""

import json
import threading
import urllib.request
from urllib.parse import quote

from evalminer.workbench import core, server
from evalminer.workbench.model import Change, Judgement, Term
from evalminer.workbench.session import open_workbench


def test_passed_cards_are_not_served_until_nothing_else_is_left(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        first = [c.key for c in wb.batch(5).cards]
        second = [c.key for c in wb.batch(5, passed=first).cards]
        assert len(first) == 5 and len(second) == 5 and not set(first) & set(second)
        assert [c.key for c in wb.batch(5).cards] == first
        seen, served = list(first), second
        for _ in range(20):
            seen += served
            served = [c.key for c in wb.batch(5, passed=seen).cards]
            if set(served) & set(seen):
                break
        assert served == first
        assert len(set(seen)) == len(seen) >= 19
    finally:
        wb.close()


def test_a_contested_rule_is_served_even_when_passed(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    try:
        claim = wb.browse(kind="claim", decision="in").rows[0]
        rule = core._rule("claim", [Term(facet="severity", values=(claim.facets["severity"],))], {}, "")
        wb.commit(Change(id="rule", base=0, add_rules=[rule]))
        wb.commit(Change(id="keep", base=1, judgements=[Judgement(item=claim.key, decision="in")]))
        assert wb.state().health.contested == 1
        cards = wb.batch(5, passed=[claim.card]).cards
        assert cards[0].key == claim.card and cards[0].lane == "audit"
    finally:
        wb.close()


def test_the_server_reads_skip_keys(findings_run, run_cache):
    wb = open_workbench(findings_run, "Dana", run_cache)
    httpd = server.make_server(wb, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{httpd.server_port}/api/batch?k=5"
        first = [c["key"] for c in json.load(urllib.request.urlopen(base, timeout=3))["cards"]]
        query = "".join(f"&skip={quote(key, safe='')}" for key in first)
        second = [c["key"] for c in json.load(urllib.request.urlopen(base + query, timeout=3))["cards"]]
        assert len(second) == 5 and not set(first) & set(second)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)
        wb.close()
