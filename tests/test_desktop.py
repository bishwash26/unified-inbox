import json
import sys
from types import SimpleNamespace

import pytest

TOKEN = "t" * 43


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    for k, v in {"DATABASE_URL": f"sqlite:///{tmp_path.as_posix()}/inbox.db", "AUTH_MODE": "desktop", "APP_ENV": "desktop",
                 "DATA_DIR": str(tmp_path), "DESKTOP_LAUNCH_TOKEN": TOKEN}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from app import provider
    from app.config import reset_settings
    from app.db import reset_engine
    store = provider.MemorySecretStore()
    provider.set_secret_store(store)
    checked = []
    monkeypatch.setattr(provider, "check_key", lambda p, m, k: checked.append((p, m, k)))
    reset_settings()
    reset_engine()
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.store, c.checked, c.data_dir = store, checked, tmp_path
        yield c
    provider.set_secret_store(None)
    reset_engine()
    reset_settings()


def _csrf(c):
    from app.auth import read_session_cookie
    return read_session_cookie(c.cookies.get("inbox_session")).csrf


def _start(c):
    r = c.get(f"/desktop/start?token={TOKEN}", follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


def test_start_needs_this_runs_token(desk):
    r = desk.get("/desktop/start?token=wrong", follow_redirects=False)
    assert r.headers["location"] == "/login"
    assert "open the app again" in desk.get("/login").text
    assert desk.get("/", follow_redirects=False).headers["location"] == "/login"
    assert desk.post("/auth/dev-login", data={"email": "a@b.co"}).status_code == 404


def test_other_hosts_are_refused(desk):
    assert desk.get("/healthz", headers={"host": "evil.example:8765"}).status_code == 400
    assert desk.get("/healthz", headers={"host": "localhost:8765"}).status_code == 200


def test_first_screen_saves_provider_and_keeps_key_out_of_files(desk):
    assert _start(desk) == "/setup"
    page = desk.get("/setup").text
    assert "Anthropic (Claude)" in page and "OpenAI" in page
    r = desk.post("/setup", data={"provider": "openai", "model": "gpt-5.5", "api_key": " sk-test-123 ",
                                  "csrf": _csrf(desk)}, follow_redirects=False)
    assert r.headers["location"] == "/import?welcome=1"
    assert desk.checked == [("openai", "gpt-5.5", "sk-test-123")]
    assert desk.store.values == {"openai": "sk-test-123"}
    saved = (desk.data_dir / "settings.json").read_text()
    assert "sk-test" not in saved and json.loads(saved)["provider"] == "openai"
    # next launch goes straight to the inbox; the key isn't shown anywhere
    assert _start(desk) == "/"
    assert "sk-test-123" not in desk.get("/settings").text
    # switching provider drops the old key
    desk.post("/setup", data={"provider": "anthropic", "model": "", "api_key": "sk-ant-x", "csrf": _csrf(desk)})
    assert desk.store.values == {"anthropic": "sk-ant-x"}
    assert json.loads((desk.data_dir / "settings.json").read_text())["model"] == "claude-opus-5-5"


def test_bad_key_is_reported_and_not_saved(desk, monkeypatch):
    from app import provider

    def bad(p, m, k):
        raise provider.ProviderError("Anthropic didn't accept this API key")
    monkeypatch.setattr(provider, "check_key", bad)
    _start(desk)
    r = desk.post("/setup", data={"provider": "anthropic", "api_key": "nope", "csrf": _csrf(desk)})
    assert "didn&#39;t accept this API key" in r.text
    assert desk.store.values == {} and not (desk.data_dir / "settings.json").exists()


def test_no_model_option_and_sample_inbox(desk):
    _start(desk)
    desk.post("/setup", data={"provider": "none", "csrf": _csrf(desk)})
    desk.post("/import/sample", data={"csrf": _csrf(desk)})
    people = desk.get("/api/v1/people").json()
    by_name = {p["name"]: p for p in people}
    assert len(by_name["Priya Sharma"]["channels"]) == 3  # WhatsApp, email and a call linked
    assert "Raj Rao" in by_name and "Anita Rao" in by_name  # relative's number didn't link them
    assert len([p for p in people if p["name"] == "Meera Iyer"]) == 2  # same name, nothing shared: not linked
    assert "possible match" in desk.get("/").text


def test_import_csv_and_jsonl(desk):
    _start(desk)
    desk.post("/setup", data={"provider": "none", "csrf": _csrf(desk)})
    csv_text = "Channel,Handle,Sender_Name,Body\nwhatsapp,+61 491 570 120,Lena,Can I pay by card?\nemail,,x,missing handle\n"
    r = desk.post("/import", data={"csrf": _csrf(desk)}, files={"file": ("msgs.csv", csv_text, "text/csv")},
                  follow_redirects=False)
    assert "done=1" in r.headers["location"] and "row+2" in r.headers["location"]
    jl = json.dumps({"channel": "email", "handle": "lena@example.com", "sender_name": "Lena",
                     "body": "Also, is there a lift?"}) + "\n"
    r = desk.post("/import", data={"csrf": _csrf(desk)}, files={"file": ("m.jsonl", jl, "application/json")},
                  follow_redirects=False)
    assert "done=1" in r.headers["location"]
    assert desk.post("/import", files={"file": ("m.jsonl", jl, "application/json")}).status_code == 403  # no csrf


def test_desktop_routes_hidden_on_a_server(client):
    assert client.get("/desktop/start?token=x").status_code == 404


def test_agent_follows_the_chosen_provider(desk):
    from app import provider
    from app.agent import ClaudeAgent, HeuristicAgent, get_agent
    from app.agent_openai import OpenAIAgent
    from app.config import get_settings
    s = get_settings()
    assert isinstance(get_agent(s), HeuristicAgent)  # not set up yet
    provider.save(s, "openai", "gpt-5.5", "sk-1")
    a = get_agent(s)
    assert isinstance(a, OpenAIAgent) and a.model == "gpt-5.5"
    provider.save(s, "anthropic", "", "sk-ant-1")
    assert isinstance(get_agent(s), ClaudeAgent)
    provider.save(s, "none", "", "")
    assert isinstance(get_agent(s), HeuristicAgent)


def test_openai_agent_request_shape_and_cleanup():
    from datetime import datetime, timezone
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
    res = OpenAIAgent("gpt-5.5", client=SimpleNamespace(responses=SimpleNamespace(parse=parse))).run("Priya", msgs, [])
    assert calls[0]["text_format"] is AgentOutput and calls[0]["model"] == "gpt-5.5" and calls[0]["store"] is False
    assert res.questions[0].source_message_ids == [1]


@pytest.mark.skipif(sys.platform.startswith("win"), reason="Windows has no Unix file modes")
def test_secret_store_file_fallback(tmp_path, monkeypatch):
    from app.provider import SecretStore
    st = SecretStore(tmp_path)
    monkeypatch.setattr(st, "_keyring", lambda: None)
    assert st.set("openai", "sk-1") == "file"
    assert st.get("openai", "file") == "sk-1"
    assert oct((tmp_path / "api-keys.json").stat().st_mode & 0o777) == "0o600"
    st.delete("openai")
    assert not (tmp_path / "api-keys.json").exists()
