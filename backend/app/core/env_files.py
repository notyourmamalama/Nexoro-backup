# ruff: noqa: E501 - prose docstrings
"""Explicit selection of local environment files.

Nexoro never discovers env files by searching the current working directory. Every file is chosen
explicitly by *kind* and resolved against the backend directory (derived from this file's location,
never from the working directory):

- ``dev``  -> ``backend/.env``       (nexoro-dev; local development only)
- ``test`` -> ``backend/.env.test``  (nexoro-test; the only file database tests may read)
- ``staging`` -> ``backend/.env.staging`` (the dedicated staging project; never read as test or dev)

Values are read **literally**: ``${VAR}`` interpolation is disabled, so the shell environment can
never change a value read from a file (security review H1). Values are returned as a plain mapping
and never loaded into ``os.environ``.
"""

from collections.abc import Collection
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from dotenv.parser import parse_stream

EnvKind = Literal["dev", "test", "staging"]

BACKEND_DIR: Path = Path(__file__).resolve().parents[2]

_FILE_NAMES: dict[EnvKind, str] = {"dev": ".env", "test": ".env.test", "staging": ".env.staging"}

# Never an ``EnvKind``: nothing can select, load or connect with it. Only its project ref is ever read,
# to prove that another environment does not point at the same project.
PRODUCTION_FILE_NAME = ".env.production"

# Set to "1" (e.g. by the test suite) to stop the API's own settings from reading backend/.env.
DISABLE_DOTENV_VAR = "NEXORO_DISABLE_DOTENV"


class EnvFileMissingError(FileNotFoundError):
    """An explicitly selected env file does not exist. The message names the kind only."""


class EnvFileAmbiguousError(ValueError):
    """A required name is bound more than once in the selected file. The message names the key only."""


def env_file_path(kind: EnvKind, backend_dir: Path = BACKEND_DIR) -> Path:
    """Return the absolute path of the env file for ``kind``. Does not check that it exists."""
    return backend_dir / _FILE_NAMES[kind]


def _existing(kind: EnvKind, backend_dir: Path) -> Path:
    path = env_file_path(kind, backend_dir)
    if not path.is_file():
        raise EnvFileMissingError(
            f"Required env file for '{kind}' is missing: backend/{_FILE_NAMES[kind]}"
        )
    return path


def read_env_file(
    kind: EnvKind, backend_dir: Path = BACKEND_DIR, keys: Collection[str] | None = None
) -> dict[str, str]:
    """Read exactly one env file, selected by kind, literally. Never falls back to another file.

    With ``keys`` only those names are collected: no other value of the file (an application
    password, say) is ever held in memory by the caller. Parsing is the same as without ``keys``.
    """
    if keys is None:
        values = dotenv_values(_existing(kind, backend_dir), interpolate=False)
        return {key: (value or "").strip() for key, value in values.items()}
    wanted = frozenset(keys)
    selected: dict[str, str] = {}
    with _existing(kind, backend_dir).open(encoding="utf-8") as stream:
        for binding in parse_stream(stream):
            if binding.key in wanted:
                selected[binding.key] = (binding.value or "").strip()
    return selected


def read_env_value(kind: EnvKind, key: str, backend_dir: Path = BACKEND_DIR) -> str | None:
    """Return one literal value from one env file without retaining any other value.

    Used where only a non-secret value is needed (e.g. the dev project ref), so the file's secrets
    are never collected into a mapping in memory.
    """
    return read_value_at(_existing(kind, backend_dir), key)


def read_value_at(path: Path, key: str) -> str | None:
    """One literal value from the env file at ``path`` (the last binding wins), or None."""
    found: str | None = None
    with path.open(encoding="utf-8") as stream:
        for binding in parse_stream(stream):
            if binding.key == key:
                found = (binding.value or "").strip()
    return found


def read_env_file_unambiguous(
    kind: EnvKind, backend_dir: Path, keys: Collection[str]
) -> dict[str, str]:
    """Like ``read_env_file`` with ``keys``, but a name bound twice is an error, not "the last one wins":
    two different database URLs in one file must never be resolved silently."""
    wanted = frozenset(keys)
    selected: dict[str, str] = {}
    with _existing(kind, backend_dir).open(encoding="utf-8") as stream:
        for binding in parse_stream(stream):
            if binding.key in wanted:
                if binding.key in selected:
                    raise EnvFileAmbiguousError(
                        f"{binding.key} is set more than once in backend/{_FILE_NAMES[kind]}"
                    )
                selected[binding.key] = (binding.value or "").strip()
    return selected
