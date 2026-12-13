"""The only module that talks to Claude. Two implementations behind the same functions:
live (anthropic SDK, chosen when credentials exist) and offline (deterministic stand-ins in offline.py).

Rules applied here (claude-api skill, verified against the installed anthropic 2.x source):
- no temperature/top_p/top_k (400 on current models); effort set explicitly via output_config
- no prefill, no forced tool_choice; judges use structured outputs via messages.parse(output_format=Model)
- stop_reason checked on every call; response.model asserted equal to the model asked for
- usage recorded per call (input, output, cache read, cache write)
- SDK retries disabled (max_retries=0): the runner retries with jittered backoff and counts attempts (H5)
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

import anthropic
import pydantic

from . import config, offline

_async_client: anthropic.AsyncAnthropic | None = None
_sync_client: anthropic.Anthropic | None = None


class LLMError(Exception):
    def __init__(self, cls: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.cls, self.retryable = cls, retryable


def set_clients(async_client=None, sync_client=None) -> None:
    """Tests inject clients built on a stubbed transport."""
    global _async_client, _sync_client
    _async_client, _sync_client = async_client, sync_client


def _aclient() -> anthropic.AsyncAnthropic:
    global _async_client
    if _async_client is None:
        _async_client = anthropic.AsyncAnthropic(max_retries=0)
    return _async_client


def _sclient() -> anthropic.Anthropic:
    global _sync_client
    if _sync_client is None:
        _sync_client = anthropic.Anthropic()  # batch control-plane calls: SDK default retries are fine
    return _sync_client


def estimate_tokens(text: str) -> int:
    """Offline only: rough token count of the prompt the live call would send (chars/4)."""
    return max(1, len(text) // 4)


def usage_dict(u: Any) -> dict:
    return {"input_tokens": u.input_tokens or 0, "output_tokens": u.output_tokens or 0,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cache_write_tokens": getattr(u, "cache_creation_input_tokens", 0) or 0}


def _map_error(e: Exception) -> LLMError:
    # most specific first: APITimeoutError subclasses APIConnectionError
    if isinstance(e, anthropic.APITimeoutError):
        return LLMError("timeout", str(e), True)
    if isinstance(e, anthropic.APIConnectionError):
        return LLMError("connection", str(e), True)
    if isinstance(e, anthropic.RateLimitError):
        return LLMError("rate_limit", str(e), True)
    if isinstance(e, anthropic.InternalServerError):
        return LLMError("server_error", str(e), True)
    if isinstance(e, anthropic.APIStatusError):
        return LLMError("http_status", f"{e.status_code}: {e.message}", e.status_code in (408, 409, 429) or e.status_code >= 500)
    return LLMError("sdk_error", repr(e))


def _system(text: str) -> list[dict]:
    # stable prefix (prompt / rubric) first, marked for caching; the per-case text goes last
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def render_bot_user(question: str, passages: list[dict]) -> str:
    docs = "\n".join(f'<document id="{p["id"]}" title="{p["title"]}">\n{p["text"]}\n</document>' for p in passages)
    return f"<documents>\n{docs}\n</documents>\n\nCustomer question: {question}"


async def generate(*, model: str, prompt_id: str, system_text: str, question: str, passages: list[dict]) -> dict:
    """One chatbot answer. Returns {text, stop_reason, model, usage, mode[, meta]}."""
    user = render_bot_user(question, passages)
    if config.mode() == "offline":
        out = offline.standin_generate(question, passages, prompt_id, system_text, model)
        delay = offline.standin_latency_s(out["text"], model) * config.STANDIN_LATENCY_SCALE
        if delay > 0:
            await asyncio.sleep(delay)
        usage = {"input_tokens": estimate_tokens(system_text + user), "output_tokens": estimate_tokens(out["text"]),
                 "cache_read_tokens": 0, "cache_write_tokens": 0}
        return {"text": out["text"], "stop_reason": out["stop_reason"], "model": f"standin:{model}",
                "usage": usage, "mode": "offline", "meta": out["meta"]}
    try:
        resp = await _aclient().messages.create(
            model=model, max_tokens=config.MAX_TOKENS, system=_system(system_text),
            messages=[{"role": "user", "content": user}], output_config={"effort": config.EFFORT})
    except Exception as e:  # noqa: BLE001 - mapped to a typed class, never swallowed
        raise _map_error(e) from e
    text = "".join(b.text for b in resp.content if b.type == "text")
    return {"text": text, "stop_reason": resp.stop_reason, "model": resp.model, "usage": usage_dict(resp.usage),
            "mode": "live"}


# ----------------------------------------------------------------------------------------------- judges

class Claim(pydantic.BaseModel):
    claim: str
    supported: bool


class Verdict(pydantic.BaseModel):
    """Structured judge output (J2). No numeric/length constraints: the schema limits forbid them."""
    verdict: Literal["pass", "fail", "na"]
    reasoning: str
    evidence: list[str]


class ClaimVerdict(Verdict):
    claims: list[Claim]


def _check_verdict(d: dict) -> dict:
    if d.get("verdict") not in ("pass", "fail", "na"):
        raise LLMError("judge_unparseable", f"verdict must be pass/fail/na, got {d.get('verdict')!r}")
    return d


async def judge(*, metric: str, model: str, rubric_text: str, user_text: str, case: dict, output: str,
                context: list[str]) -> dict:
    """One judge call for one metric on one result (J1). Returns {parsed, usage, model, mode}."""
    schema = ClaimVerdict if metric in ("faithfulness", "hallucination") else Verdict
    if config.mode() == "offline":
        parsed = offline.standin_judge(metric, case, output, context)
        usage = {"input_tokens": estimate_tokens(rubric_text + user_text),
                 "output_tokens": estimate_tokens(json.dumps(parsed)), "cache_read_tokens": 0, "cache_write_tokens": 0}
        return {"parsed": parsed, "usage": usage, "model": f"standin:{model}", "mode": "offline"}
    try:
        resp = await _aclient().messages.parse(
            model=model, max_tokens=config.MAX_TOKENS, system=_system(rubric_text),
            messages=[{"role": "user", "content": user_text}], output_format=schema,
            output_config={"effort": config.JUDGE_EFFORT})
    except pydantic.ValidationError as e:
        raise LLMError("judge_unparseable", str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise _map_error(e) from e
    if resp.stop_reason != "end_turn":
        raise LLMError(f"judge_{resp.stop_reason}", f"judge stopped with {resp.stop_reason}")
    if resp.model != model:
        raise LLMError("model_mismatch", f"asked for {model}, served by {resp.model}")
    if resp.parsed_output is None:
        raise LLMError("judge_unparseable", "no parsed output")
    return {"parsed": _check_verdict(resp.parsed_output.model_dump()), "usage": usage_dict(resp.usage),
            "model": resp.model, "mode": "live"}


def batch_request(custom_id: str, *, metric: str, model: str, rubric_text: str, user_text: str) -> dict:
    schema = ClaimVerdict if metric in ("faithfulness", "hallucination") else Verdict
    return {"custom_id": custom_id, "params": {
        "model": model, "max_tokens": config.MAX_TOKENS, "system": _system(rubric_text),
        "messages": [{"role": "user", "content": user_text}],
        "output_config": {"effort": config.JUDGE_EFFORT,
                          "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}}}}


def batch_submit(requests: list[dict]) -> str:
    """Message Batches: half price, asynchronous, results in any order keyed by custom_id."""
    return _sclient().messages.batches.create(requests=requests).id


def batch_collect(batch_id: str, expected_model: str) -> dict[str, dict] | None:
    """None while the batch is still processing; else {custom_id: {parsed, usage, model} | {error_cls, error}}."""
    client = _sclient()
    if client.messages.batches.retrieve(batch_id).processing_status != "ended":
        return None
    out: dict[str, dict] = {}
    for item in client.messages.batches.results(batch_id):
        r = item.result
        if r.type != "succeeded":
            out[item.custom_id] = {"error_cls": f"batch_{r.type}", "error": str(getattr(r, "error", r.type))}
            continue
        msg = r.message
        if msg.stop_reason != "end_turn":
            out[item.custom_id] = {"error_cls": f"judge_{msg.stop_reason}", "error": f"stopped with {msg.stop_reason}"}
            continue
        if msg.model != expected_model:
            out[item.custom_id] = {"error_cls": "model_mismatch", "error": f"served by {msg.model}"}
            continue
        try:
            text = next(b.text for b in msg.content if b.type == "text")
            parsed = _check_verdict(json.loads(text))
        except (StopIteration, json.JSONDecodeError, LLMError) as e:
            out[item.custom_id] = {"error_cls": "judge_unparseable", "error": repr(e)}
            continue
        out[item.custom_id] = {"parsed": parsed, "usage": usage_dict(msg.usage), "model": msg.model}
    return out
