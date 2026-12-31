"""What is connected to what in a product's record (ADR 0019, section 5), so that "what does this change
affect?" has an answer (knowledge/answers.py).

Every link comes from something a person approved or a tool read directly; no model infers one. The rows are a
copy: `rebuild` makes a product's again from Git, the catalog and its incidents. What couldn't be read, or isn't
recorded, is kept beside them as a gap, because an impact lookup has to say what it doesn't know.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime
from typing import Protocol

log = logging.getLogger(__name__)

TYPES = ("governs", "verified_by", "motivated_by", "decides", "supersedes", "calls", "publishes", "reads", "writes",
         "implements", "affects", "depends_on")
SOURCES = ("architecture", "contracts", "capabilities", "features", "incidents")


UNKNOWN = "?"  # the owner of a repo that is some product's, but we can't tell whose: shown to nobody


class _Build:
    """One product's items, links and gaps as they are read."""

    def __init__(self, product: str, repo: str, sha: str, repos: _Repos) -> None:
        self.product, self.at, self.repos = product, {"repo": repo, "commit": sha}, repos
        self.owners: dict[tuple[str, str], str] = {}  # what neither a repo's name nor an id tells
        self.items: dict[tuple[str, str], dict] = {}
        self.links: dict[tuple, dict] = {}
        self.gaps: list[str] = []

    def owner(self, kind: str, ident: str) -> str:
        """The other product this belongs to, which has to be in view for anyone to be shown it. '' when it is
        this product's, or nobody's we know."""
        whose = self.owners.get((kind, ident))
        if whose is None:
            whose = self.repos.product(ident) if kind == "repo" else self.repos.named_for(ident)
        return "" if whose == self.product else whose

    def item(self, kind: str, ident: str, title: str = "", label: str = "approved", **source) -> None:
        old = self.items.get((kind, ident))
        if old is None or (title and not old["title"]):
            if kind == "repo" and not self.repos.product(ident):
                source["outside"] = True  # no product's: its record covers nothing here
            self.items[kind, ident] = {"product_id": self.product, "kind": kind, "id": ident, "title": title,
                                       "owner": self.owner(kind, ident), "label": label,
                                       "source": {**self.at, **source}}

    def link(self, kind: str, a: tuple[str, str], b: tuple[str, str], *, label: str = "approved", note: str = "",
             **source) -> None:
        for x in (a, b):
            self.item(*x, label=label, **source)
        self.links.setdefault((kind, *a, *b, label), {
            "product_id": self.product, "type": kind, "from_kind": a[0], "from_id": a[1], "to_kind": b[0],
            "to_id": b[1], "from_product": self.owner(*a), "to_product": self.owner(*b), "label": label, "note": note,
            "source": {**self.at, **source}})


class _Repos:
    """Full names and owners of the repos a design may name, often by their short name."""

    def __init__(self, services, snap) -> None:
        self.own = [r.name for r in snap.product.repos]
        self.owner = {r.name: lane.product_id for lane in snap.lanes().values() for r in lane.repos}
        self.owner |= {r: snap.product.product_id for r in self.own}
        # A repo no lane lists is still its org's product's, when the org has only one.
        orgs: dict[str, list[str]] = {}
        reg = services.settings.registry
        for pid, e in reg.items():
            orgs.setdefault(e.governance.org, []).append(pid)
        self.org = {o: pids[0] if len(pids) == 1 else UNKNOWN for o, pids in orgs.items()}
        self.ids = sorted(reg, key=len, reverse=True)
        self.near = {p for p, e in reg.items() if e.workspace == reg[snap.product.product_id].workspace}

    def full(self, name: str) -> str:
        """'' when no repo, or more than one, has this name."""
        if "/" in name:
            return name
        for among in (self.own, list(self.owner)):
            if found := [r for r in among if r.split("/", 1)[-1] == name]:
                return found[0] if len(found) == 1 else ""
        return ""

    def product(self, repo: str) -> str:
        """Its product; UNKNOWN when its org has several and none we read lists it; '' outside the tool."""
        return self.owner.get(repo) or self.org.get(repo.split("/", 1)[0], "")

    def named_for(self, ident: str) -> str:
        """The product a record's id names: BR-SHOP-..., ADR-SHOP-..., CAP-SHOP-..., SHOP-FEAT-1/AC-1."""
        bare = ident.removeprefix("BR-").removeprefix("ADR-").removeprefix("CAP-")
        return next((p for p in self.ids if bare.startswith(f"{p}-")), "")


def _rules(b: _Build, arch: dict) -> None:
    whole = ("product", b.product)
    for r in arch.get("rules") or []:
        me = ("rule", r["id"])
        b.item(*me, r["statement"], path=r["path"])
        for old in r.get("supersedes") or []:
            b.link("supersedes", me, ("rule", old), path=r["path"])
        if r["status"] != "in_force":
            continue
        over = [("repo", x) for x in r.get("repos") or []] + [("capability", x) for x in r.get("capabilities") or []]
        if r.get("owner") and not r["repos"]:  # the product's, whatever capability it came with
            over.append(whole)
        for x in over or [whole]:
            b.link("governs", me, x, path=r["path"])
        for c in r.get("verified_by") or []:
            b.link("verified_by", me, ("criterion", c), path=r["path"])
        for why in r.get("motivated_by") or []:
            b.link("motivated_by", me, ("decision" if why.startswith("ADR-") else "incident", why), path=r["path"])


def _decisions(b: _Build, arch: dict) -> None:
    for a in arch.get("adrs") or []:
        me = ("decision", a["id"])
        b.item(*me, a["title"], path=a["path"])
        for old in a.get("supersedes") or []:
            b.link("supersedes", me, ("decision", old), path=a["path"])
        if a["status"] == "accepted":
            for x in [("repo", r) for r in a.get("repos") or []] or [("product", b.product)]:
                b.link("decides", me, x, path=a["path"])


def _designs(b: _Build, pack: dict, repos: _Repos, read) -> None:
    """The approved designs, released or in flight. A stopped feature's says nothing about the product."""
    from ..agents.parse import parse_affected_repos, parse_data, parse_endpoints

    caps = pack.get("capabilities") or {}
    by_feature = {c.get("feature"): c for c in [*(caps.get("in_design") or []), *(caps.get("live") or [])]}
    described = set()
    for f in (pack.get("features") or {}).get("features") or []:
        fid = f["feature_id"]
        path = f"features/{fid}/hld.md"
        hld = read(path) if f["status"] != "stopped" else None
        if not hld:
            continue
        kw = {"path": path, "note": "" if f["status"] == "released" else f"in flight: {fid}"}
        b.item("feature", fid, f["title"], path=path)
        affected = parse_affected_repos(hld)
        if cap := by_feature.get(fid):
            b.item("capability", cap["id"], cap["name"], path=path)
            for r in affected:
                b.link("implements", ("repo", r["name"]), ("capability", cap["id"]), **kw)
        described |= _calls(b, fid, parse_endpoints(hld), repos, kw)
        tables = [t["table"] for t in parse_data(hld)["tables"] if t["change"] != "none"]
        _tables(b, fid, tables, [r["name"] for r in affected if r["role"] == "provider"], kw)
        _tests(b, fid, read)
    if quiet := sorted(set(repos.own) - described):
        b.gaps.append(f"no recorded design says what these repos call: {', '.join(quiet)}")


def _calls(b: _Build, fid: str, endpoints: list[dict], repos: _Repos, kw: dict) -> set[str]:
    for e in endpoints:
        for name in e["calls"]:
            if full := repos.full(name):
                b.link("calls", ("repo", e["repo"]), ("repo", full), **kw)
            else:
                b.gaps.append(f"{fid}'s design says {e['repo']} calls {name}, which matches no one repo")
    return {e["repo"] for e in endpoints if e["calls"]}  # a line without calls may only have left them out


def _tables(b: _Build, fid: str, tables: list[str], holders: list[str], kw: dict) -> None:
    if len(holders) == 1:
        for t in tables:
            b.owners["table", f"{holders[0]}.{t}"] = b.repos.product(holders[0])
            b.link("writes", ("repo", holders[0]), ("table", f"{holders[0]}.{t}"), **kw)
    elif tables:
        b.gaps.append(f"{fid}'s design doesn't say which repo writes {', '.join(sorted(tables))}")


def _tests(b: _Build, fid: str, read) -> None:
    """The tests behind the criteria a rule names, from the feature's plan."""
    from ..agents.parse import parse_cases, parse_tasks

    wanted = {i.split("/", 1)[1] for k, i in b.items if k == "criterion" and i.startswith(f"{fid}/")}
    path = f"features/{fid}/plan.md"
    plan = read(path) if wanted else None
    if not plan:
        return
    where = {t["id"]: t.get("repo") or "" for t in parse_tasks(plan)}
    for c in parse_cases(plan):
        if c["req"] in wanted and c["via"] in ("test", "acceptance"):
            home = where.get(c.get("task") or "", "") or "acceptance"
            test = ("test", f"{home}/{c['file']}::{c['test']}")
            b.owners[test] = b.repos.product(home) if "/" in home else ""
            b.link("verified_by", ("criterion", f"{fid}/{c['req']}"), test, path=path)


def _contracts(b: _Build, pack: dict) -> None:
    apis = [a for a in ((pack.get("contracts") or {}).get("apis") or {}).values() if a.get("lane") == b.product]
    for a in apis:
        b.item("repo", a["repo"], f"{a.get('title') or 'API'} {a['version']}" if a.get("version") else "")
    if none := sorted(a["repo"] for a in apis if a.get("missing")):
        b.gaps.append(f"no API contract: {', '.join(none)}")
    b.gaps += [f"the API contract of {a['repo']} couldn't be read" for a in apis if a.get("error")]


def _datasets(b: _Build, repos: _Repos, src, gov, sha: str) -> None:
    from .. import datasets

    for path in src.list(gov.org, gov.repo, "datasets", sha):
        if not path.endswith((".yaml", ".yml")):
            continue
        try:
            c = datasets.load(src.read(gov.org, gov.repo, path, sha) or "")
            owner, readers = datasets.extensions(c).get("owner"), datasets.consumers(c)
        except Exception:  # noqa: BLE001 - one bad file doesn't hide the rest
            c, owner, readers = {}, None, {}
        if not c.get("id"):
            b.gaps.append(f"{path} couldn't be read")
            continue
        me = ("dataset", str(c["id"]))
        b.item(*me, str(c.get("name") or ""), path=path)
        if owner:
            b.link("publishes", ("repo", str(owner)), me, path=path)
        for r in readers:
            # The reader's product is the other end here, so the link needs both in view.
            reader = repos.product(r)
            b.link("reads", ("repo", r), me, path=path)
            if reader and reader not in repos.near:  # nobody in this workspace sees that link
                b.gaps.append(f"{c['id']} is also read from another workspace")


def _incidents(b: _Build, pack: dict, repos: _Repos) -> None:
    for i in (pack.get("incidents") or {}).get("incidents") or []:
        b.item("incident", i["id"], i["title"], "observed", repo="", commit="")
        if i.get("component") and (full := repos.full(i["component"])):
            b.link("affects", ("incident", i["id"]), ("repo", full), label="observed", repo="", commit="")


def _mapped(b: _Build, repos: _Repos, read) -> None:
    """The calls Estate Mapper read from the code, once the owner merged them into catalog.yaml."""
    import yaml

    text = read("catalog.yaml")
    if not text:
        return
    said: dict[tuple[str, str], tuple[list[str], str]] = {}  # every operation a repo calls, whichever part calls it
    try:
        components = yaml.safe_load(text)["components"]
        for c in components:
            me = "/".join(c["id"].split("/")[:2])
            for x in c.get("consumes") or [] if c.get("status") != "removed" else []:
                to = "/".join(str(x.get("provider") or "").split("/")[:2])
                if "/" in to and not to.startswith("external:") and to != me:
                    said.setdefault((me, to), ([], c.get("commit") or ""))[0].append(f"{x['kind']} {x['name']}".strip())
                elif not to:
                    b.gaps.append(f"{c['id']} calls {x['kind']} {x['name']}, which Estate Mapper couldn't place")
    except (yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError):
        b.gaps.append("catalog.yaml couldn't be read in full")
    for (me, to), (ops, commit) in said.items():
        b.link("calls", ("repo", me), ("repo", to), label="implemented", note="; ".join(dict.fromkeys(ops)),
               path="catalog.yaml", read_at=commit)


def map_digest(est: dict) -> str:
    """What the links take from the domain map: other commits to the estate's repo don't change it."""
    said = sorted([d["id"], d["product"], sorted(map(str, d.get("depends_on") or ()))] for d in est["domains"])
    return hashlib.sha256(json.dumps(said).encode()).hexdigest()


def _domain_map(b: _Build, services, workspace: str) -> dict | None:
    """The domain map's links. Returns the revision they were read from (None: the workspace has no estate)."""
    from .. import estate

    if not workspace or estate.estate_of(services.settings, workspace) is None:
        return None
    try:
        est = estate.read_estate(services, workspace)
        read = {"commit": est["sha"], "digest": map_digest(est)}
    except Exception:  # noqa: BLE001 - the rest of the record still stands
        b.gaps.append("the workspace's domain map couldn't be read")
        return {"commit": "", "digest": ""}
    b.owners |= {("domain", d["id"]): d["product"] or UNKNOWN for d in est["domains"]}
    for d in est["domains"]:
        if d["product"] == b.product:
            at = {"repo": est["repo"], "commit": est["sha"], "path": d["path"]}
            b.item("domain", d["id"], d["name"], **at)
            for other in d.get("depends_on") or ():
                b.link("depends_on", ("domain", d["id"]), ("domain", str(other)), **at)
    return read


def build(services, product_id: str) -> dict:
    """A product's items, links and gaps, read now. Raises when its record itself can't be read."""
    snap = services.snapshot(product_id)
    pack = services.knowledge.collect(snap, only=SOURCES)
    if why := pack["errors"].get("architecture"):
        raise RuntimeError(f"{product_id}'s record can't be read: {why}")
    entry, src = services.settings.entry(product_id), services.governance.source
    gov, arch = entry.governance, pack.get("architecture") or {}
    sha = arch["sha"]
    repos = _Repos(services, snap)
    b = _Build(product_id, gov.full_name, sha, repos)

    def read(path: str) -> str | None:
        return src.read(gov.org, gov.repo, path, sha, optional=True)

    b.item("product", product_id, snap.product.name)
    for r in repos.own:
        b.item("repo", r)
    _contracts(b, pack)
    _rules(b, arch)
    _decisions(b, arch)
    _designs(b, pack, repos, read)
    _datasets(b, repos, src, gov, sha)
    _incidents(b, pack, repos)
    _mapped(b, repos, read)
    estate_read = _domain_map(b, services, entry.workspace)
    if lost := sorted({i["id"] for i in b.items.values() if i["owner"] == UNKNOWN and i["kind"] == "repo"}):
        b.gaps.append(f"{len(lost)} of the repos it names can't be tied to a product, so they aren't shown")
    b.gaps += [f"{u['path']} couldn't be read" for u in arch.get("unreadable") or []]
    b.gaps += [f"the {k} couldn't be read" for k in pack["errors"]]
    return {"product_id": product_id, "items": list(b.items.values()), "links": list(b.links.values()),
            "gaps": list(dict.fromkeys(b.gaps)), "commit": sha, "repo": gov.full_name,
            "estate": estate_read, "at": datetime.now(UTC).isoformat(timespec="seconds")}


def rebuild(services, products=None) -> dict[str, str]:
    """Each product's rows again, one at a time. One that can't be read keeps the rows it had."""
    out = {}
    for pid in products or sorted(services.settings.registry):
        try:
            built = build(services, pid)
            services.knowledge_links.replace(built)
            out[pid] = f"{len(built['items'])} items, {len(built['links'])} links, {len(built['gaps'])} gaps"
        except Exception as exc:  # one product never holds up the others
            log.warning("links of %s not rebuilt", pid, exc_info=True)
            out[pid] = f"not rebuilt: {type(exc).__name__}: {exc}"
    return out


# --------------------------------------------------------------------------- the two tables


class RecordLinks(Protocol):
    def replace(self, built: dict) -> None: ...
    def items(self, products) -> list[dict]: ...  # and links: only what those products, and no other, own
    def links(self, products) -> list[dict]: ...


RECORD = "record"  # the item that says what a product's rows were read from, and what couldn't be


def _with_record(built: dict) -> list[dict]:
    about = {k: built[k] for k in ("repo", "commit", "at", "gaps", "estate")}
    return [*built["items"], {"product_id": built["product_id"], "kind": RECORD, "id": built["product_id"],
                              "title": "", "owner": "", "label": "", "source": about}]


class InMemoryRecordLinks:
    def __init__(self) -> None:
        self._rows: dict[str, tuple[list, list]] = {}
        self._lock = threading.Lock()

    def replace(self, built: dict) -> None:
        with self._lock:
            self._rows[built["product_id"]] = (_with_record(built), list(built["links"]))

    def items(self, products) -> list[dict]:
        with self._lock:
            return [dict(r) for p in products for r in self._rows.get(p, ([], []))[0]
                    if r["owner"] in {"", *products}]

    def links(self, products) -> list[dict]:
        mine = {"", *products}
        with self._lock:
            return [dict(r) for p in products for r in self._rows.get(p, ([], []))[1]
                    if r["from_product"] in mine and r["to_product"] in mine]


class PostgresRecordLinks:
    """Row-level security shows a link only when every product it touches is in the workspaces in
    scope, and an item only when its owner is (tenancy.py)."""

    ITEM = ("INSERT INTO valxel_knowledge_items (product_id, kind, id, title, owner, label, source) VALUES "
            "(%(product_id)s, %(kind)s, %(id)s, %(title)s, %(owner)s, %(label)s, %(source)s::jsonb)")
    LINK = ("INSERT INTO valxel_knowledge_links (product_id, type, from_kind, from_id, to_kind, to_id, from_product, "
            "to_product, label, note, source) VALUES (%(product_id)s, %(type)s, %(from_kind)s, %(from_id)s, "
            "%(to_kind)s, %(to_id)s, %(from_product)s, %(to_product)s, %(label)s, %(note)s, %(source)s::jsonb)")
    DDL = (
        """CREATE TABLE IF NOT EXISTS valxel_knowledge_items (
             product_id TEXT NOT NULL, kind TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL,
             owner TEXT NOT NULL DEFAULT '', label TEXT NOT NULL, source JSONB NOT NULL,
             PRIMARY KEY (product_id, kind, id))""",
        """CREATE TABLE IF NOT EXISTS valxel_knowledge_links (
             product_id TEXT NOT NULL, type TEXT NOT NULL, from_kind TEXT NOT NULL, from_id TEXT NOT NULL,
             to_kind TEXT NOT NULL, to_id TEXT NOT NULL, from_product TEXT NOT NULL DEFAULT '',
             to_product TEXT NOT NULL DEFAULT '', label TEXT NOT NULL,
             note TEXT NOT NULL DEFAULT '', source JSONB NOT NULL,
             PRIMARY KEY (product_id, type, from_kind, from_id, to_kind, to_id, label))""",
    )

    def __init__(self, pool) -> None:
        self.pool = pool
        with pool.connection() as conn:
            for stmt in self.DDL:
                conn.execute(stmt)

    def replace(self, built: dict) -> None:
        with self.pool.connection() as conn, conn.transaction():
            # Two rebuilds of one product take turns; a reader sees the old rows or the new, never half.
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"valxel links {built['product_id']}",))
            conn.execute("DELETE FROM valxel_knowledge_items WHERE product_id = %s", (built["product_id"],))
            conn.execute("DELETE FROM valxel_knowledge_links WHERE product_id = %s", (built["product_id"],))
            for insert, rows in ((self.ITEM, _with_record(built)), (self.LINK, built["links"])):
                for r in rows:
                    conn.execute(insert, {**r, "source": json.dumps(r["source"])})

    def items(self, products) -> list[dict]:
        with self.pool.connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM valxel_knowledge_items WHERE product_id = ANY(%s) AND owner = ANY(%s) "
                "ORDER BY product_id, kind, id",
                (list(products), ["", *products])).fetchall()]

    def links(self, products) -> list[dict]:
        with self.pool.connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM valxel_knowledge_links WHERE product_id = ANY(%s) AND from_product = ANY(%s) "
                "AND to_product = ANY(%s) ORDER BY product_id, type, from_id, to_id",
                (list(products), ["", *products], ["", *products])).fetchall()]
