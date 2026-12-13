"""Read-mostly API over the same database the CLI writes. The only write is POST /api/labels (human review).
Running evaluations from the web is deliberately not possible."""
from __future__ import annotations

import json
import math

from fastapi import FastAPI, HTTPException
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import calibrate, config, db, metrics
from .compare import NotComparable, compare

app = FastAPI(title="evalbench")
# The dashboard has no login and binds to loopback: refuse other Host names, so a web page cannot reach it by DNS rebinding.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


def _clean(x):
    """JSON has no NaN: replace with None, recursively."""
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    return x


def conn():
    return db.connect()


def _run_or_404(c, ref):
    try:
        return db.get_run(c, ref)
    except SystemExit as e:
        raise HTTPException(404, str(e)) from e


@app.get("/api/meta")
def meta():
    return {"mode": config.mode(), "model": config.MODEL, "model_b": config.MODEL_B, "judge_model": config.JUDGE_MODEL}


@app.get("/api/runs")
def runs():
    c = conn()
    out = []
    for r in c.execute("SELECT r.id, v.name AS variant, v.model, v.prompt_version FROM runs r JOIN variants v ON v.id=r.variant_id ORDER BY r.id"):
        s = metrics.summarize(c, r["id"])
        g = c.execute("SELECT outcome FROM gate_results WHERE run_id=? ORDER BY id DESC LIMIT 1", (r["id"],)).fetchone()
        out.append({**s["run"], "variant": r["variant"], "model": r["model"], "prompt_version": r["prompt_version"],
                    "metrics": s["metrics"], "ops": s["ops"], "gate": g["outcome"] if g else None})
    return _clean(out)


@app.get("/api/runs/{ref}")
def run(ref: str):
    c = conn()
    return _clean(metrics.summarize(c, _run_or_404(c, ref)["id"]))


@app.get("/api/runs/{ref}/grid")
def grid(ref: str):
    c = conn()
    rid = _run_or_404(c, ref)["id"]
    rows = sorted(metrics.case_table(c, rid).values(), key=lambda r: r["case"]["external_id"])
    return [{"case": r["case"]["external_id"], "tag": r["case"]["tags"][0], "input": r["case"]["input"], "verdict": r["verdict"],
             "results": [x["id"] for x in r["results"]]} for r in rows]


@app.get("/api/results/{result_id}")
def result(result_id: int):
    try:
        return _clean(metrics.result_detail(conn(), result_id))
    except KeyError as e:
        raise HTTPException(404, "result not found") from e


@app.get("/api/compare")
def compare_runs(a: str, b: str, force: bool = False):
    c = conn()
    _run_or_404(c, a), _run_or_404(c, b)
    try:
        return _clean(compare(c, a, b, force=force))
    except NotComparable as e:
        raise HTTPException(409, f"not comparable: {e}") from e


@app.get("/api/timeline")
def timeline(dataset: int | None = None, suite: str = "smoke", model: str | None = None):
    c = conn()
    q = "SELECT r.id FROM runs r JOIN variants v ON v.id=r.variant_id WHERE r.suite=?"
    args: list = [suite]
    if dataset is not None:
        q += " AND r.dataset_id=?"
        args.append(dataset)
    if model:
        q += " AND v.model=?"
        args.append(model)
    out = []
    for (rid,) in c.execute(q + " ORDER BY r.id", args):
        s = metrics.summarize(c, rid)
        v = c.execute("SELECT v.name, v.prompt_version FROM runs r JOIN variants v ON v.id=r.variant_id WHERE r.id=?", (rid,)).fetchone()
        g = c.execute("SELECT outcome FROM gate_results WHERE run_id=? ORDER BY id DESC LIMIT 1", (rid,)).fetchone()
        out.append({"run": rid, "name": s["run"]["name"], "variant": v["name"], "prompt_version": v["prompt_version"],
                    "mode": s["run"]["mode"], "metrics": s["metrics"], "gate": g["outcome"] if g else None})
    return _clean(out)


@app.get("/api/datasets")
def datasets():
    return [dict(r) for r in conn().execute("SELECT id, name, version_hash, n_cases, created_at FROM datasets ORDER BY id")]


@app.get("/api/datasets/{dataset_id}")
def dataset(dataset_id: int):
    c = conn()
    d = c.execute("SELECT * FROM datasets WHERE id=?", (dataset_id,)).fetchone()
    if d is None:
        raise HTTPException(404, "dataset not found")
    cases = []
    for r in c.execute("SELECT * FROM cases WHERE dataset_id=? ORDER BY external_id", (dataset_id,)):
        x = db.case_row(r)
        x["gold_refs"] = x["gold_refs"]["refs"]
        cases.append(x)
    return {**{k: d[k] for k in ("id", "name", "version_hash", "n_cases", "created_at")}, "meta": json.loads(d["meta_json"]), "cases": cases}


@app.get("/api/review")
def review(run: str, metric: str = "accuracy", n: int = 20):
    c = conn()
    _run_or_404(c, run)
    q = calibrate.review_queue(c, run, metric, n)
    return [{"result_id": i["result"]["id"], "case": i["case"]["external_id"], "input": i["case"]["input"],
             "reference": i["case"]["reference"], "key_facts": i["case"]["key_facts"], "output": i["result"]["output"],
             "context": i["result"]["context"]} for i in q]


class LabelIn(BaseModel):
    result_id: int
    metric: str
    verdict: str
    labeller: str = "human"
    note: str | None = None


@app.get("/api/labels")
def labels(metric: str | None = None):
    q = "SELECT l.*, c.external_id FROM labels l JOIN results r ON r.id=l.result_id JOIN cases c ON c.id=r.case_id"
    rows = conn().execute(q + (" WHERE l.metric=?" if metric else "") + " ORDER BY l.id", (metric,) if metric else ())
    return [dict(r) for r in rows]


@app.post("/api/labels")
def add_label(body: LabelIn):
    c = conn()
    if c.execute("SELECT 1 FROM results WHERE id=?", (body.result_id,)).fetchone() is None:
        raise HTTPException(404, "result not found")
    try:
        calibrate.add_label(c, body.result_id, body.metric, body.verdict, body.labeller, body.note)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return {"ok": True}


@app.get("/api/calibration")
def calibration():
    return _clean(calibrate.latest(conn()))


# The demo bot is reachable over real HTTP too, for anyone who wants to point another tool at it.
from demo_bot.app import app as demo_bot_app  # noqa: E402

app.mount("/demo-bot", demo_bot_app)

if config.WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=config.WEB_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        return FileResponse(config.WEB_DIST / "index.html")
