"""One incoming message, whichever channel or connector it came from."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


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
