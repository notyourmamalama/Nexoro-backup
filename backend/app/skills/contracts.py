"""Input and output contracts of a skill: JSON Schema (draft 2020-12), checked by ``jsonschema``.

Nexoro does not interpret schemas; it only refuses malformed ones, so a stored contract is always a
valid schema a later validator can load. Beyond the metaschema it enforces three limits:

- the root describes an object (``"type": "object"``): a skill takes and returns named fields;
- bounded size and nesting, so a contract cannot be used to exhaust memory or the stack;
- every ``$ref`` / ``$dynamicRef`` points inside the document (``#...``): a remote reference would
  make whoever validates later fetch a URL chosen by a tenant.
"""

import json
from typing import Any, Final

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

MAX_CONTRACT_BYTES: Final = 20_000
MAX_DEPTH: Final = 24
_LOCAL_REF_KEYS: Final = ("$ref", "$dynamicRef")


class InvalidContractError(ValueError):
    """The contract is not an acceptable JSON Schema. The message never echoes the schema."""


def _depth_and_refs(schema: Any) -> int:
    """Nesting depth, refusing non-local references. Iterative: no recursion limit to hit."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(schema, 1)]
    while stack:
        node, depth = stack.pop()
        deepest = max(deepest, depth)
        if depth > MAX_DEPTH:
            return depth
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _LOCAL_REF_KEYS and not (
                    isinstance(value, str) and value.startswith("#")
                ):
                    raise InvalidContractError("a contract may only reference itself ($ref '#...')")
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            stack.extend((item, depth + 1) for item in node)
    return deepest


def check_contract(schema: dict[str, Any]) -> dict[str, Any]:
    try:
        size = len(json.dumps(schema, separators=(",", ":"), allow_nan=False))
    except (TypeError, ValueError):
        raise InvalidContractError("a contract must be plain JSON") from None
    if size > MAX_CONTRACT_BYTES:
        raise InvalidContractError(f"a contract is limited to {MAX_CONTRACT_BYTES} bytes")
    if _depth_and_refs(schema) > MAX_DEPTH:
        raise InvalidContractError(f"a contract is limited to {MAX_DEPTH} levels of nesting")
    if schema.get("type") != "object":
        raise InvalidContractError('a contract must describe an object ("type": "object")')
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        raise InvalidContractError("not a valid JSON Schema (draft 2020-12)") from None
    return schema
