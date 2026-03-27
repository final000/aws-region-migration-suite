"""Migration Readiness Score calculation.

Pure function — no AWS API calls.  Operates on already-classified
:class:`ClassifiedResource` objects and produces a
:class:`MigrationReadinessResult`.
"""

from __future__ import annotations

from collections import defaultdict

from src.models.inventory import ClassifiedResource, MigrationReadinessResult


_BLOCKED_WEIGHT = 30
_IMPACTED_WEIGHT = 10


def calculate_readiness(
    classified_resources: list[ClassifiedResource],
) -> MigrationReadinessResult:
    """Calculate the migration readiness score from classified resources.

    Formula:
        score = clamp(
            100 * (safe / total)
            - 30 * (blocked / total)
            - 10 * (impacted / total),
            0, 100,
        )

    ``review_needed`` resources are treated as *impacted* for scoring purposes.

    Edge case: when *total* is 0 the score is 100 and assessment is ``"ready"``.
    """
    total = len(classified_resources)

    if total == 0:
        return MigrationReadinessResult(score=100.0, assessment="ready")

    blocked = 0
    impacted = 0
    safe = 0
    review_needed = 0
    by_service: dict[str, dict[str, int]] = defaultdict(
        lambda: {"blocked": 0, "impacted": 0, "safe": 0, "review_needed": 0}
    )

    for cr in classified_resources:
        svc = cr.resource.service
        if cr.status == "blocked":
            blocked += 1
            by_service[svc]["blocked"] += 1
        elif cr.status == "impacted":
            impacted += 1
            by_service[svc]["impacted"] += 1
        elif cr.status == "safe":
            safe += 1
            by_service[svc]["safe"] += 1
        else:  # review_needed
            review_needed += 1
            by_service[svc]["review_needed"] += 1

    # review_needed counts as impacted for scoring
    effective_impacted = impacted + review_needed

    raw_score = (
        100 * (safe / total)
        - _BLOCKED_WEIGHT * (blocked / total)
        - _IMPACTED_WEIGHT * (effective_impacted / total)
    )
    score = max(0.0, min(100.0, raw_score))

    if score >= 80:
        assessment = "ready"
    elif score >= 50:
        assessment = "ready_with_caveats"
    else:
        assessment = "not_ready"

    return MigrationReadinessResult(
        score=score,
        assessment=assessment,
        summary={
            "total_resources": total,
            "blocked": blocked,
            "impacted": impacted,
            "safe": safe,
            "review_needed": review_needed,
        },
        by_service=dict(by_service),
    )
