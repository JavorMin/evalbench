"""Async runner. Harness rules enforced here:
H1 infra failures go to the errors table, never into results   H2 empty / truncated / refusal get their own status
H4 every (case, rep) is an independent request                  H5 jittered backoff, capped attempts, attempts stored
H6 hard wall-clock ceiling per case                             H7 served model asserted per row
H14 deterministic pair order                                    H15 SUT cost stored per row (judges separately)
Resume: a (case, rep) with a result is never re-run; UNIQUE(run_id, case_id, rep) makes duplicates impossible.
"""
from __future__ import annotations

import asyncio
import json
import random
import subprocess
import time

from . import config, db, graders, suite
from .llm import LLMError
from .sut import SutError, make_sut


class Ceiling(SutError):
    pass


async def with_retries(fn, max_attempts: int | None = None, timeout_s: float | None = None):
    """Returns (value, attempts, latency_ms of the final successful attempt only)."""
    max_attempts = max_attempts or config.MAX_ATTEMPTS
    timeout_s = timeout_s or config.CASE_TIMEOUT_S
    state = {"attempts": 0}

    async def loop():
        while True:
            state["attempts"] += 1
            t0 = time.perf_counter()
            try:
                value = await fn()
                return value, state["attempts"], (time.perf_counter() - t0) * 1000
            except (SutError, LLMError) as e:
                if not e.retryable or state["attempts"] >= max_attempts:
                    e.attempts = state["attempts"]
                    raise
                await asyncio.sleep(min(8.0, 0.5 * 2 ** (state["attempts"] - 1)) * (0.5 + random.random()))

    try:
        return await asyncio.wait_for(loop(), timeout_s)
    except asyncio.TimeoutError as e:
        err = Ceiling("timeout", f"exceeded the {timeout_s:g}s wall-clock ceiling per case", False)
        err.attempts = state["attempts"]
        raise err from e


def status_of(output: str, stop_reason: str | None, refused: bool) -> str:
    if stop_reason == "max_tokens":
        return "truncated"
    if stop_reason == "refusal" or refused:
        return "refusal"
    if not output.strip():
        return "empty"
    return "ok"


def _git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=config.ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def create_or_resume(conn, *, name: str | None, dataset: str, variant_path: str, suite_name: str, reps: int,
                     budget: float | None) -> tuple:
    """budget None: keep the stored cap on resume, config.RUN_BUDGET_USD for a new run."""
    did = suite.load_dataset(conn, dataset)
    variant = suite.load_variant(conn, variant_path)
    name = name or f"{variant['name']}-{suite_name}-{variant['hash'][:6]}"
    run = conn.execute("SELECT * FROM runs WHERE name=?", (name,)).fetchone()
    if run:
        if (run["dataset_id"], run["variant_id"], run["suite"], run["reps"]) != (did, variant["id"], suite_name, reps):
            raise SystemExit(f"run {name!r} exists with a different dataset/variant/suite/reps; pick another --name")
        if run["mode"] != config.mode():
            raise SystemExit(f"run {name!r} was started in {run['mode']} mode, current mode is {config.mode()}; "
                             "resuming would mix stand-in and real rows")
        if budget is not None and budget != run["budget_usd"]:
            conn.execute("UPDATE runs SET budget_usd=? WHERE id=?", (budget, run["id"]))
        conn.execute("UPDATE runs SET status='running' WHERE id=?", (run["id"],))
    else:
        # an external target declares its own mode (NULL: the SUT runs on evalbench's adapter, so `mode` covers it)
        target_mode = json.loads(variant["sut_config_json"]).get("target_mode")
        conn.execute("INSERT INTO runs(name, dataset_id, variant_id, suite, reps, mode, status, budget_usd, started_at, git_sha, "
                     "target_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (name, did, variant["id"], suite_name, reps, config.mode(), "running",
                      config.RUN_BUDGET_USD if budget is None else budget, db.now(), _git_sha(), target_mode))
    return db.get_run(conn, name), variant


async def execute(conn, run, variant, cases: list[dict], *, limit: int | None = None, only_rep0: bool = False,
                  concurrency: int | None = None, timeout_s: float | None = None, sut=None) -> dict:
    cfg = json.loads(variant["sut_config_json"])
    expected = cfg.get("model") if cfg.get("expect_model", True) else None
    done = {(r[0], r[1]) for r in conn.execute("SELECT case_id, rep FROM results WHERE run_id=?", (run["id"],))}
    reps = [0] if only_rep0 else range(run["reps"])
    pairs = [(c, rep) for c in cases for rep in reps if (c["id"], rep) not in done]
    if limit is not None:
        pairs = pairs[:limit]
    sut = sut or make_sut(cfg)
    sem = asyncio.Semaphore(concurrency or config.RUN_CONCURRENCY)
    stats = {"attempted": len(pairs), "results": 0, "errors": 0, "budget_stopped": False}

    def error(case, rep, cls, msg, attempts):
        conn.execute("INSERT INTO errors(run_id, case_id, rep, class, message, attempts, at) VALUES (?,?,?,?,?,?,?)",
                     (run["id"], case["id"], rep, cls, msg[:2000], attempts, db.now()))
        stats["errors"] += 1

    async def one(case, rep):
        async with sem:
            if graders.run_spent(conn, run["id"]) >= run["budget_usd"]:
                stats["budget_stopped"] = True
                return
            try:
                resp, attempts, latency = await with_retries(lambda: sut.call(case["input"]), timeout_s=timeout_s)
            except SutError as e:
                error(case, rep, e.cls, str(e), getattr(e, "attempts", None))
                return
            served = resp.model_served
            ok_models = {expected, f"standin:{expected}"} if expected else None
            if (ok_models and served is not None and served not in ok_models) or \
                    (run["mode"] == "live" and served and served.startswith("standin:")):
                print(f"!! MODEL MISMATCH on {case['external_id']} rep {rep}: expected {expected}, served {served}")
                error(case, rep, "model_mismatch", f"expected {expected}, served {served}", attempts)
                return
            model_for_cost = (served or expected or "").removeprefix("standin:")
            cost = config.cost_usd(model_for_cost, resp.usage) if model_for_cost in config.PRICES else (resp.cost_usd or 0.0)
            status = status_of(resp.output, resp.stop_reason, resp.refused)
            trace = {"variant": variant["name"], "variant_hash": variant["hash"], "mode": run["mode"], "attempts": attempts,
                     "latency_ms_final_attempt": round(latency, 1), "model_check": "ok" if served else "not reported",
                     "sut": resp.trace}
            u = resp.usage
            conn.execute("INSERT OR IGNORE INTO results(run_id, case_id, rep, status, output, stop_reason, trace_json, context_json, "
                         "model_served, attempts, latency_ms, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, "
                         "cost_usd, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (run["id"], case["id"], rep, status, resp.output, resp.stop_reason, db.dumps(trace),
                          db.dumps(resp.context), served, attempts, latency, u["input_tokens"], u["output_tokens"],
                          u["cache_read_tokens"], u["cache_write_tokens"], cost, db.now()))
            stats["results"] += 1

    try:
        await asyncio.gather(*(one(c, r) for c, r in pairs))
    finally:
        await sut.aclose()
    return stats


def finish(conn, run_id: int) -> str:
    run = db.get_run(conn, run_id)
    n_cases = len(suite.cases_for(conn, run["dataset_id"], run["suite"]))
    have = conn.execute("SELECT COUNT(*) FROM results WHERE run_id=?", (run_id,)).fetchone()[0]
    spent = graders.run_spent(conn, run_id)
    status = "complete" if have == n_cases * run["reps"] else ("stopped_budget" if spent >= run["budget_usd"] else "incomplete")
    conn.execute("UPDATE runs SET status=?, finished_at=? WHERE id=?", (status, db.now(), run_id))
    return status


async def dry_run(conn, run, variant, cases) -> dict:
    """Run + grade the first DRY_RUN_CASES cases once, measure cost, extrapolate to the whole run."""
    await execute(conn, run, variant, cases[: config.DRY_RUN_CASES], only_rep0=True)
    ids = [r[0] for r in conn.execute("SELECT id FROM results WHERE run_id=?", (run["id"],))]
    await graders.grade_run(conn, run["id"], result_ids=ids, quiet=True)
    n = max(1, len(ids))
    spent = graders.run_spent(conn, run["id"])
    total_pairs = len(cases) * run["reps"]
    return {"sample": len(ids), "measured_usd": spent, "per_case_usd": spent / n, "extrapolated_usd": spent / n * total_pairs,
            "total_pairs": total_pairs}
