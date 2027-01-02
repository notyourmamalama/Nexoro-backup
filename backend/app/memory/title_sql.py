"""Migration ``ch1_0001``: the application may change a chat's name (S9-T04).

``mem1_0001`` lets it set the name only when the chat is created. Row security and the check on the
length stay as they are; who may rename is decided in ``MemoryService``. Rollback takes the right
away and keeps the names."""

from typing import Final

from app.admin.notice_sql import REVISION as PREVIOUS_REVISION
from app.db.bootstrap_sql import FORBIDDEN_IN_PARAMETERLESS_SQL, Statement
from app.db.names import APP_ROLE, OWNER_ROLE
from app.db.principal_sql import _as, _s
from app.memory.sql import CONVERSATIONS

REVISION: Final = "ch1_0001"
DOWN_REVISION: Final = PREVIOUS_REVISION


def upgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        _s(
            "chats: the name can change",
            f"GRANT UPDATE (title) ON TABLE {CONVERSATIONS} TO {APP_ROLE}",
        ),
    )


def downgrade_statements() -> list[Statement]:
    return _as(
        OWNER_ROLE,
        _s(
            "chats: the name is fixed again",
            f"REVOKE UPDATE (title) ON TABLE {CONVERSATIONS} FROM {APP_ROLE}",
        ),
    )


for _statement in (*upgrade_statements(), *downgrade_statements()):
    if any(ch in _statement.sql for ch in FORBIDDEN_IN_PARAMETERLESS_SQL):
        raise ValueError(f"unsafe character in migration SQL: {_statement.label}")
