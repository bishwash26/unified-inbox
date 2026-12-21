"""Chatwoot integration: parse webhooks, verify signatures, merge contacts, send replies.

API shapes checked against developers.chatwoot.com (Dec 2026):
- merge:  POST /api/v1/accounts/{account_id}/actions/contact_merge {base_contact_id, mergee_contact_id}
          The mergee is deleted permanently. There is no undo.
- reply:  POST /api/v1/accounts/{account_id}/conversations/{conversation_id}/messages {content, message_type}
- auth:   Authorization: Bearer <token>
- webhook signature: X-Chatwoot-Signature = "sha256=" + HMAC-SHA256(secret, f"{X-Chatwoot-Timestamp}.{raw_body}")
The message_created payload isn't documented on those pages, so `parse_message_created` reads it
defensively. Check it against a real delivery before relying on it.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

CHANNEL_MAP = {
    "channel::whatsapp": "whatsapp", "channel::email": "email", "channel::webwidget": "webchat",
    "channel::sms": "sms", "channel::twiliosms": "sms", "channel::telegram": "telegram",
    "channel::instagram": "instagram", "channel::facebookpage": "facebook", "channel::line": "line",
    "channel::api": "api", "channel::voice": "phone",
}


@dataclass
class InboundMessage:
    external_id: str
    channel: str
    handle: str
    body: str
    sender_name: str = ""
    sent_at: datetime | None = None
    conversation_ref: str = ""
    direction: str = "in"
    profile_phone: str = ""
    profile_email: str = ""
    chatwoot_contact_id: int | None = None


def verify_signature(secret: str, timestamp: str | None, signature: str | None, raw_body: bytes,
                     max_age_s: int = 300) -> bool:
    if not secret:
        return True
    if not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > max_age_s:
            return False
    except ValueError:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _ts(v) -> datetime:
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def parse_message_created(payload: dict) -> InboundMessage | None:
    """Return None for events we ignore (other events, private notes, our own outgoing replies)."""
    if payload.get("event") != "message_created":
        return None
    if payload.get("private"):
        return None
    mtype = payload.get("message_type")
    if mtype not in ("incoming", 0, "0"):
        return None
    content = (payload.get("content") or "").strip()
    if not content:
        return None
    conv = payload.get("conversation") or {}
    sender = payload.get("sender") or (conv.get("meta") or {}).get("sender") or {}
    raw_channel = (conv.get("channel") or (payload.get("inbox") or {}).get("channel_type") or "").lower()
    channel = CHANNEL_MAP.get(raw_channel, raw_channel.replace("channel::", "") or "chatwoot")
    phone = sender.get("phone_number") or ""
    email = sender.get("email") or ""
    if channel in ("whatsapp", "sms", "phone") and phone:
        handle = phone
    elif channel == "email" and email:
        handle = email
    else:
        handle = sender.get("identifier") or (f"chatwoot:{sender['id']}" if sender.get("id") else "")
    if not handle:
        return None
    return InboundMessage(
        external_id=f"chatwoot:{payload.get('id')}", channel=channel, handle=str(handle), body=content,
        sender_name=sender.get("name") or "", sent_at=_ts(payload.get("created_at")),
        conversation_ref=f"chatwoot:{conv.get('id')}" if conv.get("id") else "",
        profile_phone=phone, profile_email=email,
        chatwoot_contact_id=sender.get("id") if isinstance(sender.get("id"), int) else None,
    )


class ChatwootClient:
    def __init__(self, base_url: str, account_id: str, token: str, transport: httpx.BaseTransport | None = None):
        self.base = f"{base_url.rstrip('/')}/api/v1/accounts/{account_id}"
        self.http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=15, transport=transport)

    def merge_contacts(self, base_contact_id: int, mergee_contact_id: int) -> None:
        r = self.http.post(f"{self.base}/actions/contact_merge",
                           json={"base_contact_id": base_contact_id, "mergee_contact_id": mergee_contact_id})
        r.raise_for_status()

    def send_reply(self, conversation_id: int, content: str) -> None:
        r = self.http.post(f"{self.base}/conversations/{conversation_id}/messages",
                           json={"content": content, "message_type": "outgoing", "private": False})
        r.raise_for_status()
