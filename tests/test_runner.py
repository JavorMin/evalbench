"""Runner harness rules: infra failures never become model failures, retries are counted, the wall-clock
ceiling holds, and a killed run resumes without duplicates."""
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

from evalbench import config, db, runner, selftest, suite
from evalbench.sut import SutError, SutResponse

ROOT = Path(__file__).resolve().parent.parent
HANG_Q = "How long is the warranty on printer paper?"


def _ok(text="An answer."):
    return SutResponse(text, [], f"standin:{config.MODEL}", "end_turn",
                       {"input_tokens": 1, "output_tokens": 1, "cache_read_tokens": 0, "cache_write_tokens": 0})


class Flaky:
    """First call per question fails with a retryable 503, then answers; one question always hangs."""
    def __init__(self):
        self.seen = set()

    async def call(self, q):
        if q == HANG_Q:
            await asyncio.sleep(30)
        if q not in self.seen:
            self.seen.add(q)
            raise SutError("http_status", "HTTP 503", True)
        return _ok()

    async def aclose(self):
        pass


def test_retries_are_counted_and_timeout_goes_to_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(runner.asyncio, "sleep", _fast_sleep)  # skip backoff waits, keep the ceiling
    conn = db.connect(tmp_path / "r.db")
    run, variant = runner.create_or_resume(conn, name="t", dataset="faq_v1", variant_path="variants/bot_v2_opus.yaml",
                                           suite_name="full", reps=1, budget=1.0)
    all_cases = suite.cases_for(conn, run["dataset_id"], "full")
    cases = [c for c in all_cases if c["input"] != HANG_Q][:6]
    hang = next(c for c in all_cases if c["input"] == HANG_Q)
    st = asyncio.run(runner.execute(conn, run, variant, cases + [hang], timeout_s=1.0, sut=Flaky()))
    assert st["results"] == 6 and st["errors"] == 1
    assert {r[0] for r in conn.execute("SELECT attempts FROM results")} == {2}
    err = conn.execute("SELECT class, case_id FROM errors").fetchone()
    assert err["class"] == "timeout" and err["case_id"] == hang["id"]
    assert conn.execute("SELECT COUNT(*) FROM results WHERE case_id=?", (hang["id"],)).fetchone()[0] == 0


_real_sleep = asyncio.sleep


async def _fast_sleep(s):
    await _real_sleep(min(s, 0.01) if s < 5 else s)


def test_infra_errors_never_scored_selftest():
    out = asyncio.run(selftest.infra())
    assert out["ok"], out


def test_oracle_and_null_selftest():
    out = asyncio.run(selftest.oracle_and_null())
    assert all(v["rate"] >= 0.98 for v in out["oracle"].values()), out["oracle_failures"]
    assert all(n["ok"] for n in out["null"]), [n for n in out["null"] if not n["ok"]]


def test_kill_midway_then_resume_without_duplicates(tmp_path):
    env = {**os.environ, "EVALBENCH_DB": str(tmp_path / "k.db"), "EVALBENCH_MODE": "offline",
           "EVALBENCH_STANDIN_LATENCY_SCALE": "1.0", "PYTHONUTF8": "1"}
    cmd = [sys.executable, "-m", "evalbench", "run", "--suite", "smoke", "--variant", "variants/bot_v2_opus.yaml",
           "--name", "kill-me", "--no-dry-run", "--concurrency", "2"]
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        conn = db.connect(tmp_path / "k.db")
        deadline = time.time() + 60
        have = 0
        while time.time() < deadline and have < 10:
            time.sleep(0.2)
            try:
                have = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
            except Exception:  # noqa: BLE001 - schema may not exist yet
                have = 0
        assert proc.poll() is None, "run finished before it could be killed"
    finally:
        proc.kill()  # by PID (Popen handle), never by process name
        proc.wait(timeout=30)
    before = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
    assert 10 <= before < 120
    out = subprocess.run(cmd, cwd=ROOT, env={**env, "EVALBENCH_STANDIN_LATENCY_SCALE": "0"}, capture_output=True,
                         text=True, timeout=300)
    assert out.returncode == 0, out.stdout + out.stderr
    assert f"executed {120 - before} pairs" in out.stdout
    n, distinct = conn.execute("SELECT COUNT(*), COUNT(DISTINCT case_id || '-' || rep) FROM results").fetchone()
    assert n == distinct == 120
    assert conn.execute("SELECT status FROM runs").fetchone()[0] == "complete"
