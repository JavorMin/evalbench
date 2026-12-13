"""All tunables in one place. Every value can be overridden by an environment variable (or .env)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    # ponytail: 6-line .env reader instead of python-dotenv; no quoting/escapes support.
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

# The one model value. Model B (the comparison model) and the judge default to their own values.
MODEL = os.environ.get("EVALBENCH_MODEL", "claude-opus-5-5")
MODEL_B = os.environ.get("EVALBENCH_MODEL_B", "claude-haiku-5-5")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", MODEL)
EFFORT = os.environ.get("EVALBENCH_EFFORT", "medium")  # Opus 5.5 default is medium; set explicitly
JUDGE_EFFORT = os.environ.get("JUDGE_EFFORT", "medium")
MAX_TOKENS = 16000

RUN_CONCURRENCY = int(os.environ.get("RUN_CONCURRENCY", "8"))
CASE_TIMEOUT_S = float(os.environ.get("CASE_TIMEOUT_S", "120"))
RUN_BUDGET_USD = float(os.environ.get("RUN_BUDGET_USD", "5"))
MAX_ATTEMPTS = int(os.environ.get("EVALBENCH_MAX_ATTEMPTS", "3"))
DRY_RUN_CASES = 10
SEED = 20261210

DB_PATH = Path(os.environ.get("EVALBENCH_DB", ROOT / "evalbench.db"))
DATA_DIR = Path(os.environ.get("EVALBENCH_DATA", ROOT / "data"))
RUBRICS_DIR = ROOT / "evalbench" / "rubrics"
PROMPTS_DIR = ROOT / "demo_bot" / "prompts"
WEB_DIST = ROOT / "web" / "dist"

# Offline stand-in latency multiplier (1.0 = simulated model latency, 0 = no sleep; tests use 0).
STANDIN_LATENCY_SCALE = float(os.environ.get("EVALBENCH_STANDIN_LATENCY_SCALE", "1.0"))

# List prices per million tokens: input, output, cache read, cache write (5 min).
# Cached from the claude-api skill on 2026-11-03; verify at platform.claude.com/pricing before trusting a bill.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
BATCH_DISCOUNT = 0.5


def mode() -> str:
    """'live' when credentials are configured, else 'offline'. EVALBENCH_MODE forces either."""
    forced = os.environ.get("EVALBENCH_MODE", "").strip().lower()
    if forced in ("live", "offline"):
        return forced
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    return "live" if has_key else "offline"


def resolve_model(name: str) -> str:
    return {"$MODEL": MODEL, "$MODEL_B": MODEL_B, "$JUDGE_MODEL": JUDGE_MODEL}.get(name, name)


def cost_usd(model: str, usage: dict, batch: bool = False) -> float:
    """Cost from recorded tokens and the row's model. Unknown model -> 0.0 (caller records why)."""
    base = model.removeprefix("standin:")
    if base not in PRICES:
        return 0.0
    p_in, p_out, p_cr, p_cw = PRICES[base]
    c = (usage.get("input_tokens", 0) * p_in + usage.get("output_tokens", 0) * p_out
         + usage.get("cache_read_tokens", 0) * p_cr + usage.get("cache_write_tokens", 0) * p_cw) / 1e6
    return c * (BATCH_DISCOUNT if batch else 1.0)
