"""Direct WhatsApp (Cloud API) and Instagram (Instagram API with Instagram Login) connections. No middleman.

Checked against developers.facebook.com (Dec 2026, Graph API v26.0):
- Webhook check: GET ?hub.mode=subscribe&hub.verify_token=...&hub.challenge=... -> answer 200 with the challenge.
- Payload signature: X-Hub-Signature-256 = "sha256=" + HMAC-SHA256(app secret, raw body).
- WhatsApp send: POST https://graph.facebook.com/{v}/{phone_number_id}/messages
  {"messaging_product": "whatsapp", "recipient_type": "individual", "to": ..., "type": "text", "text": {"body": ...}}
- Instagram send: POST https://graph.instagram.com/{v}/me/messages {"recipient": {"id": IGSID}, "message": {"text": ...}}
  (text up to 1000 bytes).
- Instagram name: GET https://graph.instagram.com/{v}/{IGSID}?fields=name,username (works once they've messaged you).

Both channels allow free-form replies only within 24 hours of the customer's last message. After that WhatsApp needs an
approved template message, which this app doesn't send, so it reports the reply as not sent instead.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone

import httpx

from .inbound import InboundMessage

log = logging.getLogger(__name__)

REPLY_WINDOW = timedelta(hours=24)
WA_OUTSIDE_WINDOW = 131047  # WhatsApp error: more than 24 hours since the customer's last message
transport: httpx.BaseTransport | None = None  # tests swap in a mock


class MetaError(RuntimeError):
    pass


def verify_signature(app_secrets: list[str], header: str | None, raw_body: bytes) -> bool:
    """True if the body was signed with any of the configured app secrets (Meta app and Instagram app can differ)."""
    if not header or not header.startswith("sha256="):
        return False
    given = header.split("=", 1)[1].strip().lower()
    for secret in app_secrets:
        if secret and hmac.compare_digest(hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest(), given):
            return True
    return False


def _ts(seconds) -> datetime:
    try:
        v = float(seconds)
        if v > 1e12:  # Instagram sends milliseconds
            v /= 1000
        return datetime.fromtimestamp(v, tz=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _wa_body(m: dict) -> str:
    t = m.get("type")
    if t == "text":
        return (m.get("text") or {}).get("body", "")
    if t == "button":
        return (m.get("button") or {}).get("text", "")
    if t == "interactive":
        i = m.get("interactive") or {}
        return (i.get("button_reply") or i.get("list_reply") or {}).get("title", "")
    caption = (m.get(t) or {}).get("caption", "") if isinstance(m.get(t), dict) else ""
    return f"[{t or 'unknown'} message]" + (f" {caption}" if caption else "")


def parse_whatsapp(payload: dict) -> list[InboundMessage]:
    """Customer messages from a WhatsApp webhook. Delivery receipts (statuses) are ignored."""
    out = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            if change.get("field") != "messages":
                continue
            v = change.get("value") or {}
            phone_number_id = (v.get("metadata") or {}).get("phone_number_id", "")
            names = {c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in v.get("contacts") or []}
            for m in v.get("messages") or []:
                sender = str(m.get("from") or "")
                body = _wa_body(m).strip()
                if not sender or not body or not m.get("id"):
                    continue
                phone = "+" + sender.lstrip("+")
                out.append(InboundMessage(
                    external_id=f"wa:{m['id']}", channel="whatsapp", handle=phone, body=body,
                    sender_name=names.get(sender, ""), sent_at=_ts(m.get("timestamp")),
                    conversation_ref=f"wa:{phone_number_id}:{sender.lstrip('+')}", profile_phone=phone))
    return out


def parse_instagram(payload: dict) -> list[InboundMessage]:
    """Customer DMs from an Instagram webhook. Our own replies (echoes) are ignored."""
    out = []
    for entry in payload.get("entry") or []:
        account = str(entry.get("id") or "")
        for ev in entry.get("messaging") or []:
            msg = ev.get("message") or {}
            if not msg or msg.get("is_echo") or msg.get("is_deleted"):
                continue
            sender = str((ev.get("sender") or {}).get("id") or "")
            if not sender or sender == account or not msg.get("mid"):
                continue
            body = (msg.get("text") or "").strip()
            if not body and msg.get("attachments"):
                body = f"[{(msg['attachments'][0] or {}).get('type', 'attachment')}]"
            if not body:
                continue
            out.append(InboundMessage(
                external_id=f"ig:{msg['mid']}", channel="instagram", handle=f"ig:{sender}", body=body,
                sent_at=_ts(ev.get("timestamp")), conversation_ref=f"ig:{account}:{sender}"))
    return out


class MetaClient:
    def __init__(self, graph_version: str, whatsapp_token: str = "", instagram_token: str = ""):
        self.v = graph_version
        self.wa_token = whatsapp_token
        self.ig_token = instagram_token
        self.http = httpx.Client(timeout=15, transport=transport)

    def _post(self, url: str, token: str, body: dict) -> dict:
        r = self.http.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
        if r.status_code >= 400:
            try:
                err = r.json().get("error") or {}
            except ValueError:
                err = {}
            code = err.get("code")
            if code == WA_OUTSIDE_WINDOW:
                raise MetaError("outside WhatsApp's 24-hour reply window (needs an approved template)")
            raise MetaError(f"Meta error {r.status_code}" + (f" ({code}: {err.get('message', '')[:120]})" if code else ""))
        return r.json()

    def send_whatsapp(self, phone_number_id: str, to: str, text: str) -> None:
        if not self.wa_token:
            raise MetaError("WHATSAPP_ACCESS_TOKEN isn't set")
        self._post(f"https://graph.facebook.com/{self.v}/{phone_number_id}/messages", self.wa_token, {
            "messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
            "type": "text", "text": {"body": text[:4096]}})

    def send_instagram(self, igsid: str, text: str) -> None:
        if not self.ig_token:
            raise MetaError("INSTAGRAM_ACCESS_TOKEN isn't set")
        for part in split_bytes(text, 1000):  # Instagram caps a message at 1000 bytes
            self._post(f"https://graph.instagram.com/{self.v}/me/messages", self.ig_token,
                       {"recipient": {"id": igsid}, "message": {"text": part}})

    def instagram_name(self, igsid: str) -> str:
        """The customer's Instagram name (or @username). Empty if it can't be read."""
        if not self.ig_token:
            return ""
        try:
            r = self.http.get(f"https://graph.instagram.com/{self.v}/{igsid}", params={"fields": "name,username"},
                              headers={"Authorization": f"Bearer {self.ig_token}"})
            if r.status_code != 200:
                return ""
            d = r.json()
            return d.get("name") or (f"@{d['username']}" if d.get("username") else "")
        except (httpx.HTTPError, ValueError):
            return ""


def split_bytes(text: str, limit: int) -> list[str]:
    parts, cur = [], ""
    for ch in text:
        if len((cur + ch).encode()) > limit:
            parts.append(cur)
            cur = ""
        cur += ch
    return parts + ([cur] if cur else [])
