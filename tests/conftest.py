import os

import pytest

# Tests are deterministic and never call the API, even on a machine that has a key.
os.environ["EVALBENCH_MODE"] = "offline"
os.environ["EVALBENCH_STANDIN_LATENCY_SCALE"] = "0"

from evalbench import config  # noqa: E402
from evalbench.cli import main  # noqa: E402

config.STANDIN_LATENCY_SCALE = 0.0


@pytest.fixture(scope="session")
def flow_db(tmp_path_factory):
    """One small end-to-end world shared by the flow tests: smoke runs of v1/v2/v3 (Model A) and v2 on Model B,
    graded, v2 pinned as baseline, a second v2 run as candidate, v2 and v3 gated, placeholder labels imported."""
    path = tmp_path_factory.mktemp("flow") / "flow.db"
    old = config.DB_PATH
    config.DB_PATH = path
    for name, variant in [("smoke-v1", "bot_v1_opus"), ("smoke-v2", "bot_v2_opus"), ("smoke-v3", "bot_v3_opus"),
                          ("smoke-b", "bot_v2_haiku"), ("cand-v2", "candidate")]:
        assert main(["run", "--suite", "smoke", "--variant", f"variants/{variant}.yaml", "--name", name,
                     "--no-dry-run", "--budget", "50"]) == 0
        assert main(["grade", name]) == 0
    assert main(["baseline", "set", "smoke-v2"]) == 0
    codes = {"cand-v2": main(["gate", "cand-v2"]), "smoke-v3": main(["gate", "smoke-v3"])}
    assert main(["label", "import", "data/labels/human_labels.jsonl", "--run", "smoke-b"]) == 0
    assert main(["calibrate", "--variance-n", "10"]) == 0
    yield {"path": path, "gate_codes": codes}
    config.DB_PATH = old
