# ruff: noqa: E501 - long lines are prose and SQL text
"""A specialist's structured findings, checked against the documents it was given.

The specialist answers with JSON (claims, each with evidence of attachment id, page and an exact
quote). This module parses that, validates every reference against the real extraction through
``DocumentContext.check_references`` and returns text the Lead can rely on: each finding is marked
VERIFIED only when a reference resolves AND its quote is on that page; anything else is UNVERIFIED and
says why. Invented page numbers and attachment ids never survive; a reply that is not the requested
structure is kept as UNSTRUCTURED, never as a verified finding.
"""

import json
from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

from app.core.security.contracts import TenantPrincipal
from app.files.context import DocumentContext

MAX_FINDINGS: Final = 20
MAX_TEXT: Final = 600


def _json_object(text: str) -> dict[str, Any] | None:
    start = text.find("{")
    while start != -1:
        depth = 0
        for index in range(start, len(text)):
            depth += (text[index] == "{") - (text[index] == "}")
            if depth == 0:
                try:
                    loaded = json.loads(text[start : index + 1])
                except ValueError:
                    break
                return loaded if isinstance(loaded, dict) else None
        start = text.find("{", start + 1)
    return None


def _strings(value: Any) -> list[str]:
    return (
        [str(v)[:MAX_TEXT] for v in value if isinstance(v, str)][:MAX_FINDINGS]
        if isinstance(value, list)
        else []
    )


def review(
    context: DocumentContext,
    principal: TenantPrincipal,
    allowed: Sequence[UUID],
    reply: str,
    names: dict[str, str],
) -> tuple[str, dict[str, Any]]:
    """(text for the Lead, structured result persisted with the step)."""
    parsed = _json_object(reply)
    if parsed is None or not isinstance(parsed.get("findings"), list):
        text = (
            "UNSTRUCTURED RESULT: the specialist did not return findings with page references, so "
            "nothing below is verified against the document.\n" + reply[: MAX_TEXT * 3]
        )
        return text, {"verified": [], "unverified": [], "missing": [], "structured": False}
    verified: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    for finding in parsed["findings"][:MAX_FINDINGS]:
        if not isinstance(finding, dict) or not isinstance(finding.get("claim"), str):
            continue
        claim = finding["claim"][:MAX_TEXT]
        raw = [e for e in (finding.get("evidence") or []) if isinstance(e, dict)][:5]
        checked = context.check_references(principal, allowed, raw)
        good = [
            {"attachment_id": str(r.attachment_id), "page": r.page, "quote": e.get("quote")}
            for r, e in zip(checked, raw, strict=True)
            if r.valid and r.quote_found
        ]
        if good:
            verified.append({"claim": claim, "evidence": good})
        else:
            why = (
                "no reference that exists in the document"
                if not any(r.valid for r in checked)
                else "the quoted words were not found on the cited page"
            )
            unverified.append({"claim": claim, "reason": why})
    unverified += [
        {"claim": c, "reason": "stated without evidence"}
        for c in _strings(parsed.get("unverified"))
    ]
    missing = _strings(parsed.get("missing"))
    lines = ["Specialist findings, checked against the uploaded document(s):"]
    for item in verified:
        refs = "; ".join(
            f'{names.get(e["attachment_id"], "document")} p.{e["page"]} "{str(e["quote"])[:160]}"'
            for e in item["evidence"]
        )
        lines.append(f"- VERIFIED: {item['claim']} [{refs}]")
    for item in unverified:
        lines.append(f"- UNVERIFIED ({item['reason']}): {item['claim']}")
    for gap in missing:
        lines.append(f"- MISSING: {gap}")
    if not verified and not unverified and not missing:
        lines.append("- (no findings were returned)")
    return "\n".join(lines), {
        "verified": verified,
        "unverified": unverified,
        "missing": missing,
        "structured": True,
    }
