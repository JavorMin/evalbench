"""HTTP endpoint of the demo bot. The harness calls this like any other chatbot (H3: call the real thing)."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from evalbench import config
from evalbench.llm import LLMError

from . import engine

app = FastAPI(title="Acme Supplies demo FAQ bot")


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    prompt_version: str = "v2"
    model: str = "$MODEL"


@app.get("/health")
def health() -> dict:
    return {"ok": True, "mode": config.mode(), "documents": len(engine.load_docs())}


@app.post("/ask")
async def ask(body: Ask) -> dict:
    try:
        out = await engine.answer(body.question, body.prompt_version, config.resolve_model(body.model))
    except FileNotFoundError as e:
        raise HTTPException(400, str(e)) from e
    except LLMError as e:
        raise HTTPException(503 if e.retryable else 502, f"{e.cls}: {e}") from e
    out.pop("_meta", None)  # stand-in internals never leave the bot
    return out
