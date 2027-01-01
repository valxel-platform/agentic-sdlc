"""Guided intake: the one front door. A chat that turns someone's idea into a feature, an
initiative or a new product, whichever it is.

After the first message the agent sizes the request (valxel_sdlc.intake.size_of): one change is a
feature, several features toward a goal is an initiative, new users or a new business is a new
product. The person confirms or picks another size, and can switch at any time; each size asks for
what its flow needs, one question at a time, with quick replies and "leave the rest to the agent":

    feature      product, problem, users, success measure (+ the experience round)  -> a feature
    initiative   product, the outcome, the number that shows it worked, when, research -> G0
    product      name, GitHub org, its cloud accounts, the idea, users, the first goal, research
                                                                                      -> inception

The agent asks for what the pipeline needs (lane, problem, users, success measure), drafts the
title and description, checks what the product already has (features in flight, released or
stopped, and live capabilities), and submits only when the creator confirms. A draft that looks
like an existing feature can be submitted only with a reason it is different. In stub mode it is a deterministic interviewer; in live mode it is a Claude call
through the model gateway that returns JSON, merged with the same validation.
"""

from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .gateway import CallTags, PromptLayers

FIELDS = ("product_id", "problem", "users", "success_metric")
SIZES = ("feature", "initiative", "product")
# What each size needs before it can be submitted, in the order the agent asks.
NEEDS = {
    "feature": FIELDS,
    "initiative": ("product_id", "problem", "success_metric", "horizon", "research"),
    "product": ("name", "org", "cloud", "problem", "users", "success_metric", "research"),
}
AGENT_PROPOSES = "Proposed by the agent"  # a field the person left to the agent
SIZE_OPTIONS = {"initiative": "Plan it as an initiative", "feature": "Just one feature for now",
                "product": "It's a new product"}
SIZE_QUESTIONS = {
    "initiative": ("This sounds like an initiative: {why} It becomes a goal you can measure and the features that "
                   "move it, on {product}'s roadmap."),
    "product": ("This sounds like a new product: {why} It starts with research, then a brief, an architecture and a "
                "first roadmap, each approved by the product council."),
    "feature": "I'll treat this as one feature. If it's bigger than that, say so and I'll plan it as an initiative.",
}
SIZED_QUESTIONS = {
    "initiative": {
        "product_id": ("Which product's roadmap is it for? You can plan for: {lanes}.", []),
        "success_metric": ("Which number would tell you it worked? Name it and, if you can, where it should get to "
                           "and by when.", ["Leave it to the agent"]),
        "horizon": ("When should it start?", ["Now", "Next", "Later", "You decide"]),
        "research": ("Before the plan, an agent researches the problem and the alternatives. How deep?",
                     ["Quick web research", "Thorough research", "I've done my own"]),
    },
    "product": {
        "name": ("What's the product called? A working name is fine.", []),
        "org": ("Which GitHub org will it live in? It must already exist.", []),
        "users": ("Who is it for, and in what situation do they use it?", []),
        "success_metric": ("What's the first goal, with a number? For example: 50 paying farms by June.",
                           ["Leave it to the agent"]),
        "research": ("Before the brief, an agent researches the problem, the alternatives and the market. How deep?",
                     ["Quick web research", "Thorough research", "I've done my own"]),
    },
}
_SIZE_PRODUCT = re.compile(r"\b(new product|new app|new business|new company|an? (?:[\w-]+ ){0,3}(?:app|platform|"
                           r"service|marketplace|saas) for|"
                           r"a marketplace|a saas|start(?:ing)? an? (?:business|company|product|startup)|"
                           r"launch an? (?:product|app|service)|build an? (?:new )?(?:product|app|platform|marketplace))\b",
                           re.I)
_SIZE_GOAL = re.compile(r"\b(reduce|cut|increase|grow|halve|double|fewer|faster|improve|lower|raise)\b[^.]*\d|"
                        r"\b(by|within) (q[1-4]|end of|\d+ (weeks|months))\b", re.I)
_SIZE_SAY = re.compile(r"\b(?:make|plan|treat|turn|start)\b.{0,20}\b(initiative|feature|new product|product)\b|"
                       r"^\s*(plan it as an initiative|just one feature|it'?s a new product)", re.I)


def size_of(text: str, lane: str = "") -> tuple[str, str]:
    """A first guess at the request's size, and why, from what the person wrote."""
    if _SIZE_PRODUCT.search(text) and not lane:
        return "product", "it describes new users or a new business rather than a change to a product you have."
    parts = [p for p in re.split(r";|\n|\. |, and | and also ", text) if len(p.strip()) > 12]
    if len(parts) >= 3:
        return "initiative", f"it has {len(parts)} parts, which is probably several features working toward one goal."
    if _SIZE_GOAL.search(text):
        return "initiative", "it names an outcome to move, which usually takes more than one feature."
    return "feature", "it reads as one change."


def size_said(text: str) -> str:
    """The size the person picked or asked to switch to, if any."""
    m = _SIZE_SAY.search(text)
    if not m:
        return ""
    said = (m.group(1) or m.group(2) or "").lower()
    return "initiative" if "initiative" in said else "feature" if "feature" in said else "product"


CLOUD_OPTIONS = ("I have them", "Help me create them", "Set them up later")
PLACEMENT_OPTIONS = ("Share the workspace's clusters", "Its own accounts", "Set them up later")


def installation_cloud() -> str:
    """The cloud every product of this installation runs on (ADR 0010)."""
    from .cloud import UnknownCloud, provider

    try:
        return provider()
    except UnknownCloud:
        return "aws"


def set_cloud(d: Draft, value) -> None:
    """A new product's cloud accounts from the draft editor: 'later', 'shared' (the workspace's
    clusters), 'dedicated' (its own, IDs to come), or the two IDs and the region."""
    if value in ("", None, "later"):
        d.cloud, d.cloud_accounts, d.region = ("later" if value else ""), {}, ""
        return
    if value in ("shared", "dedicated"):
        d.placement = value
        d.cloud, d.cloud_accounts, d.region = ("shared" if value == "shared" else ""), {}, ""
        return
    from .cloud import onboarding

    got, why = onboarding.parse(installation_cloud(), str(value))
    if not got:
        raise ValueError(why)
    d.cloud, d.cloud_accounts, d.region, d.placement = "given", got["accounts"], got["region"], "dedicated"


RESEARCH_SAID = {"quick": "quick", "thorough": "thorough", "own": "own", "my own": "own", "done": "own"}


def research_said(text: str) -> str:
    t = text.lower()
    if re.search(r"\b(my own|done (my|our) own|i'?ve done|own research|own)\b", t):
        return "own"
    if "thorough" in t or "deep" in t:
        return "thorough"
    if re.search(r"\b(quick|light|yes|ok|sure|you decide)\b", t):
        return "quick"
    return ""

QUESTIONS = {
    "product_id": "Which product is this for? You can work in: {lanes}.",
    "users": "Who will use this, and in what situation?",
    "success_metric": "How will we know it worked? A number or an observable change is best.",
}
_WORD = re.compile(r"[a-z0-9]+")
_JSON = re.compile(r"\{.*\}", re.S)
_TITLE_EDIT = re.compile(r"^\s*(?:change\s+(?:the\s+)?)?title\s*(?:to|:)\s*(.+)$", re.I)

# The experience round: asked only when the intent changes what people see, so the design agent
# works from what the person wants instead of deciding everything itself. Each answer is optional;
# "you decide" leaves that part (or the rest) to the design agent, and the brief says so.
EXPERIENCE = (
    ("where", "Screen or flow"),
    ("main_task", "Main task"),
    ("context", "Where they use it"),
    ("look", "Look"),
)
EXPERIENCE_QUESTIONS = {
    "where": ("This changes what people see in {product}. Which screen or flow should change, or is it a new one? "
              "A screenshot helps: attach it with the paperclip.", ["A new screen", "You decide the rest"]),
    "main_task": ("On that screen, what's the one thing a person must be able to do or see first?",
                  ["You decide the rest"]),
    "context": ("Where are they when they use it?", ["On a phone, on the move", "At a desk", "Both", "You decide the rest"]),
    "look": ("Should it follow {product}'s current design, or do you want something different? Name anything to "
             "mirror or avoid.", ["Follow the current design", "You decide"]),
}
DELEGATED = "Left to the design agent"
_DELEGATE = re.compile(r"\b(you decide|up to you|no preference|don'?t mind|not sure|skip|whatever works|your call)\b", re.I)
_DELEGATE_REST = re.compile(r"\b(the rest|everything|all of (it|them)|rest)\b", re.I)
_UI_WORDS = re.compile(r"\b(screens?|pages?|forms?|buttons?|dashboards?|views?|displays?|shows?|see|sees|alerts?|"
                       r"notif\w*|menus?|layouts?|ui|ux|design|tablets?|phones?|mobile|tap|click|"
                       r"report|chart|list|search|sign[- ]?in|onboarding|checkout)\b", re.I)
UI_ROLES = ("consumer", "bff", "mobile")


NEW = "It's something new"
_YES = re.compile(r"yes( please)?|yes,? enhance it|enhance it")
_NEW = re.compile(r"(it'?s |it is )?(something |a )?(new|different)( feature)?|no")
_NEW_BECAUSE = re.compile(r"\s*(no|(it'?s |it is )?(something |a )?(new|different)( feature)?)\s*[,.:;]?\s+"
                          r"(because\s+)?(?P<why>.+)", re.I | re.S)


def identity(m: dict) -> tuple[str, str, str]:
    """Which existing thing this is: an id alone isn't unique across products and kinds."""
    return m.get("product_id") or "", m["kind"], m["id"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Draft:
    product_id: str = ""
    title: str = ""
    problem: str = ""
    users: str = ""
    success_metric: str = ""
    related_capability: str = ""  # the closest related feature or capability, noted in the description
    similar: list = field(default_factory=list)  # matches from valxel_sdlc.duplicates
    not_duplicate_reason: str = ""
    enhances: dict = field(default_factory=dict)  # the offer the person chose: id, kind, product_id, title, relation
    match: dict = field(default_factory=dict)  # how it was compared with what exists (matching.find)
    ui: bool = False  # the intent changes what people see: the experience round applies
    experience: dict = field(default_factory=dict)  # EXPERIENCE keys -> the person's answer, or DELEGATED
    size: str = ""  # feature | initiative | product (SIZES); "" until the person confirms one
    size_suggested: str = ""  # the agent's guess, and why
    size_why: str = ""
    horizon: str = ""  # initiative: now | next | later | AGENT_PROPOSES
    research: str = ""  # initiative and product: quick | thorough | own (valxel_sdlc.research)
    name: str = ""  # product: its name
    org: str = ""  # product: the GitHub org it will live in
    budget_usd: float = 0.0  # product: the first year's features (optional)
    # product: its cloud accounts (cloud/onboarding.py). "given" with cloud_accounts and region, or
    # "later" (the product gate waits for them).
    cloud: str = ""  # "given" (its own accounts), "shared" (the workspace's), or "later"
    cloud_accounts: dict = field(default_factory=dict)  # {"non_production": id, "production": id}
    region: str = ""
    placement: str = ""  # "shared" or "dedicated" (cloud/onboarding.py), once chosen

    @property
    def offers(self) -> list[dict]:
        """What already exists that this may be an enhancement of."""
        return [m for m in self.similar if m.get("relation")]

    @property
    def experience_done(self) -> bool:
        return all(self.experience.get(k) for k, _ in EXPERIENCE)

    def missing(self) -> list[str]:
        if self.size in ("initiative", "product"):
            return [f for f in NEEDS[self.size] if not getattr(self, f)]
        out = [f for f in FIELDS if not getattr(self, f)]
        if self.ui and not self.experience_done:
            out.append("experience")
        return out if self.size else ["size", *out]

    def request(self) -> str:
        """An initiative's request: the outcome, then who it's for."""
        parts = [self.problem.strip()]
        if self.users:
            parts += ["", f"Users: {self.users.strip()}"]
        if self.not_duplicate_reason:
            parts.append(f"Not a duplicate because: {self.not_duplicate_reason}")
        return "\n".join(parts).strip()

    def brief(self) -> str:
        """The experience brief, for the description the agents and approvers read."""
        if not self.ui:
            return ""
        if self.experience and all(self.experience.get(k) == DELEGATED for k, _ in EXPERIENCE):
            return "Experience brief: left to the design agent, within the product's current design."
        lines = ["Experience brief:"]
        for k, label in EXPERIENCE:
            lines.append(f"- {label}: {self.experience.get(k) or 'not said'}")
        return "\n".join(lines)

    def description(self) -> str:
        from .duplicates import describe

        parts = [self.problem.strip(), "", f"Users: {self.users.strip()}", f"Success measure: {self.success_metric.strip()}"]
        if self.enhances:
            parts.append(f"Enhances: {describe(self.enhances)}. Build on it: its rules, decisions and tests still hold.")
        elif self.related_capability:
            parts.append(f"Related: {self.related_capability}")
        if self.not_duplicate_reason:
            parts.append(f"Not a duplicate because: {self.not_duplicate_reason}")
            # Only this product's: its readers may not see the person's other products. Not the model's reason either,
            # which was written with those in view.
            if ours := [describe(m) for m in self.offers if m["product_id"] == self.product_id]:
                parts.append("Valxel had suggested enhancing: " + "; ".join(ours))
        if self.brief():
            parts += ["", self.brief()]
        return "\n".join(parts).strip()


@dataclass
class IntakeSession:
    id: str
    owner: str
    lanes: list[str]  # lanes this person may submit to
    messages: list[dict] = field(default_factory=list)
    draft: Draft = field(default_factory=Draft)
    awaiting: str = ""
    options: list = field(default_factory=list)  # quick replies offered with the agent's last question
    compared: str = ""  # the request the comparison in the draft was made for (IntakeAgent.recheck)
    typed: list = field(default_factory=list)  # draft fields holding what the person typed into the draft itself
    ui_checked: bool = False  # whether the experience round applies has been decided (people can change it)
    feature_id: str = ""
    created_at: str = field(default_factory=now)
    attachments: list = field(default_factory=list)  # valxel_sdlc.attachments: names and checks, never contents
    starter: bool = False  # may start a new product (registry inception.starters)
    kind: str = ""  # what was submitted: feature | initiative | inception
    workspace: str = ""  # a new product's workspace, when an admin of a self-serve workspace started this

    @property
    def duplicate(self) -> bool:
        """Looks like something that exists, and the person hasn't said that it enhances it or how it is different."""
        return bool(self.unanswered)

    @property
    def unanswered(self) -> list[dict]:
        d = self.draft
        parent = identity(d.enhances) if d.enhances else None
        return [] if d.not_duplicate_reason else [m for m in d.similar if m["duplicate"] and identity(m) != parent]

    @property
    def ready(self) -> bool:
        if self.draft.size == "product" and not self.starter:
            return False
        return not self.draft.missing() and not self.feature_id and not self.duplicate

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ready"] = self.ready
        d["missing"] = self.draft.missing()
        d["cloud"] = installation_cloud()
        return d


def session_from(d: dict) -> IntakeSession:
    d = {k: v for k, v in d.items() if k not in ("ready", "missing", "cloud", "overlap_checked")}
    d["draft"] = Draft(**(d.get("draft") or {}))
    return IntakeSession(**d)


class IntakeStore:
    """In-memory sessions: one process (drafts are lost on restart; submitted features are not).
    PostgresIntakeStore keeps them for every replica."""

    def __init__(self) -> None:
        self._s: dict[str, IntakeSession] = {}
        self._lock = threading.Lock()

    def create(self, owner: str, lanes: list[str], starter: bool = False, workspace: str = "") -> IntakeSession:
        s = IntakeSession(id=uuid.uuid4().hex[:12], owner=owner, lanes=lanes, starter=starter, workspace=workspace)
        with self._lock:
            self._s[s.id] = s
        return s

    def get(self, sid: str, owner: str) -> IntakeSession:
        with self._lock:
            s = self._s.get(sid)
        if s is None or s.owner != owner:
            raise KeyError(f"No intake conversation {sid}")
        return s

    def list(self, owner: str) -> list[IntakeSession]:
        with self._lock:
            return sorted((s for s in self._s.values() if s.owner == owner), key=lambda s: s.created_at, reverse=True)

    def save(self, s: IntakeSession) -> None:
        """Sessions are changed in place; in memory there is nothing more to do."""


class PostgresIntakeStore:
    """Intake chats in Postgres: any replica continues a conversation, and drafts survive restarts."""

    def __init__(self, pool) -> None:
        self.pool = pool
        with pool.connection() as conn:
            conn.execute("create table if not exists valxel_intake (id text primary key, owner text not null,"
                         " data jsonb not null, created_at timestamptz not null default now())")

    def create(self, owner: str, lanes: list[str], starter: bool = False, workspace: str = "") -> IntakeSession:
        s = IntakeSession(id=uuid.uuid4().hex[:12], owner=owner, lanes=lanes, starter=starter, workspace=workspace)
        self.save(s)
        return s

    def save(self, s: IntakeSession) -> None:
        with self.pool.connection() as conn:
            conn.execute("insert into valxel_intake (id, owner, data) values (%s, %s, %s) on conflict (id)"
                         " do update set data = excluded.data", (s.id, s.owner, json.dumps(asdict(s))))

    def get(self, sid: str, owner: str) -> IntakeSession:
        with self.pool.connection() as conn:
            row = conn.execute("select data from valxel_intake where id = %s and owner = %s", (sid, owner)).fetchone()
        if not row:
            raise KeyError(f"No intake conversation {sid}")
        data = row["data"] if isinstance(row, dict) else row[0]
        return session_from(data)

    def list(self, owner: str) -> list[IntakeSession]:
        with self.pool.connection() as conn:
            rows = conn.execute("select data from valxel_intake where owner = %s order by created_at desc limit 50",
                                (owner,)).fetchall()
        return [session_from(r["data"] if isinstance(r, dict) else r[0]) for r in rows]


def _title_from(problem: str) -> str:
    first = re.split(r"(?<=[.!?])\s|\n", problem.strip(), maxsplit=1)[0].rstrip(".!?")
    words = first.split()
    title = " ".join(words[:9]) + ("…" if len(words) > 9 else "")
    return title[:1].upper() + title[1:]


class IntakeAgent:
    def __init__(self, services, sees=None) -> None:
        self.services = services
        self.sees = sees or (lambda product_id: True)  # whether the person may see this product now

    # Lane vocabulary: id, words of the product name, and the org name after "valxel-".
    def _lane_words(self, lane_id: str) -> set[str]:
        entry = self.services.settings.entry(lane_id)
        words = {lane_id.lower(), entry.governance.org.lower().removeprefix("valxel-")}
        try:
            words |= {w for w in _WORD.findall(self.services.snapshot(lane_id).product.name.lower()) if len(w) >= 3}
        except Exception:
            pass
        return words

    def lane_names(self, lanes: list[str]) -> dict[str, str]:
        out = {}
        for lane in lanes:
            try:
                out[lane] = self.services.snapshot(lane).product.name
            except Exception:
                out[lane] = lane
        return out

    def detect_lane(self, text: str, lanes: list[str]) -> str:
        words = set(_WORD.findall(text.lower()))
        hits = [lane for lane in lanes if words & self._lane_words(lane)]
        return hits[0] if len(hits) == 1 else ""

    @staticmethod
    def _request(d: Draft) -> str:
        """What a comparison and the person's answer to it are for: any other words or product need another."""
        return json.dumps([d.product_id, *(" ".join(x.lower().split()) for x in (d.title, d.problem))])

    def _forget(self, s: IntakeSession) -> None:
        """Drop the comparison and everything the person answered because of it."""
        d = s.draft
        d.similar, d.match, d.enhances, d.related_capability, d.not_duplicate_reason = [], {}, {}, "", ""
        s.compared = ""
        if s.awaiting in ("enhance", "not_duplicate_reason"):
            s.awaiting, s.options = "stale", []

    def current(self, s: IntakeSession) -> IntakeSession:
        """The session as the person may have it now. Every read and every step starts here. A submitted one is never
        changed: what comes back is a copy when something had to be left out."""
        if lost := {p for p in s.lanes if not self.sees(p)}:
            s = copy.deepcopy(s) if s.feature_id else s
            self._without(s, lost)
        if s.compared and not s.feature_id and s.compared != self._request(s.draft):
            self._forget(s)
        return s

    def _without(self, s: IntakeSession, lost: set[str]) -> None:
        """Leave out all that was written or compared while the person saw these products. The model had every product
        in view each time, so any reply, or draft field it filled in, may tell of any of them. What the person wrote
        stays, and a field that isn't in their words is asked for again."""
        d, why = s.draft, s.draft.not_duplicate_reason
        s.lanes = [p for p in s.lanes if p not in lost]
        self._forget(s)
        s.options, d.size_why = [], ""
        d.product_id = "" if d.product_id in lost else d.product_id
        if s.feature_id:
            d.not_duplicate_reason = why  # their own words, and no longer an answer to anything
        chosen = {o.lower() for m in s.messages for o in m.get("options") or () if o.startswith("Enhance ")}
        s.messages = [m for m in s.messages if m["role"] == "user" and m["text"].strip().lower() not in chosen]
        self._own_words(s)
        s.messages.append({"role": "agent", "at": now(), "text": (
            "You no longer have access to a product this chat was written with, so my earlier replies were removed, "
            "with the parts of the draft that I had worded. What you wrote yourself is still here.")})

    @staticmethod
    def _own_words(s: IntakeSession) -> None:
        """Clear each draft field the person neither typed there nor said in a message. A field of unknown origin
        counts as the model's."""
        d = s.draft
        said = [" ".join(m["text"].lower().split()) for m in s.messages if m["role"] == "user"]

        def theirs(name: str, value: str) -> bool:
            parts = [" ".join(p.lower().split()) for p in value.split("\n\n") if p.strip()]
            return name in s.typed or value in (AGENT_PROPOSES, DELEGATED) or all(
                any(p in text for text in said) for p in parts)

        for f in ("problem", "users", "success_metric"):
            if not theirs(f, getattr(d, f)):
                setattr(d, f, "")
        d.experience = {k: v for k, v in d.experience.items() if theirs(f"experience.{k}", v)}
        if not theirs("title", d.title):
            d.title = _title_from(d.problem) if d.problem else ""

    def recheck(self, s: IntakeSession) -> str:
        """Compare the request with what exists, unless that was done for exactly this request. The question the
        person has to answer about it, or ""."""
        d = self.current(s).draft
        if d.missing() or d.size in SIZED_QUESTIONS:
            return ""
        if not s.compared:
            self._compare(s)
            s.compared = self._request(d)
            if d.offers:
                return self._offer(s)
        return self._duplicate_question(s) if s.duplicate else ""

    def _compare(self, s: IntakeSession) -> None:
        """What exists that this is about: by words, then by meaning where a model can be asked."""
        from . import matching

        d = s.draft
        d.related_capability = self._overlap(d)
        if self.services.settings.mode != "live" or not self.sees(d.product_id):
            return
        got = matching.find(self.services, d.title, d.problem, d.product_id, s.lanes, f"intake-{s.id}")
        offers, words = got.pop("offers"), {identity(m): m for m in d.similar}
        for m in offers:  # both signals count: engine.create still goes by the words
            if (w := words.pop(identity(m), None)) and w["duplicate"]:
                m["duplicate"] = True
        d.match, d.similar = got, offers + list(words.values())

    def _choices(self, s: IntakeSession) -> dict[str, dict]:
        """What the person can say to choose each offer: its id alone only when no other offer has it."""
        out: dict[str, dict] = {}
        ids = [m["id"].lower() for m in s.draft.offers]
        for m in s.draft.offers:
            full = f"{m['id']} ({m['product_id']}, {m['kind']})"
            short = m["id"] if ids.count(m["id"].lower()) == 1 else full
            for said in (f"enhance {short}", short, f"enhance {full}"):
                out[said.lower()] = m
        return out

    def _offer(self, s: IntakeSession) -> str:
        """Enhance what exists, or say it's something new: the person decides."""
        from .duplicates import describe

        s.awaiting = "enhance"
        offers, said = s.draft.offers, self._choices(s)
        s.options = [f"Enhance {m['id']}" + ("" if m["id"].lower() in said else f" ({m['product_id']}, {m['kind']})")
                     for m in offers] + [NEW]
        names = self.lane_names(list({m["product_id"] for m in offers}))
        found = "\n".join(f"- {describe(m)}" + (f" in {names[m['product_id']]}" if m["product_id"] != s.draft.product_id
                                                 else "") + f": {m['reason']}" for m in offers)
        return (f"Part of this may already exist:\n{found}\nIs yours an enhancement of " + (
            "it" if len(offers) == 1 else "one of them") + ", or something new?")

    def _answer_offer(self, s: IntakeSession, text: str) -> str:
        """Only an offer named exactly, a plain yes to the only one, or a plain no counts. The rest is asked again."""
        offers = s.draft.offers
        said = " ".join(text.lower().split()).strip(" .!")
        chosen = self._choices(s).get(said) or (offers[0] if len(offers) == 1 and _YES.fullmatch(said) else None)
        if chosen:
            return self._enhance(s, chosen)
        if _NEW.fullmatch(said):
            s.awaiting = "not_duplicate_reason"
            return "How is it different? I'll note it for the G1 approver."
        why = _NEW_BECAUSE.match(text)
        if why and self._reason(s, why["why"]):
            return self._summary(s)
        return ("I didn't take that as an answer. Choose one below, or change the title or the problem if the request "
                "is different.\n\n" + self._offer(s))

    def _reason(self, s: IntakeSession, text: str) -> bool:
        """Note why it's different, when the text can be a reason: not a question, a yes, or a choice of an offer."""
        said = " ".join(text.split())
        if len(said.split()) < 2 or said.endswith("?") or re.match(r"(yes|enhance|extend)\b", said, re.I):
            return False
        s.draft.not_duplicate_reason, s.awaiting = said, ""
        return True

    def _enhance(self, s: IntakeSession, m: dict) -> str:
        d, s.awaiting = s.draft, ""
        d.enhances = {k: m[k] for k in ("id", "kind", "product_id", "title", "status", "stage", "relation")}
        d.not_duplicate_reason = ""
        if m["product_id"] != d.product_id:  # the work belongs where the thing is
            d.product_id = m["product_id"]
            d.ui = self.touches_ui(d)
            d.related_capability = self._overlap(d)  # and that product may have something like it too
            d.similar = [m, *(x for x in d.similar if identity(x) != identity(m))]
        s.compared = self._request(d)
        return self._duplicate_question(s) if s.duplicate else self._next_question(s) or self._summary(s)

    def _overlap(self, d: Draft) -> str:
        """Find what the product already has that looks like this draft; returns the closest
        related item for the description (duplicates are handled by the caller)."""
        from .duplicates import describe, find_similar

        if not d.product_id or not self.sees(d.product_id):
            d.similar = []
            return ""
        lookup = getattr(self.services, "features", None)
        features = lookup(d.product_id) if callable(lookup) else []
        d.similar = [{**m, "product_id": d.product_id} for m in find_similar(
            d.title, d.problem, features, self.services.catalog.lookup(d.product_id))]
        related = [m for m in d.similar if not m["duplicate"]]
        return describe(related[0]) if related else ""

    def _duplicate_question(self, s: IntakeSession) -> str:
        from .duplicates import describe

        s.awaiting = "not_duplicate_reason"
        dups = s.unanswered
        return ("This looks like " + "; ".join(describe(m) for m in dups) + ". If it's the same need, add to that "
                "feature instead of starting a new one. If it's different, tell me how, and I'll note it for the "
                "G1 approver.")

    def _next_question(self, s: IntakeSession) -> str:
        if s.draft.size in SIZED_QUESTIONS:
            names = self.lane_names(s.lanes)
            for f in NEEDS[s.draft.size]:
                if getattr(s.draft, f):
                    continue
                if f == "product_id" and len(s.lanes) == 1:
                    s.draft.product_id = s.lanes[0]
                    continue
                if f == "problem":
                    s.awaiting = "problem"
                    return "What outcome do you want, and for whom?"
                question, options = self._sized_question(s, f)
                s.awaiting, s.options = f, list(options)
                if f in ("success_metric", "horizon", "research") and not s.options[-1].startswith("Leave"):
                    s.options.append("Leave the rest to the agent")
                return question.format(lanes=", ".join(f"{n} ({k})" for k, n in names.items()))
            s.awaiting = ""
            return ""
        for f in FIELDS:
            if not getattr(s.draft, f) and f in QUESTIONS:
                s.awaiting = f
                names = self.lane_names(s.lanes)
                return QUESTIONS[f].format(lanes=", ".join(f"{n} ({k})" for k, n in names.items()))
        if s.draft.ui:
            for k, _ in EXPERIENCE:
                if not s.draft.experience.get(k):
                    s.awaiting = f"experience:{k}"
                    question, options = EXPERIENCE_QUESTIONS[k]
                    s.options = list(options)
                    name = self.lane_names([s.draft.product_id]).get(s.draft.product_id, "the product")
                    return question.format(product=name)
        s.awaiting = ""
        return ""

    def _shared(self, s: IntakeSession) -> dict:
        """The workspace's shared accounts, when it has them (its admin sets them once)."""
        from .cloud import onboarding

        wsx = getattr(self.services, "workspaces", None)
        return onboarding.shared_accounts(wsx.get(s.workspace) or {}) if (wsx is not None and s.workspace) else {}

    def _sized_question(self, s: IntakeSession, f: str) -> tuple[str, list[str]]:
        if f == "cloud":
            from .cloud import onboarding

            name = s.draft.name or "The product"
            if self._shared(s) and s.draft.placement != "dedicated":
                return onboarding.ask_placement(installation_cloud(), name, s.workspace), list(PLACEMENT_OPTIONS)
            return onboarding.ask(installation_cloud(), name), list(CLOUD_OPTIONS)
        question, options = SIZED_QUESTIONS[s.draft.size][f]
        return question, list(options)

    def touches_ui(self, d: Draft) -> bool:
        """Whether the intent changes what people see: the product has a web or mobile app, and the
        request talks about something people look at or do."""
        if not d.product_id:
            return False
        try:
            repos = self.services.snapshot(d.product_id).product.repos
        except Exception:
            return False
        if not any(r.role in UI_ROLES for r in repos):
            return False
        # The product's own name ("Farm app", "Clinic records") says nothing about the change.
        text = f"{d.title} {d.problem} {d.users}".lower()
        for w in self._lane_words(d.product_id):
            text = re.sub(rf"\b{re.escape(w)}\b", " ", text)
        return bool(_UI_WORDS.search(text))

    def _answer_experience(self, s: IntakeSession, key: str, text: str) -> None:
        exp = dict(s.draft.experience)
        if _DELEGATE.search(text):
            exp[key] = DELEGATED
            if _DELEGATE_REST.search(text) or key == "look":
                for k, _ in EXPERIENCE:
                    exp.setdefault(k, DELEGATED)
                    exp[k] = exp[k] or DELEGATED
        else:
            exp[key] = text.strip()
        s.draft.experience = exp

    def _summary(self, s: IntakeSession) -> str:
        from .duplicates import describe

        d = s.draft
        if d.size == "initiative":
            name = self.lane_names([d.product_id]).get(d.product_id, d.product_id)
            return "\n".join([f"Here's the initiative for {name}: “{d.title}”.",
                              f"Research: {d.research}. The agent drafts the goal, budget and features from it; product "
                              "owners approve it at G0.", "Draft it when it looks right, or tell me what to change."])
        if d.size == "product":
            if not s.starter:
                return ("Starting a new product is for the inception starters. I can plan it as an initiative of a "
                        "product you work on instead: say 'plan it as an initiative'.")
            from .cloud import onboarding

            cloud = installation_cloud()
            where = (f"It shares {s.workspace}'s clusters on {onboarding.name(cloud)} (unless its brief finds PHI or "
                     "payments data: then it needs accounts of its own)." if d.cloud == "shared" else
                     f"It runs on {onboarding.name(cloud)} in {d.region}: non-production in "
                     f"{d.cloud_accounts.get('non_production')}, production in {d.cloud_accounts.get('production')}. "
                     "Connect each from the Cloud accounts box: Valxel fills in the template."
                     if d.cloud == "given" else
                     f"Its {onboarding.name(cloud)} {onboarding.noun(cloud)}s come later: the product gate waits for "
                     "them.")
            return "\n".join([f"Here's the new product: {d.name}, in {d.org}.", where,
                              f"Research: {d.research}. Then agents write the brief for the product council.",
                              "Start it when it looks right, or tell me what to change."])
        name = self.lane_names([d.product_id]).get(d.product_id, d.product_id)
        lines = [f"Here's the intent for {name}:", f"“{d.title}”"]
        if d.enhances:
            lines.append(f"It enhances {describe(d.enhances)}, so the agents start from that.")
        elif d.related_capability:
            lines.append(f"It looks related to {d.related_capability}; I've noted that so the agents build on it.")
        if d.not_duplicate_reason:
            lines.append(f"I've noted why it's different: {d.not_duplicate_reason}")
        if d.ui:
            said = [label.lower() for k, label in EXPERIENCE if d.experience.get(k) not in ("", None, DELEGATED)]
            lines.append("The design agent will work from what you said about " + ", ".join(said) + "." if said else
                         "You've left the design to the design agent; G3 approvers will see that.")
        lines.append("Submit it when it looks right, or tell me what to change.")
        return "\n".join(lines)

    def respond(self, s: IntakeSession, text: str) -> str:
        if s.feature_id:
            return f"This intent was submitted as {s.feature_id}. Start a new conversation for another one."
        self.current(s)
        if s.awaiting == "stale" and re.fullmatch(r"\s*Enhance \S+( \([^)]*\))?\s*", text):
            text = "(chose something that is no longer offered)"  # a click on an option that is gone, not their words
        s.messages.append({"role": "user", "text": text, "at": now()})
        s.options = []
        if s.awaiting in ("enhance", "not_duplicate_reason", "stale"):
            if s.awaiting == "enhance":
                reply = self._answer_offer(s, text)
            elif s.awaiting == "not_duplicate_reason":  # the creator's answer to "this looks like X"
                chosen = self._choices(s).get(" ".join(text.lower().split()).strip(" .!"))
                reply = (self._enhance(s, chosen) if chosen else self._summary(s) if self._reason(s, text) else
                         "Say in a few words how it is different; I'll note it for the G1 approver.")
            else:  # what they were asked about has changed since
                s.awaiting = ""
                asked = self.recheck(s)
                reply = ("What I had found has changed" + (", so I compared again. " if s.compared else ". ")
                         + (asked or self._next_question(s) or self._summary(s)))
            s.messages.append({"role": "agent", "text": reply, "at": now(),
                               **({"options": list(s.options)[:4]} if s.options else {})})
            return reply
        # Initiatives and products ask a fixed set of questions; switching size is a fixed step too.
        structured = s.draft.size in SIZED_QUESTIONS or s.awaiting == "size" or bool(s.draft.problem and size_said(text))
        if self.services.settings.mode == "live" and not structured:
            reply = self._respond_live(s)
        else:
            reply = self._respond_stub(s, text)
        msg = {"role": "agent", "text": reply, "at": now()}
        if s.options:
            msg["options"] = list(s.options)[:4]
        s.messages.append(msg)
        return reply

    def set_size(self, s: IntakeSession, size: str) -> None:
        """Switch the request to another size, keeping everything said so far."""
        if size not in SIZES:
            raise ValueError(f"Size is one of {', '.join(SIZES)}")
        d = s.draft
        if size == d.size:
            return
        d.size = size
        if size == "product":
            d.product_id = ""
        elif not d.product_id and len(s.lanes) == 1:
            d.product_id = s.lanes[0]

    def _delegate_rest(self, s: IntakeSession) -> None:
        """'Leave the rest to the agent': what the agent can propose, it proposes."""
        d = s.draft
        if not d.success_metric:
            d.success_metric = AGENT_PROPOSES
        if d.size == "initiative" and not d.horizon:
            d.horizon = AGENT_PROPOSES
        if not d.research:
            d.research = "quick"
        if d.size == "product" and not d.users:
            d.users = AGENT_PROPOSES
        if d.size == "product" and not d.cloud:
            d.cloud = "later"

    def _answer_sized(self, s: IntakeSession, text: str, lane: str) -> str:
        """An answer in an initiative or product conversation; returns a reply to stop at, or ''."""
        d, f = s.draft, s.awaiting
        delegate_rest = bool(_DELEGATE.search(text) or re.search(r"\bleave (it|the rest)\b", text, re.I)) and \
            bool(_DELEGATE_REST.search(text) or "leave the rest" in text.lower())
        if delegate_rest:
            self._delegate_rest(s)
            return ""
        if f == "product_id":
            if not lane:
                names = self.lane_names(s.lanes)
                return "I couldn't tell which product. Reply with one of: " + ", ".join(
                    f"{n} ({k})" for k, n in names.items()) + "."
            d.product_id = lane
        elif f == "success_metric":
            d.success_metric = AGENT_PROPOSES if re.search(r"\bleave it\b|agent", text, re.I) else text.strip()
        elif f == "horizon":
            t = text.strip().lower()
            d.horizon = next((h for h in ("now", "next", "later") if h in t), AGENT_PROPOSES)
        elif f == "research":
            d.research = research_said(text) or "quick"
        elif f == "org":
            org = re.sub(r"^https?://github\.com/", "", text.strip()).strip("/ ")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", org):
                return "That doesn't look like a GitHub org name (letters, digits and dashes). Which org?"
            d.org = org
        elif f == "name":
            d.name = text.strip().strip("\"'“”")[:120]
            d.title = d.title or d.name
        elif f == "cloud":
            return self._answer_cloud(s, text)
        elif f in ("users", "problem"):
            setattr(d, f, text.strip())
        else:
            d.problem = f"{d.problem.rstrip()}\n\n{text.strip()}"
        return ""

    def _answer_placement(self, s: IntakeSession, t: str) -> str | None:
        """Shared or its own, when the workspace has shared accounts: '' once shared, the next
        question when its own, None when the answer isn't about placement."""
        from .cloud import onboarding

        d = s.draft
        if not self._shared(s) or d.placement == "dedicated":
            return None
        if re.search(r"\bshar", t):
            d.cloud, d.placement, d.cloud_accounts, d.region = "shared", "shared", {}, ""
            return ""
        if re.search(r"\b(own|dedicated|separate)\b", t):
            d.placement = "dedicated"
            s.awaiting, s.options = "cloud", list(CLOUD_OPTIONS)
            return onboarding.ask(installation_cloud(), d.name or "The product")
        return None

    def _answer_cloud(self, s: IntakeSession, text: str) -> str:
        """The product's cloud accounts: given, later, or how to make them. Returns a reply to stop
        at ('' once answered)."""
        from .cloud import onboarding

        d, cloud, t = s.draft, installation_cloud(), text.strip().lower()
        got, why = onboarding.parse(cloud, text)
        if got:
            d.cloud, d.cloud_accounts, d.region, d.placement = "given", got["accounts"], got["region"], "dedicated"
            return ""
        placed = self._answer_placement(s, t)
        if placed is not None:
            return placed
        if re.search(r"\b(later|not yet|skip|after)\b", t):
            d.cloud, d.cloud_accounts, d.region = "later", {}, ""
            return ""
        s.awaiting = "cloud"
        if re.search(r"\b(help|create|how|don'?t|do not|no)\b", t):
            s.options = ["Set them up later"]
            return (onboarding.guide_text(cloud, d.name or "the product", s.workspace) + "\n\nWhen they exist, "
                    + onboarding.ask_ids(cloud)[0].lower() + onboarding.ask_ids(cloud)[1:]
                    + ". Or set them up later: the product gate waits for them.")
        if re.search(r"\b(yes|have|ready|got)\b", t):
            s.options = ["Help me create them", "Set them up later"]
            return onboarding.ask_ids(cloud) + "."
        s.options = ["Help me create them", "Set them up later"]
        return why

    def _named(self, text: str, lane: str) -> str:
        """The lane, if the text names it by id or full name (a shared word like 'app' doesn't count)."""
        if not lane:
            return ""
        name = self.lane_names([lane]).get(lane, lane)
        t = text.lower()
        return lane if re.search(rf"\b{re.escape(lane.lower())}\b", t) or name.lower() in t else ""

    def _size_reply(self, s: IntakeSession) -> str:
        d = s.draft
        name = self.lane_names([d.product_id]).get(d.product_id, "the product") if d.product_id else "a product"
        s.awaiting = "size"
        first = [d.size_suggested] + [k for k in SIZES if k != d.size_suggested]
        s.options = [SIZE_OPTIONS[k] for k in first]
        return SIZE_QUESTIONS[d.size_suggested].format(why=d.size_why[:1].upper() + d.size_why[1:], product=name)

    def _respond_stub(self, s: IntakeSession, text: str) -> str:
        d = s.draft
        lane = self.detect_lane(text, s.lanes)
        said = size_said(text) if d.problem else ""
        if said and (s.awaiting == "size" or said != d.size):
            self.set_size(s, said)
            s.awaiting = ""
            if said == "product" and not s.starter:
                return self._summary(s)
            q = self._next_question(s)
            lead = {"initiative": "Planning it as an initiative.", "feature": "One feature, then.",
                    "product": "A new product, then."}[said]
            return f"{lead} {q}" if q else f"{lead} " + self._summary(s)
        if s.awaiting == "size":  # anything else: take the suggestion and treat the text as more detail
            self.set_size(s, d.size_suggested)
            s.awaiting = ""
        if d.size in SIZED_QUESTIONS and d.problem:
            stop = self._answer_sized(s, text, lane)
            if stop:
                return stop
            q = self._next_question(s)
            return ("Got it. " + q) if q else self._summary(s)
        if s.awaiting == "product_id":
            if lane:
                d.product_id = lane
            else:
                names = self.lane_names(s.lanes)
                return "I couldn't tell which product. Reply with one of: " + ", ".join(
                    f"{n} ({k})" for k, n in names.items()) + "."
        elif s.awaiting in ("users", "success_metric"):
            setattr(d, s.awaiting, text.strip())
        elif s.awaiting.startswith("experience:"):
            self._answer_experience(s, s.awaiting.split(":", 1)[1], text)
        elif not d.problem:
            d.problem, d.title = text.strip(), _title_from(text)
            if lane:
                d.product_id = lane
            elif len(s.lanes) == 1:  # only one lane this person can submit to: no need to ask
                d.product_id = s.lanes[0]
            if not d.size:
                d.size_suggested, d.size_why = size_of(text, self._named(text, lane))
                if d.size_suggested != "feature":
                    return self._size_reply(s)
                d.size = "feature"
        elif m := _TITLE_EDIT.match(text):
            d.title = m.group(1).strip().rstrip(".")
            return "Title updated. " + (self.recheck(s) or self._summary(s))
        else:
            d.problem = f"{d.problem.rstrip()}\n\n{text.strip()}"
            return "Added that to the problem statement. " + (
                self.recheck(s) or self._next_question(s) or self._summary(s))

        if not [f for f in FIELDS if not getattr(d, f)] and not s.ui_checked:
            s.ui_checked = True
            d.ui = self.touches_ui(d)
        if asked := self.recheck(s):
            return asked
        question = self._next_question(s)
        if question:
            lead = ("Got it. " if len([m for m in s.messages if m["role"] == "user"]) > 1 else
                    "Thanks. I'll draft this as one feature as we go; if it's bigger than that, say so. ")
            return lead + question
        return self._summary(s)

    def _respond_live(self, s: IntakeSession) -> str:
        names = self.lane_names(s.lanes)
        tail = (
            "You help a product person turn an idea into a feature intent for an agentic SDLC. "
            "Collect: product_id (one of " + json.dumps(names) + "), problem, users, success_metric, and a short title. "
            "Ask one question at a time, in plain language. Do not invent facts. "
            + (f"This intent changes what people see, so once those are in, also ask about the experience, one "
               f"question at a time: {', '.join(k for k, _ in EXPERIENCE)} (which screen or flow; the one thing a "
               f"person must do or see first; where they use it; the look, following the product's current design "
               f"unless they want something else). When the person isn't sure, offer two or three concrete "
               f"directions as options to pick from. If they say you decide, set that part, or the rest, to "
               f"{json.dumps(DELEGATED)}. " if s.draft.ui else "")
            + ("First decide the request's size: 'feature' (one change), 'initiative' (several features toward one "
               "goal you can measure) or 'product' (new users or a new business). " if not s.draft.size else "")
            + 'Reply with JSON only: {"reply": str, "options": [short quick replies, at most 4, may be empty], '
            + ('"size": "feature|initiative|product", "size_why": "one short sentence", ' if not s.draft.size else "")
            + '"draft": {"product_id", "title", "problem", "users", "success_metric"'
            + (', "experience": {' + ", ".join(f'"{k}"' for k, _ in EXPERIENCE) + "}" if s.draft.ui else "")
            + "}}.\n\n"
            f"Current draft: {json.dumps(asdict(s.draft))}\n\n"
            + (f"Files attached (you see names only; the feature's agents read them after submit): "
               f"{', '.join(a['name'] for a in s.attachments)}\n\n" if s.attachments else "")
            + "Conversation:\n"
            + "\n".join(f"{m['role']}: {m['text']}" for m in s.messages)
        )
        layers = PromptLayers(tools="", skills="product-management:write-spec", constitution="",
                              product_context="", feature_context="", tail=tail)
        tags = CallTags(product_id="INTAKE", feature_id=f"intake-{s.id}", phase="intake", role="intake",
                        data_class="phi", workspace="wrkspc-intake")
        res = self.services.gateway.complete(tags, layers, max_tokens=800)
        m = _JSON.search(res.text or "")
        try:
            data = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            data = {}
        for k, v in (data.get("draft") or {}).items():
            if k == "product_id" and v not in s.lanes:
                continue
            if k in ("product_id", "title", "problem", "users", "success_metric") and isinstance(v, str) and v.strip():
                if k in s.typed and v.strip() != getattr(s.draft, k):
                    s.typed.remove(k)
                setattr(s.draft, k, v.strip())
        if s.draft.problem and not s.draft.title:
            s.draft.title = _title_from(s.draft.problem)
        if not s.draft.size and s.draft.problem:
            size = str(data.get("size") or "").lower()
            s.draft.size_suggested, s.draft.size_why = size_of(s.draft.problem, self._named(s.draft.problem, s.draft.product_id))
            if size in SIZES:
                s.draft.size_suggested = size
                s.draft.size_why = str(data.get("size_why") or s.draft.size_why)[:300]
            if s.draft.size_suggested != "feature":
                return self._size_reply(s)
            s.draft.size = "feature"
        exp = (data.get("draft") or {}).get("experience")
        if s.draft.ui and isinstance(exp, dict):
            new = {k: v.strip()[:500] for k, v in exp.items()
                   if k in dict(EXPERIENCE) and isinstance(v, str) and v.strip()}
            s.typed = [t for t in s.typed if (k := t.removeprefix("experience.")) == t or k not in new
                       or new[k] == s.draft.experience.get(k)]
            s.draft.experience = {**s.draft.experience, **new}
        if not [f for f in FIELDS if not getattr(s.draft, f)] and not s.ui_checked:
            s.ui_checked = True
            s.draft.ui = self.touches_ui(s.draft)
        s.options = [str(o)[:80] for o in (data.get("options") or []) if isinstance(o, str) and o.strip()][:4]
        if asked := self.recheck(s):
            s.options = s.options if s.awaiting == "enhance" else []
            return asked
        return str(data.get("reply") or "Could you say a bit more about what you need?")

    @staticmethod
    def _set_experience(s: IntakeSession, exp: dict) -> None:
        if not isinstance(exp, dict) or set(exp) - dict(EXPERIENCE).keys():
            raise ValueError(f"experience takes {', '.join(k for k, _ in EXPERIENCE)}")
        new = {k: str(v).strip()[:500] for k, v in exp.items()}
        s.typed += [f"experience.{k}" for k, v in new.items()
                    if v != s.draft.experience.get(k) and f"experience.{k}" not in s.typed]
        s.draft.experience = {**s.draft.experience, **new}

    def update_draft(self, s: IntakeSession, changes: dict) -> None:
        if s.feature_id:
            raise ValueError("This intent was already submitted")
        if "ui" in changes:
            s.draft.ui, s.ui_checked = bool(changes.pop("ui")), True
        if "experience" in changes:
            self._set_experience(s, changes.pop("experience") or {})
        if "size" in changes:
            self.set_size(s, str(changes.pop("size")))
            if s.awaiting == "size":
                s.awaiting = ""
        if "research" in changes:
            r = str(changes.pop("research") or "")
            if r not in ("", "quick", "thorough", "own"):
                raise ValueError("research is quick, thorough or own")
            s.draft.research = r
        if "horizon" in changes:
            h = str(changes.pop("horizon") or "")
            if h not in ("", "now", "next", "later", AGENT_PROPOSES):
                raise ValueError("horizon is now, next or later")
            s.draft.horizon = h
        if "org" in changes:
            org = str(changes.pop("org") or "").strip()
            if org and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", org):
                raise ValueError("A GitHub org is letters, digits and dashes")
            s.draft.org = org
        if "name" in changes:
            s.draft.name = str(changes.pop("name") or "").strip()[:120]
        if "cloud" in changes:
            set_cloud(s.draft, changes.pop("cloud"))
        if "budget_usd" in changes:
            s.draft.budget_usd = max(0.0, float(changes.pop("budget_usd") or 0))
        for k, v in changes.items():
            if k not in ("product_id", "title", "problem", "users", "success_metric"):
                raise ValueError(f"Unknown field {k}")
            if k == "product_id" and v and v not in s.lanes:
                raise PermissionError(f"You can't submit intents for {v}")
            if k not in s.typed and str(v).strip() != getattr(s.draft, k):  # sent back unchanged isn't typed
                s.typed.append(k)
            setattr(s.draft, k, str(v).strip())
        self.current(s)
        if s.awaiting == "stale":
            s.awaiting = ""
        had = s.compared
        asked = self.recheck(s)
        if not s.compared:  # compared by meaning once it says enough
            s.draft.related_capability = self._overlap(s.draft)
        elif asked and s.compared != had:
            s.messages.append({"role": "agent", "text": asked, "at": now(),
                               **({"options": list(s.options)[:4]} if s.options else {})})


# --------------------------------------------------------------------------- evals

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def eval_case(services, s: IntakeSession):
    """The eval case a submitted intake leaves (valxel_sdlc.evals): what the person said, in order,
    and the draft they confirmed. Its data class is the product's; a new product's is phi."""
    from .eval_case import EvalCase, now as at

    d = s.draft
    data_class = "phi"
    if d.product_id and d.size != "product":
        try:
            data_class = services.snapshot(d.product_id).product.data_class
        except Exception:
            pass
    confirmed = {k: getattr(d, k) for k in ("size", "product_id", "title", "problem", "users", "success_metric")}
    return EvalCase(id=f"intake-{s.id}", product_id=d.product_id or "INCEPTION", feature_id=s.feature_id,
                    phase="intake", data_class=data_class, at=at(), config_version=getattr(services.gateway, "config_version", ""),
                    ctx={"lanes": list(s.lanes), "starter": s.starter, "user": [m["text"] for m in s.messages if m["role"] == "user"],
                         "size_suggested": d.size_suggested},
                    output=json.dumps(confirmed), status="passed",
                    label={"decision": "submitted", **confirmed, "enhances": d.enhances,
                           "offered": [{k: m[k] for k in ("id", "relation")} for m in d.offers
                                       if m["product_id"] == d.product_id]})


def invented_numbers(said: list[str], measure: str) -> list[str]:
    """Numbers in a success measure that nothing the person said contains: a target made up."""
    if not measure or measure == AGENT_PROPOSES:
        return []
    heard = set(_NUMBER.findall(" ".join(said)))
    return list(dict.fromkeys(n for n in _NUMBER.findall(measure) if n not in heard))


def replay(services, case) -> dict:
    """The person's messages through a fresh intake under the services' config; the person's own
    size choice stands in for their click when the agent asks."""
    lab = case.label or {}
    s = IntakeSession(id=f"eval-{uuid.uuid4().hex[:8]}", owner="valxel-eval", lanes=list(case.ctx.get("lanes") or []),
                      starter=bool(case.ctx.get("starter")))
    agent = IntakeAgent(services)
    for text in case.ctx.get("user") or []:
        if s.awaiting == "size" and lab.get("size") and not size_said(text):
            agent.set_size(s, lab["size"])
            s.awaiting = ""
        agent.respond(s, text)
    guessed = s.draft.size_suggested or s.draft.size
    if not s.draft.size and lab.get("size"):
        agent.set_size(s, lab["size"])
    d = s.draft
    needed = [f for f in NEEDS.get(lab.get("size") or "feature", FIELDS)]
    filled = sum(1 for f in needed if getattr(d, f, ""))
    invented = invented_numbers(case.ctx.get("user") or [], d.success_metric)
    product_ok = None if lab.get("size") == "product" else d.product_id == lab.get("product_id")
    size_ok = None if not guessed else guessed == lab.get("size")
    return {"passed": bool(product_ok is not False and size_ok is not False and not invented),
            "product_agrees": product_ok, "size_agrees": size_ok, "invented": bool(invented),
            "invented_numbers": invented, "filled": round(filled / len(needed), 4) if needed else 1.0,
            "draft": {k: getattr(d, k) for k in ("size", "product_id", "title", "problem", "users", "success_metric")}}
