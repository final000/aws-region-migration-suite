"""Tests for Layer 3 — feature-level parity detection."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

from src.models.parity import FeatureGap, StaleEntry
from src.tools.parity_analyzer.layer3_features import (
    FEATURE_CHECKS,
    _detect_api_gaps,
    _detect_curated_gaps,
    _run_feature_check,
    detect_feature_gaps,
)
from src.tools.parity_analyzer.overrides import FeatureOverrideEntry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_LAYER3_MOD = "src.tools.parity_analyzer.layer3_features"
_OVERRIDES_MOD = "src.tools.parity_analyzer.overrides"


def _make_boto_client_factory(region_responses: dict[str, dict]):
    """Return a mock ``boto3.client`` that dispatches by region + method."""

    def factory(service: str, region_name: str = ""):
        client = MagicMock()

        def _method_dispatcher(method_name: str):
            def _call(**kwargs):
                key = (region_name, service, method_name)
                if key in region_responses:
                    return region_responses[key]
                raise Exception(f"Simulated unavailable: {key}")
            return _call

        client.__getattr__ = _method_dispatcher
        return client

    return factory


# ---------------------------------------------------------------------------
# _run_feature_check
# ---------------------------------------------------------------------------


class TestRunFeatureCheck:
    def test_returns_true_when_available(self) -> None:
        entry = {
            "service": "ECS",
            "feature": "Fargate",
            "check": {
                "client": "ecs",
                "method": "describe_capacity_providers",
                "params": {"capacityProviders": ["FARGATE"]},
                "available_if": "len(response['capacityProviders']) > 0",
            },
        }
        mock_client = MagicMock()
        mock_client.describe_capacity_providers.return_value = {
            "capacityProviders": [{"name": "FARGATE"}]
        }
        with patch(f"{_LAYER3_MOD}.boto3.client", return_value=mock_client):
            assert _run_feature_check(entry, "us-east-1") is True

    def test_returns_false_when_empty_response(self) -> None:
        entry = {
            "service": "RDS",
            "feature": "Aurora Serverless v2",
            "check": {
                "client": "rds",
                "method": "describe_orderable_db_instance_options",
                "params": {"Engine": "aurora-mysql", "DBInstanceClass": "db.serverless"},
                "available_if": "len(response['OrderableDBInstanceOptions']) > 0",
            },
        }
        mock_client = MagicMock()
        mock_client.describe_orderable_db_instance_options.return_value = {
            "OrderableDBInstanceOptions": []
        }
        with patch(f"{_LAYER3_MOD}.boto3.client", return_value=mock_client):
            assert _run_feature_check(entry, "ap-southeast-3") is False

    def test_returns_false_on_exception(self) -> None:
        entry = {
            "service": "RDS",
            "feature": "Aurora Serverless v2",
            "check": {
                "client": "rds",
                "method": "describe_orderable_db_instance_options",
                "params": {},
                "available_if": "True",
            },
        }
        mock_client = MagicMock()
        mock_client.describe_orderable_db_instance_options.side_effect = Exception("boom")
        with patch(f"{_LAYER3_MOD}.boto3.client", return_value=mock_client):
            assert _run_feature_check(entry, "us-east-1") is False



# ---------------------------------------------------------------------------
# _detect_api_gaps (sync core)
# ---------------------------------------------------------------------------


class TestDetectApiGaps:
    def test_detects_gap_when_source_has_but_target_missing(self) -> None:
        """Feature available in source, unavailable in target → gap."""
        call_count = {"n": 0}

        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            if region_name == "us-east-1":
                # Source: feature available
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": [{"name": "FARGATE"}]
                }
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": [{"opt": 1}]
                }
                client.list_functions.return_value = {"Functions": []}
            else:
                # Target: features unavailable
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": []
                }
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": []
                }
                client.list_functions.side_effect = Exception("not available")
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client):
            gaps = _detect_api_gaps("us-east-1", "ap-southeast-3")

        services = {g.service for g in gaps}
        assert "ECS" in services
        assert "RDS" in services
        for gap in gaps:
            assert gap.detection_method == "api_call"
            assert gap.confidence == "verified via live AWS API"

    def test_no_gap_when_both_regions_have_feature(self) -> None:
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            client.describe_capacity_providers.return_value = {
                "capacityProviders": [{"name": "FARGATE"}]
            }
            client.describe_orderable_db_instance_options.return_value = {
                "OrderableDBInstanceOptions": [{"opt": 1}]
            }
            client.list_functions.return_value = {"Functions": []}
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client):
            gaps = _detect_api_gaps("us-east-1", "us-east-1")
        assert gaps == []

    def test_no_gap_when_source_lacks_feature(self) -> None:
        """If source doesn't have the feature, no gap to report."""
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            client.describe_capacity_providers.return_value = {"capacityProviders": []}
            client.describe_orderable_db_instance_options.return_value = {
                "OrderableDBInstanceOptions": []
            }
            client.list_functions.side_effect = Exception("nope")
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client):
            gaps = _detect_api_gaps("us-east-1", "ap-southeast-3")
        assert gaps == []

    def test_services_filter_restricts_checks(self) -> None:
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            if region_name == "us-east-1":
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": [{"name": "FARGATE"}]
                }
            else:
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": []
                }
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client):
            gaps = _detect_api_gaps("us-east-1", "ap-southeast-3", services_filter=["ECS"])

        assert len(gaps) == 1
        assert gaps[0].service == "ECS"


# ---------------------------------------------------------------------------
# _detect_curated_gaps
# ---------------------------------------------------------------------------


class TestDetectCuratedGaps:
    def test_detects_curated_gap(self) -> None:
        overrides = [
            FeatureOverrideEntry(
                service="Lambda",
                feature="SnapStart",
                available_regions=["us-east-1", "eu-west-1"],
                source_url="https://example.com",
                last_verified=date.today().isoformat(),
                is_stale=False,
            ),
        ]
        with patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=overrides):
            gaps, stale = _detect_curated_gaps("us-east-1", "ap-southeast-3")

        assert len(gaps) == 1
        assert gaps[0].service == "Lambda"
        assert gaps[0].detection_method == "curated"
        assert gaps[0].confidence == "curated data"
        assert gaps[0].is_stale is False

    def test_no_gap_when_target_in_available_regions(self) -> None:
        overrides = [
            FeatureOverrideEntry(
                service="Lambda",
                feature="SnapStart",
                available_regions=["us-east-1", "eu-west-1"],
                source_url="https://example.com",
                last_verified=date.today().isoformat(),
                is_stale=False,
            ),
        ]
        with patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=overrides):
            gaps, _ = _detect_curated_gaps("us-east-1", "eu-west-1")
        assert gaps == []

    def test_no_gap_when_source_not_in_available_regions(self) -> None:
        overrides = [
            FeatureOverrideEntry(
                service="Lambda",
                feature="SnapStart",
                available_regions=["eu-west-1"],
                source_url="https://example.com",
                last_verified=date.today().isoformat(),
                is_stale=False,
            ),
        ]
        with patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=overrides):
            gaps, _ = _detect_curated_gaps("us-east-1", "ap-southeast-3")
        assert gaps == []

    def test_stale_entry_flagged(self) -> None:
        overrides = [
            FeatureOverrideEntry(
                service="RDS",
                feature="Aurora Limitless",
                available_regions=["us-east-1"],
                source_url="https://example.com",
                last_verified="2020-01-01",
                is_stale=True,
            ),
        ]
        with patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=overrides):
            gaps, stale = _detect_curated_gaps("us-east-1", "ap-southeast-3")

        assert len(gaps) == 1
        assert gaps[0].is_stale is True
        assert gaps[0].last_verified == "2020-01-01"
        assert len(stale) == 1
        assert stale[0].service == "RDS"

    def test_services_filter_restricts_curated(self) -> None:
        overrides = [
            FeatureOverrideEntry("Lambda", "SnapStart", ["us-east-1"], "url", "2026-01-01", False),
            FeatureOverrideEntry("RDS", "Limitless", ["us-east-1"], "url", "2026-01-01", False),
        ]
        with patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=overrides):
            gaps, _ = _detect_curated_gaps("us-east-1", "ap-southeast-3", services_filter=["Lambda"])
        assert len(gaps) == 1
        assert gaps[0].service == "Lambda"


# ---------------------------------------------------------------------------
# detect_feature_gaps (async entry point)
# ---------------------------------------------------------------------------


class TestDetectFeatureGaps:
    @pytest.mark.asyncio
    async def test_combines_api_and_curated_gaps(self) -> None:
        """Both API and curated gaps are returned, sorted."""
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            if region_name == "us-east-1":
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": [{"name": "FARGATE"}]
                }
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": [{"opt": 1}]
                }
                client.list_functions.return_value = {"Functions": []}
            else:
                client.describe_capacity_providers.return_value = {"capacityProviders": []}
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": []
                }
                client.list_functions.side_effect = Exception("nope")
            return client

        curated = [
            FeatureOverrideEntry(
                "SageMaker", "Studio", ["us-east-1"], "url", date.today().isoformat(), False
            ),
        ]

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client), \
             patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=curated):
            gaps, stale = await detect_feature_gaps("us-east-1", "ap-southeast-3")

        services = [g.service for g in gaps]
        # Should have API gaps (ECS, Lambda, RDS) + curated (SageMaker)
        assert "ECS" in services
        assert "RDS" in services
        assert "SageMaker" in services
        # Results should be sorted by (service, feature)
        assert services == sorted(services)

    @pytest.mark.asyncio
    async def test_returns_stale_overrides(self) -> None:
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            client.describe_capacity_providers.return_value = {"capacityProviders": []}
            client.describe_orderable_db_instance_options.return_value = {
                "OrderableDBInstanceOptions": []
            }
            client.list_functions.side_effect = Exception("nope")
            return client

        curated = [
            FeatureOverrideEntry(
                "RDS", "Limitless", ["us-east-1"], "url", "2020-01-01", True
            ),
        ]

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client), \
             patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=curated):
            gaps, stale = await detect_feature_gaps("us-east-1", "ap-southeast-3")

        assert len(stale) == 1
        assert isinstance(stale[0], StaleEntry)

    @pytest.mark.asyncio
    async def test_empty_when_no_gaps(self) -> None:
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            client.describe_capacity_providers.return_value = {
                "capacityProviders": [{"name": "FARGATE"}]
            }
            client.describe_orderable_db_instance_options.return_value = {
                "OrderableDBInstanceOptions": [{"opt": 1}]
            }
            client.list_functions.return_value = {"Functions": []}
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client), \
             patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=[]):
            gaps, stale = await detect_feature_gaps("us-east-1", "us-east-1")

        assert gaps == []
        assert stale == []

    @pytest.mark.asyncio
    async def test_gap_model_fields(self) -> None:
        def mock_client(service: str, region_name: str = ""):
            client = MagicMock()
            if region_name == "us-east-1":
                client.describe_capacity_providers.return_value = {
                    "capacityProviders": [{"name": "FARGATE"}]
                }
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": [{"opt": 1}]
                }
                client.list_functions.return_value = {"Functions": []}
            else:
                client.describe_capacity_providers.return_value = {"capacityProviders": []}
                client.describe_orderable_db_instance_options.return_value = {
                    "OrderableDBInstanceOptions": []
                }
                client.list_functions.side_effect = Exception("nope")
            return client

        with patch(f"{_LAYER3_MOD}.boto3.client", side_effect=mock_client), \
             patch(f"{_LAYER3_MOD}.load_feature_overrides", return_value=[]):
            gaps, _ = await detect_feature_gaps("us-east-1", "ap-southeast-3")

        assert len(gaps) > 0
        for gap in gaps:
            assert isinstance(gap, FeatureGap)
            assert gap.layer == "feature"
            assert gap.detection_method in ("api_call", "curated")
            if gap.detection_method == "api_call":
                assert gap.confidence == "verified via live AWS API"
            else:
                assert gap.confidence == "curated data"
