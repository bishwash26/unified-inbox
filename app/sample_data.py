"""A small made-up inbox for trying the app: a guesthouse's messages over the last two days.

Phone numbers come from ranges reserved for fiction (Australia's 0491 570 006-159 and the US 555-01xx),
and emails use example.com/.org/.net, so none of them belong to a real person. The set is built to show:
channels linked by the same number, a number mentioned in an email, a nickname plus a shared booking
reference, two different people with the same name, and a relative's number that must not link.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

# (hours ago, channel, handle, sender name, body, direction)
_ROWS = [
    (46, "whatsapp", "+61 491 570 110", "Priya", "Hi! Can I check in early on the 24th? My flight lands at 7 am.", "in"),
    (44, "email", "priya.sharma@example.com", "Priya Sharma",
     "Hello,\n\nCould you send the invoice for booking BK-4821? My WhatsApp is +61 491 570 110 if that's easier.\n\nThanks,\nPriya Sharma", "in"),
    (20, "phone", "+61491570110", "",
     "[call transcript] Hi, it's Priya Sharma again. I also need an airport pickup on the 24th, around 7:30.", "in"),
    (40, "webchat", "web-7f3a91", "Dan Okafor", "Do you have parking for a van? We're on booking BK-5093.", "in"),
    (30, "email", "daniel.okafor@example.org", "Daniel Okafor",
     "Hi there,\n\nIs breakfast included with booking BK-5093? We'll be two adults and a toddler, so a cot would help.\n\nDaniel", "in"),
    (26, "whatsapp", "+1 212 555 0142", "Meera Iyer", "Is the rooftop open for a birthday dinner on the 31st? We'd be 8 people.", "in"),
    (9, "email", "meera.iyer@example.net", "Meera Iyer",
     "Hello,\n\nPlease cancel booking BK-6110, I'm no longer travelling. Will the deposit be refunded?\n\nMeera Iyer", "in"),
    (12, "instagram", "@tom.wanders", "Tom", "Do you allow dogs? Asking for a small terrier.", "in"),
    (3, "whatsapp", "+61 491 570 133", "Tom Becker",
     "The AC in room 12 isn't working and nobody answered at reception. It's really hot, can someone come up?", "in"),
    (16, "whatsapp", "+61 491 570 145", "Anita Rao",
     "Booking BK-7002 is for me and my husband Raj. If you can't reach me, call my husband on +61 491 570 158.", "in"),
    (14, "phone", "+61 491 570 158", "Raj Rao",
     "[call transcript] Raj Rao here, about booking BK-7002. Can we get an extra bed for our son?", "in"),
    (15, "whatsapp", "+61 491 570 145", "Front desk", "Hi Anita, noted. We'll call Raj if we can't reach you.", "out"),
]


def sample_rows(now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = []
    for i, (hours, channel, handle, name, body, direction) in enumerate(_ROWS):
        out.append({"external_id": f"sample-{i + 1}", "channel": channel, "handle": handle, "sender_name": name,
                    "body": body, "direction": direction, "sent_at": now - timedelta(hours=hours),
                    "conversation_ref": f"sample-{channel}-{handle}"})
    return out
