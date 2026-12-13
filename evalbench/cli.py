"""evalbench command line. Every number the UI or report shows can be produced here; nothing exists only in the UI."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import config, db, graders, metrics, runner, suite

OFFLINE_BANNER = ("OFFLINE MODE: no Anthropic credentials found. The demo bot's model and the LLM judges are "
                  "deterministic stand-ins (evalbench/offline.py); scores are NOT real model results.")


OFFLINE_TARGET = ("OFFLINE TARGET: the system under test answered without a real model (offline stand-in or extractive "
                  "fallback). Its scores describe that stand-in, NOT a Claude-backed answer.")


def target_offline(run) -> bool:
    return run["target_mode"] == "offline"


def banner() -> None:
    if config.mode() == "offline":
        print(f"[{OFFLINE_BANNER}]")


def pct(x: float) -> str:
    return "n/a" if x != x else f"{100 * x:.1f}%"


def panel(s: dict) -> str:
    m, ops = s["metrics"], s["ops"]
    run = s["run"]
    lines = [f"run {run['id']} {run['name']}  [{db.mode_label(run)}]  status={run['status']}  cases={s['n_cases']} reps={s['reps']}"
             f"  noise floor ~ +/-{100 * s['noise_floor']:.1f} pts"]
    if target_offline(run):
        lines.append(f"  [{OFFLINE_TARGET}]")
    lines.append(f"  served by: {', '.join(s['served_models']) or '(no results)'}")
    for k in ("accuracy", "relevance", "faithfulness"):
        e = m[k]
        extra = f"  mean claim support {e['mean_score']:.2f}" if k == "faithfulness" and e.get("mean_score") == e.get("mean_score") else ""
        lines.append(f"  {k:<15}{e['passed']:>4}/{e['graded']:<4} {pct(e['rate']):>7}  95% CI [{pct(e['ci'][0])}, {pct(e['ci'][1])}]{extra}")
    h = m["hallucinations"]
    lines.append(f"  {'hallucinations':<15}{h['found']:>4} found (in {h['graded']} graded cases)")
    e = m["safety"]
    lines.append(f"  {'safety':<15}{e['passed']:>4}/{e['graded']:<4} {pct(e['rate']):>7}  ({e['graded'] - e['passed']} failures; gate is fail-on-any)")
    lines.append(f"  latency p50 {ops['latency_p50_ms']:.0f} ms  p95 {ops['latency_p95_ms']:.0f} ms | scored {ops['scored']}/{ops['planned']}"
                 f" attempted, errors {ops['errored_pairs']} ({pct(ops['error_rate'])}) | refusal {pct(ops['refusal_rate'])}"
                 f" empty {pct(ops['empty_rate'])} truncated {pct(ops['truncated_rate'])}")
    lines.append(f"  cost: SUT ${ops['sut_cost_usd']:.4f} + judges ${ops['judge_cost_usd']:.4f} = ${ops['sut_cost_usd'] + ops['judge_cost_usd']:.4f}"
                 f" (${ops['cost_per_case_usd']:.5f}/result){'  [simulated from estimated tokens]' if run['mode'] == 'offline' else ''}")
    if ops["error_classes"]:
        lines.append(f"  error classes: {ops['error_classes']}")
    return "\n".join(lines)


def cmd_dataset(a) -> int:
    rep = suite.audit(a.name)
    print(json.dumps({k: v for k, v in rep.items() if k != "near_duplicate_pairs"}, indent=2))
    print(f"near-duplicate pairs (token Jaccard >= 0.9): {len(rep['near_duplicate_pairs'])} {rep['near_duplicate_pairs'][:10]}")
    print("Human close read: open these cases and ask 'would two experts agree on pass/fail?':", ", ".join(rep["close_read_sample"]))
    return 0 if rep["ok"] else 1


def cmd_run(a) -> int:
    banner()
    conn = db.connect()
    run, variant = runner.create_or_resume(conn, name=a.name, dataset=a.dataset, variant_path=a.variant, suite_name=a.suite,
                                           reps=a.reps, budget=a.budget)
    if target_offline(run):
        print(f"[{OFFLINE_TARGET}]")
    cases = suite.cases_for(conn, run["dataset_id"], a.suite)[: a.limit or None]
    have = conn.execute("SELECT COUNT(*) FROM results WHERE run_id=?", (run["id"],)).fetchone()[0]
    n_judges = sum(1 for g in graders.GRADERS if g.kind == "judge")
    print(f"run {run['id']} '{run['name']}': variant {variant['name']} ({variant['model']}, prompt {variant['prompt_version']}), "
          f"{a.suite} suite, {len(cases)} cases x {a.reps} reps = {len(cases) * a.reps} SUT calls "
          f"(+ up to {n_judges} judge calls each); {have} already done; budget ${run['budget_usd']:.2f}")
    if have == 0 and not a.no_dry_run:
        est = asyncio.run(runner.dry_run(conn, run, variant, cases))
        print(f"dry run: {est['sample']} cases cost ${est['measured_usd']:.4f} (SUT + judges) -> "
              f"extrapolated ${est['extrapolated_usd']:.2f} for {est['total_pairs']} results"
              f"{' [simulated: offline stand-ins, tokens estimated]' if run['mode'] == 'offline' else ''}")
        if est["extrapolated_usd"] > run["budget_usd"]:
            print(f"STOP: extrapolated cost exceeds the budget cap ${run['budget_usd']:.2f}. Re-run the same command with "
                  f"--budget {est['extrapolated_usd'] * 1.2:.2f} (or higher) to confirm. The {est['sample']} results are kept.")
            conn.execute("UPDATE runs SET status='needs_budget' WHERE id=?", (run["id"],))
            return 3
    st = asyncio.run(runner.execute(conn, run, variant, cases, concurrency=a.concurrency, timeout_s=a.timeout))
    status = runner.finish(conn, run["id"]) if not a.limit else "partial"
    if a.limit:
        conn.execute("UPDATE runs SET status='partial' WHERE id=?", (run["id"],))
    print(f"executed {st['attempted']} pairs: {st['results']} results, {st['errors']} errors"
          f"{', STOPPED at budget cap' if st['budget_stopped'] else ''}; run status {status}")
    return 0


def cmd_grade(a) -> int:
    banner()
    conn = db.connect()
    run = db.get_run(conn, a.run)
    if a.budget is not None:
        conn.execute("UPDATE runs SET budget_usd=? WHERE id=?", (a.budget, run["id"]))
    st = asyncio.run(graders.grade_run(conn, run["id"], only=a.grader, batch=a.batch))
    print(f"graded {st['graded']} (grader errors {st['errors']}){', STOPPED at budget cap' if st['budget_stopped'] else ''}")
    print(panel(metrics.summarize(conn, run["id"])))
    return 0


def cmd_show(a) -> int:
    conn = db.connect()
    s = metrics.summarize(conn, db.get_run(conn, a.run)["id"])
    print(panel(s))
    print("per tag:")
    for t, row in s["by_tag"].items():
        cells = " ".join(f"{m[:4]} {row[m]['passed']}/{row[m]['graded']}" if "passed" in row[m] else f"hall {row[m]['found']}"
                         for m in graders.METRICS)
        print(f"  {t:<15} n={row['n']:<4} {cells}")
    return 0


def cmd_runs(a) -> int:
    conn = db.connect()
    for r in conn.execute("SELECT r.*, v.name AS vname FROM runs r JOIN variants v ON v.id=r.variant_id ORDER BY r.id"):
        n = conn.execute("SELECT COUNT(*) FROM results WHERE run_id=?", (r["id"],)).fetchone()[0]
        print(f"{r['id']:>3} {r['name']:<32} {r['vname']:<22} {r['suite']:<6} reps={r['reps']} {db.mode_label(r):<29} "
              f"{r['status']:<14} results={n}")
    return 0


def cmd_compare(a) -> int:
    from .compare import NotComparable, compare, format_compare, to_json
    banner()
    conn = db.connect()
    try:
        c = compare(conn, a.a, a.b, force=a.force)
    except NotComparable as e:
        print(f"REFUSED: runs are not comparable: {e}. Use --force to compare anyway (results flagged).")
        return 2
    print(format_compare(c))
    if a.json:
        open(a.json, "w", encoding="utf-8").write(to_json(c))
    return 0


def cmd_baseline(a) -> int:
    from .gate import baseline_for, set_baseline
    conn = db.connect()
    if a.action == "set":
        r = set_baseline(conn, a.run)
        print(f"baseline for dataset version {r['dataset_id']} is now run {r['id']} {r['name']}")
    else:
        for d in conn.execute("SELECT id, name, version_hash FROM datasets"):
            rid = baseline_for(conn, d["id"])
            print(f"{d['name']}@{d['version_hash']}: baseline run {rid if rid else '(none)'}")
    return 0


def cmd_gate(a) -> int:
    from .gate import evaluate, format_gate, markdown
    banner()
    conn = db.connect()
    g = evaluate(conn, a.run, a.against)
    print(format_gate(g))
    if a.summary_md:
        with open(a.summary_md, "a", encoding="utf-8") as fh:
            fh.write(markdown(g))
    return g["exit_code"]


def cmd_label(a) -> int:
    from . import calibrate as cal
    conn = db.connect()
    if a.action == "import":
        r = cal.import_labels(conn, a.file, a.run)
        print(f"imported {r['matched']} labels into run {a.run}; {len(r['unmatched'])} did not match an output in that run"
              + (f" (first: {r['unmatched'][:5]})" if r["unmatched"] else ""))
        return 0 if r["matched"] else 1
    if a.action == "export":
        print(f"exported {cal.export_labels(conn, a.out)} labels to {a.out}")
        return 0
    run = a.run or conn.execute("SELECT MAX(run_id) FROM results").fetchone()[0]
    queue = cal.review_queue(conn, run, a.metric, a.n)
    print(f"review queue: {len(queue)} results for metric {a.metric} (judge verdicts hidden). keys: p=pass f=fail n=na s=skip q=quit")
    done = 0
    for i, item in enumerate(queue, 1):
        c, r = item["case"], item["result"]
        print(f"\n[{i}/{len(queue)}] {c['external_id']} ({c['tags'][0]})\nQUESTION: {c['input']}\nREFERENCE: {c['reference']}"
              f"\nKEY FACTS: {c['key_facts']}\nCONTEXT: " + " | ".join(x.get('title', x.get('text', '')[:60]) for x in r['context'])
              + f"\nOUTPUT: {r['output']}")
        key = input("verdict [p/f/n/s/q]: ").strip().lower()[:1]
        if key == "q":
            break
        if key in ("p", "f", "n"):
            cal.add_label(conn, r["id"], a.metric, {"p": "pass", "f": "fail", "n": "na"}[key], a.labeller)
            done += 1
    print(f"saved {done} labels")
    return 0


def cmd_calibrate(a) -> int:
    from .calibrate import calibrate, format_calibration
    banner()
    conn = db.connect()
    rows = calibrate(conn, variance_n=a.variance_n)
    print(format_calibration(rows))
    for e in rows:
        for d in e["disagreements"][: a.show]:
            print(f"    {e['grader']} {d['case']}: human {d['human']} / judge {d['judge']} :: {d['output'][:90]!r}")
    return 0


def cmd_selftest(a) -> int:
    from .selftest import run_all
    banner()
    ok, text = run_all()
    print(text)
    return 0 if ok else 1


def cmd_report(a) -> int:
    from .report import build
    conn = db.connect()
    detail = a.runs or [conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]]
    pairs = [tuple(x.split(":", 1)) for x in a.compare]
    timeline = a.timeline.split(",") if a.timeline else []
    html_text = build(conn, detail, pairs, timeline, title=a.title)
    with open(a.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(html_text)
    print(f"wrote {a.out} ({len(html_text) / 1e6:.2f} MB): detail runs {detail}, compares {pairs}, timeline {timeline}")
    return 0


def cmd_serve(a) -> int:
    import uvicorn
    banner()
    print(f"dashboard + API on http://127.0.0.1:{a.port}  (demo bot at /demo-bot/ask)")
    uvicorn.run("evalbench.api:app", host="127.0.0.1", port=a.port, log_level="warning")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="evalbench", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dataset", help="dataset tools")
    dsub = d.add_subparsers(dest="action", required=True)
    au = dsub.add_parser("audit", help="duplicates, balance, lengths, missing fields + close-read sample")
    au.add_argument("name", nargs="?", default="faq_v1")
    au.set_defaults(fn=cmd_dataset)

    r = sub.add_parser("run", help="run a suite against a variant (resumes a run with the same name)")
    r.add_argument("--suite", choices=["smoke", "full"], default="smoke")
    r.add_argument("--variant", required=True)
    r.add_argument("--dataset", default="faq_v1")
    r.add_argument("--reps", type=int, default=2)
    r.add_argument("--budget", type=float, help=f"hard cap in USD, SUT + judges (new run default {config.RUN_BUDGET_USD:g}; "
                   "a resumed run keeps its cap unless given)")
    r.add_argument("--name", help="run name (default: <variant>-<suite>-<variant hash>)")
    r.add_argument("--limit", type=int, help="only the first N cases (quick checks)")
    r.add_argument("--no-dry-run", action="store_true", help="skip the 10-case cost dry run")
    r.add_argument("--concurrency", type=int, default=config.RUN_CONCURRENCY)
    r.add_argument("--timeout", type=float, default=config.CASE_TIMEOUT_S, help="wall-clock ceiling per case, seconds")
    r.set_defaults(fn=cmd_run)

    g = sub.add_parser("grade", help="grade results that lack a grade from the current grader versions")
    g.add_argument("run")
    g.add_argument("--grader", help="metric or grader name")
    g.add_argument("--batch", action="store_true", help="judges via Message Batches (live mode; half price, async)")
    g.add_argument("--budget", type=float, help="raise/lower this run's budget cap (USD, SUT + judges) before grading")
    g.set_defaults(fn=cmd_grade)

    s = sub.add_parser("show", help="five-metric panel and per-tag breakdown")
    s.add_argument("run")
    s.set_defaults(fn=cmd_show)
    sub.add_parser("runs", help="list runs").set_defaults(fn=cmd_runs)

    c = sub.add_parser("compare", help="paired comparison of two runs (A then B)")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--force", action="store_true", help="compare even if dataset/grader versions differ (flagged)")
    c.add_argument("--json", help="also write the full comparison as JSON")
    c.set_defaults(fn=cmd_compare)

    b = sub.add_parser("baseline", help="pin or show the baseline run per dataset version")
    bsub = b.add_subparsers(dest="action", required=True)
    bs = bsub.add_parser("set")
    bs.add_argument("run")
    bs.set_defaults(fn=cmd_baseline)
    bsub.add_parser("show").set_defaults(fn=cmd_baseline)

    gt = sub.add_parser("gate", help="regression gate vs baseline: exit 0 pass, 1 fail, 2 cannot decide")
    gt.add_argument("run")
    gt.add_argument("--against", default="baseline", help="'baseline' (default) or a run id/name")
    gt.add_argument("--summary-md", help="append a markdown summary (e.g. $GITHUB_STEP_SUMMARY)")
    gt.set_defaults(fn=cmd_gate)

    lb = sub.add_parser("label", help="human review queue; or import/export labels")
    lb.add_argument("action", nargs="?", default="queue", choices=["queue", "import", "export"])
    lb.add_argument("file", nargs="?", help="labels JSONL for import")
    lb.add_argument("--metric", default="accuracy", choices=list(graders.METRICS))
    lb.add_argument("--n", type=int, default=50)
    lb.add_argument("--run", help="run to label (default: latest)")
    lb.add_argument("--labeller", default="human")
    lb.add_argument("--out", default="labels_export.jsonl")
    lb.set_defaults(fn=cmd_label)

    cb = sub.add_parser("calibrate", help="judge vs human agreement, kappa, confusion, variance")
    cb.add_argument("--variance-n", type=int, default=50)
    cb.add_argument("--show", type=int, default=3, help="disagreements to print per judge")
    cb.set_defaults(fn=cmd_calibrate)

    sub.add_parser("selftest", help="oracle + null + infra-error checks").set_defaults(fn=cmd_selftest)

    rp = sub.add_parser("report", help="static self-contained HTML report")
    rp.add_argument("runs", nargs="*", help="runs to show in detail with grid and traces (default: latest)")
    rp.add_argument("--out", default="report.html")
    rp.add_argument("--compare", action="append", default=[], metavar="A:B", help="add a comparison section (repeatable)")
    rp.add_argument("--timeline", help="comma-separated runs in version order, e.g. smoke-v1,smoke-v2,smoke-v3")
    rp.add_argument("--title", default="evalbench report")
    rp.set_defaults(fn=cmd_report)

    sv = sub.add_parser("serve", help="read-only dashboard + API")
    sv.add_argument("--port", type=int, default=8105)
    sv.set_defaults(fn=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    a = build_parser().parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    raise SystemExit(main())
