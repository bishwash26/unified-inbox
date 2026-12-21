"""Load the synthetic dataset into the database so the dashboard has something to show.

    python -m scripts.seed --owner you@example.com --file eval/data/demo.jsonl

Creates the org (if none exists) with you as owner, ingests the messages, then runs identity
resolution and the AI agent (Claude if ANTHROPIC_API_KEY is set, simple rules otherwise).
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

from sqlalchemy import select

from app.auth import membership_for
from app.chatwoot import InboundMessage
from app.db import SessionLocal, init_db
from app.models import Org
from app import services


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", required=True, help="Email that will own the org (sign in with this)")
    ap.add_argument("--file", default="eval/data/demo.jsonl")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    init_db()
    db = SessionLocal()
    m = membership_for(db, a.owner)
    if m is None:
        raise SystemExit("An org already exists and this email isn't a member of it.")
    org = db.get(Org, m.org_id)
    n = 0
    for line in open(a.file):
        row = json.loads(line)
        services.ingest_message(db, org, InboundMessage(
            external_id=row["external_id"], channel=row["channel"], handle=row["handle"], body=row["body"],
            sender_name=row.get("sender_name", ""), sent_at=datetime.fromisoformat(row["sent_at"]),
            conversation_ref=row.get("conversation_ref", "")))
        n += 1
        if a.limit and n >= a.limit:
            break
    db.commit()
    stats = services.process_org(db, org)
    print(f"Ingested {n} messages for org '{org.name}'. {stats}")


if __name__ == "__main__":
    main()
