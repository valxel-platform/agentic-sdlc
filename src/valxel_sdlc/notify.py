"""Tell people when they're needed, instead of making them check.

Each person chooses (on any feature page, or their settings): an email address, and whether to be
told when a decision waits for them, and when work they watch reaches staging. A decision waits for
someone when they match its approvers (a team they're in, or their login).

Channels, configured by the operator:

    VALXEL_SMTP_HOST (and _PORT, _USER, _PASSWORD, _FROM)   email to the person's address
    VALXEL_NOTIFY_WEBHOOK                                    a chat webhook (Slack-style {"text": ...})
                                                             for the team, naming who's needed

Messages carry the thread id, its title, what's waiting and a link: never document contents, so
nothing from a PHI product's documents leaves the tool. Each question is announced once. A message a
channel didn't take is kept in the shared notes and tried again (`retry`), only on that channel.
Preferences are kept in <artifact dir>/notify.json (one replica); the outbox keeps the last 200
messages for the page that shows what was sent.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import smtplib
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from .secret_ring import get as secret_get

log = logging.getLogger(__name__)
OUTBOX = 200
UNSENT = "notify:unsent"  # the shared note: what a channel didn't take
RETRY_S, RETRY_MAX_S = 60, 3600  # the wait doubles from one to the other
GIVE_UP_S = 24 * 3600


@dataclass
class Prefs:
    login: str
    email: str = ""
    needed: bool = True  # a decision waits for me
    staging: bool = False  # work I watch reached staging
    teams: list[str] = field(default_factory=list)  # kept from sign-in, to match approvers while signed out
    watch: list[str] = field(default_factory=list)  # thread ids


def _matches(p: Prefs, approver: str) -> bool:
    a = approver.strip().lstrip("@").lower()
    return a in {t.lower() for t in p.teams} if "/" in a else a == p.login.lower()


class Notifier:
    def __init__(self, root: Path, *, base_url: str = "", send_email=None, post=None) -> None:
        self.path = Path(root) / "notify.json"
        self.base_url = (base_url or os.environ.get("VALXEL_PUBLIC_URL", "")).rstrip("/")
        self._lock = threading.Lock()
        self._send_email = send_email or _smtp
        self._post = post or _webhook
        self.prefs: dict[str, Prefs] = {}
        self.cluster: Any = None  # shared notes (cluster.py), set by the engine: any replica can retry
        self.announced: set[str] = set()
        self.outbox: list[dict] = []
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.prefs = {k: Prefs(**v) for k, v in (data.get("prefs") or {}).items()}
                self.announced = set(data.get("announced") or [])
            except (ValueError, TypeError):
                log.warning("notify.json couldn't be read; starting with no preferences")

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"prefs": {k: asdict(v) for k, v in self.prefs.items()},
                                             "announced": sorted(self.announced)[-5000:]}), encoding="utf-8")
        except OSError as exc:
            log.warning("couldn't save notification preferences: %s", exc)

    def get(self, login: str, teams: list[str] | None = None) -> Prefs:
        with self._lock:
            p = self.prefs.get(login) or Prefs(login=login)
            if teams is not None and teams != p.teams:
                p.teams = list(teams)
                self.prefs[login] = p
                self._save()
            return p

    def set(self, login: str, teams: list[str], **changes) -> Prefs:
        with self._lock:
            p = self.prefs.get(login) or Prefs(login=login)
            for k, v in changes.items():
                if v is not None and k in ("email", "needed", "staging"):
                    setattr(p, k, v)
            p.teams = list(teams)
            self.prefs[login] = p
            self._save()
            return p

    def watch(self, login: str, thread_id: str, on: bool) -> Prefs:
        with self._lock:
            p = self.prefs.get(login) or Prefs(login=login)
            p.watch = sorted(set(p.watch) | {thread_id}) if on else [w for w in p.watch if w != thread_id]
            self.prefs[login] = p
            self._save()
            return p

    def email_ready(self) -> bool:
        """Whether email goes anywhere: an injected sender, or SMTP configured (Amazon SES's SMTP
        endpoint works: VALXEL_SMTP_HOST=email-smtp.<region>.amazonaws.com)."""
        return self._send_email is not _smtp or bool(os.environ.get("VALXEL_SMTP_HOST"))

    def invite(self, to: str, *, workspace: str, by: str, role: str, url: str) -> bool:
        """An invitation to a workspace: who asked, the role, and the one-time link. True when it
        was sent; the admin shares the link themselves otherwise."""
        if not to or not self.email_ready():
            return False
        text = (f"{by} invited you to the {workspace} workspace in Valxel, as {role}.\n\n"
                f"Accept the invitation (the link works once, for you alone):\n{url}\n\n"
                "If you weren't expecting this, ignore this email.")
        try:
            self._send_email(to, f"Join {workspace} in Valxel", text)
        except Exception:
            log.exception("Invitation email to %s failed", to)
            return False
        with self._lock:  # who was invited, never the link
            self.outbox = (self.outbox + [{"at": datetime.now(timezone.utc).isoformat(), "kind": "invite",
                                           "ref": workspace, "subject": f"Join {workspace} in Valxel",
                                           "to": [], "emailed": [to]}])[-OUTBOX:]
        return True

    def workspace_notice(self, to: str, *, workspace: str, text: str) -> bool:
        """A notice to a member about their workspace itself (it was paused or resumed): by email,
        when email is set up. True when sent."""
        if not to or not self.email_ready():
            return False
        subject = f"Valxel: {workspace}"
        try:
            self._send_email(to, subject, text)
        except Exception:
            log.exception("Workspace notice to %s failed", to)
            return False
        with self._lock:
            self.outbox = [*self.outbox, {"at": datetime.now(UTC).isoformat(), "kind": "workspace",
                                          "ref": workspace, "subject": subject, "to": [], "emailed": [to]}][-OUTBOX:]
        return True

    def link(self, thread_id: str) -> str:
        kind = (thread_id.split("-") + ["", ""])[1]
        path = {"INI": "initiatives", "REL": "releases", "PRD": "products", "REV": "reviews",
                "INC": "incidents"}.get(kind, "features")
        return f"{self.base_url}/{path}/{thread_id}" if self.base_url else thread_id

    def _send(self, people: list[Prefs], subject: str, text: str, kind: str, ref: str) -> None:
        to = [p for p in people if p.email]
        msg = {"at": datetime.now(timezone.utc).isoformat(), "kind": kind, "ref": ref, "subject": subject,
               "to": [p.login for p in people], "emailed": [p.login for p in to]}
        failed: list[dict] = []
        for p in to:
            try:
                self._send_email(p.email, subject, text)
            except Exception as exc:  # a failed email never stops the work
                msg.setdefault("errors", []).append(f"{p.login}: {type(exc).__name__}")
                failed.append({"email": p.email, "subject": subject, "text": text})
        if secret_get("VALXEL_NOTIFY_WEBHOOK") or self._post is not _webhook:
            chat = f"{subject} ({', '.join('@' + p.login for p in people)})\n{text}"
            try:
                self._post(chat)
                msg["posted"] = True
            except Exception as exc:
                msg.setdefault("errors", []).append(f"webhook: {type(exc).__name__}")
                failed.append({"text": chat})
        self.outbox = (self.outbox + [msg])[-OUTBOX:]
        if failed and self.cluster is not None:
            now = time.time()
            # shortcut: one list, read then written (as grader/requests.py): two replicas failing in the
            # same instant can lose an entry; a table of its own if that ever shows.
            self.cluster.put(UNSENT, [*(self.cluster.get(UNSENT) or []), *(
                {**f, "id": uuid.uuid4().hex[:12], "kind": kind, "ref": ref, "first": now, "tries": 1,
                 "due": now + RETRY_S} for f in failed)][-OUTBOX:])

    def retry(self, wanted: Callable[[dict], bool] = lambda m: True, clock: Callable[[], float] = time.time) -> int:
        """Send again what a channel didn't take, once it's due. `wanted` says whether a message still
        matters (its decision may have been made meanwhile). Returns how many went out; raises when one
        is given up, so the watcher's job health shows it."""
        kept: dict[str, dict | None] = {}  # id -> as it stands now, None once it's done with
        sent, gave_up = 0, []
        for m in (self.cluster.get(UNSENT) or []) if self.cluster is not None else []:
            if m["due"] > clock():
                continue
            kept[m["id"]] = None
            if not wanted(m):
                continue
            try:
                if m.get("email"):
                    self._send_email(m["email"], m["subject"], m["text"])
                else:
                    self._post(m["text"])
                sent += 1
            except Exception as exc:  # the next message still goes
                log.exception("notification about %s not delivered (try %d)", m["ref"], m["tries"] + 1)
                if clock() - m["first"] >= GIVE_UP_S:
                    gave_up.append(f"{m['kind']} {m['ref']} ({type(exc).__name__})")
                else:
                    kept[m["id"]] = {**m, "tries": m["tries"] + 1,
                                     "due": clock() + min(RETRY_MAX_S, RETRY_S * 2 ** m["tries"])}
        if kept:  # read again: a message may have failed while these were being sent
            now_there = self.cluster.get(UNSENT) or []
            self.cluster.put(UNSENT, [x for m in now_there if (x := kept.get(m["id"], m)) is not None])
        if gave_up:
            raise RuntimeError("notifications given up after a day: " + ", ".join(gave_up))
        return sent

    def needed(self, item: dict, thread_title: str = "") -> list[str]:
        """A decision is waiting: tell each person who can make it and asked to be told. Once."""
        ref = f"{item.get('feature_id')}:{item.get('interrupt_id')}"
        with self._lock:
            if ref in self.announced:
                return []
            self.announced.add(ref)
            people = [p for p in self.prefs.values() if p.needed
                      and any(_matches(p, a) for a in item.get("approvers") or [])]
            self._save()
        if not people:
            return []
        what = item.get("label") or item.get("gate", "").upper() or item.get("type", "a decision")
        tid = item.get("feature_id", "")
        subject = f"You're needed: {what} for {tid} {thread_title}".strip()
        self._send(people, subject, f"{tid} {thread_title} is waiting for {what}.\n{self.link(tid)}", "needed", ref)
        return [p.login for p in people]

    def notice(self, thread_id: str, title: str, text: str, approvers: list[str], ref: str) -> list[str]:
        """Something the people who decide a thread should know ahead of time (a release date that
        its features won't make). Once per ref."""
        with self._lock:
            if ref in self.announced:
                return []
            self.announced.add(ref)
            people = [p for p in self.prefs.values() if p.needed and any(_matches(p, a) for a in approvers)]
            self._save()
        self._send(people, f"{thread_id} {title}: {text.splitlines()[0]}", f"{text}\n{self.link(thread_id)}",
                   "notice", ref)
        return [p.login for p in people]

    def reached(self, thread_id: str, title: str, where: str) -> list[str]:
        """Work reached a stage (staging): tell the people watching it who asked for that."""
        ref = f"{thread_id}:{where}"
        with self._lock:
            if ref in self.announced:
                return []
            self.announced.add(ref)
            people = [p for p in self.prefs.values() if p.staging and thread_id in p.watch]
            self._save()
        if people:
            self._send(people, f"{thread_id} {title} reached {where}", f"{thread_id} {title} reached {where}.\n"
                       f"{self.link(thread_id)}", "reached", ref)
        return [p.login for p in people]


def _smtp(to: str, subject: str, text: str) -> None:
    host = os.environ.get("VALXEL_SMTP_HOST", "")
    if not host:
        return
    m = EmailMessage()
    m["From"] = os.environ.get("VALXEL_SMTP_FROM", "valxel@localhost")
    m["To"], m["Subject"] = to, subject
    m.set_content(text)
    with smtplib.SMTP(host, int(os.environ.get("VALXEL_SMTP_PORT", "587")), timeout=10) as s:
        s.starttls()
        if os.environ.get("VALXEL_SMTP_USER"):
            s.login(os.environ["VALXEL_SMTP_USER"], _smtp_password())
        s.send_message(m)


def _webhook(text: str) -> None:
    from .secret_ring import get

    url = get("VALXEL_NOTIFY_WEBHOOK")
    if url:
        _post_json(url, {"text": text})


PAGERDUTY_EVENTS = "https://events.pagerduty.com/v2/enqueue"


def operator(text: str, *, key: str = "", resolved: bool = False, severity: str = "error",
             send: Callable[[str, dict], None] | None = None) -> list[str]:
    """Tell the tool's own operator about the tool (not a product): its health checks, its watcher
    jobs, safe mode. Every channel that is set, each on its own so one down doesn't stop the rest:

        VALXEL_NOTIFY_WEBHOOK            a Slack or Teams incoming webhook ({"text": ...})
        VALXEL_OPERATOR_PAGERDUTY_KEY    an Events API v2 integration key: one alert per `key`,
                                         resolved when the tool says it's over
        VALXEL_OPERATOR_EMAIL            addresses, comma-separated, through the SMTP settings

    `key` names the problem (stable while it lasts); without one it's the text without its numbers.
    Returns the channels it reached."""
    from .secret_ring import get

    key = key or hashlib.sha256(re.sub(r"\d+", "#", text).encode()).hexdigest()[:16]
    shown = f"Resolved: {text}" if resolved else text
    reached = []
    try:
        if get("VALXEL_NOTIFY_WEBHOOK"):
            _webhook(shown)
            reached.append("webhook")
    except Exception:  # the next channel still goes
        log.exception("operator webhook not delivered")
    try:
        if routing := get("VALXEL_OPERATOR_PAGERDUTY_KEY"):
            event: dict[str, Any] = {"routing_key": routing, "dedup_key": f"valxel-tool:{key}",
                     "event_action": "resolve" if resolved else "trigger"}
            if not resolved:
                event["payload"] = {"summary": text[:1000], "source": "valxel-sdlc", "severity": severity,
                                    "component": "valxel-sdlc"}
            (send or _post_json)(PAGERDUTY_EVENTS, event)
            reached.append("pagerduty")
    except Exception:  # likewise
        log.exception("operator page not delivered")
    try:
        to = [a.strip() for a in os.environ.get("VALXEL_OPERATOR_EMAIL", "").split(",") if a.strip()]
        if to and os.environ.get("VALXEL_SMTP_HOST"):
            for address in to:
                _smtp(address, ("Resolved: " if resolved else "") + "Valxel SDLC needs attention", shown)
            reached.append("email")
    except Exception:  # likewise
        log.exception("operator email not delivered")
    return reached


def operator_alert(text: str, *, key: str = "", resolved: bool = False, severity: str = "error") -> None:
    """An `alert` callable that reaches the operator's channels (what the watcher and the health
    check use unless given another)."""
    operator(text, key=key, resolved=resolved, severity=severity)


def say(alert: Callable[..., None], text: str, *, key: str = "", resolved: bool = False,
        severity: str = "error") -> None:
    """Tell the operator through `alert`: the operator's channels, with the problem's key so a page
    resolves when it's over; any other alert (a test's, a caller's own) gets the text."""
    if alert is operator_alert:
        operator_alert(text, key=key, resolved=resolved, severity=severity)
    else:
        alert(text)


def _post_json(url: str, body: dict) -> None:
    """POST JSON to the operator's webhook or PagerDuty (addresses from settings, not from users)."""
    req = Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    urlopen(req, timeout=10).read()  # noqa: S310


def _smtp_password() -> str:
    from .secret_ring import get

    return get("VALXEL_SMTP_PASSWORD")
