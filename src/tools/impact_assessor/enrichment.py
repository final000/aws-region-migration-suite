"""Resource detail enrichment via service-specific describe APIs.

After discovery (Tier 1/2/3), resources have basic info (ARN, type, tags)
but lack detailed attributes needed for feature-level and SKU-level gap
matching.  This module calls service-specific describe APIs to populate
:class:`ResourceAttributes` — but only for resources whose service has
feature-level or SKU-level parity gaps (selective enrichment).

Resources whose service has no gaps are returned unchanged, avoiding
unnecessary API calls.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.inventory import DiscoveredResource, ResourceAttributes
from src.models.parity import ParityGaps

logger = logging.getLogger(__name__)

# Type alias for an enrichment function.
# Signature: (resource, region) -> ResourceAttributes
EnrichmentFunc = Callable[[DiscoveredResource, str], ResourceAttributes]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _services_with_gaps(parity_gaps: ParityGaps) -> set[str]:
    """Return the set of service names that have feature-level or SKU-level gaps.

    Includes both the gap service names (e.g. ``"api gateway"``) and the
    CFN-derived service names (e.g. ``"apigatewayv2"``) so that resources
    discovered via Resource Explorer (which use CFN-derived service names)
    are correctly matched for enrichment.
    """
    from src.tools.impact_assessor.classifier import RESOURCE_TYPE_TO_SERVICE

    services: set[str] = set()
    for gap in parity_gaps.feature_level:
        services.add(gap.service.lower())
    for gap in parity_gaps.sku_level:
        services.add(gap.service.lower())

    # Build reverse mapping: gap service name → CFN prefix service names
    # e.g. "api gateway" → also add "apigateway", "apigatewayv2"
    gap_names = set(services)  # copy before mutation
    for cfn_prefix, gap_service_names in RESOURCE_TYPE_TO_SERVICE.items():
        # Extract the service part from CFN prefix: "AWS::ApiGatewayV2" → "apigatewayv2"
        cfn_service = cfn_prefix.split("::")[-1].lower() if "::" in cfn_prefix else cfn_prefix.lower()
        for name in gap_service_names:
            if name.lower() in gap_names:
                services.add(cfn_service)
                break

    return services


def _resource_id_tail(resource: DiscoveredResource) -> str:
    """Extract the trailing identifier from an ARN or resource ID.

    ``arn:aws:ec2:us-east-1:123:instance/i-abc`` → ``i-abc``
    ``i-abc`` → ``i-abc``
    """
    rid = resource.resource_id
    if "/" in rid:
        return rid.rsplit("/", 1)[-1]
    if ":" in rid:
        return rid.rsplit(":", 1)[-1]
    return rid


# ---------------------------------------------------------------------------
# Service-specific enrichment functions
# ---------------------------------------------------------------------------

def _enrich_ec2_instance(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich EC2 instance with instance_type from DescribeInstances."""
    instance_id = _resource_id_tail(resource)
    client = boto3.client("ec2", region_name=region)
    resp = client.describe_instances(InstanceIds=[instance_id])
    for reservation in resp.get("Reservations", []):
        for inst in reservation.get("Instances", []):
            return ResourceAttributes(
                instance_type=inst.get("InstanceType"),
                configuration={
                    "Platform": inst.get("Platform"),
                    "Architecture": inst.get("Architecture"),
                    "Placement": inst.get("Placement", {}).get("Tenancy"),
                },
            )
    return resource.attributes


def _enrich_lambda_function(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich Lambda function with SnapStart config, runtime, etc."""
    fn_name = _resource_id_tail(resource)
    client = boto3.client("lambda", region_name=region)
    resp = client.get_function(FunctionName=fn_name)
    config = resp.get("Configuration", {})
    snap_start = config.get("SnapStart", {})
    return ResourceAttributes(
        configuration={
            "Runtime": config.get("Runtime"),
            "Handler": config.get("Handler"),
            "SnapStart": snap_start,
            "Architectures": config.get("Architectures", []),
            "PackageType": config.get("PackageType"),
        },
    )


def _enrich_lambda_esm(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich Lambda ESM with source fields for classification."""
    esm_uuid = _resource_id_tail(resource)
    client = boto3.client("lambda", region_name=region)
    resp = client.get_event_source_mapping(UUID=esm_uuid)
    return ResourceAttributes(
        configuration={
            "EventSourceArn": resp.get("EventSourceArn"),
            "FunctionArn": resp.get("FunctionArn"),
            "SelfManagedEventSource": resp.get("SelfManagedEventSource"),
            "DocumentDBEventSourceConfig": resp.get("DocumentDBEventSourceConfig"),
            "Queues": resp.get("Queues"),
            "SelfManagedKafkaEventSourceConfig": resp.get("SelfManagedKafkaEventSourceConfig"),
            "AmazonManagedKafkaEventSourceConfig": resp.get("AmazonManagedKafkaEventSourceConfig"),
        },
    )


def _enrich_ecs_service(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich ECS service with LaunchType and ServiceConnect config."""
    # ECS service ARN: arn:aws:ecs:region:account:service/cluster/service-name
    client = boto3.client("ecs", region_name=region)
    arn = resource.resource_id

    # Extract cluster from ARN: .../service/cluster-name/service-name
    parts = arn.split("/")
    cluster = parts[1] if len(parts) >= 3 else "default"

    resp = client.describe_services(cluster=cluster, services=[arn])
    for svc in resp.get("services", []):
        return ResourceAttributes(
            configuration={
                "LaunchType": svc.get("launchType"),
                "ServiceConnectConfiguration": svc.get("serviceConnectConfiguration"),
                "DeploymentConfiguration": svc.get("deploymentConfiguration"),
                "CapacityProviderStrategy": svc.get("capacityProviderStrategy"),
            },
        )
    return resource.attributes


def _enrich_rds_instance(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich RDS instance with instance class, engine, engine version."""
    db_id = _resource_id_tail(resource)
    client = boto3.client("rds", region_name=region)
    resp = client.describe_db_instances(DBInstanceIdentifier=db_id)
    for db in resp.get("DBInstances", []):
        return ResourceAttributes(
            instance_type=db.get("DBInstanceClass"),
            engine_version=db.get("EngineVersion"),
            configuration={
                "Engine": db.get("Engine"),
                "MultiAZ": db.get("MultiAZ"),
                "StorageType": db.get("StorageType"),
            },
        )
    return resource.attributes


def _enrich_rds_cluster(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich RDS cluster with ServerlessV2 config, engine, engine version."""
    cluster_id = _resource_id_tail(resource)
    client = boto3.client("rds", region_name=region)
    resp = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    for cl in resp.get("DBClusters", []):
        return ResourceAttributes(
            engine_version=cl.get("EngineVersion"),
            configuration={
                "Engine": cl.get("Engine"),
                "ServerlessV2ScalingConfiguration": cl.get("ServerlessV2ScalingConfiguration"),
                "EngineMode": cl.get("EngineMode"),
            },
        )
    return resource.attributes


def _enrich_apigatewayv2(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich API Gateway v2 with ProtocolType (HTTP vs WEBSOCKET).

    Handles both parent API resources and sub-resources (integrations,
    routes, stages) by extracting the API ID from the ARN.
    """
    # Extract API ID from ARN patterns like:
    #   arn:aws:apigateway:region::/apis/APIID
    #   arn:aws:apigateway:region::/apis/APIID/integrations/INTID
    #   arn:aws:apigateway:region::/apis/APIID/routes/ROUTEID
    rid = resource.resource_id
    api_id = None
    if "/apis/" in rid:
        parts = rid.split("/apis/", 1)[1].split("/")
        api_id = parts[0] if parts else None

    if not api_id:
        api_id = _resource_id_tail(resource)

    client = boto3.client("apigatewayv2", region_name=region)
    resp = client.get_api(ApiId=api_id)
    return ResourceAttributes(
        configuration={
            "ProtocolType": resp.get("ProtocolType"),
            "ApiEndpoint": resp.get("ApiEndpoint"),
        },
    )


def _enrich_sagemaker_endpoint(resource: DiscoveredResource, region: str) -> ResourceAttributes:
    """Enrich SageMaker endpoint → EndpointConfig → instance type."""
    endpoint_name = _resource_id_tail(resource)
    client = boto3.client("sagemaker", region_name=region)
    ep_resp = client.describe_endpoint(EndpointName=endpoint_name)
    config_name = ep_resp.get("EndpointConfigName")
    if not config_name:
        return resource.attributes

    cfg_resp = client.describe_endpoint_config(EndpointConfigName=config_name)
    variants = cfg_resp.get("ProductionVariants", [])
    instance_type = variants[0].get("InstanceType") if variants else None
    return ResourceAttributes(
        instance_type=instance_type,
        configuration={
            "EndpointConfigName": config_name,
            "ProductionVariants": [
                {
                    "VariantName": v.get("VariantName"),
                    "InstanceType": v.get("InstanceType"),
                    "InitialInstanceCount": v.get("InitialInstanceCount"),
                }
                for v in variants
            ],
        },
    )


# ---------------------------------------------------------------------------
# Enrichment registry — maps CFN resource type → enrichment function
# ---------------------------------------------------------------------------

ENRICHMENT_REGISTRY: dict[str, EnrichmentFunc] = {
    "AWS::EC2::Instance": _enrich_ec2_instance,
    "AWS::Lambda::Function": _enrich_lambda_function,
    "AWS::Lambda::EventSourceMapping": _enrich_lambda_esm,
    "AWS::ECS::Service": _enrich_ecs_service,
    "AWS::RDS::DBInstance": _enrich_rds_instance,
    "AWS::RDS::DBCluster": _enrich_rds_cluster,
    "AWS::ApiGatewayV2::Api": _enrich_apigatewayv2,
    "AWS::SageMaker::Endpoint": _enrich_sagemaker_endpoint,
}


# ---------------------------------------------------------------------------
# Synchronous enrichment (runs in thread executor)
# ---------------------------------------------------------------------------

def _enrich_single(
    resource: DiscoveredResource,
    region: str,
) -> DiscoveredResource:
    """Enrich a single resource using the appropriate describe API.

    If no enrichment function is registered for the resource type, or if
    the API call fails, the resource is returned unchanged.
    """
    enrich_fn = ENRICHMENT_REGISTRY.get(resource.resource_type)
    if enrich_fn is None:
        return resource

    try:
        new_attrs = enrich_fn(resource, region)
        return resource.model_copy(update={"attributes": new_attrs})
    except (ClientError, BotoCoreError) as exc:
        logger.warning(
            "Enrichment failed for %s (%s): %s — returning unenriched",
            resource.resource_id,
            resource.resource_type,
            exc,
        )
        return resource
    except Exception as exc:
        logger.warning(
            "Unexpected error enriching %s (%s): %s — returning unenriched",
            resource.resource_id,
            resource.resource_type,
            exc,
        )
        return resource


def _enrich_batch_sync(
    resources: list[DiscoveredResource],
    gap_services: set[str],
    region: str,
) -> list[DiscoveredResource]:
    """Enrich resources whose service has feature/SKU gaps.

    Resources whose service has no gaps are returned unchanged.
    """
    result: list[DiscoveredResource] = []
    for resource in resources:
        if resource.service.lower() in gap_services:
            result.append(_enrich_single(resource, region))
        else:
            result.append(resource)
    return result


# ---------------------------------------------------------------------------
# Public async API
# ---------------------------------------------------------------------------

async def enrich_resources(
    resources: list[DiscoveredResource],
    parity_gaps: ParityGaps,
    source_region: str,
) -> list[DiscoveredResource]:
    """Enrich resources with detailed attributes from describe APIs.

    Only enriches resources whose service has feature-level or SKU-level
    gaps.  Resources whose service has no gaps are returned unchanged.

    Parameters
    ----------
    resources:
        Discovered resources to enrich.
    parity_gaps:
        Parity gaps from the parity analyzer — used to determine which
        services need enrichment.
    source_region:
        AWS region code where resources reside.

    Returns
    -------
    list[DiscoveredResource]
        The same list with ``attributes`` populated for enriched
        resources.  Resources that could not be enriched (API error) or
        that don't need enrichment are returned as-is.
    """
    gap_services = _services_with_gaps(parity_gaps)

    if not gap_services:
        logger.info("No feature/SKU gaps — skipping enrichment for all %d resources", len(resources))
        return resources

    # Count how many resources will actually be enriched
    to_enrich = sum(1 for r in resources if r.service.lower() in gap_services)
    logger.info(
        "Enriching %d of %d resources (services with gaps: %s)",
        to_enrich,
        len(resources),
        sorted(gap_services),
    )

    loop = asyncio.get_running_loop()
    enriched = await loop.run_in_executor(
        None,
        partial(_enrich_batch_sync, resources, gap_services, source_region),
    )

    return enriched
