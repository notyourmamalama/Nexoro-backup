"""Skill contracts: JSON Schema (draft 2020-12) accepted or refused, offline."""

from typing import Any

import pytest

from app.skills.contracts import MAX_CONTRACT_BYTES, MAX_DEPTH, InvalidContractError, check_contract

OBJECT = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}


def test_a_valid_object_schema_is_accepted_unchanged() -> None:
    assert check_contract(OBJECT) == OBJECT


def test_local_references_and_definitions_are_accepted() -> None:
    schema = {
        "type": "object",
        "$defs": {"id": {"type": "string", "minLength": 1}},
        "properties": {"a": {"$ref": "#/$defs/id"}, "b": {"$dynamicRef": "#node"}},
    }
    assert check_contract(schema) == schema


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"q": {"type": "strin"}}},  # not a JSON Schema type
        {"type": "object", "minProperties": "many"},  # wrong keyword value
        {"type": "object", "required": "q"},
        {"type": "object", "properties": []},
        {"type": ["object", "null"]},  # the root must be exactly an object
        {"type": "array"},
        {"properties": {"q": {"type": "string"}}},  # no root type
        {},
        {"type": "object", "x": float("nan")},  # not plain JSON
        {"type": "object", "x": object()},
    ],
)
def test_malformed_or_non_object_contracts_are_refused(schema: dict[str, Any]) -> None:
    with pytest.raises(InvalidContractError):
        check_contract(schema)


@pytest.mark.parametrize(
    "ref", ["http://evil.example/schema", "https://x/y#/a", "file:///etc/passwd", "other.json", ""]
)
def test_a_reference_that_leaves_the_document_is_refused(ref: str) -> None:
    for key in ("$ref", "$dynamicRef"):
        with pytest.raises(InvalidContractError, match="reference itself"):
            check_contract({"type": "object", "properties": {"x": {key: ref}}})
    with pytest.raises(InvalidContractError):
        check_contract({"type": "object", "allOf": [{"$ref": ref}]})  # also inside a list


def test_a_non_string_reference_is_refused() -> None:
    with pytest.raises(InvalidContractError):
        check_contract({"type": "object", "properties": {"x": {"$ref": 5}}})


def test_size_and_depth_are_bounded() -> None:
    big = {"type": "object", "description": "x" * MAX_CONTRACT_BYTES}
    with pytest.raises(InvalidContractError, match="limited to"):
        check_contract(big)
    deep: dict[str, Any] = {"type": "string"}
    for _ in range(MAX_DEPTH):
        deep = {"type": "object", "properties": {"a": deep}}
    with pytest.raises(InvalidContractError, match="nesting"):
        check_contract(deep)


def test_errors_never_echo_the_schema() -> None:
    secret = "do-not-leak-this-value"
    with pytest.raises(InvalidContractError) as caught:
        check_contract({"type": "object", "properties": {secret: {"type": "strin"}}})
    assert secret not in str(caught.value)
