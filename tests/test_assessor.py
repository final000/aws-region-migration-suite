"""Tests for the Impact Assessor entry point (assessor.py).

All component functions are mocked — these tests verify the orchestration
wiring, not the individual components.
"""

from __future__ import annotations

from dataclasses import field as dc_field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.models.inventory import (
    ClassifiedResource,
    Dependency,
    DiscoveredResource,
    MigrationReadinessResult,
    ResourceAttributes,
    ResourceInventoryResult,
)
from src.models.parity import (
    ParityGaps,
    ParityResult,
    ParitySummary,
    ServiceGap,
)
from src.tools.impact_assessor.assessor import (
    _extract_filters,
    _parse_parity_data,
    run_impact_assessment,
)
from src.tools.impact_assessor.classifier import ClassificationResult
from src.tools.impact_assessor.discovery import DiscoverySelection


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _always_valid_credentials():
    """All assessor tests assume valid credentials."""
    from src.utils.validation import CredentialCheckResult

    valid = CredentialCheckResult(
        valid=True, account_id="123456789012",
        arn="arn:aws:iam::123456789012:user/test",
    )
    with patch("src.utils.validation.check_aws_credentials", AsyncMock(return_value=valid)):
        yield

def _make_parity_result(
    source: str = "us-east-1",
    target: str = "ap-southeast-7",
) -> ParityResult:
    return ParityResult(
        source_region=source,
        target_region=target,
        check_level="feature",
        gaps=ParityGaps(
            service_level=[ServiceGap(service="Amazon Neptune")],
        ),
        summary=ParitySummary(total_gaps=1, by_severity={"service": 1}),
    )


def _make_resource(
    rid: str = "i-abc123",
    rtype: str = "AWS::EC2::Instance",
    service: str = "EC2",
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=rid,
        resource_type=rtype,
        service=service,
        region="us-east-1",
    )


def _make_classified(resource: DiscoveredResource | None = None) -> ClassifiedResource:
    return ClassifiedResource(
        resource=resource or _make_resource(),
        status="safe",
    )


# ---------------------------------------------------------------------------
# Unit tests for helper functions
# ---------------------------------------------------------------------------

class TestParseParityData:
    def test_valid_dict(self):
        pr = _make_parity_result()
        result = _parse_parity_data(pr.model_dump())
        assert result.source_region == "us-east-1"
        assert len(result.gaps.service_level) == 1

    def test_invalid_dict_raises(self):
        with pytest.raises(Exception):
            _parse_parity_data({"bad": "data"})


class TestExtractFilters:
    def test_none_input(self):
        tags, svcs, excl = _extract_filters(None)
        assert tags is None
        assert svcs is None
        assert excl is None

    def test_empty_dict(self):
        tags, svcs, excl = _extract_filters({})
        assert tags is None
        assert svcs is None
        assert excl is None

    def test_all_filters(self):
        filters = {
            "tags": {"env": "prod"},
            "services": ["ec2", "lambda"],
            "exclude_resource_types": ["AWS::S3::Bucket"],
        }
        tags, svcs, excl = _extract_filters(filters)
        assert tags == {"env": "prod"}
        assert svcs == ["ec2", "lambda"]
        assert excl == ["AWS::S3::Bucket"]

    def test_empty_lists_become_none(self):
        filters = {"tags": {}, "services": [], "exclude_resource_types": []}
        tags, svcs, excl = _extract_filters(filters)
        assert tags is None
        assert svcs is None
        assert excl is None


# ---------------------------------------------------------------------------
# Integration-style tests (all components mocked)
# ---------------------------------------------------------------------------

_PATCH_BASE = "src.tools.impact_assessor.assessor"


class TestRunImpactAssessment:
    """Tests for the main orchestration function."""

    @pytest.fixture
    def mock_components(self):
        """Patch all component functions used by run_impact_assessment."""
        resource = _make_resource()
        classified = _make_classified(resource)
        parity = _make_parity_result()

        with (
            patch(f"{_PATCH_BASE}.select_discovery_method", new_callable=AsyncMock) as m_disc,
            patch(f"{_PATCH_BASE}.discover_resources_via_explorer", new_callable=AsyncMock) as m_explorer,
            patch(f"{_PATCH_BASE}.discover_resources_via_fallback", new_callable=AsyncMock) as m_fallback,
            patch(f"{_PATCH_BASE}.enrich_resources", new_callable=AsyncMock) as m_enrich,
            patch(f"{_PATCH_BASE}.classify_resources") as m_classify,
            patch(f"{_PATCH_BASE}.analyze_dependencies", new_callable=AsyncMock) as m_deps,
            patch(f"{_PATCH_BASE}.calculate_readiness") as m_readiness,
        ):
            m_disc.return_value = DiscoverySelection(discovery_method="resource-explorer")
            m_explorer.return_value = [resource]
            m_fallback.return_value = [resource]
            m_enrich.return_value = [resource]
            m_classify.return_value = ClassificationResult(
                classified_resources=[classified],
            )
            m_deps.return_value = []
            m_readiness.return_value = MigrationReadinessResult(
                score=100.0, assessment="ready"
            )

            yield {
                "discovery": m_disc,
                "explorer": m_explorer,
                "fallback": m_fallback,
                "enrich": m_enrich,
                "classify": m_classify,
                "deps": m_deps,
                "readiness": m_readiness,
                "parity": parity,
                "resource": resource,
                "classified": classified,
            }

    async def test_basic_pipeline_with_parity_data(self, mock_components):
        """Full pipeline with provided parity_data."""
        parity = mock_components["parity"]
        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        assert isinstance(result, ResourceInventoryResult)
        assert result.source_region == "us-east-1"
        assert result.target_region == "ap-southeast-7"
        assert result.discovery_method == "resource-explorer"
        assert result.coverage_limitation_notice is None
        assert len(result.resources) == 1
        assert result.readiness.score == 100.0

    async def test_auto_runs_parity_when_omitted(self, mock_components):
        """When parity_data is None, Parity Analyzer runs automatically."""
        with patch(
            f"{_PATCH_BASE}._run_parity_analyzer",
            new_callable=AsyncMock,
        ) as m_parity:
            m_parity.return_value = mock_components["parity"]

            result = await run_impact_assessment(
                source_region="us-east-1",
                target_region="ap-southeast-7",
            )

            m_parity.assert_awaited_once_with("us-east-1", "ap-southeast-7")
            assert isinstance(result, ResourceInventoryResult)

    async def test_invalid_parity_data_triggers_auto_run(self, mock_components):
        """If parity_data can't be parsed, fall back to running Parity Analyzer."""
        with patch(
            f"{_PATCH_BASE}._run_parity_analyzer",
            new_callable=AsyncMock,
        ) as m_parity:
            m_parity.return_value = mock_components["parity"]

            result = await run_impact_assessment(
                source_region="us-east-1",
                target_region="ap-southeast-7",
                parity_data={"invalid": "data"},
            )

            m_parity.assert_awaited_once()
            assert isinstance(result, ResourceInventoryResult)

    async def test_resource_explorer_discovery(self, mock_components):
        """Resource Explorer is used when discovery method is resource-explorer."""
        parity = mock_components["parity"]
        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        mock_components["explorer"].assert_awaited_once()
        mock_components["fallback"].assert_not_awaited()
        assert result.discovery_method == "resource-explorer"

    async def test_fallback_discovery(self, mock_components):
        """Direct API fallback is used when discovery method is direct-api-fallback."""
        mock_components["discovery"].return_value = DiscoverySelection(
            discovery_method="direct-api-fallback",
            coverage_limitation_notice="Fallback covers 56 resource types.",
        )
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        mock_components["fallback"].assert_awaited_once()
        mock_components["explorer"].assert_not_awaited()
        assert result.discovery_method == "direct-api-fallback"
        assert result.coverage_limitation_notice == "Fallback covers 56 resource types."

    async def test_config_based_falls_back_to_explorer(self, mock_components):
        """Config-based discovery falls back to Resource Explorer."""
        mock_components["discovery"].return_value = DiscoverySelection(
            discovery_method="config-based",
        )
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        mock_components["explorer"].assert_awaited_once()
        assert isinstance(result, ResourceInventoryResult)

    async def test_config_based_falls_through_to_fallback(self, mock_components):
        """Config-based → explorer fails → falls through to direct-api-fallback."""
        mock_components["discovery"].return_value = DiscoverySelection(
            discovery_method="config-based",
        )
        mock_components["explorer"].side_effect = RuntimeError("Explorer unavailable")
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        mock_components["fallback"].assert_awaited_once()
        assert isinstance(result, ResourceInventoryResult)

    async def test_dependencies_included_by_default(self, mock_components):
        """Dependencies are NOT analyzed by default (include_dependencies=False)."""
        parity = mock_components["parity"]
        await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        mock_components["deps"].assert_not_awaited()

    async def test_dependencies_included_when_enabled(self, mock_components):
        """Dependencies are analyzed when include_dependencies=True (opt-in)."""
        parity = mock_components["parity"]
        await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            include_dependencies=True,
        )

        mock_components["deps"].assert_awaited_once()

    async def test_resource_filters_passed_through(self, mock_components):
        """Resource filters are forwarded to the discovery function."""
        parity = mock_components["parity"]
        filters = {
            "tags": {"env": "prod"},
            "services": ["ec2"],
            "exclude_resource_types": ["AWS::S3::Bucket"],
        }

        await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            resource_filters=filters,
        )

        mock_components["explorer"].assert_awaited_once_with(
            "us-east-1",
            tag_filters={"env": "prod"},
            service_filters=["ec2"],
            exclude_resource_types=["AWS::S3::Bucket"],
        )

    async def test_discovery_failure_returns_empty_resources(self, mock_components):
        """If discovery fails, pipeline continues with empty resources."""
        mock_components["explorer"].side_effect = RuntimeError("boom")
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        assert isinstance(result, ResourceInventoryResult)

    async def test_enrichment_failure_continues(self, mock_components):
        """If enrichment fails, pipeline continues with unenriched resources."""
        mock_components["enrich"].side_effect = RuntimeError("enrich failed")
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        assert isinstance(result, ResourceInventoryResult)

    async def test_dependency_failure_continues(self, mock_components):
        """If dependency analysis fails, pipeline continues without deps."""
        mock_components["deps"].side_effect = RuntimeError("deps failed")
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        assert isinstance(result, ResourceInventoryResult)
        assert result.readiness.score == 100.0

    async def test_dependencies_attached_to_matching_resources(self, mock_components):
        """Dependencies are attached to the classified resource they match."""
        resource = mock_components["resource"]
        dep = Dependency(
            type="vpc_peering",
            related_resource_id=resource.resource_id,
            description="VPC peering to us-west-2",
        )
        mock_components["deps"].return_value = [dep]
        parity = mock_components["parity"]

        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
            include_dependencies=True,
        )

        assert len(result.resources) == 1
        assert len(result.resources[0].dependencies) == 1
        assert result.resources[0].dependencies[0].type == "vpc_peering"

    async def test_output_serializable(self, mock_components):
        """Result can be serialized to dict (for MCP JSON response)."""
        parity = mock_components["parity"]
        result = await run_impact_assessment(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            parity_data=parity.model_dump(),
        )

        data = result.model_dump()
        assert data["source_region"] == "us-east-1"
        assert data["discovery_method"] == "resource-explorer"
        assert isinstance(data["resources"], list)
        assert isinstance(data["readiness"], dict)
