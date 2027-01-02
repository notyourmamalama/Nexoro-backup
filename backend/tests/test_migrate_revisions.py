# ruff: noqa: F811, S608
# F811: pytest fixtures imported from test_bootstrap_tool; S608: fixed SQL text in assertions.
"""Migration runner: revision discovery, ordering, selection and refusals (offline)."""

import io
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

import app.db.migrate as migrate
from app.core.env_files import BACKEND_DIR
from app.db.bootstrap import BootstrapError
from app.db.migrate import (
    BASE,
    HEAD,
    REVISIONS,
    apply,
    apply_statements,
    downgrade_path,
    main,
    render,
    rollback,
    rollback_statements,
    upgrade_path,
)
from tests.synthetic import TEST_REF
from tests.test_bootstrap_tool import (  # noqa: F401 - fixtures and fakes shared with that module
    FakeConn,
    FakeEngine,
    _factory,
    _hook_gate_passes,
    _no_network,
    _sql_executed,
    backend_dir,
)
from tests.test_migrate_runner import _never_built, apply_answers, rollback_answers

pytestmark = pytest.mark.registry

(
    DS1,
    TC1,
    AG1,
    SK1,
    MEM1,
    TSK1,
    CN1,
    CN2,
    TSK2,
    AP1,
    EV1,
    KN1,
    AV1,
    AV2,
    ST1,
    US1,
    SB1,
    TR1,
    CV1,
    BG1,
    CO1,
    AI1,
    IB1,
    RP1,
    CM1,
    BG2,
    FL1,
    DL1,
    DL2,
    CK1,
    PH1,
    RR1,
    RL1,
    AD1,
    AD2,
    AD3,
    AD4,
    AD5,
    AD6,
    AD7,
    AD8,
    AD9,
    AD10,
    AD11,
    AD12,
    RW1,
    DP1,
    DK1,
    PL1,
    TK1,
    EV2,
    PL2,
    WN1,
    TM1,
    AC1,
    NT1,
    CH1,
) = (
    "ds1_0001",
    "tc1_0001",
    "ag1_0001",
    "sk1_0001",
    "mem1_0001",
    "tsk1_0001",
    "cn1_0001",
    "cn2_0001",
    "tsk2_0001",
    "ap1_0001",
    "ev1_0001",
    "kn1_0001",
    "av1_0001",
    "av2_0001",
    "st1_0001",
    "us1_0001",
    "sb1_0001",
    "tr1_0001",
    "cv1_0001",
    "bg1_0001",
    "co1_0001",
    "ai1_0001",
    "ib1_0001",
    "rp1_0001",
    "cm1_0001",
    "bg2_0001",
    "fl1_0001",
    "dl1_0001",
    "dl2_0001",
    "ck1_0001",
    "ph1_0001",
    "rr1_0001",
    "rl1_0001",
    "ad1_0001",
    "ad2_0001",
    "ad3_0001",
    "ad4_0001",
    "ad5_0001",
    "ad6_0001",
    "ad7_0001",
    "ad8_0001",
    "ad9_0001",
    "ad10_0001",
    "ad11_0001",
    "ad12_0001",
    "rw1_0001",
    "dp1_0001",
    "dk1_0001",
    "pl1_0001",
    "tk1_0001",
    "ev2_0001",
    "pl2_0001",
    "wn1_0001",
    "tm1_0001",
    "ac1_0001",
    "nt1_0001",
    "ch1_0001",
)


def ids(path: list[Any]) -> list[str]:
    return [r.id for r in path]


# ------------------------------------------------------------------ discovery and ordering


def test_the_runner_knows_exactly_the_alembic_revisions_in_their_order() -> None:
    script = ScriptDirectory.from_config(
        Config(str(BACKEND_DIR / "alembic.ini"), stdout=io.StringIO())
    )
    oldest_first = [r.revision for r in reversed(list(script.walk_revisions()))]
    assert (
        [r.id for r in REVISIONS]
        == oldest_first
        == [
            DS1,
            TC1,
            AG1,
            SK1,
            MEM1,
            TSK1,
            CN1,
            CN2,
            TSK2,
            AP1,
            EV1,
            KN1,
            AV1,
            AV2,
            ST1,
            US1,
            SB1,
            TR1,
            CV1,
            BG1,
            CO1,
            AI1,
            IB1,
            RP1,
            CM1,
            BG2,
            FL1,
            DL1,
            DL2,
            CK1,
            PH1,
            RR1,
            RL1,
            AD1,
            AD2,
            AD3,
            AD4,
            AD5,
            AD6,
            AD7,
            AD8,
            AD9,
            AD10,
            AD11,
            AD12,
            RW1,
            DP1,
            DK1,
            PL1,
            TK1,
            EV2,
            PL2,
            WN1,
            TM1,
            AC1,
            NT1,
            CH1,
        ]
    )
    assert script.get_heads() == [HEAD] == [CH1]
    previous: str | None = None
    for revision in REVISIONS:  # each file's down_revision is the one before it
        assert script.get_revision(revision.id).down_revision == previous
        previous = revision.id


def creates(statements: list[Any]) -> set[str]:
    """The statements that introduce objects (CREATE, or ADD COLUMN): role switches and temporary
    grants legitimately repeat."""
    return {s.sql for s in statements if s.sql.startswith("CREATE ") or " ADD COLUMN " in s.sql}


def test_every_revision_has_its_own_nonempty_reviewed_statements() -> None:
    seen: set[str] = set()
    for revision in REVISIONS:
        own = creates(revision.upgrade())
        # av2 backfills, ck1 and tk1 widen checks, rl1 and ch1 add a grant: own statements only
        assert (
            (own or revision.id in (AV2, CK1, RL1, TK1, CH1))
            and revision.upgrade()
            and revision.downgrade()
        )
        assert not seen & own
        seen |= own


# ------------------------------------------------------------------ selection


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (
            BASE,
            HEAD,
            [
                DS1,
                TC1,
                AG1,
                SK1,
                MEM1,
                TSK1,
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (BASE, DS1, [DS1]),
        (
            DS1,
            HEAD,
            [
                TC1,
                AG1,
                SK1,
                MEM1,
                TSK1,
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            AG1,
            HEAD,
            [
                SK1,
                MEM1,
                TSK1,
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            SK1,
            HEAD,
            [
                MEM1,
                TSK1,
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            MEM1,
            HEAD,
            [
                TSK1,
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            TSK1,
            HEAD,
            [
                CN1,
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            CN1,
            HEAD,
            [
                CN2,
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            CN2,
            HEAD,
            [
                TSK2,
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],  # fmt: skip
        ),
        (
            TSK2,
            HEAD,
            [
                AP1,
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            AP1,
            HEAD,
            [
                EV1,
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (
            EV1,
            HEAD,
            [
                KN1,
                AV1,
                AV2,
                ST1,
                US1,
                SB1,
                TR1,
                CV1,
                BG1,
                CO1,
                AI1,
                IB1,
                RP1,
                CM1,
                BG2,
                FL1,
                DL1,
                DL2,
                CK1,
                PH1,
                RR1,
                RL1,
                AD1,
                AD2,
                AD3,
                AD4,
                AD5,
                AD6,
                AD7,
                AD8,
                AD9,
                AD10,
                AD11,
                AD12,
                RW1,
                DP1,
                DK1,
                PL1,
                TK1,
                EV2,
                PL2,
                WN1,
                TM1,
                AC1,
                NT1,
                CH1,
            ],
        ),
        (DS1, TC1, [TC1]),
        (TC1, AG1, [AG1]),
    ],
)
def test_upgrade_selects_the_revisions_after_the_start_up_to_the_target(
    start: str, end: str, expected: list[str]
) -> None:
    assert ids(upgrade_path(start, end)) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [(DS1, DS1), (TC1, DS1), (HEAD, BASE), (BASE, BASE), (BASE, "nope"), ("nope", HEAD), (AG1, "")],
)
def test_upgrade_refuses_an_unknown_same_or_backwards_selection(start: str, end: str) -> None:
    with pytest.raises(BootstrapError, match="Refusing"):
        upgrade_path(start, end)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (HEAD, None, [CH1]),
        (EV1, None, [EV1]),
        (AP1, None, [AP1]),  # the default is one step
        (TSK2, None, [TSK2]),
        (CN2, None, [CN2]),
        (CN1, None, [CN1]),
        (TSK1, None, [TSK1]),
        (MEM1, None, [MEM1]),
        (SK1, None, [SK1]),
        (AG1, None, [AG1]),
        (TC1, None, [TC1]),
        (DS1, None, [DS1]),
        (
            HEAD,
            TC1,
            [
                CH1,
                NT1,
                AC1,
                TM1,
                WN1,
                PL2,
                EV2,
                TK1,
                PL1,
                DK1,
                DP1,
                RW1,
                AD12,
                AD11,
                AD10,
                AD9,
                AD8,
                AD7,
                AD6,
                AD5,
                AD4,
                AD3,
                AD2,
                AD1,
                RL1,
                RR1,
                PH1,
                CK1,
                DL2,
                DL1,
                FL1,
                BG2,
                CM1,
                RP1,
                IB1,
                AI1,
                CO1,
                BG1,
                CV1,
                TR1,
                SB1,
                US1,
                ST1,
                AV2,
                AV1,
                KN1,
                EV1,
                AP1,
                TSK2,
                CN2,
                CN1,
                TSK1,
                MEM1,
                SK1,
                AG1,
            ],
        ),
        (
            HEAD,
            DS1,
            [
                CH1,
                NT1,
                AC1,
                TM1,
                WN1,
                PL2,
                EV2,
                TK1,
                PL1,
                DK1,
                DP1,
                RW1,
                AD12,
                AD11,
                AD10,
                AD9,
                AD8,
                AD7,
                AD6,
                AD5,
                AD4,
                AD3,
                AD2,
                AD1,
                RL1,
                RR1,
                PH1,
                CK1,
                DL2,
                DL1,
                FL1,
                BG2,
                CM1,
                RP1,
                IB1,
                AI1,
                CO1,
                BG1,
                CV1,
                TR1,
                SB1,
                US1,
                ST1,
                AV2,
                AV1,
                KN1,
                EV1,
                AP1,
                TSK2,
                CN2,
                CN1,
                TSK1,
                MEM1,
                SK1,
                AG1,
                TC1,
            ],
        ),
        (
            HEAD,
            BASE,
            [
                CH1,
                NT1,
                AC1,
                TM1,
                WN1,
                PL2,
                EV2,
                TK1,
                PL1,
                DK1,
                DP1,
                RW1,
                AD12,
                AD11,
                AD10,
                AD9,
                AD8,
                AD7,
                AD6,
                AD5,
                AD4,
                AD3,
                AD2,
                AD1,
                RL1,
                RR1,
                PH1,
                CK1,
                DL2,
                DL1,
                FL1,
                BG2,
                CM1,
                RP1,
                IB1,
                AI1,
                CO1,
                BG1,
                CV1,
                TR1,
                SB1,
                US1,
                ST1,
                AV2,
                AV1,
                KN1,
                EV1,
                AP1,
                TSK2,
                CN2,
                CN1,
                TSK1,
                MEM1,
                SK1,
                AG1,
                TC1,
                DS1,
            ],
        ),  # newest first
    ],
)
def test_downgrade_selects_newest_first_down_to_the_target(
    start: str, end: str | None, expected: list[str]
) -> None:
    assert ids(downgrade_path(start, end)) == expected


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (BASE, None),
        (BASE, BASE),
        (DS1, DS1),
        (DS1, TC1),
        (HEAD, "nope"),
        ("nope", None),
        (HEAD, HEAD),
    ],
)
def test_downgrade_refuses_base_unknown_same_or_forwards_selection(
    start: str, end: str | None
) -> None:
    with pytest.raises(BootstrapError, match="Refusing"):
        downgrade_path(start, end)


# ------------------------------------------------------------------ statements


def first_index(sql: list[str], prefix: str) -> int:
    return next(i for i, s in enumerate(sql) if s.startswith(prefix))


def test_a_fresh_apply_runs_all_three_in_order_and_records_the_head() -> None:
    sql = [s.sql for s in apply_statements()]
    ds1 = first_index(sql, "CREATE TABLE nexoro.users")
    tc1 = first_index(sql, "CREATE FUNCTION nexoro_sec.verified_tenant_claims()")
    ag1 = first_index(sql, "CREATE TABLE nexoro.agents")
    sk1 = first_index(sql, "CREATE TABLE nexoro.skills")
    mem1 = first_index(sql, "CREATE TABLE nexoro.memories")
    tsk1 = first_index(sql, "CREATE TABLE nexoro.tasks")
    cn1 = first_index(sql, "CREATE TABLE nexoro.connections")
    cn2 = first_index(sql, "CREATE TABLE nexoro.connection_agent_grants")
    ap1 = first_index(sql, "CREATE TABLE nexoro.approvals")
    ev1 = first_index(sql, "CREATE TABLE nexoro.task_evaluations")
    kn1 = first_index(sql, "CREATE TABLE nexoro.knowledge_sources")
    av1 = first_index(sql, "CREATE TABLE nexoro.agent_versions")
    av2 = first_index(sql, "INSERT INTO nexoro.agent_versions")
    st1 = first_index(sql, "CREATE TABLE nexoro.task_handovers")
    us1 = first_index(sql, "CREATE TABLE nexoro.usage_records")
    sb1 = first_index(sql, "CREATE TABLE nexoro.sandbox_executions")
    tr1 = first_index(sql, "ALTER TABLE nexoro.agent_versions ADD COLUMN tier text")
    cv1 = first_index(sql, "CREATE TABLE nexoro.conversation_events")
    bg1 = first_index(sql, "CREATE TABLE nexoro.token_budgets")
    co1 = first_index(sql, "ALTER TABLE nexoro.agents ADD COLUMN coordinator boolean")
    ai1 = first_index(sql, "CREATE TABLE nexoro.channels")
    ib1 = first_index(sql, "CREATE INDEX channel_events_pending_idx")
    rp1 = first_index(sql, "CREATE TABLE nexoro.reply_proposals")
    cm1 = first_index(sql, "CREATE TABLE nexoro.connection_events")
    bg2 = first_index(sql, "CREATE FUNCTION nexoro.platform_reserve_impl")
    assert (
        ds1
        < tc1
        < ag1
        < sk1
        < mem1
        < tsk1
        < cn1
        < cn2
        < ap1
        < ev1
        < kn1
        < av1
        < av2
        < st1
        < us1
        < sb1
        < tr1
        < cv1
        < bg1
        < co1
        < ai1
        < ib1
        < rp1
        < cm1
        < bg2
        < first_index(sql, "CREATE TABLE nexoro.files")
    )
    assert (
        sql[-2] == f"INSERT INTO nexoro_migrations.alembic_version (version_num) VALUES ('{CH1}')"
    )
    assert sum("CREATE TABLE nexoro_migrations.alembic_version" in s for s in sql) == 1


def test_an_upgrade_from_ds1_runs_only_the_new_revisions_and_moves_the_version_row() -> None:
    statements = apply_statements(DS1, HEAD)
    sql = [s.sql for s in statements]
    reviewed = [s.sql for r in REVISIONS[1:] for s in r.upgrade()]
    assert sql[0] == "SET LOCAL search_path = pg_catalog, pg_temp"  # M2 pin, then the revisions
    sql = sql[1:]
    assert sql[: len(reviewed)] == reviewed
    assert not creates(statements) & creates(REVISIONS[0].upgrade())  # nothing of DS-1 is re-run
    assert sql[len(reviewed) :] == [
        "SET LOCAL ROLE nexoro_owner",
        f"UPDATE nexoro_migrations.alembic_version SET version_num = '{CH1}' "
        f"WHERE version_num = '{DS1}'",
        "RESET ROLE",
    ]
    assert not any("CREATE TABLE nexoro_migrations" in s for s in sql)


def test_the_default_rollback_is_one_step_and_keeps_the_version_table() -> None:
    sql = [s.sql for s in rollback_statements()]
    assert sql[0] == "SET LOCAL search_path = pg_catalog, pg_temp"  # M2 pin, then the revision
    assert sql[1:][: len(REVISIONS[-1].downgrade())] == [s.sql for s in REVISIONS[-1].downgrade()]
    assert f"SET version_num = '{NT1}' WHERE version_num = '{CH1}'" in sql[-2]
    assert not any("DROP TABLE nexoro_migrations" in s for s in sql)


def test_a_full_rollback_runs_newest_first_and_drops_the_version_table_last() -> None:
    sql = [s.sql for s in rollback_statements(HEAD, BASE)]
    drop_grants = sql.index("DROP TABLE nexoro.connection_agent_grants")
    drop_connections = sql.index("DROP TABLE nexoro.connections")
    drop_tasks = sql.index("DROP TABLE nexoro.tasks")
    drop_memory = sql.index("DROP TABLE nexoro.memories")
    drop_skills = sql.index("DROP TABLE nexoro.agent_skills")
    drop_agents = sql.index("DROP TABLE nexoro.agents")
    drop_tenant = sql.index("DROP FUNCTION nexoro_sec.current_tenant_id()")
    drop_identity = sql.index("DROP TABLE nexoro.users")
    assert (
        drop_grants
        < drop_connections
        < drop_tasks
        < drop_memory
        < drop_skills
        < drop_agents
        < drop_tenant
        < drop_identity
    )
    assert sql[-2] == "DROP TABLE nexoro_migrations.alembic_version"


def test_render_follows_the_selection_and_reads_nothing() -> None:
    lines = render(DS1, HEAD)
    assert any("verified_tenant_claims" in line for line in lines)
    assert not any("CREATE TABLE nexoro.users" in line for line in lines)
    with pytest.raises(BootstrapError):
        render(HEAD, DS1)


# ----------------------------------------------------------- the runner against a fake database


def run(backend_dir: Path, conn: FakeConn, **kwargs: Any) -> int:
    return apply(
        confirm_ref=TEST_REF,
        backend_dir=backend_dir,
        engine_factory=_factory(FakeEngine(conn)),
        **kwargs,
    )


def test_an_upgrade_from_ds1_checks_the_recorded_revision_not_an_empty_database(
    backend_dir: Path,
) -> None:
    conn = FakeConn(rollback_answers())  # recorded ds1 and its objects present: the valid state
    count = run(backend_dir, conn, from_revision=DS1)
    assert count == len(apply_statements(DS1, HEAD)) and conn.events == ["begin", "commit"]
    ran = _sql_executed(conn)
    assert ran.index("SET LOCAL ROLE nexoro_owner") < ran.index(migrate.PRECHECK_VERSIONS)


@pytest.mark.parametrize(
    "overrides",
    [
        {"versions": [TC1]},  # already further on
        {"versions": []},
        {"versions": [DS1, TC1]},
        {"table_exists": False},
        {"roles": []},
    ],
)
def test_an_upgrade_refuses_when_the_recorded_revision_is_not_exactly_the_start(
    backend_dir: Path, overrides: dict[str, Any]
) -> None:
    conn = FakeConn(rollback_answers(**overrides))
    with pytest.raises(BootstrapError, match="recorded|not recorded|amended"):
        run(backend_dir, conn, from_revision=DS1)
    assert conn.events == ["begin", "rollback"]
    assert not any(s.startswith(("CREATE", "GRANT", "UPDATE")) for s in _sql_executed(conn))


def test_an_upgrade_refuses_when_ds1_is_recorded_but_the_schemas_are_empty(
    backend_dir: Path,
) -> None:
    conn = FakeConn(rollback_answers(objects=0, functions=0))  # version row says ds1; nothing there
    with pytest.raises(BootstrapError, match="recorded but the Nexoro schemas are empty"):
        run(backend_dir, conn, from_revision=DS1)
    assert conn.events == ["begin", "rollback"]
    assert not any(s.startswith(("CREATE", "GRANT", "UPDATE")) for s in _sql_executed(conn))


@pytest.mark.parametrize("state", [{"objects": 0, "functions": 2}, {"objects": 3, "functions": 0}])
def test_either_kind_of_object_is_enough_to_show_the_recorded_state_is_real(
    backend_dir: Path, state: dict[str, int]
) -> None:
    conn = FakeConn(rollback_answers(**state))
    assert run(backend_dir, conn, from_revision=DS1) == len(apply_statements(DS1, HEAD))


def test_a_fresh_apply_still_requires_empty_schemas(backend_dir: Path) -> None:
    conn = FakeConn(apply_answers(objects=3))
    with pytest.raises(BootstrapError, match="not empty"):
        run(backend_dir, conn)  # from base


def test_a_rollback_checks_the_recorded_revision_it_starts_from(backend_dir: Path) -> None:
    conn = FakeConn(rollback_answers(versions=[CH1]))
    count = rollback(
        confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_factory(FakeEngine(conn))
    )
    assert count == len(rollback_statements(CH1)) and conn.events == ["begin", "commit"]
    stale = FakeConn(rollback_answers(versions=[DS1]))  # database is at ds1, we claim head
    with pytest.raises(BootstrapError, match=f"not exactly {CH1}"):
        rollback(
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_factory(FakeEngine(stale)),
        )
    assert stale.events == ["begin", "rollback"]


@pytest.mark.parametrize(
    "selection",
    [
        {"from_revision": "nope"},
        {"to_revision": "nope"},
        {"from_revision": HEAD, "to_revision": DS1},
    ],
)
def test_an_invalid_selection_is_refused_before_any_engine_exists(
    backend_dir: Path, selection: dict[str, Any]
) -> None:
    with pytest.raises(BootstrapError, match="Refusing"):
        apply(
            confirm_ref=TEST_REF, backend_dir=backend_dir, engine_factory=_never_built, **selection
        )
    rollback_selection: dict[str, Any] = (
        {"from_revision": BASE} if not selection else {"to_revision": "nope"}
    )
    with pytest.raises(BootstrapError, match="Refusing"):
        rollback(
            confirm_ref=TEST_REF,
            backend_dir=backend_dir,
            engine_factory=_never_built,
            **rollback_selection,
        )


# ------------------------------------------------------------------ command line


def test_the_command_line_passes_the_selection_through(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[dict[str, Any]] = []

    def fake(**kw: Any) -> int:
        seen.append(kw)
        return 7

    monkeypatch.setattr(migrate, "apply", fake)
    monkeypatch.setattr(migrate, "rollback", fake)
    assert main(["apply", "--env", "test", "--confirm-ref", TEST_REF, "--from", DS1]) == 0
    assert main(["rollback", "--env", "test", "--confirm-ref", TEST_REF]) == 0
    assert main(["rollback", "--env", "test", "--confirm-ref", TEST_REF, "--to", BASE]) == 0
    assert [(k["from_revision"], k["to_revision"]) for k in seen] == [
        (DS1, HEAD),
        (HEAD, None),
        (HEAD, BASE),
    ]
    assert "applied to nexoro-test: 7 statements" in capsys.readouterr().out.splitlines()[0]


def test_the_command_line_refuses_an_unknown_revision_with_exit_code_2(
    backend_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["render", "--env", "test", "--from", "nope"]) == 2
    assert "ERROR: Refusing: not a known revision" in capsys.readouterr().out
