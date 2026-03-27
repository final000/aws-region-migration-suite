"""Tests for the AI Enrichment Layer (src/ai/enrichment.py).

Validates deterministic text generation from parity and impact data.
Requirements: 17.1, 17.2, 17.3, 18.3
"""

from __future__ import annotations

import pytest

from src.ai.enrichment import (
    EnrichmentResult,
    enrich_report,
    explain_parity_gaps,
    explain_resource_impacts,
    generate_executive_summary,
    generate_recommendations,
)
from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    MigrationReadinessResult,
    ResourceAttributes,
    ResourceInventoryResult,
)
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ParityResult,
    ParitySummary,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)
from src.models.report import Recommendation


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _empty_parity() -> ParityResult:
    return ParityResult(
        source_region="us-east-1",
        target_region="ap-southeast-7",
        check_level="feature",
    )


def _parity_with_gaps() -> ParityResult:
    return ParityResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        check_level="feature",
        gaps=ParityGaps(
            service_level=[
                ServiceGap(service="Amazon Neptune"),
                ServiceGap(service="Amazon DocumentDB"),
            ],
            sub_service_level=[
                SubServiceGap(
                    service="SES",
                    sub_service="sesv2",
                    endpoint_key="email",
                ),
            ],
            feature_level=[
                FeatureGap(
                    service="Lambda",
                    feature="SnapStart",
                    detection_method="curated",
                    confidence="curated data",
                ),
            ],
            sku_level=[
                SkuGap(service="EC2", sku="p3.2xlarge", instance_type="p3.2xlarge"),
            ],
        ),
        summary=ParitySummary(
            total_gaps=5,
            by_severity={
                "service": 2,
                "sub_service": 1,
                "feature": 1,
                "sku": 1,
            },
        ),
    )


def _make_resource(
    resource_id: str = "arn:aws:ec2:us-east-1:123:instance/i-abc",
    resource_type: str = "AWS::EC2::Instance",
    service: str = "EC2",
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region="ap-southeast-1",
    )


def _classified(
    status: str,
    reason: str | None = None,
    service: str = "EC2",
    resource_id: str = "arn:aws:ec2:ap-southeast-1:123:instance/i-abc",
    matching_gaps: list | None = None,
) -> ClassifiedResource:
    return ClassifiedResource(
        resource=_make_resource(resource_id=resource_id, service=service),
        status=status,
        reason=reason,
        matching_gaps=matching_gaps or [],
    )


def _inventory_with_resources(
    blocked: int = 0,
    impacted: int = 0,
    safe: int = 0,
    review: int = 0,
) -> ResourceInventoryResult:
    resources: list[ClassifiedResource] = []
    for i in range(blocked):
        resources.append(_classified(
            "blocked",
            reason="Service unavailable in target",
            resource_id=f"arn:aws:neptune:ap-southeast-1:123:db/neptune-{i}",
            service="Neptune",
            matching_gaps=[ServiceGap(service="Amazon Neptune")],
        ))
    for i in range(impacted):
        resources.append(_classified(
            "impacted",
            reason="Instance type requires change",
            resource_id=f"arn:aws:ec2:ap-southeast-1:123:instance/i-imp-{i}",
            service="EC2",
        ))
    for i in range(safe):
        resources.append(_classified(
            "safe",
            resource_id=f"arn:aws:s3:::bucket-{i}",
            service="S3",
        ))
    for i in range(review):
        resources.append(_classified(
            "review_needed",
            reason="Could not map to known gap",
            resource_id=f"arn:aws:fsx:ap-southeast-1:123:file-system/fs-{i}",
            service="FSx",
        ))

    total = blocked + impacted + safe + review
    score = max(0.0, min(100.0, 100 * safe / total - 30 * blocked / total - 10 * impacted / total)) if total else 0.0
    assessment = "ready" if score >= 80 else ("ready_with_caveats" if score >= 50 else "not_ready")

    return ResourceInventoryResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        discovery_method="direct-api-fallback",
        resources=resources,
        readiness=MigrationReadinessResult(
            score=score,
            assessment=assessment,
            summary={
                "total_resources": total,
                "blocked": blocked,
                "impacted": impacted,
                "safe": safe,
                "review_needed": review,
            },
        ),
    )


# ---------------------------------------------------------------------------
# explain_parity_gaps
# ---------------------------------------------------------------------------

class TestExplainParityGaps:
    def test_no_gaps(self) -> None:
        result = explain_parity_gaps(_empty_parity())
        assert "No parity gaps" in result
        assert "us-east-1" in result
        assert "ap-southeast-7" in result

    def test_with_gaps_contains_all_sections(self) -> None:
        result = explain_parity_gaps(_parity_with_gaps())
        assert "5 gap(s)" in result
        assert "Service-level gaps (2)" in result
        assert "Amazon Neptune" in result
        assert "Amazon DocumentDB" in result
        assert "Sub-service gaps (1)" in result
        assert "SES" in result
        assert "Feature-level gaps (1)" in result
        assert "SnapStart" in result
        assert "SKU-level gaps (1)" in result
        assert "p3.2xlarge" in result

    def test_confidence_shown(self) -> None:
        result = explain_parity_gaps(_parity_with_gaps())
        assert "curated data" in result
        assert "verified via live AWS API" in result

    def test_regions_mentioned(self) -> None:
        result = explain_parity_gaps(_parity_with_gaps())
        assert "ap-southeast-1" in result
        assert "ap-southeast-7" in result


# ---------------------------------------------------------------------------
# explain_resource_impacts
# ---------------------------------------------------------------------------

class TestExplainResourceImpacts:
    def test_no_resources(self) -> None:
        inv = ResourceInventoryResult(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            discovery_method="direct-api-fallback",
        )
        result = explain_resource_impacts(inv)
        assert "No resources were discovered" in result

    def test_mixed_resources(self) -> None:
        inv = _inventory_with_resources(blocked=2, impacted=1, safe=5, review=1)
        result = explain_resource_impacts(inv)
        assert "Blocked (2)" in result
        assert "Impacted (1)" in result
        assert "Safe (5)" in result
        assert "Needs review (1)" in result
        assert "readiness score" in result.lower()

    def test_all_safe(self) -> None:
        inv = _inventory_with_resources(safe=10)
        result = explain_resource_impacts(inv)
        assert "Safe (10)" in result
        assert "Blocked" not in result
        assert "100/100" in result

    def test_blocked_shows_reason(self) -> None:
        inv = _inventory_with_resources(blocked=1)
        result = explain_resource_impacts(inv)
        assert "Service unavailable in target" in result


# ---------------------------------------------------------------------------
# generate_recommendations
# ---------------------------------------------------------------------------

class TestGenerateRecommendations:
    def test_empty_when_all_safe(self) -> None:
        parity = _empty_parity()
        inv = _inventory_with_resources(safe=5)
        recs = generate_recommendations(parity, inv)
        assert recs == []

    def test_blocked_produces_recommendation(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=2, safe=3)
        recs = generate_recommendations(parity, inv)
        assert len(recs) >= 1
        assert recs[0].priority == 1
        assert "blocker" in recs[0].action.lower() or "resolve" in recs[0].action.lower()
        assert recs[0].effort in ("low", "medium", "high")

    def test_impacted_produces_recommendation(self) -> None:
        parity = _empty_parity()
        inv = _inventory_with_resources(impacted=3, safe=5)
        recs = generate_recommendations(parity, inv)
        assert any("configuration change" in r.action.lower() for r in recs)

    def test_review_needed_produces_recommendation(self) -> None:
        parity = _empty_parity()
        inv = _inventory_with_resources(review=2, safe=5)
        recs = generate_recommendations(parity, inv)
        assert any("review" in r.action.lower() for r in recs)

    def test_priorities_are_sequential(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=1, impacted=1, review=1, safe=3)
        recs = generate_recommendations(parity, inv)
        priorities = [r.priority for r in recs]
        assert priorities == sorted(priorities)
        assert len(set(priorities)) == len(priorities)  # unique

    def test_effort_levels_valid(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=2, impacted=1, safe=1)
        recs = generate_recommendations(parity, inv)
        for r in recs:
            assert r.effort in ("low", "medium", "high")

    def test_affected_resources_populated(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=2, safe=3)
        recs = generate_recommendations(parity, inv)
        blocker_rec = recs[0]
        assert len(blocker_rec.affected_resources) == 2

    def test_unmatched_service_gaps_recommendation(self) -> None:
        """Service gaps with no discovered resources still produce a rec."""
        parity = _parity_with_gaps()  # has Neptune + DocumentDB gaps
        inv = _inventory_with_resources(safe=5)  # no Neptune/DocumentDB resources
        recs = generate_recommendations(parity, inv)
        assert any("unavailable services" in r.action.lower() for r in recs)


# ---------------------------------------------------------------------------
# generate_executive_summary
# ---------------------------------------------------------------------------

class TestGenerateExecutiveSummary:
    def test_no_gaps_no_inventory(self) -> None:
        result = generate_executive_summary(_empty_parity(), None)
        assert "Executive Summary" in result
        assert "No service parity gaps" in result
        assert "not yet available" in result.lower() or "not performed" in result.lower()

    def test_with_gaps_and_inventory(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=2, impacted=1, safe=5)
        result = generate_executive_summary(parity, inv)
        assert "5 parity gap(s)" in result
        assert "Service-level (critical): 2" in result
        assert "readiness score" in result.lower()
        assert "blocked" in result.lower()

    def test_cost_data_none_shows_stub(self) -> None:
        result = generate_executive_summary(_empty_parity(), None, cost_data=None)
        assert "cost" in result.lower()
        assert "future release" in result.lower()

    def test_top_actions_from_blocked(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=3, safe=5)
        result = generate_executive_summary(parity, inv)
        assert "Top recommended actions" in result

    def test_no_inventory_mentions_impact_assessor(self) -> None:
        result = generate_executive_summary(_parity_with_gaps(), None)
        assert "Impact Assessor" in result

    def test_regions_in_summary(self) -> None:
        result = generate_executive_summary(_parity_with_gaps(), None)
        assert "ap-southeast-1" in result
        assert "ap-southeast-7" in result


# ---------------------------------------------------------------------------
# enrich_report (async entry point)
# ---------------------------------------------------------------------------

class TestEnrichReport:
    @pytest.mark.asyncio
    async def test_parity_only(self) -> None:
        result = await enrich_report(_parity_with_gaps())
        assert isinstance(result, EnrichmentResult)
        assert result.parity_explanation != ""
        assert result.executive_summary != ""
        assert result.impact_explanation == ""
        assert result.recommendations == []

    @pytest.mark.asyncio
    async def test_full_enrichment(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=1, impacted=2, safe=5)
        result = await enrich_report(parity, inv)
        assert result.parity_explanation != ""
        assert result.impact_explanation != ""
        assert len(result.recommendations) >= 1
        assert result.executive_summary != ""

    @pytest.mark.asyncio
    async def test_no_gaps_no_resources(self) -> None:
        parity = _empty_parity()
        inv = _inventory_with_resources(safe=3)
        result = await enrich_report(parity, inv)
        assert "No parity gaps" in result.parity_explanation
        assert result.recommendations == []

    @pytest.mark.asyncio
    async def test_enrichment_result_is_pydantic_model(self) -> None:
        result = await enrich_report(_empty_parity())
        d = result.model_dump()
        assert "parity_explanation" in d
        assert "impact_explanation" in d
        assert "recommendations" in d
        assert "executive_summary" in d


# ---------------------------------------------------------------------------
# Constraint: AI SHALL NOT perform cost calculations (Req 18.3)
# ---------------------------------------------------------------------------

class TestConstraints:
    def test_no_cost_calculations_in_parity_explanation(self) -> None:
        """Parity explanation must not contain dollar amounts."""
        result = explain_parity_gaps(_parity_with_gaps())
        assert "$" not in result

    def test_no_cost_calculations_in_impact_explanation(self) -> None:
        inv = _inventory_with_resources(blocked=2, safe=5)
        result = explain_resource_impacts(inv)
        assert "$" not in result

    def test_no_cost_in_executive_summary(self) -> None:
        parity = _parity_with_gaps()
        inv = _inventory_with_resources(blocked=1, safe=5)
        result = generate_executive_summary(parity, inv, cost_data=None)
        # Should mention cost is deferred, not calculate anything
        assert "$" not in result
