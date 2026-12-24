"""Links between records, what a change affects, and asking another domain (ADR 0019, section 5)."""

import copy

import pytest
import yaml
from test_estate_mapping import make
from test_knowledge import gov_root  # noqa: F401 - a fixture
from test_tenancy import CLINIC, _pool, needs_db, tenant_dsn  # noqa: F401 - tenant_dsn is a fixture

from valxel_sdlc import tenancy
from valxel_sdlc.knowledge import answers, links

WS = "wrkspc-shared"
FARM, SHOP, ESTATE = "acme-farm/farm-governance", "acme-shop/shop-governance", "acme-estate/estate-governance"
API, WEB = "acme-shop/shop-checkout-api", "acme-shop/shop-terminal-app"
BOTH = ("FARM", "SHOP")
HLD = f"""# HLD
## Affected repos
- {API} (provider)
- {WEB} (consumer)
## Endpoints
- {API}: project; calls nobody-knows
- {WEB}: external; calls shop-checkout-api
## Data
- refunds: new; one row a refund
"""
PLAN = f"""# Plan
## Test cases
- TC-1 (AC-1, happy): a refund over 500 waits -> TASK-1 tests/test_refund.py::test_waits
```json
{{"tasks": [{{"id": "TASK-1", "repo": "{API}"}}]}}
```
"""
RULE = {"id": "BR-SHOP-1", "status": "in_force", "statement": "A refund over 500 needs a second person",
        "applies_to": {"repos": [API]}, "verified_by": ["SHOP-FEAT-1/AC-1"], "motivated_by": ["SHOP-INC-2"]}


@pytest.fixture
def record(tmp_path, gov_root):  # noqa: F811
    """A shop whose record holds one of everything, and a farm whose code calls it."""
    eng, svc = make(tmp_path, gov_root)
    shop, farm = gov_root / SHOP, gov_root / FARM

    def write(root, path, text):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text if isinstance(text, str) else yaml.safe_dump(text))

    write(shop, "rules/BR-SHOP-1.yaml", RULE)
    write(shop, "rules/BR-SHOP-0.yaml", {**RULE, "id": "BR-SHOP-0", "status": "retired", "statement": "Old refunds"})
    write(shop, "architecture/decisions/ADR-SHOP-1.md",
          "---\nid: ADR-SHOP-1\ntitle: Refunds are asynchronous\nstatus: accepted\n---\n## Decision\nQueue them.\n")
    write(shop, "architecture/overview.md", "# Shop\n\n## Refund approval\nHow a refund is approved.\n")
    write(shop, "features/SHOP-FEAT-1/hld.md", HLD)
    write(shop, "features/SHOP-FEAT-1/plan.md", PLAN)
    write(shop, "features/SHOP-FEAT-2/hld.md", HLD.replace("refunds", "abandoned"))
    write(shop, "datasets/shop.refunds.yaml", {"id": "shop.refunds", "name": "Refunds", "customProperties": [
        {"property": "owner", "value": API},
        {"property": "consumers", "value": {"acme-farm/farm-web": ["id"], "acme-clinic/cln-web": ["id"]}}]})
    write(farm, "catalog.yaml", {"domain": "farm", "components": [
        {"id": "acme-farm/farm-api/app", "commit": "c0de", "rules": [{"text": "A crop loan is capped at 200"}],
         "consumes": [{"kind": "http", "name": "POST /refunds", "provider": f"{API}/app"},
                      {"kind": "http", "name": "GET /x", "provider": None}]}]})
    write(gov_root / ESTATE, "domains/farm.yaml", {"id": "farm", "name": "Farm", "product": "FARM",
                                                 "depends_on": {"shop": ["refunds"]}})
    svc.catalog.register({"id": "CAP-SHOP-REFUNDS", "product_id": "SHOP", "name": "Refunds", "status": "live",
                          "feature": "SHOP-FEAT-1"})
    svc.features = lambda pid: [] if pid != "SHOP" else [
        {"feature_id": "SHOP-FEAT-1", "title": "Refunds", "status": "released"},
        {"feature_id": "SHOP-FEAT-2", "title": "Abandoned", "status": "stopped"}]
    svc.incidents = lambda pid: [] if pid != "SHOP" else [
        {"id": "SHOP-INC-2", "title": "Refunded twice", "severity": "sev2", "status": "closed",
         "component": "shop-checkout-api"}]
    done = links.rebuild(svc)
    assert all("not rebuilt" not in said for said in done.values()), done
    return eng, svc


def ends(rows):
    return {(r["kind"], r["id"]) for r in rows}


def look(svc, target, visible=BOTH, **kw):
    return answers.impact(svc, target, visible=visible, workspace=WS, **kw)


def test_every_kind_of_link_comes_from_the_record_and_names_it(record):
    _, svc = record
    rows = svc.knowledge_links.links(list(svc.settings.registry))
    assert {r["type"] for r in rows} == set(links.TYPES) - {"supersedes"}
    assert all(r["source"]["path"] and r["source"]["commit"] for r in rows if r["type"] != "affects")
    by = {(r["type"], r["from_id"]): r for r in rows}
    assert by["calls", "acme-farm/farm-api"]["label"] == "implemented"
    assert by["calls", "acme-farm/farm-api"]["to_product"] == "SHOP"
    assert by["affects", "SHOP-INC-2"]["label"] == "observed"
    assert by["decides", "ADR-SHOP-1"]["to_id"] == "SHOP"  # naming no repo, it is the whole product's
    assert by["verified_by", "SHOP-FEAT-1/AC-1"]["to_id"] == f"{API}/tests/test_refund.py::test_waits"
    # A rule that no longer holds, and a feature that was stopped, connect nothing.
    assert "BR-SHOP-0" not in {r["from_id"] for r in rows} and "abandoned" not in str(rows)


def test_superseding_is_a_link_too(record, gov_root):  # noqa: F811
    _, svc = record
    (gov_root / SHOP / "rules/BR-SHOP-2.yaml").write_text(
        yaml.safe_dump({**RULE, "id": "BR-SHOP-2", "supersedes": ["BR-SHOP-1"]}))
    found = [r for r in links.build(svc, "SHOP")["links"] if r["type"] == "supersedes"]
    assert [(r["from_id"], r["to_id"]) for r in found] == [("BR-SHOP-2", "BR-SHOP-1")]


def test_what_a_change_to_a_repo_affects(record):
    _, svc = record
    r = look(svc, "shop-checkout-api")
    assert ends(r["direct"]) == {("repo", WEB), ("repo", "acme-farm/farm-api"), ("dataset", "shop.refunds"),
                                 ("table", f"{API}.refunds"), ("capability", "CAP-SHOP-REFUNDS")}
    assert ends(r["indirect"]) == {("repo", "acme-farm/farm-web")}  # it reads the dataset
    assert ends(r["domains"]) == {("domain", "farm")}
    assert ends(r["holds"]) == {("rule", "BR-SHOP-1"), ("decision", "ADR-SHOP-1"), ("incident", "SHOP-INC-2")}
    farm = next(x for x in r["direct"] if x["id"] == "acme-farm/farm-api")["because"][0]
    assert farm["note"] == "http POST /refunds" and farm["source"]["read_at"] == "c0de"


def test_what_a_change_to_a_rule_or_a_capability_affects(record):
    _, svc = record
    r = look(svc, "br-shop-1")
    assert ends(r["direct"]) == {("repo", API), ("criterion", "SHOP-FEAT-1/AC-1")}
    assert ("repo", "acme-farm/farm-api") in ends(r["indirect"])
    assert ends(look(svc, "CAP-SHOP-REFUNDS")["direct"]) == {("repo", API), ("repo", WEB)}


def test_it_says_what_it_does_not_know(record, gov_root):  # noqa: F811
    _, svc = record
    said = "\n".join(look(svc, API)["unknown"])
    for part in ("calls nobody-knows, which matches no one repo", "FARM: no recorded design says what",
                 "acme-farm/farm-api/app calls http GET /x, which Estate Mapper couldn't place",
                 "SHOP: no API contract: acme-shop/shop-checkout-api",
                 "shop.refunds is also read from another workspace",
                 "Estate Mapper wasn't asked"):
        assert part in said, part
    assert "acme-clinic" not in said and "changed since" not in said
    (gov_root / SHOP / "context.md").write_text("changed")
    assert "SHOP: its record has changed since it was read" in "\n".join(look(svc, API)["unknown"])
    # Nothing found is never the same as nothing affected.
    assert "SHOP: no recorded design says" not in said  # both its repos' calls are written down
    lonely = look(svc, f"{API}.refunds")
    assert not lonely["direct"] and lonely["summary"].startswith("Nothing recorded depends on it. That doesn't mean")


def test_a_design_that_lists_no_calls_for_a_repo_is_not_taken_as_none(record, gov_root):  # noqa: F811
    _, svc = record
    silent = HLD.replace("external; calls shop-checkout-api", "external")
    (gov_root / SHOP / "features/SHOP-FEAT-1/hld.md").write_text(silent)
    assert f"no recorded design says what these repos call: {WEB}" in links.build(svc, "SHOP")["gaps"]


def test_a_product_the_person_cannot_see_is_counted_and_not_shown(record):
    _, svc = record
    r = look(svc, API, visible=("SHOP", "CLN"))
    assert "acme-farm" not in str({k: r[k] for k in ("direct", "indirect", "domains", "holds")})
    assert "1 more product in this workspace you can't see" in r["unknown"][0]
    with pytest.raises(KeyError):  # nor does asking for it by name say it exists
        look(svc, "farm-api", visible=("SHOP",))
    with pytest.raises(KeyError):
        look(svc, API, visible=("CLN",))
    assert svc.knowledge_links.links(["SHOP"]) and not any(
        x["to_product"] == "FARM" for x in svc.knowledge_links.links(["SHOP"]))


def test_a_name_two_things_share_is_not_guessed(record):
    _, svc = record
    built = links.build(svc, "FARM")
    twin = copy.deepcopy(next(i for i in built["items"] if i["kind"] == "repo"))
    built["items"].append({**twin, "id": "acme-farm/shop-checkout-api"})
    svc.knowledge_links.replace(built)
    with pytest.raises(ValueError, match="use the full name"):
        look(svc, "shop-checkout-api")


def test_estate_mapper_adds_the_callers_it_sees_only_when_asked(record, gov_root):  # noqa: F811
    _, svc = record
    (gov_root / ESTATE / "domains/shop.yaml").write_text(yaml.safe_dump(
        {"id": "shop", "name": "Shop", "product": "SHOP", "components": [f"{API}/app"]}))
    (gov_root / ESTATE / "domains/farm.yaml").write_text(yaml.safe_dump(
        {"id": "farm", "name": "Farm", "product": "FARM", "components": ["acme-farm/farm-jobs/app"]}))
    calls = []

    class Mapper:
        def consumers(self, workspace, component):
            calls.append((workspace, component))
            seen = [{"path": "a.py", "line": 3, "quote": "x"}]
            return {"consumers": [{"consumer": c, "detail": "POST /refunds", "evidence": e} for c, e in (
                ("acme-farm/farm-jobs/app", seen), ("acme-other/unowned/app", []))]}

    svc.estate_mapper = Mapper()
    assert not calls and "farm-jobs" not in str(look(svc, API)["direct"]) and not calls
    r = look(svc, API, mapped=True)
    row = next(x for x in r["direct"] if x["id"] == "acme-farm/farm-jobs")["because"][0]
    assert calls == [(WS, f"{API}/app")] and row["label"] == "implemented" and row["source"]["path"] == "a.py:3"
    assert "acme-other" not in str(r) and any("1 caller Estate Mapper found" in u for u in r["unknown"])
    assert "farm-jobs" not in str(look(svc, API, visible=("SHOP",), mapped=True))

    def down(*a):
        raise OSError("secret-host refused")

    svc.estate_mapper.consumers = down
    r = look(svc, API, mapped=True)
    assert "Estate Mapper couldn't be asked what the code calls today" in r["unknown"] and "secret-host" not in str(r)


def test_one_bad_file_is_a_gap_and_one_bad_product_keeps_its_rows(record, gov_root):  # noqa: F811
    _, svc = record
    shop = gov_root / SHOP
    (shop / "rules/BR-SHOP-9.yaml").write_text("id: [")
    (shop / "datasets/bad.yaml").write_text("a: [")
    (gov_root / FARM / "catalog.yaml").write_text("domain: farm\ncomponents:\n- 7\n")
    done = links.rebuild(svc)
    assert "not rebuilt" not in str(done)
    said = "\n".join(look(svc, API)["unknown"])
    for part in ("SHOP: rules/BR-SHOP-9.yaml couldn't be read", "SHOP: datasets/bad.yaml couldn't be read",
                 "FARM: catalog.yaml couldn't be read in full"):
        assert part in said, part
    before = svc.knowledge_links.links(["SHOP"])
    (shop / "product.yaml").write_text("not: a product")
    svc.governance.source.resolve("acme-shop", "shop-governance", "main")
    assert links.rebuild(svc, ["SHOP"])["SHOP"].startswith("not rebuilt")
    assert svc.knowledge_links.links(["SHOP"]) == before


# --------------------------------------------------------------------------- asking another domain


def test_a_domain_answers_from_its_own_record_with_labels_and_evidence(record):
    _, svc = record
    r = answers.ask(svc, "SHOP", "when does a refund need approval", visible=BOTH)
    rule = next(a for a in r["answers"] if a["id"] == "BR-SHOP-1")
    assert rule["label"] == "approved" and rule["where"] == f"{SHOP}/rules/BR-SHOP-1.yaml" and rule["commit"]
    assert {"CAP-SHOP-REFUNDS": "implemented", "ADR-SHOP-1": "approved"}.items() <= {
        a["id"]: a["label"] for a in r["answers"]}.items()
    # Incidents, features and the overview aren't shared, and a retired rule isn't an answer.
    assert {a["kind"] for a in r["answers"]} <= set(answers.SHARED)
    assert "SHOP-INC-2" not in {a["id"] for a in r["answers"]} and "Old refunds" not in str(r["answers"])
    [loan] = answers.ask(svc, "FARM", "crop loan cap", visible=BOTH)["answers"]
    assert loan["label"] == "observed" and "acme-farm/farm-api/app" in loan["where"] and loan["commit"] == "c0de"
    assert answers.ask(svc, "FARM", "zebra", visible=BOTH)["answers"] == []


def test_a_domain_never_passes_on_what_it_knows_of_another(record, gov_root):  # noqa: F811
    _, svc = record
    decisions = gov_root / "acme-pay/pay-governance/architecture/decisions"
    decisions.mkdir(parents=True)
    (decisions / "ADR-PAY-1.md").write_text("---\nid: ADR-PAY-1\ntitle: Refunds settle weekly\nstatus: accepted\n---\n")
    svc.github.files[("acme-pay/pay-api", "main", "api/openapi.yaml")] = (
        "openapi: 3.0.0\ninfo: {title: Settlement, version: 1.0.0}\npaths:\n  /refunds/settle: {post: {}}\n")
    pay = next(r.name for r in svc.snapshot("PAY").product.repos if r.role == "provider")
    svc.github.files[(pay, "main", "api/openapi.yaml")] = svc.github.files.pop(
        ("acme-pay/pay-api", "main", "api/openapi.yaml"))
    assert "PAY" in svc.snapshot("SHOP").dependencies  # so its own agents do read PAY's decisions
    pack = str(svc.knowledge.collect(svc.snapshot("SHOP")))
    assert "ADR-PAY-1" in pack and "/refunds/settle" in pack
    r = answers.ask(svc, "SHOP", "refunds settle weekly ADR-PAY-1", visible=BOTH)
    assert "PAY" not in str(r["answers"]) and "settle" not in str(r["answers"])


def test_only_someone_who_sees_the_domain_may_ask(record):
    _, svc = record
    with pytest.raises(PermissionError):
        answers.ask(svc, "SHOP", "refund", visible=("FARM",))


def test_the_api_answers_within_the_persons_products(record):
    from fastapi.testclient import TestClient

    from valxel_sdlc.api.app import create_app
    from valxel_sdlc.web.auth import AuthConfig

    eng, _ = record
    with TestClient(create_app(eng, auth=AuthConfig(mode="dev", secret="x" * 40), web_dist=None)) as c:
        assert c.get("/api/products/SHOP/impact?of=x").status_code == 401
        c.post("/api/auth/dev-login", json={"login": "sam", "teams": [], "orgs": ["acme-shop"]})
        r = c.get("/api/products/SHOP/impact", params={"of": API})
        assert r.status_code == 200 and "acme-farm" not in str(r.json()["direct"])
        assert "1 more product" in r.json()["unknown"][0]
        assert c.get("/api/products/SHOP/answers?q=refund").json()["answers"]
        assert c.get("/api/products/SHOP/impact?of=nothing-here").status_code == 404
        for path in ("impact?of=farm-api", "answers?q=loan"):
            assert c.get(f"/api/products/FARM/{path}").status_code == 403
            assert c.get(f"/api/products/NOPE/{path}").status_code == 404
        c.post("/api/auth/dev-login", json={"login": "ana", "teams": [], "orgs": ["acme-shop", "acme-farm"]})
        assert "acme-farm/farm-api" in str(c.get("/api/products/SHOP/impact", params={"of": API}).json()["direct"])


def test_the_command_and_the_daily_job_rebuild(record, capsys):
    from argparse import Namespace

    from valxel_sdlc.cli import _rebuild_links

    eng, _ = record
    assert _rebuild_links(Namespace(product="SHOP"), engine=eng) == 0 and "links" in capsys.readouterr().out
    assert _rebuild_links(Namespace(product="NOPE"), engine=eng) == 2
    assert set(eng.rebuild_links()) == set(eng.services.settings.registry)


@needs_db
def test_a_link_shows_only_to_a_scope_that_holds_both_products(tenant_dsn, settings):  # noqa: F811
    import psycopg

    from valxel_sdlc.engine import PostgresIndex

    def built(pid, to):
        row = {"product_id": pid, "label": "approved", "source": {"repo": "g", "commit": "c"}}
        return {"product_id": pid, "repo": "g", "commit": "c", "at": "now", "gaps": [],
                "items": [{**row, "kind": "repo", "id": "a/b", "title": ""}],
                "links": [{**row, "type": "calls", "from_kind": "repo", "from_id": "a/b", "to_kind": "repo",
                           "to_id": f"x/{t or 'own'}", "to_product": t, "note": ""} for t in ("", to)]}

    with _pool(tenant_dsn) as pool:
        with tenancy.bound(tenancy.PLATFORM):
            PostgresIndex(pool)
            store = links.PostgresRecordLinks(pool)
            state = tenancy.apply(pool, settings.registry, enforce=True)
            assert state["valxel_knowledge_items"] == state["valxel_knowledge_links"] == "on"
            store.replace(built("CLN", "DNT"))
            store.replace(built("CLN", "DNT"))  # again: replaced, not doubled
            store.replace(built("SHOP", "FARM"))
            assert len(store.links(["CLN", "DNT"])) == 2 and len(store.items(["CLN"])) == 2
        with tenancy.bound(CLINIC):  # whatever the query asks for
            assert [x["to_id"] for x in store.links(["CLN", "DNT", "SHOP"])] == ["x/own"]
            assert {i["product_id"] for i in store.items(["CLN", "DNT", "SHOP"])} == {"CLN"}
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                store.replace(built("SHOP", "FARM"))
        with tenancy.bound(WS):  # both ends are in this workspace
            assert len(store.links(["SHOP", "FARM"])) == 2 and len(store.links(["SHOP"])) == 1


