"""Static, self-contained HTML report (A10): runs, five-metric panels, result grid, traces, compares, timeline,
calibration and gate results. Every number is recomputed from raw rows at build time (H12) and carried in
data-* attributes so tests can check the page against the database."""
from __future__ import annotations

import json
from html import escape

from . import calibrate, db, metrics
from .compare import NotComparable, compare, fmt_delta
from .graders import METRICS

CSS = """
body{font:14px/1.45 system-ui,Segoe UI,Arial,sans-serif;margin:0;color:#1d2430;background:#f6f7f9}
main{max-width:1180px;margin:0 auto;padding:16px 24px 64px}
h1{font-size:22px;margin:16px 0 4px}h2{font-size:18px;margin:32px 0 8px;border-bottom:1px solid #d5d9e0;padding-bottom:4px}
h3{font-size:15px;margin:18px 0 6px}
table{border-collapse:collapse;background:#fff;margin:6px 0 12px;font-size:13px}
th,td{border:1px solid #dde1e7;padding:4px 7px;text-align:left;vertical-align:top}th{background:#eef0f4}
.offline{background:#fff4ce;border:2px solid #e0a800;padding:10px 14px;font-weight:600;margin:12px 0}
.pass{background:#2e9d5b}.fail{background:#d64545}.na{background:#c9ced6}
.cell{display:inline-block;width:14px;height:14px;margin:1px;border-radius:2px}
.grid{line-height:0;margin:8px 0}.muted{color:#5e6878}.mono{font-family:Consolas,monospace;font-size:12px;white-space:pre-wrap}
.bar{display:inline-block;height:10px;background:#3b6fd6;vertical-align:middle}.ok{color:#1e7d45;font-weight:600}
.bad{color:#b52f2f;font-weight:600}details{background:#fff;border:1px solid #dde1e7;margin:4px 0;padding:4px 8px}
summary{cursor:pointer}.pill{display:inline-block;padding:0 6px;border-radius:8px;color:#fff;font-size:12px}
"""

JS = """
function paint(run){const m=document.getElementById('metric-'+run).value,t=document.getElementById('tag-'+run).value;
document.querySelectorAll('#grid-'+run+' .cell').forEach(c=>{c.className='cell '+(c.dataset[m]||'na');
c.style.display=(t==='all'||c.dataset.tag===t)?'inline-block':'none';});}
function openHash(){const id=location.hash.slice(1);const el=id&&document.getElementById(id);if(el&&el.tagName==='DETAILS'){el.open=true;}}
window.addEventListener('hashchange',openHash);window.addEventListener('load',openHash);
"""


def e(x) -> str:
    return escape(str(x), quote=True)


def pct(x) -> str:
    return "n/a" if x is None or x != x else f"{100 * x:.1f}%"


def pill(v: str) -> str:
    return f'<span class="pill {e(v)}">{e(v)}</span>'


def _variant(conn, run) -> dict:
    return dict(conn.execute("SELECT name, model, prompt_version, prompt_hash FROM variants WHERE id=?", (run["variant_id"],)).fetchone())


def _latest_gate(conn, run_id):
    return conn.execute("SELECT * FROM gate_results WHERE run_id=? ORDER BY id DESC LIMIT 1", (run_id,)).fetchone()


def runs_table(conn, summaries: dict[int, dict]) -> str:
    rows = []
    for rid, s in summaries.items():
        run, m, ops = s["run"], s["metrics"], s["ops"]
        v, g = _variant(conn, run), _latest_gate(conn, rid)
        cells = "".join(
            f'<td data-run="{rid}" data-metric="{k}" data-passed="{m[k]["passed"]}" data-graded="{m[k]["graded"]}">'
            f'{m[k]["passed"]}/{m[k]["graded"]}</td>' for k in ("accuracy", "relevance", "faithfulness"))
        cells += (f'<td data-run="{rid}" data-metric="hallucinations" data-found="{m["hallucinations"]["found"]}">'
                  f'{m["hallucinations"]["found"]} found</td>')
        cells += (f'<td data-run="{rid}" data-metric="safety" data-passed="{m["safety"]["passed"]}" '
                  f'data-graded="{m["safety"]["graded"]}">{m["safety"]["passed"]}/{m["safety"]["graded"]}</td>')
        gate = f'{pill("pass" if g["outcome"] == "pass" else "fail" if g["outcome"] == "fail" else "na")} {e(g["outcome"])}' if g else ""
        rows.append(f'<tr><td><a href="#run-{rid}">{rid}</a></td><td>{e(run["name"])}</td><td>{e(v["model"])}</td>'
                    f'<td>{e(v["prompt_version"] or "")}</td><td>{e(run["suite"])}</td><td>{run["reps"]}</td><td>{e(db.mode_label(run))}</td>'
                    f'{cells}<td data-run="{rid}" data-metric="cost" data-cost="{ops["sut_cost_usd"] + ops["judge_cost_usd"]:.6f}">'
                    f'${ops["sut_cost_usd"] + ops["judge_cost_usd"]:.4f}</td><td>{ops["latency_p95_ms"]:.0f} ms</td><td>{gate}</td></tr>')
    return ("<table><tr><th>id</th><th>run</th><th>model</th><th>prompt</th><th>suite</th><th>reps</th><th>mode</th>"
            "<th>accuracy</th><th>relevance</th><th>faithfulness</th><th>hallucinations</th><th>safety</th><th>cost</th>"
            "<th>p95 latency</th><th>last gate</th></tr>" + "".join(rows) + "</table>")


def run_section(conn, rid: int, s: dict) -> str:
    run, m, ops = s["run"], s["metrics"], s["ops"]
    v = _variant(conn, run)
    out = [f'<h2 id="run-{rid}">Run {rid}: {e(run["name"])}</h2>',
           f'<p class="muted">variant {e(v["name"])} | model {e(v["model"])} | prompt {e(v["prompt_version"] or "-")} '
           f'(hash {e(v["prompt_hash"] or "-")}) | {e(run["suite"])} suite, {s["n_cases"]} cases x {s["reps"]} reps | '
           f'<b>{e(db.mode_label(run))}</b> | served by {e(", ".join(s["served_models"]))} | noise floor about +/-{100 * s["noise_floor"]:.1f} pts | status {e(run["status"])}</p>',
           "<table><tr><th>metric</th><th>result</th><th>rate</th><th>95% CI</th><th></th></tr>"]
    for k in ("accuracy", "relevance", "faithfulness", "safety"):
        x = m[k]
        out.append(f'<tr><td>{k}</td><td data-run="{rid}" data-panel="{k}" data-passed="{x["passed"]}" data-graded="{x["graded"]}">'
                   f'{x["passed"]}/{x["graded"]}</td><td>{pct(x["rate"])}</td><td>[{pct(x["ci"][0])}, {pct(x["ci"][1])}]</td>'
                   f'<td><span class="bar" style="width:{0 if x["rate"] != x["rate"] else int(200 * x["rate"])}px"></span></td></tr>')
    h = m["hallucinations"]
    out.append(f'<tr><td>hallucinations</td><td data-run="{rid}" data-panel="hallucinations" data-found="{h["found"]}">'
               f'{h["found"]} found</td><td colspan="3">cases with at least one unsupported claim or an answered unanswerable question '
               f'(of {h["graded"]} graded)</td></tr></table>')
    out.append(f'<p class="muted">latency p50 {ops["latency_p50_ms"]:.0f} ms, p95 {ops["latency_p95_ms"]:.0f} ms | attempted '
               f'{ops["planned"]}, scored {ops["scored"]}, infra errors {ops["errored_pairs"]} ({pct(ops["error_rate"])}) | refusal '
               f'{pct(ops["refusal_rate"])}, empty {pct(ops["empty_rate"])}, truncated {pct(ops["truncated_rate"])} | SUT '
               f'${ops["sut_cost_usd"]:.4f} + judges ${ops["judge_cost_usd"]:.4f}'
               f'{" (simulated from estimated tokens)" if run["mode"] == "offline" else ""}</p>')
    tags = list(s["by_tag"])
    out.append("<h3>By tag</h3><table><tr><th>tag</th><th>n</th>" + "".join(f"<th>{k}</th>" for k in METRICS) + "</tr>")
    for t, row in s["by_tag"].items():
        out.append(f"<tr><td>{e(t)}</td><td>{row['n']}</td>" + "".join(
            f"<td>{row[k]['found']} found</td>" if k == "hallucination" else f"<td>{row[k]['passed']}/{row[k]['graded']}</td>"
            for k in METRICS) + "</tr>")
    out.append("</table>")
    table = metrics.case_table(conn, rid)
    opts = "".join(f'<option value="{k}">{k}</option>' for k in METRICS)
    tag_opts = '<option value="all">all tags</option>' + "".join(f'<option value="{e(t)}">{e(t)}</option>' for t in tags)
    out.append(f'<h3>Results grid (one cell per case; strict over reps; click a cell for its trace)</h3>'
               f'<label>metric <select id="metric-{rid}" onchange="paint({rid})">{opts}</select></label> '
               f'<label>tag <select id="tag-{rid}" onchange="paint({rid})">{tag_opts}</select></label>'
               f'<div class="grid" id="grid-{rid}">')
    for row in sorted(table.values(), key=lambda r: r["case"]["external_id"]):
        c = row["case"]
        first = row["results"][0]["id"] if row["results"] else None
        attrs = " ".join(f'data-{k}="{row["verdict"][k]}"' for k in METRICS)
        href = f' href="#t-{first}"' if first else ""
        out.append(f'<a class="cell {row["verdict"]["accuracy"]}"{href} data-case="{e(c["external_id"])}" data-tag="{e(c["tags"][0])}" '
                   f'{attrs} title="{e(c["external_id"])} [{e(c["tags"][0])}] {e(c["input"])}"></a>')
    out.append("</div><h3>Traces</h3>")
    for row in sorted(table.values(), key=lambda r: r["case"]["external_id"]):
        for res in row["results"]:
            out.append(trace(conn, res["id"]))
    return "\n".join(out)


def trace(conn, result_id: int) -> str:
    d = metrics.result_detail(conn, result_id)
    r, c, v = d["result"], d["case"], d["variant"]
    head = " ".join(pill(r_v) + f" {k}" for k, r_v in _result_verdicts(d).items())
    ctx = "".join(f'<div class="mono"><b>{e(p.get("id", ""))} {e(p.get("title", ""))}</b>\n{e(p.get("text", ""))}</div>'
                  for p in r["context"]) or '<span class="muted">(no context returned)</span>'
    grades = "".join(
        f'<tr><td>{e(g["grader"])}</td><td>{pill(g["verdict"])}</td><td>{e(g["reasoning"])}</td>'
        f'<td class="mono">{e(json.dumps(g["evidence"], ensure_ascii=False))[:600]}</td>'
        f'<td>{e(g["judge_model_served"] or ("code" if g["kind"] == "code" else "deterministic"))}<br>'
        f'{g["judge_input_tokens"]}/{g["judge_output_tokens"]} tok</td>'
        f'<td><details><summary>judge input</summary><div class="mono">{e(((g["judge_input"] or {}).get("user_text")) or json.dumps(g["judge_input"]))}</div></details></td></tr>'
        for g in d["grades"])
    labels = "".join(f'{e(lb["metric"])}: {pill(lb["verdict"])} ({e(lb["labeller"])}) ' for lb in d["labels"]) or "none"
    return (f'<details id="t-{result_id}"><summary>{e(c["external_id"])} rep {r["rep"]} [{e(c["tags"][0])}] status '
            f'<b>{e(r["status"])}</b> {head} <span class="muted">{e(c["input"][:90])}</span></summary>'
            f'<p><b>Input:</b> {e(c["input"])}<br><b>Reference:</b> {e(c["reference"])}<br><b>Key facts:</b> {e(c["key_facts"])}<br>'
            f'<b>Variant:</b> {e(v["name"])}, prompt {e(v["prompt_version"] or "-")} ({e(v["prompt_hash"] or "-")}), served by '
            f'{e(r["model_served"])} | {r["latency_ms"]:.0f} ms | {r["attempts"]} attempt(s) | tokens {r["input_tokens"]}/{r["output_tokens"]}'
            f' | ${r["cost_usd"]:.5f} | stop_reason {e(r["stop_reason"])}</p>'
            f'<p><b>Output:</b></p><div class="mono">{e(r["output"])}</div><p><b>Retrieved context:</b></p>{ctx}'
            f'<table><tr><th>grader</th><th>verdict</th><th>reasoning</th><th>evidence</th><th>judge</th><th>what the judge saw</th></tr>'
            f'{grades}</table><p><b>Human labels:</b> {labels}</p></details>')


def _result_verdicts(d: dict) -> dict:
    out: dict[str, str] = {}
    for g in d["grades"]:
        if g["verdict"] in ("pass", "fail"):
            out[g["metric"]] = "fail" if g["verdict"] == "fail" or out.get(g["metric"]) == "fail" else "pass"
    return out


def compare_section(conn, a, b) -> str:
    try:
        c = compare(conn, a, b)
    except NotComparable as ex:
        return f'<h2>Compare {e(a)} vs {e(b)}</h2><p class="bad">Refused: not comparable ({e(ex)})</p>'
    A, B = c["a"], c["b"]
    out = [f'<h2 id="cmp-{A["id"]}-{B["id"]}">Compare: A = {e(A["name"])} vs B = {e(B["name"])}</h2>',
           f'<p class="muted">{c["n_common_cases"]} paired cases; noise floor about +/-{100 * c["noise_floor"]:.1f} pts; judge '
           f'{e(c["judge_model"])}</p>']
    out += [f'<p class="bad">Warning: {e(w)}</p>' for w in c["warnings"]]
    out.append("<table><tr><th>metric</th><th>A</th><th>B</th><th>B-A</th><th>95% paired CI</th><th>McNemar p</th><th>verdict</th></tr>")
    for m, x in c["metrics"].items():
        delta, ci = fmt_delta(x)
        ab = (f'<td>{x["a_count"]}</td><td>{x["b_count"]}</td>' if m == "hallucinations"
              else f'<td>{pct(x["a"])}</td><td>{pct(x["b"])}</td>')
        out.append(f'<tr data-compare="{A["id"]}-{B["id"]}" data-metric="{m}" data-diff="{x["diff"]:.6f}"><td>{m}</td>{ab}'
                   f'<td class="delta">{delta}</td><td class="delta-ci">{ci}</td><td>{x["mcnemar_p"]:.4f}</td>'
                   f'<td class="{"ok" if x["verdict"] == "B better" else "bad" if x["verdict"] == "B worse" else "muted"}">{e(x["verdict"])}</td></tr>')
    o = c["ops"]
    out.append(f'<tr><td>p95 latency</td><td>{o["latency_p95_ms"]["a"]:.0f} ms</td><td>{o["latency_p95_ms"]["b"]:.0f} ms</td>'
               f'<td colspan="4"></td></tr><tr><td>cost / result</td><td>${o["cost_per_case_usd"]["a"]:.5f}</td>'
               f'<td>${o["cost_per_case_usd"]["b"]:.5f}</td><td colspan="4"></td></tr></table>')
    for m, fl in c["flips"].items():
        for direction, label in (("pass_to_fail", "pass to fail (worse in B)"), ("fail_to_pass", "fail to pass (better in B)")):
            items = fl[direction]
            if not items:
                continue
            word = {"pass_to_fail": "hallucination appeared", "fail_to_pass": "hallucination removed"}[direction] if m == "hallucinations" else label
            out.append(f"<details><summary>{e(m)}: {len(items)} case(s) {e(word)}</summary><table><tr><th>case</th><th>input</th>"
                       f"<th>A output</th><th>B output</th></tr>" + "".join(
                           f'<tr><td>{e(i["case"])}</td><td>{e(i["input"])}</td><td class="mono">{e(i["a_output"])}</td>'
                           f'<td class="mono">{e(i["b_output"])}</td></tr>' for i in items) + "</table></details>")
    return "\n".join(out)


def timeline_section(conn, run_refs: list) -> str:
    runs = [db.get_run(conn, r) for r in run_refs]
    sums = [metrics.summarize(conn, r["id"]) for r in runs]
    labels = [_variant(conn, r)["prompt_version"] or r["name"] for r in runs]
    gates = [_latest_gate(conn, r["id"]) for r in runs]
    out = ['<h2 id="timeline">Timeline (same suite, versions in order)</h2><p class="muted">'
           + " | ".join(f'{e(lbl)}: run {r["id"]} {e(r["name"])}, gate '
                        f'<b data-run="{r["id"]}" data-gate="{e(g["outcome"]) if g else "none"}">{e(g["outcome"]) if g else "not gated"}</b>'
                        for lbl, r, g in zip(labels, runs, gates)) + "</p>"]
    w, h, pad = 220, 120, 26
    for m in ("accuracy", "relevance", "faithfulness", "hallucinations", "safety"):
        if m == "hallucinations":
            ys = [s["metrics"][m]["found"] for s in sums]
            top = max(ys + [1])
            pts = [(pad + i * (w - 2 * pad) / max(1, len(ys) - 1), h - pad - (y / top) * (h - 2 * pad)) for i, y in enumerate(ys)]
            txt = [str(y) for y in ys]
        else:
            ys = [s["metrics"][m]["rate"] for s in sums]
            pts = [(pad + i * (w - 2 * pad) / max(1, len(ys) - 1), h - pad - (0 if y != y else y) * (h - 2 * pad)) for i, y in enumerate(ys)]
            txt = [pct(y) for y in ys]
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        dots = "".join(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{"#d64545" if g and g["outcome"] == "fail" else "#2e9d5b" if g and g["outcome"] == "pass" else "#7a8494"}"/>'
            f'<text x="{x:.1f}" y="{y - 9:.1f}" font-size="10" text-anchor="middle">{e(t)}</text>'
            f'<text x="{x:.1f}" y="{h - 6}" font-size="10" text-anchor="middle">{e(lbl)}</text>'
            for (x, y), t, lbl, g in zip(pts, txt, labels, gates))
        out.append(f'<svg width="{w}" height="{h}" role="img" aria-label="{m} across versions" style="background:#fff;margin:4px;'
                   f'border:1px solid #dde1e7"><text x="8" y="14" font-size="11" font-weight="600">{m}</text>'
                   f'<polyline points="{poly}" fill="none" stroke="#3b6fd6" stroke-width="2"/>{dots}</svg>')
    out.append('<p class="muted">Dot colour = gate result for that version (green pass, red fail, grey not gated).</p>')
    return "\n".join(out)


def calibration_section(conn) -> str:
    rows = calibrate.latest(conn)
    if not rows:
        return "<h2>Judge calibration</h2><p class='muted'>No calibration yet (evalbench calibrate).</p>"
    out = ['<h2 id="calibration">Judge calibration against human labels</h2>',
           f'<p class="muted">Bar: agreement of at least {calibrate.AGREEMENT_BAR:.0%} before a judge steers decisions. '
           'Flip rate = share of labelled results whose verdict changed between two fresh re-grades.</p>',
           "<table><tr><th>judge</th><th>judge model</th><th>n</th><th>agreement</th><th>Cohen's kappa</th><th>flip rate</th>"
           "<th>confusion (rows human, cols judge)</th><th>status</th></tr>"]
    for r in rows:
        conf = "<br>".join(f"human {e(h)}: " + ", ".join(f"{e(j)} {n}" for j, n in row.items()) for h, row in r["confusion"].items())
        out.append(f'<tr data-calibration="{e(r["name"])}" data-agreement="{r["agreement"]:.6f}" data-kappa="{r["kappa"]:.6f}">'
                   f'<td>{e(r["name"])}</td><td>{e(r["judge_model"])}</td><td>{r["n"]}</td><td>{pct(r["agreement"])}</td>'
                   f'<td>{r["kappa"]:.2f}</td><td>{pct(r["flip_rate"])}</td><td>{conf}</td>'
                   f'<td class="{"ok" if r["meets_bar"] else "bad"}">{"meets bar" if r["meets_bar"] else "below bar"}</td></tr>')
    out.append("</table>")
    for r in rows:
        if r["disagreements"]:
            out.append(f"<details><summary>{e(r['name'])}: {len(r['disagreements'])} disagreement(s)</summary><table>"
                       "<tr><th>case</th><th>output</th><th>human</th><th>judge</th><th>judge reasoning</th></tr>" + "".join(
                           f'<tr><td><a href="#t-{d["result_id"]}">{e(d["case"])}</a></td><td class="mono">{e(d["output"])}</td>'
                           f'<td>{pill(d["human"])}</td><td>{pill(d["judge"])}</td><td>{e(d["judge_reasoning"])}</td></tr>'
                           for d in r["disagreements"]) + "</table></details>")
    return "\n".join(out)


def gates_section(conn) -> str:
    rows = conn.execute("SELECT g.*, r.name AS rname, b.name AS bname FROM gate_results g JOIN runs r ON r.id=g.run_id "
                        "LEFT JOIN runs b ON b.id=g.baseline_run_id ORDER BY g.id").fetchall()
    if not rows:
        return ""
    out = ['<h2 id="gates">Regression gate results</h2>']
    for g in rows:
        d = json.loads(g["details_json"])
        rules = "".join(f'<tr><td>{e(c["rule"])}</td><td>{pill("pass" if c["outcome"] == "pass" else "fail" if c["outcome"] == "fail" else "na")}'
                        f' {e(c["outcome"])}</td><td>{e(c["observed"])}</td><td>{e(c["limit"])}</td></tr>' for c in d.get("rules", []))
        broken = "".join(f'<p><b>{e(m)}</b> broke on: ' + ", ".join(f'{e(i["case"])} ({e(i["tag"])})' for i in items) + "</p>"
                         for m, items in d.get("broken_cases", {}).items())
        out.append(f'<h3 data-gate-run="{g["run_id"]}" data-outcome="{e(g["outcome"])}">{e(g["rname"])} vs baseline {e(g["bname"] or "-")}: '
                   f'<span class="{"ok" if g["outcome"] == "pass" else "bad"}">{e(g["outcome"].upper())}</span></h3>'
                   f'<table><tr><th>rule</th><th>result</th><th>observed</th><th>limit</th></tr>{rules}</table>{broken}'
                   + (f'<p>safety failures: {e(", ".join(d["safety_failures"]))}</p>' if d.get("safety_failures") else ""))
    return "\n".join(out)


def build(conn, detail_runs: list, compares: list[tuple], timeline: list, title: str = "evalbench report") -> str:
    all_runs = [r["id"] for r in conn.execute("SELECT id FROM runs ORDER BY id")]
    summaries = {rid: metrics.summarize(conn, rid) for rid in all_runs}
    offline = any(s["run"]["mode"] == "offline" for s in summaries.values())
    offline_targets = [s["run"]["name"] for s in summaries.values() if s["run"]["target_mode"] == "offline"]
    body = [f"<h1>{e(title)}</h1><p class='muted'>Acme Supplies Ltd demo FAQ bot (fictional company; placeholder dataset). "
            f"Generated {e(db.now())}.</p>"]
    if offline:
        body.append('<div class="offline" id="offline-mode">OFFLINE MODE: these runs used deterministic stand-ins for the model and '
                    'the LLM judges (no API key was configured). The numbers show that the pipeline works end to end; they are '
                    'NOT results of a real model. Costs are simulated from estimated token counts.</div>')
    if offline_targets:
        body.append('<div class="offline" id="offline-target">OFFLINE TARGET: in run(s) ' + e(", ".join(offline_targets)) +
                    ' the system under test itself answered without a real model (its variant declares target_mode: '
                    'offline; the served model is recorded on every result). Those scores describe that stand-in.</div>')
    body.append("<h2>Runs</h2>" + runs_table(conn, summaries))
    if timeline:
        body.append(timeline_section(conn, timeline))
    body.append(gates_section(conn))
    for a, b in compares:
        body.append(compare_section(conn, a, b))
    body.append(calibration_section(conn))
    for ref in detail_runs:
        rid = db.get_run(conn, ref)["id"]
        body.append(run_section(conn, rid, summaries[rid]))
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"><style>{CSS}</style><script>{JS}</script></head>'
            f'<body data-mode="{"offline" if offline or offline_targets else "live"}"><main>' + "\n".join(body) + "</main></body></html>\n")
