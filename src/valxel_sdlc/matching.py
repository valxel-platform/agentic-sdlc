"""What already exists that a request is about, whatever words it uses (#446, step 9).

    request --embeddings--> the five closest --a small model--> same | extends | new --> the person decides

A similarity score can't tell a refund from a bank dispute, so it only chooses what the model reads. With no embedding
model set up, the small model reads the names of everything instead. When neither can run, intake compares words, as
before (duplicates.py), and says so. Only what the person may see is ever read, and nothing is chosen for them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from array import array
from collections import OrderedDict

from .agents import untrusted
from .duplicates import similarity
from .gateway import CallTags, PromptLayers
from .gateway.pricing import has_price

log = logging.getLogger(__name__)

EMBEDDER, JUDGE = "embedder", "router"  # roles in models.yaml; the first is optional
CLOSEST, MOST_NAMES, MOST_OFFERS = 5, 200, 3
RELATIONS = ("same", "extends")
WORDS_ONLY = "Compared by words only this time, so something described in other words may have been missed."

# shortcut: kept in this process, so each replica embeds the names again after a restart; a table once that costs or
# takes enough to notice. By product, model as it is served, and a digest: never the text itself.
_vectors: OrderedDict[tuple[str, ...], tuple[float, array]] = OrderedDict()
MOST_VECTORS, KEEP_S = 5000, 24 * 3600


def existing(services, product_id: str, products: list[str]) -> list[dict]:
    """What the product has or is building, and what the person's other products have live."""
    lookup = getattr(services, "features", None)
    features = lookup(product_id) if callable(lookup) else []
    out = [{"kind": "feature", "id": f["feature_id"], "title": f.get("title", ""), "status": f.get("status", ""),
            "stage": f.get("stage", ""), "product_id": product_id, "about": (f.get("description") or "")[:300]}
           for f in features if f.get("status") != "stopped"]
    theirs = {f["feature_id"] for f in features}  # a feature's own capability is represented by the feature
    for pid in dict.fromkeys([product_id, *products]):
        out += [{"kind": "capability", "id": c["id"], "title": c.get("name", ""), "status": "live", "stage": "",
                 "product_id": pid, "about": ""} for c in services.catalog.lookup(pid)
                if c.get("feature") not in theirs and c.get("status") in ("live", None)]
    return out


def find(services, title: str, problem: str, product_id: str, products: list[str], thread: str) -> dict:
    """{"mode": embeddings | names | words, "available": how many items there were, "retrieved": ids the model was
    given, "judged": the same once it answered, "offers": items the request is the same as or extends, closest first,
    "note": what to tell the person, whenever embeddings weren't used}. `product_id` is one the person may see."""
    rows, request = existing(services, product_id, products), f"{title}\n{problem}".strip()
    if not rows:
        return {"mode": "names", "available": 0, "retrieved": [], "judged": [], "offers": [], "note": ""}
    mode, near, note, why = "names", None, "", ""
    if ready(services):
        try:
            mode, near = "embeddings", _closest(services, request, rows, thread)
        except Exception:
            log.warning("%s: embedding failed; the names are compared instead", thread, exc_info=True)
            mode, why = "names", "The closest matches couldn't be looked up, so "
    if near is None:
        near = sorted(rows, key=lambda r: -similarity(title, problem, r["title"], r["about"]))[:MOST_NAMES]
        note = f"{why}the names of all {len(rows)} existing features and capabilities were read instead." if why else (
            f"Compared with the names of all {len(rows)} existing features and capabilities.")
        if len(rows) > len(near):
            note = (f"Compared with the names of {len(near)} of {len(rows)} existing features and capabilities, the "
                    "closest by words: something described in other words may have been missed.")
    ids = [r["id"] for r in near]
    try:
        offers = _judge(services, request, near, thread)
    except Exception:
        log.warning("%s: matching failed; words are compared instead", thread, exc_info=True)
        return {"mode": "words", "available": len(rows), "retrieved": ids, "judged": [], "offers": [],
                "note": WORDS_ONLY}
    return {"mode": mode, "available": len(rows), "retrieved": ids, "judged": ids, "offers": offers, "note": note}


def ready(services) -> bool:
    """An embedding model is set up and priced, can be reached from here, and may read what people type at intake."""
    role = services.settings.roles.get(EMBEDDER)
    gw = services.gateway
    return bool(role and hasattr(gw.providers.get(role.provider), "embed")
                and has_price(role.model, services.settings.prices) and gw.allowed(role.provider, _tags("").data_class))


def _tags(thread: str, role: str = EMBEDDER) -> CallTags:
    # What someone types before submitting is held to the strictest class, as the rest of the conversation is.
    return CallTags(product_id="INTAKE", feature_id=thread, phase="intake", role=role, data_class="phi",
                    workspace="wrkspc-intake")


def _closest(services, request: str, rows: list[dict], thread: str) -> list[dict]:
    role = services.settings.role(EMBEDDER)
    served = services.settings.providers.get(role.provider)
    model = (role.model, served.url() if served else "", served.pinned if served else "")
    texts = [f"{r['title']}\n{r['about']}".strip() for r in rows]
    keys = [(r["product_id"], *model, hashlib.sha256(t.encode()).hexdigest()) for r, t in zip(rows, texts, strict=True)]
    at = time.monotonic()
    have = {k: v[1] for k in keys if (v := _vectors.get(k)) and at - v[0] < KEEP_S}
    new = {k: t for k, t in zip(keys, texts, strict=True) if k not in have}
    got = services.gateway.embed(_tags(thread), [request, *new.values()])
    for k, vector in zip(new, got[1:], strict=True):
        have[k] = _unit(vector)
        _vectors[k] = (at, have[k])
        while len(_vectors) > MOST_VECTORS:
            _vectors.popitem(last=False)
    asked = _unit(got[0])
    near = {k: sum(a * b for a, b in zip(asked, v, strict=True)) for k, v in have.items()}
    return [r for _, r in sorted(zip(keys, rows, strict=True), key=lambda p: -near[p[0]])][:CLOSEST]


def _unit(v: list[float]) -> array:
    size = math.sqrt(sum(x * x for x in v))
    if not size or not math.isfinite(size):
        raise ValueError("an embedding with no direction")
    return array("f", (x / size for x in v))


ASK = """Someone is asking for a change to their products. Below are their request and what already exists, numbered.
For each existing item decide:
- same: it already does what they ask for
- extends: what they ask for adds to or changes what this item itself does
- new: anything else

Sharing words or a subject is not enough: refunding a payment and a cardholder's bank dispute are different things, and
a report about something doesn't extend the thing. A request rarely matches more than one item. If in doubt, it is new.
Reply with JSON only, closest first, leaving out every item that is new:
{"matches": [{"item": <number>, "relation": "same" | "extends", "reason": "<what the request adds, or why it is the
same, in one short sentence for the person who asked>"}]}"""


def _judge(services, request: str, rows: list[dict], thread: str) -> list[dict]:
    tail = "\n\n".join([ASK, untrusted.RULE, untrusted.wrap("request", request), untrusted.lines(
        "existing", [f"{n}. {' '.join((r['title'] + '. ' + r['about']).split()).rstrip('. ')}"
                     for n, r in enumerate(rows, 1)])])
    layers = PromptLayers(tools="", skills="", constitution="", product_context="", feature_context="", tail=tail)
    said = services.gateway.complete(_tags(thread, JUDGE), layers, max_tokens=600).text or ""
    found = json.loads(m.group(0) if (m := re.search(r"\{.*\}", said, re.S)) else "")["matches"]
    out: dict[int, dict] = {}
    for f in found:
        n, why = int(f["item"]), " ".join(str(f.get("reason") or "").split())[:300]
        if 0 < n <= len(rows) and f["relation"] in RELATIONS and why:
            row = {k: v for k, v in rows[n - 1].items() if k != "about"}
            out.setdefault(n, {**row, "relation": f["relation"], "reason": why, "score": 1.0,
                               "duplicate": f["relation"] == "same"})
    return list(out.values())[:MOST_OFFERS]
