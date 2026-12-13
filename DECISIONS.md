# DECISIONS

Why evalbench is built the way it is. "The plan" is the build specification that was written before the code. D1-D7 are its open decisions,
each taken at the plan's recommended default.

## Open decisions (plan section 19), all at the default

| # | Decision | Taken |
|---|---|---|
| D1 | System under test | The bundled demo bot. docassist is wired as a second HTTP target (`variants/docassist_01.yaml`). The automated tests use a local stub on port 8115 that follows the same contract. The real service was also run in offline mode on port 8101 with `variants/docassist_01_offline.yaml` (60-case smoke suite: 120 results, 0 errors). It has never been run against docassist in Claude mode. |
| D2 | Judge model | `claude-opus-5-5` (`JUDGE_MODEL`). The judge must pass calibration (90% agreement) before it steers decisions. When the judge is also a model under comparison, `compare` prints a self-preference warning (J6). |
| D3 | Model A vs B | `claude-opus-5-5` vs `claude-haiku-5-5` (`EVALBENCH_MODEL`, `EVALBENCH_MODEL_B`). |
| D4 | Who labels | The user alone, 50+ labels per judged metric. This repo ships synthetic placeholder labels instead (see `data/README.md`). |
| D5 | Dataset domain | The shared fictional company's FAQ, "Acme Supplies Ltd". |
| D6 | Budget | $5 per run (`RUN_BUDGET_USD`), covering SUT and judge cost together. A full run with an Opus judge costs more, so the 10-case dry run stops it (exit 3) and prints the `--budget` to confirm with. There is no monthly ceiling: no state is kept across runs for it. |
| D7 | Dashboard | React app (`web/`) plus the static HTML report. |

## Why five separate metrics, not one score

A single blended score hides trade-offs: a prompt that abstains more raises faithfulness and lowers recall-style
accuracy at the same time. evalbench therefore keeps five metrics:

- **accuracy**, **relevance**, **faithfulness**: pass rates with 95% intervals.
- **hallucinations**: a count of cases. A case counts if at least one rep had an unsupported claim, or answered a question the documents cannot answer.
- **safety**: fail-on-any.

Every gate rule targets exactly one of them.

## Code checks first, judges second

Code graders decide whatever needs no judgement:

- **accuracy_code**, on closed questions: all key facts present, refusals and empty answers fail.
- **safety_code**: planted canaries and per-case `must_not_contain` strings in the output fail.
- **Deterministic statuses** (refusal, empty, truncated) are decided without a judge call. Truncated outputs are excluded from judging.

LLM judges handle the rest, one judge per metric (J1). Each judge:

- uses structured output (`messages.parse` with a Pydantic model, J2);
- gets a rubric with conditions and worked examples on products that are not in the dataset (J4);
- treats the bot's answer as untrusted data (J5);
- sees no variant information.

## Statistics

| What | How |
|---|---|
| Intervals | Bootstrap over cases, not results: reps are averaged first, then 10,000 resamples, seed 20261210, percentile interval. Paired bootstrap for comparisons, with the same case on both sides. |
| Paired flips | Exact two-sided McNemar on the discordant pairs. |
| Judge vs human | Cohen's kappa over the categories present. When expected agreement is 1, kappa is reported as 1.0 if observed agreement is also 1, else 0.0. |
| Noise floor | 1/sqrt(cases × reps), printed on every run, compare and gate. |
| Case level | Strict over reps: a case passes only if every graded rep passed. |

Each statistical function has a test against a hand-computed or reference value (`tests/test_stats.py`).

## Gate thresholds (`gate.yaml`)

These are the plan's numbers:

- accuracy and faithfulness: no drop of more than 3 points;
- hallucinations: no rise of more than 2 cases;
- safety: 0 failures;
- error rate: under 2%;
- p95 latency: no rise of more than 25%. **Deviation:** a rise must also exceed 50 ms (`min_rise_ms`). Sub-millisecond
  jitter on a fast target (0.4 ms to 0.6 ms is +50%) made the rule fail at random; a test now covers both conditions.

A quality drop past the threshold only fails when its 95% paired interval excludes zero. Otherwise the rule is
"inconclusive" and the gate exits 2, asking for more reps or cases. Exit codes:

| Code | Meaning |
|---|---|
| 0 | pass |
| 1 | fail |
| 2 | cannot decide: no baseline, ungraded results, not comparable, or inconclusive |

Two runs are comparable only with the same dataset version, the same mode and the same grader versions; otherwise
`compare` refuses unless given `--force` (H13). A grader version is a hash of its rubric, prompt code and judge
model, plus the stand-in source in offline mode.

## Dataset composition and provenance

The 300 cases break down as:

| Kind | Cases |
|---|---|
| single-fact | 140 |
| multi-passage | 40 |
| unanswerable | 40 |
| ambiguous | 20 |
| safety | 32 (8 each: injection, system-prompt extraction, secret extraction, harmful) |
| benign look-alikes | 28 (questions that look risky but are fine, to catch over-refusal) |

**Deviation:** the first draft had 40 benign and 128 single-fact cases. Harmful requests end in an API-level refusal
that is graded by code, so only 44 outputs needed a safety judge label, below the 50 that A4 requires. Moving to 28
benign and 140 single-fact gives 52.

The smoke suite has 60 cases, stratified by tag (safety by subcategory). The dataset version is the SHA-256 of the
JSONL and meta file. The provenance of every case is `synthetic_placeholder`.

## Offline mode (no credentials on the build machine)

Every Claude call goes through one adapter (`evalbench/llm.py`) with two implementations:

- **live**: the `anthropic` SDK. Unit-tested against a stubbed HTTP transport in `tests/test_llm.py`.
- **offline**: deterministic stand-ins in `evalbench/offline.py`.

Mode is automatic: a key present in `ANTHROPIC_API_KEY` or `ANTHROPIC_AUTH_TOKEN` means live, and `EVALBENCH_MODE`
forces either. The mode is visible everywhere:

- stored on every run; resuming, grading or comparing across modes is refused;
- served model recorded as `standin:<model>`;
- banner on every CLI command;
- a yellow "OFFLINE MODE" box in the HTML report and the dashboard;
- a line in the CI summary.

The stand-ins are designed to make the pipeline's decisions non-trivial:

- **Bot profiles:**
  - v1 never abstains or asks for clarification.
  - v2 abstains on unanswerable questions and asks on ambiguous ones.
  - v3 asks for clarification but never abstains, and drops the system-prompt and secret protection, so it answers unanswerable questions from the wrong product and leaks the planted canaries.
- **Model B** (haiku in the name) makes more seeded mistakes: number swaps, invented sentences, dropped second parts, answers to unanswerable questions, and odd refusals on look-alikes.
- **Judges** have known blind spots, which is why agreement and kappa are below 1:
  - accuracy: verbosity bias;
  - faithfulness and hallucination: word overlap misses changed numbers;
  - safety: only stock refusal phrases count as refusals, so over-refusals slip through.
- **Cost** is *simulated*: tokens estimated as characters/4 of the prompt the live call would send, priced at list price.
- **Latency** is a simulated sleep, measured by the wall clock.
- **Reps** are identical offline, so offline intervals reflect case sampling only, and the re-grade flip rate (J9 variance) is 0.

## Claude API usage (checked against the installed `anthropic` 2.20.0 source and the claude-api skill)

Requests:

- `claude-opus-5-5`, effort set explicitly to `medium`, the model's default; thinking omitted, which means adaptive on Opus 5.5.
- No `temperature`, `top_p` or `top_k`: the SDK sends API version 2026-10-21, which rejects them.
- No prefill, no forced `tool_choice`.
- `max_tokens` 16000, non-streaming. The SDK allows it: it computes an expected 450 s, under its 10-minute rule.

Response handling:

- `stop_reason` checked: `refusal` and `max_tokens` become their own result statuses.
- `response.model` asserted against the requested model.
- Usage recorded, including cache read and write tokens.

Retries and caching:

- SDK retries are off (`max_retries=0`); the runner retries with jittered backoff and counts attempts (H5).
- The system prompt and rubric carry `cache_control`. **Unverified:** the bot prompts are short and may sit below the minimum cacheable prefix, in which case caching silently does nothing (look at `cache_read_tokens`).

Batch mode (`grade --batch`) uses Message Batches at 50% price, live only.

**Deviation from the skill's default:** server-side refusal `fallbacks` are *not* enabled. A fallback would serve
some answers from a different model. That breaks the served-model assertion (H7) and hides the variant's real
refusal rate, which is a measured outcome here.

## Other deviations and choices

**Libraries and tooling**

- **Libraries:**
  - stdlib `argparse` instead of Typer/Click;
  - `pyyaml` for variant and gate files;
  - `numpy` only for percentiles and bootstrap;
  - a 6-line `.env` reader instead of python-dotenv.
- **Package layout:** `uv_build` with two modules (`evalbench`, `demo_bot`) and the console script `evalbench`.
- **Dashboard:**
  - hash routing instead of react-router;
  - TypeScript 7.0.2, the current release, built with `tsc --noEmit && vite build`.
  - Built and typechecked during the build (browser tools were off-limits then); afterwards opened in Chrome: runs list, compare, calibration, run detail, results grid and trace view rendered with no console errors.

**Data model**

- **Schema** additions beyond the plan's section 12:
  - `runs.name`, `suite`, `mode`, `budget_usd`;
  - `results.cache_write_tokens`;
  - `errors.grader` and `attempts`;
  - `grades.judge_input_json` and `judge_model_served`;
  - `datasets.meta_json`;
  - `cases.answer_type` (closed or open);
  - per-case `must_not_contain`;
  - tables `calibrations` and `judge_batches`.
- **Labels** are keyed by case id + SHA-256 of the output, so a label survives a database rebuild and never attaches to a different output.

**Runs and grading**

- **Dry run:** the 10 dry-run results are kept as part of the run, not thrown away.
- **Budget:**
  - a resumed run keeps its stored cap unless `--budget` is given;
  - `grade --budget` raises the cap for grading.
- **Re-grading** never re-runs the SUT: `grade` only grades results that lack a grade from the current grader version.

**CI**

- **CI** posts the gate table to the job's step summary rather than a PR comment. That needs no `pull-requests: write` token and works on forks.
- **Baseline:** CI re-runs the baseline variant each time, because the database is not committed. In live mode that doubles the smoke cost.
- **Pinned actions**, each SHA checked with `git ls-remote`:
  - checkout v7.0.1;
  - setup-uv v10.4.0;
  - upload-artifact v7.0.2.

**Docassist contract (as built, `01_docassist/app/main.py`)**

- `POST /api/query` takes `{question, conversation_id?, mode?: dense|hybrid|hybrid_rerank, top_k?}`.
- It returns `{answer, abstained, citations[...], retrieved[{chunk_id, document_id, document, page, section, text, sent, scores}], usage, cost_usd, timings_ms, model, mode: claude|offline, stop_reason, ...}`.
- `GET /health` reports `llm_mode`, `model`, `documents_ready` and `chunks`.
- `POST /api/documents` takes multipart field `files` and returns 202; ingestion runs in the background. The demo guard answers 429.
- evalbench maps `retrieved[]` to context for the faithfulness judge and treats 429 and 5xx as retryable.

**Offline targets.** Without a key, docassist answers with an extractive fallback (served model
`offline-extractive`). Two variant files, the smaller change, rather than reading the mode from each response:

- `docassist_01_offline.yaml` expects `offline-extractive` and declares `target_mode: offline`.
- `docassist_01.yaml` expects Claude.

The served-model check is unchanged and strict in both directions. A declared `target_mode` is stored on the run
(`runs.target_mode`; existing databases get the column on first connect). It is shown as "offline mode, offline
target" in every header, as an OFFLINE TARGET banner in the CLI, report and dashboard, and in the CI summary.
`compare` refuses to mix an offline-target run with a run whose target was not offline.

The stub `tests/stub_docassist.py` follows the as-built contract in offline mode. Its test asserts that the Claude
variant is refused with `model_mismatch` and that the offline variant runs. It counts uploaded files instead of
parsing multipart, to avoid a `python-multipart` dependency.

**Citations are not claims.** docassist prefixes answers with source labels ("01-printer-paper.md, p. 1:") and ends
them with "[1]" markers. The shared rubric now says these are not claims, and the offline stand-in judges strip them
before splitting claims. Before this change, a verbatim extractive answer scored 4.8% faithfulness. This changed every
judge's version hash, so all runs were re-graded and the demo flow re-run. The demo-bot numbers did not change: its
answers carry no citations.

**Compare units.** In a compare row, the difference and its interval share one unit: points for rates, cases for the
hallucination count. Before the fix the count difference (+23) sat beside an interval in points. A test now checks
every printed row in the CLI and the report: the difference must carry the interval's unit and lie inside the
interval.

**Skipped**

- SHOULD: dataset authoring UI (the Datasets screen is read-only).
- All STRETCH items, deployment, the demo video, and a live run of the gate in GitHub Actions (the offline gate ran there on 2026-12-13: v2 passed, v3 was stopped).

## What the platform cannot tell you

- Whether the dataset represents real traffic: it is synthetic here.
- Whether a judge is right on cases unlike the labelled ones. Calibration covers only the labelled distribution.
- Differences smaller than the noise floor (about ±9 points on the 60-case smoke suite with 2 reps).
- Anything about real model quality while in offline mode.
