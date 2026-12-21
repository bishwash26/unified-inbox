# Unified Inbox: one customer, every channel

A hosted app for small businesses. It takes messages from WhatsApp, email, phone-call transcripts, web chat and social
inboxes, works out which ones come from the same person, and puts all of that person's open questions on one screen.
Staff answer them in one go, and each answer goes back on the channel where its question was asked.

- **Identity resolution** links a customer's channels into one profile, with the evidence for every link.
- **One screen per customer:** "Can I have early check-in?" on WhatsApp and "Can I get a free spa?" on Instagram show up
  together, each tagged with its channel, with a drafted answer.
- **One reply step:** press Send replies and the WhatsApp question is answered on WhatsApp, the Instagram one on Instagram.
  Answers to questions from the same conversation go out as one message.
- **Review queue** asks staff "same person?" when the evidence is in between.
- **Cheap AI:** the default model is Claude Haiku 5.5 at low effort, called once per customer whose messages changed.
  Answering and sending make no model calls. With no API key, simple rules find the questions for free.
- **Works with Chatwoot** (webhooks in, its API to reply) and with **any other inbox** through a small JSON API.

## Answering customers

The Inbox (the home page) lists everyone waiting on an answer, most urgent first. Each card shows the customer's linked
channels, a short summary and every open question, with the message it came from and a drafted answer. Edit the answers
(leave one empty to skip it) and press **Send replies**:

1. Each question is matched to the conversation(s) it was asked in (`app/services.py`, `send_answers`).
2. Answers bound for the same conversation are joined into one message.
3. Each message is posted to its Chatwoot conversation, so the customer gets a WhatsApp reply on WhatsApp and an
   Instagram reply on Instagram. If a question was asked on two channels, it's answered on both.

**Save only** records the answers without sending. If a reply can't be sent (Chatwoot not connected, or an error), its
question stays in the Inbox with your answer filled in, ready to send again.

## Cost of the AI model

Claude Haiku 5.5 costs $0.10 per million input tokens and $0.50 per million output tokens (prompts under 100K tokens).
One call reads a customer's recent messages (about 1,000-3,000 tokens) and writes a summary, questions and drafted
answers (about 500-1,000 tokens, including thinking at low effort). That's roughly $0.0003-0.0008 per call. A call runs
when a customer's messages change, so 1,000 incoming messages cost about **$0.30-0.80**, and less when messages arrive in
batches. Set `AGENT_PROVIDER=none` (or no key) for zero cost with rule-based questions and no drafted answers.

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
cp .env.example .env            # defaults: SQLite, dev sign-in (email only), no model
set -a; . ./.env; set +a
uvicorn app.main:app --reload
```

Open http://localhost:8000, sign in with any email (the first one becomes the owner), then Import › Load the sample inbox.
`python -m pytest` runs the tests.

## Deploy (Render + Supabase, free tiers)

1. **Supabase:** create a project. Copy the project URL and the publishable (anon) key from Project settings › API keys,
   and the *Session pooler* connection string from Connect. Under Authentication › URL Configuration, set the Site URL to
   your app's URL and add `https://<your-app>/login` to Redirect URLs.
2. **Render:** New › Blueprint, point it at this repository (`render.yaml`), and fill in the values marked `sync: false`.
3. **Claude:** create an API key in the Claude Console and set `ANTHROPIC_API_KEY`. Leave `AGENT_MODEL` empty for Claude
   Haiku 5.5. Without a key, questions are found by simple rules.
4. Open the app and sign in. **The first person to sign in becomes the owner**, so do this before sharing the URL.
5. **Chatwoot:** connect it as below and set `CHATWOOT_BASE_URL`, `CHATWOOT_ACCOUNT_ID` and `CHATWOOT_API_TOKEN` so
   replies can be sent.

## Getting messages in

**Chatwoot** (WhatsApp, email, Instagram, Facebook, web chat and more): Settings › Integrations › Webhooks, URL `https://<your-app>/webhooks/chatwoot/<ingest key>`, event *Message created*.
Put the webhook's secret in `CHATWOOT_WEBHOOK_SECRET` to check signatures. The `message_created` payload isn't documented
in Chatwoot's API reference, so `app/chatwoot.py` reads it defensively; check it against a real delivery.

**Any other inbox:** `POST /api/v1/messages` with header `X-Ingest-Key`, one message or a list of up to 500:

```json
{"channel": "whatsapp", "handle": "+919812345678", "sender_name": "Priya", "body": "Can I check in early?",
 "external_id": "wamid.123", "sent_at": "2026-12-21T10:00:00Z", "conversation_ref": "wa-123"}
```

Replies for these go to `OUTBOUND_WEBHOOK_URL` as JSON with the channel, handle and conversation to answer in.
**Files:** Import accepts CSV, JSON or JSON Lines, and has a made-up sample inbox to try.

## What's next

- Move per-org Chatwoot credentials from env vars into the database (encrypted) for multi-tenant selling.
- Debounce re-resolution and run it in a worker with a Postgres advisory lock once volume grows.
- Learn the fuzzy weights from the review answers (or plug in Splink) instead of hand-set weights.
- Alembic migrations (tables are created at start-up for now).

A downloadable desktop version (bring your own API key, no sign-in) is on the `desktop-app` branch.
