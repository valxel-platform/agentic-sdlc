"""After a production release, propose the feature's decisions to the product's architecture
record, and record the business rules and terms its spec's gate approved. For the decisions the tool
opens a pull request in the governance repo; people merge it. Until it merges, the capability catalog
carries the decisions, so other features already see them."""

from __future__ import annotations

from datetime import date

from .record import mark_superseded, parse_adr, render_adr


def _overview_with_change(overview: str, line: str, product_name: str) -> str:
    text = overview.rstrip() or f"# {product_name}: architecture overview\n\nWrite the current design here."
    if "\n## Change log" not in f"\n{text}":
        text += "\n\n## Change log\n"
    return text.rstrip() + f"\n{line}\n"


def _contract_yaml(c: dict, state: dict) -> str:
    import yaml

    return (f"# Approved at G4 for {state['feature_id']} ({state['title']}); released with it.\n"
            "# ODCS v3 with Valxel's extensions; checked by .github/workflows/datasets.yml.\n"
            + yaml.safe_dump(c, sort_keys=False))


def propose_record_update(services, state: dict, hld: str, design: dict) -> dict | None:
    """Writes ADR files (accepted), marks superseded ones and logs the change in the overview, on
    one branch per feature; returns the pull request, or None when there is nothing to record."""
    from ..agents.parse import parse_affected_repos
    from ..agents.parse import hld_adrs as _hld_adrs

    from ..datasets import load, parse_hld

    adrs = design.get("adrs") or _hld_adrs(hld)
    data_contracts, _ = parse_hld(hld)
    if not adrs and not data_contracts:
        return None
    cfg = services.knowledge.cfg.settings if getattr(services, "knowledge", None) else {}
    base = (cfg.get("architecture_dir") or "architecture").strip("/")
    gov = services.settings.entry(state["product_id"]).governance
    src = services.governance.source
    sha = src.resolve(gov.org, gov.repo, gov.ref)
    existing = {}
    for path in src.list(gov.org, gov.repo, f"{base}/decisions", sha):
        adr = parse_adr(src.read(gov.org, gov.repo, path, sha) or "", path)
        if adr:
            existing[adr["id"]] = adr
    today = date.today().isoformat()
    repos = [r["name"] for r in parse_affected_repos(hld)]
    # Who G4 said keeps each one; without that, the repos the design changes, as before owners.
    agreed = state.get("rules") or {}
    kept, refused = agreed.get("owners") or {}, agreed.get("refused") or {}
    contracts = [c for c in design.get("contracts") or [] if c.get("next") and c["next"] != c.get("current")]
    consequences = "\n".join(f"- {c['repo']}: API {c['current']} -> {c['next']}"
                             + (" (breaking; see the HLD's migration plan)" if c.get("breaking") else "")
                             for c in contracts)
    files: dict[str, str] = {}
    for a in adrs:
        if a["id"] in existing:
            continue
        mine = kept.get(a["id"]) or {"owner": "", "also": repos}
        files[f"{base}/decisions/{a['id']}.md"] = render_adr(
            {"id": a["id"], "title": a["title"].split(" (", 1)[0][:120], "status": "accepted", "date": today,
             "owner": mine["owner"], "repos": mine["also"],
             "supersedes": [a["supersedes"]] if a.get("supersedes") else [],
             "feature": state["feature_id"]},
            context=a.get("context") or f"{state['title']}. {state.get('description', '')}".strip(),
            decision=a["title"], alternatives=a.get("alternatives", ""),
            consequences="\n\n".join(x for x in (a.get("consequences"), consequences) if x))
        old = existing.get(a.get("supersedes") or "")
        if old and old["status"] != "superseded":
            files[old["path"]] = mark_superseded(src.read(gov.org, gov.repo, old["path"], sha) or "", a["id"])
    changed = []
    for c in data_contracts:
        path = f"datasets/{c['id']}.yaml"
        text = _contract_yaml(c, state)
        if load(src.read(gov.org, gov.repo, path, sha, optional=True) or "") != c:  # unchanged: keep its header
            files[path] = text
            changed.append(f"{c['id']} {c.get('version')}")
    if not files:
        return None
    overview_path = f"{base}/overview.md"
    overview = src.read(gov.org, gov.repo, overview_path, sha, optional=True) or ""
    line = (f"- {today} {state['feature_id']}: {state['title']} ({', '.join([a['id'] for a in adrs] + changed)}"
            + (f"; {', '.join(c['repo'].split('/', 1)[-1] + ' ' + c['next'] for c in contracts)}" if contracts else "")
            + ")")
    files[overview_path] = _overview_with_change(overview, line, state.get("product_name") or state["product_id"])

    branch = f"valxel/{state['feature_id']}-architecture"
    gh = services.github
    for path, content in files.items():
        gh.put_file(repo=gov.full_name, branch=branch, path=path, content=content,
                    message=f"{state['feature_id']}: record {path.rsplit('/', 1)[-1]}")
    body = (f"Released {state['feature_id']} ({state['title']}). This records the decisions G4 approved, so "
            "future features build on them.\n\n"
            + "\n".join(f"- {a['id']}: {a['title']}" + (f" (supersedes {a['supersedes']})" if a.get("supersedes") else "")
                        for a in adrs)
            + ("\n\nAPI changes:\n" + consequences if consequences else "")
            + ("\n\nData contracts (datasets/, approved at G4):\n" + "\n".join(f"- {d}" for d in changed) if changed else "")
            + "".join(f"\n\n**{a['id']}'s owner can't be recorded: {refused[a['id']]}.**" for a in adrs
                      if a["id"] in refused)
            + "\n\nReview the wording, then merge. Until then the capability catalog carries these decisions.")
    pr = gh.open_pr(repo=gov.full_name, branch=branch, title=f"{state['feature_id']}: record architecture decisions",
                    body=body, files=sorted(files), labels=["valxel", "architecture"])
    return {"url": pr["url"], "files": sorted(files)}


def record_rules(services, state: dict, capability: str, merge) -> tuple[str, str, dict]:
    """The rules and terms approved with the spec, into rules/ and glossary.yaml. The gate was the review, so
    the pull request merges at once (`merge`: records.merge_now), unless something isn't as it was approved:
    then a person decides it.
    Returns the event's kind, detail and fields."""
    from ..agents.parse import parse_affected_repos
    from . import owners, rules

    approved, fid, arts = state["rules"], state["feature_id"], state.get("artifacts") or {}
    prd = services.artifacts.load(arts["PRD"])
    snap = services.feature_snapshot(state)
    pack = services.knowledge.collect(snap,
                                      only=("architecture", "capabilities", "features"))
    if missing := rules.unread(pack):
        raise RuntimeError(f"the product's rules can't be read ({'; '.join(missing)})")
    gov, src = services.settings.entry(state["product_id"]).governance, services.governance.source
    sha, have, glossary = pack["architecture"]["sha"], rules.recorded(pack), pack["architecture"]["terms"]
    hld = services.artifacts.load(arts["HLD"]) if arts.get("HLD") else ""
    by = {"by": approved["by"], "at": approved["at"], "gate": approved["gate"]}
    repos = [x["name"] for x in parse_affected_repos(hld)]
    # What G4 approved. A rule nobody owns binds every repo the design changes, as before owners.
    kept, refused = approved.get("owners") or {}, approved.get("refused") or {}
    texts = {r["id"]: rules.render_rule(r, feature_id=fid, capabilities=[capability], approved=by,
                                        **({"owner": k["owner"], "repos": k["also"]} if (k := kept.get(r["id"])) else
                                           {"repos": repos}))
             for r in approved["rules"]}
    old = {i: r["id"] for r in approved["rules"] for i in r["supersedes"]}
    if (all(i in have and rules.same(text, f"rules/{i}.yaml", have[i]) for i, text in texts.items())
            and all(i in have and (have[i]["status"], have[i]["superseded_by"]) == ("superseded", new)
                    for i, new in old.items())
            and all(any(g["term"].casefold() == t["term"].casefold() and g["meaning"] == t["meaning"] for g in glossary)
                    for t in approved["terms"])):
        return "rules_recorded", "Already in the record", {"merged": True}

    said, held = rules.parse(prd), [*approved["problems"], *rules.problems(prd, pack, fid)]
    if (said["rules"], said["terms"]) != (approved["rules"], approved["terms"]):
        held.append(f"The spec's rules aren't the ones {approved['gate'].upper()} approved")
    held += [f"{i} in the record isn't the rule that was approved" for i, text in texts.items()
             if i in have and not rules.same(text, f"rules/{i}.yaml", have[i])]
    held += [f"{i} has changed since {old[i]} was written to replace it" if i in have else
             f"{i}, which {old[i]} replaces, isn't in the record yet" for i in old
             if i not in have or have[i]["digest"] != approved["basis"].get(i)]
    held += [f"{i}'s owner can't be recorded: {refused.get(i) or 'no G4 approval checked it'}"
             for i, s in owners.named(hld).items() if i in texts and kept.get(i) != s]
    held = list(dict.fromkeys(held))

    files = {f"rules/{i}.yaml": text for i, text in texts.items() if i not in have}
    replaced = {have[i]["path"]: (src.read(gov.org, gov.repo, have[i]["path"], sha) or "", new)
                for i, new in old.items() if i in have and have[i]["status"] == "in_force"}
    files |= {path: rules.mark_superseded(now, new) for path, (now, new) in replaced.items()}
    # What makes merging without a person safe: git must refuse if a replaced rule changes meanwhile.
    held += [f"a change made to {path} meanwhile might merge unnoticed" for path, (now, _) in replaced.items()
             if not rules.always_conflicts(now, files[path])]
    taken = {g["term"].casefold() for g in glossary}
    first = {t["term"].casefold(): {**t, "feature": fid} for t in reversed(approved["terms"])}
    if new_terms := [t for key, t in reversed(first.items()) if key not in taken]:
        # shortcut: rewriting glossary.yaml drops comments people put in it; keep them if anyone asks.
        files["glossary.yaml"] = rules.render_glossary(glossary + new_terms)
    if not files:
        return "rules_not_recorded", "; ".join(held)[:1000], {}

    for path, content in files.items():  # nothing goes to Git that the next feature couldn't read
        rules.parse_glossary(content) if path == "glossary.yaml" else rules.parse_rule(content, path)

    # One commit on top of the one these were checked against, so GitHub's merge compares main with exactly that:
    # a replaced rule changed since then conflicts, and the pull request waits (rules.always_conflicts).
    gh, branch = services.github, f"valxel/records/{fid}-rules"
    commit = gh.commit_files(repo=gov.full_name, branch=branch, base=sha, files=files,
                             message=f"{fid}: record business rules")
    pr = next((p for p in gh.open_pull_requests(repo=gov.full_name) if p["branch"] == branch and not p["fork"]), None)
    if not commit:  # someone's edits, or an earlier attempt's: a person's to settle, never to overwrite
        held.insert(0, f"{branch} already holds something else, left as it is")
        return ("rules_recorded" if pr else "rules_not_recorded", "; ".join(held)[:1000],
                {"url": pr["url"], "merged": False} if pr else {})
    body = (f"Released {fid} ({state['title']}). {approved['by'] or 'unknown'} approved these at "
            f"{approved['gate'].upper()} on {approved['at']}.\n\n"
            + "\n".join([f"- {r['id']}: {r['statement']}"
                         + (f" (supersedes {', '.join(r['supersedes'])})" if r["supersedes"] else "")
                         for r in approved["rules"]] + [f"- {t['term']}: {t['meaning']}" for t in approved["terms"]])
            + ("\n\nNot merged by the tool, because:\n" + "\n".join(f"- {h}" for h in held) if held else ""))
    pr = pr or gh.open_pr(repo=gov.full_name, branch=branch, title=f"{fid}: record business rules", body=body,
                          files=sorted(files), labels=["valxel", "rules"], reopen_merged=False)
    # Only the commit made above, and only into the branch the rules were checked against: refused if the pull
    # request's head or destination has changed, whenever that was.
    status, pr = ("open", pr) if held else merge(gh, gov.full_name, {**pr, "head_sha": commit}, approved["by"],
                                                 gov.ref)
    waits = "; ".join(held) or pr.get("why", "")
    return ("rules_recorded", f"{len(files)} files to {gov.full_name}"
            + ("" if status == "merged" else f"; the pull request waits for a person ({waits})")[:1000],
            {"url": pr["url"], "files": sorted(files), "merged": status == "merged"})
