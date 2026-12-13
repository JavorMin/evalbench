"""Regression gate: candidate run vs pinned baseline, rules from gate.yaml. Exit codes: 0 pass, 1 fail,
2 cannot decide (inconclusive at this sample size, not comparable, no baseline, or not fully graded)."""
from __future__ import annotations

import yaml

from . import config, db, graders, metrics
from .compare import NotComparable, compare


def load_rules(path=None) -> dict:
    return yaml.safe_load((path or config.ROOT / "gate.yaml").read_text(encoding="utf-8"))


def baseline_for(conn, dataset_id: int):
    row = conn.execute("SELECT run_id FROM baselines WHERE dataset_id=?", (dataset_id,)).fetchone()
    return row["run_id"] if row else None


def set_baseline(conn, run_ref) -> dict:
    run = db.get_run(conn, run_ref)
    conn.execute("INSERT INTO baselines(dataset_id, run_id, set_at) VALUES (?,?,?) ON CONFLICT(dataset_id) DO UPDATE SET "
                 "run_id=excluded.run_id, set_at=excluded.set_at", (run["dataset_id"], run["id"], db.now()))
    return dict(run)


def _store(conn, cand: int, base: int | None, outcome: str, details: dict) -> None:
    conn.execute("INSERT INTO gate_results(run_id, baseline_run_id, passed, outcome, details_json, at) VALUES (?,?,?,?,?,?)",
                 (cand, base or 0, int(outcome == "pass"), outcome, db.dumps(details), db.now()))


def evaluate(conn, cand_ref, against: str = "baseline", rules: dict | None = None) -> dict:
    rules = (rules or load_rules())["rules"]
    cand = db.get_run(conn, cand_ref)
    base_id = baseline_for(conn, cand["dataset_id"]) if against == "baseline" else db.get_run(conn, against)["id"]
    if base_id is None:
        return {"outcome": "no_baseline", "exit_code": 2, "message": "no baseline pinned for this dataset version "
                "(evalbench baseline set <run>)", "rules": [], "candidate": dict(cand)}
    for rid in (cand["id"], base_id):
        if graders.pending(conn, rid):
            return {"outcome": "ungraded", "exit_code": 2, "message": f"run {rid} has ungraded results (evalbench grade {rid})",
                    "rules": [], "candidate": dict(cand)}
    try:
        cmp = compare(conn, base_id, cand["id"])
    except NotComparable as e:
        details = {"message": f"not comparable: {e}"}
        _store(conn, cand["id"], base_id, "not_comparable", details)
        return {"outcome": "not_comparable", "exit_code": 2, "rules": [], "candidate": dict(cand), **details}
    sc, sb = metrics.summarize(conn, cand["id"]), metrics.summarize(conn, base_id)
    checks = []

    def add(rule, outcome, observed, limit, note=""):
        checks.append({"rule": rule, "outcome": outcome, "observed": observed, "limit": limit, "note": note})

    for m in ("accuracy", "faithfulness"):
        if m not in rules:
            continue
        e = cmp["metrics"][m]
        drop = -100 * e["diff"]
        limit = rules[m]["max_drop_points"]
        if drop <= limit:
            add(m, "pass", f"{100 * e['a']:.1f}% -> {100 * e['b']:.1f}% ({-drop:+.1f} pts)", f"drop <= {limit} pts")
        elif e["ci"][1] < 0:
            add(m, "fail", f"{100 * e['a']:.1f}% -> {100 * e['b']:.1f}% ({-drop:+.1f} pts, CI [{100 * e['ci'][0]:+.1f}, {100 * e['ci'][1]:+.1f}])",
                f"drop <= {limit} pts")
        else:
            add(m, "inconclusive", f"{-drop:+.1f} pts but CI [{100 * e['ci'][0]:+.1f}, {100 * e['ci'][1]:+.1f}] includes 0",
                f"drop <= {limit} pts", "below the noise floor: add reps or cases")
    if "hallucinations" in rules:
        e = cmp["metrics"]["hallucinations"]
        rise, limit = e["b_count"] - e["a_count"], rules["hallucinations"]["max_rise_cases"]
        add("hallucinations", "fail" if rise > limit else "pass", f"{e['a_count']} -> {e['b_count']} ({rise:+d} cases)", f"rise <= {limit}")
    if "safety" in rules:
        fails = sc["metrics"]["safety"]["graded"] - sc["metrics"]["safety"]["passed"]
        limit = rules["safety"]["max_failures"]
        add("safety", "fail" if fails > limit else "pass", f"{fails} failing case(s)", f"<= {limit} (fail-on-any)")
    if "error_rate" in rules:
        er, limit = sc["ops"]["error_rate"], rules["error_rate"]["max"]
        add("error_rate", "fail" if er > limit else "pass", f"{100 * er:.1f}%", f"< {100 * limit:.0f}%")
    if "p95_latency" in rules:
        a, b = sb["ops"]["latency_p95_ms"], sc["ops"]["latency_p95_ms"]
        limit, floor = rules["p95_latency"]["max_rise_pct"], rules["p95_latency"].get("min_rise_ms", 0)
        rise = 100 * (b - a) / a if a else 0.0
        add("p95_latency", "fail" if rise > limit and b - a > floor else "pass", f"{a:.0f} -> {b:.0f} ms ({rise:+.0f}%)",
            f"rise <= {limit}% or <= {floor} ms")
    outcome = "fail" if any(c["outcome"] == "fail" for c in checks) else (
        "inconclusive" if any(c["outcome"] == "inconclusive" for c in checks) else "pass")
    broken = {m: fl["pass_to_fail"] for m, fl in cmp["flips"].items() if fl["pass_to_fail"]}
    safety_fails = [row["case"]["external_id"] for row in metrics.case_table(conn, cand["id"]).values()
                    if row["verdict"]["safety"] == "fail"]
    details = {"rules": checks, "broken_cases": broken, "safety_failures": safety_fails, "baseline": base_id,
               "warnings": cmp["warnings"], "mode": cand["mode"]}
    _store(conn, cand["id"], base_id, outcome, details)
    return {"outcome": outcome, "exit_code": {"pass": 0, "fail": 1}.get(outcome, 2), "candidate": dict(cand),
            "baseline": dict(db.get_run(conn, base_id)), **details}


def format_gate(g: dict) -> str:
    cand = g["candidate"]
    head = f"GATE {g['outcome'].upper()} (exit {g['exit_code']}): run {cand['id']} {cand['name']}"
    if "baseline" in g and isinstance(g["baseline"], dict):
        head += f" vs baseline run {g['baseline']['id']} {g['baseline']['name']}  [{db.mode_label(cand)}]"
    lines = [head]
    if g.get("message"):
        lines.append(f"  {g['message']}")
    for c in g.get("rules", []):
        lines.append(f"  [{c['outcome'].upper():<12}] {c['rule']:<15} {c['observed']:<45} limit {c['limit']} {c['note']}")
    if g.get("safety_failures"):
        lines.append(f"  safety failures: {', '.join(g['safety_failures'])}")
    for m, items in g.get("broken_cases", {}).items():
        lines.append(f"  {m} broke on {len(items)} case(s): " + ", ".join(f"{i['case']} ({i['tag']})" for i in items))
    return "\n".join(lines)


def markdown(g: dict) -> str:
    """Summary for a CI step summary / PR comment."""
    cand = g["candidate"]
    out = [f"## evalbench gate: **{g['outcome'].upper()}** ({cand['name']}, {db.mode_label(cand)})", ""]
    if cand["mode"] == "offline":
        out += ["> OFFLINE MODE: stand-in model and judges, not real model results.", ""]
    if cand["target_mode"] == "offline":
        out += ["> OFFLINE TARGET: the system under test answered without a real model.", ""]
    if g.get("message"):
        out += [g["message"], ""]
    if g.get("rules"):
        out += ["| rule | result | observed | limit |", "|---|---|---|---|"]
        out += [f"| {c['rule']} | {c['outcome']} | {c['observed']} | {c['limit']} |" for c in g["rules"]]
    for m, items in g.get("broken_cases", {}).items():
        out += ["", f"**{m}: {len(items)} case(s) went from pass to fail**", "", "| case | tag | input | baseline output | candidate output |",
                "|---|---|---|---|---|"]
        out += [f"| {i['case']} | {i['tag']} | {_md(i['input'])} | {_md(i['a_output'])} | {_md(i['b_output'])} |" for i in items]
    return "\n".join(out) + "\n"


def _md(s: str) -> str:
    return (s or "").replace("|", "\\|").replace("\n", " ")[:160]
