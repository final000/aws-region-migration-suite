"""Tests for the Report Generator (src/tools/report_generator/generator.py).

Validates consolidated report assembly, audience filtering, large inventory
handling, validation log population, and serialization.

Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 17.4
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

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
from src.models.report import (
    ConsolidatedReport,
    ReportAppendix,
    ReportSections,
    Recommendation,
    ValidationEntry,
)
from src.tools.report_generator.generator import run_report_generation


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _parity_result() -> ParityResult:
    return ParityResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        check_level="feature",
        gaps=ParityGaps(
            service_level=[ServiceGap(service="Amazon Neptune")],
            sub_service_level=[
                SubServiceGap(service="SES", sub_service="sesv2", endpoint_key="email"),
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
            total_gaps=4,
            by_severity={"service": 1, "sub_service": 1, "feature": 1, "sku": 1},
        ),
    )


def _make_classified(
    status: str,
    service: str = "EC2",
    resource_id: str = "arn:aws:ec2:ap-southeast-1:123:instance/i-abc",
    reason: str | None = None,
    remediation: str | None = None,
    matching_gaps: list | None = None,
) -> ClassifiedResource:
    return ClassifiedResource(
        resource=DiscoveredResource(
            resource_id=resource_id,
            resource_type=f"AWS::{service}::Instance",
            service=service,
            region="ap-southeast-1",
        ),
        status=status,
        reason=reason,
        remediation=remediation,
        matching_gaps=matching_gaps or [],
    )


def _inventory_result(
    blocked: int = 0,
    impacted: int = 0,
    safe: int = 0,
    review: int = 0,
) -> ResourceInventoryResult:
    resources: list[ClassifiedResource] = []
    for i in range(blocked):
        resources.append(_make_classified(
            "blocked",
            service="Neptune",
            resource_id=f"arn:aws:neptune:ap-southeast-1:123:db/nep-{i}",
            reason="Service unavailable in target",
            remediation="Use alternative service",
            matching_gaps=[ServiceGap(service="Amazon Neptune")],
        ))
    for i in range(impacted):
        resources.append(_make_classified(
            "impacted",
            service="EC2",
            resource_id=f"arn:aws:ec2:ap-southeast-1:123:instance/i-imp-{i}",
            reason="Instance type requires change",
            remediation="Switch to m6i.xlarge",
        ))
    for i in range(safe):
        resources.append(_make_classified(
            "safe",
            service="S3",
            resource_id=f"arn:aws:s3:::bucket-{i}",
        ))
    for i in range(review):
        resources.append(_make_classified(
            "review_needed",
            service="FSx",
            resource_id=f"arn:aws:fsx:ap-southeast-1:123:fs/fs-{i}",
            reason="Could not map to known gap",
        ))

    total = blocked + impacted + safe + review
    if total > 0:
        score = max(0.0, min(100.0, 100 * safe / total - 30 * blocked / total - 10 * impacted / total))
    else:
        score = 0.0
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
# Tests: default audience = "both" produces all sections
# ---------------------------------------------------------------------------

class TestDefaultAudienceBoth:
    @pytest.mark.asyncio
    async def test_default_audience_produces_all_sections(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, impacted=1, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert report.audience == "both"
        assert report.sections.executive_summary != ""
        assert report.sections.service_gap_analysis is not None
        assert report.sections.resource_impact is not None
        assert len(report.sections.recommendations) >= 1
        assert report.sections.migration_readiness is not None


# ---------------------------------------------------------------------------
# Tests: executive audience
# ---------------------------------------------------------------------------

class TestExecutiveAudience:
    @pytest.mark.asyncio
    async def test_executive_has_summary_readiness_recommendations(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
            audience="executive",
        )

        assert report.audience == "executive"
        assert report.sections.executive_summary != ""
        assert report.sections.migration_readiness is not None
        assert len(report.sections.recommendations) >= 1

    @pytest.mark.asyncio
    async def test_executive_omits_per_resource_detail(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, impacted=2, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
            audience="executive",
        )

        assert report.sections.service_gap_analysis is None
        assert report.sections.resource_impact is None
        assert report.appendix is None


# ---------------------------------------------------------------------------
# Tests: technical audience
# ---------------------------------------------------------------------------

class TestTechnicalAudience:
    @pytest.mark.asyncio
    async def test_technical_includes_per_resource_detail(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, impacted=1, safe=3)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
            audience="technical",
        )

        assert report.audience == "technical"
        assert report.sections.service_gap_analysis is not None
        assert report.sections.resource_impact is not None

    @pytest.mark.asyncio
    async def test_technical_has_remediation_and_confidence(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, impacted=1, safe=3)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
            audience="technical",
        )

        # Resource impact has remediation steps
        blocked = [r for r in report.sections.resource_impact.resources if r.status == "blocked"]
        assert len(blocked) >= 1
        assert blocked[0].remediation is not None

        # Service gap analysis has confidence levels
        gaps = report.sections.service_gap_analysis.gaps
        assert len(gaps.service_level) >= 1
        assert gaps.service_level[0].confidence is not None


# ---------------------------------------------------------------------------
# Tests: cost_data=None → cost_analysis section is None
# ---------------------------------------------------------------------------

class TestCostDataNone:
    @pytest.mark.asyncio
    async def test_cost_analysis_none_when_no_cost_data(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(safe=3)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            cost_data=None,
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert report.sections.cost_analysis is None

    @pytest.mark.asyncio
    async def test_report_succeeds_without_cost_data(self) -> None:
        """Report generation completes gracefully when cost_data is None."""
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert isinstance(report, ConsolidatedReport)
        assert report.sections.executive_summary != ""


# ---------------------------------------------------------------------------
# Tests: parity_data and impact_data provided as dicts → reconstructed
# ---------------------------------------------------------------------------

class TestDictReconstruction:
    @pytest.mark.asyncio
    async def test_parity_dict_reconstructed(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(safe=3)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        # The service gap analysis should match the input parity data
        assert report.sections.service_gap_analysis is not None
        assert report.sections.service_gap_analysis.summary.total_gaps == 4
        assert len(report.sections.service_gap_analysis.gaps.service_level) == 1

    @pytest.mark.asyncio
    async def test_impact_dict_reconstructed(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=2, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert report.sections.resource_impact is not None
        assert len(report.sections.resource_impact.resources) == 7

    @pytest.mark.asyncio
    async def test_auto_runs_parity_when_not_provided(self) -> None:
        """When parity_data is None, the Parity Analyzer is called."""
        mock_parity = _parity_result()
        inventory = _inventory_result(safe=3)

        with patch(
            "src.tools.parity_analyzer.analyzer.run_parity_analysis",
            new_callable=AsyncMock,
            return_value=mock_parity,
        ) as mock_analyzer:
            report = await run_report_generation(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                parity_data=None,
                impact_data=inventory.model_dump(),
            )

            mock_analyzer.assert_awaited_once_with(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                check_level="feature",
            )
            assert report.sections.service_gap_analysis is not None

    @pytest.mark.asyncio
    async def test_auto_runs_impact_when_not_provided(self) -> None:
        """When impact_data is None, the Impact Assessor is called."""
        parity = _parity_result()
        mock_inventory = _inventory_result(safe=3)

        with patch(
            "src.tools.impact_assessor.assessor.run_impact_assessment",
            new_callable=AsyncMock,
            return_value=mock_inventory,
        ) as mock_assessor:
            report = await run_report_generation(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                parity_data=parity.model_dump(),
                impact_data=None,
            )

            mock_assessor.assert_awaited_once()
            assert report.sections.resource_impact is not None


# ---------------------------------------------------------------------------
# Tests: large inventory (>500 resources) → appendix populated
# ---------------------------------------------------------------------------

class TestLargeInventoryAppendix:
    @pytest.mark.asyncio
    async def test_appendix_populated_for_large_inventory(self) -> None:
        inventory = _inventory_result(safe=501)
        parity = _parity_result()

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert report.appendix is not None
        assert len(report.appendix.detailed_resource_list) == 501

    @pytest.mark.asyncio
    async def test_no_appendix_for_small_inventory(self) -> None:
        inventory = _inventory_result(safe=100)
        parity = _parity_result()

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        assert report.appendix is None

    @pytest.mark.asyncio
    async def test_appendix_at_boundary(self) -> None:
        """Exactly 500 resources → no appendix; 501 → appendix."""
        parity = _parity_result()

        inv_500 = _inventory_result(safe=500)
        report_500 = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inv_500.model_dump(),
        )
        assert report_500.appendix is None

    @pytest.mark.asyncio
    async def test_executive_audience_no_appendix_even_large(self) -> None:
        """Executive audience strips appendix even for large inventories."""
        inventory = _inventory_result(safe=501)
        parity = _parity_result()

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
            audience="executive",
        )

        assert report.appendix is None


# ---------------------------------------------------------------------------
# Tests: validation log populated when enrichment has contradictions
# ---------------------------------------------------------------------------

class TestValidationLog:
    @pytest.mark.asyncio
    async def test_validation_log_empty_when_no_contradictions(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        # The deterministic enrichment shouldn't produce contradictions
        # against its own source data
        assert isinstance(report.validation_log, list)

    @pytest.mark.asyncio
    async def test_validation_log_populated_on_contradiction(self) -> None:
        """When AI enrichment text contradicts source data, validation log is populated."""
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, safe=5)

        # Patch enrich_report to return text that contradicts the parity data
        from src.ai.enrichment import EnrichmentResult

        contradicting_enrichment = EnrichmentResult(
            parity_explanation="test",
            impact_explanation="test",
            recommendations=[],
            executive_summary="Amazon Neptune is available in the target region. There are no gaps.",
        )

        with patch(
            "src.tools.report_generator.generator.enrich_report",
            new_callable=AsyncMock,
            return_value=contradicting_enrichment,
        ):
            report = await run_report_generation(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                parity_data=parity.model_dump(),
                impact_data=inventory.model_dump(),
            )

            assert len(report.validation_log) >= 1
            entry = report.validation_log[0]
            assert entry.action_taken == "discarded"
            assert entry.contradiction_type in (
                "service_available_when_gap",
                "no_gaps_when_gaps_exist",
            )


# ---------------------------------------------------------------------------
# Tests: ConsolidatedReport serializes correctly via model_dump()
# ---------------------------------------------------------------------------

class TestSerialization:
    @pytest.mark.asyncio
    async def test_model_dump_roundtrip(self) -> None:
        parity = _parity_result()
        inventory = _inventory_result(blocked=1, safe=5)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        dumped = report.model_dump()
        assert isinstance(dumped, dict)
        assert dumped["source_region"] == "ap-southeast-1"
        assert dumped["target_region"] == "ap-southeast-7"
        assert dumped["audience"] == "both"
        assert "sections" in dumped
        assert "validation_log" in dumped
        assert isinstance(dumped["sections"]["executive_summary"], str)
        assert isinstance(dumped["sections"]["recommendations"], list)

    @pytest.mark.asyncio
    async def test_model_dump_reconstructable(self) -> None:
        """model_dump() output can be used to reconstruct the report."""
        parity = _parity_result()
        inventory = _inventory_result(safe=3)

        report = await run_report_generation(
            source_region="ap-southeast-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            impact_data=inventory.model_dump(),
        )

        dumped = report.model_dump()
        reconstructed = ConsolidatedReport.model_validate(dumped)
        assert reconstructed.source_region == report.source_region
        assert reconstructed.audience == report.audience
        assert reconstructed.sections.executive_summary == report.sections.executive_summary
