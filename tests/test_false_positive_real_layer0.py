"""Tests using real Layer 0 product names from AWS Knowledge MCP Server.

These product names were retrieved from a real ap-southeast-1 → ap-southeast-7
parity analysis.  Before the fix in task 6c, every one of these would have
incorrectly blocked ALL resources of the parent service via prefix matching.
"""

from __future__ import annotations

import pytest

from src.models.inventory import DiscoveredResource, ResourceAttributes
from src.models.parity import ParityGaps, ServiceGap
from src.tools.impact_assessor.classifier import classify_resources


def _resource(resource_type: str, resource_id: str = "r", service: str = "test"):
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region="ap-southeast-1",
        attributes=ResourceAttributes(configuration={}),
    )


def _gaps(*service_names: str) -> ParityGaps:
    return ParityGaps(
        service_level=[ServiceGap(service=s) for s in service_names],
        sub_service_level=[],
        feature_level=[],
        sku_level=[],
    )


# Real Layer 0 product names that are features-as-products, NOT core services.
# Each tuple: (product_name, cfn_resource_type, service_key)
FEATURE_AS_PRODUCT_CASES = [
    ("Lambda Code Scanning", "AWS::Lambda::Function", "lambda"),
    ("Code Signing for Lambda", "AWS::Lambda::Function", "lambda"),
    ("Lambda Function Targets", "AWS::Lambda::Function", "lambda"),
    ("Function URLs", "AWS::Lambda::Function", "lambda"),
    ("Amazon CloudWatch Logs Data Protection", "AWS::Logs::LogGroup", "logs"),
    ("Amazon CloudWatch Logs Field Indexing", "AWS::Logs::LogGroup", "logs"),
    ("Amazon CloudWatch Cross-Account and Cross-Region Log Centralization", "AWS::Logs::LogGroup", "logs"),
    ("Amazon DynamoDB Accelerator", "AWS::DynamoDB::Table", "dynamodb"),
    ("Amazon ElastiCache Data tiering", "AWS::ElastiCache::CacheCluster", "elasticache"),
    ("Amazon Neptune clusters Auto Scaling", "AWS::Neptune::DBCluster", "neptune"),
    ("Amazon Neptune Analytics", "AWS::Neptune::DBCluster", "neptune"),
    ("Amazon RDS Custom for Oracle", "AWS::RDS::DBInstance", "rds"),
    ("Amazon RDS Custom for SQL Server", "AWS::RDS::DBInstance", "rds"),
    ("Amazon RDS for Db2", "AWS::RDS::DBInstance", "rds"),
    ("Amazon RDS MAZ (Multi-AZ)", "AWS::RDS::DBInstance", "rds"),
    ("Amazon RDS SQL Server Developer Edition", "AWS::RDS::DBInstance", "rds"),
    ("Amazon SageMaker Canvas", "AWS::SageMaker::Endpoint", "sagemaker"),
    ("Amazon SageMaker Clarify", "AWS::SageMaker::Endpoint", "sagemaker"),
    ("Amazon SageMaker Ground Truth", "AWS::SageMaker::Endpoint", "sagemaker"),
    ("Amazon SageMaker HyperPod", "AWS::SageMaker::Endpoint", "sagemaker"),
    ("Amazon SageMaker Notebooks", "AWS::SageMaker::Endpoint", "sagemaker"),
    ("S3 Express One Zone", "AWS::S3::Bucket", "s3"),
    ("S3 Metadata", "AWS::S3::Bucket", "s3"),
    ("S3 Multi-Region Access Points", "AWS::S3::Bucket", "s3"),
    ("Amazon S3 on Outposts", "AWS::S3::Bucket", "s3"),
    ("EFS OneZone Storage Class", "AWS::EFS::FileSystem", "efs"),
    ("EFS OneZone Infrequent Access Storage Class", "AWS::EFS::FileSystem", "efs"),
    ("Amazon  CloudWatch GenAI Observability", "AWS::CloudWatch::Alarm", "cloudwatch"),
    ("AWS Glue Schema registry", "AWS::Glue::Database", "glue"),
    ("Amazon Redshift Serverless Destination", "AWS::Redshift::Cluster", "redshift"),
    ("Amazon Kinesis Video Streams", "AWS::Kinesis::Stream", "kinesis"),
]


@pytest.mark.parametrize(
    "product_name,cfn_type,service_key",
    FEATURE_AS_PRODUCT_CASES,
    ids=[c[0] for c in FEATURE_AS_PRODUCT_CASES],
)
def test_feature_as_product_does_not_block(product_name, cfn_type, service_key):
    """Real Layer 0 feature-as-product name must NOT block parent service resources."""
    resources = [_resource(cfn_type, service=service_key)]
    gaps = _gaps(product_name)
    result = classify_resources(resources, gaps)
    assert result.classified_resources[0].status == "safe", (
        f"'{product_name}' incorrectly blocked {cfn_type} — "
        f"this is a feature-as-product, not a core service gap"
    )


# Core service gaps that SHOULD still block resources
CORE_SERVICE_CASES = [
    ("Amazon Neptune", "AWS::Neptune::DBCluster", "neptune"),
    ("Neptune", "AWS::Neptune::DBCluster", "neptune"),
    ("Amazon Comprehend", "AWS::Comprehend::Flywheel", "comprehend"),
    ("Amazon Connect", "AWS::Connect::Instance", "connect"),
    ("Amazon Rekognition", "AWS::Rekognition::Project", "rekognition"),
    ("Amazon Lex", "AWS::Lex::Bot", "lex"),
    ("Amazon Kendra", "AWS::Kendra::Index", "kendra"),
    ("AWS IoT Core", "AWS::IoT::Thing", "iot"),
]


@pytest.mark.parametrize(
    "service_name,cfn_type,service_key",
    CORE_SERVICE_CASES,
    ids=[c[0] for c in CORE_SERVICE_CASES],
)
def test_core_service_still_blocks(service_name, cfn_type, service_key):
    """Core service gaps must still block resources."""
    resources = [_resource(cfn_type, service=service_key)]
    gaps = _gaps(service_name)
    result = classify_resources(resources, gaps)
    assert result.classified_resources[0].status == "blocked", (
        f"'{service_name}' should block {cfn_type} — this is a core service gap"
    )
