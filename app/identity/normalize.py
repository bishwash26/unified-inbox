"""Normalisers for the identifiers we link on."""
from __future__ import annotations

import re
import unicodedata

import phonenumbers

_TITLES = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "shri", "smt", "sri", "mx"}
# Small, editable nickname table. Maps a nickname to a canonical first name.
NICKNAMES = {
    "bob": "robert", "rob": "robert", "bobby": "robert",
    "bill": "william", "will": "william", "billy": "william",
    "mike": "michael", "mick": "michael",
    "liz": "elizabeth", "beth": "elizabeth", "lizzie": "elizabeth",
    "kate": "katherine", "katie": "katherine", "cathy": "katherine",
    "jim": "james", "jimmy": "james",
    "tom": "thomas", "tommy": "thomas",
    "alex": "alexander", "sasha": "alexander",
    "dan": "daniel", "danny": "daniel",
    "jen": "jennifer", "jenny": "jennifer",
    "chris": "christopher",
    "sam": "samuel",
    "nick": "nicholas",
    "abhi": "abhishek",
    "raj": "rajesh",
    "sid": "siddharth",
    "mohd": "mohammed", "muhammad": "mohammed", "mohamed": "mohammed", "mohammad": "mohammed",
}

_FREE_MAIL_DOTLESS = {"gmail.com", "googlemail.com"}


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def normalize_name(name: str | None) -> str:
    """Lowercase, strip accents/titles/punctuation, map nicknames. Returns '' when nothing usable."""
    if not name:
        return ""
    s = strip_accents(name).lower()
    s = re.sub(r"[^a-z\s'-]", " ", s)
    s = s.replace("-", " ").replace("'", "")
    tokens = [t for t in s.split() if t and t not in _TITLES]
    if not tokens:
        return ""
    tokens[0] = NICKNAMES.get(tokens[0], tokens[0])
    return " ".join(tokens)


def normalize_email(email: str | None) -> str:
    if not email:
        return ""
    e = email.strip().lower()
    if "@" not in e:
        return ""
    local, _, domain = e.rpartition("@")
    if domain in _FREE_MAIL_DOTLESS:
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    else:
        local = local.split("+", 1)[0]
    if not local or "." not in domain:
        return ""
    return f"{local}@{domain}"


def normalize_phone(raw: str | None, region: str = "IN") -> str:
    """Return E.164 (e.g. +919812345678) or '' if it isn't a valid number."""
    if not raw:
        return ""
    raw = raw.strip()
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    try:
        num = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException:
        return ""
    if not phonenumbers.is_valid_number(num):
        return ""
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164)


def normalize_booking_ref(ref: str | None) -> str:
    if not ref:
        return ""
    return re.sub(r"[^A-Z0-9]", "", ref.upper())
