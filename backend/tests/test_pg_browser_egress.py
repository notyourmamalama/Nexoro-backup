# ruff: noqa: E501, F811
"""M2 S2 on a REAL PostgreSQL 17: the egress policy source is read from a stored connection's metadata,
only for the calling tenant, and ambiguity fails closed. No browser, no network, no provider."""

from uuid import uuid4

import pytest

from app.connectors.browser import BrowserProvider
from app.connectors.executor import ToolExecutor
from app.connectors.models import AuthType
from app.connectors.provider import ToolRegistry
from app.connectors.repository import NewConnection
from app.connectors.service import ConnectionService
from app.sandbox.context import ActiveSandboxes
from app.sandbox.egress import EgressPolicyError, resolve_policy
from tests.pg_support import principal_of
from tests.test_connectors_postgres import SEALED
from tests.test_pg_integration import Stack, fresh_cluster, pg_cluster, stack  # noqa: F401

pytestmark = pytest.mark.pgreal
PLATFORM = frozenset({"docs.example.com", "www.example.org"})


def executor(stack: Stack) -> ToolExecutor:
    registry = ToolRegistry([BrowserProvider()])
    connections = ConnectionService(stack.connectors, registry, None, agents=stack.agents)
    return ToolExecutor(
        stack.connectors, registry, connections, stack.agents, stack.skills, stack.tasks_repo,
        sandboxes=ActiveSandboxes(),
    )  # fmt: skip


def connect(stack: Stack, who: object, agent: object, domains: str | None) -> object:
    me = principal_of(who)  # type: ignore[arg-type]
    meta = {"allowed_domains": domains} if domains is not None else {}
    made = stack.connectors.insert_connection(
        me,
        NewConnection(uuid4(), "browser", "web", AuthType.API_KEY, ["browser.read"], metadata=meta),
        SEALED,
    )
    stack.connectors.add_grant(me, made.id, agent)  # type: ignore[arg-type]
    return made


def test_the_allowed_domains_come_from_the_stored_connection_and_resolve_to_a_policy(
    stack: Stack,
) -> None:
    who = stack.member()
    agent = stack.agent(who)
    task = stack.task(who, agent, scope=("browser.navigate",))
    made = connect(stack, who, agent, "docs.example.com, other.example.io")
    found = executor(stack).egress_source(principal_of(who), task)
    assert found == (made.id, "docs.example.com, other.example.io")  # type: ignore[attr-defined]
    assert resolve_policy(found[1], PLATFORM).hosts == ("docs.example.com",)


def test_no_connection_or_no_metadata_means_deny_all(stack: Stack) -> None:
    who = stack.member()
    agent = stack.agent(who)
    task = stack.task(who, agent, scope=("browser.navigate",))
    assert executor(stack).egress_source(principal_of(who), task) is None
    connect(stack, who, agent, None)
    [(_, raw)] = [executor(stack).egress_source(principal_of(who), task)]  # type: ignore[misc]
    assert raw is None and resolve_policy(raw, PLATFORM).hosts == ()


def test_another_tenants_connection_is_never_the_source(stack: Stack) -> None:
    a, b = stack.member(), stack.member()
    agent_a, agent_b = stack.agent(a), stack.agent(b)
    task_a = stack.task(a, agent_a, scope=("browser.navigate",))
    connect(stack, b, agent_b, "docs.example.com")  # tenant B's connection
    assert executor(stack).egress_source(principal_of(a), task_a) is None


def test_two_granted_connections_are_ambiguous_and_fail_closed(stack: Stack) -> None:
    who = stack.member()
    agent = stack.agent(who)
    task = stack.task(who, agent, scope=("browser.navigate",))
    connect(stack, who, agent, "docs.example.com")
    connect(stack, who, agent, "www.example.org")
    with pytest.raises(EgressPolicyError) as refused:
        executor(stack).egress_source(principal_of(who), task)
    assert refused.value.code == "egress_connection_ambiguous"
