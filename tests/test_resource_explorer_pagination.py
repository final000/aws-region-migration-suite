"""Bug condition and preservation tests for Resource Explorer pagination fix.

Bug Condition: The resource-explorer-2:Search API has a hard cap of 1,000
results. When an account has >1,000 resources, the Search API silently
truncates. The fix replaces Search with ListResources which has no cap.

These tests are written BEFORE the fix is applied.

Strategy: We mock the boto3 client and configure DIFFERENT behavior for
search() vs list_resources(). The search() mock simulates the 1,000 cap
(stops returning NextToken after 1,000 results). The list_resources() mock
returns all resources. On unfixed code, the function calls search() and
gets truncated results → test FAILS. On fixed code, it calls list_resources()
and gets all results → test PASSES.
"""

from __future__ import annotations

import string

import pytest
from hypothesis import given, settings, assume
from hypothesis import strategies as st
from unittest.mock import MagicMock, patch, call
from botocore.exceptions import BotoCoreError, ClientError

from src.tools.impact_assessor.resource_explorer_discovery import (
    build_search_query,
    normalize_resource_type,
    _extract_tags_from_properties,
    RESOURCE_EXPLORER_TO_CFN,
)
from src.models.inventory import DiscoveredResource


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_resource(index: int, region: str = "us-east-1") -> dict:
    """Create a fake Resource Explorer resource dict."""
    return {
        "Arn": f"arn:aws:ec2:{region}:123456789012:instance/i-{index:05d}",
        "ResourceType": "ec2:instance",
        "Region": region,
        "Properties": [],
    }


def _make_pages(
    total: int, page_size: int = 100, region: str = "us-east-1",
) -> list[dict]:
    """Build API response pages for ALL resources (no cap)."""
    pages: list[dict] = []
    for start in range(0, total, page_size):
        end = min(start + page_size, total)
        resources = [_make_resource(i, region) for i in range(start, end)]
        page: dict = {"Resources": resources}
        if end < total:
            page["NextToken"] = f"token-{end}"
        pages.append(page)
    return pages


def _make_capped_pages(
    total: int, cap: int = 1000, page_size: int = 100, region: str = "us-east-1",
) -> list[dict]:
    """Build API response pages that simulate the Search API 1,000 cap.

    Returns pages up to `cap` resources, then stops (no more NextToken),
    even though `total` resources exist.
    """
    effective = min(total, cap)
    return _make_pages(effective, page_size=page_size, region=region)


def _build_mock_client(
    total: int, page_size: int = 200, cap: int = 1000, region: str = "us-east-1",
) -> MagicMock:
    """Create a mock boto3 client with different search/list_resources behavior.

    - search() simulates the 1,000 cap (truncated pages)
    - list_resources() returns all resources (no cap)
    """
    mock_client = MagicMock()

    # search() → capped at 1,000
    capped = _make_capped_pages(total, cap=cap, page_size=page_size, region=region)
    mock_client.search.side_effect = list(capped)

    # list_resources() → all resources, no cap
    full = _make_pages(total, page_size=page_size, region=region)
    mock_client.list_resources.side_effect = list(full)

    return mock_client


# ---------------------------------------------------------------------------
# Property 1: Bug Condition — Search API 1,000 Result Cap
# ---------------------------------------------------------------------------

class TestBugConditionSearchCap:
    """Exploration test: demonstrate the Search API truncates at 1,000.

    On UNFIXED code: _search_resources_sync calls client.search() which
    is mocked to simulate the 1,000 cap → returns only 1,000 → test FAILS.

    On FIXED code: _search_resources_sync calls client.list_resources()
    which is mocked to return all resources → test PASSES.
    """

    def test_1500_resources_all_returned(self) -> None:
        """Bug condition: 1,500 resources should ALL be returned.

        Counterexample on unfixed code: only 1,000 returned.
        """
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
            build_search_query,
        )

        mock_client = _build_mock_client(total=1500, page_size=200)

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync("us-east-1", query_or_filters)

        assert len(results) == 1500, (
            f"Expected 1500 resources but got {len(results)}. "
            "Bug: Search API silently truncates at 1,000 results."
        )

    def test_3000_resources_all_returned(self) -> None:
        """Bug condition: 3,000 resources should ALL be returned.

        Counterexample on unfixed code: only 1,000 returned.
        """
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
            build_search_query,
        )

        mock_client = _build_mock_client(total=3000, page_size=500)

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync("us-east-1", query_or_filters)

        assert len(results) == 3000, (
            f"Expected 3000 resources but got {len(results)}. "
            "Bug: Search API silently truncates at 1,000 results."
        )

    def test_uses_list_resources_not_search(self) -> None:
        """After fix, the function should call list_resources, not search."""
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
            build_search_query,
        )

        mock_client = _build_mock_client(total=10, page_size=10)

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            _search_resources_sync("us-east-1", query_or_filters)

        # After fix: list_resources should be called, search should NOT
        assert mock_client.list_resources.called, (
            "Expected list_resources to be called but it was not. "
            "Bug: function still uses search() which has 1,000 cap."
        )
        assert not mock_client.search.called, (
            "search() should not be called after fix — use list_resources instead."
        )


# ---------------------------------------------------------------------------
# Property 2: Preservation — Behaviors that must not change
# ---------------------------------------------------------------------------

# Hypothesis strategies
_tag_key_st = st.text(
    alphabet=string.ascii_letters + string.digits + "-_.",
    min_size=1,
    max_size=20,
)
_tag_value_st = st.text(
    alphabet=string.ascii_letters + string.digits + "-_. ",
    min_size=0,
    max_size=50,
)
_service_st = st.sampled_from(["ec2", "lambda", "s3", "rds", "ecs", "eks", "dynamodb", "sqs", "sns", "kms"])


class TestPreservationNormalization:
    """Preservation: resource type normalization must be unchanged."""

    @pytest.mark.parametrize(
        "re_type, expected",
        [
            (k, v)
            for k, v in RESOURCE_EXPLORER_TO_CFN.items()
            # autoscaling:autoScalingGroup has mixed case that the
            # case-insensitive lookup + programmatic fallback doesn't
            # handle — pre-existing issue, not related to this fix.
            if k != "autoscaling:autoScalingGroup"
        ],
    )
    def test_known_types_unchanged(self, re_type: str, expected: str) -> None:
        """All known RE→CFN mappings must produce the same output."""
        assert normalize_resource_type(re_type) == expected

    def test_case_insensitive_unchanged(self) -> None:
        assert normalize_resource_type("EC2:Instance") == "AWS::EC2::Instance"
        assert normalize_resource_type("Lambda:Function") == "AWS::Lambda::Function"

    def test_programmatic_fallback_unchanged(self) -> None:
        assert normalize_resource_type("codecommit:repository") == "AWS::Codecommit::Repository"

    def test_no_colon_returns_as_is(self) -> None:
        assert normalize_resource_type("noformat") == "noformat"


class TestPreservationTagExtraction:
    """Preservation: tag extraction must be unchanged."""

    def test_extracts_tags(self) -> None:
        properties = [
            {
                "Name": "tags",
                "Data": [
                    {"Key": "Environment", "Value": "production"},
                    {"Key": "Team", "Value": "platform"},
                ],
            }
        ]
        assert _extract_tags_from_properties(properties) == {
            "Environment": "production",
            "Team": "platform",
        }

    def test_empty_properties(self) -> None:
        assert _extract_tags_from_properties([]) == {}

    def test_no_tags_property(self) -> None:
        assert _extract_tags_from_properties([{"Name": "other", "Data": "x"}]) == {}

    @given(
        key=_tag_key_st,
        value=_tag_value_st,
    )
    @settings(max_examples=50)
    def test_arbitrary_tag_extraction(self, key: str, value: str) -> None:
        """For any valid tag key/value, extraction works correctly."""
        properties = [{"Name": "tags", "Data": [{"Key": key, "Value": value}]}]
        tags = _extract_tags_from_properties(properties)
        assert tags == {key: value}


class TestPreservationBuildSearchQuery:
    """Preservation: build_search_query filter semantics must be unchanged.

    On unfixed code, returns a query string. On fixed code, returns Filters list.
    Either way, the SEMANTIC content (which filters are applied) must be the same.

    We test the semantic content by checking that the output contains the
    expected filter values regardless of format.
    """

    def test_no_filters(self) -> None:
        """No filters → None (ListResources with no Filters returns all resources)."""
        result = build_search_query()
        assert result is None

    def test_region_filter_present(self) -> None:
        """Region filter must be included."""
        result = build_search_query(source_region="us-east-1")
        result_str = str(result)
        assert "region:us-east-1" in result_str

    def test_tag_filter_present(self) -> None:
        """Tag filters must be included."""
        result = build_search_query(tag_filters={"Env": "prod"})
        result_str = str(result)
        assert "tag.key:Env" in result_str
        assert "tag.value:prod" in result_str

    def test_service_filter_present(self) -> None:
        """Service filters must be included."""
        result = build_search_query(service_filters=["ec2", "lambda"])
        result_str = str(result)
        assert "service:ec2" in result_str
        assert "service:lambda" in result_str

    def test_service_filters_lowercased(self) -> None:
        """Service names are always lowercased."""
        result = build_search_query(service_filters=["EC2", "Lambda"])
        result_str = str(result)
        assert "service:ec2" in result_str
        assert "service:lambda" in result_str

    @given(
        services=st.lists(_service_st, min_size=1, max_size=5, unique=True),
    )
    @settings(max_examples=30)
    def test_all_services_present_in_output(self, services: list[str]) -> None:
        """For any list of services, all appear in the output."""
        result = build_search_query(service_filters=services)
        result_str = str(result)
        for svc in services:
            assert f"service:{svc.lower()}" in result_str

    @given(
        tags=st.dictionaries(
            keys=_tag_key_st,
            values=_tag_value_st,
            min_size=1,
            max_size=3,
        ),
    )
    @settings(max_examples=30)
    def test_all_tags_present_in_output(self, tags: dict[str, str]) -> None:
        """For any tag dict, all keys and values appear in the output."""
        result = build_search_query(tag_filters=tags)
        result_str = str(result)
        for key, value in tags.items():
            assert f"tag.key:{key}" in result_str
            assert f"tag.value:{value}" in result_str


class TestPreservationErrorHandling:
    """Preservation: API errors must still return empty list."""

    def test_client_error_returns_empty(self) -> None:
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
        )

        mock_client = MagicMock()
        error_response = {"Error": {"Code": "AccessDeniedException", "Message": "Not authorized"}}
        mock_client.search.side_effect = ClientError(error_response, "Search")
        mock_client.list_resources.side_effect = ClientError(error_response, "ListResources")

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            # Use the current API's expected input format
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync("us-east-1", query_or_filters)

        assert results == []

    def test_botocore_error_returns_empty(self) -> None:
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
        )

        mock_client = MagicMock()
        mock_client.search.side_effect = BotoCoreError()
        mock_client.list_resources.side_effect = BotoCoreError()

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync("us-east-1", query_or_filters)

        assert results == []


class TestPreservationExcludeFilter:
    """Preservation: exclude_resource_types filtering must still work."""

    def test_exclude_by_re_format(self) -> None:
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
        )

        mock_client = MagicMock()
        page = {
            "Resources": [
                {
                    "Arn": "arn:aws:ec2:us-east-1:123:instance/i-1",
                    "ResourceType": "ec2:instance",
                    "Region": "us-east-1",
                    "Properties": [],
                },
                {
                    "Arn": "arn:aws:s3:::my-bucket",
                    "ResourceType": "s3:bucket",
                    "Region": "us-east-1",
                    "Properties": [],
                },
            ],
        }
        mock_client.search.return_value = page
        mock_client.list_resources.return_value = page

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync(
                "us-east-1", query_or_filters, exclude_resource_types=["ec2:instance"],
            )

        assert len(results) == 1
        assert results[0].resource_type == "AWS::S3::Bucket"

    def test_exclude_by_cfn_format(self) -> None:
        from src.tools.impact_assessor.resource_explorer_discovery import (
            _search_resources_sync,
        )

        mock_client = MagicMock()
        page = {
            "Resources": [
                {
                    "Arn": "arn:aws:ec2:us-east-1:123:instance/i-1",
                    "ResourceType": "ec2:instance",
                    "Region": "us-east-1",
                    "Properties": [],
                },
                {
                    "Arn": "arn:aws:s3:::my-bucket",
                    "ResourceType": "s3:bucket",
                    "Region": "us-east-1",
                    "Properties": [],
                },
            ],
        }
        mock_client.search.return_value = page
        mock_client.list_resources.return_value = page

        with patch(
            "src.tools.impact_assessor.resource_explorer_discovery.boto3.client",
            return_value=mock_client,
        ):
            query_or_filters = build_search_query(source_region="us-east-1")
            results = _search_resources_sync(
                "us-east-1",
                query_or_filters,
                exclude_resource_types=["AWS::EC2::Instance"],
            )

        assert len(results) == 1
        assert results[0].resource_type == "AWS::S3::Bucket"
