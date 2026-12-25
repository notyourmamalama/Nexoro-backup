"""Staging's DDL-hook approvals (S8-T04). Data only, like ``ddl_hook_policy`` (the test policy).

Why a second module. The test policy holds one approved ``definition_sha256`` per hook function.
Staging's Supabase hook functions are newer than the ones approved on nexoro-test, so one shared
policy could satisfy only one of the two projects. The environment is chosen explicitly
(``app.db.approval_records.validated_policy(env)``) and is never inferred. ``ddl_hook_policy``
itself is unchanged.

Fail-closed defaults. Approvals are added only by a reviewed commit that follows the hook approval
procedure in ``docs/DECISIONS.md`` (independent definition read, three-way hash comparison, a
different approver), backed by records under the ``staging-`` anchors. Until then these are empty
and the staging gate stays BLOCKED. The generator (``hook_policy_gen --target staging``) writes
the entries; nothing here is created from discovered live data.

The R7 Supabase-facts record states supautils behaviour, not a project, so staging reuses the test
record by reference (same anchor, same ``DECISIONS.md`` record).
"""

from typing import Final

from app.db import ddl_hook_policy as _test
from app.db.ddl_hook_policy import (
    ApprovedFunction,
    ApprovedTrigger,
    FindingDisposition,
    SupabaseFactsRecord,
)

ANCHOR_PREFIX: Final = "staging-"

# The six event triggers observed on staging on 2026-12-25. ``ensure_rls`` and
# ``public.rls_auto_enable`` are not installed there; if either appears it is unapproved and blocks.
EXPECTED_TRIGGERS: Final = frozenset(
    {
        "issue_graphql_placeholder",
        "issue_pg_cron_access",
        "issue_pg_graphql_access",
        "issue_pg_net_access",
        "pgrst_ddl_watch",
        "pgrst_drop_watch",
    }
)

APPROVED_EVENT_TRIGGERS: Final[tuple[ApprovedTrigger, ...]] = ()
APPROVED_RLS_AUTO_ENABLE: Final[ApprovedFunction | None] = None
SUPABASE_EVENT_TRIGGER_FACTS: Final[SupabaseFactsRecord | None] = _test.SUPABASE_EVENT_TRIGGER_FACTS
APPROVED_FINDING_DISPOSITIONS: Final[tuple[FindingDisposition, ...]] = ()
