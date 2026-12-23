"""How much of a prompt a product's record and context may take, per role (ADR 0019, step 4A).

By default every role gets the fixed caps (`context_caps`, and knowledge.yaml's `max_chars`). With
`adaptive_context` on in models.yaml, a role it names may go past them, up to its own limits, into room
its model really has: the window, less `reserve` (the task, its tool results and the reply) and what
the prompt's other layers actually take. Four things hold it back, and the tightest wins:

  the role     its `l4` (all of layer 4) and `knowledge` (the record's part of it)
  the model    the smallest window among the role, its fallbacks and the critics that read the same record
  the money    the extra tokens cost at most `cost_share` of what one session may spend
  no metadata  a model with no window or no price in config: the fixed caps, as without this

Nothing is ever taken from `reserve`, and no cap gets smaller than its fixed value.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .gateway.prompt import cap_tokens

JUDGES = ("critic", "critic_shadow")  # they read the writer's record, in prompts of their own
OTHER_LAYERS = ("L2", "L3", "L5")


@dataclass(frozen=True)
class RoleLimit:
    l4: int
    knowledge: int


@dataclass(frozen=True)
class Adaptive:
    cost_share: float = 0.05
    roles: dict[str, RoleLimit] = field(default_factory=dict)


def load(raw: dict | None, roles) -> Adaptive | None:
    """models.yaml's `adaptive_context`; None unless it says `enabled: true`. A mistake stops the load."""
    raw = raw or {}
    if not raw.get("enabled"):
        return None
    share = float(raw.get("cost_share", Adaptive.cost_share))
    if not 0 < share <= 0.5:
        raise ValueError(f"adaptive_context: cost_share {share:g} must be above 0 and at most 0.5")
    limits = {}
    for name, spec in (raw.get("roles") or {}).items():
        if name not in roles:
            raise ValueError(f"adaptive_context: {name!r} is not a role in models.yaml")
        limit = RoleLimit(l4=int(spec["l4"]), knowledge=int(spec["knowledge"]))
        if not 0 < limit.knowledge <= limit.l4:
            raise ValueError(f"adaptive_context: {name}'s knowledge must be above 0 and at most its l4")
        limits[name] = limit
    return Adaptive(cost_share=share, roles=limits)


@dataclass(frozen=True)
class Budget:
    l4: int  # tokens for all of L4; 0 when the layer has no cap
    chars: int  # characters the record gets
    most: int  # and what it may take when the records that bind the work need more
    extra: int = 0  # tokens of l4 beyond the fixed cap
    window: int = 0
    held_by: str = "fixed"  # what set `extra`

    def as_row(self, text: str, chars: int) -> dict:
        """The sizes to keep, in tokens. `chars` is what the selection was made for: `most` when what binds
        the work needed it."""
        return {"l4": self.l4, "initial": -(-self.chars * 2 // 7), "effective": -(-chars * 2 // 7),
                "used": cap_tokens(text), "extra": self.extra, "window": self.window, "held_by": self.held_by}


def _usd_per_token(settings, role) -> float | None:
    """What one more token in the cached prefix costs a session: written once, read again on every
    further turn. None without a price."""
    from .gateway.pricing import estimate_cost

    turns = 1 if role.runtime == "generic" else role.max_turns
    usd, basis = estimate_cost(role.model, input_tokens=0, cache_creation_input_tokens=1_000_000, output_tokens=0,
                               cache_read_input_tokens=1_000_000 * (turns - 1), ttl=role.ttl, prices=settings.prices)
    return None if basis == "unknown" else usd / 1_000_000


@dataclass(frozen=True)
class _Room:
    extra: int  # tokens L4 may take past its fixed cap
    affordable: int  # tokens a prompt may carry past the fixed budgets, for the money
    window: int
    held_by: str


def _room(settings, want: int, share: float, doers: list[str], layers: dict[str, int],
          left: float | None) -> _Room | str:
    """How far past the fixed caps this call may go; or, as text, why nobody can say."""
    caps = settings.context_caps
    fixed = int(caps["L4"]) + int(caps.get("reserve") or 0) + layers["L1"]
    actual, worst = sum(layers[k] for k in OTHER_LAYERS), sum(int(caps.get(k) or 0) for k in OTHER_LAYERS)
    windows, free, money = [], [], []
    for name in dict.fromkeys([*doers, *(j for j in JUDGES if j in settings.roles)]):
        role = settings.role(name)
        window, usd = settings.context_window(role.model), _usd_per_token(settings, role)
        if not window or usd is None:
            return f"no {'price' if window else 'window'} for {role.model}"
        windows.append(window)
        # The doers' other layers are known; a judge's own prompt may fill its caps.
        free.append(window - fixed - (actual if name in doers else worst))
        spend = role.max_call_usd if left is None else min(role.max_call_usd, max(0.0, left))
        money.append(int(share * spend / usd) if usd else window)
    extra, held_by = min((want, "role"), (min(free), "window"), (min(money), "cost"))
    return _Room(max(0, extra), min(money), min(windows), held_by)


def allocate(services, *, role: str, base: str, product, product_context: str, max_chars: int,
             layers: dict[str, int] | None = None, left: float | None = None, variant: str = "") -> Budget:
    """The role's budget for one call. `layers`: the tokens its other layers take, needed only for a
    role `adaptive_context` names; `base` is the role without its variant's suffix."""
    from .agents.context import product_pack, selection_room

    caps, plan = services.settings.context_caps, services.settings.adaptive_context
    l4 = int(caps.get("L4") or 0)
    if not l4:
        return Budget(0, max_chars, max_chars)
    limit = plan.roles.get(base) if plan else None
    if limit is None or layers is None:
        chars = min(max_chars, selection_room(product, l4))
        return Budget(l4, chars, chars)
    room = _room(services.settings_for(variant), max(0, limit.l4 - l4), plan.cost_share,
                 services.roles_for(role, product.data_class, variant), layers, left)
    if isinstance(room, str):
        chars = min(max_chars, selection_room(product, l4))
        return Budget(l4, chars, chars, held_by=room)
    l4 += room.extra
    fits = selection_room(product, l4)
    fixed = min(max_chars, fits)
    most = min(limit.knowledge * 7 // 2, fits, fixed + room.affordable * 7 // 2)
    # Past the fixed budget, only room the product's own context leaves; what binds may take more of it.
    spare = (l4 - cap_tokens(product_pack(product, product_context)) - 1) * 7 // 2
    return Budget(l4, max(fixed, min(most, spare)), max(fixed, most), room.extra, room.window, room.held_by)
