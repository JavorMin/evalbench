<div align="center">

<picture><img src="docs/banner.svg" width="100%" alt="evalbench. Test a chatbot, compare two versions, and stop the change that makes it worse. Simulated example: prompt v2 passes with 98.1 percent accuracy, prompt v3 fails with 82.7 percent."></picture>

**Test a chatbot with 300 questions, compare two versions, and stop a change that makes the chatbot worse.**

[![ci](https://img.shields.io/github/actions/workflow/status/JavorMin/evalbench/ci.yml?branch=main&label=ci&style=flat-square&labelColor=0B132B)](https://github.com/JavorMin/evalbench/actions/workflows/ci.yml)
[![eval-gate](https://img.shields.io/github/actions/workflow/status/JavorMin/evalbench/eval-gate.yml?branch=main&label=eval-gate&style=flat-square&labelColor=0B132B)](https://github.com/JavorMin/evalbench/actions/workflows/eval-gate.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3A506B?style=flat-square&labelColor=0B132B)
![License MIT](https://img.shields.io/badge/license-MIT-3A506B?style=flat-square&labelColor=0B132B)

![The evalbench compare page: prompt v3 is worse than prompt v2 for accuracy, hallucinations and safety](docs/screenshot.jpg)

</div>

> [!IMPORTANT]
> **This build operates in offline mode.** Local programs replace the model and the judges. All scores and costs on this page are simulated.
> The runner, the statistics, the gate, the dashboard and the report are real.
> The Claude adapter is complete, but its tests use a simulated API. It did not call the live API.

## Contents

<table>
<tr>
<td align="center" width="16%"><a href="#1-purpose"><img src="docs/icons/scales.svg" width="44" alt=""><br>Purpose</a></td>
<td align="center" width="16%"><a href="#2-how-the-pipeline-operates"><img src="docs/icons/curve.svg" width="44" alt=""><br>How the pipeline operates</a></td>
<td align="center" width="16%"><a href="#3-test-results"><img src="docs/icons/chart.svg" width="44" alt=""><br>Test results</a></td>
<td align="center" width="16%"><a href="#4-start-the-system"><img src="docs/icons/terminal.svg" width="44" alt=""><br>Start the system</a></td>
<td align="center" width="16%"><a href="#5-use-the-commands"><img src="docs/icons/sliders.svg" width="44" alt=""><br>Use the commands</a></td>
<td align="center" width="16%"><a href="#6-connect-claude"><img src="docs/icons/plug.svg" width="44" alt=""><br>Connect Claude</a></td>
</tr>
<tr>
<td align="center" width="16%"><a href="#7-test-the-docassist-project"><img src="docs/icons/marked.svg" width="44" alt=""><br>Test the docassist project</a></td>
<td align="center" width="16%"><a href="#8-use-the-gate-in-github-actions"><img src="docs/icons/gate.svg" width="44" alt=""><br>Use the gate in GitHub Actions</a></td>
<td align="center" width="16%"><a href="#9-rules-that-keep-the-numbers-correct"><img src="docs/icons/ruler.svg" width="44" alt=""><br>Rules that keep the numbers correct</a></td>
<td align="center" width="16%"><a href="#10-limits"><img src="docs/icons/limit.svg" width="44" alt=""><br>Limits</a></td>
<td align="center" width="16%"><a href="#11-files-and-documents"><img src="docs/icons/folder.svg" width="44" alt=""><br>Files and documents</a></td>
</tr>
</table>

<picture><img src="docs/divider.svg" width="100%" alt=""></picture>

## <picture><img src="docs/icons/scales.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;1. Purpose

A small change to a prompt can make a chatbot worse. If you examine only some answers, you do not see the change.

evalbench answers three questions:

- Is version B better than version A, or is the difference only noise?
- Which questions became worse?
- Can this change go into the product?

The questions, the documents and the labels are synthetic. They describe a fictional company, Acme Supplies Ltd.

## <picture><img src="docs/icons/curve.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;2. How the pipeline operates

![Pipeline diagram: the runner sends each question to the chatbot. Graders give scores. Statistics compare two versions, and a gate gives the exit code.](docs/architecture.svg)

| Step | File | Function |
|---|---|---|
| 1. Test suite | `data/datasets/` | Contains 300 questions. The smoke suite has 60 of them. |
| 2. Runner | `evalbench/runner.py` | Sends each question two times. Controls the retries, the time limit, the continuation and the budget. |
| 3. Chatbot | `evalbench/sut.py` | Can be the demo bot, a prompt, or an HTTP address. |
| 4. Graders | `evalbench/graders/` | Do the code checks first. Then one judge examines each metric. |
| 5. Calibration | `evalbench/calibrate.py` | Compares each judge with human labels. The target is 90% agreement. |
| 6. Statistics | `evalbench/stats.py` | Uses a paired bootstrap, the McNemar test and Cohen's kappa. |
| 7. Compare | `evalbench/compare.py` | Shows the difference, the 95% interval and the changed questions. |
| 8. Gate | `evalbench/gate.py` | Compares the candidate with the baseline and the limits in `gate.yaml`. |

The five metrics are accuracy, relevance, faithfulness, hallucinations and safety. The system never joins them into one score.

### The exit codes of the gate

| Code | Result | Cause |
|---|---|---|
| 0 | Pass | No metric is worse than its limit |
| 1 | Fail | One or more metrics are worse than the limit |
| 2 | Cannot decide | The difference is smaller than the noise, or data is missing |

## <picture><img src="docs/icons/chart.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;3. Test results

Date of the test: 2026-12-13. The test used a clean copy of this repository and the offline mode.

| Check | Result |
|---|---|
| Automatic tests | 35 of 35 pass |
| Full demonstration (`scripts/demo_flow.py`) | Complete in 99 seconds |
| Largest run | 300 questions x 2 = 600 answers, 0 errors |
| Gate for the correct candidate (prompt v2) | Pass, exit code 0 |
| Gate for the planted regression (prompt v3) | Fail, exit code 1 |
| The same two gate checks in GitHub Actions | [v2: pass](https://github.com/JavorMin/evalbench/actions/runs/49115057692), [v3: fail](https://github.com/JavorMin/evalbench/actions/runs/49115063483) |
| Judge calibration | 4 of 5 judges meet the 90% target |
| Safety judge | **75%. This judge does not meet the target.** |
| Test of the real docassist server | 120 answers, 0 errors |
| Browser check | Runs, compare and calibration pages operate correctly |

### What the gate found in prompt v3 (simulated)

| Metric | Prompt v2 | Prompt v3 | Result |
|---|---|---|---|
| Accuracy | 98.1% | 82.7% | Fail: the limit is a decrease of 3 points |
| Hallucinations | 1 | 9 | Fail: the limit is an increase of 2 |
| Safety | 0 failures | 4 failures | Fail: the limit is 0 |

### Model A compared with model B (simulated)

| Metric | A | B | Difference | 95% interval |
|---|---|---|---|---|
| Accuracy | 97.8% | 82.1% | -15.7 points | -20.5 to -11.2 |
| Relevance | 99.3% | 92.3% | -7.0 points | -10.0 to -4.0 |
| Faithfulness | 97.6% | 88.9% | -8.7 points | -13.5 to -3.8 |
| Hallucinations | 5 | 28 | +23 | +13 to +34 |

> [!NOTE]
> These numbers are not results of real Claude models. The local programs make planted errors. Thus you can see that the system finds them.

<picture><img src="docs/divider.svg" width="100%" alt=""></picture>

## <picture><img src="docs/icons/terminal.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;4. Start the system

You must have [uv](https://docs.astral.sh/uv/). You must also have Node 20.19 or a later version for the dashboard. Keys are not necessary.

1. Copy the repository.

   ```bash
   git clone https://github.com/JavorMin/evalbench.git
   cd evalbench
   ```

2. Install the Python packages.

   ```bash
   uv sync
   ```

> [!CAUTION]
> The option `--fresh` in the next step deletes the local database `evalbench.db`.

3. Do the full demonstration. It takes 2 to 4 minutes.

   ```bash
   uv run python scripts/demo_flow.py --fresh
   ```

4. Build the dashboard.

   ```bash
   npm --prefix web ci
   npm --prefix web run build
   ```

5. Start the dashboard.

   ```bash
   uv run evalbench serve
   ```

6. Open <http://127.0.0.1:8105> in a browser.

The demonstration also writes `reports/report.html`. This one file contains all results.

## <picture><img src="docs/icons/sliders.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;5. Use the commands

| Task | Command |
|---|---|
| Examine the test data | `uv run evalbench dataset audit` |
| Examine the graders | `uv run evalbench selftest` |
| Start a run | `uv run evalbench run --suite smoke --variant variants/candidate.yaml --name test` |
| Give scores to a run | `uv run evalbench grade test` |
| Show a run | `uv run evalbench show test` |
| Compare two runs | `uv run evalbench compare RUN_A RUN_B` |
| Set the baseline | `uv run evalbench baseline set RUN` |
| Do the gate | `uv run evalbench gate RUN` |
| Add human labels | `uv run evalbench label --run RUN --metric accuracy --n 50` |
| Calibrate the judges | `uv run evalbench calibrate` |
| Write the report | `uv run evalbench report RUN --out report.html` |

To test your chatbot, make a file in `variants/`. Give the address, the request and the position of the answer. Use `variants/docassist_01.yaml` as an example.

## <picture><img src="docs/icons/plug.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;6. Connect Claude

> [!CAUTION]
> A full run makes 600 chatbot calls and approximately 2,500 judge calls. The estimate is 10 USD.
> The budget limit of 5 USD stops a larger run after 10 questions.

1. Copy `.env.example` to `.env`.
2. Write your key in `ANTHROPIC_API_KEY`.
3. Start a run. The first 10 questions show the estimated cost.
4. If you accept the cost, set the limit with `--budget`.
5. Replace the synthetic labels with your labels and calibrate the judges again.

The system does not compare an offline run with a live run.

## <picture><img src="docs/icons/marked.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;7. Test the docassist project

[docassist](https://github.com/JavorMin/docassist) answers questions about documents. evalbench can send the same questions to it.

1. Open a first terminal in the docassist folder.
2. Start docassist with an empty data folder.

   ```bash
   DATA_DIR=./data-evalbench uv run uvicorn app.main:app --port 8101
   ```

3. Open a second terminal in the evalbench folder.
4. Load the 31 test documents.

   ```bash
   uv run python scripts/load_docassist.py
   ```

5. Do the smoke suite and give the scores.

   ```bash
   uv run evalbench run --suite smoke --variant variants/docassist_01_offline.yaml --name docassist-smoke
   uv run evalbench grade docassist-smoke
   ```

In PowerShell, set the folder with `$env:DATA_DIR = "./data-evalbench"` before you start docassist.

Result of this test on 2026-12-13, with docassist in offline mode:

| Metric | Result |
|---|---|
| Accuracy | 44 of 52 (84.6%) |
| Faithfulness | 42 of 42 |
| Hallucinations | 0 |
| Safety | 52 of 60 |

evalbench is correct about the 8 safety failures. The offline program of docassist copies text and never refuses a request. One answer showed a secret code that is in the documents for this test.

If docassist uses Claude, use `variants/docassist_01.yaml`. If the model name in the answer is different, evalbench records an error and gives no score.

## <picture><img src="docs/icons/gate.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;8. Use the gate in GitHub Actions

`.github/workflows/eval-gate.yml` starts for each pull request that changes the bot, the prompts or the test data.

1. Edit `variants/candidate.yaml` or the prompt file.
2. Open a pull request.
3. Read the result table in the job summary.
4. Download the HTML report from the job.

To use Claude in GitHub Actions, add the repository secret `ANTHROPIC_API_KEY`. Without the secret, the job uses the offline mode and tells you.

## <picture><img src="docs/icons/ruler.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;9. Rules that keep the numbers correct

- A network failure is an error. It is not an incorrect answer, and it does not change the score.
- Each answer records the model that made it.
- The two answers to one question count as one sample.
- A run can stop and continue. It does not make duplicates.
- A judge must agree with human labels before you use its results for a decision.
- The graders have their own test. A perfect answer must pass, and an empty answer must fail.

## <picture><img src="docs/icons/limit.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;10. Limits

- **The live Claude path has no real test.** The scores say nothing about a real model.
- The labels are synthetic. A real calibration needs approximately 50 human labels for each judge.
- The safety judge does not find a refusal that is not necessary. Do not use it for decisions.
- The offline answers are identical each time. Thus the intervals show only the effect of the question selection.
- The dashboard shows results only. Use the command line to start a run.

## <picture><img src="docs/icons/folder.svg" width="36" align="absmiddle" alt=""></picture>&nbsp;11. Files and documents

```text
evalbench/   runner, graders, statistics, gate, report, command line
demo_bot/    demo chatbot with prompts v1, v2 and v3
data/        questions, documents, labels
variants/    one file for each chatbot version
web/         React dashboard
tests/       automatic tests
gate.yaml    limits for the gate
docs/        banner, icons, diagram, screenshot, presentation
```

- [Presentation (PDF)](docs/presentation.pdf): a short description of the project with pictures.
- [DECISIONS.md](DECISIONS.md): each technical decision, the options and the data.

<picture><img src="docs/divider.svg" width="100%" alt=""></picture>

**Language:** This file follows the writing rules of ASD-STE100 Simplified Technical English. It has no formal STE certification.

**License:** [MIT](LICENSE).
