"""Ingestion, resolution, summaries and replies. Routes call these; so do the seed script and tests."""
from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections import Counter, defaultdict
from datetime import datetime, timezone

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .agent import AgentError, AgentMessage, get_agent
from .chatwoot import ChatwootClient
from .inbound import InboundMessage
from .meta import REPLY_WINDOW, MetaClient, MetaError
from .config import get_settings
from .identity.pipeline import body_identifiers, handle_identifiers, profile_identifiers
from .identity.normalize import normalize_name
from .identity.resolver import ContactRecord, Decisions, Ident, ResolverConfig, resolve
from .models import Contact, Identifier, MergeEvent, Message, Org, Person, Question, ReviewItem, now

log = logging.getLogger(__name__)
_locks: dict[int, threading.Lock] = defaultdict(threading.Lock)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


# ---------------- ingestion ----------------

def ingest_message(db: Session, org: Org, m: InboundMessage) -> tuple[Message, bool]:
    """Store one message and its identifiers. Returns (message, created). Idempotent on external_id."""
    s = get_settings()
    existing = db.scalar(select(Message).where(Message.org_id == org.id, Message.external_id == m.external_id))
    if existing:
        return existing, False
    channel = m.channel.strip().lower()[:40]
    handle = m.handle.strip()[:320]
    contact = db.scalar(select(Contact).where(Contact.org_id == org.id, Contact.channel == channel, Contact.handle == handle))
    if contact is None:
        contact = Contact(org_id=org.id, channel=channel, handle=handle,
                          display_name=m.sender_name[:200] if m.direction == "in" else "")
        db.add(contact)
        db.flush()
    if m.direction == "in" and m.sender_name and not contact.display_name:
        contact.display_name = m.sender_name[:200]
    if m.chatwoot_contact_id:
        contact.chatwoot_contact_id = m.chatwoot_contact_id

    msg = Message(org_id=org.id, contact_id=contact.id, external_id=m.external_id[:200], channel=channel,
                  direction=m.direction, conversation_ref=m.conversation_ref[:200], sender_name=m.sender_name[:200],
                  body=m.body, sent_at=_aware(m.sent_at) or now())
    db.add(msg)
    if m.direction == "in":
        idents = handle_identifiers(channel, handle, s.default_phone_region)
        idents += profile_identifiers(m.sender_name, m.profile_phone, m.profile_email, s.default_phone_region)
        idents += body_identifiers(m.body, s.default_phone_region, s.booking_ref_pattern)
        have = {(i.kind, i.value, i.source, i.third_party) for i in contact.identifiers}
        for i in idents:
            k = (i.kind, i.value, i.source, i.third_party)
            if k not in have:
                have.add(k)
                contact.identifiers.append(Identifier(org_id=org.id, kind=i.kind, value=i.value[:320],
                                                      source=i.source, third_party=i.third_party))
    db.flush()
    return msg, True


# ---------------- resolution ----------------

def _records(db: Session, org_id: int) -> list[ContactRecord]:
    contacts = db.scalars(select(Contact).where(Contact.org_id == org_id)).all()
    idents = db.scalars(select(Identifier).where(Identifier.org_id == org_id)).all()
    by_contact = defaultdict(list)
    for i in idents:
        by_contact[i.contact_id].append(Ident(i.kind, i.value, i.source, i.third_party))
    recs = []
    for c in contacts:
        ids = by_contact[c.id]
        recs.append(ContactRecord(c.id, c.channel, {i.value for i in ids if i.kind == "name"}, ids))
    return recs


def _decisions(db: Session, org_id: int) -> Decisions:
    d = Decisions()
    for r in db.scalars(select(ReviewItem).where(ReviewItem.org_id == org_id, ReviewItem.status.in_(["same", "different"]))):
        (d.same if r.status == "same" else d.different).add((r.contact_a_id, r.contact_b_id))
    return d


def resolve_org(db: Session, org: Org) -> set[int]:
    """Re-run identity resolution for the org and apply it. Returns ids of persons whose contacts changed."""
    s = get_settings()
    with _locks[org.id]:
        res = resolve(_records(db, org.id), _decisions(db, org.id),
                      ResolverConfig(auto_merge=s.auto_merge_threshold, review=s.review_threshold))
        contacts = {c.id: c for c in db.scalars(select(Contact).where(Contact.org_id == org.id))}
        old = {cid: c.person_id for cid, c in contacts.items()}
        persons = {p.id: p for p in db.scalars(select(Person).where(Person.org_id == org.id))}
        old_members = defaultdict(set)
        for cid, pid in old.items():
            if pid:
                old_members[pid].add(cid)

        claimed: set[int] = set()
        new_members: dict[int, set[int]] = {}
        for cluster in sorted(res.clusters, key=len, reverse=True):
            counts = Counter(old[c] for c in cluster if old[c] and old[c] not in claimed)
            if counts:
                pid = counts.most_common(1)[0][0]
            else:
                p = Person(org_id=org.id)
                db.add(p)
                db.flush()
                persons[p.id] = p
                pid = p.id
            claimed.add(pid)
            new_members[pid] = set(cluster)
            for c in cluster:
                contacts[c].person_id = pid

        # persons that lost all their contacts: move their questions, then delete
        for pid, p in list(persons.items()):
            if pid in claimed:
                continue
            took = Counter(contacts[c].person_id for c in old_members.get(pid, ()) if c in contacts)
            heir = took.most_common(1)[0][0] if took else None
            if heir:
                for q in list(p.questions):
                    q.person = persons[heir]  # move through the relationship, or deleting p cascades to them
            db.delete(p)
        db.flush()

        changed = {pid for pid, mem in new_members.items() if mem != old_members.get(pid, set())}

        for link in res.links:
            pa, pb = old.get(link.a), old.get(link.b)
            if pa is not None and pa == pb:
                continue
            db.add(MergeEvent(org_id=org.id, contact_a_id=link.a, contact_b_id=link.b,
                              person_id=contacts[link.a].person_id, kind=link.kind, reason=link.reason, score=link.score))

        # review queue: keep decided items, refresh pending ones
        current = {(r.a, r.b): r for r in res.reviews}
        for item in db.scalars(select(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.status == "pending")):
            key = (item.contact_a_id, item.contact_b_id)
            if key in current:
                r = current.pop(key)
                item.score, item.reasons = r.score, r.reasons
            else:
                item.status = "moot"
        decided = {(r.contact_a_id, r.contact_b_id) for r in db.scalars(select(ReviewItem).where(ReviewItem.org_id == org.id))}
        for key, r in current.items():
            if key not in decided:
                db.add(ReviewItem(org_id=org.id, contact_a_id=r.a, contact_b_id=r.b, score=r.score, reasons=r.reasons))
            else:
                item = db.scalar(select(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.contact_a_id == key[0],
                                                          ReviewItem.contact_b_id == key[1]))
                if item and item.status == "moot":
                    item.status, item.score, item.reasons = "pending", r.score, r.reasons

        # display names and recency
        for pid in new_members:
            _refresh_person_fields(db, persons[pid])
        db.flush()
        return changed


def _refresh_person_fields(db: Session, p: Person) -> None:
    contacts = db.scalars(select(Contact).where(Contact.person_id == p.id)).all()
    # Show a name the customer actually used ("Raj Rao", not the normalised "Rajesh Rao"), preferring full names.
    raw = Counter()
    for c in contacts:
        n = " ".join((c.display_name or "").split())
        if n and normalize_name(n):
            raw[n] += 2 if len(n.split()) > 1 else 1
    names = Counter()
    for c in contacts:
        for i in c.identifiers:
            if i.kind == "name" and not i.third_party:
                names[i.value] += 2 if len(i.value.split()) > 1 else 1
    if raw:
        p.display_name = max(raw.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
    elif names:
        best = names.most_common(1)[0][0]
        p.display_name = best.title()
    elif contacts:
        p.display_name = contacts[0].display_name or contacts[0].handle
    last = db.scalar(select(Message.sent_at).join(Contact).where(Contact.person_id == p.id).order_by(Message.sent_at.desc()).limit(1))
    p.last_message_at = last


# ---------------- review decisions ----------------

def decide_review(db: Session, org: Org, item: ReviewItem, same: bool, user_email: str) -> None:
    item.status = "same" if same else "different"
    item.decided_by = user_email
    item.decided_at = now()
    db.flush()


def separate_contact(db: Session, org: Org, contact: Contact, user_email: str) -> None:
    """Staff say this contact isn't the same person as the rest of its profile."""
    if contact.person_id is None:
        return
    others = db.scalars(select(Contact).where(Contact.person_id == contact.person_id, Contact.id != contact.id)).all()
    for o in others:
        a, b = sorted((contact.id, o.id))
        item = db.scalar(select(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.contact_a_id == a, ReviewItem.contact_b_id == b))
        if item is None:
            item = ReviewItem(org_id=org.id, contact_a_id=a, contact_b_id=b, score=0, reasons=["separated by staff"])
            db.add(item)
        item.status, item.decided_by, item.decided_at = "different", user_email, now()
    db.add(MergeEvent(org_id=org.id, contact_a_id=contact.id, contact_b_id=contact.id, person_id=contact.person_id,
                      kind="split", reason=f"{user_email} separated {contact.channel} {contact.handle}", score=0))
    db.flush()


# ---------------- AI summaries ----------------

def _messages_for(db: Session, person: Person) -> list[Message]:
    return db.scalars(select(Message).join(Contact).where(Contact.person_id == person.id).order_by(Message.sent_at)).all()


def summarise_person(db: Session, person: Person, force: bool = False, client=None) -> bool:
    """Run the agent if the person's messages changed. Returns True if it ran."""
    msgs = _messages_for(db, person)
    digest = hashlib.sha256(",".join(str(m.id) for m in msgs).encode()).hexdigest()
    if not force and digest == person.summary_hash:
        return False
    agent = get_agent(get_settings(), client)
    answered = [(q.text, q.answer) for q in person.questions if q.status == "answered"]
    try:
        out = agent.run(person.display_name, [AgentMessage(m.id, m.channel, m.direction, _aware(m.sent_at), m.sender_name, m.body)
                                              for m in msgs[-200:]], answered)
    except AgentError as e:
        person.summary_error = str(e)
        db.flush()
        return False
    person.summary = out.summary
    person.profile_facts = out.profile_facts
    person.summary_source = agent.source_label
    person.summary_hash = digest
    person.summary_error = ""
    person.summary_updated_at = now()
    for q in list(person.questions):
        if q.status == "open":
            db.delete(q)
    for q in out.questions:
        db.add(Question(org_id=person.org_id, person_id=person.id, text=q.question, category=q.category,
                        priority=q.priority, source_message_ids=q.source_message_ids, suggested_reply=q.suggested_reply))
    db.flush()
    return True


def process_org(db: Session, org: Org, client=None) -> dict:
    """Resolve identities, then refresh summaries for everyone whose messages or channels changed."""
    changed = resolve_org(db, org)
    ran = 0
    for p in db.scalars(select(Person).where(Person.org_id == org.id)):
        # summarise_person skips anyone whose messages are the same as last time, so this only costs a query
        # each, and it catches profiles that a staff "same person" answer merged before this ran
        if summarise_person(db, p, client=client):
            ran += 1
    db.commit()
    return {"persons_changed": len(changed), "summaries": ran}


# ---------------- replies ----------------

def _reply_targets(db: Session, q: Question) -> list[Message]:
    """The conversations a question was asked in: the latest inbound message of each one it came from.
    Asked on WhatsApp and Instagram, it's answered on both. Falls back to the person's latest conversation."""
    msgs = []
    if q.source_message_ids:
        msgs = db.scalars(select(Message).where(Message.org_id == q.org_id, Message.direction == "in",
                                                Message.id.in_([int(i) for i in q.source_message_ids]))
                          .order_by(Message.sent_at.desc())).all()
    if not msgs:
        last = db.scalar(select(Message).join(Contact).where(Contact.person_id == q.person_id, Message.direction == "in")
                         .order_by(Message.sent_at.desc()).limit(1))
        msgs = [last] if last else []
    seen, out = set(), []
    for m in msgs:
        key = m.conversation_ref or f"{m.channel}|{m.contact_id}"
        if key not in seen:
            seen.add(key)
            out.append(m)
    return out


def _deliver(db: Session, org: Org, target: Message, text: str, user_email: str,
             transport: httpx.BaseTransport | None) -> str:
    """Send one message into the conversation `target` belongs to. Returns a short status."""
    s = get_settings()
    ref = target.conversation_ref
    if ref.startswith(("wa:", "ig:")):
        name = "WhatsApp" if ref.startswith("wa:") else "Instagram"
        last_in = db.scalar(select(func.max(Message.sent_at)).where(
            Message.org_id == org.id, Message.conversation_ref == ref, Message.direction == "in"))
        if last_in is not None and now() - _aware(last_in) > REPLY_WINDOW:
            return f"not sent on {target.channel}: over 24 hours since their last {name} message"
        client = MetaClient(s.meta_graph_version, s.whatsapp_access_token, s.instagram_access_token)
        try:
            if ref.startswith("wa:"):
                _, phone_number_id, wa_id = ref.split(":", 2)
                client.send_whatsapp(phone_number_id, wa_id, text)
            else:
                client.send_instagram(ref.split(":", 2)[2], text)
            status = f"sent on {target.channel}"
        except (MetaError, httpx.HTTPError) as e:
            return f"not sent on {target.channel}: {e if isinstance(e, MetaError) else type(e).__name__}"
    elif target.conversation_ref.startswith("chatwoot:") and s.chatwoot_configured:
        conv_id = int(target.conversation_ref.split(":", 1)[1])
        try:
            ChatwootClient(s.chatwoot_base_url, s.chatwoot_account_id, s.chatwoot_api_token, transport).send_reply(conv_id, text)
            status = f"sent on {target.channel}"
        except httpx.HTTPError as e:
            return f"not sent on {target.channel}: Chatwoot error ({type(e).__name__})"
    elif s.outbound_webhook_url:
        try:
            r = httpx.post(s.outbound_webhook_url, timeout=10, transport=transport, json={
                "channel": target.channel, "handle": target.contact.handle,
                "conversation_ref": target.conversation_ref, "text": text})
            r.raise_for_status()
            status = f"sent on {target.channel} (webhook)"
        except httpx.HTTPError as e:
            return f"not sent on {target.channel}: outbound webhook error ({type(e).__name__})"
    else:
        return f"not sent on {target.channel}: no way to reply on this channel is connected"
    db.add(Message(org_id=org.id, contact_id=target.contact_id, external_id=f"reply:{secrets.token_hex(8)}",
                   channel=target.channel, direction="out", conversation_ref=target.conversation_ref,
                   sender_name=user_email, body=text, sent_at=now()))
    return status


def send_answers(db: Session, org: Org, answers: dict[Question, str], send: bool, user_email: str,
                 transport: httpx.BaseTransport | None = None) -> dict[str, str]:
    """Record staff's answers to one person's questions and, if `send`, reply on each channel separately.

    Answers to questions asked in the same conversation go out together as one message, so a customer who
    asked two things on WhatsApp gets one WhatsApp reply, and their Instagram question is answered on Instagram.
    Returns {channel conversation label: status}.
    """
    groups: dict[str, tuple[Message, list[Question]]] = {}
    for q, text in answers.items():
        q.answer, q.status, q.answered_by, q.answered_at = text.strip(), "answered", user_email, now()
        q.delivery = "recorded only"
        if not send:
            continue
        targets = _reply_targets(db, q)
        if not targets:
            q.delivery = "not sent: no message from the customer to reply to"
        for t in targets:
            key = t.conversation_ref or f"{t.channel}|{t.contact_id}"
            groups.setdefault(key, (t, []))[1].append(q)
    results: dict[str, str] = {}
    per_question: dict[int, list[str]] = {}
    for key, (target, qs) in groups.items():
        body = "\n\n".join(q.answer for q in qs)
        status = _deliver(db, org, target, body, user_email, transport)
        results[f"{target.channel} {target.contact.handle}"] = status
        for q in qs:
            per_question.setdefault(q.id, []).append(status)
    for q in answers:
        if q.id in per_question:
            q.delivery = "; ".join(per_question[q.id])
            if not any(st.startswith("sent") for st in per_question[q.id]):
                # nothing reached the customer: keep it open, with the answer ready to send again
                q.status, q.suggested_reply = "open", q.answer
    db.flush()
    return results


def answer_question(db: Session, org: Org, q: Question, answer: str, send: bool, user_email: str,
                    transport: httpx.BaseTransport | None = None) -> str:
    """Answer one question. If `send`, reply in the conversation(s) where it was asked. Returns where it went."""
    send_answers(db, org, {q: answer}, send, user_email, transport)
    return q.delivery


def sync_chatwoot_merges(db: Session, org: Org, transport: httpx.BaseTransport | None = None) -> int:
    """Push exact and staff-confirmed links to Chatwoot. Fuzzy links never merge there: Chatwoot merges are permanent."""
    s = get_settings()
    if not (s.chatwoot_sync_merges and s.chatwoot_configured):
        return 0
    client = ChatwootClient(s.chatwoot_base_url, s.chatwoot_account_id, s.chatwoot_api_token, transport)
    done = 0
    events = db.scalars(select(MergeEvent).where(MergeEvent.org_id == org.id, MergeEvent.kind.in_(["exact", "human"]),
                                                 MergeEvent.chatwoot_synced == "")).all()
    for ev in events:
        a, b = db.get(Contact, ev.contact_a_id), db.get(Contact, ev.contact_b_id)
        if not a or not b or not a.chatwoot_contact_id or not b.chatwoot_contact_id or a.person_id != b.person_id:
            ev.chatwoot_synced = "skipped"
            continue
        if a.chatwoot_contact_id == b.chatwoot_contact_id:
            ev.chatwoot_synced = "already one contact"
            continue
        base, mergee = sorted((a.chatwoot_contact_id, b.chatwoot_contact_id))
        try:
            client.merge_contacts(base, mergee)
            for c in db.scalars(select(Contact).where(Contact.org_id == org.id, Contact.chatwoot_contact_id == mergee)):
                c.chatwoot_contact_id = base
            ev.chatwoot_synced = f"merged {mergee} into {base}"
            done += 1
        except httpx.HTTPError as e:
            ev.chatwoot_synced = f"error: {type(e).__name__}"
    db.commit()
    return done
