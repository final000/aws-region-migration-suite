"""Tests for Layer 2 — botocore sub-service parity detection."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from src.models.parity import SubServiceGap
from src.tools.parity_analyzer.layer2_botocore import (
    _collect_service_names_for_region,
    _compute_sub_service_gaps,
    detect_sub_service_gaps,
)

# ---------------------------------------------------------------------------
# Fixtures — fake endpoints.json partitions
# ---------------------------------------------------------------------------

FAKE_PARTITIONS = [
    {
        "partition": "aws",
        "services": {
            "ec2": {
                "endpoints": {
                    "us-east-1": {},
                    "eu-west-1": {},
                    "ap-southeast-3": {},
                }
            },
            "s3": {
                "endpoints": {
                    "us-east-1": {},
                    "eu-west-1": {},
                }
            },
            "lambda": {
                "endpoints": {
                    "us-east-1": {},
                }
            },
            "rds": {
                "endpoints": {
                    "us-east-1": {},
                    "eu-west-1": {},
                    "ap-southeast-3": {},
                }
            },
            "ecs": {
                "endpoints": {
                    "us-east-1": {},
                    "eu-west-1": {},
                }
            },
        },
    }
]

_PATCH_TARGET = "src.tools.parity_analyzer.layer2_botocore._load_endpoints_data"


# ---------------------------------------------------------------------------
# Unit tests for _collect_service_endpoints_for_region
# ---------------------------------------------------------------------------


class TestCollectServiceEndpoints:
    def test_collects_all_services_for_region(self) -> None:
        result = _collect_service_names_for_region(FAKE_PARTITIONS, "us-east-1")
        assert result == {"ec2", "s3", "lambda", "rds", "ecs"}

    def test_collects_subset_for_limited_region(self) -> None:
        result = _collect_service_names_for_region(FAKE_PARTITIONS, "ap-southeast-3")
        assert result == {"ec2", "rds"}

    def test_returns_empty_for_unknown_region(self) -> None:
        result = _collect_service_names_for_region(FAKE_PARTITIONS, "nonexistent-1")
        assert result == set()


# ---------------------------------------------------------------------------
# Unit tests for _compute_sub_service_gaps (sync core)
# ---------------------------------------------------------------------------


class TestComputeSubServiceGaps:
    def test_detects_missing_sub_services(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps("us-east-1", "ap-southeast-3")

        gap_services = {g.service for g in gaps}
        # s3, lambda, ecs are in us-east-1 but not ap-southeast-3
        assert "s3" in gap_services
        assert "lambda" in gap_services
        assert "ecs" in gap_services
        # ec2 and rds are in both
        assert "ec2" not in gap_services
        assert "rds" not in gap_services

    def test_no_gaps_when_identical(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps("us-east-1", "us-east-1")
        assert gaps == []

    def test_services_filter_restricts_output(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["lambda"]
            )
        assert len(gaps) == 1
        assert gaps[0].service == "lambda"

    def test_services_filter_case_insensitive(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["Lambda"]
            )
        assert len(gaps) == 1
        assert gaps[0].service == "lambda"

    def test_services_filter_excludes_non_missing(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["ec2"]
            )
        assert gaps == []

    def test_results_sorted(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps("us-east-1", "ap-southeast-3")
        services = [g.service for g in gaps]
        assert services == sorted(services)

    def test_empty_source_produces_no_gaps(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = _compute_sub_service_gaps("nonexistent-1", "us-east-1")
        assert gaps == []


# ---------------------------------------------------------------------------
# Unit tests for the async entry point
# ---------------------------------------------------------------------------


class TestDetectSubServiceGaps:
    @pytest.mark.asyncio
    async def test_async_detects_gaps(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = await detect_sub_service_gaps("us-east-1", "ap-southeast-3")

        gap_services = {g.service for g in gaps}
        assert "lambda" in gap_services
        assert "ec2" not in gap_services

    @pytest.mark.asyncio
    async def test_gap_model_fields(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = await detect_sub_service_gaps("us-east-1", "ap-southeast-3")

        assert len(gaps) > 0
        for gap in gaps:
            assert isinstance(gap, SubServiceGap)
            assert gap.layer == "sub_service"
            assert gap.confidence == "verified via live AWS API"
            assert gap.endpoint_key != ""
            assert gap.sub_service != ""

    @pytest.mark.asyncio
    async def test_async_with_filter(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = await detect_sub_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["s3", "ecs"]
            )
        gap_services = {g.service for g in gaps}
        assert gap_services == {"s3", "ecs"}

    @pytest.mark.asyncio
    async def test_filter_with_nonexistent_service(self) -> None:
        with patch(_PATCH_TARGET, return_value=FAKE_PARTITIONS):
            gaps = await detect_sub_service_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["nonexistent"]
            )
        assert gaps == []
