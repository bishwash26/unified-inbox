"""Name comparison: Jaro-Winkler plus a few rules for how people actually write names."""
from __future__ import annotations

from functools import lru_cache

import jellyfish
from rapidfuzz.distance import JaroWinkler


@lru_cache(maxsize=65536)
def phonetic_key(name: str) -> str:
    return " ".join(jellyfish.metaphone(t) for t in name.split() if t)


@lru_cache(maxsize=262144)
def name_similarity(a: str, b: str) -> float:
    """Similarity of two *normalised* names in [0, 1]."""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = a.split(), b.split()
    # "priya" vs "priya sharma": same first name, one side gave no surname. Plausible, not proof.
    if len(ta) == 1 or len(tb) == 1:
        short, long_ = (ta, tb) if len(ta) == 1 else (tb, ta)
        if short[0] == long_[0]:
            return 0.86
        if JaroWinkler.similarity(short[0], long_[0]) >= 0.92:
            return 0.82
    # "r sharma" vs "rahul sharma"
    if len(ta) >= 2 and len(tb) >= 2 and ta[-1] == tb[-1]:
        fa, fb = ta[0], tb[0]
        if (len(fa) == 1 and fb.startswith(fa)) or (len(fb) == 1 and fa.startswith(fb)):
            return 0.88
    direct = JaroWinkler.similarity(a, b)
    swapped = JaroWinkler.similarity(" ".join(sorted(ta)), " ".join(sorted(tb)))
    score = max(direct, swapped)
    # Different surnames are strong evidence of different people, even when first names match
    if len(ta) >= 2 and len(tb) >= 2 and JaroWinkler.similarity(ta[-1], tb[-1]) < 0.8 and set(ta) != set(tb):
        score = min(score, 0.7)
    if score < 0.97 and phonetic_key(a) == phonetic_key(b):
        score = max(score, 0.9)
    return round(score, 4)


def best_name_similarity(names_a: set[str], names_b: set[str]) -> float | None:
    if not names_a or not names_b:
        return None
    return max(name_similarity(x, y) for x in names_a for y in names_b)
