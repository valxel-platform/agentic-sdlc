"""A workspace's estate (valxel_sdlc.estate, ADR 0016): one domain needs nothing; a second needs the
estate first; the domain map is the source and the daily check reports where the registry disagrees."""

from __future__ import annotations

import dataclasses
import json
import shutil

import pytest

from valxel_sdlc import estate
from valxel_sdlc.config import RegistryEntry, RepoPointer, WorkspaceEntry, load_settings
from valxel_sdlc.integrations.github import StubGitHub
from valxel_sdlc.services import build_services


def _with(settings, *, registry=None, workspaces=None):
    return dataclasses.replace(settings, registry=registry if registry is not None else settings.registry,
                               workspaces=workspaces if workspaces is not None else settings.workspaces)


def _entry(pid, org, ws, domain=""):
    return RegistryEntry(product_id=pid, governance=RepoPointer(org=org, repo=f"{pid.lower()}-governance"),
                         data_class="general", workspace=ws, domain=domain)


def _registry_text(services) -> str:
    return (services.settings.config_dir / "registry.yaml").read_text()


def test_the_registry_names_a_workspace_estate_and_each_products_domain(settings):
    assert estate.estate_of(settings, "wrkspc-shared").full_name == "acme-estate/estate-governance"
    assert settings.registry["SHOP"].domain == "shop" and settings.registry["FARM"].domain == "farm"
    assert estate.estate_of(settings, "wrkspc-clinic") is None  # one domain: no estate, no entry
    assert settings.registry["CLN"].domain == ""


def test_the_example_estates_agree_with_the_registry(services):
    assert estate.check(services) == []
    est = estate.read_estate(services, "wrkspc-shared")
    assert est["architects"] == ["acme-estate/architects"]
    assert [d["id"] for d in est["domains"]] == ["farm", "shop"]
    assert est["domains"][1] | {"path": ""} == {
        "id": "shop", "name": "Shop", "org": "acme-shop", "owners": ["acme-shop/product-owners"], "product": "SHOP",
        "level": "L0", "purpose": "The storefront, carts and checkout.", "path": ""}


def test_a_second_domain_needs_the_estate_first(settings):
    assert estate.needs_estate(settings, "wrkspc-clinic")  # CLN is there already
    assert not estate.needs_estate(settings, "wrkspc-shared")  # it has an estate
    assert not estate.needs_estate(settings, "wrkspc-new")  # nothing there yet: a first domain
    with pytest.raises(estate.EstateError, match="name the GitHub org to create it in"):
        estate.require_for_new_domain(settings, "wrkspc-clinic")
    estate.require_for_new_domain(settings, "wrkspc-clinic", "acme-estate")  # setup creates it
    estate.require_for_new_domain(settings, "wrkspc-new")


def test_the_check_reports_every_disagreement(services):
    s = services.settings
    reg = dict(s.registry)
    reg["SHOP"] = dataclasses.replace(reg["SHOP"], domain="")  # no domain field
    reg["FARM"] = dataclasses.replace(reg["FARM"], domain="orchard")  # names one the map lacks
    reg["TWO"] = _entry("TWO", "acme-two", "wrkspc-clinic")  # a second domain beside CLN, no estate
    services.settings = _with(s, registry=reg)
    kinds = {(f["workspace"], f["kind"]) for f in estate.check(services)}
    assert kinds == {("wrkspc-shared", "no_domain"), ("wrkspc-shared", "not_in_map"), ("wrkspc-clinic", "needs_estate")}
    reg.pop("FARM")  # the map's farm entry names a product the registry no longer has there
    services.settings = _with(s, registry=reg)
    assert ("wrkspc-shared", "not_registered") in {(f["workspace"], f["kind"]) for f in estate.check(services)}


def test_the_check_reports_an_org_that_differs_and_an_unreadable_estate(services):
    s = services.settings
    reg = dict(s.registry)
    reg["SHOP"] = dataclasses.replace(reg["SHOP"], governance=RepoPointer(org="acme-moved", repo="shop-governance"))
    ws = {**s.workspaces, "wrkspc-clinic": WorkspaceEntry("wrkspc-clinic", RepoPointer(org="nowhere", repo="estate"))}
    services.settings = _with(s, registry=reg, workspaces=ws)
    found = {(f["workspace"], f["kind"]) for f in estate.check(services)}
    assert ("wrkspc-shared", "org_differs") in found and ("wrkspc-clinic", "unreadable") in found


def test_add_workspace_adds_the_estate_entry_and_each_products_domain():
    text = ("governance:\n  source: local\n\nproducts:\n"
            "  CLN: { kind: product, org: acme-clinic, repo: cln-governance, data_class: phi, workspace: w }\n"
            "  DNT: { kind: product, org: acme-dental, repo: dnt-governance, data_class: phi, workspace: v }\n")
    out = estate.add_workspace(text, "w", "acme-estate", products=["CLN"])
    assert "workspaces:\n  w: { estate: { org: acme-estate, repo: estate-governance, ref: main } }" in out
    assert "workspace: w, domain: cln }" in out and "workspace: v }" in out  # only that workspace's products
    assert estate.add_workspace(out, "w", "acme-estate", products=["CLN"]) == out  # again: unchanged
    import yaml

    raw = yaml.safe_load(out)
    assert raw["workspaces"]["w"]["estate"]["org"] == "acme-estate" and raw["products"]["CLN"]["domain"] == "cln"


def test_creating_an_estate_opens_the_repo_and_both_pull_requests(services):
    gh = services.github = StubGitHub()
    gh.files[("acme/config", "main", "config/registry.yaml")] = _registry_text(services)
    res = estate.create(services, "wrkspc-clinic", "acme-estate", name="Clinic estate",
                        architects=["acme-estate/architects"], by="ops", config_repo="acme/config")
    assert res["ok"], res
    assert gh.repos["acme-estate/estate-governance"]["created"]["private"] is True
    prs = sorted(p["repo"] for p in gh.prs.values())
    assert prs == ["acme-estate/estate-governance", "acme/config"]
    files = {p: c for (r, b, p), c in gh.files.items() if r == "acme-estate/estate-governance"}
    assert estate.parse_estate(files["estate.yaml"])["architects"] == ["acme-estate/architects"]
    assert estate.parse_domain(files["domains/cln.yaml"])["product"] == "CLN"
    reg = next(c for (r, b, p), c in gh.files.items() if r == "acme/config" and b != "main")
    assert "wrkspc-clinic: { estate: { org: acme-estate" in reg and "workspace: wrkspc-clinic, domain: cln }" in reg


def test_an_estate_isnt_created_twice_or_for_an_empty_workspace(services):
    with pytest.raises(estate.EstateError, match="has an estate already"):
        estate.create(services, "wrkspc-shared", "x", name="", architects=["a"], by="ops")
    with pytest.raises(estate.EstateError, match="No products"):
        estate.create(services, "wrkspc-nobody", "x", name="", architects=["a"], by="ops")
    with pytest.raises(estate.EstateError, match="architects"):
        estate.create(services, "wrkspc-clinic", "x", name="", architects=[], by="ops")


def test_without_a_config_repo_the_registry_change_is_shown_not_opened(services):
    services.github = StubGitHub()
    res = estate.create(services, "wrkspc-clinic", "acme-estate", name="Clinic", architects=["a/b"], by="ops")
    reg = next(s for s in res["steps"] if s["step"] == "registry_pr")
    assert reg["skipped"] and "wrkspc-clinic: { estate:" in reg["text"]


def test_inception_refuses_a_workspaces_second_domain_without_an_estate(engine):
    from valxel_sdlc.inception import Vision

    v = Vision(name="Pharmacy", org="acme-pharmacy", vision="Prescriptions", workspace="wrkspc-clinic")
    with pytest.raises(estate.EstateError, match="estate"):
        engine.create_inception(v, created_by="founder")
    fresh = Vision(name="Bakery", org="acme-bakery", vision="Bread", workspace="wrkspc-bakery")
    assert engine.create_inception(fresh, created_by="founder", background=True).startswith("INCEPTION-PRD-")


def test_inception_in_an_estate_adds_the_domain_map_entry_and_names_it_in_the_registry(services):
    from valxel_sdlc.inception import Vision, setup

    brief = "\n".join(["# Garden", "", "## Product", "", "- Id: GDN", "- Org: acme-garden", "- Repo prefix: gdn-",
                       "", "## Data class", "", "- general: no personal data"])
    i = setup.ids(brief)
    assert i["product_id"] == "GDN", "the brief format changed: update this test's brief"
    line = setup.registry_line(brief, "wrkspc-shared", "gdn")
    assert line.endswith("workspace: wrkspc-shared, domain: gdn }")
    assert setup.registry_line(brief, "wrkspc-new").endswith("workspace: wrkspc-new }")
    gh = services.github = StubGitHub()
    gh.files[("acme/config", "main", "config/registry.yaml")] = _registry_text(services)
    res = setup.run(services, Vision(name="Garden", org="acme-garden", vision="Plants", workspace="wrkspc-shared"),
                    brief=brief, architecture="", roadmap="", approved_by="council", thread_id="INCEPTION-PRD-9",
                    config_repo="acme/config")
    steps = {s["step"]: s for s in res["steps"]}
    assert steps["domain_map_pr"]["ok"] and steps["domain_map_pr"]["domain"] == "gdn"
    assert gh.files[("acme-estate/estate-governance", "valxel/domain-gdn", "domains/gdn.yaml")].startswith("id: gdn")
    assert steps["registry_pr"]["line"].endswith("domain: gdn }")


def test_the_daily_check_tells_the_operators_and_says_when_its_over(engine):
    said = []
    engine.jobs.alert = said.append
    assert engine.check_estates() == [] and said == []
    s = engine.services.settings
    reg = {**s.registry, "SHOP": dataclasses.replace(s.registry["SHOP"], domain="")}
    engine.services.settings = _with(s, registry=reg)
    assert [f["kind"] for f in engine.check_estates()] == ["no_domain"]
    assert "SHOP's registry line names no domain" in said[-1]
    engine.services.settings = s
    assert engine.check_estates() == [] and "agree with the registry again" in said[-1]  # resolved
    n = len(said)
    assert engine.check_estates() == [] and len(said) == n  # said once


def test_the_cli_checks_the_estates(capsys):
    from valxel_sdlc import cli

    assert cli.main(["estate", "check"]) == 0
    assert "agrees with the registry" in capsys.readouterr().out
    assert cli.main(["estate", "check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_the_cli_creates_an_estate_with_the_github_it_is_given(tmp_path, monkeypatch, capsys):
    from valxel_sdlc import cli

    cfg = tmp_path / "config"
    shutil.copytree(load_settings(mode="stub", database_url="").config_dir, cfg)
    monkeypatch.setenv("VALXEL_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("VALXEL_CONFIG_REPO", raising=False)
    gh = StubGitHub()
    rc = cli.main(["estate", "create", "--workspace", "wrkspc-pay", "--org", "acme-estate",
                   "--architects", "acme-estate/architects"], github=gh)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "ok  estate_repo" in out and "ok  estate_pr" in out
    with pytest.raises(SystemExit, match="has an estate already"):
        cli.main(["estate", "create", "--workspace", "wrkspc-shared", "--org", "x", "--architects", "a"], github=gh)


def test_build_services_reads_an_estate_from_a_registry_copy(tmp_path):
    cfg = tmp_path / "config"
    shutil.copytree(load_settings(mode="stub", database_url="").config_dir, cfg)
    text = (cfg / "registry.yaml").read_text().replace("workspaces:\n", "workspaces:\n  wrkspc-pay: {}\n", 1)
    (cfg / "registry.yaml").write_text(text)
    s = load_settings(mode="stub", database_url="", config_dir=cfg)
    assert s.workspaces["wrkspc-pay"].estate is None  # named, no estate yet
    assert estate.check(build_services(s)) == []
