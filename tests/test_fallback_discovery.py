"""Tests for Tier 3 — Direct API fallback resource discovery.

Covers at least one resource type from each of the 10 categories,
pagination, tag-based filtering, service filtering, exclude filtering,
API error handling, S3 region filtering, and the async entry point.
"""

from __future__ import annotations

import pytest
from unittest.mock import patch, MagicMock
from botocore.stub import Stubber

import boto3

from src.tools.impact_assessor.fallback_discovery import (
    RESOURCE_TYPE_REGISTRY,
    _discover_ec2_instances,
    _discover_s3_buckets,
    _discover_rds_instances,
    _discover_vpcs,
    _discover_sqs_queues,
    _discover_kms_keys,
    _discover_cloudwatch_alarms,
    _discover_cloudfront_distributions,
    _discover_sagemaker_endpoints,
    _discover_kinesis_streams,
    _discover_dynamodb_tables,
    _discover_lambda_functions,
    _discover_ecs_services,
    _discover_ebs_snapshots,
    _get_tagged_arns,
    _discover_all_sync,
    discover_resources_via_fallback,
)
from src.models.inventory import DiscoveredResource


REGION = "us-east-1"


def _stub_client(service: str, region: str = REGION):
    """Create a boto3 client + Stubber pair."""
    client = boto3.client(service, region_name=region)
    stubber = Stubber(client)
    return client, stubber


def _patch_boto3_client(target_module, real_service, stubbed_client):
    """Return a side_effect function that returns stubbed_client for the target service."""
    original = boto3.client

    def _factory(svc, **kw):
        if svc == real_service:
            return stubbed_client
        return original(svc, **kw)

    return patch.object(target_module, "boto3") if False else None  # not used directly


# ---------------------------------------------------------------------------
# Registry sanity check
# ---------------------------------------------------------------------------

class TestRegistry:
    def test_registry_has_50_entries(self) -> None:
        """Design specifies 50 resource types across 10 categories:
        Compute(9) + Storage(4) + Database(8) + Networking(11) +
        AppIntegration(4) + Security(3) + Monitoring(2) +
        ContentDelivery(4) + ML(2) + Analytics(3) = 50."""
        assert len(RESOURCE_TYPE_REGISTRY) == 50

    def test_all_entries_are_callable(self) -> None:
        for cfn_type, fn in RESOURCE_TYPE_REGISTRY.items():
            assert callable(fn), f"{cfn_type} is not callable"


# ---------------------------------------------------------------------------
# Compute — EC2 Instances
# ---------------------------------------------------------------------------

class TestDiscoverEC2Instances:
    def test_discovers_instances(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("ec2")
        stubber.add_response("describe_instances", {
            "Reservations": [{
                "Instances": [{
                    "InstanceId": "i-abc123",
                    "InstanceType": "m5.large",
                    "Tags": [{"Key": "Env", "Value": "prod"}],
                }]
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "ec2" else orig(svc, **kw)
        try:
            results = _discover_ec2_instances(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::EC2::Instance"
        assert results[0].resource_id == "i-abc123"
        assert results[0].attributes.instance_type == "m5.large"
        assert results[0].tags == {"Env": "prod"}


# ---------------------------------------------------------------------------
# Storage — S3 Buckets (region filtering)
# ---------------------------------------------------------------------------

class TestDiscoverS3Buckets:
    def test_filters_by_region(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("s3")
        stubber.add_response("list_buckets", {
            "Buckets": [
                {"Name": "bucket-in-region"},
                {"Name": "bucket-other-region"},
            ],
        })
        # GetBucketLocation for first bucket — matches region
        stubber.add_response("get_bucket_location", {
            "LocationConstraint": REGION,
        })
        # GetBucketLocation for second bucket — different region
        stubber.add_response("get_bucket_location", {
            "LocationConstraint": "eu-west-1",
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "s3" else orig(svc, **kw)
        try:
            results = _discover_s3_buckets(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_id == "bucket-in-region"


# ---------------------------------------------------------------------------
# Database — RDS Instances
# ---------------------------------------------------------------------------

class TestDiscoverRDSInstances:
    def test_discovers_rds(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("rds")
        stubber.add_response("describe_db_instances", {
            "DBInstances": [{
                "DBInstanceArn": "arn:aws:rds:us-east-1:123:db:mydb",
                "DBInstanceIdentifier": "mydb",
                "DBInstanceClass": "db.r5.large",
                "EngineVersion": "8.0.35",
                "Engine": "mysql",
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "rds" else orig(svc, **kw)
        try:
            results = _discover_rds_instances(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::RDS::DBInstance"
        assert results[0].attributes.instance_type == "db.r5.large"
        assert results[0].attributes.engine_version == "8.0.35"


# ---------------------------------------------------------------------------
# Database — DynamoDB Tables (ListTables + DescribeTable)
# ---------------------------------------------------------------------------

class TestDiscoverDynamoDBTables:
    def test_discovers_tables(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("dynamodb")
        stubber.add_response("list_tables", {
            "TableNames": ["my-table"],
        })
        stubber.add_response("describe_table", {
            "Table": {
                "TableArn": "arn:aws:dynamodb:us-east-1:123:table/my-table",
                "TableName": "my-table",
                "BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"},
            },
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "dynamodb" else orig(svc, **kw)
        try:
            results = _discover_dynamodb_tables(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::DynamoDB::Table"
        assert results[0].attributes.configuration["BillingMode"] == "PAY_PER_REQUEST"



# ---------------------------------------------------------------------------
# Networking — VPCs
# ---------------------------------------------------------------------------

class TestDiscoverVPCs:
    def test_discovers_vpcs(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("ec2")
        stubber.add_response("describe_vpcs", {
            "Vpcs": [{
                "VpcId": "vpc-abc",
                "Tags": [{"Key": "Name", "Value": "main"}],
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "ec2" else orig(svc, **kw)
        try:
            results = _discover_vpcs(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::EC2::VPC"
        assert results[0].tags == {"Name": "main"}


# ---------------------------------------------------------------------------
# Application Integration — SQS Queues
# ---------------------------------------------------------------------------

class TestDiscoverSQSQueues:
    def test_discovers_queues(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("sqs")
        stubber.add_response("list_queues", {
            "QueueUrls": [
                "https://sqs.us-east-1.amazonaws.com/123/my-queue",
            ],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "sqs" else orig(svc, **kw)
        try:
            results = _discover_sqs_queues(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::SQS::Queue"


# ---------------------------------------------------------------------------
# Security & Identity — KMS Keys (ListKeys + DescribeKey)
# ---------------------------------------------------------------------------

class TestDiscoverKMSKeys:
    def test_discovers_customer_keys_only(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("kms")
        stubber.add_response("list_keys", {
            "Keys": [
                {"KeyId": "key-1"},
                {"KeyId": "key-2"},
            ],
        })
        # key-1 is customer-managed
        stubber.add_response("describe_key", {
            "KeyMetadata": {
                "KeyId": "key-1",
                "Arn": "arn:aws:kms:us-east-1:123:key/key-1",
                "KeyManager": "CUSTOMER",
                "KeyState": "Enabled",
            },
        })
        # key-2 is AWS-managed — should be skipped
        stubber.add_response("describe_key", {
            "KeyMetadata": {
                "KeyId": "key-2",
                "Arn": "arn:aws:kms:us-east-1:123:key/key-2",
                "KeyManager": "AWS",
                "KeyState": "Enabled",
            },
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "kms" else orig(svc, **kw)
        try:
            results = _discover_kms_keys(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_id == "arn:aws:kms:us-east-1:123:key/key-1"


# ---------------------------------------------------------------------------
# Monitoring — CloudWatch Alarms
# ---------------------------------------------------------------------------

class TestDiscoverCloudWatchAlarms:
    def test_discovers_alarms(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("cloudwatch")
        stubber.add_response("describe_alarms", {
            "MetricAlarms": [{
                "AlarmArn": "arn:aws:cloudwatch:us-east-1:123:alarm:cpu-high",
                "AlarmName": "cpu-high",
            }],
            "CompositeAlarms": [],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "cloudwatch" else orig(svc, **kw)
        try:
            results = _discover_cloudwatch_alarms(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::CloudWatch::Alarm"


# ---------------------------------------------------------------------------
# Content Delivery & DNS — CloudFront (global, us-east-1)
# ---------------------------------------------------------------------------

class TestDiscoverCloudFront:
    def test_discovers_distributions(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod
        from unittest.mock import MagicMock

        # CloudFront's list_distributions response is complex — mock the paginator
        mock_client = MagicMock()
        mock_paginator = MagicMock()
        mock_paginator.paginate.return_value = [
            {
                "DistributionList": {
                    "Items": [
                        {
                            "Id": "E123",
                            "ARN": "arn:aws:cloudfront::123:distribution/E123",
                        }
                    ],
                }
            }
        ]
        mock_client.get_paginator.return_value = mock_paginator

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: mock_client if svc == "cloudfront" else orig(svc, **kw)
        try:
            results = _discover_cloudfront_distributions(REGION)
        finally:
            mod.boto3.client = orig

        assert len(results) == 1
        assert results[0].resource_type == "AWS::CloudFront::Distribution"
        assert results[0].resource_id == "arn:aws:cloudfront::123:distribution/E123"
        assert results[0].region == "us-east-1"


# ---------------------------------------------------------------------------
# Machine Learning — SageMaker Endpoints
# ---------------------------------------------------------------------------

class TestDiscoverSageMakerEndpoints:
    def test_discovers_endpoints(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("sagemaker")
        stubber.add_response("list_endpoints", {
            "Endpoints": [{
                "EndpointName": "my-endpoint",
                "EndpointArn": "arn:aws:sagemaker:us-east-1:123:endpoint/my-endpoint",
                "EndpointStatus": "InService",
                "CreationTime": "2024-01-01T00:00:00Z",
                "LastModifiedTime": "2024-01-01T00:00:00Z",
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "sagemaker" else orig(svc, **kw)
        try:
            results = _discover_sagemaker_endpoints(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::SageMaker::Endpoint"


# ---------------------------------------------------------------------------
# Analytics — Kinesis Streams
# ---------------------------------------------------------------------------

class TestDiscoverKinesisStreams:
    def test_discovers_streams(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("kinesis")
        stubber.add_response("list_streams", {
            "StreamNames": ["my-stream"],
            "HasMoreStreams": False,
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "kinesis" else orig(svc, **kw)
        try:
            results = _discover_kinesis_streams(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::Kinesis::Stream"



# ---------------------------------------------------------------------------
# Pagination handling
# ---------------------------------------------------------------------------

class TestPagination:
    def test_lambda_pagination(self) -> None:
        """Lambda ListFunctions paginates via NextMarker."""
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("lambda")
        stubber.add_response("list_functions", {
            "Functions": [{
                "FunctionName": "fn-1",
                "FunctionArn": "arn:aws:lambda:us-east-1:123:function:fn-1",
            }],
            "NextMarker": "page2",
        })
        stubber.add_response("list_functions", {
            "Functions": [{
                "FunctionName": "fn-2",
                "FunctionArn": "arn:aws:lambda:us-east-1:123:function:fn-2",
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "lambda" else orig(svc, **kw)
        try:
            results = _discover_lambda_functions(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 2
        assert results[0].resource_id == "arn:aws:lambda:us-east-1:123:function:fn-1"
        assert results[1].resource_id == "arn:aws:lambda:us-east-1:123:function:fn-2"


# ---------------------------------------------------------------------------
# EBS Snapshots — OwnerIds=['self']
# ---------------------------------------------------------------------------

class TestDiscoverEBSSnapshots:
    def test_discovers_own_snapshots(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("ec2")
        stubber.add_response("describe_snapshots", {
            "Snapshots": [{
                "SnapshotId": "snap-abc",
                "Tags": [{"Key": "Name", "Value": "backup"}],
            }],
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: client if svc == "ec2" else orig(svc, **kw)
        try:
            results = _discover_ebs_snapshots(REGION)
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_type == "AWS::EC2::Snapshot"
        assert results[0].tags == {"Name": "backup"}


# ---------------------------------------------------------------------------
# Tag-based filtering
# ---------------------------------------------------------------------------

class TestTagFiltering:
    def test_get_tagged_arns(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("resourcegroupstaggingapi")
        stubber.add_response("get_resources", {
            "ResourceTagMappingList": [
                {"ResourceARN": "arn:aws:ec2:us-east-1:123:instance/i-1"},
                {"ResourceARN": "arn:aws:lambda:us-east-1:123:function:fn-1"},
            ],
            "PaginationToken": "",
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resourcegroupstaggingapi" else orig(svc, **kw)
        )
        try:
            arns = _get_tagged_arns(REGION, {"Env": "prod"})
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert arns == {
            "arn:aws:ec2:us-east-1:123:instance/i-1",
            "arn:aws:lambda:us-east-1:123:function:fn-1",
        }

    def test_tag_filter_returns_empty_when_no_matches(self) -> None:
        import src.tools.impact_assessor.fallback_discovery as mod

        client, stubber = _stub_client("resourcegroupstaggingapi")
        stubber.add_response("get_resources", {
            "ResourceTagMappingList": [],
            "PaginationToken": "",
        })
        stubber.activate()
        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            client if svc == "resourcegroupstaggingapi" else orig(svc, **kw)
        )
        try:
            result = _discover_all_sync(REGION, tag_filters={"Env": "nonexistent"})
        finally:
            mod.boto3.client = orig
            stubber.deactivate()

        assert result == []


# ---------------------------------------------------------------------------
# Service-level filtering
# ---------------------------------------------------------------------------

class TestServiceFiltering:
    def test_only_discovers_filtered_services(self) -> None:
        """When service_filters=['sqs'], only SQS resources are discovered."""
        import src.tools.impact_assessor.fallback_discovery as mod

        sqs_client, sqs_stubber = _stub_client("sqs")
        sqs_stubber.add_response("list_queues", {
            "QueueUrls": ["https://sqs.us-east-1.amazonaws.com/123/q1"],
        })
        sqs_stubber.activate()

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            sqs_client if svc == "sqs" else orig(svc, **kw)
        )
        try:
            results = _discover_all_sync(REGION, service_filters=["sqs"])
        finally:
            mod.boto3.client = orig
            sqs_stubber.deactivate()

        assert len(results) == 1
        assert all(r.resource_type == "AWS::SQS::Queue" for r in results)


# ---------------------------------------------------------------------------
# Exclude resource types filtering
# ---------------------------------------------------------------------------

class TestExcludeFiltering:
    def test_excludes_specified_types(self) -> None:
        """Excluded types are skipped entirely."""
        import src.tools.impact_assessor.fallback_discovery as mod

        sqs_client, sqs_stubber = _stub_client("sqs")
        sqs_stubber.add_response("list_queues", {
            "QueueUrls": ["https://sqs.us-east-1.amazonaws.com/123/q1"],
        })
        sqs_stubber.activate()

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            sqs_client if svc == "sqs" else orig(svc, **kw)
        )
        try:
            results = _discover_all_sync(
                REGION,
                service_filters=["sqs"],
                exclude_resource_types=["AWS::SQS::Queue"],
            )
        finally:
            mod.boto3.client = orig
            sqs_stubber.deactivate()

        assert results == []


# ---------------------------------------------------------------------------
# API error handling (graceful skip)
# ---------------------------------------------------------------------------

class TestAPIErrorHandling:
    def test_error_skips_resource_type(self) -> None:
        """If a discovery function raises ClientError, it's skipped."""
        import src.tools.impact_assessor.fallback_discovery as mod

        sqs_client, sqs_stubber = _stub_client("sqs")
        sqs_stubber.add_client_error(
            "list_queues",
            service_error_code="AccessDeniedException",
            service_message="Not authorized",
        )
        sqs_stubber.activate()

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            sqs_client if svc == "sqs" else orig(svc, **kw)
        )
        try:
            results = _discover_all_sync(REGION, service_filters=["sqs"])
        finally:
            mod.boto3.client = orig
            sqs_stubber.deactivate()

        assert results == []


# ---------------------------------------------------------------------------
# Async entry point
# ---------------------------------------------------------------------------

class TestDiscoverResourcesViaFallback:
    @pytest.mark.asyncio
    async def test_async_entry_point(self) -> None:
        """End-to-end async discovery returns DiscoveredResource list."""
        import src.tools.impact_assessor.fallback_discovery as mod

        sqs_client, sqs_stubber = _stub_client("sqs")
        sqs_stubber.add_response("list_queues", {
            "QueueUrls": [
                "https://sqs.us-east-1.amazonaws.com/123/queue-1",
                "https://sqs.us-east-1.amazonaws.com/123/queue-2",
            ],
        })
        sqs_stubber.activate()

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            sqs_client if svc == "sqs" else orig(svc, **kw)
        )
        try:
            results = await discover_resources_via_fallback(
                REGION,
                service_filters=["sqs"],
            )
        finally:
            mod.boto3.client = orig
            sqs_stubber.deactivate()

        assert len(results) == 2
        assert all(isinstance(r, DiscoveredResource) for r in results)
        assert all(r.resource_type == "AWS::SQS::Queue" for r in results)

    @pytest.mark.asyncio
    async def test_async_with_exclude(self) -> None:
        """Exclude filter works through the async path."""
        import src.tools.impact_assessor.fallback_discovery as mod

        sqs_client, sqs_stubber = _stub_client("sqs")
        # SQS should not even be called since it's excluded
        sqs_stubber.activate()

        orig = mod.boto3.client
        mod.boto3.client = lambda svc, **kw: (
            sqs_client if svc == "sqs" else orig(svc, **kw)
        )
        try:
            results = await discover_resources_via_fallback(
                REGION,
                service_filters=["sqs"],
                exclude_resource_types=["AWS::SQS::Queue"],
            )
        finally:
            mod.boto3.client = orig
            sqs_stubber.deactivate()

        assert results == []

    @pytest.mark.asyncio
    async def test_async_with_tag_filters(self) -> None:
        """Tag filters are applied via the Tagging API."""
        import src.tools.impact_assessor.fallback_discovery as mod

        tag_client, tag_stubber = _stub_client("resourcegroupstaggingapi")
        tag_stubber.add_response("get_resources", {
            "ResourceTagMappingList": [
                {"ResourceARN": "https://sqs.us-east-1.amazonaws.com/123/tagged-queue"},
            ],
            "PaginationToken": "",
        })
        tag_stubber.activate()

        sqs_client, sqs_stubber = _stub_client("sqs")
        sqs_stubber.add_response("list_queues", {
            "QueueUrls": [
                "https://sqs.us-east-1.amazonaws.com/123/tagged-queue",
                "https://sqs.us-east-1.amazonaws.com/123/untagged-queue",
            ],
        })
        sqs_stubber.activate()

        orig = mod.boto3.client

        def _mock_client(svc, **kw):
            if svc == "resourcegroupstaggingapi":
                return tag_client
            if svc == "sqs":
                return sqs_client
            return orig(svc, **kw)

        mod.boto3.client = _mock_client
        try:
            results = await discover_resources_via_fallback(
                REGION,
                service_filters=["sqs"],
                tag_filters={"Env": "prod"},
            )
        finally:
            mod.boto3.client = orig
            tag_stubber.deactivate()
            sqs_stubber.deactivate()

        assert len(results) == 1
        assert results[0].resource_id == "https://sqs.us-east-1.amazonaws.com/123/tagged-queue"
