"""Turn one inbound message into identifiers for its contact. Shared by the app and the eval."""
from __future__ import annotations

from .extract import extract_all
from .normalize import normalize_email, normalize_name, normalize_phone
from .resolver import Ident

PHONE_CHANNELS = {"whatsapp", "sms", "phone", "call", "voice", "telegram_phone"}
EMAIL_CHANNELS = {"email"}


def handle_identifiers(channel: str, handle: str, region: str = "IN") -> list[Ident]:
    """The channel address itself (WhatsApp number, sender email, caller ID)."""
    ch = (channel or "").lower()
    out = []
    if ch in PHONE_CHANNELS:
        p = normalize_phone(handle, region)
        if p:
            out.append(Ident("phone", p, "handle"))
    elif ch in EMAIL_CHANNELS:
        e = normalize_email(handle)
        if e:
            out.append(Ident("email", e, "handle"))
    return out


def profile_identifiers(name: str | None = None, phone: str | None = None, email: str | None = None,
                        region: str = "IN") -> list[Ident]:
    """Fields a channel's contact profile gives us (display name, Chatwoot phone/email)."""
    out = []
    n = normalize_name(name)
    if n and len(n) > 1 and not _looks_like_handle(name or ""):
        out.append(Ident("name", n, "profile"))
    p = normalize_phone(phone, region)
    if p:
        out.append(Ident("phone", p, "profile"))
    e = normalize_email(email)
    if e:
        out.append(Ident("email", e, "profile"))
    return out


def body_identifiers(body: str, region: str = "IN", booking_pattern: str = "") -> list[Ident]:
    return [Ident(f.kind, f.value, "body", f.third_party) for f in extract_all(body or "", region, booking_pattern)]


def _looks_like_handle(name: str) -> bool:
    n = name.strip()
    return n.startswith("@") or any(ch.isdigit() for ch in n) or "_" in n or n.count(".") >= 1 and " " not in n
