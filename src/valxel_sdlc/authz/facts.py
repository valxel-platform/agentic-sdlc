"""Policy information point. Inputs come from server adapters, never from request JSON."""

from dataclasses import dataclass

from . import Resource, Subject


@dataclass(frozen=True)
class Facts:
    subject: Subject
    resource: Resource
    context: dict

    def matches(self, name: str) -> bool:
        s, r, c = self.subject, self.resource, self.context
        checks = {
            "strong": lambda: s.strong is True,
            "registered": lambda: c.get("registered") is True,
            "self_serve": lambda: c.get("self_serve") is True,
            "open_dev": lambda: c.get("open") is True and not s.orgs and not s.roles,
            "org_member": lambda: bool(c.get("org")) and c["org"].lower() in {o.lower() for o in s.orgs},
            "no_workspace_role": lambda: bool(r.workspace) and r.workspace not in s.roles,
            "product_member": lambda: (
                bool(r.workspace)
                and r.workspace in s.roles
                and (not s.products.get(r.workspace) or r.id in s.products[r.workspace])
            ),
            "platform_org": lambda: r.id.lower() in {o.lower() for o in s.orgs},
            "required_scope": lambda: bool(c.get("needs")) and c["needs"] in s.scopes,
            "author": lambda: c.get("created_by") == s.login,
            "named": lambda: self.approver(direct=False),
            "direct_approver": lambda: self.approver(direct=True),
            "tool_owner": lambda: bool({s.login, *s.teams} & set(self.entries("owners"))),
            "general": lambda: c.get("data_class") == "general",
            "granted_group": lambda: any(self.in_group(g) for g in self.entries("mlflow_groups")),
        }
        return checks[name]()

    def entries(self, key: str) -> tuple[str, ...]:
        values = self.context.get(key)
        if not isinstance(values, (list, tuple, set, frozenset)) or not all(
            isinstance(v, str) and v.strip() for v in values
        ):
            return ()
        return tuple(values)

    def approver(self, *, direct: bool) -> bool:
        return any(
            self.subject.matches(a)
            for a in self.entries("approvers")
            if not direct or not a.strip().lstrip("@").lower().startswith(("group:", "idp:"))
        )

    def in_group(self, name: str) -> bool:
        ws = self.resource.workspace
        return bool(ws) and f"{ws}/{name}".lower() in {g.lower() for g in self.subject.groups}
