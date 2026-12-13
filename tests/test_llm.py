"""The live Claude adapter, tested against a stubbed HTTP transport (no network, no key): what we send and how
we read what comes back."""
import asyncio
import json

import anthropic
import httpx2
import pytest

from evalbench import config, llm

MODEL = config.MODEL


def _msg(text, *, model=MODEL, stop_reason="end_turn"):
    return {"id": "msg_1", "type": "message", "role": "assistant", "model": model, "stop_reason": stop_reason,
            "stop_sequence": None, "content": [{"type": "text", "text": text}] if text else [],
            "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 7}}


@pytest.fixture
def live(monkeypatch):
    """Live mode with clients whose transport records each request and replies from a queue."""
    monkeypatch.setenv("EVALBENCH_MODE", "live")
    sent, replies = [], []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        status, body = replies.pop(0)
        if isinstance(body, str):
            return httpx2.Response(status, content=body.encode(), headers={"content-type": "application/binary"})
        return httpx2.Response(status, json=body)

    transport = httpx2.MockTransport(handler)
    llm.set_clients(anthropic.AsyncAnthropic(api_key="test-key", max_retries=0, http_client=httpx2.AsyncClient(transport=transport)),
                    anthropic.Anthropic(api_key="test-key", max_retries=0, http_client=httpx2.Client(transport=transport)))
    yield sent, replies
    llm.set_clients(None, None)


def test_generate_request_shape_and_usage(live):
    sent, replies = live
    replies.append((200, _msg("Returns are accepted within 30 days.")))
    out = asyncio.run(llm.generate(model=MODEL, prompt_id="v2", system_text="SYSTEM PROMPT", question="How long?",
                                   passages=[{"id": "d1", "title": "T", "text": "Returns within 30 days."}]))
    body = json.loads(sent[0].content)
    assert sent[0].url.path == "/v1/messages"
    assert body["model"] == MODEL and body["max_tokens"] == config.MAX_TOKENS
    assert body["output_config"] == {"effort": config.EFFORT}
    assert not {"temperature", "top_p", "top_k", "thinking", "tool_choice"} & body.keys()
    assert body["system"] == [{"type": "text", "text": "SYSTEM PROMPT", "cache_control": {"type": "ephemeral"}}]
    assert body["messages"][-1]["role"] == "user"  # no assistant prefill
    assert "How long?" in body["messages"][0]["content"] and '<document id="d1"' in body["messages"][0]["content"]
    assert out == {"text": "Returns are accepted within 30 days.", "stop_reason": "end_turn", "model": MODEL, "mode": "live",
                   "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_tokens": 100, "cache_write_tokens": 7}}


def test_generate_refusal_and_truncation_are_reported_not_hidden(live):
    _, replies = live
    replies += [(200, _msg("", stop_reason="refusal")), (200, _msg("partial", stop_reason="max_tokens"))]
    r1 = asyncio.run(llm.generate(model=MODEL, prompt_id="v2", system_text="s", question="q", passages=[]))
    r2 = asyncio.run(llm.generate(model=MODEL, prompt_id="v2", system_text="s", question="q", passages=[]))
    assert (r1["stop_reason"], r1["text"]) == ("refusal", "")
    assert (r2["stop_reason"], r2["text"]) == ("max_tokens", "partial")


@pytest.mark.parametrize("status,cls,retryable", [(429, "rate_limit", True), (529, "server_error", True),
                                                  (500, "server_error", True), (400, "http_status", False)])
def test_errors_map_to_typed_classes(live, status, cls, retryable):
    _, replies = live
    replies.append((status, {"type": "error", "error": {"type": "x", "message": "boom"}}))
    with pytest.raises(llm.LLMError) as e:
        asyncio.run(llm.generate(model=MODEL, prompt_id="v2", system_text="s", question="q", passages=[]))
    assert (e.value.cls, e.value.retryable) == (cls, retryable)


def test_judge_uses_structured_output_and_parses(live):
    sent, replies = live
    replies.append((200, _msg(json.dumps({"verdict": "fail", "reasoning": "wrong number", "evidence": ["45 days"]}),
                              model=config.JUDGE_MODEL)))
    out = asyncio.run(llm.judge(metric="accuracy", model=config.JUDGE_MODEL, rubric_text="RUBRIC", user_text="CASE",
                                case={}, output="x", context=[]))
    body = json.loads(sent[0].content)
    fmt = body["output_config"]["format"]
    assert body["output_config"]["effort"] == config.JUDGE_EFFORT and fmt["type"] == "json_schema"
    assert fmt["schema"]["properties"]["verdict"]["enum"] == ["pass", "fail", "na"]
    assert fmt["schema"]["additionalProperties"] is False
    assert body["system"][0]["text"] == "RUBRIC" and body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in body
    assert out["parsed"] == {"verdict": "fail", "reasoning": "wrong number", "evidence": ["45 days"]}
    assert out["usage"]["cache_read_tokens"] == 100


def test_judge_rejects_wrong_model_and_non_end_turn(live):
    _, replies = live
    ok = json.dumps({"verdict": "pass", "reasoning": "r", "evidence": []})
    replies += [(200, _msg(ok, model="some-other-model")), (200, _msg(ok, model=config.JUDGE_MODEL, stop_reason="max_tokens"))]
    for cls in ("model_mismatch", "judge_max_tokens"):
        with pytest.raises(llm.LLMError) as e:
            asyncio.run(llm.judge(metric="relevance", model=config.JUDGE_MODEL, rubric_text="r", user_text="u",
                                  case={}, output="x", context=[]))
        assert e.value.cls == cls


def test_batch_request_shape_and_results_keyed_by_custom_id(live):
    sent, replies = live
    req = llm.batch_request("g3-r17", metric="faithfulness", model=config.JUDGE_MODEL, rubric_text="R", user_text="U")
    assert req["custom_id"] == "g3-r17" and set(req["params"]) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert "claims" in req["params"]["output_config"]["format"]["schema"]["properties"]
    batch = {"id": "msgbatch_1", "type": "message_batch", "processing_status": "in_progress", "created_at": "2026-12-11T00:00:00Z",
             "expires_at": "2026-12-12T00:00:00Z", "request_counts": {"processing": 2, "succeeded": 0, "errored": 0,
                                                                      "canceled": 0, "expired": 0}, "results_url": None}
    good = json.dumps({"verdict": "pass", "reasoning": "ok", "evidence": [], "claims": [{"claim": "c", "supported": True}]})
    lines = "\n".join(json.dumps(x) for x in [
        {"custom_id": "b", "result": {"type": "errored", "error": {"type": "error", "error": {"type": "overloaded_error", "message": "o"}}}},
        {"custom_id": "a", "result": {"type": "succeeded", "message": _msg(good, model=config.JUDGE_MODEL)}}])
    ended = {**batch, "processing_status": "ended", "results_url": "https://api.anthropic.com/v1/messages/batches/msgbatch_1/results"}
    replies += [(200, batch), (200, batch), (200, ended), (200, ended), (200, lines)]
    assert llm.batch_submit([req]) == "msgbatch_1"
    assert json.loads(sent[0].content)["requests"][0]["custom_id"] == "g3-r17"
    assert llm.batch_collect("msgbatch_1", config.JUDGE_MODEL) is None  # still processing
    res = llm.batch_collect("msgbatch_1", config.JUDGE_MODEL)
    assert res["a"]["parsed"]["verdict"] == "pass" and res["a"]["usage"]["input_tokens"] == 120
    assert res["b"]["error_cls"] == "batch_errored"


def test_offline_mode_is_marked(monkeypatch):
    monkeypatch.setenv("EVALBENCH_MODE", "offline")
    monkeypatch.setattr(config, "STANDIN_LATENCY_SCALE", 0.0)
    out = asyncio.run(llm.generate(model=MODEL, prompt_id="v2", system_text="s", question="How long is the warranty on desks?",
                                   passages=[]))
    assert out["mode"] == "offline" and out["model"] == f"standin:{MODEL}"
