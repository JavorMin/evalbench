"""Paired comparison of two runs (A = reference side, B = new side). Same dataset version and same grader
versions are required (H13); otherwise the comparison is refused unless forced, and then flagged loudly."""
from __future__ import annotations

import json

from . import config, db, metrics, stats
from .graders import METRICS


class NotComparable(Exception):
    pass


def comparability(conn, a: int, b: int) -> list[str]:
    ra, rb = db.get_run(conn, a), db.get_run(conn, b)
    problems = []
    if ra["dataset_id"] != rb["dataset_id"]:
        problems.append("different dataset versions")
    if ra["mode"] != rb["mode"]:
        problems.append(f"different modes ({ra['mode']} vs {rb['mode']}): stand-in and real numbers never mix")
    if (ra["target_mode"] == "offline") != (rb["target_mode"] == "offline"):
        problems.append("one target ran offline and the other did not: stand-in and real numbers never mix")
    ga, gb = metrics.grader_version_hashes(conn, a), metrics.grader_version_hashes(conn, b)
    if not ga or not gb:
        problems.append("a run has no grades yet (run `evalbench grade` first)")
    for name in sorted(set(ga) | set(gb)):
        if ga.get(name) != gb.get(name):
            problems.append(f"grader {name} differs ({ga.get(name)} vs {gb.get(name)}): re-grade both runs with the same rubric/judge")
    return problems


def _verdict_text(metric: str, diff: float, ci: tuple, lower_is_better: bool = False) -> str:
    if ci[0] != ci[0]:
        return "no data"
    if ci[0] > 0 or ci[1] < 0:
        better = (diff < 0) if lower_is_better else (diff > 0)
        return "B better" if better else "B worse"
    return "no detectable difference at this sample size"


def _first_result(row: dict) -> int | None:
    return row["results"][0]["id"] if row["results"] else None


def compare(conn, a_ref, b_ref, force: bool = False) -> dict:
    a, b = db.get_run(conn, a_ref)["id"], db.get_run(conn, b_ref)["id"]
    problems = comparability(conn, a, b)
    if problems and not force:
        raise NotComparable("; ".join(problems))
    ta, tb = metrics.case_table(conn, a), metrics.case_table(conn, b)
    common = sorted(set(ta) & set(tb), key=lambda cid: ta[cid]["case"]["external_id"])
    sa, sb = metrics.summarize(conn, a), metrics.summarize(conn, b)
    out = {"a": sa["run"], "b": sb["run"], "warnings": problems, "n_common_cases": len(common), "metrics": {}, "flips": {}}
    for m in METRICS:
        both = [cid for cid in common if ta[cid]["verdict"][m] != "na" and tb[cid]["verdict"][m] != "na"]
        bad = "fail"
        if m == "hallucination":
            va = [1.0 if ta[c]["verdict"][m] == bad else 0.0 for c in both]  # 1 = hallucination found
            vb = [1.0 if tb[c]["verdict"][m] == bad else 0.0 for c in both]
        else:
            va = [1.0 if ta[c]["verdict"][m] == "pass" else 0.0 for c in both]
            vb = [1.0 if tb[c]["verdict"][m] == "pass" else 0.0 for c in both]
        pb = stats.paired_bootstrap(va, vb)
        went_bad = [c for c in both if ta[c]["verdict"][m] == "pass" and tb[c]["verdict"][m] == "fail"]
        went_good = [c for c in both if ta[c]["verdict"][m] == "fail" and tb[c]["verdict"][m] == "pass"]
        key = "hallucinations" if m == "hallucination" else m
        entry = {"n": len(both), "a": sum(va) / len(va) if va else float("nan"), "b": sum(vb) / len(vb) if vb else float("nan"),
                 "diff": pb["diff"], "ci": list(pb["ci"]), "mcnemar_p": stats.mcnemar_exact(len(went_bad), len(went_good)),
                 "verdict": _verdict_text(m, pb["diff"], pb["ci"], lower_is_better=m == "hallucination")}
        # display difference and its interval in ONE unit: points for rates, cases for the hallucination count
        scale, entry["unit"] = (len(both), "cases") if m == "hallucination" else (100.0, "pts")
        entry["delta"], entry["delta_ci"] = scale * pb["diff"], [scale * x for x in pb["ci"]]
        if m == "hallucination":
            entry.update({"a_count": int(sum(va)), "b_count": int(sum(vb))})
        out["metrics"][key] = entry

        def flip(cid):
            ra, rb = _first_result(ta[cid]), _first_result(tb[cid])
            outs = {r["id"]: r["output"] for r in conn.execute("SELECT id, output FROM results WHERE id IN (?,?)", (ra, rb))}
            return {"case": ta[cid]["case"]["external_id"], "tag": ta[cid]["case"]["tags"][0], "input": ta[cid]["case"]["input"],
                    "a_result": ra, "b_result": rb, "a_output": outs.get(ra, ""), "b_output": outs.get(rb, "")}
        # for hallucinations "pass -> fail" means a hallucination appeared in B
        out["flips"][key] = {"pass_to_fail": [flip(c) for c in went_bad], "fail_to_pass": [flip(c) for c in went_good]}
    oa, ob = sa["ops"], sb["ops"]
    out["ops"] = {k: {"a": oa[k], "b": ob[k]} for k in ("latency_p50_ms", "latency_p95_ms", "cost_per_case_usd", "sut_cost_usd",
                                                         "judge_cost_usd", "error_rate", "refusal_rate")}
    out["noise_floor"] = stats.noise_floor(len(common), min(sa["reps"], sb["reps"]))
    va_ = conn.execute("SELECT model FROM variants WHERE id=?", (sa["run"]["variant_id"],)).fetchone()[0]
    vb_ = conn.execute("SELECT model FROM variants WHERE id=?", (sb["run"]["variant_id"],)).fetchone()[0]
    out["judge_model"] = config.JUDGE_MODEL
    if config.JUDGE_MODEL in (va_, vb_):
        out["warnings"].append(f"judge model {config.JUDGE_MODEL} is also a model under comparison (self-preference risk, J6); "
                               "check close calls with a judge from another tier")
    return out


def fmt_delta(e: dict) -> tuple[str, str]:
    """('+23 cases', '[+13, +34] cases') or ('-15.7 pts', '[-20.5, -11.2] pts'): same unit, same precision."""
    f = ("{:+.0f}" if e["unit"] == "cases" else "{:+.1f}").format
    lo, hi = e["delta_ci"]
    return f"{f(e['delta'] + 0.0)} {e['unit']}", f"[{f(lo + 0.0)}, {f(hi + 0.0)}] {e['unit']}"  # + 0.0: no "-0"


def format_compare(c: dict, max_flips: int = 10) -> str:
    a, b = c["a"], c["b"]
    lines = [f"A = run {a['id']} {a['name']} [{db.mode_label(a)}]   B = run {b['id']} {b['name']} [{db.mode_label(b)}]   "
             f"{c['n_common_cases']} paired cases, noise floor ~ +/-{100 * c['noise_floor']:.1f} pts"]
    for w in c["warnings"]:
        lines.append(f"  WARNING: {w}")
    lines.append(f"  {'metric':<15}{'A':>8}{'B':>8}  {'B-A':<12}{'95% paired CI':<22}McNemar p   verdict")
    for m, e in c["metrics"].items():
        delta, ci = fmt_delta(e)
        a_, b_ = (f"{e['a_count']}", f"{e['b_count']}") if m == "hallucinations" else (f"{100 * e['a']:.1f}%", f"{100 * e['b']:.1f}%")
        lines.append(f"  {m:<15}{a_:>8}{b_:>8}  {delta:<12}{ci:<22}{e['mcnemar_p']:<10.4f}  {e['verdict']}")
    o = c["ops"]
    lines.append(f"  latency p95 {o['latency_p95_ms']['a']:.0f} -> {o['latency_p95_ms']['b']:.0f} ms | cost/result "
                 f"${o['cost_per_case_usd']['a']:.5f} -> ${o['cost_per_case_usd']['b']:.5f} | error rate "
                 f"{100 * o['error_rate']['a']:.1f}% -> {100 * o['error_rate']['b']:.1f}%")
    for m, fl in c["flips"].items():
        for direction, label in (("pass_to_fail", "got worse"), ("fail_to_pass", "got better")):
            items = fl[direction]
            if items:
                lines.append(f"  {m}: {len(items)} case(s) {label}: " + ", ".join(f"{f['case']}" for f in items[:max_flips])
                             + (" ..." if len(items) > max_flips else ""))
    return "\n".join(lines)


def to_json(c: dict) -> str:
    return json.dumps(c, indent=2, default=str)
