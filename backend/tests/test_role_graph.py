"""M-3 R4-R6: role snapshot, PostgreSQL 16+/17 membership model and its strict server cross-check.

Expected capabilities are written out by hand (not computed by the model under test). Fixtures
that need server rows derive them from the model only where agreement itself is not under test;
every disagreement path is tested by changing one server value.
"""

import random
from collections.abc import Sequence
from typing import Any

import pytest

from app.db.ddl_hook_policy import RoleAttributes
from app.db.role_graph import (
    CAPABILITY_COLUMNS,
    Capabilities,
    RoleGraph,
    RoleGraphError,
    admin_direct,
    authorities,
    authority,
    build_graph,
    canonical_digest,
    check_admin_sets,
    effective_executors,
    graph_digest,
    model_capabilities,
    observed_role,
    verified_capabilities,
    verified_executors,
)

ALL_FALSE = dict.fromkeys(
    ("superuser", "createrole", "createdb", "replication", "bypassrls", "canlogin"), False
)


def role(name: str, *, inherit: bool = True, **attributes: bool) -> dict[str, Any]:
    return {"role_name": name, **ALL_FALSE, **attributes, "inherit": inherit}


def edge(
    granted: str,
    member: str,
    *,
    grantor: str = "postgres",
    inherit: bool = True,
    set_: bool = True,
    admin: bool = False,
) -> dict[str, Any]:
    return {
        "role_name": granted,
        "member_name": member,
        "grantor_name": grantor,
        "inherit_option": inherit,
        "set_option": set_,
        "admin_option": admin,
    }


ROLES = [
    role("postgres", createrole=True, createdb=True, canlogin=True, bypassrls=True),
    role("pg_database_owner"),
    role("supabase_admin", superuser=True, canlogin=True),
    role("anon"),
    role("authenticated"),
    role("hook_owner"),
    role("mid"),
    role("creator", createrole=True),
    role("rls_bypass", bypassrls=True),
    role("victim"),
    role("mid2"),
]
OWNER_ROWS = [{"owner_name": "postgres"}]


def graph(
    edges: Sequence[dict[str, Any]] = (), roles: Sequence[dict[str, Any]] = ROLES
) -> RoleGraph:
    return build_graph(list(roles), list(edges), OWNER_ROWS)


def caps(g: RoleGraph, a: str, b: str) -> tuple[bool, bool, bool, bool]:
    c = model_capabilities(g, a, b)
    return (c.is_member, c.can_inherit, c.can_set, c.can_admin)


def server_rows(g: RoleGraph, targets: Sequence[str] = ()) -> list[dict[str, Any]]:
    """The full matrix of ordered role pairs (``targets`` is accepted for readability only)."""
    rows = []
    for a in sorted(g.attributes):
        for b in sorted(g.attributes):
            if a != b:
                c = model_capabilities(g, a, b)
                rows.append({"from_role": a, "to_role": b, **vars(c)})
    return rows


# ---------------------------------------------------------------- PostgreSQL 16+ option semantics


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"inherit": True, "set_": True}, (True, True, True, False)),
        ({"inherit": False, "set_": True}, (True, False, True, False)),  # SET-only
        ({"inherit": True, "set_": False}, (True, True, False, False)),  # inherit-only
        ({"inherit": False, "set_": False}, (True, False, False, False)),  # MEMBER is not SET
        ({"inherit": False, "set_": False, "admin": True}, (True, False, False, True)),
    ],
)
def test_direct_grant_options(options: dict[str, Any], expected: tuple[bool, ...]) -> None:
    assert caps(graph([edge("hook_owner", "anon", **options)]), "anon", "hook_owner") == expected


def test_member_without_any_option_is_neither_set_nor_inherit_nor_admin() -> None:
    g = graph([edge("hook_owner", "anon", inherit=False, set_=False)])
    c = model_capabilities(g, "anon", "hook_owner")
    assert c.is_member and not (c.can_set or c.can_inherit or c.can_admin)


def test_chains_require_the_option_on_every_grant() -> None:
    g = graph([edge("mid", "anon"), edge("hook_owner", "mid", set_=False)])
    assert caps(g, "anon", "hook_owner") == (True, True, False, False)
    g = graph([edge("mid", "anon", inherit=False), edge("hook_owner", "mid")])
    assert caps(g, "anon", "hook_owner") == (True, False, True, False)


def test_options_are_ored_over_grantors() -> None:
    g = graph(
        [
            edge("hook_owner", "anon", grantor="postgres", inherit=True, set_=False),
            edge("hook_owner", "anon", grantor="supabase_admin", inherit=False, set_=True),
        ]
    )
    assert caps(g, "anon", "hook_owner") == (True, True, True, False)


def test_admin_through_a_membership_chain_counts_whatever_the_chain_options() -> None:
    g = graph(
        [
            edge("mid", "anon", inherit=False, set_=False),
            edge("hook_owner", "mid", inherit=False, set_=False, admin=True),
        ]
    )
    assert caps(g, "anon", "hook_owner") == (True, False, False, True)


def test_superuser_has_every_capability_over_every_role() -> None:
    g = graph()
    for target in ("hook_owner", "postgres", "anon"):
        assert caps(g, "supabase_admin", target) == (True, True, True, True)


def test_database_owner_is_an_implicit_member_of_pg_database_owner() -> None:
    g = graph()
    assert caps(g, "postgres", "pg_database_owner") == (True, True, True, False)
    assert caps(g, "anon", "pg_database_owner") == (False, False, False, False)


# ---------------------------------------------------------------- snapshot completeness (R6)


@pytest.mark.parametrize(
    ("roles", "edges", "owner", "reason"),
    [
        ([*ROLES, role("anon")], [], OWNER_ROWS, "duplicate role"),
        ([], [], OWNER_ROWS, "no roles visible"),
        ([r for r in ROLES if r["role_name"] != "pg_database_owner"], [], OWNER_ROWS,
         "pg_database_owner not visible"),
        (ROLES, [], [], "database owner not exactly one row"),
        (ROLES, [], [*OWNER_ROWS, *OWNER_ROWS], "database owner not exactly one row"),
        (ROLES, [], [{"owner_name": "ghost"}], "database owner not in the role snapshot"),
        (ROLES, [edge("ghost", "anon")], OWNER_ROWS, "not in the role snapshot"),
        (ROLES, [edge("hook_owner", "anon", grantor="unknown (OID=9)")], OWNER_ROWS,
         "not resolvable"),
        (ROLES, [edge("hook_owner", "anon"), edge("hook_owner", "anon")], OWNER_ROWS,
         "duplicate membership grant"),
        (ROLES, [{**edge("hook_owner", "anon"), "set_option": None}], OWNER_ROWS, "set_option"),
        ([{**role("anon"), "bypassrls": None}, *ROLES[1:]], [], OWNER_ROWS, "bypassrls"),
        ([{**role("x"), "role_name": None}, *ROLES], [], OWNER_ROWS, "role_name"),
        (ROLES, [edge("pg_database_owner", "postgres")], OWNER_ROWS, "explicit membership"),
    ],
)  # fmt: skip
def test_incomplete_or_ambiguous_snapshots_are_refused(
    roles: list[dict[str, Any]], edges: list[dict[str, Any]], owner: list[Any], reason: str
) -> None:
    with pytest.raises(RoleGraphError, match=reason):
        build_graph(roles, edges, owner)


def test_six_security_attributes_are_separate_from_inherit() -> None:
    g = graph(roles=[*ROLES, role("noinherit", inherit=False, createdb=True)])
    assert g.attributes["noinherit"] == RoleAttributes(
        superuser=False, createrole=False, createdb=True, replication=False, bypassrls=False,
        canlogin=False,
    )  # fmt: skip
    assert g.inherit["noinherit"] is False
    assert "inherit" not in vars(g.attributes["noinherit"])


# ---------------------------------------------------------------- strict server cross-check (R5)


def test_agreeing_server_rows_are_accepted() -> None:
    g = graph([edge("hook_owner", "anon", inherit=False)])
    verified = verified_capabilities(g, server_rows(g, ["hook_owner"]), ["hook_owner"])
    assert verified[("anon", "hook_owner")] == Capabilities(True, False, True, False)


@pytest.mark.parametrize("column", CAPABILITY_COLUMNS)
def test_any_server_model_disagreement_is_refused(column: str) -> None:
    g = graph([edge("hook_owner", "anon", inherit=False, set_=False)])
    rows = server_rows(g, ["hook_owner"])
    target = next(r for r in rows if (r["from_role"], r["to_role"]) == ("anon", "hook_owner"))
    target[column] = not target[column]
    with pytest.raises(RoleGraphError, match="disagree on anon -> hook_owner"):
        verified_capabilities(g, rows, ["hook_owner"])


def test_cache_drift_after_the_snapshot_is_a_disagreement() -> None:
    """A role change seen only by the server functions (system caches), not by the snapshot."""
    g = graph()
    rows = server_rows(graph([edge("hook_owner", "anon")]), ["hook_owner"])
    with pytest.raises(RoleGraphError, match="disagree"):
        verified_capabilities(g, rows, ["hook_owner"])


@pytest.mark.parametrize("change", ["drop", "extra", "duplicate", "null", "unknown"])
def test_incomplete_or_unexpected_server_rows_are_refused(change: str) -> None:
    g = graph()
    rows = server_rows(g, ["hook_owner"])
    if change == "drop":
        rows.pop()
    elif change == "extra":
        rows.append(
            {"from_role": "anon", "to_role": "ghost", **dict.fromkeys(CAPABILITY_COLUMNS, False)}
        )
    elif change == "duplicate":
        rows.append(dict(rows[0]))
    elif change == "null":
        rows[0]["can_set"] = None
    else:
        rows[0]["from_role"] = "unknown (OID=77)"
    with pytest.raises(RoleGraphError):
        verified_capabilities(g, rows, ["hook_owner"])


def test_target_missing_from_the_snapshot_is_refused() -> None:
    with pytest.raises(RoleGraphError, match="target role not in the role snapshot"):
        verified_capabilities(graph(), [], ["ghost"])


# ---------------------------------------------------------------- R4: attributes are not inherited


def _observed(
    edges: Sequence[dict[str, Any]], name: str, roles: Sequence[dict[str, Any]] = ROLES
) -> Any:
    g = graph(edges, roles)
    verified = verified_capabilities(g, server_rows(g, [name]), [name])
    return observed_role(g, verified, name)


@pytest.mark.parametrize(
    "special", ["supabase_admin", "rls_bypass", "creator"]
)  # SUPERUSER, BYPASSRLS, CREATEROLE held by the inherited role
def test_special_attributes_of_inherited_roles_are_not_conferred(special: str) -> None:
    owner = _observed([edge(special, "hook_owner")], "hook_owner")
    assert owner.attributes == RoleAttributes(**ALL_FALSE)
    assert special in (owner.inherited_roles or ())


@pytest.mark.parametrize("attribute", ["superuser", "bypassrls", "createrole", "createdb",
                                       "replication", "canlogin"])  # fmt: skip
def test_direct_attributes_of_the_owner_are_recorded(attribute: str) -> None:
    roles = [
        *[r for r in ROLES if r["role_name"] != "hook_owner"],
        role("hook_owner", **{attribute: True}),
    ]
    owner = _observed([], "hook_owner", roles)
    assert getattr(owner.attributes, attribute) is True


def test_set_only_reach_is_evidence_not_inherited_authority() -> None:
    owner = _observed([edge("supabase_admin", "hook_owner", inherit=False)], "hook_owner")
    assert owner.attributes.superuser is False
    assert owner.inherited_roles == ()
    assert owner.set_reachable_roles == ("supabase_admin",)


def test_superuser_owner_has_no_enumerated_reach() -> None:
    owner = _observed([], "supabase_admin")
    assert owner.attributes.superuser is True
    assert owner.inherited_roles is None and owner.set_reachable_roles is None


def test_controllers_include_superusers_and_every_inherit_set_admin_path() -> None:
    owner = _observed(
        [
            edge("hook_owner", "anon", inherit=False),  # SET-only
            edge("hook_owner", "authenticated", inherit=False, set_=False),  # member only
            edge(
                "hook_owner", "creator", inherit=False, set_=False, admin=True
            ),  # CREATEROLE+ADMIN
        ],
        "hook_owner",
    )
    by_role = {c.role: c for c in owner.controllers}
    assert set(by_role) == {"anon", "creator", "supabase_admin"}
    # SET ROLE to the owner also gives its privileges (after SET ROLE), never by inheritance.
    assert by_role["anon"].can_set and by_role["anon"].has_privileges
    assert by_role["creator"].createrole and by_role["creator"].can_administer
    assert by_role["supabase_admin"].superuser


# ---------------------------------------------------------------- determinism (R6)


def test_row_order_does_not_change_the_representation() -> None:
    edges = [
        edge("hook_owner", "anon", inherit=False),
        edge("mid", "authenticated"),
        edge("hook_owner", "mid", set_=False),
        edge("hook_owner", "anon", grantor="supabase_admin", set_=False),
    ]
    g = graph(edges)
    rows = server_rows(g, ["hook_owner"])
    reference = observed_role(g, verified_capabilities(g, rows, ["hook_owner"]), "hook_owner")
    roles = [c.role for c in reference.controllers]
    assert len(roles) > 1 and roles == sorted(roles)  # canonical order
    for seed in range(5):
        rng = random.Random(seed)  # noqa: S311 - deterministic test shuffling, not security
        roles_s, edges_s, rows_s = list(ROLES), list(edges), [dict(r) for r in rows]
        for items in (roles_s, edges_s, rows_s):
            rng.shuffle(items)
        g2 = build_graph(roles_s, edges_s, OWNER_ROWS)
        assert graph_digest(g2) == graph_digest(g)
        observed = observed_role(
            g2, verified_capabilities(g2, rows_s, ["hook_owner"]), "hook_owner"
        )
        assert observed == reference
        assert canonical_digest(observed) == canonical_digest(reference)


def test_a_logical_change_changes_the_digest() -> None:
    assert graph_digest(graph([edge("hook_owner", "anon")])) != graph_digest(graph())


# ---------------------------------------------------------------- effective EXECUTE (R3)


def executor_rows(g: RoleGraph, grantees: Sequence[str], args: str = "") -> list[dict[str, Any]]:
    named = [x for x in grantees if x != "PUBLIC"]
    return [
        {
            "identity_arguments": args,
            "role_name": r,
            "inherited_execute": g.attributes[r].superuser
            or "PUBLIC" in grantees
            or any(model_capabilities(g, r, x).can_inherit for x in named),
            "set_to_grantee": any(model_capabilities(g, r, x).can_set for x in named),
        }
        for r in sorted(g.attributes)
    ]


def _executors(g: RoleGraph, grantees: Sequence[str]) -> tuple[str, ...]:
    facts = verified_executors(g, executor_rows(g, grantees), grantees, "")
    return effective_executors(facts, authorities(g, verified_capabilities(g, server_rows(g))))


def test_public_execute_reaches_every_role() -> None:
    g = graph()
    assert _executors(g, ["PUBLIC", "hook_owner"]) == tuple(sorted(g.attributes))


def test_direct_inherited_set_and_superuser_executors() -> None:
    g = graph([edge("hook_owner", "mid"), edge("hook_owner", "anon", inherit=False)])
    assert _executors(g, ["hook_owner"]) == ("anon", "hook_owner", "mid", "supabase_admin")


def test_set_then_inherit_reaches_execute() -> None:
    """Mixed path: anon may SET ROLE to mid2, which inherits from the grantee hook_owner."""
    g = graph([edge("mid2", "anon", inherit=False), edge("hook_owner", "mid2", set_=False)])
    facts = verified_executors(g, executor_rows(g, ["hook_owner"]), ["hook_owner"], "")
    assert not facts["anon"].inherited_execute and not facts["anon"].set_to_grantee
    assert "anon" in _executors(g, ["hook_owner"])


@pytest.mark.parametrize("change", ["flip_inherit", "flip_set", "drop", "duplicate", "signature",
                                    "null", "unknown_grantee"])  # fmt: skip
def test_executor_disagreement_or_incompleteness_is_refused(change: str) -> None:
    g = graph([edge("hook_owner", "anon", inherit=False)])
    grantees = ["hook_owner"]
    rows = executor_rows(g, grantees)
    anon = next(r for r in rows if r["role_name"] == "anon")
    if change == "flip_inherit":
        anon["inherited_execute"] = not anon["inherited_execute"]
    elif change == "flip_set":
        anon["set_to_grantee"] = not anon["set_to_grantee"]
    elif change == "drop":
        rows.remove(anon)
    elif change == "duplicate":
        rows.append(dict(anon))
    elif change == "signature":
        anon["identity_arguments"] = "integer"
    elif change == "null":
        anon["inherited_execute"] = None
    else:
        grantees = ["ghost"]
    with pytest.raises(RoleGraphError):
        verified_executors(g, rows, grantees, "")


# ---------------------------------------------------------------- superuser source (REL_17_STABLE)

ALL_TRUE = {"is_member": True, "can_inherit": True, "can_set": True, "can_admin": True}


def _verified(edges: Sequence[dict[str, Any]] = (), roles: Sequence[dict[str, Any]] = ROLES) -> Any:
    g = graph(edges, roles)
    return g, verified_capabilities(g, server_rows(g))


def test_superuser_source_has_all_four_capabilities_against_every_other_role() -> None:
    g = graph()
    for target in sorted(g.attributes):
        if target == "supabase_admin":
            continue
        c = model_capabilities(g, "supabase_admin", target)
        assert (c.is_member, c.can_inherit, c.can_set, c.can_admin) == (True, True, True, True), (
            target
        )


def test_superuser_source_rows_must_be_all_true_on_the_server() -> None:
    g = graph()
    rows = server_rows(g)
    row = next(r for r in rows if (r["from_role"], r["to_role"]) == ("supabase_admin", "anon"))
    assert {k: row[k] for k in ALL_TRUE} == ALL_TRUE
    for column in CAPABILITY_COLUMNS:
        changed = [dict(r) for r in rows]
        target = next(
            r for r in changed if (r["from_role"], r["to_role"]) == ("supabase_admin", "anon")
        )
        target[column] = False
        with pytest.raises(RoleGraphError, match="disagree on supabase_admin -> anon"):
            verified_capabilities(g, changed)


def test_inheriting_from_a_superuser_does_not_confer_superuser_capabilities() -> None:
    g = graph([edge("supabase_admin", "anon", set_=False)])
    assert caps(g, "anon", "supabase_admin") == (True, True, False, False)
    assert caps(g, "anon", "victim") == (False, False, False, False)


# ---------------------------------------------------------------- M1: administered roles


def test_superuser_owner_administers_everything() -> None:
    g, verified = _verified()
    a = authority(g, verified, "supabase_admin")
    assert a.administered is None and a.session_administered is None and a.via_superuser == ()


def test_set_to_superuser_makes_session_administration_every_role() -> None:
    """Required case 1: SET ROLE to a superuser confers administration of every role."""
    edges = [edge("supabase_admin", "anon", inherit=False)]
    g, verified = _verified(edges)
    a = authority(g, verified, "anon")
    assert a.via_superuser == ("supabase_admin",)
    assert a.session_administered == frozenset(g.attributes)  # every role, anon included
    assert a.administered == frozenset()  # no SET ROLE inside SECURITY DEFINER
    # Server answers stay consistent: SET to the superuser, no ADMIN reported on other roles.
    assert verified[("anon", "supabase_admin")] == Capabilities(True, False, True, False)
    assert verified[("anon", "victim")] == Capabilities(False, False, False, False)


def test_inheriting_from_a_superuser_gives_only_its_explicit_admin_grants() -> None:
    """Required case 2: inheritance never confers superuser administration authority."""
    edges = [
        edge("supabase_admin", "anon", set_=False),
        edge("victim", "supabase_admin", admin=True),
    ]
    g, verified = _verified(edges)
    a = authority(g, verified, "anon")
    assert a.via_superuser == ()
    assert a.administered == frozenset({"victim"})
    assert a.session_administered == frozenset({"victim"})
    assert a.session_administered != frozenset(g.attributes)
    assert "supabase_admin" in a.privileges and "supabase_admin" not in a.set_reachable


@pytest.mark.parametrize("scenario", ["set", "inherit"])
def test_full_matrix_cross_check_holds_in_both_superuser_scenarios(scenario: str) -> None:
    """Required case 3: the server rows agree with the model; altered rows are refused."""
    edges = (
        [edge("supabase_admin", "anon", inherit=False)]
        if scenario == "set"
        else [edge("supabase_admin", "anon", set_=False)]
    )
    g = graph(edges)
    rows = server_rows(g)
    authorities(g, verified_capabilities(g, rows))  # consistent: nothing raised
    flipped = [dict(r) for r in rows]
    pair = next(r for r in flipped if (r["from_role"], r["to_role"]) == ("anon", "supabase_admin"))
    pair["can_set"] = not pair["can_set"]
    with pytest.raises(RoleGraphError, match="disagree on anon -> supabase_admin"):
        verified_capabilities(g, flipped)
    demoted = [r if r["role_name"] != "supabase_admin" else role("supabase_admin") for r in ROLES]
    with pytest.raises(RoleGraphError, match="disagree"):
        verified_capabilities(graph(edges, demoted), rows)


def test_unjustified_or_partial_superuser_administration_is_refused() -> None:
    edges = [edge("supabase_admin", "anon", inherit=False)]
    g, verified = _verified(edges)
    everything = frozenset(g.attributes)
    with pytest.raises(RoleGraphError, match="not justified"):
        check_admin_sets(g, verified, "anon", frozenset(), everything, ("authenticated",))
    with pytest.raises(RoleGraphError, match="not every role"):
        check_admin_sets(
            g, verified, "anon", frozenset(), frozenset({"victim"}), ("supabase_admin",)
        )


def test_admin_sets_beyond_the_server_answers_are_refused() -> None:
    g, verified = _verified()
    with pytest.raises(RoleGraphError, match="administered roles of anon exceed"):
        check_admin_sets(g, verified, "anon", frozenset({"victim"}), frozenset(), ())
    with pytest.raises(RoleGraphError, match="session-administered roles of anon exceed"):
        check_admin_sets(g, verified, "anon", frozenset(), frozenset({"victim"}), ())


@pytest.mark.parametrize(
    ("edges", "administered", "session", "admin_membership"),
    [
        # direct ADMIN
        ([edge("victim", "hook_owner", inherit=False, set_=False, admin=True)],
         {"victim"}, {"victim"}, {"victim"}),
        # ADMIN held by a role the owner inherits from
        ([edge("mid", "hook_owner", set_=False), edge("victim", "mid", admin=True)],
         {"victim"}, {"victim"}, {"victim"}),
        # ADMIN only through plain membership (no INHERIT, no SET): reported, not usable
        ([edge("mid", "hook_owner", inherit=False, set_=False), edge("victim", "mid", admin=True)],
         set(), set(), {"victim"}),
        # SET then inherit: usable only after SET ROLE
        ([edge("mid", "hook_owner", inherit=False), edge("mid2", "mid", set_=False),
          edge("victim", "mid2", admin=True)],
         set(), {"victim"}, {"victim"}),
        # several grantors, ADMIN on only one
        ([edge("victim", "hook_owner", grantor="postgres", inherit=False, set_=False),
          edge("victim", "hook_owner", grantor="supabase_admin", inherit=False, set_=False,
               admin=True)],
         {"victim"}, {"victim"}, {"victim"}),
    ],
)  # fmt: skip
def test_administered_role_sets(
    edges: list[dict[str, Any]], administered: set[str], session: set[str],
    admin_membership: set[str],
) -> None:  # fmt: skip
    g, verified = _verified(edges)
    a = authority(g, verified, "hook_owner")
    assert a.administered == frozenset(administered)
    assert a.session_administered == frozenset(session)
    assert a.admin_membership >= frozenset(admin_membership)
    assert "hook_owner" not in (a.administered or frozenset()) | (
        a.session_administered or frozenset()
    )
    observed = observed_role(g, verified, "hook_owner")
    assert observed.administered_roles == tuple(sorted(administered))
    assert observed.session_administered_roles == tuple(sorted(session))


def test_admin_direct_reads_only_admin_grants() -> None:
    g = graph([edge("victim", "anon", admin=True), edge("mid", "anon")])
    assert admin_direct(g, "anon") == frozenset({"victim"})


def test_gaining_admin_changes_the_owner_representation() -> None:
    g0, v0 = _verified()
    edges = [edge("victim", "hook_owner", inherit=False, set_=False, admin=True)]
    g1, v1 = _verified(edges)
    assert observed_role(g0, v0, "hook_owner") != observed_role(g1, v1, "hook_owner")


# ---------------------------------------------------------------- H1: mixed SET-then-inherit paths


def test_set_then_inherit_reaches_a_superusers_privileges() -> None:
    g, verified = _verified(
        [edge("mid", "anon", inherit=False), edge("supabase_admin", "mid", set_=False)]
    )
    a = authority(g, verified, "anon")
    assert "supabase_admin" in a.privileges
    assert "supabase_admin" not in a.set_reachable and a.via_superuser == ()
