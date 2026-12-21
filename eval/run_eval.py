"""Measure identity resolution on a labelled dataset.

Pairwise precision/recall over contacts (one contact = one channel address): a pair counts as a
true positive when the resolver puts both contacts in one person and the ground truth agrees.

    python -m eval.run_eval eval/data/test.jsonl
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from itertools import combinations

from app.identity.normalize import normalize_name
from app.identity.pipeline import body_identifiers, handle_identifiers, profile_identifiers
from app.identity.resolver import ContactRecord, Decisions, ResolverConfig, resolve


def load(path):
    contacts: dict[tuple[str, str], ContactRecord] = {}
    truth: dict[int, int] = {}
    for line in open(path):
        m = json.loads(line)
        key = (m["channel"], m["handle"])
        if key not in contacts:
            cid = len(contacts) + 1
            idents = handle_identifiers(m["channel"], m["handle"]) + profile_identifiers(m.get("sender_name"))
            contacts[key] = ContactRecord(cid, m["channel"], set(), idents)
            truth[cid] = m["_truth_person"]
        c = contacts[key]
        c.identifiers.extend(body_identifiers(m["body"]))
    for c in contacts.values():
        c.names = {i.value for i in c.identifiers if i.kind == "name"}
        # de-duplicate identifiers
        seen, uniq = set(), []
        for i in c.identifiers:
            k = (i.kind, i.value, i.source, i.third_party)
            if k not in seen:
                seen.add(k)
                uniq.append(i)
        c.identifiers = uniq
    return list(contacts.values()), truth


def pairs_from_clusters(clusters):
    out = set()
    for c in clusters:
        out |= set(combinations(sorted(c), 2))
    return out


def truth_pairs(truth):
    by = defaultdict(list)
    for cid, pid in truth.items():
        by[pid].append(cid)
    return pairs_from_clusters(by.values())


def prf(pred, gold):
    tp = len(pred & gold)
    p = tp / len(pred) if pred else 1.0
    r = tp / len(gold) if gold else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f, tp


def evaluate(path, auto=0.97, review=0.5, verbose=True):
    contacts, truth = load(path)
    gold = truth_pairs(truth)
    results = {}

    # Baseline: link contacts whose normalised display names are equal
    by_name = defaultdict(list)
    for c in contacts:
        for n in c.names:
            by_name[n].append(c.id)
    results["Same-name baseline"] = (prf(pairs_from_clusters(_uf_clusters(contacts, by_name.values())), gold), 0, None)

    exact = resolve(contacts, config=ResolverConfig(fuzzy_enabled=False, auto_merge=auto, review=review))
    results["Exact identifiers only"] = (prf(pairs_from_clusters(exact.clusters), gold), len(exact.reviews), None)

    full = resolve(contacts, config=ResolverConfig(auto_merge=auto, review=review))
    review_true = sum(1 for r in full.reviews if truth[r.a] == truth[r.b])
    results["Exact + fuzzy (automatic only)"] = (prf(pairs_from_clusters(full.clusters), gold), len(full.reviews),
                                                 review_true)

    # Staff answer every review item correctly (upper bound of the human-in-the-loop setup)
    dec = Decisions(same={(r.a, r.b) for r in full.reviews if truth[r.a] == truth[r.b]},
                    different={(r.a, r.b) for r in full.reviews if truth[r.a] != truth[r.b]})
    after = resolve(contacts, dec, ResolverConfig(auto_merge=auto, review=review))
    results["Exact + fuzzy + review answered"] = (prf(pairs_from_clusters(after.clusters), gold), len(after.reviews), None)

    # Ceiling: send every candidate pair (score >= 0.01) to an always-right reviewer. Pairs still missed
    # here share no identifier and no similar name, so no matcher could link them from this data.
    wide = resolve(contacts, config=ResolverConfig(auto_merge=auto, review=0.01))
    dec2 = Decisions(same={(r.a, r.b) for r in wide.reviews if truth[r.a] == truth[r.b]},
                     different={(r.a, r.b) for r in wide.reviews if truth[r.a] != truth[r.b]})
    ceil = resolve(contacts, dec2, ResolverConfig(auto_merge=auto, review=0.01))
    results["Ceiling (every candidate reviewed)"] = (prf(pairs_from_clusters(ceil.clusters), gold), len(wide.reviews), None)

    n_people = len(set(truth.values()))
    n_msgs = sum(1 for _ in open(path))
    if verbose:
        print(f"Dataset: {path}: {n_msgs} messages, {len(contacts)} contacts, {n_people} real people, {len(gold)} true pairs")
        print(f"Thresholds: auto-merge >= {auto}, review >= {review}\n")
        print(f"{'Method':34} {'Precision':>9} {'Recall':>7} {'F1':>6} {'Review queue':>13}")
        for name, ((p, r, f, _), q, qt) in results.items():
            qs = f"{q} ({qt} same)" if qt is not None else str(q)
            print(f"{name:34} {p:9.3f} {r:7.3f} {f:6.3f} {qs:>13}")
        wrong = [l for l in full.links if truth[l.a] != truth[l.b]]
        if wrong:
            print(f"\nWrong automatic links ({len(wrong)}):")
            for l in wrong[:10]:
                print(f"  {l.kind}: {l.reason}")
    return results, full


def _uf_clusters(contacts, groups):
    parent = {c.id: c.id for c in contacts}

    def f(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for g in groups:
        for x in g[1:]:
            parent[f(x)] = f(g[0])
    out = defaultdict(list)
    for c in contacts:
        out[f(c.id)].append(c.id)
    return list(out.values())


if __name__ == "__main__":
    evaluate(sys.argv[1] if len(sys.argv) > 1 else "eval/data/test.jsonl")
