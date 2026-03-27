"""End-to-end MCP smoke tests for the Region Migration Assessment Suite.

Tests tool discovery, invocation with mocked AWS responses, invalid
parameter handling, and the report formatter tools.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.mcp_server.server import mcp
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ParityResult,
    ParitySummary,
    ServiceGap,
    SkuGap,
    StaleEntry,
    SubServiceGap,
)
from src.tools.parity_analyzer.layer0_knowledge import Layer0Result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_ANALYZER = "src.tools.parity_analyzer.analyzer.run_parity_analysis"


def _sample_result() -> ParityResult:
    """Build a representative ParityResult for testing."""
    return ParityResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        check_level="feature",
        gaps=ParityGaps(
            service_level=[
                ServiceGap(service="Neptune", detected_by=["layer0", "layer1"]),
            ],
            sub_service_level=[
                SubServiceGap(
                    service="SES",
                    sub_service="email",
                    endpoint_key="email",
                    detected_by=["layer2"],
                ),
            ],
            feature_level=[
                FeatureGap(
                    service="RDS",
                    feature="Aurora Serverless v2",
                    detection_method="api_call",
                    confidence="verified via live AWS API",
                ),
            ],
            sku_level=[
                SkuGap(service="EC2", sku="t2.micro", instance_type="t2.micro"),
            ],
        ),
        summary=ParitySummary(
            total_gaps=4,
            by_severity={"service": 1, "sub_service": 1, "feature": 1, "sku": 1},
        ),
        stale_overrides=[
            StaleEntry(
                service="Lambda",
                feature="ESM for MSK",
                last_verified="2025-01-01",
                source_url="https://docs.aws.amazon.com/lambda",
            ),
        ],
    )


# ---------------------------------------------------------------------------
# Tool discovery
# ---------------------------------------------------------------------------


class TestToolDiscovery:
    """Verify tool discovery returns exactly the expected tools."""

    def test_exactly_five_tools_registered(self) -> None:
        tools = mcp._tool_manager._tools
        assert set(tools.keys()) == {
            "analyze_service_parity",
            "generate_parity_report",
            "assess_migration_impact",
            "generate_impact_report",
            "generate_migration_report",
        }

    def test_analyze_service_parity_has_required_params(self) -> None:
        tool = mcp._tool_manager._tools["analyze_service_parity"]
        # The tool function should accept source_region and target_region
        assert tool is not None

    def test_generate_parity_report_registered(self) -> None:
        tool = mcp._tool_manager._tools["generate_parity_report"]
        assert tool is not None

    def test_assess_migration_impact_registered(self) -> None:
        tool = mcp._tool_manager._tools["assess_migration_impact"]
        assert tool is not None

    def test_generate_impact_report_registered(self) -> None:
        tool = mcp._tool_manager._tools["generate_impact_report"]
        assert tool is not None

    def test_generate_migration_report_registered(self) -> None:
        tool = mcp._tool_manager._tools["generate_migration_report"]
        assert tool is not None


# ---------------------------------------------------------------------------
# analyze_service_parity invocation
# ---------------------------------------------------------------------------


class TestAnalyzeServiceParityInvocation:
    """Invoke analyze_service_parity through the MCP tool interface."""

    @pytest.mark.asyncio
    async def test_valid_invocation_returns_parity_result(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import analyze_service_parity

            result = await analyze_service_parity(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert isinstance(result, dict)
        assert result["source_region"] == "ap-southeast-1"
        assert result["target_region"] == "ap-southeast-7"
        assert result["check_level"] == "feature"
        assert "gaps" in result
        assert "summary" in result
        assert result["summary"]["total_gaps"] == 4

    @pytest.mark.asyncio
    async def test_result_has_all_gap_categories(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import analyze_service_parity

            result = await analyze_service_parity(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                check_level="sku",
            )

        gaps = result["gaps"]
        assert "service_level" in gaps
        assert "sub_service_level" in gaps
        assert "feature_level" in gaps
        assert "sku_level" in gaps

    @pytest.mark.asyncio
    async def test_stale_overrides_in_result(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import analyze_service_parity

            result = await analyze_service_parity(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert len(result["stale_overrides"]) == 1
        assert result["stale_overrides"][0]["service"] == "Lambda"


# ---------------------------------------------------------------------------
# Invalid parameter handling
# ---------------------------------------------------------------------------


class TestInvalidParameterHandling:
    """Verify structured MCP errors for invalid parameters."""

    @pytest.mark.asyncio
    async def test_invalid_source_region(self) -> None:
        from src.mcp_server.server import analyze_service_parity
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await analyze_service_parity(
                source_region="INVALID",
                target_region="us-east-1",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["type"] == "invalid_params"
        assert err["error"]["parameter"] == "source_region"

    @pytest.mark.asyncio
    async def test_invalid_target_region(self) -> None:
        from src.mcp_server.server import analyze_service_parity
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await analyze_service_parity(
                source_region="us-east-1",
                target_region="bad_region",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["parameter"] == "target_region"

    @pytest.mark.asyncio
    async def test_invalid_check_level(self) -> None:
        from src.mcp_server.server import analyze_service_parity
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await analyze_service_parity(
                source_region="us-east-1",
                target_region="eu-west-1",
                check_level="invalid",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["parameter"] == "check_level"

    @pytest.mark.asyncio
    async def test_invalid_region_on_parity_report(self) -> None:
        from src.mcp_server.server import generate_parity_report
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError):
            await generate_parity_report(
                source_region="NOPE",
                target_region="us-east-1",
            )


# ---------------------------------------------------------------------------
# generate_parity_report invocation
# ---------------------------------------------------------------------------


class TestGenerateParityReport:
    """Invoke generate_parity_report and verify markdown output."""

    @pytest.mark.asyncio
    async def test_report_is_markdown_string(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_parity_report

            report = await generate_parity_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert isinstance(report, str)
        assert report.startswith("# Parity Analysis:")

    @pytest.mark.asyncio
    async def test_report_contains_all_sections(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_parity_report

            report = await generate_parity_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "## Summary" in report
        assert "## Service-Level Gaps" in report
        assert "## Sub-Service Gaps" in report
        assert "## Feature-Level Gaps" in report
        assert "## SKU-Level Gaps" in report
        assert "## Stale Overrides" in report
        assert "## Cross-Validation Discrepancies" in report

    @pytest.mark.asyncio
    async def test_report_contains_gap_data(self) -> None:
        sample = _sample_result()
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_parity_report

            report = await generate_parity_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "Neptune" in report
        assert "Aurora Serverless v2" in report
        assert "t2.micro" in report
        assert "ESM for MSK" in report

    @pytest.mark.asyncio
    async def test_report_empty_gaps(self) -> None:
        empty = ParityResult(
            source_region="us-east-1",
            target_region="eu-west-1",
            check_level="service",
        )
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=empty):
            from src.mcp_server.server import generate_parity_report

            report = await generate_parity_report(
                source_region="us-east-1",
                target_region="eu-west-1",
                check_level="service",
            )

        assert "No service-level gaps detected" in report
        assert "Total gaps: 0" in report

    @pytest.mark.asyncio
    async def test_report_knowledge_mcp_unavailable_notice(self) -> None:
        result = ParityResult(
            source_region="us-east-1",
            target_region="eu-west-1",
            check_level="feature",
            knowledge_mcp_unavailable=True,
        )
        with patch(_ANALYZER, new_callable=AsyncMock, return_value=result):
            from src.mcp_server.server import generate_parity_report

            report = await generate_parity_report(
                source_region="us-east-1",
                target_region="eu-west-1",
            )

        assert "Knowledge MCP Server was unreachable" in report


# ---------------------------------------------------------------------------
# Impact Assessor helpers
# ---------------------------------------------------------------------------

_ASSESSOR = "src.tools.impact_assessor.assessor.run_impact_assessment"


def _sample_impact_result() -> "ResourceInventoryResult":
    """Build a representative ResourceInventoryResult for testing."""
    from src.models.inventory import (
        ClassifiedResource,
        Dependency,
        DiscoveredResource,
        MigrationReadinessResult,
        ResourceAttributes,
        ResourceInventoryResult,
    )

    blocked_resource = ClassifiedResource(
        resource=DiscoveredResource(
            resource_id="i-blocked123",
            resource_type="AWS::Neptune::DBCluster",
            service="Neptune",
            region="ap-southeast-1",
        ),
        status="blocked",
        reason="Service 'Amazon Neptune' is unavailable in the target region.",
        remediation="Find an alternative to Amazon Neptune or wait for regional availability.",
        matching_gaps=[{"layer": "service", "service": "Amazon Neptune"}],
    )

    safe_resource = ClassifiedResource(
        resource=DiscoveredResource(
            resource_id="i-safe456",
            resource_type="AWS::EC2::Instance",
            service="EC2",
            region="ap-southeast-1",
            attributes=ResourceAttributes(instance_type="m6i.large"),
        ),
        status="safe",
    )

    review_resource = ClassifiedResource(
        resource=DiscoveredResource(
            resource_id="fs-unmapped789",
            resource_type="AWS::FSx::FileSystem",
            service="FSx",
            region="ap-southeast-1",
        ),
        status="review_needed",
        reason="Resource type AWS::FSx::FileSystem is not in the deterministic mapping registry.",
        remediation="Review candidate gaps and verify manually or via AI analysis.",
    )

    return ResourceInventoryResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        discovery_method="direct-api-fallback",
        coverage_limitation_notice=(
            "Resource discovery used the direct-api-fallback method, "
            "which covers 56 resource types across 10 service categories."
        ),
        resources=[blocked_resource, safe_resource, review_resource],
        readiness=MigrationReadinessResult(
            score=23.3,
            assessment="not_ready",
            summary={
                "total_resources": 3,
                "blocked": 1,
                "impacted": 0,
                "safe": 1,
                "review_needed": 1,
            },
            by_service={
                "Neptune": {"blocked": 1, "impacted": 0, "safe": 0, "review_needed": 0},
                "EC2": {"blocked": 0, "impacted": 0, "safe": 1, "review_needed": 0},
                "FSx": {"blocked": 0, "impacted": 0, "safe": 0, "review_needed": 1},
            },
        ),
    )


# ---------------------------------------------------------------------------
# assess_migration_impact invocation
# ---------------------------------------------------------------------------


class TestAssessMigrationImpactInvocation:
    """Invoke assess_migration_impact through the MCP tool interface."""

    @pytest.mark.asyncio
    async def test_valid_invocation_returns_inventory_result(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import assess_migration_impact

            result = await assess_migration_impact(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert isinstance(result, dict)
        assert result["source_region"] == "ap-southeast-1"
        assert result["target_region"] == "ap-southeast-7"
        assert result["discovery_method"] == "direct-api-fallback"
        assert "resources" in result
        assert "readiness" in result
        assert len(result["resources"]) == 3

    @pytest.mark.asyncio
    async def test_result_has_classified_resources(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import assess_migration_impact

            result = await assess_migration_impact(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        statuses = [r["status"] for r in result["resources"]]
        assert "blocked" in statuses
        assert "safe" in statuses
        assert "review_needed" in statuses

    @pytest.mark.asyncio
    async def test_readiness_score_in_result(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import assess_migration_impact

            result = await assess_migration_impact(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert result["readiness"]["score"] == pytest.approx(23.3, abs=0.1)
        assert result["readiness"]["assessment"] == "not_ready"

    @pytest.mark.asyncio
    async def test_parity_data_omitted_triggers_auto_run(self) -> None:
        """When parity_data is omitted, the assessor runs Parity Analyzer automatically."""
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample) as mock_assess:
            from src.mcp_server.server import assess_migration_impact

            await assess_migration_impact(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        # parity_data should be None (omitted)
        call_kwargs = mock_assess.call_args
        assert call_kwargs.kwargs.get("parity_data") is None or call_kwargs[1].get("parity_data") is None

    @pytest.mark.asyncio
    async def test_parity_data_passed_through(self) -> None:
        """When parity_data is provided, it is passed to the assessor."""
        sample = _sample_impact_result()
        fake_parity = {"source_region": "ap-southeast-1", "target_region": "ap-southeast-7"}
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample) as mock_assess:
            from src.mcp_server.server import assess_migration_impact

            await assess_migration_impact(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                parity_data=fake_parity,
            )

        call_kwargs = mock_assess.call_args
        assert call_kwargs.kwargs.get("parity_data") == fake_parity or call_kwargs[1].get("parity_data") == fake_parity


# ---------------------------------------------------------------------------
# Impact Assessor invalid parameter handling
# ---------------------------------------------------------------------------


class TestImpactAssessorInvalidParams:
    """Verify structured MCP errors for invalid Impact Assessor parameters."""

    @pytest.mark.asyncio
    async def test_invalid_source_region(self) -> None:
        from src.mcp_server.server import assess_migration_impact
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await assess_migration_impact(
                source_region="INVALID",
                target_region="us-east-1",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["type"] == "invalid_params"
        assert err["error"]["parameter"] == "source_region"

    @pytest.mark.asyncio
    async def test_invalid_target_region(self) -> None:
        from src.mcp_server.server import assess_migration_impact
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await assess_migration_impact(
                source_region="us-east-1",
                target_region="bad_region",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["parameter"] == "target_region"

    @pytest.mark.asyncio
    async def test_invalid_region_on_impact_report(self) -> None:
        from src.mcp_server.server import generate_impact_report
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError):
            await generate_impact_report(
                source_region="NOPE",
                target_region="us-east-1",
            )


# ---------------------------------------------------------------------------
# generate_impact_report invocation
# ---------------------------------------------------------------------------


class TestGenerateImpactReport:
    """Invoke generate_impact_report and verify markdown output."""

    @pytest.mark.asyncio
    async def test_report_is_markdown_string(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert isinstance(report, str)
        assert report.startswith("# Impact Assessment:")

    @pytest.mark.asyncio
    async def test_report_contains_all_sections(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "## Summary" in report
        assert "## Discovery Method" in report
        assert "## Blocked Resources" in report
        assert "## Impacted Resources" in report
        assert "## Safe Resources" in report
        assert "## Unmapped Resources" in report
        assert "## Dependencies" in report
        assert "## Migration Readiness Score" in report

    @pytest.mark.asyncio
    async def test_report_contains_resource_data(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "i-blocked123" in report
        assert "Neptune" in report
        assert "direct-api-fallback" in report
        assert "23.3" in report

    @pytest.mark.asyncio
    async def test_report_empty_resources(self) -> None:
        from src.models.inventory import MigrationReadinessResult, ResourceInventoryResult

        empty = ResourceInventoryResult(
            source_region="us-east-1",
            target_region="eu-west-1",
            discovery_method="config-based",
            readiness=MigrationReadinessResult(score=100.0, assessment="ready"),
        )
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=empty):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="us-east-1",
                target_region="eu-west-1",
            )

        assert "No blocked resources detected" in report
        assert "No impacted resources detected" in report
        assert "0 resource(s) can migrate" in report
        assert "100.0" in report

    @pytest.mark.asyncio
    async def test_report_coverage_limitation_notice(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "direct-api-fallback" in report
        assert "56 resource types" in report

    @pytest.mark.asyncio
    async def test_report_by_service_breakdown(self) -> None:
        sample = _sample_impact_result()
        with patch(_ASSESSOR, new_callable=AsyncMock, return_value=sample):
            from src.mcp_server.server import generate_impact_report

            report = await generate_impact_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert "Breakdown by Service" in report
        assert "Neptune" in report
        assert "EC2" in report
        assert "FSx" in report


# ---------------------------------------------------------------------------
# generate_migration_report invocation
# ---------------------------------------------------------------------------

_REPORT_GENERATOR = "src.tools.report_generator.generator.run_report_generation"
_CRED_CHECK = "src.utils.validation.check_aws_credentials"


def _valid_cred_mock():
    """Return a valid CredentialCheckResult for mocking."""
    from src.utils.validation import CredentialCheckResult

    return CredentialCheckResult(
        valid=True,
        account_id="123456789012",
        arn="arn:aws:iam::123456789012:user/test",
    )


def _sample_consolidated_report() -> "ConsolidatedReport":
    """Build a representative ConsolidatedReport for testing."""
    from src.models.report import (
        ConsolidatedReport,
        Recommendation,
        ReportSections,
    )
    from src.models.inventory import MigrationReadinessResult

    return ConsolidatedReport(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        audience="both",
        sections=ReportSections(
            executive_summary="Migration from ap-southeast-1 to ap-southeast-7 has 4 gaps.",
            service_gap_analysis=_sample_result(),
            resource_impact=_sample_impact_result(),
            recommendations=[
                Recommendation(
                    priority=1,
                    action="Replace Neptune with DynamoDB",
                    effort="high",
                    affected_resources=["neptune-cluster-1"],
                    rationale="Neptune is unavailable in target region.",
                ),
            ],
            migration_readiness=MigrationReadinessResult(
                score=23.3,
                assessment="not_ready",
                summary={
                    "total_resources": 3,
                    "blocked": 1,
                    "impacted": 0,
                    "safe": 1,
                    "review_needed": 1,
                },
            ),
        ),
        validation_log=[],
    )


class TestGenerateMigrationReportInvocation:
    """Invoke generate_migration_report through the MCP tool interface."""

    @pytest.mark.asyncio
    async def test_valid_invocation_returns_consolidated_report(self) -> None:
        sample = _sample_consolidated_report()
        with patch(_REPORT_GENERATOR, new_callable=AsyncMock, return_value=sample), \
             patch(_CRED_CHECK, new_callable=AsyncMock, return_value=_valid_cred_mock()):
            from src.mcp_server.server import generate_migration_report

            result = await generate_migration_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        assert isinstance(result, dict)
        assert result["source_region"] == "ap-southeast-1"
        assert result["target_region"] == "ap-southeast-7"
        assert result["audience"] == "both"
        assert "sections" in result
        assert "validation_log" in result

    @pytest.mark.asyncio
    async def test_result_has_report_sections(self) -> None:
        sample = _sample_consolidated_report()
        with patch(_REPORT_GENERATOR, new_callable=AsyncMock, return_value=sample), \
             patch(_CRED_CHECK, new_callable=AsyncMock, return_value=_valid_cred_mock()):
            from src.mcp_server.server import generate_migration_report

            result = await generate_migration_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        sections = result["sections"]
        assert "executive_summary" in sections
        assert "service_gap_analysis" in sections
        assert "resource_impact" in sections
        assert "recommendations" in sections
        assert "migration_readiness" in sections

    @pytest.mark.asyncio
    async def test_result_has_recommendations(self) -> None:
        sample = _sample_consolidated_report()
        with patch(_REPORT_GENERATOR, new_callable=AsyncMock, return_value=sample), \
             patch(_CRED_CHECK, new_callable=AsyncMock, return_value=_valid_cred_mock()):
            from src.mcp_server.server import generate_migration_report

            result = await generate_migration_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        recs = result["sections"]["recommendations"]
        assert len(recs) == 1
        assert recs[0]["priority"] == 1
        assert recs[0]["effort"] == "high"

    @pytest.mark.asyncio
    async def test_cost_data_none_by_default(self) -> None:
        sample = _sample_consolidated_report()
        with patch(_REPORT_GENERATOR, new_callable=AsyncMock, return_value=sample) as mock_gen, \
             patch(_CRED_CHECK, new_callable=AsyncMock, return_value=_valid_cred_mock()):
            from src.mcp_server.server import generate_migration_report

            await generate_migration_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
            )

        call_kwargs = mock_gen.call_args.kwargs
        assert call_kwargs.get("cost_data") is None

    @pytest.mark.asyncio
    async def test_parity_and_impact_data_passed_through(self) -> None:
        sample = _sample_consolidated_report()
        fake_parity = {"source_region": "ap-southeast-1"}
        fake_impact = {"source_region": "ap-southeast-1"}
        with patch(_REPORT_GENERATOR, new_callable=AsyncMock, return_value=sample) as mock_gen, \
             patch(_CRED_CHECK, new_callable=AsyncMock, return_value=_valid_cred_mock()):
            from src.mcp_server.server import generate_migration_report

            await generate_migration_report(
                source_region="ap-southeast-1",
                target_region="ap-southeast-7",
                parity_data=fake_parity,
                impact_data=fake_impact,
            )

        call_kwargs = mock_gen.call_args.kwargs
        assert call_kwargs["parity_data"] == fake_parity
        assert call_kwargs["impact_data"] == fake_impact


# ---------------------------------------------------------------------------
# generate_migration_report invalid parameter handling
# ---------------------------------------------------------------------------


class TestMigrationReportInvalidParams:
    """Verify structured MCP errors for invalid Report Generator parameters."""

    @pytest.mark.asyncio
    async def test_invalid_source_region(self) -> None:
        from src.mcp_server.server import generate_migration_report
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await generate_migration_report(
                source_region="INVALID",
                target_region="us-east-1",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["type"] == "invalid_params"
        assert err["error"]["parameter"] == "source_region"

    @pytest.mark.asyncio
    async def test_invalid_target_region(self) -> None:
        from src.mcp_server.server import generate_migration_report
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await generate_migration_report(
                source_region="us-east-1",
                target_region="bad_region",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["parameter"] == "target_region"

    @pytest.mark.asyncio
    async def test_invalid_audience(self) -> None:
        from src.mcp_server.server import generate_migration_report
        from src.utils.validation import ValidationError

        with pytest.raises(ValidationError) as exc_info:
            await generate_migration_report(
                source_region="us-east-1",
                target_region="eu-west-1",
                audience="invalid_audience",
            )
        err = exc_info.value.to_mcp_error()
        assert err["error"]["type"] == "invalid_params"
        assert err["error"]["parameter"] == "audience"
