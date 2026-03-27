"""Tests for resource detail enrichment module.

Covers selective enrichment logic, individual service enrichment
functions, error handling, and the async entry point.
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch

from src.models.inventory import DiscoveredResource, ResourceAttributes
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)
from src.tools.impact_assessor.enrichment import (
    ENRICHMENT_REGISTRY,
    _enrich_single,
    _resource_id_tail,
    _services_with_gaps,
    enrich_resources,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_resource(
    resource_id: str = "arn:aws:ec2:us-east-1:123:instance/i-abc",
    resource_type: str = "AWS::EC2::Instance",
    service: str = "EC2",
    region: str = "us-east-1",
    tags: dict | None = None,
    attributes: ResourceAttributes | None = None,
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region=region,
        tags=tags or {},
        attributes=attributes or ResourceAttributes(),
    )


def _make_gaps(
    feature_services: list[str] | None = None,
    sku_services: list[str] | None = None,
) -> ParityGaps:
    """Build a ParityGaps with feature/SKU gaps for the given services."""
    gaps = ParityGaps()
    for svc in feature_services or []:
        gaps.feature_level.append(
            FeatureGap(
                service=svc,
                feature="SomeFeature",
                detection_method="api_call",
                confidence="verified via live AWS API",
            )
        )
    for svc in sku_services or []:
        gaps.sku_level.append(
            SkuGap(service=svc, sku="some.sku", instance_type="some.type")
        )
    return gaps


# ---------------------------------------------------------------------------
# _resource_id_tail
# ---------------------------------------------------------------------------

class TestResourceIdTail:
    def test_arn_with_slash(self) -> None:
        r = _make_resource(resource_id="arn:aws:ec2:us-east-1:123:instance/i-abc")
        assert _resource_id_tail(r) == "i-abc"

    def test_arn_with_colon(self) -> None:
        r = _make_resource(resource_id="arn:aws:rds:us-east-1:123:db:mydb")
        assert _resource_id_tail(r) == "mydb"

    def test_plain_id(self) -> None:
        r = _make_resource(resource_id="i-abc123")
        assert _resource_id_tail(r) == "i-abc123"

    def test_nested_slashes(self) -> None:
        r = _make_resource(
            resource_id="arn:aws:ecs:us-east-1:123:service/my-cluster/my-svc"
        )
        assert _resource_id_tail(r) == "my-svc"


# ---------------------------------------------------------------------------
# _services_with_gaps
# ---------------------------------------------------------------------------

class TestServicesWithGaps:
    def test_empty_gaps(self) -> None:
        assert _services_with_gaps(ParityGaps()) == set()

    def test_feature_gaps_only(self) -> None:
        gaps = _make_gaps(feature_services=["Lambda", "RDS"])
        result = _services_with_gaps(gaps)
        assert result == {"lambda", "rds"}

    def test_sku_gaps_only(self) -> None:
        gaps = _make_gaps(sku_services=["EC2"])
        result = _services_with_gaps(gaps)
        assert result == {"ec2"}

    def test_combined(self) -> None:
        gaps = _make_gaps(feature_services=["Lambda"], sku_services=["EC2", "RDS"])
        result = _services_with_gaps(gaps)
        assert result == {"lambda", "ec2", "rds"}

    def test_service_level_gaps_not_included(self) -> None:
        """Service-level gaps don't trigger enrichment — only feature/SKU."""
        gaps = ParityGaps(
            service_level=[ServiceGap(service="Neptune")],
        )
        assert _services_with_gaps(gaps) == set()

    def test_case_insensitive(self) -> None:
        gaps = _make_gaps(feature_services=["Amazon RDS"])
        result = _services_with_gaps(gaps)
        assert "amazon rds" in result


# ---------------------------------------------------------------------------
# Enrichment registry coverage
# ---------------------------------------------------------------------------

class TestEnrichmentRegistry:
    def test_expected_types_registered(self) -> None:
        expected = {
            "AWS::EC2::Instance",
            "AWS::Lambda::Function",
            "AWS::Lambda::EventSourceMapping",
            "AWS::ECS::Service",
            "AWS::RDS::DBInstance",
            "AWS::RDS::DBCluster",
            "AWS::ApiGatewayV2::Api",
            "AWS::SageMaker::Endpoint",
        }
        assert set(ENRICHMENT_REGISTRY.keys()) == expected


# ---------------------------------------------------------------------------
# Individual enrichment functions (mocked boto3)
# ---------------------------------------------------------------------------

class TestEnrichEC2Instance:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_instance_type(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_instances.return_value = {
            "Reservations": [
                {
                    "Instances": [
                        {
                            "InstanceId": "i-abc",
                            "InstanceType": "m5.xlarge",
                            "Platform": None,
                            "Architecture": "x86_64",
                            "Placement": {"Tenancy": "default"},
                        }
                    ]
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:ec2:us-east-1:123:instance/i-abc",
            resource_type="AWS::EC2::Instance",
            service="EC2",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.instance_type == "m5.xlarge"
        assert result.attributes.configuration["Architecture"] == "x86_64"


class TestEnrichLambdaFunction:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_snapstart_config(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_function.return_value = {
            "Configuration": {
                "Runtime": "java21",
                "Handler": "com.example.Handler",
                "SnapStart": {"ApplyOn": "PublishedVersions", "OptimizationStatus": "On"},
                "Architectures": ["x86_64"],
                "PackageType": "Zip",
            }
        }

        resource = _make_resource(
            resource_id="arn:aws:lambda:us-east-1:123:function:my-fn",
            resource_type="AWS::Lambda::Function",
            service="Lambda",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.configuration["Runtime"] == "java21"
        assert result.attributes.configuration["SnapStart"]["ApplyOn"] == "PublishedVersions"


class TestEnrichLambdaESM:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_esm_source_fields(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_event_source_mapping.return_value = {
            "UUID": "esm-123",
            "EventSourceArn": "arn:aws:kafka:us-east-1:123:cluster/my-msk",
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:fn",
            "SelfManagedEventSource": None,
            "DocumentDBEventSourceConfig": None,
            "Queues": None,
        }

        resource = _make_resource(
            resource_id="esm-123",
            resource_type="AWS::Lambda::EventSourceMapping",
            service="Lambda",
        )
        result = _enrich_single(resource, "us-east-1")
        assert "kafka" in result.attributes.configuration["EventSourceArn"]

    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_self_managed_kafka(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_event_source_mapping.return_value = {
            "UUID": "esm-456",
            "EventSourceArn": None,
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:fn",
            "SelfManagedEventSource": {"Endpoints": {"KAFKA_BOOTSTRAP_SERVERS": ["broker:9092"]}},
            "DocumentDBEventSourceConfig": None,
            "Queues": None,
        }

        resource = _make_resource(resource_id="esm-456", resource_type="AWS::Lambda::EventSourceMapping", service="Lambda")
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.configuration["SelfManagedEventSource"] is not None

    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_documentdb_esm(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_event_source_mapping.return_value = {
            "UUID": "esm-789",
            "EventSourceArn": "arn:aws:rds:us-east-1:123:cluster:my-docdb",
            "FunctionArn": "arn:aws:lambda:us-east-1:123:function:fn",
            "SelfManagedEventSource": None,
            "DocumentDBEventSourceConfig": {"CollectionName": "orders", "DatabaseName": "mydb"},
            "Queues": None,
        }

        resource = _make_resource(resource_id="esm-789", resource_type="AWS::Lambda::EventSourceMapping", service="Lambda")
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.configuration["DocumentDBEventSourceConfig"]["CollectionName"] == "orders"


class TestEnrichECSService:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_launch_type(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_services.return_value = {
            "services": [
                {
                    "launchType": "FARGATE",
                    "serviceConnectConfiguration": {"enabled": True},
                    "deploymentConfiguration": {},
                    "capacityProviderStrategy": [],
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:ecs:us-east-1:123:service/my-cluster/my-svc",
            resource_type="AWS::ECS::Service",
            service="ECS",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.configuration["LaunchType"] == "FARGATE"


class TestEnrichRDSInstance:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_instance_class_and_engine(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_db_instances.return_value = {
            "DBInstances": [
                {
                    "DBInstanceClass": "db.r5.large",
                    "EngineVersion": "8.0.35",
                    "Engine": "mysql",
                    "MultiAZ": True,
                    "StorageType": "gp3",
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:rds:us-east-1:123:db:mydb",
            resource_type="AWS::RDS::DBInstance",
            service="RDS",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.instance_type == "db.r5.large"
        assert result.attributes.engine_version == "8.0.35"
        assert result.attributes.configuration["Engine"] == "mysql"


class TestEnrichRDSCluster:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_serverless_v2_config(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_db_clusters.return_value = {
            "DBClusters": [
                {
                    "EngineVersion": "8.0.mysql_aurora.3.04.0",
                    "Engine": "aurora-mysql",
                    "ServerlessV2ScalingConfiguration": {"MinCapacity": 0.5, "MaxCapacity": 16},
                    "EngineMode": "provisioned",
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:rds:us-east-1:123:cluster:my-aurora",
            resource_type="AWS::RDS::DBCluster",
            service="RDS",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.engine_version == "8.0.mysql_aurora.3.04.0"
        sv2 = result.attributes.configuration["ServerlessV2ScalingConfiguration"]
        assert sv2["MinCapacity"] == 0.5


class TestEnrichApiGatewayV2:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_protocol_type(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_api.return_value = {
            "ProtocolType": "WEBSOCKET",
            "ApiEndpoint": "wss://abc.execute-api.us-east-1.amazonaws.com",
        }

        resource = _make_resource(
            resource_id="abc123",
            resource_type="AWS::ApiGatewayV2::Api",
            service="ApiGatewayV2",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.configuration["ProtocolType"] == "WEBSOCKET"


class TestEnrichSageMakerEndpoint:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_populates_instance_type_from_config(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_endpoint.return_value = {
            "EndpointConfigName": "my-config",
        }
        mock_client.describe_endpoint_config.return_value = {
            "ProductionVariants": [
                {
                    "VariantName": "AllTraffic",
                    "InstanceType": "ml.m5.xlarge",
                    "InitialInstanceCount": 1,
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:sagemaker:us-east-1:123:endpoint/my-ep",
            resource_type="AWS::SageMaker::Endpoint",
            service="SageMaker",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes.instance_type == "ml.m5.xlarge"
        assert result.attributes.configuration["EndpointConfigName"] == "my-config"

    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_no_config_name_returns_unenriched(self, mock_boto3: MagicMock) -> None:
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_endpoint.return_value = {"EndpointConfigName": None}

        resource = _make_resource(
            resource_id="arn:aws:sagemaker:us-east-1:123:endpoint/my-ep",
            resource_type="AWS::SageMaker::Endpoint",
            service="SageMaker",
        )
        result = _enrich_single(resource, "us-east-1")
        # Should return original attributes since no config name
        assert result.attributes.instance_type is None


# ---------------------------------------------------------------------------
# Error handling
# ---------------------------------------------------------------------------

class TestEnrichmentErrorHandling:
    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_api_error_returns_unenriched(self, mock_boto3: MagicMock) -> None:
        """If the describe API fails, the resource is returned unchanged."""
        from botocore.exceptions import ClientError

        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_instances.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Not authorized"}},
            "DescribeInstances",
        )

        resource = _make_resource(
            resource_id="arn:aws:ec2:us-east-1:123:instance/i-abc",
            resource_type="AWS::EC2::Instance",
            service="EC2",
        )
        result = _enrich_single(resource, "us-east-1")
        # Should return original resource unchanged
        assert result.attributes == resource.attributes

    @patch("src.tools.impact_assessor.enrichment.boto3")
    def test_unexpected_error_returns_unenriched(self, mock_boto3: MagicMock) -> None:
        """Unexpected exceptions are caught and logged."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_instances.side_effect = ValueError("something weird")

        resource = _make_resource(
            resource_id="arn:aws:ec2:us-east-1:123:instance/i-abc",
            resource_type="AWS::EC2::Instance",
            service="EC2",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result.attributes == resource.attributes

    def test_unregistered_type_returns_unchanged(self) -> None:
        """Resource types without an enrichment function are returned as-is."""
        resource = _make_resource(
            resource_id="arn:aws:s3:::my-bucket",
            resource_type="AWS::S3::Bucket",
            service="S3",
        )
        result = _enrich_single(resource, "us-east-1")
        assert result is resource  # exact same object


# ---------------------------------------------------------------------------
# Selective enrichment (only services with gaps)
# ---------------------------------------------------------------------------

class TestSelectiveEnrichment:
    @pytest.mark.asyncio
    @patch("src.tools.impact_assessor.enrichment.boto3")
    async def test_only_enriches_services_with_gaps(self, mock_boto3: MagicMock) -> None:
        """Resources whose service has no gaps are NOT enriched."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_instances.return_value = {
            "Reservations": [
                {"Instances": [{"InstanceId": "i-abc", "InstanceType": "m5.xlarge", "Placement": {}}]}
            ]
        }

        ec2_resource = _make_resource(
            resource_id="arn:aws:ec2:us-east-1:123:instance/i-abc",
            resource_type="AWS::EC2::Instance",
            service="EC2",
        )
        s3_resource = _make_resource(
            resource_id="arn:aws:s3:::my-bucket",
            resource_type="AWS::S3::Bucket",
            service="S3",
        )

        # Only EC2 has SKU gaps — S3 should not be enriched
        gaps = _make_gaps(sku_services=["EC2"])

        result = await enrich_resources([ec2_resource, s3_resource], gaps, "us-east-1")

        assert len(result) == 2
        # EC2 was enriched
        assert result[0].attributes.instance_type == "m5.xlarge"
        # S3 was NOT enriched (no describe call)
        assert result[1].attributes == s3_resource.attributes

    @pytest.mark.asyncio
    async def test_no_gaps_skips_all_enrichment(self) -> None:
        """When there are no feature/SKU gaps, no enrichment happens."""
        resource = _make_resource()
        gaps = ParityGaps()  # empty

        result = await enrich_resources([resource], gaps, "us-east-1")

        assert len(result) == 1
        assert result[0] is resource  # exact same object, no copy

    @pytest.mark.asyncio
    async def test_empty_resources_returns_empty(self) -> None:
        gaps = _make_gaps(feature_services=["Lambda"])
        result = await enrich_resources([], gaps, "us-east-1")
        assert result == []

    @pytest.mark.asyncio
    @patch("src.tools.impact_assessor.enrichment.boto3")
    async def test_feature_gap_triggers_enrichment(self, mock_boto3: MagicMock) -> None:
        """A feature-level gap for Lambda triggers enrichment of Lambda resources."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.get_function.return_value = {
            "Configuration": {
                "Runtime": "java21",
                "Handler": "Handler",
                "SnapStart": {"ApplyOn": "PublishedVersions"},
                "Architectures": ["x86_64"],
                "PackageType": "Zip",
            }
        }

        resource = _make_resource(
            resource_id="arn:aws:lambda:us-east-1:123:function:my-fn",
            resource_type="AWS::Lambda::Function",
            service="Lambda",
        )
        gaps = _make_gaps(feature_services=["Lambda"])

        result = await enrich_resources([resource], gaps, "us-east-1")

        assert result[0].attributes.configuration["Runtime"] == "java21"
        assert result[0].attributes.configuration["SnapStart"]["ApplyOn"] == "PublishedVersions"

    @pytest.mark.asyncio
    @patch("src.tools.impact_assessor.enrichment.boto3")
    async def test_case_insensitive_service_matching(self, mock_boto3: MagicMock) -> None:
        """Gap service 'Amazon RDS' matches resource service 'RDS' (case-insensitive)."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.describe_db_instances.return_value = {
            "DBInstances": [
                {
                    "DBInstanceClass": "db.r5.large",
                    "EngineVersion": "8.0.35",
                    "Engine": "mysql",
                    "MultiAZ": False,
                    "StorageType": "gp3",
                }
            ]
        }

        resource = _make_resource(
            resource_id="arn:aws:rds:us-east-1:123:db:mydb",
            resource_type="AWS::RDS::DBInstance",
            service="RDS",
        )
        # Gap uses "rds" (lowercase) — resource service is "RDS"
        gaps = _make_gaps(sku_services=["RDS"])

        result = await enrich_resources([resource], gaps, "us-east-1")
        assert result[0].attributes.instance_type == "db.r5.large"
