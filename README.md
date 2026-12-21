# Unified Inbox: one customer, every channel

A hosted app for small businesses. It takes messages from WhatsApp, email, phone-call transcripts, web chat and social
inboxes, works out which ones come from the same person, and has an AI agent turn each person's conversation into a short
summary plus a list of open questions for staff to answer.

- **Identity resolution** links a customer's channels into one profile, with the evidence for every link.
- **Review queue** asks staff "same person?" when the evidence is in between. Answers link or separate profiles, and are kept as labelled data.
- **AI agent** (Claude) reads everything a person sent and writes a summary, stated facts, and open questions, each tied to the messages it came from, with a draft reply.
- **Staff dashboard** with sign-in: people waiting on staff, profiles, answering (and optionally sending the answer back through Chatwoot or a webhook).
- **Works with Chatwoot** through its webhooks and API, and with **any other inbox** through a small JSON API. The resolver is its own service, not part of Chatwoot's code.

## How identity resolution works

Each channel address (a WhatsApp number, an email sender, a web chat session) is a *contact*. The resolver groups contacts
into *people* in three stages (`app/identity/resolver.py`):

1. **Staff decisions first.** "Same person" answers always link. "Different people" answers block every automatic link.
2. **Exact identifiers.** Phones are normalised to E.164 (`phonenumbers`), emails lowercased (Gmail dots and `+tags` removed).
   A shared channel address links automatically. A phone or email only *mentioned* in a message links when the names agree,
   and goes to review when they don't. Numbers given as someone else's ("call my husband on ...") never link. A number shared
   by many contacts (a front desk, a family phone) is treated as a shared line and never links on its own.
3. **Fuzzy scoring** for what's left: Jaro-Winkler name similarity with nickname, initial and phonetic (Metaphone) rules,
   plus shared booking references, minus conflicting phones and emails. The score becomes a probability:
   at or above `AUTO_MERGE_THRESHOLD` (0.97) links automatically, from `REVIEW_THRESHOLD` (0.5) up goes to the review queue,
   below stays separate.

It re-runs after every change, so it's reproducible and a staff "separate" undoes an earlier automatic link.
Every link is logged in `merge_events` with its reason, shown on the profile under "Why these are linked".

**Chatwoot merges are permanent** (Chatwoot deletes the merged contact). So with `CHATWOOT_SYNC_MERGES=true` only exact
and staff-confirmed links are pushed to Chatwoot; fuzzy links stay in this app's view.

## Eval

`eval/generate.py` builds a synthetic inbox with ground truth, including the cases that break naive matching: nicknames,
first-name-only profiles, typos, phone formats, Gmail variants, different people with the same name, families sharing a
booking, relatives' numbers in messages and travel agents writing about several guests. `eval/run_eval.py` scores
pairwise precision and recall over contacts.

Test set (`eval/data/test.jsonl`, seed 2: 872 messages, 650 contacts, 350 people). The rules were tuned on a separate seed:

| Method | Precision | Recall | F1 | Review queue |
|---|---|---|---|---|
| Same-name baseline | 0.566 | 0.597 | 0.581 | 0 |
| Exact identifiers only | 1.000 | 0.305 | 0.468 | 0 |
| Exact + fuzzy (automatic only) | 1.000 | 0.426 | 0.598 | 136 (109 truly same) |
| Exact + fuzzy + review answered | 1.000 | 0.795 | 0.886 | 0 |
| Ceiling: every candidate pair reviewed | 1.000 | 0.937 | 0.967 | 769 |

The datasets aren't committed: their phone numbers are random but valid-looking, so they're generated locally from the seeds above (the output is deterministic). Read the numbers with care: the data is synthetic and was written by the same author as the rules, so real inboxes will score lower.
The design choice it shows is that automatic links stay precise, and the review queue carries recall.

```
python -m eval.generate --seed 1 --people 200 --out eval/data/dev.jsonl
python -m eval.generate --seed 2 --people 300 --out eval/data/test.jsonl
python -m eval.generate --seed 7 --people 40 --out eval/data/demo.jsonl
python -m eval.run_eval eval/data/test.jsonl
python -m eval.agent_examples eval/data/demo.jsonl eval/agent_examples.md   # uses Claude if ANTHROPIC_API_KEY is set
```

## Run it locally

```
python -m pip install -r requirements-dev.txt
cp .env.example .env            # defaults: SQLite, dev sign-in (email only)
set -a; . ./.env; set +a
python -m scripts.seed --owner you@example.com --file eval/data/demo.jsonl
uvicorn app.main:app --reload
```

Open http://localhost:8000 and sign in with the owner email. `python -m pytest` runs the tests
(`TEST_DATABASE_URL=postgresql://...` runs them on Postgres).

## Sending messages in

**Chatwoot:** Settings › Integrations › Webhooks, URL `https://<your-app>/webhooks/chatwoot/<ingest key>`, event *Message created*.
Put the webhook's secret in `CHATWOOT_WEBHOOK_SECRET` to check signatures. The `message_created` payload isn't documented
in Chatwoot's API reference, so `app/chatwoot.py` reads it defensively; check it against a real delivery.

**Any other inbox:** `POST /api/v1/messages` with header `X-Ingest-Key`, one message or a list of up to 500:

```json
{"channel": "whatsapp", "handle": "+919812345678", "sender_name": "Priya", "body": "Can I check in early?",
 "external_id": "wamid.123", "sent_at": "2026-12-21T10:00:00Z", "conversation_ref": "wa-123"}
```

`GET /api/v1/people` (same header) returns each person with their channels, summary and open questions.

## Deploy (Render + Supabase)

Stack: FastAPI and server-rendered pages (one small service, no front-end build), Postgres and sign-in from Supabase,
Claude for the agent, Docker on Render. Free tiers cover a demo; nothing is tied to one host because it's one container
plus a Postgres URL.

1. **Supabase:** create a project. Copy the project URL and the publishable (anon) key from Project settings › API keys,
   and the *Session pooler* connection string from Connect. Under Authentication › URL Configuration, set the Site URL to
   your app's URL and add `https://<your-app>/login` to Redirect URLs. The email sign-in provider is on by default
   (Supabase's built-in email sender is rate-limited; add your own SMTP before real use).
2. **Render:** New › Blueprint, point it at this repository (`render.yaml`), and fill in the values marked `sync: false`.
3. **Claude:** create an API key in the Claude Console and set `ANTHROPIC_API_KEY`. Without it, summaries fall back to simple rules.
4. Open the app and sign in. **The first person to sign in becomes the owner**, so do this before sharing the URL.
   Add staff by email in Settings.
5. Optional: connect Chatwoot (self-hosted is free and has every channel; Chatwoot Cloud's free plan covers web chat only).

## What's next

- Move per-org Chatwoot credentials from env vars into the database (encrypted) for multi-tenant selling.
- Debounce re-resolution and run it in a worker with a Postgres advisory lock once volume grows.
- Learn the fuzzy weights from the review answers (or plug in Splink) instead of hand-set weights.
- Alembic migrations (tables are created at start-up for now).
