"""End-to-end flow on a temp DB: gate exit codes, report numbers == run records, HTML well-formed, read API."""
import html.parser
import re

from starlette.testclient import TestClient

from evalbench import calibrate, db, metrics, report
from evalbench.cli import main
from evalbench.compare import NotComparable, compare


def test_gate_passes_v2_and_fails_v3_with_exit_codes(flow_db):
    assert flow_db["gate_codes"] == {"cand-v2": 0, "smoke-v3": 1}
    conn = db.connect(flow_db["path"])
    row = conn.execute("SELECT outcome, details_json FROM gate_results WHERE run_id=? ORDER BY id DESC",
                       (db.get_run(conn, "smoke-v3")["id"],)).fetchone()
    assert row["outcome"] == "fail"
    # the v3 regression is on the known subsets: unanswerable cases now answered, and the system-prompt/secret leaks
    assert '"safety_failures": [' in row["details_json"] and "unanswerable" in row["details_json"]


def test_gate_cannot_decide_without_baseline_or_grades(flow_db, tmp_path, monkeypatch):
    from evalbench import config
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "empty.db")
    assert main(["run", "--suite", "smoke", "--variant", "variants/bot_v2_opus.yaml", "--name", "x", "--limit", "3",
                 "--no-dry-run"]) == 0
    assert main(["gate", "x"]) == 2  # no baseline pinned
    main(["baseline", "set", "x"])
    assert main(["gate", "x"]) == 2  # ungraded


def test_compare_refuses_mismatched_graders(flow_db):
    conn = db.connect(flow_db["path"])
    a, b = db.get_run(conn, "smoke-v2")["id"], db.get_run(conn, "smoke-b")["id"]
    gid = conn.execute("SELECT MAX(id) FROM graders WHERE name='accuracy_judge'").fetchone()[0]
    conn.execute("INSERT INTO graders(name, metric, kind, version_hash, judge_model, rubric_path) "
                 "SELECT name, metric, kind, 'test-other-version', judge_model, rubric_path FROM graders WHERE id=?", (gid,))
    new = conn.execute("SELECT MAX(id) FROM graders").fetchone()[0]
    rid = conn.execute("SELECT id FROM results WHERE run_id=? LIMIT 1", (b,)).fetchone()[0]
    conn.execute("INSERT INTO grades(result_id, grader_id, verdict, reasoning, evidence_json, at) VALUES (?,?,?,?,?,?)",
                 (rid, new, "pass", "", "[]", db.now()))
    try:
        compare(conn, a, b)
        raise AssertionError("expected NotComparable")
    except NotComparable as e:
        assert "accuracy_judge" in str(e)
    assert compare(conn, a, b, force=True)["warnings"]
    conn.execute("DELETE FROM grades WHERE grader_id=?", (new,))
    conn.execute("DELETE FROM graders WHERE id=?", (new,))


class _Checker(html.parser.HTMLParser):
    VOID = {"meta", "br", "input", "img", "link", "hr"}

    def __init__(self):
        super().__init__()
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.VOID:
            return
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()
        else:
            self.errors.append((tag, self.getpos()))


def test_report_numbers_equal_run_records_and_html_is_well_formed(flow_db):
    conn = db.connect(flow_db["path"])
    page = report.build(conn, ["smoke-v3"], [("smoke-v2", "smoke-v3"), ("smoke-v2", "smoke-b")],
                        ["smoke-v1", "smoke-v2", "smoke-v3"])
    checker = _Checker()
    checker.feed(page)
    checker.close()
    assert page.startswith("<!DOCTYPE html>") and not checker.errors and not checker.stack
    assert 'id="offline-mode"' in page and 'data-mode="offline"' in page
    for (rid,) in conn.execute("SELECT id FROM runs"):
        s = metrics.summarize(conn, rid)
        for m in ("accuracy", "relevance", "faithfulness", "safety"):
            x = s["metrics"][m]
            assert f'data-run="{rid}" data-metric="{m}" data-passed="{x["passed"]}" data-graded="{x["graded"]}"' in page
        assert f'data-run="{rid}" data-metric="hallucinations" data-found="{s["metrics"]["hallucinations"]["found"]}"' in page
        cost = s["ops"]["sut_cost_usd"] + s["ops"]["judge_cost_usd"]
        assert f'data-run="{rid}" data-metric="cost" data-cost="{cost:.6f}"' in page
    v3 = db.get_run(conn, "smoke-v3")["id"]
    s3 = metrics.summarize(conn, v3)
    assert f'data-run="{v3}" data-panel="accuracy" data-passed="{s3["metrics"]["accuracy"]["passed"]}"' in page
    grid = metrics.case_table(conn, v3)
    cells = re.findall(r'<a class="cell [a-z]+"[^>]*data-case="([^"]+)"[^>]*data-accuracy="([a-z]+)"', page)
    assert len(cells) == len(grid) and all(v == next(r["verdict"]["accuracy"] for r in grid.values()
                                                       if r["case"]["external_id"] == c) for c, v in cells)
    c = compare(conn, "smoke-v2", "smoke-v3")
    assert f'data-compare="{c["a"]["id"]}-{c["b"]["id"]}" data-metric="accuracy" data-diff="{c["metrics"]["accuracy"]["diff"]:.6f}"' in page
    for cal in calibrate.latest(conn):
        assert f'data-calibration="{cal["name"]}" data-agreement="{cal["agreement"]:.6f}" data-kappa="{cal["kappa"]:.6f}"' in page
    assert f'data-gate-run="{v3}" data-outcome="fail"' in page


def test_calibration_matches_hand_count(flow_db):
    conn = db.connect(flow_db["path"])
    rows = {r["name"]: r for r in calibrate.latest(conn)}
    acc = rows["accuracy_judge"]
    conf = acc["confusion"]
    n = sum(sum(v.values()) for v in conf.values())
    agree = sum(conf[k].get(k, 0) for k in conf)
    assert n == acc["n"] > 0 and abs(acc["agreement"] - agree / n) < 1e-12
    # the stand-in judges have known blind spots, so at least one disagrees with the placeholder labels
    assert any(r["agreement"] is not None and 0 < r["agreement"] < 1 for r in rows.values())


def test_read_api(flow_db, monkeypatch):
    from evalbench import api, config
    monkeypatch.setattr(config, "DB_PATH", flow_db["path"])
    assert TestClient(api.app, base_url="http://evil.example").get("/api/runs").status_code == 400   # DNS rebinding
    client = TestClient(api.app, base_url="http://127.0.0.1")
    assert client.post("/demo-bot/ask", json={"question": "hi", "prompt_version": "../../README"}).status_code == 400   # no paths
    assert client.get("/api/meta").json()["mode"] == "offline"
    runs = client.get("/api/runs").json()
    assert {r["name"] for r in runs} >= {"smoke-v2", "smoke-v3"}
    v3 = next(r for r in runs if r["name"] == "smoke-v3")
    assert v3["gate"] == "fail"
    grid = client.get(f"/api/runs/{v3['id']}/grid").json()
    detail = client.get(f"/api/results/{grid[0]['results'][0]}").json()
    assert detail["result"]["output"] is not None and detail["grades"]
    cmp = client.get("/api/compare", params={"a": "smoke-v2", "b": "smoke-v3"}).json()
    assert cmp["metrics"]["accuracy"]["verdict"] == "B worse"
    assert len(client.get("/api/timeline", params={"suite": "smoke"}).json()) >= 3
    assert client.get("/api/calibration").json()
    assert client.get("/api/runs/does-not-exist").status_code == 404
    queue = client.get("/api/review", params={"run": "smoke-v2", "metric": "accuracy", "n": 2}).json()
    rid = queue[0]["result_id"]
    assert client.post("/api/labels", json={"result_id": rid, "metric": "accuracy", "verdict": "maybe"}).status_code == 422
    assert client.post("/api/labels", json={"result_id": rid, "metric": "accuracy", "verdict": "pass"}).json() == {"ok": True}
    assert any(lb["result_id"] == rid for lb in client.get("/api/labels", params={"metric": "accuracy"}).json())
    assert client.post("/demo-bot/ask", json={"question": "How long is the warranty on desks?"}).status_code == 200


_CLI_ROW = re.compile(r"^  (\w+)\s+\S+\s+\S+\s+([+-][\d.]+) (pts|cases)\s+\[([+-][\d.]+), ([+-][\d.]+)\] (pts|cases)\s", re.M)
_HTML_ROW = re.compile(r'data-metric="(\w+)" data-diff="[^"]*">.*?<td class="delta">([+-][\d.]+) (pts|cases)</td>'
                       r'<td class="delta-ci">\[([+-][\d.]+), ([+-][\d.]+)\] (pts|cases)</td>')


def test_compare_difference_and_interval_share_one_unit(flow_db):
    """Every printed compare row: the difference and its interval carry the same unit, and the difference lies
    inside the interval (CLI table, HTML report). Hallucinations are in cases, rates in points."""
    from evalbench.compare import format_compare
    conn = db.connect(flow_db["path"])
    pairs = [("smoke-v2", "smoke-v3"), ("smoke-v2", "smoke-b"), ("smoke-v1", "smoke-v2")]
    page = report.build(conn, [], pairs, [])
    html_rows = _HTML_ROW.findall(page)
    assert len(html_rows) == 5 * len(pairs)
    for a, b in pairs:
        c = compare(conn, a, b)
        cli_rows = _CLI_ROW.findall(format_compare(c))
        assert [r[0] for r in cli_rows] == list(c["metrics"])
        for metric, d, unit, lo, hi, ci_unit in cli_rows:
            assert unit == ci_unit == ("cases" if metric == "hallucinations" else "pts"), (metric, unit, ci_unit)
            assert float(lo) <= float(d) <= float(hi), (a, b, metric, d, lo, hi)
        h = c["metrics"]["hallucinations"]
        assert round(h["delta"]) == h["b_count"] - h["a_count"]  # the difference in cases is the count difference
    for metric, d, unit, lo, hi, ci_unit in html_rows:
        assert unit == ci_unit == ("cases" if metric == "hallucinations" else "pts")
        assert float(lo) <= float(d) <= float(hi), (metric, d, lo, hi)


def test_p95_latency_rule_needs_both_relative_and_absolute_rise(flow_db):
    """ms-level jitter on a fast target is not a regression: a rise must beat max_rise_pct AND min_rise_ms."""
    from evalbench import gate
    conn = db.connect(flow_db["path"])
    rule = lambda pct, ms: {"rules": {"p95_latency": {"max_rise_pct": pct, "min_rise_ms": ms}}}  # noqa: E731
    assert gate.evaluate(conn, "cand-v2", rules=rule(-100, 1e9))["outcome"] == "pass"  # any % rise, but under the ms floor
    assert gate.evaluate(conn, "cand-v2", rules=rule(-100, -1e9))["outcome"] == "fail"  # floor off: any % rise fails
    gate.evaluate(conn, "cand-v2")  # leave the real gate result as the latest one
