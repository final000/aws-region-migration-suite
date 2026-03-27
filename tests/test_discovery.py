"""Tests for the 3-tier discovery method selection.

Covers all three tiers and error/fallthrough scenarios using mocked
boto3 clients (via botocore.stub.Stubber).
"""

from __future__ import annotations

import pytest
from botocore.stub import Stubber
from botocore.exceptions import ClientError

from src.tools.impact_assessor.discovery import (
    DiscoverySelection,
    _check_config,
    _check_resource_explorer,
    _FALLBACK_COVERAGE_NOTICE,
    select_discovery_method,
)


# ---------------------------------------------------------------------------
# Tier 1: AWS Config
# ---------------------------------------------------------------------------

class TestTier1Config:
    """Tier 1 — AWS Config recorder status check."""

    def test_config_enabled_returns_config_based(self) -> None:
        """When at least one recorder is recording → config-based."""
        import boto3

        client = boto3.client("config", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "describe_configuration_recorder_status",
            {
                "ConfigurationRecordersStatus": [
                    {"name": "default", "recording": True, "lastStatus": "SUCCESS"}
                ]
            },
        )

        with stubber:
            # Monkey-patch boto3.client to return our stubbed client
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client

            def patched_client(service, **kwargs):
                if service == "config":
                    return client
                return original(service, **kwargs)

            mod.boto3.client = patched_client
            try:
                result = _check_config("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is not None
        assert result.discovery_method == "config-based"
        assert result.coverage_limitation_notice is None

    def test_config_not_recording_returns_none(self) -> None:
        """When recorder exists but not recording → None (fall through)."""
        import boto3

        client = boto3.client("config", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "describe_configuration_recorder_status",
            {
                "ConfigurationRecordersStatus": [
                    {"name": "default", "recording": False, "lastStatus": "SUCCESS"}
                ]
            },
        )

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "config" else original(svc, **kw)
            try:
                result = _check_config("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is None

    def test_config_no_recorders_returns_none(self) -> None:
        """When no recorders exist → None (fall through)."""
        import boto3

        client = boto3.client("config", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "describe_configuration_recorder_status",
            {"ConfigurationRecordersStatus": []},
        )

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "config" else original(svc, **kw)
            try:
                result = _check_config("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is None

    def test_config_api_error_returns_none(self) -> None:
        """When Config API raises an error → None (fall through gracefully)."""
        import boto3

        client = boto3.client("config", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_client_error(
            "describe_configuration_recorder_status",
            service_error_code="AccessDeniedException",
            service_message="User is not authorized",
        )

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "config" else original(svc, **kw)
            try:
                result = _check_config("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is None


# ---------------------------------------------------------------------------
# Tier 2: Resource Explorer
# ---------------------------------------------------------------------------

class TestTier2ResourceExplorer:
    """Tier 2 — Resource Explorer index check."""

    def test_index_exists_returns_resource_explorer(self) -> None:
        """When at least one index exists → resource-explorer."""
        import boto3

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "list_indexes",
            {
                "Indexes": [
                    {"Arn": "arn:aws:resource-explorer-2:us-east-1:123456789012:index/abc", "Region": "us-east-1", "Type": "LOCAL"}
                ]
            },
        )

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "resource-explorer-2" else original(svc, **kw)
            try:
                result = _check_resource_explorer("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is not None
        assert result.discovery_method == "resource-explorer"
        assert result.coverage_limitation_notice is None

    def test_no_indexes_returns_none(self) -> None:
        """When no indexes exist → None (fall through)."""
        import boto3

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response("list_indexes", {"Indexes": []})

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "resource-explorer-2" else original(svc, **kw)
            try:
                result = _check_resource_explorer("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is None

    def test_resource_explorer_api_error_returns_none(self) -> None:
        """When Resource Explorer API raises an error → None (fall through)."""
        import boto3

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_client_error(
            "list_indexes",
            service_error_code="AccessDeniedException",
            service_message="User is not authorized",
        )

        with stubber:
            import src.tools.impact_assessor.discovery as mod
            original = mod.boto3.client
            mod.boto3.client = lambda svc, **kw: client if svc == "resource-explorer-2" else original(svc, **kw)
            try:
                result = _check_resource_explorer("us-east-1")
            finally:
                mod.boto3.client = original

        assert result is None


# ---------------------------------------------------------------------------
# End-to-end: select_discovery_method
# ---------------------------------------------------------------------------

class TestSelectDiscoveryMethod:
    """Full 3-tier selection logic."""

    @pytest.mark.asyncio
    async def test_config_enabled_selects_config(self) -> None:
        """Config enabled → config-based, no coverage notice."""
        import boto3
        import src.tools.impact_assessor.discovery as mod

        config_client = boto3.client("config", region_name="us-east-1")
        config_stubber = Stubber(config_client)
        config_stubber.add_response(
            "describe_configuration_recorder_status",
            {"ConfigurationRecordersStatus": [{"name": "default", "recording": True, "lastStatus": "SUCCESS"}]},
        )

        original = mod.boto3.client
        def patched(svc, **kw):
            if svc == "config":
                return config_client
            return original(svc, **kw)

        config_stubber.activate()
        mod.boto3.client = patched
        try:
            result = await select_discovery_method("us-east-1")
        finally:
            mod.boto3.client = original
            config_stubber.deactivate()

        assert result.discovery_method == "config-based"
        assert result.coverage_limitation_notice is None

    @pytest.mark.asyncio
    async def test_config_off_explorer_available_selects_explorer(self) -> None:
        """Config not recording, Resource Explorer available → resource-explorer."""
        import boto3
        import src.tools.impact_assessor.discovery as mod

        config_client = boto3.client("config", region_name="us-east-1")
        config_stubber = Stubber(config_client)
        config_stubber.add_response(
            "describe_configuration_recorder_status",
            {"ConfigurationRecordersStatus": [{"name": "default", "recording": False, "lastStatus": "SUCCESS"}]},
        )

        re_client = boto3.client("resource-explorer-2", region_name="us-east-1")
        re_stubber = Stubber(re_client)
        re_stubber.add_response(
            "list_indexes",
            {"Indexes": [{"Arn": "arn:aws:resource-explorer-2:us-east-1:123456789012:index/abc", "Region": "us-east-1", "Type": "LOCAL"}]},
        )

        original = mod.boto3.client
        def patched(svc, **kw):
            if svc == "config":
                return config_client
            if svc == "resource-explorer-2":
                return re_client
            return original(svc, **kw)

        config_stubber.activate()
        re_stubber.activate()
        mod.boto3.client = patched
        try:
            result = await select_discovery_method("us-east-1")
        finally:
            mod.boto3.client = original
            config_stubber.deactivate()
            re_stubber.deactivate()

        assert result.discovery_method == "resource-explorer"
        assert result.coverage_limitation_notice is None

    @pytest.mark.asyncio
    async def test_neither_available_selects_fallback(self) -> None:
        """Config off, no Resource Explorer → direct-api-fallback with notice."""
        import boto3
        import src.tools.impact_assessor.discovery as mod

        config_client = boto3.client("config", region_name="us-east-1")
        config_stubber = Stubber(config_client)
        config_stubber.add_response(
            "describe_configuration_recorder_status",
            {"ConfigurationRecordersStatus": []},
        )

        re_client = boto3.client("resource-explorer-2", region_name="us-east-1")
        re_stubber = Stubber(re_client)
        re_stubber.add_response("list_indexes", {"Indexes": []})

        original = mod.boto3.client
        def patched(svc, **kw):
            if svc == "config":
                return config_client
            if svc == "resource-explorer-2":
                return re_client
            return original(svc, **kw)

        config_stubber.activate()
        re_stubber.activate()
        mod.boto3.client = patched
        try:
            result = await select_discovery_method("us-east-1")
        finally:
            mod.boto3.client = original
            config_stubber.deactivate()
            re_stubber.deactivate()

        assert result.discovery_method == "direct-api-fallback"
        assert result.coverage_limitation_notice == _FALLBACK_COVERAGE_NOTICE

    @pytest.mark.asyncio
    async def test_config_error_falls_to_explorer(self) -> None:
        """Config API error → falls through to Resource Explorer."""
        import boto3
        import src.tools.impact_assessor.discovery as mod

        config_client = boto3.client("config", region_name="us-east-1")
        config_stubber = Stubber(config_client)
        config_stubber.add_client_error(
            "describe_configuration_recorder_status",
            service_error_code="ServiceException",
            service_message="Internal error",
        )

        re_client = boto3.client("resource-explorer-2", region_name="us-east-1")
        re_stubber = Stubber(re_client)
        re_stubber.add_response(
            "list_indexes",
            {"Indexes": [{"Arn": "arn:aws:resource-explorer-2:us-east-1:123456789012:index/abc", "Region": "us-east-1", "Type": "LOCAL"}]},
        )

        original = mod.boto3.client
        def patched(svc, **kw):
            if svc == "config":
                return config_client
            if svc == "resource-explorer-2":
                return re_client
            return original(svc, **kw)

        config_stubber.activate()
        re_stubber.activate()
        mod.boto3.client = patched
        try:
            result = await select_discovery_method("us-east-1")
        finally:
            mod.boto3.client = original
            config_stubber.deactivate()
            re_stubber.deactivate()

        assert result.discovery_method == "resource-explorer"

    @pytest.mark.asyncio
    async def test_both_errors_fall_to_fallback(self) -> None:
        """Both Config and Resource Explorer fail → direct-api-fallback."""
        import boto3
        import src.tools.impact_assessor.discovery as mod

        config_client = boto3.client("config", region_name="us-east-1")
        config_stubber = Stubber(config_client)
        config_stubber.add_client_error(
            "describe_configuration_recorder_status",
            service_error_code="AccessDeniedException",
            service_message="Not authorized",
        )

        re_client = boto3.client("resource-explorer-2", region_name="us-east-1")
        re_stubber = Stubber(re_client)
        re_stubber.add_client_error(
            "list_indexes",
            service_error_code="AccessDeniedException",
            service_message="Not authorized",
        )

        original = mod.boto3.client
        def patched(svc, **kw):
            if svc == "config":
                return config_client
            if svc == "resource-explorer-2":
                return re_client
            return original(svc, **kw)

        config_stubber.activate()
        re_stubber.activate()
        mod.boto3.client = patched
        try:
            result = await select_discovery_method("us-east-1")
        finally:
            mod.boto3.client = original
            config_stubber.deactivate()
            re_stubber.deactivate()

        assert result.discovery_method == "direct-api-fallback"
        assert result.coverage_limitation_notice is not None
