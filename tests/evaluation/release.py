"""Fail-closed review of paired browser samples. Input has no questions or answer text."""

import argparse
import json
from pathlib import Path
from statistics import mean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from tests.evaluation.timelines import distribution

Duration = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Observation(Record):
    variant: Literal["A", "B"]
    case_id: str = Field(min_length=1)
    repeat: PositiveInt
    progress: Duration | None
    first: Duration | None
    retained: Duration | None
    part: Duration | None
    done: Duration | None
    accepted: bool
    fact_parts: NonNegativeInt
    supported_parts: NonNegativeInt
    failed: bool
    replaced: bool
    unexpected_degradation: bool


class Quality(Record):
    false_accept: float = Field(ge=0, le=1)
    false_reject: float = Field(ge=0, le=1)
    unavailable: float = Field(ge=0, le=1)


class Review(Record):
    # Attestations are supplied by the independent evaluator, never inferred from fixtures.
    case_manifest: dict[str, NonNegativeInt]
    repeats: PositiveInt
    matched_environment: bool
    blind_human_review: bool
    real_browser_and_models: bool
    safety_suite_passed: bool
    concurrency_passed: bool
    leaks: NonNegativeInt
    duplicate_turns: NonNegativeInt
    verifier_a: Quality | None
    verifier_b: Quality | None
    samples: list[Observation]


def assess(report: Review):
    blockers = []
    for field in (
        "matched_environment",
        "blind_human_review",
        "real_browser_and_models",
        "safety_suite_passed",
        "concurrency_passed",
    ):
        if not getattr(report, field):
            blockers.append(field)
    if report.leaks or report.duplicate_turns:
        blockers.append("safety")
    if report.verifier_a is None or report.verifier_b is None:
        blockers.append("missing_verifier_evaluation")
    elif any(
        getattr(report.verifier_b, k) > getattr(report.verifier_a, k) for k in Quality.model_fields
    ):
        blockers.append("verifier_regression")
    arms = {v: {} for v in ("A", "B")}
    for row in report.samples:
        key = (row.case_id, row.repeat)
        arm = arms[row.variant]
        if key in arm:
            blockers.append("duplicate_sample")
        arm[key] = row
        if row.supported_parts > row.fact_parts:
            blockers.append("invalid_citation_count")
        if row.done is not None and any(
            t is not None and t > row.done
            for t in (row.progress, row.first, row.retained, row.part)
        ):
            blockers.append("invalid_event_order")
        if (
            not row.case_id.strip()
            or row.case_id != row.case_id.strip()
            or report.case_manifest.get(row.case_id) != row.fact_parts
            or row.repeat > report.repeats
        ):
            blockers.append("outside_manifest")
        if row.first is not None and row.retained is not None and row.retained < row.first:
            blockers.append("invalid_body_order")
    if {k: r.fact_parts for k, r in arms["A"].items()} != {
        k: r.fact_parts for k, r in arms["B"].items()
    }:
        blockers.append("unpaired")
    summary = {}
    for variant, arm in arms.items():
        cases = {k[0] for k in arm}
        if len(arm) != len(report.case_manifest) * report.repeats or cases != set(
            report.case_manifest
        ):
            blockers.append("incomplete_manifest")
        if len(cases) < 50:
            blockers.append("insufficient_cases")
        if not cases:
            continue
        data = {"independent_cases": len(cases), "total": len(arm)}
        for field in ("progress", "first", "retained", "part", "done"):
            stats = distribution(getattr(r, field) for r in arm.values())
            data[field] = stats
            if stats["n"] != len(arm):
                blockers.append("missing_" + field)

        # Repeated runs do not increase the weight of an individual question.
        def case_rate(predicate, arm=arm, cases=cases):
            return mean(
                mean(predicate(r) for r in arm.values() if r.case_id == cid) for cid in cases
            )

        data["acceptance"] = case_rate(
            lambda r: r.accepted and not r.failed and r.supported_parts == r.fact_parts
        )
        for field in ("failed", "replaced", "unexpected_degradation"):
            data[field] = case_rate(lambda r, key=field: getattr(r, key))
        facts = sum(r.fact_parts for r in arm.values())
        data["coverage"] = (
            sum(r.supported_parts for r in arm.values() if not r.failed) / facts if facts else None
        )
        summary[variant] = data
    if len(summary) == 2:
        a, b = summary["A"], summary["B"]
        if b["progress"]["p95"] is None or b["progress"]["p95"] >= 100:
            blockers.append("progress_p95")
        if b["first"]["p50"] is None or b["first"]["p50"] > 2000:
            blockers.append("first_p50")
        for field in ("part", "done"):
            for percentile in ("p50", "p95"):
                x, y = a[field][percentile], b[field][percentile]
                if x is None or y is None or y > x:
                    blockers.append(field + "_" + percentile)
        if b["coverage"] != 1 or b["acceptance"] < max(0.9, a["acceptance"]):
            blockers.append("quality")
        for field in ("failed", "replaced", "unexpected_degradation"):
            if b[field] > a[field]:
                blockers.append(field)
    return {"approved": not blockers, "blockers": sorted(set(blockers)), "summary": summary}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    result = assess(Review.model_validate_json(parser.parse_args().review.read_bytes()))
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["approved"] else 1)
