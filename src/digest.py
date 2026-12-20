"""Weekly HubSpot ticket with the nightly trademark run emails.

Reads the nightly emails
  "Automatic trademark RenewalNotification creation for <date>"
  "Automatic trademark Invoice creation for <date>"
(back-end-admin@ -> help@, HubSpot Help desk -> Spam) through the Conversations API,
and keeps ONE ticket per week (email dates Tuesday-Monday) up to date:
  - description = the causes and the trademark cases, as written in the emails
  - one note per email date with that night's prod-run email text.

Every run is safe to repeat: it finds the week's ticket and its notes, and only adds
what is missing. A day the schedule skips is caught up by the next run. A date is done
only when both emails are on its notes: an email that arrives after the date's first
note is added later as its own note, without repeating the other (F4).

Public repo: never print case refs, company names or email text. Logs = counts only.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
CPH = ZoneInfo("Europe/Copenhagen")
API = "https://api.hubapi.com"
INBOX_ID = "446169950"                       # help@ inbox
SENDER = "back-end-admin@patentrenewal.com"
SUBJECTS = {                                 # kind -> subject prefix (date follows)
    "rnot": "Automatic trademark RenewalNotification creation for ",
    "inv": "Automatic trademark Invoice creation for ",
}
KIND_TITLE = {"rnot": "RenewalNotification email", "inv": "Invoice email"}
TEST_COMPANY = "AIP Genius Test FZ-LLC"      # other environment, ~00:00 message (H3v)
PLAN_URL = "https://app.notion.com/p/42fff6354f858099b6b7cb9c622f1273"
PORTAL_ID = "8124475"
SLACK_ENV = "SLACK_WEBHOOK_URL"              # #trademark-ops incoming webhook

TICKET = {
    "hs_pipeline": "901116074",              # CX>OX/LT
    "hs_pipeline_stage": "1363566080",       # AWAITING CX
    "hubspot_owner_id": "303115664",         # DT
    "ox_lt": "trademark",                    # OX/LT/Trademark/CS
    "tm_ticket_type": "trademark_processing",
    "action_required_customer_name": "General",
    "action_required_query_type": "general_case_question",
}
NOTE_TO_TICKET = 228                         # HubSpot-defined association type id
MISSING_AFTER = dtime(4, 0)                  # Copenhagen time: after this, a night without email is "missing"

LINE_RE = re.compile(r"^(?P<company>.+?): (?P<n>\d+) (?P<cause>.+?): (?P<refs>R-\S+(?:, R-\S+)*)\s*$")
REF_RE = re.compile(r"R-\d+-T-[\w-]+")


# --------------------------------------------------------------------------- #
# Pure logic (unit tested)
# --------------------------------------------------------------------------- #
def week_start(d: date) -> date:
    """Tuesday of the Tue-Mon week that holds email date d."""
    return d - timedelta(days=(d.weekday() - 1) % 7)


def week_dates(start: date) -> list[date]:
    return [start + timedelta(days=i) for i in range(7)]


def subject_kind_date(subject: str) -> tuple[str, date] | None:
    for kind, prefix in SUBJECTS.items():
        if subject.startswith(prefix):
            try:
                return kind, date.fromisoformat(subject[len(prefix):].strip()[:10])
            except ValueError:
                return None
    return None


@dataclass
class Line:
    section: str
    company: str
    cause: str
    refs: list[str]


@dataclass
class Parsed:
    lines: list[Line] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)


def parse_email(text: str) -> Parsed:
    """Split an email into (section, company, cause, refs). Unknown lines are kept."""
    out = Parsed()
    section = ""
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s:
            continue
        m = LINE_RE.match(s)
        if m:
            refs = REF_RE.findall(m["refs"])
            out.lines.append(Line(section, m["company"].strip(), m["cause"].strip(), refs))
        elif s.endswith(":") and "R-" not in s:
            section = s[:-1].strip()
        else:
            out.unparsed.append(s)
    return out


def is_test_only(p: Parsed) -> bool:
    return bool(p.lines) and all(l.company == TEST_COMPANY for l in p.lines)


@dataclass
class Message:
    kind: str
    email_date: date
    received: datetime      # UTC
    subject: str
    text: str
    parsed: Parsed


def pick_prod(messages: list[Message]) -> dict[tuple[str, date], Message]:
    """Per (kind, email date): the latest message that is not the test-environment one."""
    best: dict[tuple[str, date], Message] = {}
    for m in messages:
        if is_test_only(m.parsed):
            continue
        k = (m.kind, m.email_date)
        if k not in best or m.received > best[k].received:
            best[k] = m
    return best


def note_header(d: date) -> str:
    return f"Email date: {d.isoformat()}"


def note_text(d: date, msgs: dict[str, Message], follow_up: bool = False) -> str:
    """First note of a date: both emails (an absent one says so).
    Follow-up note (F4): only the email(s) that arrived after the first note."""
    parts = [note_header(d), ""]
    if follow_up:
        parts += ["Added later: this email arrived after the first note for this date.", ""]
    for kind in ("rnot", "inv"):
        m = msgs.get(kind)
        title = SUBJECTS[kind] + d.isoformat()
        if not m:
            if not follow_up:
                parts += [f"=== {title} ===", "No prod run email found.", ""]
            continue
        rec = m.received.astimezone(CPH).strftime("%Y-%m-%d %H:%M %Z")
        parts += [f"=== {title} ===", f"Received: {rec}", "", m.text.strip(), ""]
    return "\n".join(parts).rstrip() + "\n"


def missing_note_text(d: date) -> str:
    return f"{note_header(d)}\n\nNo prod run email found for {d.isoformat()} (checked {{checked}}).\n"


def to_html(text: str) -> str:
    return "".join(f"<p>{html.escape(l) if l else '<br>'}</p>" for l in text.splitlines())


def from_html(body: str) -> str:
    t = re.sub(r"(?i)<br\s*/?>", "\n", body or "")
    t = re.sub(r"(?i)</p>|</div>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t)


def classify_note(body_html: str) -> tuple[date, frozenset[str]] | None:
    """(email date, kinds whose email text is on the note) for a note this tool wrote, else None.
    A "No prod run email found" note (or section) holds no kind."""
    t = from_html(body_html)
    m = re.search(r"Email date: (\d{4}-\d{2}-\d{2})", t)
    if not m:
        return None
    d = date.fromisoformat(m[1])
    kinds = frozenset(k for k, prefix in SUBJECTS.items()
                      if re.search(r"=== " + re.escape(prefix) + r"\d{4}-\d{2}-\d{2} ===\s*Received:", t))
    return d, kinds


def ticket_subject(start: date) -> str:
    end = start + timedelta(days=6)
    return f"TM nightly run: skipped cases, week {start:%-d %b %Y} – {end:%-d %b %Y}"


def build_description(start: date, due: list[date], prod: dict[tuple[str, date], Message]) -> str:
    end = start + timedelta(days=6)
    found = {k: [d for d in due if (k, d) in prod] for k in SUBJECTS}
    missing = sorted({d for d in due for k in SUBJECTS if (k, d) not in prod})
    out = [
        "Source: the nightly trademark run emails from back-end-admin@patentrenewal.com to help@ "
        "(HubSpot Help desk → Spam):",
        f'- "{SUBJECTS["rnot"]}[date]"',
        f'- "{SUBJECTS["inv"]}[date]"',
        f"Email dates {start.isoformat()} to {end.isoformat()} (Tue–Mon). "
        f"Prod run emails found so far: RenewalNotification {len(found['rnot'])} of {len(due)}, "
        f"Invoice {len(found['inv'])} of {len(due)}. "
        f"Missing: {', '.join(d.isoformat() for d in missing) if missing else 'none'}.",
        "Each night's email text is in the notes (1 note per email date). "
        "The ~00:00 message listing only the test company is left out.",
        f"Plan: {PLAN_URL}",
        "",
    ]
    for letter, kind in (("A", "rnot"), ("B", "inv")):
        out.append(f"{letter}. {KIND_TITLE[kind]}")
        # (section, cause) -> company -> ordered unique refs, in order of first appearance
        causes: dict[tuple[str, str], dict[str, list[str]]] = {}
        unparsed: list[str] = []
        for d in due:
            m = prod.get((kind, d))
            if not m:
                continue
            for l in m.parsed.lines:
                comp = causes.setdefault((l.section, l.cause), {}).setdefault(l.company, [])
                comp.extend(r for r in l.refs if r not in comp)
            unparsed.extend(u for u in m.parsed.unparsed if u not in unparsed)
        if not causes and not unparsed:
            out += ["No skipped cases listed.", ""]
            continue
        section = None
        n = 0
        for (sec, cause), companies in causes.items():
            if sec != section:
                section = sec
                if sec:
                    out.append(f"[{sec}]")
            n += 1
            total = sum(len(v) for v in companies.values())
            out.append(f"{n}. {cause} ({total} case{'s' if total != 1 else ''})")
            for comp, refs in companies.items():
                out.append(f"   {comp}: {', '.join(refs)}")
        if unparsed:
            out.append("Lines not recognised (new email format?):")
            out += [f"   {u}" for u in unparsed]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def ticket_url(ticket_id: str) -> str:
    return f"https://app.hubspot.com/contacts/{PORTAL_ID}/record/0-5/{ticket_id}"


def slack_escape(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_post_text(d: date, got: dict[str, "Message"], subject: str, url: str) -> str:
    """Daily post: email date, ticket link, and whether each prod email arrived. No case data."""
    parts = []
    for kind, label in (("rnot", "RenewalNotification email"), ("inv", "Invoice email")):
        m = got.get(kind)
        parts.append(f"{label} ✅ {m.received.astimezone(CPH):%H:%M}" if m else f"{label} ⚠️ not found")
    return (f"📬 *TM nightly run – email date {d.isoformat()}*\n"
            f"Ticket: <{url}|{slack_escape(subject)}>\n"
            + " · ".join(parts))


def failure_post_text(run_url: str) -> str:
    return (f"❌ *TM nightly run digest failed* – <{run_url}|GitHub run>\n"
            "The HubSpot ticket may be missing a note; the next run catches up once the cause is fixed.")


def send_slack(text: str) -> bool:
    """Post to #trademark-ops. Never raises: a Slack problem must not stop the HubSpot part."""
    url = os.environ.get(SLACK_ENV)
    if not url:
        print("slack: webhook not set, post skipped")
        return False
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30):
            pass
        print("slack: posted")
        return True
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", type(e).__name__)
        print(f"slack: post failed ({code})")
        return False


# --------------------------------------------------------------------------- #
# HubSpot
# --------------------------------------------------------------------------- #
class HubSpot:
    def __init__(self, token: str | None):
        # None: the cloud environment's network secret adds the Authorization header
        # for api.hubapi.com, so the token never sits in this session.
        self.token = token

    def call(self, method: str, path: str, body: dict | None = None, query: dict | None = None):
        url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(6):
            headers = {"Content-Type": "application/json"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 5:
                    time.sleep(2 ** attempt)
                    continue
                # status + HubSpot's category only: the body may echo data
                raise RuntimeError(f"HubSpot {method} {path} failed: HTTP {e.code}") from None

    # --- emails ---
    def run_messages(self, since_utc: datetime) -> list[Message]:
        threads, after = [], None
        while True:
            q = {"inboxId": INBOX_ID, "sort": "latestMessageTimestamp", "limit": "100",
                 "latestMessageTimestampAfter": since_utc.strftime("%Y-%m-%dT%H:%M:%SZ")}
            if after:
                q["after"] = after
            d = self.call("GET", "/conversations/v3/conversations/threads", query=q)
            threads += d.get("results", [])
            after = d.get("paging", {}).get("next", {}).get("after")
            if not after:
                break
        backend = [t for t in threads if self._maybe_backend(t)]
        msgs: list[Message] = []
        for t in backend:
            d = self.call("GET", f"/conversations/v3/conversations/threads/{t['id']}/messages")
            for m in d.get("results", []):
                if m.get("type") != "MESSAGE":
                    continue
                kd = subject_kind_date(m.get("subject") or "")
                senders = [s.get("deliveryIdentifier", {}).get("value", "") for s in m.get("senders") or []]
                if not kd or SENDER not in senders:
                    continue
                text = m.get("text") or ""
                msgs.append(Message(kd[0], kd[1],
                                    datetime.fromisoformat(m["createdAt"].replace("Z", "+00:00")),
                                    m["subject"], text, parse_email(text)))
        print(f"threads scanned: {len(threads)}, spam threads read: {len(backend)}, run messages: {len(msgs)}")
        return msgs

    @staticmethod
    def _maybe_backend(t: dict) -> bool:
        # The run emails land in spam. Reading every thread's messages would be slow,
        # so only spam threads are opened; the sender + subject are checked per message.
        return bool(t.get("spam"))

    # --- ticket + notes ---
    def find_ticket(self, subject: str) -> str | None:
        d = self.call("POST", "/crm/v3/objects/tickets/search", {
            "filterGroups": [{"filters": [
                {"propertyName": "subject", "operator": "EQ", "value": subject},
                {"propertyName": "hs_pipeline", "operator": "EQ", "value": TICKET["hs_pipeline"]}]}],
            "properties": ["subject"], "limit": 10})
        hits = [r["id"] for r in d.get("results", []) if r["properties"].get("subject") == subject]
        return sorted(hits)[0] if hits else None

    def create_ticket(self, subject: str, description: str) -> str:
        props = dict(TICKET, subject=subject, content=description)
        return self.call("POST", "/crm/v3/objects/tickets", {"properties": props})["id"]

    def update_description(self, ticket_id: str, description: str) -> None:
        self.call("PATCH", f"/crm/v3/objects/tickets/{ticket_id}", {"properties": {"content": description}})

    def ticket_notes(self, ticket_id: str) -> list[str]:
        ids, after = [], None
        while True:
            q = {"limit": "500"}
            if after:
                q["after"] = after
            d = self.call("GET", f"/crm/v4/objects/tickets/{ticket_id}/associations/notes", query=q)
            ids += [str(r["toObjectId"]) for r in d.get("results", [])]
            after = d.get("paging", {}).get("next", {}).get("after")
            if not after:
                break
        bodies = []
        for i in range(0, len(ids), 100):
            d = self.call("POST", "/crm/v3/objects/notes/batch/read", {
                "properties": ["hs_note_body"], "inputs": [{"id": x} for x in ids[i:i + 100]]})
            bodies += [r["properties"].get("hs_note_body") or "" for r in d.get("results", [])]
        return bodies

    def add_note(self, ticket_id: str, text: str, when: datetime) -> None:
        self.call("POST", "/crm/v3/objects/notes", {
            "properties": {"hs_note_body": to_html(text),
                           "hs_timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "hubspot_owner_id": TICKET["hubspot_owner_id"]},
            "associations": [{"to": {"id": ticket_id}, "types": [
                {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": NOTE_TO_TICKET}]}]})


# --------------------------------------------------------------------------- #
# One week
# --------------------------------------------------------------------------- #
def due_dates(start: date, now: datetime) -> list[date]:
    """Email dates of this week whose run should have happened by now (Copenhagen time)."""
    local = now.astimezone(CPH)
    return [d for d in week_dates(start) if d <= local.date()]


def missing_due(d: date, now: datetime) -> bool:
    local = now.astimezone(CPH)
    return local.date() > d or (local.date() == d and local.time() >= MISSING_AFTER)


def run_week(hs: HubSpot, start: date, now: datetime, msgs: list[Message],
             dry_run: bool, out_dir: Path | None) -> None:
    due = due_dates(start, now)
    if not due:
        return
    prod = pick_prod([m for m in msgs if start <= m.email_date <= start + timedelta(days=6)])
    subject = ticket_subject(start)
    desc = build_description(start, due, prod)

    ticket_id = hs.find_ticket(subject)
    have: dict[date, set[str]] = {}
    if ticket_id:
        for body in hs.ticket_notes(ticket_id):
            c = classify_note(body)
            if c:
                have.setdefault(c[0], set()).update(c[1])

    to_add = plan_notes(due, prod, have, now)

    if ticket_id and not to_add:
        # Every due night already has its note: nothing new, leave the ticket as it is
        # (also keeps a finished week intact if old spam threads are deleted later).
        print(f"week {start.isoformat()}: up to date")
        return
    action = "update" if ticket_id else "create"
    print(f"week {start.isoformat()}: nights due {len(due)}, prod emails "
          f"{sum(1 for k in prod if k[1] in due)}, ticket {action}, notes to add {len(to_add)}")

    if out_dir:
        wdir = out_dir / f"week_{start.isoformat()}"
        (wdir / "notes").mkdir(parents=True, exist_ok=True)
        (wdir / "ticket.txt").write_text(
            f"Subject: {subject}\nAction: {action} (existing id: {ticket_id or '-'})\n"
            f"Properties: {json.dumps(TICKET, indent=2)}\n\n--- Description ---\n{desc}")
        for d, text, when in to_add:
            (wdir / "notes" / f"{d.isoformat()}.txt").write_text(
                f"Note timestamp: {when.isoformat()}\n\n{text}")
            (wdir / "slack").mkdir(exist_ok=True)
            (wdir / "slack" / f"{d.isoformat()}.txt").write_text(
                slack_post_text(d, day_msgs(prod, d), subject, ticket_url(ticket_id or "NEW")))

    if dry_run:
        return
    if not ticket_id:
        if not prod and not to_add:
            return
        ticket_id = hs.create_ticket(subject, desc)
    else:
        hs.update_description(ticket_id, desc)
    for d, text, when in sorted(to_add):
        hs.add_note(ticket_id, text, when)
        # One post per email date, after its note is on the ticket.
        send_slack(slack_post_text(d, day_msgs(prod, d), subject, ticket_url(ticket_id)))


def plan_notes(due: list[date], prod: dict[tuple[str, date], Message],
               have: dict[date, set[str]], now: datetime) -> list[tuple[date, str, datetime]]:
    """Notes to add. have = email date -> kinds already on the ticket's notes
    (a date with only a "missing" note maps to an empty set).

    F4: a date is done only when BOTH emails are on its notes. An email that arrives
    after the date's first note gets its own follow-up note; what is there is not repeated."""
    to_add: list[tuple[date, str, datetime]] = []
    for d in due:
        got = day_msgs(prod, d)
        on_ticket = have.get(d, set())
        new = {k: m for k, m in got.items() if k not in on_ticket}
        if new:
            when = max(m.received for m in new.values())
            if on_ticket:      # some email text already there -> only the late one(s)
                to_add.append((d, note_text(d, new, follow_up=True), when))
            else:              # first note with email text (a "missing" note may exist)
                to_add.append((d, note_text(d, got), when))
        elif not got and d not in have and missing_due(d, now):
            text = missing_note_text(d).replace(
                "{checked}", now.astimezone(CPH).strftime("%Y-%m-%d %H:%M %Z"))
            to_add.append((d, text, datetime.combine(d, MISSING_AFTER, CPH).astimezone(timezone.utc)))
    return to_add


def day_msgs(prod: dict[tuple[str, date], Message], d: date) -> dict[str, Message]:
    return {k: prod[(k, d)] for k in SUBJECTS if (k, d) in prod}


def repost(hs: HubSpot, d: date, msgs: list[Message], dry_run: bool) -> int:
    """(Re)send the Slack post for one email date. Touches nothing in HubSpot."""
    start = week_start(d)
    subject = ticket_subject(start)
    ticket_id = hs.find_ticket(subject)
    if not ticket_id:
        print(f"no ticket for the week of {d.isoformat()}", file=sys.stderr)
        return 1
    prod = pick_prod([m for m in msgs if m.email_date == d])
    text = slack_post_text(d, day_msgs(prod, d), subject, ticket_url(ticket_id))
    if dry_run:
        print("slack: dry run, not posted")
        return 0
    return 0 if send_slack(text) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="read only, write nothing to HubSpot")
    ap.add_argument("--out", type=Path, help="write the ticket and notes as text files here (local use only)")
    ap.add_argument("--now", help="TESTING: act as if it were this Copenhagen time, e.g. 2026-12-07T08:00")
    ap.add_argument("--week", help="only this week (its Tuesday, YYYY-MM-DD)")
    ap.add_argument("--post-date", help="only (re)send the Slack post for this email date; no HubSpot writes")
    ap.add_argument("--failure-post", metavar="RUN_URL", help="only send the ❌ failure post (used by the workflow)")
    a = ap.parse_args(argv)

    if a.failure_post:
        return 0 if send_slack(failure_post_text(a.failure_post)) else 1

    token = os.environ.get("HUBSPOT_ACCESS_TOKEN") or None
    if not token:
        # Claude cloud environment: a network secret for api.hubapi.com adds the header.
        # Anywhere else, HubSpot answers 401 and the run fails (-> failure post).
        print("hubspot: no HUBSPOT_ACCESS_TOKEN, relying on the network secret")
    now = (datetime.fromisoformat(a.now).replace(tzinfo=CPH) if a.now
           else datetime.now(timezone.utc))
    today = now.astimezone(CPH).date()
    if a.week:
        weeks = [week_start(date.fromisoformat(a.week))]
    else:
        cur = week_start(today)
        weeks = [cur - timedelta(days=7), cur]   # previous week too, to catch up a missed Monday

    hs = HubSpot(token)
    if a.post_date:
        d = date.fromisoformat(a.post_date)
        since = datetime.combine(d - timedelta(days=2), dtime(0, 0), timezone.utc)
        return repost(hs, d, hs.run_messages(since), a.dry_run)
    # Email for date D is sent around D 00:00-03:00 Copenhagen = D-1 23:00 UTC onwards.
    since = datetime.combine(weeks[0] - timedelta(days=1), dtime(0, 0), timezone.utc)
    msgs = hs.run_messages(since)
    for w in weeks:
        run_week(hs, w, now, msgs, a.dry_run, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
