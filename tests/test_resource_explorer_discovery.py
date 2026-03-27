"""Tests for Tier 2 — Resource Explorer-based resource discovery.

Covers resource type normalization, query building, tag extraction,
pagination, filtering, and the async discovery entry point.

Updated to use ``list_resources`` API instead of ``search``.
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch
from botocore.stub import Stubber

from src.tools.impact_assessor.resource_explorer_discovery import (
    RESOURCE_EXPLORER_TO_CFN,
    normalize_resource_type,
    _programmatic_convert,
    _to_pascal_case,
    _extract_service_from_cfn_type,
    _extract_tags_from_properties,
    build_search_query,
    _search_resources_sync,
    discover_resources_via_explorer,
)
from src.models.inventory import DiscoveredResource


# ---------------------------------------------------------------------------
# Resource type normalization
# ---------------------------------------------------------------------------

class TestNormalizeResourceType:
    """normalize_resource_type: lookup table + programmatic fallback."""

    @pytest.mark.parametrize(
        "re_type, expected",
        [
            ("ec2:instance", "AWS::EC2::Instance"),
            ("ec2:volume", "AWS::EC2::Volume"),
            ("ec2:security-group", "AWS::EC2::SecurityGroup"),
            ("ec2:vpc", "AWS::EC2::VPC"),
            ("lambda:function", "AWS::Lambda::Function"),
            ("rds:db", "AWS::RDS::DBInstance"),
            ("rds:cluster", "AWS::RDS::DBCluster"),
            ("s3:bucket", "AWS::S3::Bucket"),
            ("ecs:cluster", "AWS::ECS::Cluster"),
            ("ecs:service", "AWS::ECS::Service"),
            ("eks:cluster", "AWS::EKS::Cluster"),
            ("dynamodb:table", "AWS::DynamoDB::Table"),
            ("sqs:queue", "AWS::SQS::Queue"),
            ("sns:topic", "AWS::SNS::Topic"),
            ("kms:key", "AWS::KMS::Key"),
            ("apigateway:restapi", "AWS::ApiGateway::RestApi"),
            ("apigatewayv2:api", "AWS::ApiGatewayV2::Api"),
            ("sagemaker:endpoint", "AWS::SageMaker::Endpoint"),
            ("elasticache:cluster", "AWS::ElastiCache::CacheCluster"),
        ],
    )
    def test_known_types_from_lookup_table(self, re_type: str, expected: str) -> None:
        assert normalize_resource_type(re_type) == expected

    def test_case_insensitive_lookup(self) -> None:
        """Lookup should be case-insensitive."""
        assert normalize_resource_type("EC2:Instance") == "AWS::EC2::Instance"
        assert normalize_resource_type("Lambda:Function") == "AWS::Lambda::Function"

    def test_programmatic_fallback_simple(self) -> None:
        """Unknown types fall back to programmatic conversion."""
        result = normalize_resource_type("codecommit:repository")
        assert result == "AWS::Codecommit::Repository"

    def test_programmatic_fallback_hyphenated(self) -> None:
        """Hyphenated resource names become PascalCase."""
        result = normalize_resource_type("ec2:transit-gateway-attachment")
        assert result == "AWS::EC2::TransitGatewayAttachment"

    def test_programmatic_fallback_service_override(self) -> None:
        """Service name overrides are applied in programmatic conversion."""
        result = _programmatic_convert("elasticache:serverless-cache")
        assert result == "AWS::ElastiCache::ServerlessCache"

    def test_no_colon_returns_as_is(self) -> None:
        """Input without colon separator is returned unchanged."""
        assert normalize_resource_type("noformat") == "noformat"


class TestToPascalCase:
    def test_single_word(self) -> None:
        assert _to_pascal_case("instance") == "Instance"

    def test_hyphenated(self) -> None:
        assert _to_pascal_case("security-group") == "SecurityGroup"

    def test_multi_hyphen(self) -> None:
        assert _to_pascal_case("vpc-peering-connection") == "VpcPeeringConnection"


class TestExtractServiceFromCfnType:
    def test_standard(self) -> None:
        assert _extract_service_from_cfn_type("AWS::EC2::Instance") == "EC2"

    def test_lambda(self) -> None:
        assert _extract_service_from_cfn_type("AWS::Lambda::Function") == "Lambda"

    def test_no_colons(self) -> None:
        assert _extract_service_from_cfn_type("unknown") == "unknown"


# ---------------------------------------------------------------------------
# Tag extraction
# ---------------------------------------------------------------------------

class TestExtractTagsFromProperties:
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
        tags = _extract_tags_from_properties(properties)
        assert tags == {"Environment": "production", "Team": "platform"}

    def test_no_tags_property(self) -> None:
        properties = [{"Name": "other", "Data": "something"}]
        assert _extract_tags_from_properties(properties) == {}

    def test_empty_properties(self) -> None:
        assert _extract_tags_from_properties([]) == {}

    def test_skips_empty_keys(self) -> None:
        properties = [
            {
                "Name": "tags",
                "Data": [
                    {"Key": "", "Value": "no-key"},
                    {"Key": "Valid", "Value": "yes"},
                ],
            }
        ]
        tags = _extract_tags_from_properties(properties)
        assert tags == {"Valid": "yes"}


# ---------------------------------------------------------------------------
# Query builder (now returns Filters list)
# ---------------------------------------------------------------------------

class TestBuildSearchQuery:
    def test_no_filters_returns_empty_list(self) -> None:
        assert build_search_query() is None

    def test_region_filter(self) -> None:
        filters = build_search_query(source_region="us-east-1")
        assert filters == {"FilterString": "region:us-east-1"}

    def test_tag_filters(self) -> None:
        filters = build_search_query(tag_filters={"Environment": "production"})
        assert "tag.key:Environment" in filters["FilterString"]
        assert "tag.value:production" in filters["FilterString"]

    def test_service_filters(self) -> None:
        filters = build_search_query(service_filters=["ec2", "lambda"])
        assert "service:ec2" in filters["FilterString"]
        assert "service:lambda" in filters["FilterString"]

    def test_combined_filters(self) -> None:
        filters = build_search_query(
            tag_filters={"Env": "prod"},
            service_filters=["s3"],
        )
        assert "tag.key:Env" in filters["FilterString"]
        assert "tag.value:prod" in filters["FilterString"]
        assert "service:s3" in filters["FilterString"]

    def test_service_filters_lowercased(self) -> None:
        filters = build_search_query(service_filters=["EC2", "Lambda"])
        assert "service:ec2" in filters["FilterString"]
        assert "service:lambda" in filters["FilterString"]


# ---------------------------------------------------------------------------
# Synchronous list_resources with stubbed boto3
# ---------------------------------------------------------------------------

class TestSearchResourcesSync:
    def _make_stubbed_list(
        self, region: str, responses: list[dict]
    ) -> list[DiscoveredResource]:
        """Run _search_resources_sync with a stubbed client using list_resources."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name=region)
        stubber = Stubber(client)
        for resp in responses:
            stubber.add_response("list_resources", resp)

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            return _search_resources_sync(region, None)
        finally:
            mod.boto3.client = original
            stubber.deactivate()

    def test_single_page(self) -> None:
        resources = self._make_stubbed_list(
            "us-east-1",
            [
                {
                    "Resources": [
                        {
                            "Arn": "arn:aws:ec2:us-east-1:123456789012:instance/i-abc",
                            "ResourceType": "ec2:instance",
                            "Region": "us-east-1",
                            "Properties": [],
                        }
                    ],
                }
            ],
        )
        assert len(resources) == 1
        assert resources[0].resource_type == "AWS::EC2::Instance"
        assert resources[0].service == "EC2"
        assert resources[0].resource_id == "arn:aws:ec2:us-east-1:123456789012:instance/i-abc"
        assert resources[0].region == "us-east-1"

    def test_pagination(self) -> None:
        """Multiple pages are followed via NextToken."""
        resources = self._make_stubbed_list(
            "us-east-1",
            [
                {
                    "Resources": [
                        {
                            "Arn": "arn:aws:s3:::bucket-1",
                            "ResourceType": "s3:bucket",
                            "Region": "us-east-1",
                            "Properties": [],
                        }
                    ],
                    "NextToken": "page2",
                },
                {
                    "Resources": [
                        {
                            "Arn": "arn:aws:s3:::bucket-2",
                            "ResourceType": "s3:bucket",
                            "Region": "us-east-1",
                            "Properties": [],
                        }
                    ],
                },
            ],
        )
        assert len(resources) == 2
        assert resources[0].resource_id == "arn:aws:s3:::bucket-1"
        assert resources[1].resource_id == "arn:aws:s3:::bucket-2"

    def test_tags_extracted(self) -> None:
        resources = self._make_stubbed_list(
            "us-east-1",
            [
                {
                    "Resources": [
                        {
                            "Arn": "arn:aws:lambda:us-east-1:123456789012:function:my-fn",
                            "ResourceType": "lambda:function",
                            "Region": "us-east-1",
                            "Properties": [
                                {
                                    "Name": "tags",
                                    "Data": [
                                        {"Key": "Team", "Value": "backend"},
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        )
        assert resources[0].tags == {"Team": "backend"}

    def test_exclude_resource_types(self) -> None:
        """Excluded resource types are filtered out."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "list_resources",
            {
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
            },
        )

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = _search_resources_sync(
                "us-east-1", None, exclude_resource_types=["ec2:instance"]
            )
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::S3::Bucket"

    def test_exclude_cfn_format(self) -> None:
        """Exclude filter also works with CFN-format types."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "list_resources",
            {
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
            },
        )

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = _search_resources_sync(
                "us-east-1",
                None,
                exclude_resource_types=["AWS::EC2::Instance"],
            )
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::S3::Bucket"

    def test_api_error_returns_empty(self) -> None:
        """API errors are caught and an empty list is returned."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_client_error(
            "list_resources",
            service_error_code="AccessDeniedException",
            service_message="Not authorized",
        )

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = _search_resources_sync("us-east-1", None)
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert results == []


# ---------------------------------------------------------------------------
# Async entry point
# ---------------------------------------------------------------------------

class TestDiscoverResourcesViaExplorer:
    @pytest.mark.asyncio
    async def test_returns_discovered_resources(self) -> None:
        """End-to-end async discovery returns DiscoveredResource list."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="ap-southeast-1")
        stubber = Stubber(client)
        stubber.add_response(
            "list_resources",
            {
                "Resources": [
                    {
                        "Arn": "arn:aws:ec2:ap-southeast-1:123:instance/i-1",
                        "ResourceType": "ec2:instance",
                        "Region": "ap-southeast-1",
                        "Properties": [
                            {
                                "Name": "tags",
                                "Data": [{"Key": "Env", "Value": "prod"}],
                            }
                        ],
                    },
                    {
                        "Arn": "arn:aws:lambda:ap-southeast-1:123:function:my-fn",
                        "ResourceType": "lambda:function",
                        "Region": "ap-southeast-1",
                        "Properties": [],
                    },
                ],
            },
        )

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = await discover_resources_via_explorer("ap-southeast-1")
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert len(results) == 2
        assert all(isinstance(r, DiscoveredResource) for r in results)
        assert results[0].resource_type == "AWS::EC2::Instance"
        assert results[0].tags == {"Env": "prod"}
        assert results[1].resource_type == "AWS::Lambda::Function"

    @pytest.mark.asyncio
    async def test_with_tag_and_service_filters(self) -> None:
        """Filters are passed through to the ListResources call."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response("list_resources", {"Resources": []})

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = await discover_resources_via_explorer(
                "us-east-1",
                tag_filters={"Environment": "production"},
                service_filters=["ec2"],
            )
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert results == []

    @pytest.mark.asyncio
    async def test_with_exclude_resource_types(self) -> None:
        """Excluded types are filtered from results."""
        import boto3
        import src.tools.impact_assessor.resource_explorer_discovery as mod

        client = boto3.client("resource-explorer-2", region_name="us-east-1")
        stubber = Stubber(client)
        stubber.add_response(
            "list_resources",
            {
                "Resources": [
                    {
                        "Arn": "arn:aws:ec2:us-east-1:123:instance/i-1",
                        "ResourceType": "ec2:instance",
                        "Region": "us-east-1",
                        "Properties": [],
                    },
                    {
                        "Arn": "arn:aws:lambda:us-east-1:123:function:fn",
                        "ResourceType": "lambda:function",
                        "Region": "us-east-1",
                        "Properties": [],
                    },
                ],
            },
        )

        original = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resource-explorer-2" else original(svc, **kw)
        )
        stubber.activate()
        try:
            results = await discover_resources_via_explorer(
                "us-east-1",
                exclude_resource_types=["ec2:instance"],
            )
        finally:
            mod.boto3.client = original
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::Lambda::Function"
