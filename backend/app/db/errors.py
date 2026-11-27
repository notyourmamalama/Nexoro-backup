"""Exceptions for database configuration.

Messages name the offending *setting* and the *rule* that failed. They never contain values, so a
connection string, password or key cannot leak through an exception message or traceback.
Callers raise these with ``from None`` to drop any chained exception that might hold a value.
"""


class DatabaseConfigError(ValueError):
    """Invalid or unsafe database configuration."""


class StagingIsolationError(RuntimeError):
    """A staging database operation refused: the target is not provably the dedicated staging
    project (missing, ambiguous or colliding configuration). Messages never contain values."""


class TestIsolationError(RuntimeError):
    """Database tests refused: the configuration is not provably the isolated test project."""

    __test__ = False  # not a pytest test class
