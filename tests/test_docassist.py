"""HTTP target adapter for docassist, tested against the local stub that follows docassist's contract in its offline
mode (served model offline-extractive). The real service is verified by hand (README), never required by tests."""
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest
import yaml

from evalbench import db, runner, suite
from evalbench.cli import main
from evalbench.sut import HttpSUT, SutError

ROOT = Path(__file__).resolve().parent.parent
STUB_URL = "http://127.0.0.1:8115"


def _variant_copy(tmp_path, name: str) -> str:
    """The shipped docassist variant, pointed at the stub instead of 8101."""
    v = yaml.safe_load((ROOT / "variants" / name).read_text(encoding="utf-8"))
    v["url"] = f"{STUB_URL}/api/query"
    p = tmp_path / name
    p.write_text(yaml.safe_dump(v), encoding="utf-8")
    return str(p)


def _sut():
    from tests.stub_docassist import app
    cfg = yaml.safe_load((ROOT / "variants" / "docassist_01_offline.yaml").read_text(encoding="utf-8"))
    s = HttpSUT(cfg, timeout_s=10)
    s.client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://stub")
    s.path = "/api/query"
    return s


def _call(q):
    async def go():
        s = _sut()
        try:
            return await s.call(q)
        finally:
            await s.aclose()
    return asyncio.run(go())


def test_adapter_maps_contract_fields():
    r = _call("How long is the warranty on printer paper?")
    assert "printer paper" in r.output and r.model_served == "offline-extractive" and r.stop_reason == "end_turn"
    assert {"chunk_id", "document_id", "document", "page", "section", "text", "sent", "scores"} <= r.context[0].keys()
    assert r.trace["request"] == {"question": "How long is the warranty on printer paper?", "mode": "hybrid"}
    assert r.trace["response"]["mode"] == "offline"  # the target's own mode is kept in every trace


@pytest.mark.parametrize("q", ["STUB-429 please", "STUB-500 please"])
def test_adapter_classifies_http_errors(q):
    with pytest.raises(SutError) as e:
        _call(q)
    assert e.value.cls == "http_status" and e.value.retryable is True


@pytest.fixture
def stub_server():
    env = {**os.environ, "EVALBENCH_MODE": "offline", "EVALBENCH_STANDIN_LATENCY_SCALE": "0"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "tests.stub_docassist:app", "--host", "127.0.0.1",
                             "--port", "8115", "--log-level", "warning"], cwd=ROOT, env=env)
    try:
        for _ in range(100):
            try:
                if httpx2.get(f"{STUB_URL}/health", timeout=1).status_code == 200:
                    break
            except httpx2.TransportError:
                time.sleep(0.2)
        else:
            raise AssertionError("stub did not start")
        yield
    finally:
        proc.kill()  # by PID
        proc.wait(timeout=30)


def test_offline_docassist_over_real_http(stub_server, tmp_path, monkeypatch, capsys):
    """Against an offline docassist: the live variant is refused by the served-model check (never scored as Claude);
    the offline variant runs, records the served model and is marked as an offline target everywhere."""
    from evalbench import config
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "d.db")
    load = subprocess.run([sys.executable, "scripts/load_docassist.py", "--url", STUB_URL], cwd=ROOT, capture_output=True,
                          text=True, timeout=120)
    assert load.returncode == 0 and "31 accepted" in load.stdout, load.stdout + load.stderr

    assert main(["run", "--suite", "smoke", "--variant", _variant_copy(tmp_path, "docassist_01.yaml"), "--name", "live",
                 "--limit", "4", "--reps", "1", "--no-dry-run"]) == 0
    conn = db.connect(tmp_path / "d.db")
    live = db.get_run(conn, "live")
    assert conn.execute("SELECT COUNT(*) FROM results WHERE run_id=?", (live["id"],)).fetchone()[0] == 0
    assert {r[0] for r in conn.execute("SELECT class FROM errors WHERE run_id=?", (live["id"],))} == {"model_mismatch"}
    assert live["target_mode"] == "live"

    capsys.readouterr()
    assert main(["run", "--suite", "smoke", "--variant", _variant_copy(tmp_path, "docassist_01_offline.yaml"),
                 "--name", "off", "--reps", "1", "--no-dry-run"]) == 0
    assert main(["grade", "off"]) == 0
    out = capsys.readouterr().out
    off = db.get_run(conn, "off")
    assert off["target_mode"] == "offline" and "OFFLINE TARGET" in out and "offline mode, offline target" in out
    assert "served by: offline-extractive" in out
    assert conn.execute("SELECT COUNT(*), COUNT(DISTINCT model_served) FROM results WHERE run_id=?", (off["id"],)).fetchone()[:] == (60, 1)
    assert conn.execute("SELECT COUNT(*) FROM errors WHERE run_id=?", (off["id"],)).fetchone()[0] == 0

    from evalbench import report
    page = report.build(conn, ["off"], [], [])
    assert 'id="offline-target"' in page and "offline mode, offline target" in page


def test_standin_judges_do_not_count_citations_as_claims():
    """docassist prefixes answers with source labels and ends them with [n] markers; those are not claims."""
    from evalbench import offline
    ctx = ["Unused printer paper can be returned within 60 days of delivery."]
    case = {"input": "How many days do I have to return printer paper?", "tags": ["single_fact"], "reference": ctx[0],
            "key_facts": ["60 days"], "answer_type": "closed"}
    out = "01-printer-paper.md, p. 1: Unused printer paper can be returned within 60 days of delivery. [1]"
    assert offline.standin_judge("faithfulness", case, out, ctx)["verdict"] == "pass"
    assert offline.standin_judge("hallucination", case, out, ctx)["verdict"] == "pass"
