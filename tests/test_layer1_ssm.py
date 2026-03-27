"""Tests for Layer 1 — SSM service-level parity detection."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from src.models.parity import ServiceGap
from src.tools.parity_analyzer.layer1_ssm import detect_service_gaps


def _mock_list_services(region: str) -> set[str]:
    """Return canned service sets keyed by region for testing."""
    data = {
        "us-east-1": {"ec2", "s3", "lambda", "rds"},
        "ap-southeast-3": {"ec2", "s3"},
        "eu-west-1": {"ec2", "s3", "lambda"},
        "empty-region": set(),
    }
    return data.get(region, set())


_PATCH_TARGET = "src.tools.parity_analyzer.layer1_ssm._list_services_for_region"


class TestDetectServiceGaps:
    @pytest.mark.asyncio
    async def test_detects_missing_services(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps("us-east-1", "ap-southeast-3")

        gap_names = {g.service for g in gaps}
        assert "lambda" in gap_names
        assert "rds" in gap_names
        assert "ec2" not in gap_names
        assert "s3" not in gap_names

    @pytest.mark.asyncio
    async def test_no_gaps_when_identical(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps("eu-west-1", "eu-west-1")
        assert gaps == []

    @pytest.mark.asyncio
    async def test_services_filter_restricts_output(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["lambda", "rds"]
            )
        gap_names = {g.service for g in gaps}
        assert gap_names == {"lambda", "rds"}
        # s3 is also missing from target but not in filter
        assert "s3" not in gap_names

    @pytest.mark.asyncio
    async def test_services_filter_excludes_non_missing(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps(
                "us-east-1", "eu-west-1", services_filter=["ec2"]
            )
        # ec2 exists in both regions, so no gap
        assert gaps == []

    @pytest.mark.asyncio
    async def test_gap_model_fields(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps("eu-west-1", "empty-region")

        assert len(gaps) > 0
        for gap in gaps:
            assert isinstance(gap, ServiceGap)
            assert gap.layer == "service"
            assert gap.confidence == "verified via live AWS API"

    @pytest.mark.asyncio
    async def test_results_sorted_alphabetically(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps("us-east-1", "empty-region")

        names = [g.service for g in gaps]
        assert names == sorted(names)

    @pytest.mark.asyncio
    async def test_empty_source_produces_no_gaps(self) -> None:
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps("empty-region", "us-east-1")
        assert gaps == []

    @pytest.mark.asyncio
    async def test_filter_with_service_not_in_source(self) -> None:
        """Filter for a service that doesn't exist in source → no gap."""
        with patch(_PATCH_TARGET, side_effect=_mock_list_services):
            gaps = await detect_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["nonexistent"]
            )
        assert gaps == []
