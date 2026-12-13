"""Systems under test. Each adapter turns one question into a normalized response or raises SutError.

http    POSTs to the bot's real endpoint (H3). `inproc://demo_bot/...` calls the bundled demo bot's FastAPI app
        in-process through an ASGI transport (same code path, no port needed). Request body is a template;
        the response is mapped with simple paths like `retrieved[].text`.
prompt  a bare system prompt + model, no retrieval (for raw model/prompt comparisons).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx2

from . import config, llm


class SutError(Exception):
    def __init__(self, cls: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.cls, self.retryable = cls, retryable


@dataclass
class SutResponse:
    output: str
    context: list[dict]
    model_served: str | None
    stop_reason: str | None
    usage: dict
    cost_usd: float | None = None
    refused: bool = False
    trace: dict = field(default_factory=dict)


def extract(obj, path: str):
    """'a.b' -> obj['a']['b'];  'items[].text' -> [i['text'] for i in obj['items']]. Missing -> None."""
    if not path:
        return None
    head, _, rest = path.partition(".")
    if head.endswith("[]"):
        items = obj.get(head[:-2]) if isinstance(obj, dict) else None
        if items is None:
            return None
        return [extract(i, rest) if rest else i for i in items]
    val = obj.get(head) if isinstance(obj, dict) else None
    return extract(val, rest) if rest and val is not None else val


def render(template, **values):
    if isinstance(template, str):
        return template.format(**values) if "{" in template else template
    if isinstance(template, dict):
        return {k: render(v, **values) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, **values) for v in template]
    return template


class HttpSUT:
    def __init__(self, cfg: dict, timeout_s: float = config.CASE_TIMEOUT_S):
        self.cfg = cfg
        url = cfg["url"]
        if url.startswith("inproc://"):
            from demo_bot.app import app  # the bundled demo bot, called through its real HTTP handler
            self.client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://demo-bot",
                                             timeout=timeout_s)
            self.path = "/" + url.removeprefix("inproc://").split("/", 1)[1]
        else:
            self.client = httpx2.AsyncClient(timeout=timeout_s, headers=cfg.get("headers") or {})
            self.path = url
        self.mapping = {"answer": "answer", "context": "context", "model": "model", "stop_reason": "stop_reason",
                        "usage": "usage", "cost_usd": None, "refused": None, **(cfg.get("response") or {})}

    async def call(self, question: str) -> SutResponse:
        body = render(self.cfg.get("request", {"question": "{question}"}), question=question,
                      model=self.cfg.get("model") or "", prompt_version=self.cfg.get("prompt_version") or "")
        try:
            r = await self.client.post(self.path, json=body)
        except httpx2.TimeoutException as e:
            raise SutError("timeout", f"HTTP timeout: {e!r}", True) from e
        except httpx2.TransportError as e:
            raise SutError("connection", f"transport error: {e!r}", True) from e
        if r.status_code == 429 or r.status_code >= 500:
            raise SutError("http_status", f"HTTP {r.status_code}: {r.text[:300]}", True)
        if r.status_code >= 400:
            raise SutError("http_status", f"HTTP {r.status_code}: {r.text[:300]}", False)
        try:
            data = r.json()
            answer = extract(data, self.mapping["answer"])
            if not isinstance(answer, str):
                raise ValueError(f"answer at '{self.mapping['answer']}' is {type(answer).__name__}, not a string")
            ctx = extract(data, self.mapping["context"]) or []
            context = [c if isinstance(c, dict) else {"text": str(c)} for c in ctx]
            usage_raw = extract(data, self.mapping["usage"]) or {}
            usage = {"input_tokens": int(usage_raw.get("input_tokens", 0) or 0),
                     "output_tokens": int(usage_raw.get("output_tokens", 0) or 0),
                     "cache_read_tokens": int(usage_raw.get("cache_read_tokens", usage_raw.get("cache_read_input_tokens", 0)) or 0),
                     "cache_write_tokens": int(usage_raw.get("cache_write_tokens", usage_raw.get("cache_creation_input_tokens", 0)) or 0)}
            cost = extract(data, self.mapping["cost_usd"]) if self.mapping["cost_usd"] else None
            refused = bool(extract(data, self.mapping["refused"])) if self.mapping["refused"] else False
        except (ValueError, TypeError, AttributeError) as e:
            raise SutError("parse_error", f"unparseable SUT response: {e}", False) from e
        trace = {"request": body, "status_code": r.status_code,
                 "response": {k: v for k, v in data.items() if k not in ("context", "retrieved")}}
        return SutResponse(answer, context, extract(data, self.mapping["model"]), extract(data, self.mapping["stop_reason"]),
                           usage, float(cost) if cost is not None else None, refused, trace)

    async def aclose(self) -> None:
        await self.client.aclose()


class PromptSUT:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.system_text = (config.ROOT / cfg["prompt_file"]).read_text(encoding="utf-8")

    async def call(self, question: str) -> SutResponse:
        try:
            g = await llm.generate(model=self.cfg["model"], prompt_id=self.cfg.get("prompt_version", ""),
                                   system_text=self.system_text, question=question, passages=[])
        except llm.LLMError as e:
            raise SutError(e.cls, str(e), e.retryable) from e
        return SutResponse(g["text"], [], g["model"], g["stop_reason"], g["usage"],
                           trace={"request": {"question": question, "model": self.cfg["model"]}, "mode": g["mode"]})

    async def aclose(self) -> None:
        pass


def make_sut(cfg: dict):
    if cfg["sut_type"] == "http":
        return HttpSUT(cfg)
    if cfg["sut_type"] == "prompt":
        return PromptSUT(cfg)
    raise SystemExit(f"unknown sut_type {cfg['sut_type']!r}")
