import hashlib
import hmac
import json
import time

import httpx
import pytest

from tests.conftest import csrf, ingest_key, login

SECRET = "app-secret-123"


@pytest.fixture()
def meta_on(client, monkeypatch):
    from app import meta
    from app.config import get_settings
    s = get_settings()
    for k, v in {"meta_app_secret": SECRET, "meta_verify_token": "verify-me", "whatsapp_access_token": "wa-tok",
                 "instagram_access_token": "ig-tok"}.items():
        monkeypatch.setattr(s, k, v)
    calls = []

    def handler(request):
        body = json.loads(request.content) if request.content else None
        calls.append((request.method, str(request.url), request.headers.get("authorization"), body))
        if request.method == "GET":  # Instagram profile lookup
            return httpx.Response(200, json={"name": "Neha Kapoor", "username": "neha.k"})
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
    monkeypatch.setattr(meta, "transport", httpx.MockTransport(handler))
    login(client)
    client.calls = calls
    client.key = ingest_key(client)
    return client


def _post(c, payload, secret=SECRET):
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return c.post(f"/webhooks/meta/{c.key}", content=raw, headers={"X-Hub-Signature-256": sig})


def wa(mid, text, ts=None, wa_id="919812345678", name="Neha Kapoor"):
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "15550001111", "phone_number_id": "PNID"},
        "contacts": [{"profile": {"name": name}, "wa_id": wa_id}],
        "messages": [{"from": wa_id, "id": mid, "timestamp": str(ts or int(time.time())), "type": "text",
                      "text": {"body": text}}]}}]}]}


def ig(mid, text, sender="IGSID1", echo=False):
    msg = {"mid": mid, "text": text}
    if echo:
        msg["is_echo"] = True
    return {"object": "instagram", "entry": [{"id": "IGBIZ", "time": int(time.time()), "messaging": [{
        "sender": {"id": "IGBIZ" if echo else sender}, "recipient": {"id": sender if echo else "IGBIZ"},
        "timestamp": int(time.time() * 1000), "message": msg}]}]}


def test_meta_verification_handshake(meta_on):
    c = meta_on
    ok = c.get(f"/webhooks/meta/{c.key}", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                  "hub.challenge": "1158201444"})
    assert ok.status_code == 200 and ok.text == "1158201444"
    bad = c.get(f"/webhooks/meta/{c.key}", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "1"})
    assert bad.status_code == 403
    assert c.get("/webhooks/meta/wrong-key", params={"hub.verify_token": "verify-me"}).status_code == 401


def test_signature_is_required(meta_on):
    assert _post(meta_on, wa("wamid.1", "hi?"), secret="wrong").status_code == 401
    assert meta_on.post(f"/webhooks/meta/{meta_on.key}", json=wa("wamid.1", "hi?")).status_code == 401


def test_whatsapp_and_instagram_in_one_card_replied_per_channel(meta_on):
    c = meta_on
    assert _post(c, wa("wamid.1", "Can I have early checkin please?")).json() == {"created": 1}
    assert _post(c, wa("wamid.1", "Can I have early checkin please?")).json() == {"created": 0}  # Meta retries
    assert _post(c, ig("m.1", "can I get free spa?")).json() == {"created": 1}
    assert _post(c, ig("m.2", "Sure, let me check", echo=True)).json() == {"created": 0}  # our own reply
    assert ("GET", "https://graph.instagram.com/v26.0/IGSID1?fields=name%2Cusername", "Bearer ig-tok", None) in c.calls

    # Instagram gives no phone number, so the match by name waits for staff to confirm
    from app.db import SessionLocal
    from app.models import ReviewItem
    db = SessionLocal()
    rid = db.query(ReviewItem).filter_by(status="pending").one().id
    db.close()
    c.post(f"/review/{rid}", data={"decision": "same", "csrf": csrf(c)})
    people = c.get("/api/v1/people").json()
    assert len(people) == 1 and {x["channel"] for x in people[0]["channels"]} == {"whatsapp", "instagram"}
    qs = people[0]["open_questions"]
    early = next(q["id"] for q in qs if "early" in q["text"].lower())
    spa = next(q["id"] for q in qs if "spa" in q["text"].lower())

    c.calls.clear()
    c.post(f"/people/{people[0]['id']}/reply", data={"csrf": csrf(c), "send": "1",
                                                      f"answer_{early}": "Yes, from 11 am.",
                                                      f"answer_{spa}": "Guests get 20% off the spa."})
    assert sorted(c.calls) == sorted([
        ("POST", "https://graph.facebook.com/v26.0/PNID/messages", "Bearer wa-tok",
         {"messaging_product": "whatsapp", "recipient_type": "individual", "to": "919812345678", "type": "text",
          "text": {"body": "Yes, from 11 am."}}),
        ("POST", "https://graph.instagram.com/v26.0/me/messages", "Bearer ig-tok",
         {"recipient": {"id": "IGSID1"}, "message": {"text": "Guests get 20% off the spa."}}),
    ])
    assert c.get("/api/v1/people").json()[0]["open_questions"] == []


def test_no_reply_after_24_hours(meta_on):
    c = meta_on
    _post(c, wa("wamid.old", "Can I have early checkin please?", ts=int(time.time()) - 30 * 3600))
    p = c.get("/api/v1/people").json()[0]
    qid = p["open_questions"][0]["id"]
    c.calls.clear()
    r = c.post(f"/people/{p['id']}/reply", data={"csrf": csrf(c), "send": "1", f"answer_{qid}": "Yes"})
    assert c.calls == [] and "over 24 hours" in r.text
    assert len(c.get("/api/v1/people").json()[0]["open_questions"]) == 1  # still waiting, answer kept


def test_meta_error_is_reported(meta_on, monkeypatch):
    from app import meta
    monkeypatch.setattr(meta, "transport", httpx.MockTransport(
        lambda r: httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}})))
    c = meta_on
    _post(c, wa("wamid.2", "Can I have early checkin please?"))
    p = c.get("/api/v1/people").json()[0]
    r = c.post(f"/people/{p['id']}/reply", data={"csrf": csrf(c), "send": "1",
                                                  f"answer_{p['open_questions'][0]['id']}": "Yes"})
    assert "24-hour reply window" in r.text


def test_statuses_and_non_text_messages():
    from app.meta import parse_whatsapp
    payload = wa("wamid.3", "x")
    v = payload["entry"][0]["changes"][0]["value"]
    v["messages"][0] = {"from": "919812345678", "id": "wamid.3", "timestamp": "1", "type": "image",
                        "image": {"caption": "my room"}}
    v["statuses"] = [{"id": "wamid.out", "status": "delivered"}]
    out = parse_whatsapp(payload)
    assert len(out) == 1 and out[0].body == "[image message] my room" and out[0].handle == "+919812345678"
    assert parse_whatsapp({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages",
        "value": {"statuses": [{"id": "x"}]}}]}]}) == []


def test_split_long_instagram_reply():
    from app.meta import split_bytes
    parts = split_bytes("é" * 900, 1000)
    assert [len(p.encode()) for p in parts] == [1000, 800]
