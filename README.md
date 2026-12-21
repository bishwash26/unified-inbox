# Unified Inbox: one customer, every channel

A desktop app for small businesses. It takes messages from WhatsApp, email, phone-call transcripts, web chat and social
inboxes, works out which ones come from the same person, and has an AI model turn each person's conversation into a short
summary plus a list of open questions to answer.

- **Download and run:** no account, no server, no sign-in. Data stays on your computer in a local SQLite database.
- **Bring your own model:** the first screen asks for a provider (Anthropic or OpenAI) and your API key. The key is checked
  with one free call, then kept in the operating system's keychain. With no key, simple rules still find the questions.
- **Identity resolution** links a customer's channels into one profile, with the evidence for every link.
- **Review queue** asks "same person?" when the evidence is in between. Answers link or separate profiles, and are kept as labelled data.
- **AI summaries** read everything a person sent and write a summary, stated facts, and open questions, each tied to the messages it came from, with a draft reply.
- **Getting messages in:** a built-in sample inbox, file import (CSV, JSON or JSON Lines), or a local JSON API for other tools.

## Download

Get the file for your computer from the [Releases page](../../releases), unzip it and open it.

- **macOS (Apple silicon):** `UnifiedInbox-macOS.zip` contains `Unified Inbox.app`. The app isn't signed by Apple, so the first
  time, right-click it, choose Open, then Open again (or allow it under System Settings › Privacy & Security).
- **Windows:** `UnifiedInbox-Windows.zip` contains `UnifiedInbox.exe`. It isn't signed, so SmartScreen may warn; choose
  More info › Run anyway.
- **Linux:** `UnifiedInbox-Linux.tar.gz` contains `unified-inbox`. Run it from a terminal; it opens in your browser.

On first run, pick a provider and paste an API key ([Claude Console](https://platform.claude.com/settings/keys) or
[OpenAI](https://platform.openai.com/api-keys)), then load the sample inbox or import your own messages.
Calls go from your computer straight to the provider and are billed to your key: one call per person whose messages changed.

Your data lives in the app-data folder (`~/Library/Application Support/Unified Inbox` on macOS,
`%APPDATA%\Unified Inbox` on Windows, `~/.local/share/Unified Inbox` on Linux). Delete that folder to start over.

### How the desktop app works

`desktop/launch.py` starts the same FastAPI app on `127.0.0.1` (port 8765, or a free one) and opens it in a native window
with [pywebview](https://pywebview.flowrl.com/) (WebKit on macOS, Edge WebView2 on Windows). Where no native window is
available, it opens your browser and runs until you press Quit. Each run makes a random launch token and session secret,
so only the window the launcher opened is signed in; other host names are refused to block DNS-rebinding pages.
The provider and model are in `settings.json` in the data folder; the key is in the keychain through
[keyring](https://pypi.org/project/keyring/), with a file readable only by you as the fallback when no keychain exists.

### Getting messages in

- **Sample inbox:** Import › Load the sample inbox. Twelve made-up messages (phone numbers from ranges reserved for fiction).
- **File import:** CSV, JSON or JSON Lines with `channel`, `handle` and `body`, plus optional `sender_name`, `sent_at`,
  `external_id`, `direction`. Re-importing the same messages doesn't duplicate them.
- **Local API:** while the app is open, `POST http://127.0.0.1:8765/api/v1/messages` with header `X-Ingest-Key` (shown on the Import page).

Webhooks from online services (Chatwoot, WhatsApp Business) can't reach an app on a laptop. For those, export and import
a file, or run the server version below, which keeps the Chatwoot webhook.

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

## Build it yourself

```
python -m pip install -r requirements-desktop.txt pyinstaller pytest
python -m pytest
python desktop/launch.py              # runs the app from source (add --browser to skip the native window)
pyinstaller --noconfirm desktop/unified-inbox.spec   # builds dist/ for this computer
```

Publishing a GitHub Release (Releases › Draft a new release, with a tag like `v0.1.0`) runs
`.github/workflows/desktop.yml`, which tests and builds on macOS, Windows and Linux and attaches the three downloads
to that release about ten minutes later. Run the workflow by hand to build without releasing.
PyInstaller can't cross-compile, so each download is built on its own operating system.

## Server version (optional)

The same code still runs as a hosted, multi-user server with Supabase sign-in, for teams or for webhooks:
`AUTH_MODE=supabase`, a Postgres `DATABASE_URL`, and `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` (plus `AGENT_PROVIDER` and
`AGENT_MODEL` if you want to choose). See `.env.example`, `render.yaml` and the `Dockerfile`.
For local development of the server, `AUTH_MODE=dev` gives an email-only sign-in.

**Chatwoot:** Settings › Integrations › Webhooks, URL `https://<your-app>/webhooks/chatwoot/<ingest key>`, event *Message created*.
Put the webhook's secret in `CHATWOOT_WEBHOOK_SECRET` to check signatures. The `message_created` payload isn't documented
in Chatwoot's API reference, so `app/chatwoot.py` reads it defensively; check it against a real delivery.

## What's next

- Sign the macOS and Windows builds so they open without a security warning (needs an Apple Developer account and a code-signing certificate).
- Pull messages from Chatwoot or Gmail on a timer, so the desktop app can follow live inboxes without webhooks.
- Learn the fuzzy weights from the review answers (or plug in Splink) instead of hand-set weights.
- Alembic migrations (tables are created at start-up for now).
