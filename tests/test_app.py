import hashlib
import hmac
import json
import time

import httpx

from tests.conftest import csrf, ingest_key, login


def test_pages_need_sign_in(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/api/v1/people").status_code == 401


def test_first_user_owns_org_and_strangers_are_refused(client):
    login(client, "owner@example.com")
    assert client.get("/").status_code == 200
    client.cookies.clear()
    r = client.post("/auth/dev-login", data={"email": "stranger@example.com"}, follow_redirects=False)
    assert "not-invited" in r.headers["location"]


def test_invited_member_can_sign_in(client):
    login(client)
    client.post("/settings/invite", data={"email": "staff@example.com", "csrf": csrf(client)})
    client.cookies.clear()
    login(client, "staff@example.com")
    assert client.get("/settings").status_code == 200
    r = client.post("/settings/invite", data={"email": "x@example.com", "csrf": csrf(client)})
    assert r.status_code == 403  # staff can't invite


def test_forms_reject_missing_csrf(client):
    login(client)
    assert client.post("/settings/invite", data={"email": "a@b.co"}).status_code == 403


def test_dev_login_disabled_in_production(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "app_env", "production")
    assert client.post("/auth/dev-login", data={"email": "a@b.co"}).status_code == 404


def test_ingest_links_channels_and_builds_questions(client):
    login(client)
    key = ingest_key(client)
    assert client.post("/api/v1/messages", json={"channel": "whatsapp", "handle": "x", "body": "hi"}).status_code == 401
    msgs = [
        {"external_id": "1", "channel": "whatsapp", "handle": "+91 98123 45678", "sender_name": "Priya",
         "body": "Can I check in early on Dec 24?"},
        {"external_id": "2", "channel": "email", "handle": "Priya.Sharma@gmail.com", "sender_name": "Priya Sharma",
         "body": "Hello,\n\nCould you send the GST invoice? My WhatsApp is 098123 45678.\n\nThanks,\nPriya Sharma"},
        {"external_id": "3", "channel": "whatsapp", "handle": "+919988776655", "sender_name": "Amit Verma",
         "body": "Do you have parking?"},
    ]
    r = client.post("/api/v1/messages", json=msgs, headers={"X-Ingest-Key": key})
    assert r.json() == {"received": 3, "created": 3}
    # idempotent
    assert client.post("/api/v1/messages", json=msgs[0], headers={"X-Ingest-Key": key}).json()["created"] == 0
    people = client.get("/api/v1/people").json()
    assert len(people) == 2
    priya = next(p for p in people if len(p["channels"]) == 2)
    assert priya["name"] == "Priya Sharma"
    assert len(priya["open_questions"]) == 2
    page = client.get(f"/people/{priya['id']}")
    assert page.status_code == 200 and "same phone" in page.text


def test_review_decision_links_people(client):
    login(client)
    key = ingest_key(client)
    client.post("/api/v1/messages", headers={"X-Ingest-Key": key}, json=[
        {"external_id": "a", "channel": "whatsapp", "handle": "+919812345678", "sender_name": "Vikram Singh", "body": "Is breakfast included?"},
        {"external_id": "b", "channel": "webchat", "handle": "web-1", "sender_name": "Vikram Singh", "body": "Do you have parking?"},
    ])
    assert len(client.get("/api/v1/people").json()) == 2
    page = client.get("/review")
    assert "Same person" in page.text
    from app.db import SessionLocal
    from app.models import ReviewItem
    db = SessionLocal()
    rid = db.query(ReviewItem).filter_by(status="pending").one().id
    db.close()
    client.post(f"/review/{rid}", data={"decision": "same", "csrf": csrf(client)})
    people = client.get("/api/v1/people").json()
    assert len(people) == 1 and len(people[0]["channels"]) == 2


def test_separate_undoes_a_link(client):
    login(client)
    key = ingest_key(client)
    client.post("/api/v1/messages", headers={"X-Ingest-Key": key}, json=[
        {"external_id": "a", "channel": "whatsapp", "handle": "+919812345678", "sender_name": "Priya", "body": "hello?"},
        {"external_id": "b", "channel": "phone", "handle": "09812345678", "body": "[call] need a taxi please"},
    ])
    people = client.get("/api/v1/people").json()
    assert len(people) == 1
    from app.db import SessionLocal
    from app.models import Contact
    db = SessionLocal()
    cid = db.query(Contact).filter_by(channel="phone").one().id
    db.close()
    client.post(f"/contacts/{cid}/separate", data={"csrf": csrf(client)})
    assert len(client.get("/api/v1/people").json()) == 2


def _chatwoot_payload(mid=101, content="Can I get a late checkout?"):
    return {"event": "message_created", "id": mid, "content": content, "message_type": "incoming",
            "created_at": "2026-12-20T10:00:00Z", "private": False,
            "conversation": {"id": 55, "channel": "Channel::Whatsapp"},
            "sender": {"id": 9, "name": "Neha Kapoor", "phone_number": "+919812345678", "email": None, "type": "contact"}}


def test_chatwoot_webhook_with_signature(client, monkeypatch):
    login(client)
    key = ingest_key(client)
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "chatwoot_webhook_secret", "s3cret")
    raw = json.dumps(_chatwoot_payload()).encode()
    assert client.post(f"/webhooks/chatwoot/{key}", content=raw).status_code == 401
    ts = str(int(time.time()))
    sig = "sha256=" + hmac.new(b"s3cret", f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    r = client.post(f"/webhooks/chatwoot/{key}", content=raw,
                    headers={"X-Chatwoot-Timestamp": ts, "X-Chatwoot-Signature": sig})
    assert r.json() == {"created": True}
    people = client.get("/api/v1/people").json()
    assert people[0]["name"] == "Neha Kapoor" and people[0]["channels"][0]["channel"] == "whatsapp"
    # outgoing messages and other events are ignored
    out = dict(_chatwoot_payload(102), message_type="outgoing")
    raw2 = json.dumps(out).encode()
    sig2 = "sha256=" + hmac.new(b"s3cret", f"{ts}.".encode() + raw2, hashlib.sha256).hexdigest()
    assert client.post(f"/webhooks/chatwoot/{key}", content=raw2,
                       headers={"X-Chatwoot-Timestamp": ts, "X-Chatwoot-Signature": sig2}).json() == {"ignored": True}


def test_answer_sends_via_chatwoot(client, monkeypatch):
    login(client)
    key = ingest_key(client)
    client.post(f"/webhooks/chatwoot/{key}", json=_chatwoot_payload())
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "chatwoot_base_url", "https://chat.example.com")
    monkeypatch.setattr(s, "chatwoot_account_id", "1")
    monkeypatch.setattr(s, "chatwoot_api_token", "tok")
    sent = []

    def handler(request):
        sent.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={})
    from app import services
    real = services.answer_question
    monkeypatch.setattr(services, "answer_question",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    qid = client.get("/api/v1/people").json()[0]["open_questions"][0]["id"]
    client.post(f"/questions/{qid}/answer", data={"answer": "Yes, until 1 pm.", "send": "1", "csrf": csrf(client)})
    assert sent == [("https://chat.example.com/api/v1/accounts/1/conversations/55/messages", "Bearer tok",
                     {"content": "Yes, until 1 pm.", "message_type": "outgoing", "private": False})]
    assert client.get("/api/v1/people").json()[0]["open_questions"] == []


def test_supabase_token_verification(client, monkeypatch):
    import jwt as pyjwt
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "auth_mode", "supabase")
    monkeypatch.setattr(s, "supabase_jwt_secret", "x" * 40)
    good = pyjwt.encode({"sub": "u1", "email": "Owner@Example.com", "aud": "authenticated", "exp": int(time.time()) + 60},
                        "x" * 40, algorithm="HS256")
    bad = pyjwt.encode({"sub": "u1", "email": "a@b.co", "aud": "authenticated"}, "y" * 40, algorithm="HS256")
    assert client.post("/auth/session", json={"access_token": bad}).status_code == 401
    r = client.post("/auth/session", json={"access_token": good})
    assert r.json()["ok"] is True
    assert client.get("/").status_code == 200


def test_production_settings_validation(monkeypatch):
    import pytest
    from app.config import Settings
    s = Settings()
    s.app_env, s.auth_mode = "production", "dev"
    with pytest.raises(RuntimeError):
        s.validate()
