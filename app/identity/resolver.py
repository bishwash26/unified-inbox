"""Identity resolution: which contacts (one per channel address) are the same person.

Pure function, no database: `resolve(contacts, decisions, config)` returns clusters, the evidence for
each link, and the pairs a person should review. The app re-runs it after each change, which keeps the
result reproducible and lets a staff "these are different" decision undo an earlier automatic link.

Stages
1. Human decisions: "same person" answers are must-links; "different" answers are cannot-links
   that no automatic rule may cross.
2. Exact links on hard identifiers (phone, email). A channel address (WhatsApp number, email sender,
   caller ID) links automatically. A phone or email only *mentioned* in a message links automatically
   when the names agree, and goes to review when they don't. Identifiers mentioned as someone else's
   ("call my husband on ...") never link. An identifier shared by many contacts is treated as a shared
   line (front desk, family phone) and never links on its own.
3. Fuzzy scoring between the remaining groups: name similarity (Jaro-Winkler, nicknames, initials,
   phonetic codes) plus shared booking references, minus conflicting phones/emails. The score is
   turned into a probability; above `auto_merge` links automatically, between `review` and `auto_merge`
   goes to the review queue, below `review` stays separate.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .similarity import best_name_similarity, phonetic_key

STRONG_KINDS = ("phone", "email")
OWNER_SOURCES = ("handle", "profile")
HUB_LIMIT = 6


@dataclass
class Ident:
    kind: str
    value: str
    source: str = "body"  # handle | profile | body
    third_party: bool = False


@dataclass
class ContactRecord:
    id: int
    channel: str
    names: set[str] = field(default_factory=set)
    identifiers: list[Ident] = field(default_factory=list)


@dataclass
class Decisions:
    same: set[tuple[int, int]] = field(default_factory=set)
    different: set[tuple[int, int]] = field(default_factory=set)


@dataclass
class ResolverConfig:
    auto_merge: float = 0.97
    review: float = 0.5
    fuzzy_enabled: bool = True
    hub_limit: int = HUB_LIMIT


@dataclass
class Link:
    a: int
    b: int
    kind: str  # human | exact | fuzzy
    reason: str
    score: float = 1.0


@dataclass
class ReviewPair:
    a: int
    b: int
    score: float
    reasons: list[str]


@dataclass
class Resolution:
    clusters: list[list[int]]
    links: list[Link]
    reviews: list[ReviewPair]

    def cluster_of(self) -> dict[int, int]:
        out = {}
        for i, c in enumerate(self.clusters):
            for cid in c:
                out[cid] = i
        return out


def _pair(a: int, b: int) -> tuple[int, int]:
    return (a, b) if a < b else (b, a)


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


class _Clusters:
    def __init__(self, ids, different):
        self.parent = {i: i for i in ids}
        self.members = {i: {i} for i in ids}
        self.cannot = defaultdict(set)
        for a, b in different:
            self.cannot[a].add(b)
            self.cannot[b].add(a)

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def blocked(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        small, big = (ra, rb) if len(self.members[ra]) < len(self.members[rb]) else (rb, ra)
        big_members = self.members[big]
        return any(self.cannot[m] & big_members for m in self.members[small])

    def union(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb or self.blocked(a, b):
            return False
        if len(self.members[ra]) < len(self.members[rb]):
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.members[ra] |= self.members.pop(rb)
        return True


def _profile(cl: _Clusters, root: int, by_id: dict[int, ContactRecord]):
    names, phones, emails, bookings = set(), set(), set(), set()
    for cid in cl.members[root]:
        c = by_id[cid]
        names |= c.names
        for i in c.identifiers:
            if i.third_party:
                continue
            if i.kind == "phone":
                phones.add(i.value)
            elif i.kind == "email":
                emails.add(i.value)
            elif i.kind == "booking":
                bookings.add(i.value)
            elif i.kind == "name":
                names.add(i.value)
    return names, phones, emails, bookings


def score_groups(pa, pb) -> tuple[float, list[str]]:
    """Fellegi-Sunter style evidence weights -> probability that two groups are one person."""
    names_a, phones_a, emails_a, books_a = pa
    names_b, phones_b, emails_b, books_b = pb
    w, reasons = 0.0, []
    ns = best_name_similarity(names_a, names_b)
    if ns is not None:
        if ns >= 0.97:
            w += 4; reasons.append("same name")
        elif ns >= 0.88:
            w += 3; reasons.append(f"very similar names ({ns:.2f})")
        elif ns >= 0.85:
            w += 2; reasons.append(f"similar names ({ns:.2f})")
        elif ns >= 0.8:
            w += 1; reasons.append(f"loosely similar names ({ns:.2f})")
        else:
            w -= 3; reasons.append(f"different names ({ns:.2f})")
        single = any(len(n.split()) == 1 for n in names_a) or any(len(n.split()) == 1 for n in names_b)
        full_a = {n for n in names_a if len(n.split()) > 1}
        full_b = {n for n in names_b if len(n.split()) > 1}
        if single and not (full_a and full_b and best_name_similarity(full_a, full_b) >= 0.97):
            w -= 1; reasons.append("only a first name on one side")
    shared_books = books_a & books_b
    if shared_books:
        w += 4; reasons.append(f"same booking reference {sorted(shared_books)[0]}")
    if phones_a and phones_b and not (phones_a & phones_b):
        w -= 2; reasons.append("different phone numbers")
    if emails_a and emails_b and not (emails_a & emails_b):
        w -= 1; reasons.append("different email addresses")
    return _sigmoid(w - 4), reasons


def _blocking_keys(profile) -> set[str]:
    names, _, _, books = profile
    keys = {f"b:{b}" for b in books}
    for n in names:
        toks = n.split()
        pk = phonetic_key(n).split()
        if len(toks) >= 2:
            keys.add(f"n:{pk[0]}|{pk[-1]}")
            keys.add(f"l:{toks[0][0]}|{pk[-1]}")
        keys.add(f"f:{pk[0]}")
    return keys


def resolve(contacts: list[ContactRecord], decisions: Decisions | None = None,
            config: ResolverConfig | None = None) -> Resolution:
    decisions = decisions or Decisions()
    config = config or ResolverConfig()
    by_id = {c.id: c for c in contacts}
    cl = _Clusters(by_id.keys(), {_pair(*p) for p in decisions.different if p[0] in by_id and p[1] in by_id})
    links: list[Link] = []
    reviews: dict[tuple[int, int], ReviewPair] = {}

    def add_review(a, b, score, reasons):
        key = _pair(a, b)
        if cl.find(a) == cl.find(b) or cl.blocked(a, b):
            return
        if key not in reviews or reviews[key].score < score:
            reviews[key] = ReviewPair(key[0], key[1], round(score, 3), reasons)

    # 1. human "same person" decisions
    for a, b in sorted(decisions.same):
        if a in by_id and b in by_id and cl.union(a, b):
            links.append(Link(a, b, "human", "staff confirmed same person"))

    # 2. exact links on phone / email
    groups: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for c in contacts:
        for i in c.identifiers:
            if i.kind in STRONG_KINDS and not i.third_party:
                groups[(i.kind, i.value)].append((c.id, i.source))
    for (kind, value), members in sorted(groups.items()):
        ids = sorted({cid for cid, _ in members})
        if len(ids) < 2:
            continue
        if len(ids) > config.hub_limit:
            continue  # shared line: never links on its own
        owner = {cid for cid, src in members if src in OWNER_SOURCES}
        anchor = min(owner) if owner else ids[0]
        for cid in ids:
            if cid == anchor or cl.find(cid) == cl.find(anchor):
                continue
            both_owner = cid in owner and anchor in owner
            na = _profile(cl, cl.find(anchor), by_id)[0]
            nb = _profile(cl, cl.find(cid), by_id)[0]
            ns = best_name_similarity(na, nb)
            label = f"same {kind} {value}"
            if ns is None or ns >= 0.8:
                how = "on both channels" if both_owner else "mentioned in a message"
                if cl.union(anchor, cid):
                    links.append(Link(anchor, cid, "exact", f"{label} ({how})"))
            else:
                why = "shared phone?" if kind == "phone" else "shared inbox?"
                add_review(anchor, cid, 0.6 if both_owner else 0.5,
                           [label, f"but names differ ({ns:.2f}), {why}"])

    # 3. fuzzy scoring between remaining groups
    if config.fuzzy_enabled:
        roots = {cl.find(c) for c in by_id}
        profiles = {r: _profile(cl, r, by_id) for r in roots}
        blocks: dict[str, list[int]] = defaultdict(list)
        for r, p in profiles.items():
            for k in _blocking_keys(p):
                blocks[k].append(r)
        cand: dict[tuple[int, int], float] = {}
        for k, rs in blocks.items():
            if len(rs) < 2 or len(rs) > 60:
                continue
            for i in range(len(rs)):
                for j in range(i + 1, len(rs)):
                    key = _pair(rs[i], rs[j])
                    if key not in cand:
                        cand[key] = score_groups(profiles[key[0]], profiles[key[1]])[0]
        for (a, b), _p in sorted(cand.items(), key=lambda kv: (-kv[1], kv[0])):
            ra, rb = cl.find(a), cl.find(b)
            if ra == rb:
                continue
            p, reasons = score_groups(_profile(cl, ra, by_id), _profile(cl, rb, by_id))  # re-score on current groups
            if p >= config.auto_merge:
                if cl.union(ra, rb):
                    links.append(Link(a, b, "fuzzy", "; ".join(reasons), round(p, 3)))
            elif p >= config.review:
                add_review(min(cl.members[ra]), min(cl.members[rb]), p, reasons)

    # drop reviews that later links made moot
    final_reviews = [r for r in reviews.values() if cl.find(r.a) != cl.find(r.b) and not cl.blocked(r.a, r.b)]
    clusters = sorted((sorted(m) for m in cl.members.values()), key=lambda m: m[0])
    return Resolution(clusters, links, sorted(final_reviews, key=lambda r: -r.score))
