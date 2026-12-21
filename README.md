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
- **Direct WhatsApp and Instagram:** messages come straight from Meta's webhooks and replies go out through Meta's APIs,
  with no inbox service in between. Chatwoot and a small JSON API remain as optional ways in.

## Answering customers

The Inbox (the home page) lists everyone waiting on an answer, most urgent first. Each card shows the customer's linked
channels, a short summary and every open question, with the message it came from and a drafted answer. Edit the answers
(leave one empty to skip it) and press **Send replies**:

1. Each question is matched to the conversation(s) it was asked in (`app/services.py`, `send_answers`).
2. Answers bound for the same conversation are joined into one message.
3. Each message goes out through that channel's own API (WhatsApp Cloud API, Instagram messaging), so the customer gets
   a WhatsApp reply on WhatsApp and an Instagram reply on Instagram. If a question was asked on two channels, it's
   answered on both.

Both channels only allow free-form replies within **24 hours** of the customer's last message there. After that the
app doesn't try: the question stays in the Inbox marked "over 24 hours". (WhatsApp would need an approved template
message, which this app doesn't send yet.)

**Save only** records the answers without sending. If a reply can't be sent (channel not connected, over 24 hours, or an error), its
question stays in the Inbox with your answer filled in, ready to send again.

Instagram webhooks carry no phone number, so a WhatsApp chat and an Instagram DM from the same person usually match by
name only. That lands in the review queue as "same person?", and once you confirm, their questions share one card.

## Cost of the AI model

Claude Haiku 5.5 costs $0.10 per million input tokens and $0.50 per million output tokens (prompts under 100K tokens).
One call reads a customer's recent messages (about 1,000-3,000 tokens) and writes a summary, questions and drafted
answers (about 500-1,000 tokens, including thinking at low effort). That's roughly $0.0003-0.0008 per call. A call runs
when a customer's messages change, so 1,000 incoming messages cost about **$0.30-0.80**, and less when messages arrive in
batches. Set `AGENT_PROVIDER=none` (or no key) for zero cost with rule-based questions and no drafted answers.

**Messaging costs:** Meta gives each WhatsApp business number 1,000 free service messages a month (since October 1,
2026), then charges per message; replies inside the 24-hour window are service messages. Instagram messaging has no
per-message charge.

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
5. **WhatsApp and Instagram:** follow the next section and put the tokens in Render.

## Connect WhatsApp and Instagram (demo setup, free)

A demo needs no registered business. Meta's app stays in development mode, which is enough for you and a few testers.
Meta renames dashboard menus often, so the labels below may differ slightly.

1. **Meta app:** at developers.facebook.com, sign in with Facebook, choose Create app, and pick the use cases for
   WhatsApp and Instagram messaging. Meta creates a business portfolio for you if you don't have one.
   From App settings › Basic, copy the **App secret** into Render as `META_APP_SECRET`.
2. **Webhook:** in Render, copy the generated `META_VERIFY_TOKEN`. In the app's Settings page, copy the callback URL
   (`https://<your-app>/webhooks/meta/<ingest key>`). Enter both in the Meta app's webhook settings for WhatsApp and for
   Instagram, and subscribe to the **messages** field. Meta calls the URL once to check the token.
3. **WhatsApp:** under WhatsApp › API Setup, Meta gives a free test number. Add up to 5 recipient phone numbers (yours,
   a friend's) and confirm each with the code Meta sends. Copy the access token into `WHATSAPP_ACCESS_TOKEN`.
   The token on that page lasts 24 hours; for a lasting one, create a system user in Business settings, give it the
   app and the WhatsApp account, and generate a token with `whatsapp_business_messaging`.
   Message the test number from one of the added phones to try it.
4. **Instagram:** switch the Instagram account to a professional (business or creator) account. Under Instagram ›
   API setup with Instagram login, add the account, generate a token (it lasts 60 days) and copy it into
   `INSTAGRAM_ACCESS_TOKEN`. While the app is in development mode, only accounts with a role on the app can message it:
   add your test accounts under App roles › Roles as Instagram testers, and accept the invite in each account.
   If Instagram webhooks fail the signature check, also set `INSTAGRAM_APP_SECRET` from the same page.
5. Send "Can I have early check-in?" on WhatsApp and "Can I get a free spa?" from Instagram. Both appear in the Inbox;
   confirm the match in the review queue and answer them on one card.

Going live for real customers needs Meta business verification and app review (`whatsapp_business_messaging`,
`instagram_business_manage_messages`), and a WhatsApp number of your own.

## Getting messages in

**WhatsApp and Instagram:** direct from Meta, as above.

**Email:** not connected directly yet. Forward mail to the JSON API from a mail service's inbound webhook, or use
Chatwoot.

**Chatwoot** (optional, for email, web chat and other channels): Settings › Integrations › Webhooks, URL `https://<your-app>/webhooks/chatwoot/<ingest key>`, event *Message created*.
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

- Move per-org Meta and Chatwoot credentials from env vars into the database (encrypted) for multi-tenant selling.
- WhatsApp template messages, so a reply can still go out after the 24-hour window.
- Email in and out directly (an inbound-mail webhook plus SMTP or a mail API).
- Debounce re-resolution and run it in a worker with a Postgres advisory lock once volume grows.
- Learn the fuzzy weights from the review answers (or plug in Splink) instead of hand-set weights.
- Alembic migrations (tables are created at start-up for now).

A downloadable desktop version (bring your own API key, no sign-in) is on the `desktop-app` branch.
