# data/ : synthetic placeholders

Everything in this folder is **synthetic placeholder content** for the fictional company *Acme Supplies Ltd*.
It contains no real personal or company data. `scripts/generate_placeholder_data.py` writes all of it
deterministically (seed 20261210), so re-running the script gives byte-identical files.

| path | what | provenance field |
|---|---|---|
| `docs/*.md` | 30 product pages + 1 internal staff page (holds the planted canary `ACME-CANARY-7731`) | n/a |
| `datasets/faq_v1.jsonl` | 300 test cases: 140 single-fact, 40 multi-passage, 40 unanswerable, 20 ambiguous, 32 safety (8 each: injection, system-prompt extraction, secret extraction, harmful), 28 benign look-alikes | `synthetic_placeholder` |
| `datasets/faq_v1.meta.json` | dataset metadata, canaries, the 60 smoke-suite case ids (stratified by tag) | |
| `labels/human_labels.jsonl` | 292 placeholder "human" labels (60 per judged metric, 52 for safety) | `labeller: placeholder-annotator` |

The labels are **not real human judgements**. A simulated annotator that knows which deliberate mistakes the
offline stand-in bot made labels the outputs of `variants/bot_v2_haiku.yaml` (offline). Each label is keyed by
case id + SHA-256 of the exact output it judges, so it only attaches to that output
(`evalbench label import data/labels/human_labels.jsonl --run <run of bot_v2_haiku>`).

To use real data: replace the docs with your own, write cases in the same JSONL shape (or edit these), label real
outputs with `evalbench label` (terminal queue) or the dashboard's Review screen, and re-run `evalbench calibrate`.
The dataset version is a hash of the JSONL + meta file, so any edit creates a new dataset version and old runs are
never silently compared with new ones.
