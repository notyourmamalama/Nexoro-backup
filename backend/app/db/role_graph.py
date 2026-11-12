"""Role-authority snapshot and membership model for the M-3 hook inspection (R4-R6). Pure, no I/O.

The server is the authority for every capability: ``pg_has_role`` (MEMBER / USAGE / SET /
MEMBER WITH ADMIN OPTION) and ``has_function_privilege``. This module rebuilds the same answers
from the catalog rows (``pg_roles``, ``pg_auth_members``, the database owner) as a **strict
cross-check**: any disagreement, incomplete graph, missing or unresolvable role, NULL, duplicate
row or ambiguous result raises ``RoleGraphError``, which the evaluator reports as UNKNOWN. A
disagreement is never resolved by weakening the check.

Visibility: the inspection session is REPEATABLE READ, so every catalog SELECT uses one snapshot.
That does **not** extend to the server's role-checking functions, which read the system caches; a
concurrent role change therefore shows up as a disagreement (UNKNOWN), never as agreement.

Membership semantics modelled (PostgreSQL 16+, reviewed for 17; the cross-check verifies them on
every run):
- one ``pg_auth_members`` row per (role, member, grantor); a pair's options are ORed over grantors;
- member:  a chain of grants of any kind;
- inherit: a chain in which every grant has ``inherit_option`` (privileges without SET ROLE);
- set:     a chain in which every grant has ``set_option`` (SET ROLE possible);
- admin:   some role in the subject's member closure (the subject included) holds ``admin_option``
           on the target. This may over-approximate; the cross-check still requires agreement;
- a superuser has every capability over every other role;
- the current database owner is implicitly a member of ``pg_database_owner`` (inherit and set,
  without admin).

Special attributes (R4): SUPERUSER, CREATEROLE, CREATEDB, REPLICATION, BYPASSRLS and LOGIN belong to
a role itself and are never inherited through membership. INHERIT is the separate,
membership-related seventh attribute.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from app.db.ddl_hook_policy import (
    PUBLIC_GRANTEE,
    SECURITY_ATTRIBUTES,
    ApprovedRole,
    RoleAttributes,
    RoleController,
)

Row = Mapping[str, Any]
PG_DATABASE_OWNER = "pg_database_owner"
CAPABILITY_COLUMNS = ("is_member", "can_inherit", "can_set", "can_admin")
_UNKNOWN_ROLE_PREFIX = "unknown (OID="
# Implicit membership of the database owner in pg_database_owner: (inherit, set, admin).
_IMPLICIT_DATABASE_OWNER_OPTIONS = (True, True, False)


class RoleGraphError(ValueError):
    """The role snapshot is incomplete, ambiguous or disagrees with the server (-> UNKNOWN)."""


@dataclass(frozen=True)
class Capabilities:
    is_member: bool
    can_inherit: bool
    can_set: bool
    can_admin: bool


@dataclass(frozen=True)
class RoleGraph:
    attributes: dict[str, RoleAttributes]
    inherit: dict[str, bool]
    # member -> sorted ((role, inherit, set, admin), ...), options ORed over grantors
    memberships: dict[str, tuple[tuple[str, bool, bool, bool], ...]]
    grant_count: int
    database_owner: str


def _bool(row: Row, key: str) -> bool:
    value = row.get(key)
    if not isinstance(value, bool):
        raise RoleGraphError(f"{key} is NULL or not boolean")
    return value


def _name(row: Row, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value or value.startswith(_UNKNOWN_ROLE_PREFIX):
        raise RoleGraphError(f"{key} is NULL or not resolvable")
    return value


def build_graph(
    role_rows: Sequence[Row], edge_rows: Sequence[Row], owner_rows: Sequence[Row]
) -> RoleGraph:
    """Validate and index the catalog snapshot (S1 roles, S2 membership grants, S6 db owner)."""
    attributes: dict[str, RoleAttributes] = {}
    inherit: dict[str, bool] = {}
    for row in role_rows:
        name = _name(row, "role_name")
        if name in attributes:
            raise RoleGraphError(f"duplicate role {name} in the role snapshot")
        attributes[name] = RoleAttributes(**{a: _bool(row, a) for a in SECURITY_ATTRIBUTES})
        inherit[name] = _bool(row, "inherit")
    if not attributes:
        raise RoleGraphError("no roles visible")
    if PG_DATABASE_OWNER not in attributes:
        raise RoleGraphError(f"{PG_DATABASE_OWNER} not visible")
    if len(owner_rows) != 1:
        raise RoleGraphError("database owner not exactly one row")
    database_owner = _name(owner_rows[0], "owner_name")
    if database_owner not in attributes:
        raise RoleGraphError("database owner not in the role snapshot")

    seen: set[tuple[str, str, str]] = set()
    combined: dict[tuple[str, str], tuple[bool, bool, bool]] = {}
    for row in edge_rows:
        role, member = _name(row, "role_name"), _name(row, "member_name")
        grantor = _name(row, "grantor_name")
        if not {role, member, grantor} <= attributes.keys():
            raise RoleGraphError("membership grant references a role not in the role snapshot")
        key = (role, member, grantor)
        if key in seen:
            raise RoleGraphError(f"duplicate membership grant {role} to {member} by {grantor}")
        seen.add(key)
        options = (
            _bool(row, "inherit_option"),
            _bool(row, "set_option"),
            _bool(row, "admin_option"),
        )
        previous = combined.get((role, member), (False, False, False))
        combined[(role, member)] = tuple(  # type: ignore[assignment]
            a or b for a, b in zip(previous, options, strict=True)
        )
    implicit = (PG_DATABASE_OWNER, database_owner)
    if implicit in combined:
        raise RoleGraphError(f"unexpected explicit membership in {PG_DATABASE_OWNER}")
    combined[implicit] = _IMPLICIT_DATABASE_OWNER_OPTIONS

    by_member: dict[str, list[tuple[str, bool, bool, bool]]] = {}
    for (role, member), (inh, st, adm) in combined.items():
        by_member.setdefault(member, []).append((role, inh, st, adm))
    memberships = {m: tuple(sorted(edges)) for m, edges in sorted(by_member.items())}
    return RoleGraph(attributes, inherit, memberships, len(seen), database_owner)


def _closure(graph: RoleGraph, start: str, option: int | None) -> frozenset[str]:
    """Roles reachable from ``start`` along grants (option 0: inherit, 1: set, None: any)."""
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        for role, inh, st, _adm in graph.memberships.get(current, ()):
            usable = True if option is None else (inh, st)[option]
            if usable and role not in seen:
                seen.add(role)
                stack.append(role)
    return frozenset(seen)


def model_capabilities(graph: RoleGraph, subject: str, target: str) -> Capabilities:
    """What the catalog model says ``subject`` can do with respect to ``target``."""
    if subject == target or graph.attributes[subject].superuser:
        return Capabilities(True, True, True, True)
    members = _closure(graph, subject, None)
    admin = any(
        adm
        for holder in members
        for role, _inh, _st, adm in graph.memberships.get(holder, ())
        if role == target
    )
    return Capabilities(
        target in members,
        target in _closure(graph, subject, 0),
        target in _closure(graph, subject, 1),
        admin,
    )


def verified_capabilities(
    graph: RoleGraph, rows: Sequence[Row], targets: Iterable[str] = ()
) -> dict[tuple[str, str], Capabilities]:
    """Server capability rows (S3): the FULL matrix of ordered role pairs, identical to the model.

    Every ordered pair of distinct roles in the snapshot must appear exactly once; ``targets`` must
    be in the snapshot. A superuser source has every capability over every other role.
    """
    missing = sorted(set(targets) - graph.attributes.keys())
    if missing:
        raise RoleGraphError(f"target role not in the role snapshot: {', '.join(missing)}")
    expected = {(a, b) for a in graph.attributes for b in graph.attributes if a != b}
    server: dict[tuple[str, str], Capabilities] = {}
    for row in rows:
        pair = (_name(row, "from_role"), _name(row, "to_role"))
        if pair in server:
            raise RoleGraphError(f"duplicate capability row {pair[0]} -> {pair[1]}")
        server[pair] = Capabilities(*(_bool(row, c) for c in CAPABILITY_COLUMNS))
    if set(server) != expected:
        raise RoleGraphError("capability rows incomplete or unexpected")
    for (a, b), answer in sorted(server.items()):
        model = model_capabilities(graph, a, b)
        if model != answer:
            differing = [c for c in CAPABILITY_COLUMNS if getattr(model, c) != getattr(answer, c)]
            raise RoleGraphError(
                f"server and catalog model disagree on {a} -> {b} ({', '.join(differing)})"
            )
    return server


@dataclass(frozen=True)
class Authority:
    """What one role can do through membership, from the verified matrix (R4, M1, H1).

    ``set_reachable``: roles it can SET ROLE to. ``inherited``: roles whose privileges it has
    without SET ROLE. ``privileges``: roles whose privileges it can hold after any SET ROLE it may
    perform (mixed SET-then-inherit paths). ``administered`` (usable without SET ROLE, the
    SECURITY DEFINER context) and ``session_administered`` (after any permitted SET ROLE) are the
    roles whose membership it can grant; ``None`` means every role. ``via_superuser`` lists the
    superusers it can SET ROLE to; then ``session_administered`` is every role. ``admin_membership``
    is the server's ``pg_has_role(..., 'MEMBER WITH ADMIN OPTION')`` closure (not all usable).
    SUPERUSER itself is never inherited: only a SET path to a superuser confers it.
    """

    name: str
    superuser: bool
    createrole: bool
    set_reachable: frozenset[str]
    inherited: frozenset[str]
    privileges: frozenset[str]
    administered: frozenset[str] | None
    session_administered: frozenset[str] | None
    via_superuser: tuple[str, ...]
    admin_membership: frozenset[str]


def _reach(
    capabilities: Mapping[tuple[str, str], Capabilities], name: str, column: str
) -> frozenset[str]:
    return frozenset(b for (a, b), c in capabilities.items() if a == name and getattr(c, column))


def admin_direct(graph: RoleGraph, holder: str) -> frozenset[str]:
    """Roles on which ``holder`` itself holds a membership grant WITH ADMIN OPTION."""
    return frozenset(role for role, _inh, _st, adm in graph.memberships.get(holder, ()) if adm)


def check_admin_sets(
    graph: RoleGraph,
    capabilities: Mapping[tuple[str, str], Capabilities],
    name: str,
    administered: frozenset[str],
    session: frozenset[str],
    via_superuser: Sequence[str],
) -> None:
    """Strict M1 cross-check of the grant-derived ADMIN sets against the server (else UNKNOWN).

    Grant-derived roles must be in the server's ADMIN answer for ``name``. The superuser case is
    not reported by the server's ADMIN function: it must be justified by a verified SET answer to a
    role whose snapshot has SUPERUSER, and then the session set must be every role.
    """
    server_admin = _reach(capabilities, name, "can_admin")
    if not administered <= server_admin:
        raise RoleGraphError(f"administered roles of {name} exceed the server's ADMIN answers")
    if via_superuser:
        for superuser in via_superuser:
            if not (
                capabilities[(name, superuser)].can_set and graph.attributes[superuser].superuser
            ):
                raise RoleGraphError(f"superuser administration of {name} not justified")
        if session != frozenset(graph.attributes):
            raise RoleGraphError(f"superuser administration of {name} is not every role")
    elif not session <= server_admin:
        raise RoleGraphError(f"session-administered roles of {name} exceed the server's answers")


def authority(
    graph: RoleGraph, capabilities: Mapping[tuple[str, str], Capabilities], name: str
) -> Authority:
    """The verified authority of ``name``; raises ``RoleGraphError`` (UNKNOWN) when not provable."""
    if name not in graph.attributes:
        raise RoleGraphError(f"role {name} not in the role snapshot")
    others = frozenset(graph.attributes) - {name}
    if any((name, other) not in capabilities for other in others):
        raise RoleGraphError(f"capabilities of {name} not evaluated")
    attrs = graph.attributes[name]
    set_reachable = _reach(capabilities, name, "can_set")
    inherited = _reach(capabilities, name, "can_inherit")
    admin_membership = _reach(capabilities, name, "can_admin")
    createrole = attrs.createrole or any(graph.attributes[x].createrole for x in set_reachable)
    if attrs.superuser:
        return Authority(name, True, True, set_reachable, inherited, others, None, None, (),
                         admin_membership)  # fmt: skip
    privileges: set[str] = set(inherited)
    for x in set_reachable:
        privileges |= {x} | _reach(capabilities, x, "can_inherit")
    privileges.discard(name)
    administered = frozenset().union(*(admin_direct(graph, h) for h in inherited | {name})) - {name}
    via_superuser = tuple(sorted(x for x in set_reachable if graph.attributes[x].superuser))
    if via_superuser:
        session = frozenset(graph.attributes)
    else:
        session = frozenset().union(*(admin_direct(graph, h) for h in privileges | {name})) - {name}
    check_admin_sets(graph, capabilities, name, administered, session, via_superuser)
    return Authority(
        name,
        False,
        createrole,
        set_reachable,
        inherited,
        frozenset(privileges),
        administered,
        session,
        via_superuser,
        admin_membership,
    )


def authorities(
    graph: RoleGraph, capabilities: Mapping[tuple[str, str], Capabilities]
) -> dict[str, Authority]:
    """Authority of every role in the snapshot (any unprovable role makes the whole map fail)."""
    return {name: authority(graph, capabilities, name) for name in sorted(graph.attributes)}


def _sorted_or_none(values: frozenset[str] | None) -> tuple[str, ...] | None:
    return None if values is None else tuple(sorted(values))


def observed_role(
    graph: RoleGraph, capabilities: Mapping[tuple[str, str], Capabilities], name: str
) -> ApprovedRole:
    """The canonical authority of ``name`` (sorted, independent of row order)."""
    if name not in graph.attributes:
        raise RoleGraphError(f"role {name} not in the role snapshot")
    attributes = graph.attributes[name]
    everyone = authorities(graph, capabilities)
    own = everyone[name]
    inherited: tuple[str, ...] | None = None
    set_only: tuple[str, ...] | None = None
    if not attributes.superuser:
        inherited = tuple(sorted(own.inherited))
        set_only = tuple(sorted(own.set_reachable - own.inherited))
    controllers = []
    for other, a in sorted(everyone.items()):
        if other == name:
            continue
        controller = RoleController(
            role=other,
            superuser=a.superuser,
            createrole=a.createrole,
            can_set=a.superuser or name in a.set_reachable,
            has_privileges=a.superuser or name in a.privileges,
            can_administer=a.session_administered is None or name in a.session_administered,
            admin_via_membership=name in a.admin_membership,
            via_superuser=a.via_superuser,
        )
        if (
            controller.superuser
            or controller.can_set
            or controller.has_privileges
            or controller.can_administer
            or controller.admin_via_membership
        ):
            controllers.append(controller)
    return ApprovedRole(
        name=name,
        attributes=attributes,
        inherit=graph.inherit[name],
        inherited_roles=inherited,
        set_reachable_roles=set_only,
        administered_roles=_sorted_or_none(own.administered),
        session_administered_roles=_sorted_or_none(own.session_administered),
        session_admin_via_superuser=own.via_superuser,
        controllers=tuple(controllers),
    )


@dataclass(frozen=True)
class ExecutorFacts:
    """Server-verified EXECUTE facts for one role of one function (S4)."""

    inherited_execute: bool
    set_to_grantee: bool


def verified_executors(
    graph: RoleGraph,
    rows: Sequence[Row],
    execute_grantees: Sequence[str],
    identity_arguments: str,
) -> dict[str, ExecutorFacts]:
    """Effective EXECUTE (S4) per role, required complete and identical to the model.

    Model: a role can execute if it is a superuser, PUBLIC holds EXECUTE, or it is or inherits from
    an EXECUTE grantee (``has_function_privilege``); separately it may SET ROLE to a grantee.
    """
    grantees = [g for g in execute_grantees if g != PUBLIC_GRANTEE]
    if not set(grantees) <= graph.attributes.keys():
        raise RoleGraphError("EXECUTE grantee not in the role snapshot")
    public = PUBLIC_GRANTEE in execute_grantees
    facts: dict[str, ExecutorFacts] = {}
    for row in rows:
        if row.get("identity_arguments") != identity_arguments:
            raise RoleGraphError("executor rows for another signature")
        role = _name(row, "role_name")
        if role in facts or role not in graph.attributes:
            raise RoleGraphError(f"duplicate or unknown executor row {role}")
        inherited, set_path = _bool(row, "inherited_execute"), _bool(row, "set_to_grantee")
        model_inherited = (
            graph.attributes[role].superuser
            or public
            or any(model_capabilities(graph, role, g).can_inherit for g in grantees)
        )
        model_set = any(model_capabilities(graph, role, g).can_set for g in grantees)
        if (inherited, set_path) != (model_inherited, model_set):
            raise RoleGraphError(f"server and catalog model disagree on EXECUTE by {role}")
        facts[role] = ExecutorFacts(inherited, set_path)
    if set(facts) != set(graph.attributes):
        raise RoleGraphError("executor rows incomplete")
    return facts


def effective_executors(
    facts: Mapping[str, ExecutorFacts], everyone: Mapping[str, Authority]
) -> tuple[str, ...]:
    """Roles that can execute directly, by inheritance, by SET ROLE to a grantee, or after SET ROLE
    to any role that itself can execute (mixed SET-then-inherit path)."""
    return tuple(
        sorted(
            role
            for role, fact in facts.items()
            if fact.inherited_execute
            or fact.set_to_grantee
            or any(facts[x].inherited_execute for x in everyone[role].set_reachable)
        )
    )


def canonical_digest(value: Any) -> str:
    """SHA-256 of a canonical JSON form (dataclasses, tuples, sorted keys); a summary only."""
    plain = asdict(value) if hasattr(value, "__dataclass_fields__") else value
    text = json.dumps(plain, sort_keys=True, separators=(",", ":"), default=list)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def graph_digest(graph: RoleGraph) -> str:
    """Digest of the logical role graph (independent of catalog row order)."""
    return canonical_digest(
        {
            "attributes": {k: asdict(v) for k, v in sorted(graph.attributes.items())},
            "inherit": dict(sorted(graph.inherit.items())),
            "memberships": {k: [list(e) for e in v] for k, v in graph.memberships.items()},
            "database_owner": graph.database_owner,
        }
    )
