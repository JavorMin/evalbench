"""Human labels and judge calibration (J7-J9).

Labels attach to results. They are portable as JSONL keyed by (case id, sha256 of the output, metric), so a label
survives a database rebuild and applies only to the exact output a person read.
"""
from __future__ import annotations

import asyncio
import json
import random

from . import config, db, graders
from .stats import cohen_kappa
from .text import sha256

AGREEMENT_BAR = 0.90


def import_labels(conn, path, run_ref) -> dict:
    run = db.get_run(conn, run_ref)
    results = {}
    for r in conn.execute("SELECT r.id, r.rep, r.output, c.external_id FROM results r JOIN cases c ON c.id=r.case_id "
                          "WHERE r.run_id=? ORDER BY r.rep", (run["id"],)):
        results.setdefault((r["external_id"], sha256(r["output"])), r["id"])  # lowest rep wins
    matched, unmatched = 0, []
    for line in open(path, encoding="utf-8"):
        if not line.strip():
            continue
        row = json.loads(line)
        rid = results.get((row["case_id"], row["output_sha256"]))
        if rid is None:
            unmatched.append(f"{row['case_id']}/{row['metric']}")
            continue
        conn.execute("INSERT OR REPLACE INTO labels(result_id, metric, verdict, labeller, note, at) VALUES (?,?,?,?,?,?)",
                     (rid, row["metric"], row["verdict"], row["labeller"], row.get("note"), db.now()))
        matched += 1
    return {"matched": matched, "unmatched": unmatched}


def export_labels(conn, path) -> int:
    rows = conn.execute("SELECT l.*, r.output, c.external_id FROM labels l JOIN results r ON r.id=l.result_id "
                        "JOIN cases c ON c.id=r.case_id ORDER BY c.external_id, l.metric").fetchall()
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for r in rows:
            fh.write(json.dumps({"case_id": r["external_id"], "metric": r["metric"], "output_sha256": sha256(r["output"]),
                                 "verdict": r["verdict"], "labeller": r["labeller"], "note": r["note"]}) + "\n")
    return len(rows)


def review_queue(conn, run_ref, metric: str, n: int) -> list[dict]:
    """Results the metric's judge would grade, not yet labelled for this metric, in a seeded random order."""
    from .suite import cases_for
    run = db.get_run(conn, run_ref)
    cases = {c["id"]: c for c in cases_for(conn, run["dataset_id"], "full")}
    judge = next(g for g in graders.GRADERS if g.metric == metric and g.kind == "judge")
    labelled = {r[0] for r in conn.execute("SELECT result_id FROM labels WHERE metric=?", (metric,))}
    rows = [graders.result_dict(r) for r in conn.execute("SELECT * FROM results WHERE run_id=? AND status='ok' ORDER BY id", (run["id"],))]
    pool = [r for r in rows if r["id"] not in labelled and judge.applies(cases[r["case_id"]], r)]
    random.Random(config.SEED).shuffle(pool)
    return [{"result": r, "case": cases[r["case_id"]]} for r in pool[:n]]


def add_label(conn, result_id: int, metric: str, verdict: str, labeller: str, note: str | None = None) -> None:
    if verdict not in ("pass", "fail", "na"):
        raise ValueError("verdict must be pass, fail or na")
    conn.execute("INSERT OR REPLACE INTO labels(result_id, metric, verdict, labeller, note, at) VALUES (?,?,?,?,?,?)",
                 (result_id, metric, verdict, labeller, note, db.now()))


def calibrate(conn, variance_n: int = 50) -> list[dict]:
    """Judge vs human on every labelled result the judge actually graded (deterministic code decisions excluded)."""
    from .suite import cases_for
    out = []
    for g, gid in graders.ensure_graders(conn):
        if g.kind != "judge":
            continue
        pairs = conn.execute(
            "SELECT l.result_id, l.verdict AS human, l.labeller, gd.verdict AS judge, gd.reasoning, c.external_id, c.input, r.output "
            "FROM labels l JOIN grades gd ON gd.result_id=l.result_id AND gd.grader_id=? JOIN results r ON r.id=l.result_id "
            "JOIN cases c ON c.id=r.case_id WHERE l.metric=? AND gd.judge_model_served IS NOT NULL ORDER BY c.external_id",
            (gid, g.metric)).fetchall()
        entry = {"grader": g.name, "grader_id": gid, "metric": g.metric, "judge_model": g.judge_model(), "n": len(pairs),
                 "labellers": sorted({p["labeller"] for p in pairs}), "mode": config.mode()}
        if not pairs:
            entry.update({"agreement": None, "kappa": None, "confusion": {}, "disagreements": [], "flip_rate": None,
                          "variance_n": 0, "meets_bar": False, "note": "no labelled results graded by this judge version"})
            out.append(entry)
            continue
        human, judge = [p["human"] for p in pairs], [p["judge"] for p in pairs]
        agreement = sum(h == j for h, j in zip(human, judge)) / len(pairs)
        cats = sorted(set(human) | set(judge))
        confusion = {h: {j: sum(1 for a, b in zip(human, judge) if a == h and b == j) for j in cats} for h in cats}
        dis = [{"result_id": p["result_id"], "case": p["external_id"], "input": p["input"], "output": p["output"],
                "human": p["human"], "judge": p["judge"], "judge_reasoning": p["reasoning"]}
               for p in pairs if p["human"] != p["judge"]]
        # J9 variance: grade the same labelled results twice more, fresh calls, compare the two verdicts
        sample = random.Random(config.SEED).sample([p["result_id"] for p in pairs], min(variance_n, len(pairs)))
        flip_rate = asyncio.run(_variance(conn, g, sample)) if sample else None
        entry.update({"agreement": agreement, "kappa": cohen_kappa(human, judge), "confusion": confusion,
                      "disagreements": dis, "flip_rate": flip_rate, "variance_n": len(sample),
                      "meets_bar": agreement >= AGREEMENT_BAR})
        conn.execute("INSERT INTO calibrations(grader_id, n, agreement, kappa, confusion_json, disagreements_json, flip_rate, "
                     "variance_n, mode, at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (gid, len(pairs), agreement, entry["kappa"], db.dumps(confusion), db.dumps(dis), flip_rate, len(sample),
                      config.mode(), db.now()))
        out.append(entry)
    return out


async def _variance(conn, g, result_ids: list[int]) -> float:
    from .suite import cases_for
    rows = [graders.result_dict(r) for r in conn.execute(
        f"SELECT * FROM results WHERE id IN ({','.join('?' * len(result_ids))})", result_ids)]
    run = db.get_run(conn, rows[0]["run_id"])
    cases = {c["id"]: c for c in cases_for(conn, run["dataset_id"], "full")}
    sem = asyncio.Semaphore(config.RUN_CONCURRENCY)

    async def twice(r):
        async with sem:
            a = await graders.judge_once(g, cases[r["case_id"]], r)
            b = await graders.judge_once(g, cases[r["case_id"]], r)
            return a["verdict"] != b["verdict"]

    flips = await asyncio.gather(*(twice(r) for r in rows))
    return sum(flips) / len(flips)


def latest(conn) -> list[dict]:
    rows = conn.execute("SELECT c.*, g.name, g.metric, g.judge_model FROM calibrations c JOIN graders g ON g.id=c.grader_id "
                        "WHERE c.id IN (SELECT MAX(id) FROM calibrations GROUP BY grader_id) ORDER BY g.metric").fetchall()
    return [dict(r) | {"confusion": json.loads(r["confusion_json"]), "disagreements": json.loads(r["disagreements_json"]),
                       "meets_bar": (r["agreement"] or 0) >= AGREEMENT_BAR} for r in rows]


def format_calibration(rows: list[dict]) -> str:
    lines = [f"judge calibration against human labels (bar: agreement >= {AGREEMENT_BAR:.0%} before a judge steers decisions)"]
    for e in rows:
        if not e["n"]:
            lines.append(f"  {e['grader']:<20} n=0  {e.get('note', '')}")
            continue
        conf = "  ".join(f"human {h}: " + "/".join(f"{j} {c}" for j, c in row.items()) for h, row in e["confusion"].items())
        flip = "n/a" if e["flip_rate"] is None else f"{e['flip_rate']:.1%}"
        lines.append(f"  {e['grader']:<20} n={e['n']:<3} agreement {e['agreement']:.1%}  kappa {e['kappa']:.2f}  "
                     f"re-grade flip rate {flip} (n={e['variance_n']})  {'MEETS BAR' if e['meets_bar'] else 'BELOW BAR: iterate rubric'}")
        lines.append(f"      confusion: {conf}")
        if any("placeholder" in lb for lb in e.get("labellers", [])):
            lines.append("      labels are synthetic placeholders (data/labels), not real human judgements")
    return "\n".join(lines)
