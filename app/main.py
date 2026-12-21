from __future__ import annotations

import hashlib
import json
import logging
import secrets
from contextlib import asynccontextmanager
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import auth
from .auth import COOKIE, User, check_csrf, current_user
from .chatwoot import InboundMessage, parse_message_created, verify_signature
from .config import get_settings
from .db import SessionLocal, init_db
from .models import Contact, Membership, MergeEvent, Message, Org, Person, Question, ReviewItem
from . import services

log = logging.getLogger("inbox")
BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))

@asynccontextmanager
async def lifespan(_app):
    get_settings().validate()
    init_db()
    yield


app = FastAPI(title="Unified Inbox", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    s = get_settings()
    connect = "'self'" + (f" {s.supabase_url}" if s.supabase_url else "")
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://esm.sh; style-src 'self'; img-src 'self' data:; "
        f"connect-src {connect} https://esm.sh; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    return resp


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def render(request: Request, name: str, user: User | None = None, **ctx):
    return templates.TemplateResponse(request, name, {"user": user, "settings": get_settings(), **ctx})


def run_processing(org_id: int) -> None:
    db = SessionLocal()
    try:
        org = db.get(Org, org_id)
        if org:
            services.process_org(db, org)
            services.sync_chatwoot_merges(db, org)
    except Exception:  # background job: log, don't crash the worker
        log.exception("processing failed for org %s", org_id)
        db.rollback()
    finally:
        db.close()


# ---------------- auth ----------------

@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    return render(request, "login.html", error=error)


class TokenIn(BaseModel):
    access_token: str


def _set_session(resp, m: Membership):
    s = get_settings()
    resp.set_cookie(COOKIE, auth.make_session_cookie(m.email, m.org_id, m.role), max_age=auth.SESSION_TTL,
                    httponly=True, secure=s.is_production, samesite="lax")
    return resp


@app.post("/auth/session")
def auth_session(body: TokenIn, db: Session = Depends(get_db)):
    if get_settings().auth_mode != "supabase":
        raise HTTPException(404)
    sub, email = auth.verify_supabase_token(body.access_token)
    m = auth.membership_for(db, email, sub)
    if m is None:
        return JSONResponse({"ok": False, "error": "This email isn't on the team yet. Ask the owner to invite you."}, 403)
    return _set_session(JSONResponse({"ok": True, "redirect": "/"}), m)


@app.post("/auth/dev-login")
def dev_login(email: str = Form(...), db: Session = Depends(get_db)):
    s = get_settings()
    if s.auth_mode != "dev" or s.is_production:
        raise HTTPException(404)
    m = auth.membership_for(db, email)
    if m is None:
        return RedirectResponse("/login?error=not-invited", 303)
    return _set_session(RedirectResponse("/", 303), m)


@app.post("/logout")
def logout(request: Request, csrf: str = Form(""), user: User = Depends(current_user)):
    check_csrf(user, csrf)
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(COOKIE)
    return resp


# ---------------- dashboard ----------------

def _org(db: Session, user: User) -> Org:
    org = db.get(Org, user.org_id)
    if org is None:
        raise HTTPException(403)
    return org


@app.get("/", response_class=HTMLResponse)
def people_list(request: Request, q: str = "", show: str = "open", user: User = Depends(current_user), db: Session = Depends(get_db)):
    org = _org(db, user)
    open_counts = dict(db.execute(select(Question.person_id, func.count()).where(Question.org_id == org.id, Question.status == "open")
                                  .group_by(Question.person_id)).all())
    high_counts = dict(db.execute(select(Question.person_id, func.count()).where(Question.org_id == org.id, Question.status == "open",
                                                                                 Question.priority == "high").group_by(Question.person_id)).all())
    stmt = select(Person).where(Person.org_id == org.id)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(Person.display_name).like(like),
                              Person.id.in_(select(Contact.person_id).where(Contact.org_id == org.id, func.lower(Contact.handle).like(like)))))
    persons = db.scalars(stmt).all()
    if show == "open":
        persons = [p for p in persons if open_counts.get(p.id)]
    persons.sort(key=lambda p: (-high_counts.get(p.id, 0), -open_counts.get(p.id, 0),
                                -(p.last_message_at.timestamp() if p.last_message_at else 0)))
    channels = {}
    for c in db.scalars(select(Contact).where(Contact.org_id == org.id)):
        channels.setdefault(c.person_id, Counter())[c.channel] += 1
    pending = db.scalar(select(func.count()).select_from(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.status == "pending"))
    return render(request, "people.html", user, persons=persons[:300], open_counts=open_counts, high_counts=high_counts,
                  channels=channels, q=q, show=show, pending=pending, total=len(persons))


@app.get("/people/{pid}", response_class=HTMLResponse)
def person_page(pid: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    org = _org(db, user)
    p = db.get(Person, pid)
    if p is None or p.org_id != org.id:
        raise HTTPException(404)
    contacts = db.scalars(select(Contact).where(Contact.person_id == p.id).order_by(Contact.id)).all()
    messages = db.scalars(select(Message).join(Contact).where(Contact.person_id == p.id).order_by(Message.sent_at)).all()
    questions = db.scalars(select(Question).where(Question.person_id == p.id).order_by(Question.status.desc(), Question.id)).all()
    cids = [c.id for c in contacts]
    events = db.scalars(select(MergeEvent).where(MergeEvent.org_id == org.id, or_(MergeEvent.contact_a_id.in_(cids),
                                                 MergeEvent.contact_b_id.in_(cids))).order_by(MergeEvent.id)).all() if cids else []
    contact_label = {c.id: f"{c.channel} {c.handle}" for c in db.scalars(select(Contact).where(Contact.org_id == org.id,
                     Contact.id.in_({e.contact_a_id for e in events} | {e.contact_b_id for e in events})))}
    return render(request, "person.html", user, p=p, contacts=contacts, messages=messages, questions=questions,
                  events=events, contact_label=contact_label)


@app.post("/people/{pid}/refresh")
def refresh_person(pid: int, csrf: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    p = db.get(Person, pid)
    if p is None or p.org_id != user.org_id:
        raise HTTPException(404)
    services.summarise_person(db, p, force=True)
    db.commit()
    return RedirectResponse(f"/people/{pid}", 303)


def _question(db, qid, user) -> Question:
    q = db.get(Question, qid)
    if q is None or q.org_id != user.org_id:
        raise HTTPException(404)
    return q


@app.post("/questions/{qid}/answer")
def answer(qid: int, answer: str = Form(...), send: str = Form(""), csrf: str = Form(""),
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    q = _question(db, qid, user)
    if not answer.strip():
        raise HTTPException(400, "Answer is empty")
    services.answer_question(db, _org(db, user), q, answer, send == "1", user.email)
    db.commit()
    return RedirectResponse(f"/people/{q.person_id}#q{q.id}", 303)


@app.post("/questions/{qid}/dismiss")
def dismiss(qid: int, csrf: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    q = _question(db, qid, user)
    q.status, q.answered_by = "dismissed", user.email
    db.commit()
    return RedirectResponse(f"/people/{q.person_id}", 303)


@app.post("/contacts/{cid}/separate")
def separate(cid: int, background: BackgroundTasks, csrf: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    c = db.get(Contact, cid)
    if c is None or c.org_id != user.org_id:
        raise HTTPException(404)
    org = _org(db, user)
    services.separate_contact(db, org, c, user.email)
    services.resolve_org(db, org)
    db.commit()
    background.add_task(run_processing, org.id)
    return RedirectResponse(f"/people/{c.person_id}", 303)


@app.get("/review", response_class=HTMLResponse)
def review_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    org = _org(db, user)
    items = db.scalars(select(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.status == "pending")
                       .order_by(ReviewItem.score.desc()).limit(50)).all()
    ids = {i.contact_a_id for i in items} | {i.contact_b_id for i in items}
    contacts = {c.id: c for c in db.scalars(select(Contact).where(Contact.id.in_(ids)))} if ids else {}
    snippets = {}
    for cid in ids:
        snippets[cid] = db.scalars(select(Message).where(Message.contact_id == cid).order_by(Message.sent_at.desc()).limit(2)).all()
    decided = db.scalar(select(func.count()).select_from(ReviewItem).where(ReviewItem.org_id == org.id, ReviewItem.status.in_(["same", "different"])))
    return render(request, "review.html", user, items=items, contacts=contacts, snippets=snippets, decided=decided)


@app.post("/review/{rid}")
def review_decide(rid: int, background: BackgroundTasks, decision: Literal["same", "different"] = Form(...), csrf: str = Form(""),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    item = db.get(ReviewItem, rid)
    if item is None or item.org_id != user.org_id:
        raise HTTPException(404)
    org = _org(db, user)
    services.decide_review(db, org, item, decision == "same", user.email)
    services.resolve_org(db, org)
    db.commit()
    background.add_task(run_processing, org.id)
    return RedirectResponse("/review", 303)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    org = _org(db, user)
    members = db.scalars(select(Membership).where(Membership.org_id == org.id).order_by(Membership.id)).all()
    return render(request, "settings.html", user, org=org, members=members, base=get_settings().public_base_url)


@app.post("/settings/invite")
def invite(email: str = Form(...), csrf: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    if user.role != "owner":
        raise HTTPException(403, "Only the owner can invite")
    email = email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "Enter an email address")
    if not db.scalar(select(Membership).where(Membership.org_id == user.org_id, Membership.email == email)):
        db.add(Membership(org_id=user.org_id, email=email, role="staff"))
        db.commit()
    return RedirectResponse("/settings", 303)


@app.post("/settings/rotate-key")
def rotate_key(csrf: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    check_csrf(user, csrf)
    if user.role != "owner":
        raise HTTPException(403)
    _org(db, user).ingest_key = secrets.token_urlsafe(32)
    db.commit()
    return RedirectResponse("/settings", 303)


# ---------------- ingestion API ----------------

class InboundIn(BaseModel):
    channel: str = Field(min_length=1, max_length=40)
    handle: str = Field(min_length=1, max_length=320, description="Channel address: phone, email, username or session id")
    body: str = Field(min_length=1, max_length=20000)
    external_id: str | None = Field(None, max_length=200)
    sender_name: str = ""
    sent_at: datetime | None = None
    conversation_ref: str = ""
    direction: Literal["in", "out"] = "in"
    phone: str = ""
    email: str = ""


def _org_by_key(db: Session, key: str | None) -> Org:
    if not key:
        raise HTTPException(401, "Missing ingest key")
    org = db.scalar(select(Org).where(Org.ingest_key == key))
    if org is None:
        raise HTTPException(401, "Unknown ingest key")
    return org


@app.post("/api/v1/messages")
def api_ingest(payload: InboundIn | list[InboundIn], background: BackgroundTasks,
               x_ingest_key: str | None = Header(None), db: Session = Depends(get_db)):
    org = _org_by_key(db, x_ingest_key)
    items = payload if isinstance(payload, list) else [payload]
    if len(items) > 500:
        raise HTTPException(413, "Send at most 500 messages per request")
    created = 0
    for it in items:
        ext = it.external_id or hashlib.sha256(
            f"{it.channel}|{it.handle}|{it.body}|{it.sent_at}".encode()).hexdigest()[:40]
        _, new = services.ingest_message(db, org, InboundMessage(
            external_id=ext, channel=it.channel, handle=it.handle, body=it.body, sender_name=it.sender_name,
            sent_at=it.sent_at, conversation_ref=it.conversation_ref, direction=it.direction,
            profile_phone=it.phone, profile_email=it.email))
        created += new
    db.commit()
    if created:
        background.add_task(run_processing, org.id)
    return {"received": len(items), "created": created}


@app.post("/webhooks/chatwoot/{key}")
async def chatwoot_webhook(key: str, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    org = _org_by_key(db, key)
    raw = await request.body()
    s = get_settings()
    if not verify_signature(s.chatwoot_webhook_secret, request.headers.get("x-chatwoot-timestamp"),
                            request.headers.get("x-chatwoot-signature"), raw):
        raise HTTPException(401, "Bad signature")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(400, "Body is not JSON")
    msg = parse_message_created(payload) if isinstance(payload, dict) else None
    if msg is None:
        return {"ignored": True}
    _, new = services.ingest_message(db, org, msg)
    db.commit()
    if new:
        background.add_task(run_processing, org.id)
    return {"created": new}


@app.get("/api/v1/people")
def api_people(request: Request, x_ingest_key: str | None = Header(None), db: Session = Depends(get_db)):
    if x_ingest_key:
        org = _org_by_key(db, x_ingest_key)
    else:
        org = _org(db, current_user(request))
    out = []
    for p in db.scalars(select(Person).where(Person.org_id == org.id).order_by(Person.id)):
        out.append({
            "id": p.id, "name": p.display_name, "summary": p.summary, "profile_facts": p.profile_facts,
            "channels": [{"channel": c.channel, "handle": c.handle} for c in p.contacts],
            "open_questions": [{"id": q.id, "text": q.text, "priority": q.priority, "category": q.category,
                                "source_message_ids": q.source_message_ids} for q in p.questions if q.status == "open"],
        })
    return out


@app.get("/healthz")
def healthz():
    return {"ok": True}
