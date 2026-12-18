"""Wave 3's public roles (VX-17): the API edge and a public site may face the internet without an
ADR, like the BFF; any other component still needs one, and a web app never does."""

from valxel_sdlc.evaluators.checks import _endpoints
from valxel_sdlc.repo_roles import ROLES

REPOS = [
    {"name": "acme/shop-api", "role": "provider"},
    {"name": "acme/shop-edge", "role": "api-edge"},
    {"name": "acme/shop-site", "role": "site"},
    {"name": "acme/shop-ledger", "role": "ledger"},
]


def hld(**visibility: str) -> str:
    lines = [f"- acme/{name}: {vis}" for name, vis in {
        "shop-api": "project", "shop-edge": "external; calls shop-api",
        "shop-site": "external; calls shop-edge", "shop-ledger": "none", **visibility}.items()]
    return "## Endpoints\n" + "\n".join(lines) + "\n"


def test_the_edge_and_a_public_site_may_be_external():
    assert _endpoints(hld(), REPOS, {"repos": REPOS}) == []


def test_anything_else_external_still_needs_an_adr():
    found = _endpoints(hld(**{"shop-ledger": "external"}), REPOS, {"repos": REPOS})
    assert any("acme/shop-ledger is external but isn't the BFF" in f for f in found), found


def test_the_new_roles_merge_after_what_they_call():
    order = {r: i for i, r in enumerate(ROLES)}
    assert order["provider"] < order["ledger"] < order["realtime"] < order["bff"]
    assert order["provider"] < order["api-edge"] < order["site"]
    assert order["api-edge"] < order["sdk"]
