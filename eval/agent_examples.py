"""Run the AI agent on a few resolved people from a dataset and write the output to markdown.

    python -m eval.agent_examples eval/data/demo.jsonl eval/agent_examples.md

Uses Claude when ANTHROPIC_API_KEY is set (a few cents per person), the rule-based fallback otherwise.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime

from app.agent import AgentMessage, get_agent
from app.config import get_settings
from eval.run_eval import load
from app.identity.resolver import resolve


def main(path: str, out_path: str, n: int = 4):
    contacts, _ = load(path)
    rows = [json.loads(l) for l in open(path)]
    # rebuild contact keys in the same order load() assigned ids
    seen = {}
    for r in rows:
        k = (r["channel"], r["handle"])
        if k not in seen:
            seen[k] = len(seen) + 1
    res = resolve(contacts)
    cluster_of = res.cluster_of()
    by_cluster = defaultdict(list)
    for i, r in enumerate(rows):
        by_cluster[cluster_of[seen[(r["channel"], r["handle"])]]].append((i + 1, r))
    picks = sorted(by_cluster.values(), key=lambda ms: -len({m[1]["channel"] for m in ms}))[:n]
    agent = get_agent(get_settings())
    lines = [f"# AI agent examples\n\nAgent: {agent.source_label}. Dataset: `{path}` (synthetic).\n"]
    for msgs in picks:
        amsgs = [AgentMessage(i, r["channel"], "in", datetime.fromisoformat(r["sent_at"]), r["sender_name"], r["body"]) for i, r in msgs]
        name = next((r["sender_name"] for _, r in msgs if " " in r["sender_name"]), msgs[0][1]["sender_name"])
        out = agent.run(name, amsgs, [])
        lines.append(f"## {name or 'Unknown'} ({', '.join(sorted({r['channel'] for _, r in msgs}))})\n")
        lines.append("**Messages in**\n")
        for i, r in msgs:
            lines.append(f"- `{i}` {r['channel']}: {r['body'].strip().replace(chr(10), ' ')[:300]}")
        lines.append(f"\n**Summary:** {out.summary}\n")
        if out.profile_facts:
            lines.append("**Facts:** " + "; ".join(out.profile_facts) + "\n")
        lines.append("**Questions for staff**\n")
        for q in out.questions:
            lines.append(f"- [{q.priority}, {q.category}] {q.question} (from {q.source_message_ids})"
                         + (f"\n  - Draft reply: {q.suggested_reply}" if q.suggested_reply else ""))
        lines.append("")
    open(out_path, "w").write("\n".join(lines))
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "eval/data/demo.jsonl",
         sys.argv[2] if len(sys.argv) > 2 else "eval/agent_examples.md")
