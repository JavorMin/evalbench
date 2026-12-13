"""Tiny text helpers shared by code graders, the demo bot's retriever and the offline stand-ins."""
from __future__ import annotations

import hashlib
import re

STOPWORDS = set("""a an the and or of to for in on at by with from is are was were be been do does did i me my you your
we our it its this that these those how what which who when where why can could would should will shall may might
there their them they he she his her so if then than also just about into over any all some much many long get got
please tell know want need us am im have has had its it's whats what's i'm""".split())


def stem(w: str) -> str:
    # ponytail: crude suffix stripper, good enough for keyword overlap; swap for a real stemmer if recall matters.
    if len(w) > 5 and w.endswith("ing"):
        return w[:-3]
    if len(w) > 4 and w.endswith("ed"):
        return w[:-2]
    if len(w) > 4 and w.endswith(("xes", "shes", "ches", "sses")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text.lower().replace("-", " "))


def tokens(text: str) -> list[str]:
    return [stem(w) for w in words(text)]


def content_tokens(text: str) -> set[str]:
    return {stem(w) for w in words(text) if w not in STOPWORDS}


def normalize(text: str) -> str:
    """Lowercase, hyphens to spaces, punctuation dropped, crude singular: '18-Months.' -> '18 month'."""
    return " ".join(tokens(text))


def contains_fact(output: str, fact: str) -> bool:
    return f" {normalize(fact)} " in f" {normalize(output)} "


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def unit_hash(*parts: str) -> float:
    """Deterministic number in [0, 1) from the parts (H14: seeded choices)."""
    h = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return int(h[:12], 16) / float(16**12)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
