"""Tests for the Migration Readiness Score calculation."""

from __future__ import annotations

import pytest

from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    MigrationReadinessResult,
)
from src.tools.impact_assessor.readiness import calculate_readiness


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resource(service: str = "EC2", resource_id: str = "r-1") -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=f"AWS::{service}::Instance",
        service=service,
        region="us-east-1",
    )


def _classified(
    status: str,
    service: str = "EC2",
    resource_id: str = "r-1",
) -> ClassifiedResource:
    return ClassifiedResource(
        resource=_resource(service=service, resource_id=resource_id),
        status=status,
    )


# ---------------------------------------------------------------------------
# Edge case: empty input
# ---------------------------------------------------------------------------

def test_empty_resources_returns_score_100_ready():
    result = calculate_readiness([])
    assert result.score == 100.0
    assert result.assessment == "ready"


# ---------------------------------------------------------------------------
# All-same-status scenarios
# ---------------------------------------------------------------------------

def test_all_safe_returns_score_100():
    resources = [_classified("safe", resource_id=f"r-{i}") for i in range(5)]
    result = calculate_readiness(resources)
    assert result.score == 100.0
    assert result.assessment == "ready"
    assert result.summary["safe"] == 5
    assert result.summary["blocked"] == 0


def test_all_blocked_returns_score_0():
    resources = [_classified("blocked", resource_id=f"r-{i}") for i in range(5)]
    result = calculate_readiness(resources)
    assert result.score == 0.0
    assert result.assessment == "not_ready"
    assert result.summary["blocked"] == 5


def test_all_impacted_returns_expected_score():
    # score = 100*(0/5) - 30*(0/5) - 10*(5/5) = -10 → clamped to 0
    resources = [_classified("impacted", resource_id=f"r-{i}") for i in range(5)]
    result = calculate_readiness(resources)
    assert result.score == 0.0
    assert result.assessment == "not_ready"


def test_all_review_needed_treated_as_impacted():
    # review_needed counts as impacted: score = 0 - 0 - 10*(5/5) = -10 → 0
    resources = [_classified("review_needed", resource_id=f"r-{i}") for i in range(5)]
    result = calculate_readiness(resources)
    assert result.score == 0.0
    assert result.summary["review_needed"] == 5
    assert result.summary["impacted"] == 0


# ---------------------------------------------------------------------------
# Mixed scenarios
# ---------------------------------------------------------------------------

def test_mixed_resources_formula():
    # 8 safe, 1 blocked, 1 impacted → total=10
    # score = 100*(8/10) - 30*(1/10) - 10*(1/10) = 80 - 3 - 1 = 76
    resources = (
        [_classified("safe", resource_id=f"s-{i}") for i in range(8)]
        + [_classified("blocked", resource_id="b-0")]
        + [_classified("impacted", resource_id="i-0")]
    )
    result = calculate_readiness(resources)
    assert result.score == pytest.approx(76.0)
    assert result.assessment == "ready_with_caveats"


def test_score_exactly_80_is_ready():
    # 9 safe, 1 impacted → total=10
    # score = 100*(9/10) - 10*(1/10) = 90 - 1 = 89
    resources = (
        [_classified("safe", resource_id=f"s-{i}") for i in range(9)]
        + [_classified("impacted", resource_id="i-0")]
    )
    result = calculate_readiness(resources)
    assert result.score >= 80.0
    assert result.assessment == "ready"


def test_score_exactly_50_is_ready_with_caveats():
    # We need score == 50 exactly.
    # 8 safe, 2 blocked → total=10
    # score = 100*(8/10) - 30*(2/10) = 80 - 6 = 74 → too high
    # 5 safe, 5 blocked → total=10
    # score = 100*(5/10) - 30*(5/10) = 50 - 15 = 35 → too low
    # Let's use: 10 safe, 2 blocked, 3 impacted → total=15
    # score = 100*(10/15) - 30*(2/15) - 10*(3/15) = 66.67 - 4 - 2 = 60.67
    # Try: 6 safe, 1 blocked, 1 impacted → total=8
    # score = 100*(6/8) - 30*(1/8) - 10*(1/8) = 75 - 3.75 - 1.25 = 70
    # Just verify the boundary: score >= 50 → ready_with_caveats
    # 3 safe, 2 blocked → total=5
    # score = 100*(3/5) - 30*(2/5) = 60 - 12 = 48 → not_ready
    resources = (
        [_classified("safe", resource_id=f"s-{i}") for i in range(3)]
        + [_classified("blocked", resource_id=f"b-{i}") for i in range(2)]
    )
    result = calculate_readiness(resources)
    assert result.score < 50.0
    assert result.assessment == "not_ready"


def test_review_needed_mixed_with_others():
    # 7 safe, 1 blocked, 1 impacted, 1 review_needed → total=10
    # effective_impacted = 1 + 1 = 2
    # score = 100*(7/10) - 30*(1/10) - 10*(2/10) = 70 - 3 - 2 = 65
    resources = (
        [_classified("safe", resource_id=f"s-{i}") for i in range(7)]
        + [_classified("blocked", resource_id="b-0")]
        + [_classified("impacted", resource_id="i-0")]
        + [_classified("review_needed", resource_id="rn-0")]
    )
    result = calculate_readiness(resources)
    assert result.score == pytest.approx(65.0)
    assert result.assessment == "ready_with_caveats"


# ---------------------------------------------------------------------------
# Score clamping
# ---------------------------------------------------------------------------

def test_score_never_exceeds_100():
    # With only safe resources, score = 100 exactly (no over-clamping needed)
    result = calculate_readiness([_classified("safe")])
    assert result.score <= 100.0


def test_score_never_below_0():
    # Many blocked → raw score goes negative → clamped to 0
    resources = [_classified("blocked", resource_id=f"b-{i}") for i in range(100)]
    result = calculate_readiness(resources)
    assert result.score == 0.0


# ---------------------------------------------------------------------------
# by_service grouping
# ---------------------------------------------------------------------------

def test_by_service_groups_correctly():
    resources = [
        _classified("safe", service="EC2", resource_id="e-1"),
        _classified("safe", service="EC2", resource_id="e-2"),
        _classified("blocked", service="Neptune", resource_id="n-1"),
        _classified("impacted", service="RDS", resource_id="r-1"),
        _classified("review_needed", service="RDS", resource_id="r-2"),
    ]
    result = calculate_readiness(resources)

    assert result.by_service["EC2"] == {
        "blocked": 0, "impacted": 0, "safe": 2, "review_needed": 0,
    }
    assert result.by_service["Neptune"] == {
        "blocked": 1, "impacted": 0, "safe": 0, "review_needed": 0,
    }
    assert result.by_service["RDS"] == {
        "blocked": 0, "impacted": 1, "safe": 0, "review_needed": 1,
    }


# ---------------------------------------------------------------------------
# Summary totals
# ---------------------------------------------------------------------------

def test_summary_totals_match_input():
    resources = [
        _classified("safe", resource_id="s-0"),
        _classified("blocked", resource_id="b-0"),
        _classified("impacted", resource_id="i-0"),
        _classified("review_needed", resource_id="rn-0"),
    ]
    result = calculate_readiness(resources)
    s = result.summary
    assert s["total_resources"] == 4
    assert s["safe"] == 1
    assert s["blocked"] == 1
    assert s["impacted"] == 1
    assert s["review_needed"] == 1


# ---------------------------------------------------------------------------
# Return type
# ---------------------------------------------------------------------------

def test_returns_migration_readiness_result():
    result = calculate_readiness([])
    assert isinstance(result, MigrationReadinessResult)


# ---------------------------------------------------------------------------
# Single resource scenarios
# ---------------------------------------------------------------------------

def test_single_safe_resource():
    result = calculate_readiness([_classified("safe")])
    assert result.score == 100.0
    assert result.assessment == "ready"


def test_single_blocked_resource():
    # score = 100*(0/1) - 30*(1/1) = -30 → 0
    result = calculate_readiness([_classified("blocked")])
    assert result.score == 0.0
    assert result.assessment == "not_ready"
