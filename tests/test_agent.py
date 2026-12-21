from datetime import datetime, timezone
from types import SimpleNamespace

from app.agent import AgentMessage, AgentOutput, AgentQuestion, ClaudeAgent, HeuristicAgent, build_user_prompt

T = datetime(2026, 12, 1, tzinfo=timezone.utc)
MSGS = [
    AgentMessage(1, "whatsapp", "in", T, "Priya", "Can I check in early on Dec 24? Also I was charged twice, please refund."),
    AgentMessage(2, "email", "in", T, "Priya Sharma", "Hello,\n\nCan I check in early on Dec 24?\n\nThanks,\nPriya"),
]


def test_heuristic_agent_finds_requests_and_merges_duplicates():
    out = HeuristicAgent().run("Priya Sharma", MSGS, [])
    texts = [q.question for q in out.questions]
    assert any("check in early" in t for t in texts)
    early = next(q for q in out.questions if "check in early" in q.question)
    assert early.source_message_ids == [1, 2]
    assert any(q.category == "billing" and q.priority == "high" for q in out.questions)


def test_prompt_marks_messages_as_data():
    p = build_user_prompt("Priya", MSGS, [("Early check-in?", "Yes, from 10 am")])
    assert p.startswith("<conversation>") and '"already_answered"' in p and '"id": 1' in p


class FakeMessages:
    def __init__(self, output, stop="end_turn"):
        self.output, self.stop, self.calls = output, stop, []

    def parse(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop, parsed_output=self.output)


def test_claude_agent_request_shape_and_cleanup():
    out = AgentOutput(summary="Priya wants early check-in and a refund.", profile_facts=["Arrives Dec 24"],
                      questions=[AgentQuestion(question="Can Priya check in early on Dec 24?", category="special_request",
                                               priority="medium", source_message_ids=[1, 2, 999],
                                               suggested_reply="Hi Priya, [confirm time] works.")])
    fake = FakeMessages(out)
    client = SimpleNamespace(beta=SimpleNamespace(messages=fake))
    res = ClaudeAgent("claude-opus-5-5", client).run("Priya", MSGS, [])
    kw = fake.calls[0]
    assert kw["model"] == "claude-opus-5-5" and kw["output_format"] is AgentOutput
    assert kw["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in kw["betas"]
    assert res.questions[0].source_message_ids == [1, 2]  # invented id 999 dropped


def test_claude_refusal_raises():
    import pytest
    from app.agent import AgentError
    client = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages(None, stop="refusal")))
    with pytest.raises(AgentError):
        ClaudeAgent("claude-opus-5-5", client).run("Priya", MSGS, [])
