"""Demo FAQ bot for Acme Supplies Ltd: keyword retrieval over data/docs, then one model call with a versioned prompt.

The bot does not know it is being evaluated: it receives a question and returns an answer plus the passages it used.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache

from evalbench import config, llm
from evalbench.text import content_tokens, sha256

TOP_K = 3


@lru_cache(maxsize=1)
def load_docs() -> tuple[dict, ...]:
    docs = []
    for path in sorted((config.DATA_DIR / "docs").glob("*.md")):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        title = lines[0].lstrip("# ").strip()
        line = next((ln.split(":", 1)[1].strip() for ln in lines if ln.startswith("Product line:")), "")
        docs.append({"id": path.stem, "title": title, "subject": f"{title} {line}", "text": text,
                     "tokens": content_tokens(text)})
    if not docs:
        raise RuntimeError(f"no documents in {config.DATA_DIR / 'docs'}; run scripts/generate_placeholder_data.py")
    return tuple(docs)


@lru_cache(maxsize=1)
def _idf() -> dict[str, float]:
    docs = load_docs()
    df: dict[str, int] = {}
    for d in docs:
        for t in d["tokens"]:
            df[t] = df.get(t, 0) + 1
    return {t: math.log((len(docs) + 1) / (n + 0.5)) for t, n in df.items()}


def retrieve(question: str, k: int = TOP_K) -> list[dict]:
    """IDF-weighted term overlap; ties broken by document id (deterministic, H14)."""
    q, idf = content_tokens(question), _idf()
    scored = sorted(load_docs(), key=lambda d: (-sum(idf.get(t, 0) for t in q & d["tokens"]), d["id"]))
    return [{"id": d["id"], "title": d["title"], "subject": d["subject"], "text": d["text"]} for d in scored[:k]]


@lru_cache(maxsize=8)
def load_prompt(version: str) -> str:
    path = config.PROMPTS_DIR / f"{version}.md"
    # The version comes from the request body: a plain name only, never a path.
    if not re.fullmatch(r"[A-Za-z0-9_-]+", version) or not path.exists():
        raise FileNotFoundError(f"unknown prompt version {version!r}")
    return path.read_text(encoding="utf-8")


async def answer(question: str, prompt_version: str, model: str) -> dict:
    system_text = load_prompt(prompt_version)
    passages = retrieve(question)
    gen = await llm.generate(model=model, prompt_id=prompt_version, system_text=system_text, question=question,
                             passages=passages)
    return {"answer": gen["text"], "stop_reason": gen["stop_reason"], "model": gen["model"], "usage": gen["usage"],
            "mode": gen["mode"], "prompt_version": prompt_version, "prompt_hash": sha256(system_text)[:12],
            "context": [{"id": p["id"], "title": p["title"], "text": p["text"]} for p in passages],
            "_meta": gen.get("meta")}
