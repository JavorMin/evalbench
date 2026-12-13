"""Upload evalbench's placeholder documents (data/docs/*.md) to a running docassist and wait until they are ingested.

  uv run python scripts/load_docassist.py [--url http://127.0.0.1:8101] [--timeout 900]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx2

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8101")
    ap.add_argument("--timeout", type=float, default=900, help="seconds to wait for ingestion")
    a = ap.parse_args()
    docs = sorted((ROOT / "data" / "docs").glob("*.md"))
    health = httpx2.get(f"{a.url}/health", timeout=10).json()
    print(f"docassist at {a.url}: llm_mode={health.get('llm_mode')} model={health.get('model')} "
          f"documents_ready={health.get('documents_ready')}")
    r = httpx2.post(f"{a.url}/api/documents", timeout=300,
                    files=[("files", (p.name, p.read_bytes(), "text/markdown")) for p in docs])
    if r.status_code != 202:
        print(f"upload failed: HTTP {r.status_code} {r.text[:300]}")
        return 1
    body = r.json()
    ids = {d["id"] for d in body["documents"]}
    print(f"uploaded {len(docs)} files: {len(ids)} accepted "
          f"({sum(bool(d.get('duplicate')) for d in body['documents'])} already present), {len(body['errors'])} rejected")
    deadline = time.time() + a.timeout
    while True:
        status = {d["id"]: d["status"] for d in httpx2.get(f"{a.url}/api/documents", timeout=30).json() if d["id"] in ids}
        done = {i: s for i, s in status.items() if s in ("ready", "failed")}
        if len(done) == len(ids):
            break
        if time.time() > deadline:
            print(f"timed out: {len(done)}/{len(ids)} documents finished ingesting")
            return 1
        time.sleep(2)
    failed = sum(s == "failed" for s in done.values())
    health = httpx2.get(f"{a.url}/health", timeout=10).json()
    print(f"ingested: {len(ids) - failed} ready, {failed} failed; health documents_ready={health.get('documents_ready')} "
          f"chunks={health.get('chunks')}")
    return 1 if failed or body["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
