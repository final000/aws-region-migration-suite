"""Tests for Parity Analyzer orchestration (analyzer.py)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.models.parity import (
    FeatureGap,
    ParityResult,
    ServiceGap,
    SkuGap,
    StaleEntry,
    SubServiceGap,
)
from src.tools.parity_analyzer.analyzer import run_parity_analysis

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_SAMPLE_SERVICE_GAPS = [
    ServiceGap(service="kinesis"),
    ServiceGap(service="redshift"),
]

_SAMPLE_SUB_SERVICE_GAPS = [
    SubServiceGap(service="s3", sub_service="s3-outposts", endpoint_key="us-east-1"),
]

_SAMPLE_FEATURE_GAPS = [
    FeatureGap(
        service="Lambda",
        feature="SnapStart",
        detection_method="api_call",
        confidence="verified via live AWS API",
    ),
]

_SAMPLE_STALE_ENTRIES = [
    StaleEntry(
        service="Lambda",
        feature="SnapStart",
        last_verified="2024-01-01",
        source_url="https://docs.aws.amazon.com/lambda",
    ),
]

_SAMPLE_SKU_GAPS = [
    SkuGap(service="EC2", sku="m7g.xlarge", instance_type="m7g.xlarge"),
]

_L0 = "src.tools.parity_analyzer.analyzer.detect_knowledge_gaps"
_L1 = "src.tools.parity_analyzer.analyzer.detect_service_gaps"
_L2 = "src.tools.parity_analyzer.analyzer.detect_sub_service_gaps"
_L3 = "src.tools.parity_analyzer.analyzer.detect_feature_gaps"
_L4 = "src.tools.parity_analyzer.analyzer.detect_sku_gaps"

# Mock valid credentials so the analyzer doesn't skip layers
_VALID_CRED = "src.utils.validation.check_aws_credentials"

def _mock_valid_cred():
    from src.utils.validation import CredentialCheckResult
    return AsyncMock(return_value=CredentialCheckResult(
        valid=True, account_id="123456789012", arn="arn:aws:iam::123456789012:user/test",
    ))


@pytest.fixture(autouse=True)
def _always_valid_credentials():
    """All analyzer tests assume valid credentials."""
    with patch(_VALID_CRED, _mock_valid_cred()):
        yield


def _patch_all_layers(
    l0=None, l1=None, l2=None, l3=None, l4=None,
):
    """Return a context-manager stack that patches all five layer functions."""
    from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

    l0 = l0 if l0 is not None else AsyncMock(return_value=Layer0Result())
    l1 = l1 if l1 is not None else AsyncMock(return_value=[])
    l2 = l2 if l2 is not None else AsyncMock(return_value=[])
    l3 = l3 if l3 is not None else AsyncMock(return_value=([], []))
    l4 = l4 if l4 is not None else AsyncMock(return_value=[])
    return (
        patch(_L0, l0),
        patch(_L1, l1),
        patch(_L2, l2),
        patch(_L3, l3),
        patch(_L4, l4),
    )


# ---------------------------------------------------------------------------
# Check-level routing tests
# ---------------------------------------------------------------------------


class TestCheckLevelRouting:
    @pytest.mark.asyncio
    async def test_service_level_runs_only_layer1(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="service")

        l0.assert_called_once()
        l1.assert_called_once()
        l2.assert_not_called()
        l3.assert_not_called()
        l4.assert_not_called()
        assert result.check_level == "service"
        assert len(result.gaps.service_level) == 2
        assert result.gaps.sub_service_level == []
        assert result.gaps.feature_level == []
        assert result.gaps.sku_level == []

    @pytest.mark.asyncio
    async def test_feature_level_runs_layers_1_2_3(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=_SAMPLE_SUB_SERVICE_GAPS)
        l3 = AsyncMock(return_value=(_SAMPLE_FEATURE_GAPS, _SAMPLE_STALE_ENTRIES))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="feature")

        l0.assert_called_once()
        l1.assert_called_once()
        l2.assert_called_once()
        l3.assert_called_once()
        l4.assert_not_called()
        assert len(result.gaps.service_level) == 2
        assert len(result.gaps.sub_service_level) == 1
        assert len(result.gaps.feature_level) == 1
        assert result.gaps.sku_level == []

    @pytest.mark.asyncio
    async def test_sku_level_runs_all_layers(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=_SAMPLE_SUB_SERVICE_GAPS)
        l3 = AsyncMock(return_value=(_SAMPLE_FEATURE_GAPS, []))
        l4 = AsyncMock(return_value=_SAMPLE_SKU_GAPS)

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="sku")

        l0.assert_called_once()
        l1.assert_called_once()
        l2.assert_called_once()
        l3.assert_called_once()
        l4.assert_called_once()
        assert len(result.gaps.sku_level) == 1

    @pytest.mark.asyncio
    async def test_default_check_level_is_feature(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=[])
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3")

        # Default is "feature" → layers 0, 1, 2, 3 called; layer 4 not called
        l0.assert_called_once()
        l1.assert_called_once()
        l2.assert_called_once()
        l3.assert_called_once()
        l4.assert_not_called()
        assert result.check_level == "feature"


# ---------------------------------------------------------------------------
# Services filter tests
# ---------------------------------------------------------------------------


class TestServicesFilter:
    @pytest.mark.asyncio
    async def test_filter_passed_to_layers(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=[])
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            await run_parity_analysis(
                "us-east-1", "ap-southeast-3",
                check_level="sku",
                services_filter=["ec2", "rds"],
            )

        # Each layer should receive the filter
        l0.assert_called_once_with("us-east-1", "ap-southeast-3", ["ec2", "rds"])
        l1.assert_called_once_with("us-east-1", "ap-southeast-3", ["ec2", "rds"])
        l2.assert_called_once_with("us-east-1", "ap-southeast-3", ["ec2", "rds"])
        l3.assert_called_once_with("us-east-1", "ap-southeast-3", ["ec2", "rds"])
        l4.assert_called_once_with("us-east-1", "ap-southeast-3", ["ec2", "rds"])

    @pytest.mark.asyncio
    async def test_empty_filter_treated_as_none(self) -> None:
        """An empty list should be normalised to None (analyse all services)."""
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=[])
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            await run_parity_analysis(
                "us-east-1", "ap-southeast-3",
                check_level="service",
                services_filter=[],
            )

        l0.assert_called_once_with("us-east-1", "ap-southeast-3", None)
        l1.assert_called_once_with("us-east-1", "ap-southeast-3", None)

    @pytest.mark.asyncio
    async def test_none_filter_passed_as_none(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=[])
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3):
            await run_parity_analysis(
                "us-east-1", "ap-southeast-3",
                services_filter=None,
            )

        l0.assert_called_once_with("us-east-1", "ap-southeast-3", None)
        l1.assert_called_once_with("us-east-1", "ap-southeast-3", None)


# ---------------------------------------------------------------------------
# Summary and output structure tests
# ---------------------------------------------------------------------------


class TestParityResultAssembly:
    @pytest.mark.asyncio
    async def test_summary_counts_correct(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=_SAMPLE_SUB_SERVICE_GAPS)
        l3 = AsyncMock(return_value=(_SAMPLE_FEATURE_GAPS, _SAMPLE_STALE_ENTRIES))
        l4 = AsyncMock(return_value=_SAMPLE_SKU_GAPS)

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="sku")

        assert result.summary.total_gaps == 5  # 2 + 1 + 1 + 1
        assert result.summary.by_severity["service"] == 2
        assert result.summary.by_severity["sub_service"] == 1
        assert result.summary.by_severity["feature"] == 1
        assert result.summary.by_severity["sku"] == 1

    @pytest.mark.asyncio
    async def test_stale_overrides_populated(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=[])
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], _SAMPLE_STALE_ENTRIES))

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="feature")

        assert len(result.stale_overrides) == 1
        assert result.stale_overrides[0].service == "Lambda"

    @pytest.mark.asyncio
    async def test_stale_overrides_empty_when_layer3_not_run(self) -> None:
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=[])
        l3 = AsyncMock(return_value=([], []))
        l4 = AsyncMock(return_value=[])

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="service")

        assert result.stale_overrides == []

    @pytest.mark.asyncio
    async def test_result_regions_and_level(self) -> None:
        patches = _patch_all_layers()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            result = await run_parity_analysis("us-east-1", "eu-west-1", check_level="sku")

        assert result.source_region == "us-east-1"
        assert result.target_region == "eu-west-1"
        assert result.check_level == "sku"

    @pytest.mark.asyncio
    async def test_result_is_parity_result_model(self) -> None:
        patches = _patch_all_layers()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            result = await run_parity_analysis("us-east-1", "eu-west-1")

        assert isinstance(result, ParityResult)

    @pytest.mark.asyncio
    async def test_no_gaps_produces_zero_summary(self) -> None:
        patches = _patch_all_layers()
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            result = await run_parity_analysis("us-east-1", "us-east-1", check_level="sku")

        assert result.summary.total_gaps == 0
        assert all(v == 0 for v in result.summary.by_severity.values())

    @pytest.mark.asyncio
    async def test_model_dump_serializable(self) -> None:
        """Ensure the result can be serialized via model_dump (used by MCP server)."""
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        l0 = AsyncMock(return_value=Layer0Result())
        l1 = AsyncMock(return_value=_SAMPLE_SERVICE_GAPS)
        l2 = AsyncMock(return_value=_SAMPLE_SUB_SERVICE_GAPS)
        l3 = AsyncMock(return_value=(_SAMPLE_FEATURE_GAPS, _SAMPLE_STALE_ENTRIES))
        l4 = AsyncMock(return_value=_SAMPLE_SKU_GAPS)

        with patch(_L0, l0), patch(_L1, l1), patch(_L2, l2), patch(_L3, l3), patch(_L4, l4):
            result = await run_parity_analysis("us-east-1", "ap-southeast-3", check_level="sku")

        dumped = result.model_dump()
        assert isinstance(dumped, dict)
        assert dumped["source_region"] == "us-east-1"
        assert dumped["summary"]["total_gaps"] == 5
        assert len(dumped["gaps"]["service_level"]) == 2
        assert len(dumped["stale_overrides"]) == 1
        assert "knowledge_mcp_unavailable" in dumped
        assert "cross_validation_discrepancies" in dumped
