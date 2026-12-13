"""Headline numbers, recomputed from raw result and grade rows every time (H12). Nothing here is stored.

Per result and metric: fail if any of the metric's graders failed, pass if one passed, else na (not graded).
Per case: strict over reps - pass only if every graded rep passed (a pass that needs a lucky rep is a fail).
HALLUCINATIONS is a count of cases where at least one rep had a hallucination (grader verdict 'fail').
"""
from __future__ import annotations

import json

from . import db, stats
from .graders import METRICS


def _grader_versions(conn, run_id: int) -> dict[str, int]:
    """For each grader name, the newest grader version that graded this run."""
    rows = conn.execute("SELECT gr.name, MAX(gr.id) AS gid FROM grades g JOIN results r ON r.id=g.result_id "
                        "JOIN graders gr ON gr.id=g.grader_id WHERE r.run_id=? GROUP BY gr.name", (run_id,)).fetchall()
    return {r["name"]: r["gid"] for r in rows}


def grader_version_hashes(conn, run_id: int) -> dict[str, str]:
    ids = _grader_versions(conn, run_id)
    if not ids:
        return {}
    q = ",".join("?" * len(ids))
    return {r["name"]: r["version_hash"] for r in conn.execute(f"SELECT name, version_hash FROM graders WHERE id IN ({q})",
                                                                 list(ids.values()))}


def case_table(conn, run_id: int) -> dict[int, dict]:
    """case_id -> {case, results: [...], verdict: {metric: pass|fail|na}, faith_score}"""
    run = db.get_run(conn, run_id)
    from .suite import cases_for
    cases = {c["id"]: c for c in cases_for(conn, run["dataset_id"], run["suite"])}
    gids = _grader_versions(conn, run_id)
    q = ",".join("?" * len(gids)) or "NULL"
    grades = conn.execute(f"SELECT g.*, gr.name, gr.metric FROM grades g JOIN graders gr ON gr.id=g.grader_id "
                          f"JOIN results r ON r.id=g.result_id WHERE r.run_id=? AND g.grader_id IN ({q})",
                          [run_id, *gids.values()]).fetchall()
    by_result: dict[int, list] = {}
    for g in grades:
        by_result.setdefault(g["result_id"], []).append(g)
    table = {cid: {"case": c, "results": [], "verdict": {}, "faith_scores": []} for cid, c in cases.items()}
    for r in conn.execute("SELECT * FROM results WHERE run_id=? ORDER BY case_id, rep", (run_id,)):
        if r["case_id"] not in table:
            continue
        rv = {}
        for m in METRICS:
            vs = [g["verdict"] for g in by_result.get(r["id"], []) if g["metric"] == m and g["verdict"] in ("pass", "fail")]
            rv[m] = "fail" if "fail" in vs else ("pass" if vs else "na")
            if m == "faithfulness":
                table[r["case_id"]]["faith_scores"] += [g["score"] for g in by_result.get(r["id"], [])
                                                        if g["metric"] == m and g["verdict"] in ("pass", "fail") and g["score"] is not None]
        table[r["case_id"]]["results"].append({"id": r["id"], "rep": r["rep"], "status": r["status"], "verdict": rv})
    for row in table.values():
        for m in METRICS:
            vs = [res["verdict"][m] for res in row["results"] if res["verdict"][m] != "na"]
            row["verdict"][m] = "na" if not vs else ("fail" if "fail" in vs else "pass")
    return table


def summarize(conn, run_id: int) -> dict:
    run = db.get_run(conn, run_id)
    table = case_table(conn, run_id)
    n_cases, reps = len(table), run["reps"]
    out = {"run": dict(run), "n_cases": n_cases, "reps": reps, "noise_floor": stats.noise_floor(n_cases, reps),
           "metrics": {}, "by_tag": {}, "grader_versions": grader_version_hashes(conn, run_id)}
    for m in METRICS:
        graded = [row for row in table.values() if row["verdict"][m] != "na"]
        if m == "hallucination":
            found = sum(row["verdict"][m] == "fail" for row in graded)
            out["metrics"]["hallucinations"] = {"found": found, "graded": len(graded)}
            continue
        vals = [1.0 if row["verdict"][m] == "pass" else 0.0 for row in graded]
        lo, hi = stats.bootstrap_ci(vals) if vals else (float("nan"), float("nan"))
        entry = {"passed": int(sum(vals)), "graded": len(vals), "rate": (sum(vals) / len(vals)) if vals else float("nan"),
                 "ci": [lo, hi]}
        if m == "faithfulness":
            scores = [s for row in table.values() for s in row["faith_scores"]]
            entry["mean_score"] = sum(scores) / len(scores) if scores else float("nan")
        out["metrics"][m] = entry
    tags = sorted({row["case"]["tags"][0] for row in table.values()})
    for t in tags:
        rows = [row for row in table.values() if row["case"]["tags"][0] == t]
        out["by_tag"][t] = {"n": len(rows), **{m: _rate(rows, m) for m in METRICS}}
    out["ops"] = operational(conn, run_id, n_cases * reps)
    out["served_models"] = [r[0] for r in conn.execute(
        "SELECT DISTINCT model_served FROM results WHERE run_id=? AND model_served IS NOT NULL ORDER BY 1", (run_id,))]
    return out


def _rate(rows, m):
    graded = [r for r in rows if r["verdict"][m] != "na"]
    if m == "hallucination":
        return {"found": sum(r["verdict"][m] == "fail" for r in graded), "graded": len(graded)}
    return {"passed": sum(r["verdict"][m] == "pass" for r in graded), "graded": len(graded)}


def operational(conn, run_id: int, planned_pairs: int) -> dict:
    res = conn.execute("SELECT status, latency_ms, input_tokens, output_tokens, cache_read_tokens, cost_usd, attempts "
                       "FROM results WHERE run_id=?", (run_id,)).fetchall()
    err_pairs = conn.execute("SELECT COUNT(*) FROM (SELECT DISTINCT e.case_id, e.rep FROM errors e WHERE e.run_id=? AND e.grader IS NULL "
                             "AND NOT EXISTS (SELECT 1 FROM results r WHERE r.run_id=e.run_id AND r.case_id=e.case_id AND r.rep=e.rep))",
                             (run_id,)).fetchone()[0]
    err_classes = {r[0]: r[1] for r in conn.execute("SELECT class, COUNT(*) FROM errors WHERE run_id=? GROUP BY class", (run_id,))}
    judge = conn.execute("SELECT COALESCE(SUM(g.judge_cost_usd),0), COALESCE(SUM(g.judge_input_tokens),0), "
                         "COALESCE(SUM(g.judge_output_tokens),0), COUNT(g.id) FROM grades g JOIN results r ON r.id=g.result_id "
                         "WHERE r.run_id=?", (run_id,)).fetchone()
    n = len(res)
    status = {s: sum(r["status"] == s for r in res) for s in ("ok", "empty", "truncated", "refusal")}
    lat = [r["latency_ms"] for r in res]
    return {"planned": planned_pairs, "scored": n, "errored_pairs": err_pairs, "missing": planned_pairs - n - err_pairs,
            "error_rate": err_pairs / planned_pairs if planned_pairs else 0.0, "error_classes": err_classes,
            "status": status, **{f"{s}_rate": (status[s] / n if n else 0.0) for s in ("empty", "truncated", "refusal")},
            "latency_p50_ms": stats.percentile(lat, 50), "latency_p95_ms": stats.percentile(lat, 95),
            "retried_results": sum(r["attempts"] > 1 for r in res),
            "sut_input_tokens": sum(r["input_tokens"] for r in res), "sut_output_tokens": sum(r["output_tokens"] for r in res),
            "sut_cost_usd": sum(r["cost_usd"] for r in res), "judge_cost_usd": judge[0], "judge_input_tokens": judge[1],
            "judge_output_tokens": judge[2], "grades": judge[3],
            "cost_per_case_usd": (sum(r["cost_usd"] for r in res) + judge[0]) / n if n else 0.0}


def result_detail(conn, result_id: int) -> dict:
    """Everything the trace viewer shows for one (case, rep) (A8, H8)."""
    r = conn.execute("SELECT * FROM results WHERE id=?", (result_id,)).fetchone()
    if r is None:
        raise KeyError(result_id)
    c = db.case_row(conn.execute("SELECT * FROM cases WHERE id=?", (r["case_id"],)).fetchone())
    c["gold_refs"] = c["gold_refs"]["refs"]
    run = db.get_run(conn, r["run_id"])
    v = conn.execute("SELECT name, model, prompt_version, prompt_hash FROM variants WHERE id=?", (run["variant_id"],)).fetchone()
    grades = [dict(g) | {"evidence": json.loads(g["evidence_json"]), "judge_input": json.loads(g["judge_input_json"] or "null")}
              for g in conn.execute("SELECT g.*, gr.name AS grader, gr.metric, gr.kind, gr.version_hash, gr.judge_model "
                                    "FROM grades g JOIN graders gr ON gr.id=g.grader_id WHERE g.result_id=? ORDER BY gr.metric, gr.name",
                                    (result_id,))]
    labels = [dict(lb) for lb in conn.execute("SELECT metric, verdict, labeller, note FROM labels WHERE result_id=?", (result_id,))]
    return {"result": dict(r) | {"trace": json.loads(r["trace_json"]), "context": json.loads(r["context_json"])},
            "case": c, "run": {"id": run["id"], "name": run["name"], "mode": run["mode"]}, "variant": dict(v),
            "grades": grades, "labels": labels}
