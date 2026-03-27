"""Tests for the resource impact classification engine."""

from __future__ import annotations

import pytest

from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    ResourceAttributes,
)
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)
from src.tools.impact_assessor.classifier import (
    ClassificationResult,
    UnmappedResource,
    _check_feature_level,
    _check_service_level,
    _check_sku_level,
    _check_sub_service_level,
    _extract_cfn_prefix,
    _find_candidate_gaps,
    _resolve_attribute,
    _suggest_alternative_sku,
    classify_esm_source_type,
    classify_resources,
)


# ---------------------------------------------------------------------------
# Helpers to build test fixtures
# ---------------------------------------------------------------------------

def _resource(
    resource_type: str,
    resource_id: str = "test-resource",
    service: str = "test",
    region: str = "us-east-1",
    instance_type: str | None = None,
    configuration: dict | None = None,
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region=region,
        attributes=ResourceAttributes(
            instance_type=instance_type,
            configuration=configuration or {},
        ),
    )


def _service_gap(service: str) -> ServiceGap:
    return ServiceGap(service=service)


def _sub_service_gap(service: str, sub_service: str, endpoint_key: str) -> SubServiceGap:
    return SubServiceGap(service=service, sub_service=sub_service, endpoint_key=endpoint_key)


def _feature_gap(service: str, feature: str) -> FeatureGap:
    return FeatureGap(
        service=service,
        feature=feature,
        detection_method="api_call",
        confidence="verified via live AWS API",
    )


def _sku_gap(service: str, sku: str, instance_type: str | None = None) -> SkuGap:
    return SkuGap(service=service, sku=sku, instance_type=instance_type or sku)


def _gaps(
    service_level: list[ServiceGap] | None = None,
    sub_service_level: list[SubServiceGap] | None = None,
    feature_level: list[FeatureGap] | None = None,
    sku_level: list[SkuGap] | None = None,
) -> ParityGaps:
    return ParityGaps(
        service_level=service_level or [],
        sub_service_level=sub_service_level or [],
        feature_level=feature_level or [],
        sku_level=sku_level or [],
    )


# ===================================================================
# Unit tests: _extract_cfn_prefix
# ===================================================================

class TestExtractCfnPrefix:
    def test_standard_three_part(self):
        assert _extract_cfn_prefix("AWS::Neptune::DBCluster") == "AWS::Neptune"

    def test_two_part(self):
        assert _extract_cfn_prefix("AWS::Lambda") == "AWS::Lambda"

    def test_single_part(self):
        assert _extract_cfn_prefix("Custom") == "Custom"


# ===================================================================
# Unit tests: _resolve_attribute
# ===================================================================

class TestResolveAttribute:
    def test_simple_key(self):
        assert _resolve_attribute({"Foo": 42}, "Foo") == 42

    def test_nested_key(self):
        assert _resolve_attribute({"A": {"B": {"C": 1}}}, "A.B.C") == 1

    def test_missing_key(self):
        assert _resolve_attribute({"A": 1}, "B") is None

    def test_missing_nested(self):
        assert _resolve_attribute({"A": {"B": 1}}, "A.C") is None

    def test_non_dict_intermediate(self):
        assert _resolve_attribute({"A": "string"}, "A.B") is None


# ===================================================================
# Unit tests: classify_esm_source_type
# ===================================================================

class TestClassifyEsmSourceType:
    def test_self_managed_kafka(self):
        config = {"SelfManagedEventSource": {"Endpoints": {"KAFKA_BOOTSTRAP_SERVERS": ["broker:9092"]}}}
        assert classify_esm_source_type(config) == "self_managed_kafka"

    def test_documentdb(self):
        config = {"DocumentDBEventSourceConfig": {"DatabaseName": "mydb"}}
        assert classify_esm_source_type(config) == "documentdb"

    def test_amazon_mq(self):
        config = {"Queues": ["my-queue"], "EventSourceArn": "arn:aws:mq:us-east-1:123:broker:my-broker"}
        assert classify_esm_source_type(config) == "amazon_mq"

    def test_dynamodb_streams(self):
        config = {"EventSourceArn": "arn:aws:dynamodb:us-east-1:123:table/my-table/stream/2024-01-01"}
        assert classify_esm_source_type(config) == "dynamodb_streams"

    def test_kinesis(self):
        config = {"EventSourceArn": "arn:aws:kinesis:us-east-1:123:stream/my-stream"}
        assert classify_esm_source_type(config) == "kinesis"

    def test_sqs(self):
        config = {"EventSourceArn": "arn:aws:sqs:us-east-1:123:my-queue"}
        assert classify_esm_source_type(config) == "sqs"

    def test_amazon_msk(self):
        config = {"EventSourceArn": "arn:aws:kafka:us-east-1:123:cluster/my-cluster/uuid"}
        assert classify_esm_source_type(config) == "amazon_msk"

    def test_unknown(self):
        config = {"EventSourceArn": "arn:aws:something:us-east-1:123:unknown"}
        assert classify_esm_source_type(config) == "unknown"

    def test_empty_config(self):
        assert classify_esm_source_type({}) == "unknown"

    def test_priority_self_managed_over_arn(self):
        """SelfManagedEventSource takes priority even if EventSourceArn is present."""
        config = {
            "SelfManagedEventSource": {"Endpoints": {}},
            "EventSourceArn": "arn:aws:kafka:us-east-1:123:cluster/c/uuid",
        }
        assert classify_esm_source_type(config) == "self_managed_kafka"

    def test_priority_documentdb_over_arn(self):
        """DocumentDBEventSourceConfig takes priority over EventSourceArn."""
        config = {
            "DocumentDBEventSourceConfig": {"DatabaseName": "db"},
            "EventSourceArn": "arn:aws:dynamodb:us-east-1:123:table/t/stream/s",
        }
        assert classify_esm_source_type(config) == "documentdb"

    def test_priority_queues_over_arn(self):
        """Queues field takes priority over EventSourceArn pattern."""
        config = {
            "Queues": ["q1"],
            "EventSourceArn": "arn:aws:sqs:us-east-1:123:q1",
        }
        assert classify_esm_source_type(config) == "amazon_mq"


# ===================================================================
# Unit tests: Service-level check
# ===================================================================

class TestCheckServiceLevel:
    def test_exact_match(self):
        gap = _check_service_level("AWS::Neptune", [_service_gap("Neptune")])
        assert gap is not None
        assert gap.service == "Neptune"

    def test_case_insensitive(self):
        gap = _check_service_level("AWS::Neptune", [_service_gap("neptune")])
        assert gap is not None

    def test_prefix_match_layer0_no_longer_matches(self):
        """Layer 0 granular names like 'Amazon Neptune clusters Auto Scaling'
        should NOT match at service level — they are feature-as-product gaps,
        not core service gaps."""
        gap = _check_service_level(
            "AWS::Neptune",
            [_service_gap("Amazon Neptune clusters Auto Scaling")],
        )
        assert gap is None

    def test_feature_as_product_lambda_code_scanning(self):
        """'Lambda Code Scanning' should NOT block all Lambda functions."""
        gap = _check_service_level(
            "AWS::Lambda",
            [_service_gap("Lambda Code Scanning")],
        )
        assert gap is None

    def test_feature_as_product_cloudwatch_data_protection(self):
        """'Amazon CloudWatch Logs Data Protection' should NOT block all log groups."""
        gap = _check_service_level(
            "AWS::Logs",
            [_service_gap("Amazon CloudWatch Logs Data Protection")],
        )
        assert gap is None

    def test_feature_as_product_dynamodb_accelerator(self):
        """'Amazon DynamoDB Accelerator' (DAX) should NOT block all DynamoDB tables."""
        gap = _check_service_level(
            "AWS::DynamoDB",
            [_service_gap("Amazon DynamoDB Accelerator")],
        )
        assert gap is None

    def test_feature_as_product_elasticache_data_tiering(self):
        """'Amazon ElastiCache Data tiering' should NOT block all ElastiCache resources."""
        gap = _check_service_level(
            "AWS::ElastiCache",
            [_service_gap("Amazon ElastiCache Data tiering")],
        )
        assert gap is None

    def test_core_service_still_blocks(self):
        """Core service names like 'Amazon Neptune' still block resources."""
        gap = _check_service_level(
            "AWS::Neptune",
            [_service_gap("Amazon Neptune")],
        )
        assert gap is not None
        assert gap.service == "Amazon Neptune"

    def test_no_match(self):
        gap = _check_service_level("AWS::EC2", [_service_gap("Neptune")])
        assert gap is None

    def test_unmapped_prefix(self):
        gap = _check_service_level("AWS::Custom", [_service_gap("Neptune")])
        assert gap is None


# ===================================================================
# Unit tests: Sub-service check
# ===================================================================

class TestCheckSubServiceLevel:
    def test_match(self):
        gap = _check_sub_service_level(
            "AWS::ApiGatewayV2",
            [_sub_service_gap("API Gateway", "apigatewayv2", "apigatewayv2")],
        )
        assert gap is not None

    def test_no_match(self):
        gap = _check_sub_service_level(
            "AWS::Lambda",
            [_sub_service_gap("API Gateway", "apigatewayv2", "apigatewayv2")],
        )
        assert gap is None


# ===================================================================
# Unit tests: Feature-level check
# ===================================================================

class TestCheckFeatureLevel:
    def test_lambda_snapstart(self):
        res = _resource(
            "AWS::Lambda::Function",
            configuration={"Configuration": {"SnapStart": {"ApplyOn": "PublishedVersions"}}},
        )
        gaps = [_feature_gap("Lambda", "SnapStart")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None
        assert gap.feature == "SnapStart"

    def test_lambda_snapstart_not_enabled(self):
        res = _resource(
            "AWS::Lambda::Function",
            configuration={"Configuration": {"SnapStart": {"ApplyOn": "None"}}},
        )
        gaps = [_feature_gap("Lambda", "SnapStart")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is None

    def test_ecs_fargate(self):
        res = _resource("AWS::ECS::Service", configuration={"LaunchType": "FARGATE"})
        gaps = [_feature_gap("ECS", "Fargate")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None
        assert gap.feature == "Fargate"

    def test_ecs_ec2_launch_type_no_match(self):
        res = _resource("AWS::ECS::Service", configuration={"LaunchType": "EC2"})
        gaps = [_feature_gap("ECS", "Fargate")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is None

    def test_rds_serverless_v2(self):
        res = _resource(
            "AWS::RDS::DBCluster",
            configuration={"ServerlessV2ScalingConfiguration": {"MinCapacity": 0.5}},
        )
        gaps = [_feature_gap("RDS", "Aurora Serverless v2")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_apigw_websocket(self):
        res = _resource("AWS::ApiGatewayV2::Api", configuration={"ProtocolType": "WEBSOCKET"})
        gaps = [_feature_gap("API Gateway", "WebSockets API")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_apigw_http(self):
        res = _resource("AWS::ApiGatewayV2::Api", configuration={"ProtocolType": "HTTP"})
        gaps = [_feature_gap("API Gateway", "HTTP APIs (API Gateway v2)")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_esm_msk_via_arn(self):
        res = _resource(
            "AWS::Lambda::EventSourceMapping",
            configuration={"EventSourceArn": "arn:aws:kafka:us-east-1:123:cluster/my-cluster/uuid"},
        )
        gaps = [_feature_gap("Lambda", "ESM — Amazon MSK")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_esm_self_managed_kafka(self):
        res = _resource(
            "AWS::Lambda::EventSourceMapping",
            configuration={"SelfManagedEventSource": {"Endpoints": {}}},
        )
        gaps = [_feature_gap("Lambda", "ESM — Self-Managed Kafka")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_esm_documentdb(self):
        res = _resource(
            "AWS::Lambda::EventSourceMapping",
            configuration={"DocumentDBEventSourceConfig": {"DatabaseName": "db"}},
        )
        gaps = [_feature_gap("Lambda", "ESM — DocumentDB")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_esm_amazon_mq(self):
        res = _resource(
            "AWS::Lambda::EventSourceMapping",
            configuration={"EventSourceArn": "arn:aws:mq:us-east-1:123:broker:my-broker"},
        )
        gaps = [_feature_gap("Lambda", "ESM — Amazon MQ")]
        gap, rule = _check_feature_level(res, gaps)
        assert gap is not None

    def test_no_feature_gap_no_match(self):
        """Feature detected but not in gaps → no match."""
        res = _resource("AWS::ECS::Service", configuration={"LaunchType": "FARGATE"})
        gaps = [_feature_gap("Lambda", "SnapStart")]  # different feature
        gap, rule = _check_feature_level(res, gaps)
        assert gap is None


# ===================================================================
# Unit tests: SKU-level check
# ===================================================================

class TestCheckSkuLevel:
    def test_ec2_instance_type_blocked(self):
        res = _resource("AWS::EC2::Instance", instance_type="m4.xlarge")
        gap = _check_sku_level(res, [_sku_gap("EC2", "m4.xlarge")])
        assert gap is not None

    def test_ec2_instance_type_safe(self):
        res = _resource("AWS::EC2::Instance", instance_type="m5.xlarge")
        gap = _check_sku_level(res, [_sku_gap("EC2", "m4.xlarge")])
        assert gap is None

    def test_rds_instance_class_from_config(self):
        res = _resource(
            "AWS::RDS::DBInstance",
            configuration={"DBInstanceClass": "db.r4.large"},
        )
        gap = _check_sku_level(res, [_sku_gap("RDS", "db.r4.large")])
        assert gap is not None

    def test_case_insensitive(self):
        res = _resource("AWS::EC2::Instance", instance_type="M4.XLARGE")
        gap = _check_sku_level(res, [_sku_gap("EC2", "m4.xlarge")])
        assert gap is not None

    def test_no_instance_type(self):
        res = _resource("AWS::Lambda::Function")
        gap = _check_sku_level(res, [_sku_gap("EC2", "m4.xlarge")])
        assert gap is None


# ===================================================================
# Unit tests: SKU alternative suggestion
# ===================================================================

class TestSuggestAlternativeSku:
    def test_next_gen_ec2(self):
        alt = _suggest_alternative_sku("m4.xlarge", [_sku_gap("EC2", "m4.xlarge")])
        assert alt == "m5.xlarge"

    def test_next_gen_rds(self):
        alt = _suggest_alternative_sku("db.r4.large", [_sku_gap("RDS", "db.r4.large")])
        assert alt == "db.r5.large"

    def test_skip_blocked_gen(self):
        """If next gen is also blocked, skip to the one after."""
        gaps = [_sku_gap("EC2", "m4.xlarge"), _sku_gap("EC2", "m5.xlarge")]
        alt = _suggest_alternative_sku("m4.xlarge", gaps)
        assert alt == "m6.xlarge"

    def test_no_match_pattern(self):
        alt = _suggest_alternative_sku("custom-type", [])
        assert alt is None


# ===================================================================
# Unit tests: Unmapped resource detection
# ===================================================================

class TestFindCandidateGaps:
    def test_fsx_matches_fsx_gap(self):
        gaps = _gaps(service_level=[_service_gap("FSx Open ZFS")])
        candidates = _find_candidate_gaps("AWS::FSx::FileSystem", gaps)
        assert len(candidates) == 1
        assert "FSx Open ZFS" in candidates[0]

    def test_no_keyword_match(self):
        gaps = _gaps(service_level=[_service_gap("Neptune")])
        candidates = _find_candidate_gaps("AWS::FSx::FileSystem", gaps)
        assert len(candidates) == 0

    def test_feature_gap_candidate(self):
        gaps = _gaps(feature_level=[_feature_gap("FSx", "Open ZFS")])
        candidates = _find_candidate_gaps("AWS::FSx::FileSystem", gaps)
        assert len(candidates) >= 1


# ===================================================================
# Integration tests: classify_resources end-to-end
# ===================================================================

class TestClassifyResources:
    def test_service_level_blocked(self):
        """Neptune resource blocked by service-level gap."""
        resources = [_resource("AWS::Neptune::DBCluster", service="neptune")]
        gaps = _gaps(service_level=[_service_gap("Neptune")])
        result = classify_resources(resources, gaps)
        assert len(result.classified_resources) == 1
        assert result.classified_resources[0].status == "blocked"
        assert "Neptune" in result.classified_resources[0].reason

    def test_service_level_feature_as_product_not_blocked(self):
        """Neptune resource NOT blocked by Layer 0 granular gap name
        like 'Amazon Neptune clusters Auto Scaling' — that's a feature,
        not the core service."""
        resources = [_resource("AWS::Neptune::DBCluster", service="neptune")]
        gaps = _gaps(service_level=[_service_gap("Amazon Neptune clusters Auto Scaling")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_sub_service_blocked(self):
        """API Gateway v2 resource blocked by sub-service gap."""
        resources = [_resource("AWS::ApiGatewayV2::Api", service="apigatewayv2")]
        gaps = _gaps(sub_service_level=[
            _sub_service_gap("API Gateway", "apigatewayv2", "apigatewayv2"),
        ])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_feature_level_blocked_snapstart(self):
        """Lambda with SnapStart blocked by feature gap."""
        resources = [
            _resource(
                "AWS::Lambda::Function",
                service="lambda",
                configuration={"Configuration": {"SnapStart": {"ApplyOn": "PublishedVersions"}}},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("Lambda", "SnapStart")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"
        assert "SnapStart" in result.classified_resources[0].reason

    def test_feature_level_blocked_esm_msk(self):
        """Lambda ESM with MSK source blocked by feature gap."""
        resources = [
            _resource(
                "AWS::Lambda::EventSourceMapping",
                service="lambda",
                configuration={"EventSourceArn": "arn:aws:kafka:us-east-1:123:cluster/c/uuid"},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("Lambda", "ESM — Amazon MSK")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_feature_level_blocked_ecs_fargate(self):
        """ECS service with Fargate blocked by feature gap."""
        resources = [
            _resource(
                "AWS::ECS::Service",
                service="ecs",
                configuration={"LaunchType": "FARGATE"},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("ECS", "Fargate")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_feature_level_blocked_apigw_websocket(self):
        """API Gateway v2 WebSocket API blocked by feature gap."""
        resources = [
            _resource(
                "AWS::ApiGatewayV2::Api",
                service="apigatewayv2",
                configuration={"ProtocolType": "WEBSOCKET"},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("API Gateway", "WebSockets API")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_sku_level_blocked_with_alternative(self):
        """EC2 with old instance type blocked, alternative suggested."""
        resources = [
            _resource("AWS::EC2::Instance", service="ec2", instance_type="m4.xlarge")
        ]
        gaps = _gaps(sku_level=[_sku_gap("EC2", "m4.xlarge")])
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "blocked"
        assert "m4.xlarge" in cr.reason
        assert "m5.xlarge" in cr.remediation

    def test_safe_resource(self):
        """EC2 with available instance type is safe."""
        resources = [
            _resource("AWS::EC2::Instance", service="ec2", instance_type="m5.xlarge")
        ]
        gaps = _gaps(sku_level=[_sku_gap("EC2", "m4.xlarge")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_safe_no_gaps(self):
        """Resource with no gaps at all is safe."""
        resources = [_resource("AWS::S3::Bucket", service="s3")]
        gaps = _gaps()
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_unmapped_resource_with_candidates(self):
        """Unmapped resource type with candidate gaps → review_needed."""
        resources = [_resource("AWS::FSx::FileSystem", service="fsx")]
        gaps = _gaps(service_level=[_service_gap("FSx Open ZFS")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "review_needed"
        assert len(result.unmapped_resources) == 1
        assert result.unmapped_resources[0].resource_type == "AWS::FSx::FileSystem"
        assert len(result.unmapped_resources[0].candidate_gaps) >= 1

    def test_unmapped_resource_no_candidates(self):
        """Unmapped resource type with no candidate gaps → safe."""
        resources = [_resource("AWS::Custom::Widget", service="custom")]
        gaps = _gaps(service_level=[_service_gap("Neptune")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"
        assert len(result.unmapped_resources) == 1
        assert len(result.unmapped_resources[0].candidate_gaps) == 0

    def test_service_check_takes_priority_over_feature(self):
        """Service-level block takes priority — feature check is skipped."""
        resources = [
            _resource(
                "AWS::Neptune::DBCluster",
                service="neptune",
                configuration={"ServerlessV2ScalingConfiguration": {"MinCapacity": 0.5}},
            )
        ]
        gaps = _gaps(
            service_level=[_service_gap("Neptune")],
            feature_level=[_feature_gap("RDS", "Aurora Serverless v2")],
        )
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "blocked"
        assert "Neptune" in cr.reason
        # Should be blocked at service level, not feature level
        assert "Aurora Serverless" not in cr.reason

    def test_mixed_resources(self):
        """Multiple resources with different classifications."""
        resources = [
            _resource("AWS::Neptune::DBCluster", resource_id="neptune-1", service="neptune"),
            _resource("AWS::S3::Bucket", resource_id="bucket-1", service="s3"),
            _resource(
                "AWS::EC2::Instance",
                resource_id="ec2-1",
                service="ec2",
                instance_type="m4.xlarge",
            ),
            _resource("AWS::FSx::FileSystem", resource_id="fsx-1", service="fsx"),
        ]
        gaps = _gaps(
            service_level=[_service_gap("Neptune")],
            sku_level=[_sku_gap("EC2", "m4.xlarge")],
        )
        result = classify_resources(resources, gaps)

        statuses = {cr.resource.resource_id: cr.status for cr in result.classified_resources}
        assert statuses["neptune-1"] == "blocked"
        assert statuses["bucket-1"] == "safe"
        assert statuses["ec2-1"] == "blocked"
        # FSx is unmapped but no FSx-related gaps → safe
        # (Neptune gap doesn't match FSx keywords)
        assert statuses["fsx-1"] == "safe"

    def test_rds_instance_class_sku_blocked(self):
        """RDS instance with old instance class blocked at SKU level."""
        resources = [
            _resource(
                "AWS::RDS::DBInstance",
                service="rds",
                configuration={"DBInstanceClass": "db.r4.large"},
            )
        ]
        gaps = _gaps(sku_level=[_sku_gap("RDS", "db.r4.large")])
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "blocked"
        assert "db.r4.large" in cr.reason
        assert "db.r5.large" in cr.remediation

    def test_esm_self_managed_kafka_blocked(self):
        """Lambda ESM with self-managed Kafka blocked by feature gap."""
        resources = [
            _resource(
                "AWS::Lambda::EventSourceMapping",
                service="lambda",
                configuration={"SelfManagedEventSource": {"Endpoints": {"KAFKA_BOOTSTRAP_SERVERS": ["b:9092"]}}},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("Lambda", "ESM — Self-Managed Kafka")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_esm_documentdb_blocked(self):
        """Lambda ESM with DocumentDB blocked by feature gap."""
        resources = [
            _resource(
                "AWS::Lambda::EventSourceMapping",
                service="lambda",
                configuration={"DocumentDBEventSourceConfig": {"DatabaseName": "mydb"}},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("Lambda", "ESM — DocumentDB")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_esm_amazon_mq_blocked(self):
        """Lambda ESM with Amazon MQ blocked by feature gap."""
        resources = [
            _resource(
                "AWS::Lambda::EventSourceMapping",
                service="lambda",
                configuration={"EventSourceArn": "arn:aws:mq:us-east-1:123:broker:my-broker"},
            )
        ]
        gaps = _gaps(feature_level=[_feature_gap("Lambda", "ESM — Amazon MQ")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_matching_gaps_populated(self):
        """Blocked resources include matching_gaps details."""
        resources = [_resource("AWS::Neptune::DBCluster", service="neptune")]
        gaps = _gaps(service_level=[_service_gap("Neptune")])
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert len(cr.matching_gaps) == 1
        assert cr.matching_gaps[0]["service"] == "Neptune"

    def test_empty_resources(self):
        """No resources → empty result."""
        result = classify_resources([], _gaps())
        assert len(result.classified_resources) == 0
        assert len(result.unmapped_resources) == 0

    def test_empty_gaps(self):
        """No gaps → all resources safe."""
        resources = [
            _resource("AWS::EC2::Instance", service="ec2", instance_type="m5.xlarge"),
            _resource("AWS::Lambda::Function", service="lambda"),
        ]
        result = classify_resources(resources, _gaps())
        assert all(cr.status == "safe" for cr in result.classified_resources)


# ===================================================================
# Tests for false-positive prevention (Task 6c)
# Layer 0 "feature-as-product" names must NOT block parent service resources
# ===================================================================


class TestFeatureAsProductNotBlocking:
    """Verify that Layer 0 granular product names (which are really features
    within a service) do NOT cause false-positive service-level blocks."""

    def test_lambda_code_scanning_does_not_block_lambda(self):
        """'Lambda Code Scanning' is a feature, not the Lambda service itself."""
        resources = [
            _resource("AWS::Lambda::Function", service="lambda"),
        ]
        gaps = _gaps(service_level=[_service_gap("Lambda Code Scanning")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_cloudwatch_logs_data_protection_does_not_block_log_groups(self):
        """'Amazon CloudWatch Logs Data Protection' should not block log groups."""
        resources = [
            _resource("AWS::Logs::LogGroup", service="logs"),
        ]
        gaps = _gaps(service_level=[_service_gap("Amazon CloudWatch Logs Data Protection")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_dynamodb_accelerator_does_not_block_dynamodb_tables(self):
        """'Amazon DynamoDB Accelerator' (DAX) should not block DynamoDB tables."""
        resources = [
            _resource("AWS::DynamoDB::Table", service="dynamodb"),
        ]
        gaps = _gaps(service_level=[_service_gap("Amazon DynamoDB Accelerator")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_elasticache_data_tiering_does_not_block_elasticache(self):
        """'Amazon ElastiCache Data tiering' should not block ElastiCache clusters."""
        resources = [
            _resource("AWS::ElastiCache::CacheCluster", service="elasticache"),
        ]
        gaps = _gaps(service_level=[_service_gap("Amazon ElastiCache Data tiering")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_neptune_auto_scaling_does_not_block_neptune(self):
        """'Amazon Neptune clusters Auto Scaling' should not block Neptune clusters."""
        resources = [
            _resource("AWS::Neptune::DBCluster", service="neptune"),
        ]
        gaps = _gaps(service_level=[_service_gap("Amazon Neptune clusters Auto Scaling")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "safe"

    def test_core_neptune_gap_still_blocks(self):
        """Core service gap 'Amazon Neptune' SHOULD still block Neptune resources."""
        resources = [
            _resource("AWS::Neptune::DBCluster", service="neptune"),
        ]
        gaps = _gaps(service_level=[_service_gap("Amazon Neptune")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"
        assert "Amazon Neptune" in result.classified_resources[0].reason

    def test_core_neptune_short_name_still_blocks(self):
        """Core service gap 'Neptune' SHOULD still block Neptune resources."""
        resources = [
            _resource("AWS::Neptune::DBCluster", service="neptune"),
        ]
        gaps = _gaps(service_level=[_service_gap("Neptune")])
        result = classify_resources(resources, gaps)
        assert result.classified_resources[0].status == "blocked"

    def test_mixed_core_and_feature_gaps(self):
        """When both a core gap and feature-as-product gaps exist,
        only the core gap blocks resources."""
        resources = [
            _resource("AWS::Lambda::Function", resource_id="fn-1", service="lambda"),
            _resource("AWS::Neptune::DBCluster", resource_id="nep-1", service="neptune"),
            _resource("AWS::DynamoDB::Table", resource_id="ddb-1", service="dynamodb"),
        ]
        gaps = _gaps(service_level=[
            _service_gap("Neptune"),                          # core → blocks
            _service_gap("Lambda Code Scanning"),             # feature-as-product → no block
            _service_gap("Amazon DynamoDB Accelerator"),      # feature-as-product → no block
        ])
        result = classify_resources(resources, gaps)
        statuses = {cr.resource.resource_id: cr.status for cr in result.classified_resources}
        assert statuses["nep-1"] == "blocked"
        assert statuses["fn-1"] == "safe"
        assert statuses["ddb-1"] == "safe"

    def test_feature_as_product_with_real_feature_gap(self):
        """A Lambda function using SnapStart is blocked by a feature-level gap,
        not by a 'Lambda Code Scanning' service-level gap."""
        resources = [
            _resource(
                "AWS::Lambda::Function",
                resource_id="fn-snapstart",
                service="lambda",
                configuration={"Configuration": {"SnapStart": {"ApplyOn": "PublishedVersions"}}},
            ),
            _resource(
                "AWS::Lambda::Function",
                resource_id="fn-plain",
                service="lambda",
            ),
        ]
        gaps = _gaps(
            service_level=[_service_gap("Lambda Code Scanning")],
            feature_level=[_feature_gap("Lambda", "SnapStart")],
        )
        result = classify_resources(resources, gaps)
        statuses = {cr.resource.resource_id: cr.status for cr in result.classified_resources}
        # SnapStart function blocked by feature gap, not service gap
        assert statuses["fn-snapstart"] == "blocked"
        assert "SnapStart" in next(
            cr.reason for cr in result.classified_resources
            if cr.resource.resource_id == "fn-snapstart"
        )
        # Plain function is safe — "Lambda Code Scanning" doesn't block it
        assert statuses["fn-plain"] == "safe"
