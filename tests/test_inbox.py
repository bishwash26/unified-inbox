import json
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx

from tests.conftest import csrf, ingest_key, login


def _cw(mid, conv, channel, content, sender_id=9):
    return {"event": "message_created", "id": mid, "content": content, "message_type": "incoming",
            "created_at": f"2026-12-20T10:0{mid % 10}:00Z", "private": False,
            "conversation": {"id": conv, "channel": channel},
            "sender": {"id": sender_id, "name": "Neha Kapoor", "phone_number": "+919812345678", "email": None}}


def _chatwoot_on(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "chatwoot_base_url", "https://chat.example.com")
    monkeypatch.setattr(s, "chatwoot_account_id", "1")
    monkeypatch.setattr(s, "chatwoot_api_token", "tok")
    sent = []

    def handler(request):
        sent.append((str(request.url).rsplit("/conversations/", 1)[1], json.loads(request.content)["content"]))
        return httpx.Response(200, json={})
    from app import services
    real = services.send_answers
    monkeypatch.setattr(services, "send_answers",
                        lambda *a, **k: real(*a, **{**k, "transport": httpx.MockTransport(handler)}))
    return sent


def test_questions_from_every_channel_answered_once_and_sent_back_per_channel(client, monkeypatch):
    login(client)
    key = ingest_key(client)
    client.post(f"/webhooks/chatwoot/{key}", json=_cw(101, 55, "Channel::Whatsapp", "Can I have early checkin please?"))
    client.post(f"/webhooks/chatwoot/{key}", json=_cw(102, 77, "Channel::Instagram", "can I get free spa?", sender_id=12))
    people = client.get("/api/v1/people").json()
    assert len(people) == 1 and {c["channel"] for c in people[0]["channels"]} == {"whatsapp", "instagram"}
    qs = {q["text"].lower(): q["id"] for q in people[0]["open_questions"]}
    early = next(v for k, v in qs.items() if "early checkin" in k)
    spa = next(v for k, v in qs.items() if "spa" in k)

    page = client.get("/").text  # both questions on one card, each tagged with its channel
    assert page.count(f'action="/people/{people[0]["id"]}/reply"') == 1
    assert "early checkin" in page and "free spa" in page and "ch-instagram" in page

    sent = _chatwoot_on(monkeypatch)
    r = client.post(f"/people/{people[0]['id']}/reply", data={
        "csrf": csrf(client), "send": "1",
        f"answer_{early}": "Yes, from 11 am.", f"answer_{spa}": "The spa is 20% off for guests."}, follow_redirects=False)
    assert r.status_code == 303
    assert sorted(sent) == [("55/messages", "Yes, from 11 am."), ("77/messages", "The spa is 20% off for guests.")]
    assert client.get("/api/v1/people").json()[0]["open_questions"] == []
    assert "Nothing is waiting" in client.get("/").text


def test_two_answers_in_one_conversation_go_as_one_message(client, monkeypatch):
    login(client)
    key = ingest_key(client)
    client.post(f"/webhooks/chatwoot/{key}", json=_cw(101, 55, "Channel::Whatsapp",
                                                      "Can I have early checkin please? Also do you have parking?"))
    p = client.get("/api/v1/people").json()[0]
    assert len(p["open_questions"]) == 2
    sent = _chatwoot_on(monkeypatch)
    data = {"csrf": csrf(client), "send": "1"}
    for i, q in enumerate(p["open_questions"]):
        data[f"answer_{q['id']}"] = f"answer {i}"
    client.post(f"/people/{p['id']}/reply", data=data)
    assert sent == [("55/messages", "answer 0\n\nanswer 1")]


def test_empty_answers_are_skipped_and_save_only_sends_nothing(client, monkeypatch):
    login(client)
    key = ingest_key(client)
    client.post(f"/webhooks/chatwoot/{key}", json=_cw(101, 55, "Channel::Whatsapp", "Can I have early checkin please?"))
    p = client.get("/api/v1/people").json()[0]
    qid = p["open_questions"][0]["id"]
    sent = _chatwoot_on(monkeypatch)
    r = client.post(f"/people/{p['id']}/reply", data={"csrf": csrf(client), "send": "1", f"answer_{qid}": "  "},
                    follow_redirects=False)
    assert "Nothing+to+send" in r.headers["location"] or "Nothing%20to%20send" in r.headers["location"]
    client.post(f"/people/{p['id']}/reply", data={"csrf": csrf(client), "send": "0", f"answer_{qid}": "Yes"})
    assert sent == [] and client.get("/api/v1/people").json()[0]["open_questions"] == []


def test_failed_send_keeps_question_open_with_the_answer(client):
    login(client)  # no Chatwoot or webhook connected
    key = ingest_key(client)
    client.post(f"/webhooks/chatwoot/{key}", json=_cw(101, 55, "Channel::Whatsapp", "Can I have early checkin please?"))
    p = client.get("/api/v1/people").json()[0]
    qid = p["open_questions"][0]["id"]
    r = client.post(f"/people/{p['id']}/reply", data={"csrf": csrf(client), "send": "1", f"answer_{qid}": "Yes, 11 am"})
    assert "not sent on whatsapp" in r.text and "Yes, 11 am</textarea>" in r.text
    assert len(client.get("/api/v1/people").json()[0]["open_questions"]) == 1
    assert client.post(f"/people/{p['id']}/reply", data={"send": "1"}).status_code == 403  # no csrf


def test_sample_inbox(client):
    login(client)
    client.post("/import/sample", data={"csrf": csrf(client)})
    people = client.get("/api/v1/people").json()
    by_name = {p["name"]: p for p in people}
    assert len(by_name["Priya Sharma"]["channels"]) == 3  # WhatsApp, email and a call linked
    assert "Raj Rao" in by_name and "Anita Rao" in by_name  # a relative's number doesn't link them
    assert len([p for p in people if p["name"] == "Meera Iyer"]) == 2  # same name, nothing shared
    assert "possible match" in client.get("/").text


def test_import_csv_and_jsonl(client):
    login(client)
    csv_text = "Channel,Handle,Sender_Name,Body\nwhatsapp,+61 491 570 120,Lena,Can I pay by card?\nemail,,x,missing handle\n"
    r = client.post("/import", data={"csrf": csrf(client)}, files={"file": ("msgs.csv", csv_text, "text/csv")},
                    follow_redirects=False)
    assert "done=1" in r.headers["location"] and "row+2" in r.headers["location"]
    jl = json.dumps({"channel": "email", "handle": "lena@example.com", "sender_name": "Lena", "body": "Is there a lift?"})
    r = client.post("/import", data={"csrf": csrf(client)}, files={"file": ("m.jsonl", jl + "\n", "application/json")},
                    follow_redirects=False)
    assert "done=1" in r.headers["location"]


def test_cheapest_model_by_default(monkeypatch):
    from app.agent import ClaudeAgent, HeuristicAgent, get_agent
    from app.agent_openai import OpenAIAgent
    from app.config import Settings
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "AGENT_PROVIDER", "AGENT_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert isinstance(get_agent(Settings()), HeuristicAgent)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    a = get_agent(Settings())
    assert isinstance(a, ClaudeAgent) and a.model == "claude-haiku-5-5" and a.effort == "low"
    monkeypatch.setenv("AGENT_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    assert isinstance(get_agent(Settings()), OpenAIAgent)
    monkeypatch.setenv("AGENT_PROVIDER", "none")
    assert isinstance(get_agent(Settings()), HeuristicAgent)


def test_haiku_request_has_no_fallback():
    from app.agent import AgentMessage, AgentOutput, ClaudeAgent
    calls = []
    out = AgentOutput(summary="s", profile_facts=[], questions=[])
    plain = SimpleNamespace(parse=lambda **kw: calls.append(kw) or SimpleNamespace(stop_reason="end_turn", parsed_output=out))
    client = SimpleNamespace(messages=plain, beta=None)
    msgs = [AgentMessage(1, "whatsapp", "in", datetime(2026, 12, 1, tzinfo=timezone.utc), "Priya", "Hi?")]
    ClaudeAgent("claude-haiku-5-5", client, effort="low").run("Priya", msgs, [])
    assert "fallbacks" not in calls[0] and calls[0]["output_config"] == {"effort": "low"}
    assert calls[0]["output_format"] is AgentOutput


def test_openai_agent_request_shape_and_cleanup():
    from app.agent import AgentMessage, AgentOutput, AgentQuestion
    from app.agent_openai import OpenAIAgent
    msgs = [AgentMessage(1, "whatsapp", "in", datetime(2026, 12, 1, tzinfo=timezone.utc), "Priya", "Early check-in?")]
    out = AgentOutput(summary="s", profile_facts=[], questions=[AgentQuestion(
        question="Can Priya check in early?", category="special_request", priority="medium",
        source_message_ids=[1, 42], suggested_reply="Hi")])
    calls = []

    def parse(**kw):
        calls.append(kw)
        return SimpleNamespace(status="completed", output_parsed=out)
    res = OpenAIAgent("gpt-5.4-nano", client=SimpleNamespace(responses=SimpleNamespace(parse=parse))).run("Priya", msgs, [])
    assert calls[0]["text_format"] is AgentOutput and calls[0]["store"] is False
    assert res.questions[0].source_message_ids == [1]
