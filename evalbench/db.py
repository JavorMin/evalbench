"""SQLite schema (WAL) and small helpers. Prompts, datasets and rubrics are files; the DB references them by hash."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS datasets(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, version_hash TEXT NOT NULL, n_cases INTEGER NOT NULL,
  smoke_ids_json TEXT NOT NULL, meta_json TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE(name, version_hash));
CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY, dataset_id INTEGER NOT NULL REFERENCES datasets(id), external_id TEXT NOT NULL,
  input TEXT NOT NULL, reference TEXT NOT NULL, key_facts_json TEXT NOT NULL, gold_refs_json TEXT NOT NULL,
  tags_json TEXT NOT NULL, split TEXT NOT NULL, provenance TEXT NOT NULL, answer_type TEXT NOT NULL,
  created_at TEXT, last_verified_at TEXT, UNIQUE(dataset_id, external_id));
CREATE TABLE IF NOT EXISTS variants(
  id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, name TEXT NOT NULL, sut_type TEXT NOT NULL,
  sut_config_json TEXT NOT NULL, model TEXT, prompt_version TEXT, prompt_hash TEXT, params_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, dataset_id INTEGER NOT NULL REFERENCES datasets(id),
  variant_id INTEGER NOT NULL REFERENCES variants(id), suite TEXT NOT NULL, reps INTEGER NOT NULL,
  mode TEXT NOT NULL, status TEXT NOT NULL, budget_usd REAL NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, git_sha TEXT, notes TEXT, target_mode TEXT);
CREATE TABLE IF NOT EXISTS results(
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), case_id INTEGER NOT NULL REFERENCES cases(id),
  rep INTEGER NOT NULL, status TEXT NOT NULL, output TEXT NOT NULL, stop_reason TEXT, trace_json TEXT NOT NULL,
  context_json TEXT NOT NULL, model_served TEXT, attempts INTEGER NOT NULL, latency_ms REAL NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0, cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, UNIQUE(run_id, case_id, rep));
CREATE TABLE IF NOT EXISTS errors(
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, case_id INTEGER, rep INTEGER, result_id INTEGER,
  grader TEXT, class TEXT NOT NULL, message TEXT NOT NULL, attempts INTEGER, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS graders(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, metric TEXT NOT NULL, kind TEXT NOT NULL,
  version_hash TEXT NOT NULL, judge_model TEXT, rubric_path TEXT, UNIQUE(name, version_hash));
CREATE TABLE IF NOT EXISTS grades(
  id INTEGER PRIMARY KEY, result_id INTEGER NOT NULL REFERENCES results(id), grader_id INTEGER NOT NULL REFERENCES graders(id),
  verdict TEXT NOT NULL, score REAL, reasoning TEXT NOT NULL, evidence_json TEXT NOT NULL, judge_input_json TEXT,
  judge_input_tokens INTEGER NOT NULL DEFAULT 0, judge_output_tokens INTEGER NOT NULL DEFAULT 0,
  judge_cost_usd REAL NOT NULL DEFAULT 0, judge_model_served TEXT, at TEXT NOT NULL,
  UNIQUE(result_id, grader_id));
CREATE TABLE IF NOT EXISTS labels(
  id INTEGER PRIMARY KEY, result_id INTEGER NOT NULL REFERENCES results(id), metric TEXT NOT NULL,
  verdict TEXT NOT NULL, labeller TEXT NOT NULL, note TEXT, at TEXT NOT NULL, UNIQUE(result_id, metric, labeller));
CREATE TABLE IF NOT EXISTS baselines(
  dataset_id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES runs(id), set_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gate_results(
  id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, baseline_run_id INTEGER NOT NULL, passed INTEGER NOT NULL,
  outcome TEXT NOT NULL, details_json TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calibrations(
  id INTEGER PRIMARY KEY, grader_id INTEGER NOT NULL, n INTEGER NOT NULL, agreement REAL, kappa REAL,
  confusion_json TEXT NOT NULL, disagreements_json TEXT NOT NULL, flip_rate REAL, variance_n INTEGER,
  mode TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS judge_batches(
  batch_id TEXT PRIMARY KEY, run_id INTEGER NOT NULL, grader_id INTEGER NOT NULL, submitted_at TEXT NOT NULL,
  collected INTEGER NOT NULL DEFAULT 0);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or config.DB_PATH), isolation_level=None)  # autocommit: every row lands immediately
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA)
    if "target_mode" not in {r[1] for r in conn.execute("PRAGMA table_info(runs)")}:  # DBs created before the column
        conn.execute("ALTER TABLE runs ADD COLUMN target_mode TEXT")
    return conn


def mode_label(run) -> str:
    """evalbench's mode (judges, and the bundled demo bot, which runs on evalbench's own adapter), plus the mode an
    external target declares in its variant (target_mode), e.g. 'offline mode, offline target'."""
    return f"{run['mode']} mode" + (f", {run['target_mode']} target" if run["target_mode"] else "")


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def get_run(conn: sqlite3.Connection, ref: str | int) -> sqlite3.Row:
    """Run by id or by name."""
    row = None
    if str(ref).isdigit():
        row = conn.execute("SELECT * FROM runs WHERE id=?", (int(ref),)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM runs WHERE name=?", (str(ref),)).fetchone()
    if row is None:
        raise SystemExit(f"run not found: {ref}")
    return row


def case_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("key_facts", "gold_refs", "tags"):
        d[k] = json.loads(d.pop(k + "_json"))
    return d
