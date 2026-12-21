"""Pull identifiers (phones, emails, booking refs, self-stated names) out of message text.

Deliberately dependency-light so it runs in milliseconds on a small server. A spaCy NER model
can be swapped into `extract_names` later if self-introductions turn out to be too narrow.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import phonenumbers

from .normalize import normalize_booking_ref, normalize_email, normalize_name

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# "booking ref ABC123", "reservation #HX-55821", "order no: 4411902", "confirmation code K7P2QX"
_CONTEXT_REF_RE = re.compile(
    r"\b(?:booking|reservation|order|ref(?:erence)?|confirmation|pnr|ticket)\s*"
    r"(?:#|no\.?|number|id|code|ref)?\s*[:#-]?\s*([A-Z0-9][A-Z0-9-]{3,14}[A-Z0-9])\b",
    re.IGNORECASE,
)
# Stand-alone shapes like BK-482913 or HX55821
_SHAPE_REF_RE = re.compile(r"\b([A-Z]{2,4}-?\d{4,8})\b")

_NAME_WORD = r"[A-Z][a-zA-Z'\-]+"
_INTRO_RES = [
    re.compile(rf"\bmy name is ({_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}})"),
    re.compile(rf"\bthis is ({_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}})(?=\s*(?:here|from|speaking|,|\.|$))"),
    re.compile(rf"\b[Ii]'?m ({_NAME_WORD}\s+{_NAME_WORD})(?=\s*(?:here|from|,|\.|$))"),
]
_SIGNOFF_RE = re.compile(
    rf"(?:thanks|thank you|regards|best|cheers|warm regards|sincerely)\s*,?\s*\n+\s*({_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}})\s*$",
    re.IGNORECASE,
)
# Phrases that mean the identifier that follows belongs to someone else
_THIRD_PARTY_RE = re.compile(
    r"\b(?:my|our)\s+(?:husband|wife|son|daughter|mother|mom|mum|father|dad|brother|sister|friend|colleague|"
    r"boss|assistant|partner|driver|manager)\b[^.,;\n]{0,30}$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Found:
    kind: str  # phone | email | booking | name
    value: str  # normalised
    raw: str
    third_party: bool = False  # mentioned as someone else's ("call my husband on ...")


def _is_third_party(text: str, start: int) -> bool:
    window = text[max(0, start - 60):start]
    return bool(_THIRD_PARTY_RE.search(window))


def extract_emails(text: str) -> list[Found]:
    out = []
    for m in EMAIL_RE.finditer(text or ""):
        v = normalize_email(m.group(0))
        if v:
            out.append(Found("email", v, m.group(0), _is_third_party(text, m.start())))
    return out


def extract_phones(text: str, region: str = "IN") -> list[Found]:
    out = []
    for m in phonenumbers.PhoneNumberMatcher(text or "", region, leniency=phonenumbers.Leniency.VALID):
        v = phonenumbers.format_number(m.number, phonenumbers.PhoneNumberFormat.E164)
        out.append(Found("phone", v, m.raw_string, _is_third_party(text, m.start)))
    return out


def extract_booking_refs(text: str, extra_pattern: str = "") -> list[Found]:
    text = text or ""
    seen: dict[str, Found] = {}
    patterns = [_CONTEXT_REF_RE, _SHAPE_REF_RE]
    if extra_pattern:
        patterns.append(re.compile(extra_pattern))
    for pat in patterns:
        for m in pat.finditer(text):
            raw = m.group(1) if m.groups() else m.group(0)
            v = normalize_booking_ref(raw)
            # A reference must contain a digit and not be a phone number or a plain year
            if not v or not re.search(r"\d", v) or len(v) < 5 or v.isdigit() and len(v) >= 10:
                continue
            seen.setdefault(v, Found("booking", v, raw))
    return list(seen.values())


def extract_names(text: str) -> list[Found]:
    text = text or ""
    out: dict[str, Found] = {}
    for pat in _INTRO_RES:
        for m in pat.finditer(text):
            v = normalize_name(m.group(1))
            if v and len(v) > 2:
                out.setdefault(v, Found("name", v, m.group(1)))
    m = _SIGNOFF_RE.search(text.strip())
    if m:
        v = normalize_name(m.group(1))
        if v and len(v) > 2:
            out.setdefault(v, Found("name", v, m.group(1)))
    return list(out.values())


def extract_all(text: str, region: str = "IN", booking_pattern: str = "") -> list[Found]:
    found = extract_emails(text) + extract_phones(text, region) + extract_booking_refs(text, booking_pattern)
    found += extract_names(text)
    return found
