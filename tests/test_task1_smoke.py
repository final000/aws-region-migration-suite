"""Smoke tests for Task 1: project structure, validation, and MCP server."""

import pytest

from src.utils.validation import (
    ValidationError,
    validate_audience,
    validate_check_level,
    validate_region_code,
)


# ---------------------------------------------------------------------------
# Validation tests
# ---------------------------------------------------------------------------

class TestRegionValidation:
    """validate_region_code accepts valid codes and rejects invalid ones."""

    @pytest.mark.parametrize("region", [
        "us-east-1",
        "us-west-2",
        "eu-west-1",
        "ap-southeast-3",
        "me-south-1",
        "af-south-1",
        "il-central-1",
    ])
    def test_valid_regions(self, region: str) -> None:
        validate_region_code(region, "source_region")  # should not raise

    @pytest.mark.parametrize("region", [
        "",
        "us_east_1",
        "US-EAST-1",
        "useast1",
        "us-east-",
        "us-east-1a",
        "x-y-1",
    ])
    def test_invalid_regions(self, region: str) -> None:
        with pytest.raises(ValidationError) as exc_info:
            validate_region_code(region, "source_region")
        err = exc_info.value.to_mcp_error()
        assert err["error"]["type"] == "invalid_params"
        assert err["error"]["parameter"] == "source_region"


class TestCheckLevelValidation:
    @pytest.mark.parametrize("level", ["service", "feature", "sku"])
    def test_valid_levels(self, level: str) -> None:
        validate_check_level(level)

    @pytest.mark.parametrize("level", ["", "all", "SERVICE", "features"])
    def test_invalid_levels(self, level: str) -> None:
        with pytest.raises(ValidationError) as exc_info:
            validate_check_level(level)
        assert exc_info.value.parameter == "check_level"


class TestAudienceValidation:
    @pytest.mark.parametrize("audience", ["executive", "technical", "both"])
    def test_valid_audiences(self, audience: str) -> None:
        validate_audience(audience)

    @pytest.mark.parametrize("audience", ["", "all", "EXECUTIVE", "summary"])
    def test_invalid_audiences(self, audience: str) -> None:
        with pytest.raises(ValidationError) as exc_info:
            validate_audience(audience)
        assert exc_info.value.parameter == "audience"


# ---------------------------------------------------------------------------
# MCP server tool registration tests
# ---------------------------------------------------------------------------

class TestMCPToolRegistration:
    """Verify all v1 tools are registered."""

    def test_server_has_expected_tools(self) -> None:
        from src.mcp_server.server import mcp

        tools = mcp._tool_manager._tools
        tool_names = set(tools.keys())
        expected = {
            "analyze_service_parity",
            "generate_parity_report",
            "assess_migration_impact",
            "generate_impact_report",
            "generate_migration_report",
        }
        assert tool_names == expected, f"Got {tool_names}"


# ---------------------------------------------------------------------------
# Data model tests
# ---------------------------------------------------------------------------

class TestDataModels:
    """Verify Pydantic models instantiate correctly."""

    def test_parity_result_defaults(self) -> None:
        from src.models.parity import ParityResult

        r = ParityResult(
            source_region="us-east-1",
            target_region="eu-west-1",
            check_level="feature",
        )
        assert r.gaps.service_level == []
        assert r.summary.total_gaps == 0

    def test_cost_comparison_result_defaults(self) -> None:
        from src.models.cost import CostComparisonResult

        r = CostComparisonResult(
            source_region="us-east-1",
            target_region="eu-west-1",
        )
        assert r.time_period_days == 30
        assert r.totals.source_total == 0.0
        assert r.data_transfer_estimate is None

    def test_classified_resource(self) -> None:
        from src.models.inventory import (
            ClassifiedResource,
            DiscoveredResource,
        )

        res = DiscoveredResource(
            resource_id="i-abc123",
            resource_type="AWS::EC2::Instance",
            service="EC2",
            region="us-east-1",
        )
        classified = ClassifiedResource(resource=res, status="safe")
        assert classified.reason is None
        assert classified.status == "safe"

    def test_consolidated_report_defaults(self) -> None:
        from src.models.report import ConsolidatedReport

        r = ConsolidatedReport(
            source_region="us-east-1",
            target_region="eu-west-1",
        )
        assert r.audience == "both"
        assert r.validation_log == []
