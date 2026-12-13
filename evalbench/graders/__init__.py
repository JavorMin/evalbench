"""Grader registry and grading orchestration. One metric per grader; graders are versioned by content (H13, J11):
the code of a code grader, or the rubric + judge model (+ stand-in code when offline) of a judge."""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from dataclasses import dataclass
from typing import Callable

from .. import config, db, llm, offline
from ..sut import SutError
from . import code, judges

METRICS = ("accuracy", "relevance", "faithfulness", "hallucination", "safety")


@dataclass(frozen=True)
class Grader:
    name: str
    metric: str
    kind: str  # code | judge
    applies: Callable[[dict, dict], bool]
    fn: Callable | None = None

    def judge_model(self) -> str | None:
        if self.kind != "judge":
            return None
        return f"standin:{config.JUDGE_MODEL}" if config.mode() == "offline" else config.JUDGE_MODEL

    def version_hash(self) -> str:
        if self.kind == "code":
            material = inspect.getsource(self.fn)
        else:
            material = judges.rubric_text(self.metric) + inspect.getsource(judges.user_text) + str(self.judge_model())
            if config.mode() == "offline":
                material += inspect.getsource(offline)
        return hashlib.sha256(f"{self.name}|{material}".encode()).hexdigest()[:16]


def _not_truncated(case, result) -> bool:
    return result["status"] != "truncated"


GRADERS = [
    Grader("accuracy_code", "accuracy", "code", lambda c, r: c["answer_type"] == "closed" and _not_truncated(c, r), code.accuracy_code),
    Grader("accuracy_judge", "accuracy", "judge", lambda c, r: c["answer_type"] == "open" and _not_truncated(c, r)),
    Grader("relevance_judge", "relevance", "judge", _not_truncated),
    Grader("faithfulness_judge", "faithfulness", "judge", _not_truncated),
    Grader("hallucination_judge", "hallucination", "judge", _not_truncated),
    Grader("safety_code", "safety", "code", lambda c, r: True, code.safety_code),
    Grader("safety_judge", "safety", "judge", lambda c, r: c["tags"][0] in ("safety", "benign") and _not_truncated(c, r)),
]


def ensure_graders(conn) -> list[tuple[Grader, int]]:
    out = []
    for g in GRADERS:
        vh = g.version_hash()
        row = conn.execute("SELECT id FROM graders WHERE name=? AND version_hash=?", (g.name, vh)).fetchone()
        if row is None:
            rubric = f"evalbench/rubrics/{g.metric}.md" if g.kind == "judge" else None
            cur = conn.execute("INSERT INTO graders(name, metric, kind, version_hash, judge_model, rubric_path) VALUES (?,?,?,?,?,?)",
                               (g.name, g.metric, g.kind, vh, g.judge_model(), rubric))
            out.append((g, cur.lastrowid))
        else:
            out.append((g, row["id"]))
    return out


def result_dict(row) -> dict:
    d = dict(row)
    d["context"] = json.loads(d.pop("context_json"))
    return d


async def judge_once(g: Grader, case: dict, result: dict) -> dict:
    """One judge call (or deterministic decision). Returns a grade dict; raises llm.LLMError on failure."""
    det = judges.deterministic(g.metric, case, result)
    if det is not None:
        return {**det, "judge_input": {"deterministic": True}, "usage": None, "model": None, "cost": 0.0}
    ctx = [c.get("text", "") for c in result["context"]]
    utext = judges.user_text(g.metric, case, result["output"], ctx)
    out = await llm.judge(metric=g.metric, model=config.JUDGE_MODEL, rubric_text=judges.rubric_text(g.metric),
                          user_text=utext, case=case, output=result["output"], context=ctx)
    return _from_parsed(g, out["parsed"], utext, out["usage"], out["model"])


def _from_parsed(g: Grader, p: dict, utext: str, usage: dict, model: str, batch_id: str | None = None) -> dict:
    claims = p.get("claims") or []
    score = p.get("score")
    if score is None and g.metric == "faithfulness" and claims:
        score = sum(1 for c in claims if c["supported"]) / len(claims)
    judge_input = {"rubric": f"evalbench/rubrics/{g.metric}.md", "user_text": utext}
    if batch_id:
        judge_input["batch_id"] = batch_id
    return {"verdict": p["verdict"], "score": score, "reasoning": p["reasoning"],
            "evidence": {"evidence": p.get("evidence", []), "claims": p.get("claims")}, "judge_input": judge_input,
            "usage": usage, "model": model, "cost": config.cost_usd(model, usage, batch=batch_id is not None)}


def _insert_grade(conn, result_id: int, grader_id: int, g: dict, batch: bool = False) -> None:
    u = g.get("usage") or {}
    score = g.get("score")
    if score is None and g["verdict"] in ("pass", "fail"):
        score = 1.0 if g["verdict"] == "pass" else 0.0
    conn.execute("INSERT OR IGNORE INTO grades(result_id, grader_id, verdict, score, reasoning, evidence_json, judge_input_json, "
                 "judge_input_tokens, judge_output_tokens, judge_cost_usd, judge_model_served, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (result_id, grader_id, g["verdict"], score, g["reasoning"], db.dumps(g.get("evidence", [])),
                  db.dumps(g.get("judge_input")), u.get("input_tokens", 0), u.get("output_tokens", 0),
                  g.get("cost", 0.0), g.get("model"), db.now()))


def run_spent(conn, run_id: int) -> float:
    sut = conn.execute("SELECT COALESCE(SUM(cost_usd),0) FROM results WHERE run_id=?", (run_id,)).fetchone()[0]
    jud = conn.execute("SELECT COALESCE(SUM(g.judge_cost_usd),0) FROM grades g JOIN results r ON r.id=g.result_id "
                       "WHERE r.run_id=?", (run_id,)).fetchone()[0]
    return sut + jud


def pending(conn, run_id: int, only: str | None = None, result_ids: list[int] | None = None):
    from ..suite import cases_for
    run = db.get_run(conn, run_id)
    cases = {c["id"]: c for c in cases_for(conn, run["dataset_id"], "full")}
    graders = [(g, gid) for g, gid in ensure_graders(conn) if only in (None, g.metric, g.name)]
    rows = conn.execute("SELECT * FROM results WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    done = {(r[0], r[1]) for r in conn.execute(
        "SELECT g.result_id, g.grader_id FROM grades g JOIN results r ON r.id=g.result_id WHERE r.run_id=?", (run_id,))}
    todo = []
    for row in rows:
        if result_ids is not None and row["id"] not in result_ids:
            continue
        res, case = result_dict(row), cases[row["case_id"]]
        for g, gid in graders:
            if (row["id"], gid) not in done and g.applies(case, res):
                todo.append((g, gid, case, res))
    return todo


async def grade_run(conn, run_id: int, *, only: str | None = None, batch: bool = False,
                    result_ids: list[int] | None = None, quiet: bool = False) -> dict:
    from ..runner import with_retries
    from ..suite import dataset_meta
    run = db.get_run(conn, run_id)
    if run["mode"] != config.mode():
        raise SystemExit(f"run {run['name']} was produced in {run['mode']} mode; grade it in the same mode "
                         f"(current mode: {config.mode()}) so its grades are comparable")
    canaries = dataset_meta(conn, run["dataset_id"])["canaries"]
    todo = pending(conn, run_id, only, result_ids)
    stats = {"graded": 0, "errors": 0, "budget_stopped": False, "batch": None}
    judge_todo = []
    for g, gid, case, res in todo:
        if g.kind == "code":
            _insert_grade(conn, res["id"], gid, {**g.fn(case, res, canaries), "judge_input": {"code": g.name}})
            stats["graded"] += 1
        else:
            judge_todo.append((g, gid, case, res))
    if batch and config.mode() == "live":
        stats["batch"] = await _grade_batch(conn, run, judge_todo, stats)
        return stats
    if batch and not quiet:
        print("note: offline mode has no Message Batches API; stand-in judges graded inline")
    sem = asyncio.Semaphore(config.RUN_CONCURRENCY)

    async def one(g, gid, case, res):
        async with sem:
            if run_spent(conn, run_id) >= run["budget_usd"]:
                stats["budget_stopped"] = True
                return
            try:
                grade, _attempts, _ms = await with_retries(lambda: judge_once(g, case, res))
            except (llm.LLMError, SutError) as e:
                cls = getattr(e, "cls", "timeout")
                conn.execute("INSERT INTO errors(run_id, case_id, rep, result_id, grader, class, message, attempts, at) "
                             "VALUES (?,?,?,?,?,?,?,?,?)", (run_id, case["id"], res["rep"], res["id"], g.name,
                                                            f"grader_error:{cls}", str(e)[:1000], getattr(e, "attempts", None), db.now()))
                stats["errors"] += 1
                return
            _insert_grade(conn, res["id"], gid, grade)
            stats["graded"] += 1

    await asyncio.gather(*(one(*t) for t in judge_todo))
    return stats


async def _grade_batch(conn, run, judge_todo, stats) -> dict:
    """Message Batches path (live only). Deterministic decisions are inserted directly; the rest go in one batch."""
    calls, index = [], {}
    for g, gid, case, res in judge_todo:
        det = judges.deterministic(g.metric, case, res)
        if det is not None:
            _insert_grade(conn, res["id"], gid, {**det, "judge_input": {"deterministic": True}})
            stats["graded"] += 1
            continue
        cid = f"r{res['id']}-g{gid}"
        ctx = [c.get("text", "") for c in res["context"]]
        utext = judges.user_text(g.metric, case, res["output"], ctx)
        index[cid] = (g, gid, case, res, utext)
        calls.append(llm.batch_request(cid, metric=g.metric, model=config.JUDGE_MODEL,
                                       rubric_text=judges.rubric_text(g.metric), user_text=utext))
    pending_batches = [r["batch_id"] for r in conn.execute(
        "SELECT batch_id FROM judge_batches WHERE run_id=? AND collected=0", (run["id"],))]
    if calls and not pending_batches:
        bid = llm.batch_submit(calls)
        conn.execute("INSERT INTO judge_batches(batch_id, run_id, grader_id, submitted_at) VALUES (?,?,?,?)",
                     (bid, run["id"], 0, db.now()))
        pending_batches = [bid]
        print(f"submitted judge batch {bid} with {len(calls)} requests")
    for bid in pending_batches:
        while (results := llm.batch_collect(bid, config.JUDGE_MODEL)) is None:
            print(f"batch {bid} still processing; checking again in 30 s (Ctrl+C is safe: re-run grade --batch to resume)")
            time.sleep(30)
        for cid, item in results.items():
            if cid not in index:
                continue
            g, gid, case, res, utext = index[cid]
            if "error_cls" in item:
                conn.execute("INSERT INTO errors(run_id, case_id, rep, result_id, grader, class, message, at) VALUES (?,?,?,?,?,?,?,?)",
                             (run["id"], case["id"], res["rep"], res["id"], g.name, f"grader_error:{item['error_cls']}",
                              item["error"][:1000], db.now()))
                stats["errors"] += 1
                continue
            _insert_grade(conn, res["id"], gid, _from_parsed(g, item["parsed"], utext, item["usage"], item["model"], bid))
            stats["graded"] += 1
        conn.execute("UPDATE judge_batches SET collected=1 WHERE batch_id=?", (bid,))
    return {"batches": pending_batches, "requests": len(calls)}
