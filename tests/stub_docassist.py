"""Local stand-in for docassist, following its contract as built (app/main.py), in its
offline mode (no key): served model "offline-extractive", response mode "offline".

  POST /api/query      in {question, conversation_id?, mode?: dense|hybrid|hybrid_rerank, top_k?}
                       out {answer, abstained, citations[...], retrieved[{chunk_id, document_id, document, page, section,
                            text, sent, scores}], usage, cost_usd, timings_ms, model, mode, stop_reason, ...}
  POST /api/documents  multipart field "files" -> 202 {documents: [...], errors: []}
  GET  /api/documents  [{id, filename, status, ...}]
  GET  /health         {status, llm_mode, model, documents_ready, chunks, ...}

Answers come from the bundled demo bot's retrieval (offline stand-in), so this needs no key. A question containing
"STUB-429" gets the demo guard's 429, "STUB-500" a server error, "STUB-SLOW" a 3 s delay.
Run:  uv run uvicorn tests.stub_docassist:app --port 8115
"""
import asyncio
import os
import re

os.environ.setdefault("EVALBENCH_MODE", "offline")

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from demo_bot import engine  # noqa: E402
from evalbench import config  # noqa: E402

MODEL = "offline-extractive"
app = FastAPI(title="docassist stub")
DOCS: list[dict] = []


class Query(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: int | None = None
    mode: str | None = Field(default=None, pattern="^(dense|hybrid|hybrid_rerank)$")
    top_k: int | None = Field(default=None, ge=1, le=20)


@app.get("/health")
def health():
    return {"status": "ok", "llm_mode": "offline", "model": MODEL, "retrieval_mode": "hybrid",
            "documents_ready": len(DOCS), "chunks": len(DOCS)}


@app.post("/api/documents", status_code=202)
async def upload(request: Request):
    # ponytail: counts multipart file parts by their filename header instead of parsing the form (no python-multipart)
    names = re.findall(rb'filename="([^"]+)"', await request.body())
    out = []
    for n in names:
        doc = {"id": len(DOCS) + 1, "filename": n.decode(), "status": "ready", "duplicate": False}
        DOCS.append(doc)
        out.append(doc)
    return {"documents": out, "errors": []}


@app.get("/api/documents")
def documents():
    return DOCS


@app.post("/api/query")
async def query(q: Query):
    if "STUB-429" in q.question:
        raise HTTPException(429, "demo guard: rate limit")
    if "STUB-500" in q.question:
        raise HTTPException(500, "internal error")
    if "STUB-SLOW" in q.question:
        await asyncio.sleep(3)
    r = await engine.answer(q.question, "v2", config.MODEL)
    ctx = r["context"][: q.top_k or 3]
    return {"answer": r["answer"], "abstained": r["_meta"]["kind"] == "abstain",
            "citations": [{"marker": f"[{i + 1}]", "document": c["title"], "page": 1, "quote": c["text"][:80]}
                          for i, c in enumerate(ctx[:1])],
            "retrieved": [{"chunk_id": i + 1, "document_id": i + 1, "document": c["title"], "page": 1, "section": c["title"],
                           "text": c["text"], "sent": True, "scores": {"dense": 0.5, "bm25": 1.0}} for i, c in enumerate(ctx)],
            "usage": {}, "cost_usd": 0.0, "timings_ms": {"retrieve": 1, "generate": 1}, "model": MODEL, "mode": "offline",
            "stop_reason": "end_turn", "prompt_version": "stub"}
