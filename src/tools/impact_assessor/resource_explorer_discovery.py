"""Tier 2 — Resource Explorer-based resource discovery.

Uses the ``resource-explorer-2:ListResources`` API to discover resources in
the source region.  Resource Explorer covers 200+ resource types with a
single API call and supports native tag-based filtering via ``Filters``.

Unlike the ``Search`` API which has a hard cap of 1,000 results,
``ListResources`` supports unlimited pagination via ``NextToken``.

Resource Explorer returns resource types in ``service:resource-type``
format (e.g. ``ec2:instance``).  This module normalises them to
CloudFormation format (``AWS::EC2::Instance``) for consistent gap
matching downstream.

Selective enrichment (calling service-specific describe APIs for
resources whose service has feature/SKU gaps) is *not* performed here —
that is handled by the enrichment module (task 5.3).  This module
discovers resources and returns them with the basic attributes available
from Resource Explorer (ARN, type, region, tags).
"""

from __future__ import annotations

import asyncio
import logging
import re
from functools import partial
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.inventory import DiscoveredResource, ResourceAttributes

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Resource Explorer → CloudFormation type mapping
# ---------------------------------------------------------------------------

RESOURCE_EXPLORER_TO_CFN: dict[str, str] = {
    "ec2:instance": "AWS::EC2::Instance",
    "ec2:volume": "AWS::EC2::Volume",
    "ec2:security-group": "AWS::EC2::SecurityGroup",
    "ec2:vpc": "AWS::EC2::VPC",
    "ec2:subnet": "AWS::EC2::Subnet",
    "ec2:elastic-ip": "AWS::EC2::EIP",
    "ec2:nat-gateway": "AWS::EC2::NatGateway",
    "ec2:route-table": "AWS::EC2::RouteTable",
    "ec2:transit-gateway": "AWS::EC2::TransitGateway",
    "ec2:vpc-endpoint": "AWS::EC2::VPCEndpoint",
    "ec2:vpc-peering-connection": "AWS::EC2::VPCPeeringConnection",
    "ec2:snapshot": "AWS::EC2::Snapshot",
    "lambda:function": "AWS::Lambda::Function",
    "lambda:event-source-mapping": "AWS::Lambda::EventSourceMapping",
    "rds:db": "AWS::RDS::DBInstance",
    "rds:cluster": "AWS::RDS::DBCluster",
    "s3:bucket": "AWS::S3::Bucket",
    "ecs:cluster": "AWS::ECS::Cluster",
    "ecs:service": "AWS::ECS::Service",
    "ecs:task-definition": "AWS::ECS::TaskDefinition",
    "eks:cluster": "AWS::EKS::Cluster",
    "dynamodb:table": "AWS::DynamoDB::Table",
    "elasticache:cluster": "AWS::ElastiCache::CacheCluster",
    "elasticache:replicationgroup": "AWS::ElastiCache::ReplicationGroup",
    "sqs:queue": "AWS::SQS::Queue",
    "sns:topic": "AWS::SNS::Topic",
    "kms:key": "AWS::KMS::Key",
    "apigateway:restapi": "AWS::ApiGateway::RestApi",
    "apigatewayv2:api": "AWS::ApiGatewayV2::Api",
    "sagemaker:endpoint": "AWS::SageMaker::Endpoint",
    "sagemaker:notebook-instance": "AWS::SageMaker::NotebookInstance",
    "kinesis:stream": "AWS::Kinesis::Stream",
    "secretsmanager:secret": "AWS::SecretsManager::Secret",
    "cloudwatch:alarm": "AWS::CloudWatch::Alarm",
    "logs:log-group": "AWS::Logs::LogGroup",
    "events:rule": "AWS::Events::Rule",
    "states:statemachine": "AWS::StepFunctions::StateMachine",
    "elasticloadbalancingv2:loadbalancer": "AWS::ElasticLoadBalancingV2::LoadBalancer",
    "elasticloadbalancing:loadbalancer": "AWS::ElasticLoadBalancing::LoadBalancer",
    "redshift:cluster": "AWS::Redshift::Cluster",
    "neptune:db": "AWS::Neptune::DBCluster",
    "docdb:cluster": "AWS::DocDB::DBCluster",
    "efs:file-system": "AWS::EFS::FileSystem",
    "acm:certificate": "AWS::ACM::Certificate",
    "glue:database": "AWS::Glue::Database",
    "athena:workgroup": "AWS::Athena::WorkGroup",
    "cloudfront:distribution": "AWS::CloudFront::Distribution",
    "route53:hostedzone": "AWS::Route53::HostedZone",
    "autoscaling:autoScalingGroup": "AWS::AutoScaling::AutoScalingGroup",
    "elasticbeanstalk:environment": "AWS::ElasticBeanstalk::Environment",
}

# Special-case service name overrides for the programmatic converter.
# Resource Explorer service names that don't map cleanly to CFN namespaces.
_SERVICE_NAME_OVERRIDES: dict[str, str] = {
    "apigateway": "ApiGateway",
    "apigatewayv2": "ApiGatewayV2",
    "elasticloadbalancingv2": "ElasticLoadBalancingV2",
    "elasticloadbalancing": "ElasticLoadBalancing",
    "elasticbeanstalk": "ElasticBeanstalk",
    "elasticache": "ElastiCache",
    "secretsmanager": "SecretsManager",
    "stepfunctions": "StepFunctions",
    "states": "StepFunctions",
    "cloudwatch": "CloudWatch",
    "cloudfront": "CloudFront",
    "route53": "Route53",
    "autoscaling": "AutoScaling",
    "docdb": "DocDB",
    "dynamodb": "DynamoDB",
    "logs": "Logs",
    "events": "Events",
}


def normalize_resource_type(re_type: str) -> str:
    """Convert a Resource Explorer type to CloudFormation format.

    Uses the explicit lookup table first, then falls back to a
    programmatic conversion for types not in the table.

    Also normalises API Gateway v2 sub-resource types (e.g.
    ``apigateway:apis/integrations``) to their parent type
    ``AWS::ApiGatewayV2::Api`` so that enrichment and feature
    detection work correctly.

    Parameters
    ----------
    re_type:
        Resource Explorer resource type, e.g. ``"ec2:instance"``.

    Returns
    -------
    str
        CloudFormation resource type, e.g. ``"AWS::EC2::Instance"``.
    """
    lower = re_type.lower()
    if lower in RESOURCE_EXPLORER_TO_CFN:
        return RESOURCE_EXPLORER_TO_CFN[lower]

    # API Gateway v2 sub-resources: apis/routes, apis/integrations, etc.
    # These should be treated as the parent ApiGatewayV2::Api resource.
    if lower.startswith("apigateway:apis") or lower.startswith("apigatewayv2:api"):
        return "AWS::ApiGatewayV2::Api"

    # API Gateway REST sub-resources: restapis/stages, restapis/resources, etc.
    if lower.startswith("apigateway:restapis"):
        return "AWS::ApiGateway::RestApi"

    return _programmatic_convert(re_type)


def _programmatic_convert(re_type: str) -> str:
    """Programmatic fallback: ``service:resource-type`` → ``AWS::Service::ResourceType``."""
    parts = re_type.split(":", 1)
    if len(parts) != 2:
        return re_type  # can't convert — return as-is

    service_raw, resource_raw = parts

    # Service name: check overrides, otherwise title-case
    service = _SERVICE_NAME_OVERRIDES.get(
        service_raw.lower(),
        service_raw.upper() if len(service_raw) <= 3 else service_raw.capitalize(),
    )

    # Resource name: convert hyphen-separated to PascalCase
    resource = _to_pascal_case(resource_raw)

    return f"AWS::{service}::{resource}"


def _to_pascal_case(s: str) -> str:
    """Convert a hyphen-separated lowercase string to PascalCase."""
    return "".join(part.capitalize() for part in s.split("-"))


def _extract_service_from_cfn_type(cfn_type: str) -> str:
    """Extract the service name from a CloudFormation resource type.

    ``"AWS::EC2::Instance"`` → ``"EC2"``
    """
    parts = cfn_type.split("::")
    return parts[1] if len(parts) >= 2 else cfn_type


def _extract_tags_from_properties(properties: list[dict[str, Any]]) -> dict[str, str]:
    """Extract tags from Resource Explorer resource properties.

    Resource Explorer returns tags as properties with ``Key`` / ``Value``
    entries, or as a ``Data`` list of ``{"Key": ..., "Value": ...}`` dicts.
    """
    tags: dict[str, str] = {}
    for prop in properties:
        if prop.get("Name") == "tags" and isinstance(prop.get("Data"), list):
            for tag_item in prop["Data"]:
                if isinstance(tag_item, dict):
                    key = tag_item.get("Key", "")
                    value = tag_item.get("Value", "")
                    if key:
                        tags[key] = value
    return tags


# ---------------------------------------------------------------------------
# Query builder
# ---------------------------------------------------------------------------

def build_search_query(
    *,
    source_region: str | None = None,
    tag_filters: dict[str, str] | None = None,
    service_filters: list[str] | None = None,
) -> dict[str, str] | None:
    """Build a Resource Explorer ``Filters`` object for ``ListResources``.

    The ``ListResources`` API accepts a single ``Filters`` object with a
    ``FilterString`` key containing a space-separated filter expression.

    Parameters
    ----------
    source_region:
        AWS region code to scope the search to.
    tag_filters:
        Tag key-value pairs to filter by.
    service_filters:
        Service names to restrict to (e.g. ``["ec2", "lambda"]``).

    Returns
    -------
    dict[str, str] | None
        A ``{"FilterString": "..."}`` dict for the ``Filters`` parameter,
        or ``None`` when no filters are specified.
    """
    parts: list[str] = []

    if source_region:
        parts.append(f"region:{source_region}")

    if tag_filters:
        for key, value in tag_filters.items():
            parts.append(f"tag.key:{key}")
            parts.append(f"tag.value:{value}")

    if service_filters:
        for svc in service_filters:
            parts.append(f"service:{svc.lower()}")

    if not parts:
        return None

    return {"FilterString": " ".join(parts)}


# ---------------------------------------------------------------------------
# Synchronous search (runs in thread executor)
# ---------------------------------------------------------------------------

def _search_resources_sync(
    region: str,
    filters: dict[str, str] | None,
    exclude_resource_types: list[str] | None = None,
) -> list[DiscoveredResource]:
    """Paginate ``resource-explorer-2:ListResources`` and return discovered resources.

    This is a synchronous function intended to be called via
    ``loop.run_in_executor``.
    """
    client = boto3.client("resource-explorer-2", region_name=region)
    resources: list[DiscoveredResource] = []
    next_token: str | None = None

    exclude_set: set[str] = set()
    if exclude_resource_types:
        exclude_set = {t.lower() for t in exclude_resource_types}

    try:
        while True:
            kwargs: dict[str, Any] = {}
            if filters:
                kwargs["Filters"] = filters
            if next_token:
                kwargs["NextToken"] = next_token

            response = client.list_resources(**kwargs)

            for item in response.get("Resources", []):
                re_type = item.get("ResourceType", "")
                cfn_type = normalize_resource_type(re_type)

                # Apply exclude filter (check both RE and CFN formats)
                if re_type.lower() in exclude_set or cfn_type.lower() in exclude_set:
                    continue

                arn = item.get("Arn", "")
                service = _extract_service_from_cfn_type(cfn_type)
                item_region = item.get("Region", region)

                # Extract tags from properties
                properties = item.get("Properties", [])
                tags = _extract_tags_from_properties(properties)

                resources.append(
                    DiscoveredResource(
                        resource_id=arn,
                        resource_type=cfn_type,
                        service=service,
                        region=item_region,
                        tags=tags,
                        attributes=ResourceAttributes(),
                    )
                )

            next_token = response.get("NextToken")
            if not next_token:
                break

    except (ClientError, BotoCoreError) as exc:
        logger.error(
            "Resource Explorer list_resources failed in %s: %s",
            region,
            exc,
        )

    return resources


# ---------------------------------------------------------------------------
# Public async API
# ---------------------------------------------------------------------------

async def discover_resources_via_explorer(
    source_region: str,
    *,
    tag_filters: dict[str, str] | None = None,
    service_filters: list[str] | None = None,
    exclude_resource_types: list[str] | None = None,
) -> list[DiscoveredResource]:
    """Discover resources in *source_region* using Resource Explorer.

    Parameters
    ----------
    source_region:
        AWS region code to inventory.
    tag_filters:
        Optional tag key-value pairs to filter resources.
    service_filters:
        Optional list of service names to restrict discovery to.
    exclude_resource_types:
        Optional list of resource types (RE or CFN format) to exclude.

    Returns
    -------
    list[DiscoveredResource]
        Discovered resources with basic attributes (ARN, type, tags).
        Resource configuration details (instance type, engine version,
        etc.) are NOT populated — that is handled by the enrichment
        module.
    """
    filters = build_search_query(
        source_region=source_region,
        tag_filters=tag_filters,
        service_filters=service_filters,
    )

    logger.info(
        "Discovering resources via Resource Explorer in %s (filters=%r)",
        source_region,
        filters,
    )

    loop = asyncio.get_running_loop()
    resources = await loop.run_in_executor(
        None,
        partial(
            _search_resources_sync,
            source_region,
            filters,
            exclude_resource_types,
        ),
    )

    logger.info(
        "Resource Explorer discovered %d resources in %s",
        len(resources),
        source_region,
    )

    return resources
