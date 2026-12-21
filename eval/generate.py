"""Synthetic multi-channel inbox with ground truth, for measuring identity resolution.

Each person writes on 1-3 channels. The data includes the cases that break naive matching:
nicknames, first-name-only profiles, typos, phone numbers in different formats, Gmail dot/case
variants, different people with the same name, family members sharing a booking, messages that
mention someone else's number, and travel agents writing about several guests.

    python -m eval.generate --seed 1 --people 200 --out eval/data/dev.jsonl
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta, timezone

FIRST = ["Rahul", "Priya", "Amit", "Sneha", "Vikram", "Ananya", "Rohan", "Kavya", "Arjun", "Isha",
         "Karan", "Neha", "Siddharth", "Pooja", "Aditya", "Meera", "Mohammed", "Fatima", "Rajesh", "Divya",
         "Abhishek", "Shreya", "Nikhil", "Tanvi", "Varun", "Aisha", "Manish", "Ritu", "Suresh", "Lakshmi",
         "James", "Emily", "Michael", "Sarah", "Robert", "Elizabeth", "William", "Katherine", "Daniel", "Olivia",
         "Thomas", "Sofia", "Chen", "Yuki", "Lucas", "Maria", "Ahmed", "Zara", "Hiro", "Nina"]
LAST = ["Sharma", "Verma", "Gupta", "Singh", "Patel", "Iyer", "Nair", "Reddy", "Khan", "Das",
        "Mehta", "Joshi", "Kapoor", "Rao", "Banerjee", "Chopra", "Malhotra", "Bose", "Pillai", "Agarwal",
        "Smith", "Johnson", "Brown", "Wilson", "Taylor", "Anderson", "Thomas", "Garcia", "Wang", "Tanaka",
        "Rossi", "Muller", "Silva", "Ali", "Kim"]
NICK = {"Robert": "Bob", "William": "Bill", "Michael": "Mike", "Elizabeth": "Liz", "Katherine": "Kate",
        "Daniel": "Dan", "Thomas": "Tom", "Abhishek": "Abhi", "Rajesh": "Raj", "Siddharth": "Sid",
        "Mohammed": "Mohd"}
DOMAINS = ["gmail.com", "gmail.com", "gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "acme.co", "infosys.com"]

TOPICS = [
    ("Can I check in early, around 9 am on {date}?", "early check-in"),
    ("Is airport pickup available? We land at {time} on {date}.", "airport pickup"),
    ("Could you send the GST invoice for my stay?", "invoice"),
    ("I was charged twice for booking {ref}, please refund one charge.", "double charge"),
    ("One of us is vegan, can the restaurant handle that?", "dietary"),
    ("I need to change my dates to {date}, is that possible?", "date change"),
    ("The AC in my room isn't working and nobody has come yet.", "complaint"),
    ("Do you have parking for two cars?", "parking"),
    ("Can we add an extra bed for our child?", "extra bed"),
    ("What is your cancellation policy if I cancel 3 days before?", "cancellation"),
]


def valid_mobile(rng: random.Random) -> str:
    return f"{rng.choice('6789')}{rng.randint(0, 999999999):09d}"


def fmt_phone(digits: str, rng: random.Random) -> str:
    return rng.choice([
        f"+91{digits}", f"+91 {digits[:5]} {digits[5:]}", f"0{digits}", f"{digits[:5]} {digits[5:]}",
        f"+91-{digits[:3]}-{digits[3:6]}-{digits[6:]}", f"91{digits}", f"(+91) {digits}",
    ])


def typo(s: str, rng: random.Random) -> str:
    if len(s) < 5:
        return s
    i = rng.randrange(1, len(s) - 2)
    op = rng.choice(["swap", "drop", "dup"])
    if op == "swap":
        return s[:i] + s[i + 1] + s[i] + s[i + 2:]
    if op == "drop":
        return s[:i] + s[i + 1:]
    return s[:i] + s[i] + s[i:]


class Gen:
    def __init__(self, seed: int, n_people: int):
        self.rng = random.Random(seed)
        self.n = n_people
        self.people = []
        self.rows = []
        self.t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.msg_id = 0
        self.used_phones = set()

    def phone(self):
        while True:
            p = valid_mobile(self.rng)
            if p not in self.used_phones:
                self.used_phones.add(p)
                return p

    def booking(self):
        return f"BK-{self.rng.randint(100000, 999999)}"

    def new_person(self, first=None, last=None, booking=None, kind="guest"):
        r = self.rng
        first = first or r.choice(FIRST)
        last = last or r.choice(LAST)
        pid = len(self.people) + 1
        local = r.choice([f"{first}.{last}", f"{first}{last}", f"{first[0]}{last}", f"{first}{r.randint(1, 99)}"]).lower()
        p = {"pid": pid, "first": first, "last": last, "phone": self.phone(),
             "email": f"{local}{pid}@{r.choice(DOMAINS)}", "booking": booking or self.booking(), "kind": kind}
        self.people.append(p)
        return p

    def emit(self, person, channel, handle, sender_name, body, conv):
        self.msg_id += 1
        ts = self.t0 + timedelta(minutes=self.rng.randint(0, 60 * 24 * 20))
        self.rows.append({
            "external_id": f"m{self.msg_id}", "channel": channel, "handle": handle,
            "sender_name": sender_name, "body": body, "sent_at": ts.isoformat(),
            "conversation_ref": conv, "_truth_person": person["pid"],
        })

    def topic(self, p):
        tmpl, _ = self.rng.choice(TOPICS)
        return tmpl.format(date=f"Dec {self.rng.randint(22, 31)}", time=f"{self.rng.randint(5, 23)}:{self.rng.choice(['00', '30'])}",
                           ref=p["booking"])

    def display(self, p, style):
        f, l = p["first"], p["last"]
        return {"full": f"{f} {l}", "first": f, "nick": f"{NICK.get(f, f)} {l}", "initial": f"{f[0]}. {l}",
                "typo": typo(f"{f} {l}", self.rng), "lower": f"{f.lower()} {l.lower()}"}[style]

    def channel_whatsapp(self, p):
        r = self.rng
        name = self.display(p, r.choice(["full", "full", "first", "nick", "lower"]))
        conv = f"wa-{p['pid']}"
        for _ in range(r.randint(1, 3)):
            self.emit(p, "whatsapp", f"+91{p['phone']}", name, self.topic(p), conv)

    def channel_email(self, p):
        r = self.rng
        local, _, dom = p["email"].partition("@")
        if dom == "gmail.com" and r.random() < 0.4:
            local = local.replace(".", "") if "." in local else local[:3] + "." + local[3:]
        addr = r.choice([local, local.title(), local.upper()]) + "@" + dom
        name = self.display(p, r.choice(["full", "full", "initial", "nick"]))
        body = f"Hello,\n\n{self.topic(p)}"
        if r.random() < 0.6:
            body += f" My booking reference is {p['booking']}."
        if r.random() < 0.4:
            body += f" You can also reach me on WhatsApp at {fmt_phone(p['phone'], r)}."
        body += f"\n\nThanks,\n{p['first']} {p['last']}"
        self.emit(p, "email", addr, name, body, f"em-{p['pid']}")

    def channel_call(self, p):
        r = self.rng
        own = r.random() < 0.8
        number = fmt_phone(p["phone"] if own else self.phone(), r)
        intro = r.choice([f"Hi, this is {p['first']} {p['last']}.", f"Hello, my name is {p['first']} {p['last']}.", "Hello."])
        body = f"[call transcript] {intro} {self.topic(p)}"
        if not own or r.random() < 0.5:
            body += f" Booking {p['booking']}."
        self.emit(p, "phone", number, "", body, f"call-{self.msg_id}")

    def channel_webchat(self, p):
        r = self.rng
        name = self.display(p, r.choice(["full", "typo", "first", "lower"]))
        body = self.topic(p)
        if r.random() < 0.6:
            body += f" Reservation #{p['booking']}"
        if r.random() < 0.3:
            body += f" My email is {p['email']}"
        self.emit(p, "webchat", f"web-session-{r.randint(10**6, 10**7)}", name, body, f"web-{p['pid']}")

    def channel_instagram(self, p):
        r = self.rng
        handle = f"@{p['first'].lower()}_{r.choice(['travels', 'x', str(r.randint(1, 99)), p['last'].lower()])}"
        name = self.display(p, r.choice(["first", "full", "full"]))
        body = self.topic(p)
        if r.random() < 0.3:
            body += f" ref {p['booking']}"
        self.emit(p, "instagram", handle, name, body, f"ig-{p['pid']}")

    def build(self):
        r = self.rng
        chans = [self.channel_whatsapp, self.channel_email, self.channel_call, self.channel_webchat, self.channel_instagram]
        weights = [5, 4, 3, 2, 1]
        base = []
        for _ in range(self.n):
            base.append(self.new_person())
        # confounder 1: different people with the same full name
        for p in r.sample(base, max(2, self.n // 15)):
            base.append(self.new_person(first=p["first"], last=p["last"]))
        # confounder 2: family members sharing one booking
        for p in r.sample(base, max(2, self.n // 12)):
            base.append(self.new_person(last=p["last"], booking=p["booking"]))
        for p in base:
            k = r.choices([1, 2, 3], [0.35, 0.45, 0.2])[0]
            picked = set()
            while len(picked) < k:
                picked.add(r.choices(range(len(chans)), weights)[0])
            for i in sorted(picked):
                chans[i](p)
        # confounder 3: someone gives a relative's number ("call my husband on ...")
        for p in r.sample(base, max(2, self.n // 20)):
            other = r.choice([q for q in base if q["pid"] != p["pid"]])
            rel = r.choice(["husband", "wife", "son", "colleague"])
            self.emit(p, "whatsapp", f"+91{p['phone']}", f"{p['first']} {p['last']}",
                      f"If I don't answer, please call my {rel} on {fmt_phone(other['phone'], r)}.", f"wa-{p['pid']}")
        # confounder 4: travel agents writing about several guests' bookings
        for i in range(max(1, self.n // 50)):
            agent = self.new_person(first=r.choice(["Mohan", "Sunita"]), last="Travels", kind="agent")
            for g in r.sample(base, 4):
                self.emit(agent, "email", agent["email"], f"{agent['first']} Travels",
                          f"Dear team,\n\nFor our guest {g['first']} {g['last']}, booking {g['booking']}: {self.topic(g)}\n\nRegards,\n{agent['first']} Travels",
                          f"em-agent-{agent['pid']}")
        self.rows.sort(key=lambda m: m["sent_at"])
        return self.rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--people", type=int, default=200)
    ap.add_argument("--out", default="eval/data/dev.jsonl")
    a = ap.parse_args()
    rows = Gen(a.seed, a.people).build()
    with open(a.out, "w") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    print(f"wrote {len(rows)} messages to {a.out}")


if __name__ == "__main__":
    main()
