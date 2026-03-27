"""Tests for Layer 4 — SKU-level parity detection."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.models.parity import SkuGap
from src.tools.parity_analyzer.layer4_sku import (
    SKU_CHECKS,
    _compute_sku_gaps,
    _get_ec2_instance_types,
    _get_elasticache_node_types,
    _get_rds_instance_classes,
    detect_sku_gaps,
)

_MOD = "src.tools.parity_analyzer.layer4_sku"

# ---------------------------------------------------------------------------
# Fake data
# ---------------------------------------------------------------------------

SOURCE_EC2 = {"m5.large", "m5.xlarge", "c5.large", "p4d.24xlarge"}
TARGET_EC2 = {"m5.large", "m5.xlarge", "c5.large"}

SOURCE_RDS = {"db.r5.large", "db.r6g.large", "db.t3.micro"}
TARGET_RDS = {"db.r5.large", "db.t3.micro"}

SOURCE_ELASTICACHE = {"cache.r6g.large", "cache.m5.large"}
TARGET_ELASTICACHE = {"cache.r6g.large", "cache.m5.large"}


def _mock_fetch(region_map: dict[str, set[str]]):
    """Return a fetch function that returns sets based on region."""
    def _fetch(region: str) -> set[str]:
        return region_map.get(region, set())
    return _fetch


# ---------------------------------------------------------------------------
# Unit tests for individual fetch helpers
# ---------------------------------------------------------------------------


class TestGetEc2InstanceTypes:
    def test_collects_instance_types(self) -> None:
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            {
                "InstanceTypeOfferings": [
                    {"InstanceType": "m5.large"},
                    {"InstanceType": "c5.xlarge"},
                ]
            },
            {
                "InstanceTypeOfferings": [
                    {"InstanceType": "t3.micro"},
                ]
            },
        ]
        mock_client.get_paginator.return_value = mock_paginator

        with patch(f"{_MOD}.boto3.client", return_value=mock_client):
            result = _get_ec2_instance_types("us-east-1")

        assert result == {"m5.large", "c5.xlarge", "t3.micro"}
        mock_client.get_paginator.assert_called_once_with("describe_instance_type_offerings")

    def test_returns_empty_on_no_offerings(self) -> None:
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [{"InstanceTypeOfferings": []}]
        mock_client.get_paginator.return_value = mock_paginator

        with patch(f"{_MOD}.boto3.client", return_value=mock_client):
            result = _get_ec2_instance_types("us-east-1")

        assert result == set()


class TestGetRdsInstanceClasses:
    def test_collects_instance_classes(self) -> None:
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            {
                "OrderableDBInstanceOptions": [
                    {"DBInstanceClass": "db.r5.large"},
                    {"DBInstanceClass": "db.t3.micro"},
                ]
            },
        ]
        mock_client.get_paginator.return_value = mock_paginator

        with patch(f"{_MOD}.boto3.client", return_value=mock_client):
            result = _get_rds_instance_classes("us-east-1")

        assert result == {"db.r5.large", "db.t3.micro"}


class TestGetElastiCacheNodeTypes:
    def test_collects_node_types(self) -> None:
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            {
                "ReservedCacheNodesOfferings": [
                    {"CacheNodeType": "cache.r6g.large"},
                    {"CacheNodeType": "cache.m5.large"},
                ]
            },
        ]
        mock_client.get_paginator.return_value = mock_paginator

        with patch(f"{_MOD}.boto3.client", return_value=mock_client):
            result = _get_elasticache_node_types("us-east-1")

        assert result == {"cache.r6g.large", "cache.m5.large"}



# ---------------------------------------------------------------------------
# Unit tests for _compute_sku_gaps (sync core)
# ---------------------------------------------------------------------------


class TestComputeSkuGaps:
    def test_detects_missing_ec2_instance_types(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        ec2_gaps = [g for g in gaps if g.service == "EC2"]
        assert len(ec2_gaps) == 1
        assert ec2_gaps[0].sku == "p4d.24xlarge"
        assert ec2_gaps[0].instance_type == "p4d.24xlarge"

    def test_detects_missing_rds_instance_classes(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        rds_gaps = [g for g in gaps if g.service == "RDS"]
        assert len(rds_gaps) == 1
        assert rds_gaps[0].sku == "db.r6g.large"

    def test_no_gaps_when_identical(self) -> None:
        same = {"m5.large", "c5.large"}
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": same, "us-east-1": same,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": set(), "us-east-1": set(),
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": set(), "us-east-1": set(),
        })):
            gaps = _compute_sku_gaps("us-east-1", "us-east-1")
        assert gaps == []

    def test_services_filter_restricts_output(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })):
            gaps = _compute_sku_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["EC2"]
            )

        assert all(g.service == "EC2" for g in gaps)
        assert len(gaps) == 1

    def test_services_filter_case_insensitive(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })):
            gaps = _compute_sku_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["ec2"]
            )

        assert len(gaps) == 1
        assert gaps[0].service == "EC2"

    def test_results_sorted_by_service_and_sku(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        keys = [(g.service, g.sku) for g in gaps]
        assert keys == sorted(keys)

    def test_skips_service_on_source_fetch_error(self) -> None:
        def _fail(region: str) -> set[str]:
            raise Exception("API error")

        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_fail), \
             patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
                 "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
             })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
                 "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
             })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        # EC2 should be skipped, only RDS gap remains
        services = {g.service for g in gaps}
        assert "EC2" not in services
        assert "RDS" in services

    def test_skips_service_on_target_fetch_error(self) -> None:
        call_count = {"n": 0}

        def _ec2_fetch(region: str) -> set[str]:
            call_count["n"] += 1
            if call_count["n"] == 1:
                return SOURCE_EC2  # source succeeds
            raise Exception("target API error")

        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_ec2_fetch), \
             patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
                 "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
             })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
                 "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
             })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        services = {g.service for g in gaps}
        assert "EC2" not in services

    def test_empty_source_produces_no_gaps(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": set(), "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": set(), "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": set(), "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")
        assert gaps == []

    def test_no_elasticache_gaps_when_identical(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = _compute_sku_gaps("us-east-1", "ap-southeast-3")

        elasticache_gaps = [g for g in gaps if g.service == "ElastiCache"]
        assert elasticache_gaps == []


# ---------------------------------------------------------------------------
# Unit tests for the async entry point
# ---------------------------------------------------------------------------


class TestDetectSkuGaps:
    @pytest.mark.asyncio
    async def test_async_detects_gaps(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = await detect_sku_gaps("us-east-1", "ap-southeast-3")

        services = {g.service for g in gaps}
        assert "EC2" in services
        assert "RDS" in services

    @pytest.mark.asyncio
    async def test_gap_model_fields(self) -> None:
        with patch(f"{_MOD}._get_ec2_instance_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_EC2, "ap-southeast-3": TARGET_EC2,
        })), patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })), patch(f"{_MOD}._get_elasticache_node_types", side_effect=_mock_fetch({
            "us-east-1": SOURCE_ELASTICACHE, "ap-southeast-3": TARGET_ELASTICACHE,
        })):
            gaps = await detect_sku_gaps("us-east-1", "ap-southeast-3")

        assert len(gaps) > 0
        for gap in gaps:
            assert isinstance(gap, SkuGap)
            assert gap.layer == "sku"
            assert gap.confidence == "verified via live AWS API"
            assert gap.sku != ""
            assert gap.instance_type is not None

    @pytest.mark.asyncio
    async def test_async_with_filter(self) -> None:
        with patch(f"{_MOD}._get_rds_instance_classes", side_effect=_mock_fetch({
            "us-east-1": SOURCE_RDS, "ap-southeast-3": TARGET_RDS,
        })):
            gaps = await detect_sku_gaps(
                "us-east-1", "ap-southeast-3", services_filter=["RDS"]
            )

        assert len(gaps) == 1
        assert gaps[0].service == "RDS"

    @pytest.mark.asyncio
    async def test_filter_with_nonexistent_service(self) -> None:
        gaps = await detect_sku_gaps(
            "us-east-1", "ap-southeast-3", services_filter=["nonexistent"]
        )
        assert gaps == []
