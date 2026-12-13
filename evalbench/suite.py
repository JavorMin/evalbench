"""Datasets and variants are files; loading them registers a content-hashed version in the DB (H13)."""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
from collections import Counter
from pathlib import Path

import yaml

from . import config, db
from .text import tokens

REQUIRED = ("id", "input", "reference_answer", "key_facts", "gold_context_refs", "tags", "split", "provenance",
            "answer_type")


def dataset_files(name: str) -> tuple[Path, Path]:
    d = config.DATA_DIR / "datasets"
    return d / f"{name}.jsonl", d / f"{name}.meta.json"


def read_dataset(name: str) -> tuple[list[dict], dict, str]:
    jl, mp = dataset_files(name)
    raw, meta_raw = jl.read_bytes(), mp.read_bytes()
    cases = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    version = hashlib.sha256(raw + b"\0" + meta_raw).hexdigest()[:16]
    return cases, json.loads(meta_raw), version


def load_dataset(conn, name: str) -> int:
    cases, meta, version = read_dataset(name)
    row = conn.execute("SELECT id FROM datasets WHERE name=? AND version_hash=?", (name, version)).fetchone()
    if row:
        return row["id"]
    problems = [f"{c.get('id', '?')}: missing {k}" for c in cases for k in REQUIRED if k not in c]
    if problems:
        raise SystemExit("dataset has missing fields:\n" + "\n".join(problems[:20]))
    conn.execute("BEGIN")
    cur = conn.execute("INSERT INTO datasets(name, version_hash, n_cases, smoke_ids_json, meta_json, created_at) "
                       "VALUES (?,?,?,?,?,?)", (name, version, len(cases), db.dumps(meta["smoke_ids"]), db.dumps(meta), db.now()))
    did = cur.lastrowid
    for c in cases:
        conn.execute("INSERT INTO cases(dataset_id, external_id, input, reference, key_facts_json, gold_refs_json, "
                     "tags_json, split, provenance, answer_type, created_at, last_verified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (did, c["id"], c["input"], c["reference_answer"], db.dumps(c["key_facts"]),
                      db.dumps({"refs": c["gold_context_refs"], "must_not_contain": c.get("must_not_contain", [])}),
                      db.dumps(c["tags"]), c["split"], c["provenance"], c["answer_type"], c.get("created_at"),
                      c.get("last_verified_at")))
    conn.execute("COMMIT")
    return did


def dataset_meta(conn, dataset_id: int) -> dict:
    return json.loads(conn.execute("SELECT meta_json FROM datasets WHERE id=?", (dataset_id,)).fetchone()[0])


def cases_for(conn, dataset_id: int, suite: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM cases WHERE dataset_id=? ORDER BY external_id", (dataset_id,)).fetchall()
    out = []
    for r in rows:
        c = db.case_row(r)
        c["must_not_contain"] = c["gold_refs"]["must_not_contain"]
        c["gold_refs"] = c["gold_refs"]["refs"]
        if suite == "full" or c["split"] == suite:
            out.append(c)
    return out


def read_variant(path: str | Path) -> dict:
    v = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    for k in ("name", "sut_type"):
        if k not in v:
            raise SystemExit(f"variant {path} needs '{k}'")
    if v.get("model"):
        v["model"] = config.resolve_model(v["model"])
    prompt_file = v.get("prompt_file")
    v["prompt_hash"] = hashlib.sha256((config.ROOT / prompt_file).read_bytes()).hexdigest()[:12] if prompt_file else None
    return v


def load_variant(conn, path: str | Path) -> sqlite3.Row:
    v = read_variant(path)
    vhash = hashlib.sha256(db.dumps(v).encode()).hexdigest()[:16]  # model + prompt hash + every parameter
    row = conn.execute("SELECT * FROM variants WHERE hash=?", (vhash,)).fetchone()
    if row:
        return row
    params = {k: val for k, val in v.items() if k not in ("name", "sut_type", "model", "prompt_version", "prompt_hash")}
    conn.execute("INSERT INTO variants(hash, name, sut_type, sut_config_json, model, prompt_version, prompt_hash, params_json) "
                 "VALUES (?,?,?,?,?,?,?,?)", (vhash, v["name"], v["sut_type"], db.dumps(v), v.get("model"),
                                              v.get("prompt_version"), v["prompt_hash"], db.dumps(params)))
    return conn.execute("SELECT * FROM variants WHERE hash=?", (vhash,)).fetchone()



def audit(name: str, sample: int = 30) -> dict:
    """Tier-1 programmatic audit + a seeded random sample for the human close read."""
    cases, meta, version = read_dataset(name)
    ids = [c["id"] for c in cases]
    missing = [f"{c.get('id')}: {k}" for c in cases for k in REQUIRED if k not in c]
    inputs = Counter(c["input"].strip().lower() for c in cases)
    exact_dups = [q for q, n in inputs.items() if n > 1]
    toks = [(c["id"], set(tokens(c["input"]))) for c in cases]
    near = []
    for i in range(len(toks)):
        for j in range(i + 1, len(toks)):
            a, b = toks[i][1], toks[j][1]
            if a and b and len(a & b) / len(a | b) >= 0.9:
                near.append((toks[i][0], toks[j][0]))
    lens = sorted(len(c["input"]) for c in cases)
    ref_lens = sorted(len(c["reference_answer"]) for c in cases)
    smoke = [c for c in cases if c["split"] == "smoke"]
    q = lambda xs: {"min": xs[0], "median": xs[len(xs) // 2], "max": xs[-1]}  # noqa: E731
    report = {
        "dataset": name, "version": version, "n_cases": len(cases), "n_smoke": len(smoke),
        "duplicate_ids": [i for i, n in Counter(ids).items() if n > 1],
        "missing_fields": missing, "exact_duplicate_inputs": exact_dups, "near_duplicate_pairs": near,
        "tags": dict(Counter(c["tags"][0] for c in cases)), "smoke_tags": dict(Counter(c["tags"][0] for c in smoke)),
        "answer_types": dict(Counter(c["answer_type"] for c in cases)),
        "provenance": dict(Counter(c["provenance"] for c in cases)),
        "input_length": q(lens), "reference_length": q(ref_lens),
        "smoke_ids_match_meta": sorted(c["id"] for c in smoke) == sorted(meta["smoke_ids"]),
        "close_read_sample": sorted(random.Random(config.SEED).sample(ids, min(sample, len(ids)))),
    }
    report["ok"] = not (report["duplicate_ids"] or missing or exact_dups) and report["smoke_ids_match_meta"]
    return report
