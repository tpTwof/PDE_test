"""Score manually labelled JSONL against the configured verifier with explicit external opt-in."""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Literal

from pydantic import Field

from backend.core.config import model_role, settings
from backend.core.schema import Schema
from backend.infrastructure.verifier import verify


class Case(Schema):
    question: str
    answer: str
    evidence: list[str] = Field(min_length=1)
    expected: Literal["supported", "contradicted", "insufficient"]


async def evaluate(cases: list[Case], *, allow_external: bool = False):
    if model_role("verifier").is_external and not (
        allow_external and settings.allow_external_query
    ):
        raise ValueError(
            "External verification requires --allow-external and ALLOW_EXTERNAL_QUERY=true"
        )
    if not cases:
        raise ValueError("Empty evaluation set")
    missed = rejected = unavailable = supported = unsupported = 0
    for case in cases:
        outcome = await verify(
            case.question, case.answer, case.evidence, external_authorized=allow_external
        )
        if outcome in {"unavailable", "invalid", "rate_limited"}:
            unavailable += 1
        elif case.expected == "supported":
            supported += 1
            rejected += outcome != "supported"
        else:
            unsupported += 1
            missed += outcome == "supported"
    return {
        "cases": len(cases),
        "false_accept_rate": missed / unsupported if unsupported else None,
        "false_reject_rate": rejected / supported if supported else None,
        "unavailable_rate": unavailable / len(cases),
        "supported_evaluated": supported,
        "unsupported_evaluated": unsupported,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument(
        "--allow-external", action="store_true", help="Only for authorized datasets"
    )
    args = parser.parse_args()
    path = args.dataset
    rows = [
        Case.model_validate_json(line)
        for line in path.read_text("utf8").splitlines()
        if line.strip()
    ]
    print(json.dumps(asyncio.run(evaluate(rows, allow_external=args.allow_external)), indent=2))
