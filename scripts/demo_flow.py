"""The whole evalbench flow from the CLI, start to finish, with every exit code checked.

  uv run python scripts/demo_flow.py --fresh

 1 generate the placeholder dataset, docs and labels      7 smoke suite on prompt v1, v2, v3
 2 dataset audit + harness selftest                       8 pin v2 as baseline; a fresh v2 candidate passes the
 3 run all 300 cases x 2 reps on Model A (dry run first)    gate (exit 0) and v3 fails it (exit 1)
 4 grade: the five-metric panel                           9 static HTML report (offline banner when offline)
 5 Model B full run, import labels, calibrate the judges
 6 compare Model A vs B, and prompt v1 vs v2
Uses the DB in EVALBENCH_DB (default evalbench.db); --fresh deletes it first.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FULL_BUDGET = "25"  # a full run (600 SUT calls + ~2,500 judge calls) needs more than the $5 default cap


def sh(*args: str, expect: int = 0) -> None:
    cmd = [sys.executable, *args]
    print(f"\n$ {' '.join(['python', *args])}", flush=True)
    code = subprocess.call(cmd, cwd=ROOT)
    if code != expect:
        sys.exit(f"FLOW FAILED: exit code {code}, expected {expect}")
    if expect:
        print(f"(exit code {code}, as expected)")


def ev(*args: str, expect: int = 0) -> None:
    sh("-m", "evalbench", *args, expect=expect)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="delete the database first")
    ap.add_argument("--out", default="reports/report.html")
    a = ap.parse_args()
    db = Path(os.environ.get("EVALBENCH_DB", ROOT / "evalbench.db"))
    if db.exists():
        if not a.fresh:
            sys.exit(f"{db} exists; pass --fresh to delete it, or set EVALBENCH_DB to another file")
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
    os.environ.setdefault("PYTHONUTF8", "1")

    sh("scripts/generate_placeholder_data.py")                                                         # 1
    ev("dataset", "audit", "faq_v1")                                                                    # 2
    ev("selftest")
    ev("run", "--suite", "full", "--variant", "variants/bot_v2_opus.yaml", "--name", "full-A",          # 3
       "--budget", FULL_BUDGET)
    ev("grade", "full-A")                                                                               # 4
    ev("run", "--suite", "full", "--variant", "variants/bot_v2_haiku.yaml", "--name", "full-B",         # 5
       "--budget", FULL_BUDGET)
    ev("grade", "full-B")
    ev("label", "import", "data/labels/human_labels.jsonl", "--run", "full-B")
    ev("calibrate")
    ev("compare", "full-A", "full-B")                                                                   # 6
    for v in ("v1", "v2", "v3"):                                                                        # 7
        ev("run", "--suite", "smoke", "--variant", f"variants/bot_{v}_opus.yaml", "--name", f"smoke-{v}", "--no-dry-run")
        ev("grade", f"smoke-{v}")
    ev("compare", "smoke-v1", "smoke-v2")
    ev("baseline", "set", "smoke-v2")                                                                   # 8
    ev("run", "--suite", "smoke", "--variant", "variants/candidate.yaml", "--name", "candidate-v2", "--no-dry-run")
    ev("grade", "candidate-v2")
    ev("gate", "candidate-v2", expect=0)
    ev("gate", "smoke-v3", expect=1)
    Path(ROOT / a.out).parent.mkdir(parents=True, exist_ok=True)                                        # 9
    ev("report", "smoke-v3", "full-B", "--out", a.out, "--compare", "full-A:full-B", "--compare", "smoke-v1:smoke-v2",
       "--compare", "smoke-v2:smoke-v3", "--timeline", "smoke-v1,smoke-v2,smoke-v3")
    print(f"\nFLOW COMPLETE. Report: {a.out}. Dashboard: uv run evalbench serve  (http://127.0.0.1:8105)")


if __name__ == "__main__":
    main()
