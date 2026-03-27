"""Tier 3 — Direct API fallback resource discovery.

When neither AWS Config nor Resource Explorer is available, this module
discovers resources by calling service-specific list/describe APIs
directly.  It covers 56 resource types across 10 service categories.

Each resource type has a discovery function registered in
``RESOURCE_TYPE_REGISTRY``.  The main entry point
``discover_resources_via_fallback`` iterates through the registry,
calls each function, and returns a unified list of
:class:`DiscoveredResource` objects.

Tag-based filtering is supported via the Resource Groups Tagging API
(``tag:GetResources``).  When ``tag_filters`` are provided, only
resources whose ARNs appear in the tagging API results are returned.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.inventory import DiscoveredResource, ResourceAttributes

logger = logging.getLogger(__name__)

# Type alias for a discovery function.
# Signature: (region: str) -> list[DiscoveredResource]
DiscoveryFunc = Callable[[str], list[DiscoveredResource]]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_CFN_SERVICE_CATEGORY: dict[str, str] = {
    "AWS::EC2::Instance": "Compute",
    "AWS::AutoScaling::AutoScalingGroup": "Compute",
    "AWS::Lambda::Function": "Compute",
    "AWS::Lambda::EventSourceMapping": "Compute",
    "AWS::ECS::Cluster": "Compute",
    "AWS::ECS::Service": "Compute",
    "AWS::ECS::TaskDefinition": "Compute",
    "AWS::EKS::Cluster": "Compute",
    "AWS::ElasticBeanstalk::Environment": "Compute",
    "AWS::S3::Bucket": "Storage",
    "AWS::EC2::Volume": "Storage",
    "AWS::EC2::Snapshot": "Storage",
    "AWS::EFS::FileSystem": "Storage",
    "AWS::RDS::DBInstance": "Database",
    "AWS::RDS::DBCluster": "Database",
    "AWS::DynamoDB::Table": "Database",
    "AWS::ElastiCache::CacheCluster": "Database",
    "AWS::ElastiCache::ReplicationGroup": "Database",
    "AWS::Redshift::Cluster": "Database",
    "AWS::Neptune::DBCluster": "Database",
    "AWS::DocDB::DBCluster": "Database",
    "AWS::EC2::VPC": "Networking",
    "AWS::EC2::Subnet": "Networking",
    "AWS::EC2::SecurityGroup": "Networking",
    "AWS::ElasticLoadBalancingV2::LoadBalancer": "Networking",
    "AWS::ElasticLoadBalancing::LoadBalancer": "Networking",
    "AWS::EC2::NatGateway": "Networking",
    "AWS::EC2::VPCEndpoint": "Networking",
    "AWS::EC2::EIP": "Networking",
    "AWS::EC2::RouteTable": "Networking",
    "AWS::EC2::VPCPeeringConnection": "Networking",
    "AWS::EC2::TransitGateway": "Networking",
    "AWS::SQS::Queue": "Application Integration",
    "AWS::SNS::Topic": "Application Integration",
    "AWS::Events::Rule": "Application Integration",
    "AWS::StepFunctions::StateMachine": "Application Integration",
    "AWS::KMS::Key": "Security & Identity",
    "AWS::SecretsManager::Secret": "Security & Identity",
    "AWS::ACM::Certificate": "Security & Identity",
    "AWS::CloudWatch::Alarm": "Monitoring",
    "AWS::Logs::LogGroup": "Monitoring",
    "AWS::CloudFront::Distribution": "Content Delivery & DNS",
    "AWS::Route53::HostedZone": "Content Delivery & DNS",
    "AWS::ApiGateway::RestApi": "Content Delivery & DNS",
    "AWS::ApiGatewayV2::Api": "Content Delivery & DNS",
    "AWS::SageMaker::Endpoint": "Machine Learning",
    "AWS::SageMaker::NotebookInstance": "Machine Learning",
    "AWS::Kinesis::Stream": "Analytics",
    "AWS::Glue::Database": "Analytics",
    "AWS::Athena::WorkGroup": "Analytics",
}

# Map CFN resource type → service name used in service_filters.
_CFN_TO_SERVICE_FILTER: dict[str, str] = {
    "AWS::EC2::Instance": "ec2",
    "AWS::AutoScaling::AutoScalingGroup": "autoscaling",
    "AWS::Lambda::Function": "lambda",
    "AWS::Lambda::EventSourceMapping": "lambda",
    "AWS::ECS::Cluster": "ecs",
    "AWS::ECS::Service": "ecs",
    "AWS::ECS::TaskDefinition": "ecs",
    "AWS::EKS::Cluster": "eks",
    "AWS::ElasticBeanstalk::Environment": "elasticbeanstalk",
    "AWS::S3::Bucket": "s3",
    "AWS::EC2::Volume": "ec2",
    "AWS::EC2::Snapshot": "ec2",
    "AWS::EFS::FileSystem": "efs",
    "AWS::RDS::DBInstance": "rds",
    "AWS::RDS::DBCluster": "rds",
    "AWS::DynamoDB::Table": "dynamodb",
    "AWS::ElastiCache::CacheCluster": "elasticache",
    "AWS::ElastiCache::ReplicationGroup": "elasticache",
    "AWS::Redshift::Cluster": "redshift",
    "AWS::Neptune::DBCluster": "neptune",
    "AWS::DocDB::DBCluster": "docdb",
    "AWS::EC2::VPC": "ec2",
    "AWS::EC2::Subnet": "ec2",
    "AWS::EC2::SecurityGroup": "ec2",
    "AWS::ElasticLoadBalancingV2::LoadBalancer": "elbv2",
    "AWS::ElasticLoadBalancing::LoadBalancer": "elb",
    "AWS::EC2::NatGateway": "ec2",
    "AWS::EC2::VPCEndpoint": "ec2",
    "AWS::EC2::EIP": "ec2",
    "AWS::EC2::RouteTable": "ec2",
    "AWS::EC2::VPCPeeringConnection": "ec2",
    "AWS::EC2::TransitGateway": "ec2",
    "AWS::SQS::Queue": "sqs",
    "AWS::SNS::Topic": "sns",
    "AWS::Events::Rule": "events",
    "AWS::StepFunctions::StateMachine": "stepfunctions",
    "AWS::KMS::Key": "kms",
    "AWS::SecretsManager::Secret": "secretsmanager",
    "AWS::ACM::Certificate": "acm",
    "AWS::CloudWatch::Alarm": "cloudwatch",
    "AWS::Logs::LogGroup": "logs",
    "AWS::CloudFront::Distribution": "cloudfront",
    "AWS::Route53::HostedZone": "route53",
    "AWS::ApiGateway::RestApi": "apigateway",
    "AWS::ApiGatewayV2::Api": "apigatewayv2",
    "AWS::SageMaker::Endpoint": "sagemaker",
    "AWS::SageMaker::NotebookInstance": "sagemaker",
    "AWS::Kinesis::Stream": "kinesis",
    "AWS::Glue::Database": "glue",
    "AWS::Athena::WorkGroup": "athena",
}


def _extract_service(cfn_type: str) -> str:
    """``AWS::EC2::Instance`` → ``EC2``."""
    parts = cfn_type.split("::")
    return parts[1] if len(parts) >= 2 else cfn_type


def _make_resource(
    resource_id: str,
    cfn_type: str,
    region: str,
    tags: dict[str, str] | None = None,
    attributes: ResourceAttributes | None = None,
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=cfn_type,
        service=_extract_service(cfn_type),
        region=region,
        tags=tags or {},
        attributes=attributes or ResourceAttributes(),
    )


def _tags_from_aws(tag_list: list[dict[str, str]] | None) -> dict[str, str]:
    """Convert AWS ``[{Key, Value}]`` tag list to a dict."""
    if not tag_list:
        return {}
    return {t["Key"]: t["Value"] for t in tag_list if "Key" in t and "Value" in t}


# ===================================================================
# Discovery functions — one per resource type
# ===================================================================

# --- Compute (9) ---------------------------------------------------

def _discover_ec2_instances(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_instances")
    for page in paginator.paginate():
        for reservation in page.get("Reservations", []):
            for inst in reservation.get("Instances", []):
                iid = inst.get("InstanceId", "")
                resources.append(_make_resource(
                    resource_id=iid,
                    cfn_type="AWS::EC2::Instance",
                    region=region,
                    tags=_tags_from_aws(inst.get("Tags")),
                    attributes=ResourceAttributes(
                        instance_type=inst.get("InstanceType"),
                    ),
                ))
    return resources


def _discover_autoscaling_groups(region: str) -> list[DiscoveredResource]:
    client = boto3.client("autoscaling", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_auto_scaling_groups")
    for page in paginator.paginate():
        for asg in page.get("AutoScalingGroups", []):
            resources.append(_make_resource(
                resource_id=asg.get("AutoScalingGroupARN", asg.get("AutoScalingGroupName", "")),
                cfn_type="AWS::AutoScaling::AutoScalingGroup",
                region=region,
                tags=_tags_from_aws(asg.get("Tags")),
                attributes=ResourceAttributes(
                    instance_type=asg.get("LaunchConfigurationName"),
                ),
            ))
    return resources


def _discover_lambda_functions(region: str) -> list[DiscoveredResource]:
    client = boto3.client("lambda", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_functions")
    for page in paginator.paginate():
        for fn in page.get("Functions", []):
            resources.append(_make_resource(
                resource_id=fn.get("FunctionArn", fn.get("FunctionName", "")),
                cfn_type="AWS::Lambda::Function",
                region=region,
                tags=fn.get("Tags") or {},
                attributes=ResourceAttributes(
                    configuration={"Runtime": fn.get("Runtime"), "Handler": fn.get("Handler")},
                ),
            ))
    return resources


def _discover_lambda_esm(region: str) -> list[DiscoveredResource]:
    client = boto3.client("lambda", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_event_source_mappings")
    for page in paginator.paginate():
        for esm in page.get("EventSourceMappings", []):
            resources.append(_make_resource(
                resource_id=esm.get("UUID", ""),
                cfn_type="AWS::Lambda::EventSourceMapping",
                region=region,
                attributes=ResourceAttributes(
                    configuration={
                        "EventSourceArn": esm.get("EventSourceArn"),
                        "FunctionArn": esm.get("FunctionArn"),
                    },
                ),
            ))
    return resources


def _discover_ecs_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ecs", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_clusters")
    for page in paginator.paginate():
        for arn in page.get("clusterArns", []):
            resources.append(_make_resource(
                resource_id=arn,
                cfn_type="AWS::ECS::Cluster",
                region=region,
            ))
    return resources


def _discover_ecs_services(region: str) -> list[DiscoveredResource]:
    """Discover ECS services — requires listing per cluster."""
    client = boto3.client("ecs", region_name=region)
    resources: list[DiscoveredResource] = []
    cluster_paginator = client.get_paginator("list_clusters")
    for cluster_page in cluster_paginator.paginate():
        for cluster_arn in cluster_page.get("clusterArns", []):
            svc_paginator = client.get_paginator("list_services")
            for svc_page in svc_paginator.paginate(cluster=cluster_arn):
                for svc_arn in svc_page.get("serviceArns", []):
                    resources.append(_make_resource(
                        resource_id=svc_arn,
                        cfn_type="AWS::ECS::Service",
                        region=region,
                    ))
    return resources


def _discover_ecs_task_definitions(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ecs", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_task_definitions")
    for page in paginator.paginate():
        for arn in page.get("taskDefinitionArns", []):
            resources.append(_make_resource(
                resource_id=arn,
                cfn_type="AWS::ECS::TaskDefinition",
                region=region,
            ))
    return resources


def _discover_eks_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("eks", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_clusters")
    for page in paginator.paginate():
        for name in page.get("clusters", []):
            resources.append(_make_resource(
                resource_id=name,
                cfn_type="AWS::EKS::Cluster",
                region=region,
            ))
    return resources


def _discover_elasticbeanstalk_envs(region: str) -> list[DiscoveredResource]:
    client = boto3.client("elasticbeanstalk", region_name=region)
    resources: list[DiscoveredResource] = []
    resp = client.describe_environments()
    for env in resp.get("Environments", []):
        resources.append(_make_resource(
            resource_id=env.get("EnvironmentId", ""),
            cfn_type="AWS::ElasticBeanstalk::Environment",
            region=region,
        ))
    return resources


# --- Storage (4) ---------------------------------------------------

def _discover_s3_buckets(region: str) -> list[DiscoveredResource]:
    """S3 is global — filter by region via GetBucketLocation."""
    client = boto3.client("s3", region_name=region)
    resources: list[DiscoveredResource] = []
    resp = client.list_buckets()
    for bucket in resp.get("Buckets", []):
        name = bucket.get("Name", "")
        try:
            loc = client.get_bucket_location(Bucket=name)
            # LocationConstraint is None for us-east-1
            bucket_region = loc.get("LocationConstraint") or "us-east-1"
            if bucket_region != region:
                continue
        except (ClientError, BotoCoreError):
            continue
        resources.append(_make_resource(
            resource_id=name,
            cfn_type="AWS::S3::Bucket",
            region=region,
        ))
    return resources


def _discover_ebs_volumes(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_volumes")
    for page in paginator.paginate():
        for vol in page.get("Volumes", []):
            resources.append(_make_resource(
                resource_id=vol.get("VolumeId", ""),
                cfn_type="AWS::EC2::Volume",
                region=region,
                tags=_tags_from_aws(vol.get("Tags")),
            ))
    return resources


def _discover_ebs_snapshots(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_snapshots")
    for page in paginator.paginate(OwnerIds=["self"]):
        for snap in page.get("Snapshots", []):
            resources.append(_make_resource(
                resource_id=snap.get("SnapshotId", ""),
                cfn_type="AWS::EC2::Snapshot",
                region=region,
                tags=_tags_from_aws(snap.get("Tags")),
            ))
    return resources


def _discover_efs_file_systems(region: str) -> list[DiscoveredResource]:
    client = boto3.client("efs", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_file_systems")
    for page in paginator.paginate():
        for fs in page.get("FileSystems", []):
            resources.append(_make_resource(
                resource_id=fs.get("FileSystemId", ""),
                cfn_type="AWS::EFS::FileSystem",
                region=region,
                tags=_tags_from_aws(fs.get("Tags")),
            ))
    return resources


# --- Database (8) --------------------------------------------------

def _discover_rds_instances(region: str) -> list[DiscoveredResource]:
    client = boto3.client("rds", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_db_instances")
    for page in paginator.paginate():
        for db in page.get("DBInstances", []):
            resources.append(_make_resource(
                resource_id=db.get("DBInstanceArn", db.get("DBInstanceIdentifier", "")),
                cfn_type="AWS::RDS::DBInstance",
                region=region,
                attributes=ResourceAttributes(
                    instance_type=db.get("DBInstanceClass"),
                    engine_version=db.get("EngineVersion"),
                    configuration={"Engine": db.get("Engine")},
                ),
            ))
    return resources


def _discover_rds_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("rds", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_db_clusters")
    for page in paginator.paginate():
        for cl in page.get("DBClusters", []):
            resources.append(_make_resource(
                resource_id=cl.get("DBClusterArn", cl.get("DBClusterIdentifier", "")),
                cfn_type="AWS::RDS::DBCluster",
                region=region,
                attributes=ResourceAttributes(
                    engine_version=cl.get("EngineVersion"),
                    configuration={"Engine": cl.get("Engine")},
                ),
            ))
    return resources


def _discover_dynamodb_tables(region: str) -> list[DiscoveredResource]:
    """DynamoDB requires ListTables then DescribeTable for each."""
    client = boto3.client("dynamodb", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_tables")
    for page in paginator.paginate():
        for name in page.get("TableNames", []):
            try:
                desc = client.describe_table(TableName=name)
                table = desc.get("Table", {})
                resources.append(_make_resource(
                    resource_id=table.get("TableArn", name),
                    cfn_type="AWS::DynamoDB::Table",
                    region=region,
                    attributes=ResourceAttributes(
                        configuration={"BillingMode": table.get("BillingModeSummary", {}).get("BillingMode", "PROVISIONED")},
                    ),
                ))
            except (ClientError, BotoCoreError) as exc:
                logger.warning("Failed to describe DynamoDB table %s: %s", name, exc)
    return resources


def _discover_elasticache_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("elasticache", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_cache_clusters")
    for page in paginator.paginate():
        for cl in page.get("CacheClusters", []):
            resources.append(_make_resource(
                resource_id=cl.get("ARN", cl.get("CacheClusterId", "")),
                cfn_type="AWS::ElastiCache::CacheCluster",
                region=region,
                attributes=ResourceAttributes(
                    instance_type=cl.get("CacheNodeType"),
                    engine_version=cl.get("EngineVersion"),
                    configuration={"Engine": cl.get("Engine")},
                ),
            ))
    return resources


def _discover_elasticache_replication_groups(region: str) -> list[DiscoveredResource]:
    client = boto3.client("elasticache", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_replication_groups")
    for page in paginator.paginate():
        for rg in page.get("ReplicationGroups", []):
            resources.append(_make_resource(
                resource_id=rg.get("ARN", rg.get("ReplicationGroupId", "")),
                cfn_type="AWS::ElastiCache::ReplicationGroup",
                region=region,
            ))
    return resources


def _discover_redshift_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("redshift", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_clusters")
    for page in paginator.paginate():
        for cl in page.get("Clusters", []):
            resources.append(_make_resource(
                resource_id=cl.get("ClusterIdentifier", ""),
                cfn_type="AWS::Redshift::Cluster",
                region=region,
                attributes=ResourceAttributes(
                    instance_type=cl.get("NodeType"),
                ),
            ))
    return resources


def _discover_neptune_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("neptune", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_db_clusters")
    for page in paginator.paginate():
        for cl in page.get("DBClusters", []):
            resources.append(_make_resource(
                resource_id=cl.get("DBClusterArn", cl.get("DBClusterIdentifier", "")),
                cfn_type="AWS::Neptune::DBCluster",
                region=region,
                attributes=ResourceAttributes(
                    engine_version=cl.get("EngineVersion"),
                ),
            ))
    return resources


def _discover_docdb_clusters(region: str) -> list[DiscoveredResource]:
    client = boto3.client("docdb", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_db_clusters")
    for page in paginator.paginate():
        for cl in page.get("DBClusters", []):
            resources.append(_make_resource(
                resource_id=cl.get("DBClusterArn", cl.get("DBClusterIdentifier", "")),
                cfn_type="AWS::DocDB::DBCluster",
                region=region,
                attributes=ResourceAttributes(
                    engine_version=cl.get("EngineVersion"),
                ),
            ))
    return resources


# --- Networking (11) -----------------------------------------------

def _discover_vpcs(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_vpcs")
    for page in paginator.paginate():
        for vpc in page.get("Vpcs", []):
            resources.append(_make_resource(
                resource_id=vpc.get("VpcId", ""),
                cfn_type="AWS::EC2::VPC",
                region=region,
                tags=_tags_from_aws(vpc.get("Tags")),
            ))
    return resources


def _discover_subnets(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_subnets")
    for page in paginator.paginate():
        for sub in page.get("Subnets", []):
            resources.append(_make_resource(
                resource_id=sub.get("SubnetId", ""),
                cfn_type="AWS::EC2::Subnet",
                region=region,
                tags=_tags_from_aws(sub.get("Tags")),
            ))
    return resources


def _discover_security_groups(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_security_groups")
    for page in paginator.paginate():
        for sg in page.get("SecurityGroups", []):
            resources.append(_make_resource(
                resource_id=sg.get("GroupId", ""),
                cfn_type="AWS::EC2::SecurityGroup",
                region=region,
                tags=_tags_from_aws(sg.get("Tags")),
            ))
    return resources


def _discover_elbv2(region: str) -> list[DiscoveredResource]:
    client = boto3.client("elbv2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_load_balancers")
    for page in paginator.paginate():
        for lb in page.get("LoadBalancers", []):
            resources.append(_make_resource(
                resource_id=lb.get("LoadBalancerArn", ""),
                cfn_type="AWS::ElasticLoadBalancingV2::LoadBalancer",
                region=region,
                attributes=ResourceAttributes(
                    configuration={"Type": lb.get("Type")},
                ),
            ))
    return resources


def _discover_classic_elb(region: str) -> list[DiscoveredResource]:
    client = boto3.client("elb", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_load_balancers")
    for page in paginator.paginate():
        for lb in page.get("LoadBalancerDescriptions", []):
            resources.append(_make_resource(
                resource_id=lb.get("LoadBalancerName", ""),
                cfn_type="AWS::ElasticLoadBalancing::LoadBalancer",
                region=region,
            ))
    return resources


def _discover_nat_gateways(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_nat_gateways")
    for page in paginator.paginate():
        for ngw in page.get("NatGateways", []):
            resources.append(_make_resource(
                resource_id=ngw.get("NatGatewayId", ""),
                cfn_type="AWS::EC2::NatGateway",
                region=region,
                tags=_tags_from_aws(ngw.get("Tags")),
            ))
    return resources


def _discover_vpc_endpoints(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_vpc_endpoints")
    for page in paginator.paginate():
        for ep in page.get("VpcEndpoints", []):
            resources.append(_make_resource(
                resource_id=ep.get("VpcEndpointId", ""),
                cfn_type="AWS::EC2::VPCEndpoint",
                region=region,
                tags=_tags_from_aws(ep.get("Tags")),
            ))
    return resources


def _discover_elastic_ips(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    resp = client.describe_addresses()
    for addr in resp.get("Addresses", []):
        resources.append(_make_resource(
            resource_id=addr.get("AllocationId", addr.get("PublicIp", "")),
            cfn_type="AWS::EC2::EIP",
            region=region,
            tags=_tags_from_aws(addr.get("Tags")),
        ))
    return resources


def _discover_route_tables(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_route_tables")
    for page in paginator.paginate():
        for rt in page.get("RouteTables", []):
            resources.append(_make_resource(
                resource_id=rt.get("RouteTableId", ""),
                cfn_type="AWS::EC2::RouteTable",
                region=region,
                tags=_tags_from_aws(rt.get("Tags")),
            ))
    return resources


def _discover_vpc_peering(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_vpc_peering_connections")
    for page in paginator.paginate():
        for pc in page.get("VpcPeeringConnections", []):
            resources.append(_make_resource(
                resource_id=pc.get("VpcPeeringConnectionId", ""),
                cfn_type="AWS::EC2::VPCPeeringConnection",
                region=region,
                tags=_tags_from_aws(pc.get("Tags")),
            ))
    return resources


def _discover_transit_gateways(region: str) -> list[DiscoveredResource]:
    client = boto3.client("ec2", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_transit_gateways")
    for page in paginator.paginate():
        for tgw in page.get("TransitGateways", []):
            resources.append(_make_resource(
                resource_id=tgw.get("TransitGatewayId", ""),
                cfn_type="AWS::EC2::TransitGateway",
                region=region,
                tags=_tags_from_aws(tgw.get("Tags")),
            ))
    return resources


# --- Application Integration (4) -----------------------------------

def _discover_sqs_queues(region: str) -> list[DiscoveredResource]:
    client = boto3.client("sqs", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_queues")
    for page in paginator.paginate():
        for url in page.get("QueueUrls", []):
            resources.append(_make_resource(
                resource_id=url,
                cfn_type="AWS::SQS::Queue",
                region=region,
            ))
    return resources


def _discover_sns_topics(region: str) -> list[DiscoveredResource]:
    client = boto3.client("sns", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_topics")
    for page in paginator.paginate():
        for topic in page.get("Topics", []):
            resources.append(_make_resource(
                resource_id=topic.get("TopicArn", ""),
                cfn_type="AWS::SNS::Topic",
                region=region,
            ))
    return resources


def _discover_eventbridge_rules(region: str) -> list[DiscoveredResource]:
    client = boto3.client("events", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_rules")
    for page in paginator.paginate():
        for rule in page.get("Rules", []):
            resources.append(_make_resource(
                resource_id=rule.get("Arn", rule.get("Name", "")),
                cfn_type="AWS::Events::Rule",
                region=region,
            ))
    return resources


def _discover_step_functions(region: str) -> list[DiscoveredResource]:
    client = boto3.client("stepfunctions", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_state_machines")
    for page in paginator.paginate():
        for sm in page.get("stateMachines", []):
            resources.append(_make_resource(
                resource_id=sm.get("stateMachineArn", ""),
                cfn_type="AWS::StepFunctions::StateMachine",
                region=region,
            ))
    return resources


# --- Security & Identity (3) ---------------------------------------

def _discover_kms_keys(region: str) -> list[DiscoveredResource]:
    """KMS requires ListKeys then DescribeKey for each."""
    client = boto3.client("kms", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_keys")
    for page in paginator.paginate():
        for key in page.get("Keys", []):
            key_id = key.get("KeyId", "")
            try:
                desc = client.describe_key(KeyId=key_id)
                meta = desc.get("KeyMetadata", {})
                # Skip AWS-managed keys
                if meta.get("KeyManager") == "AWS":
                    continue
                resources.append(_make_resource(
                    resource_id=meta.get("Arn", key_id),
                    cfn_type="AWS::KMS::Key",
                    region=region,
                    attributes=ResourceAttributes(
                        configuration={"KeyState": meta.get("KeyState")},
                    ),
                ))
            except (ClientError, BotoCoreError) as exc:
                logger.warning("Failed to describe KMS key %s: %s", key_id, exc)
    return resources


def _discover_secrets(region: str) -> list[DiscoveredResource]:
    client = boto3.client("secretsmanager", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_secrets")
    for page in paginator.paginate():
        for secret in page.get("SecretList", []):
            resources.append(_make_resource(
                resource_id=secret.get("ARN", secret.get("Name", "")),
                cfn_type="AWS::SecretsManager::Secret",
                region=region,
                tags=_tags_from_aws(secret.get("Tags")),
            ))
    return resources


def _discover_acm_certificates(region: str) -> list[DiscoveredResource]:
    client = boto3.client("acm", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_certificates")
    for page in paginator.paginate():
        for cert in page.get("CertificateSummaryList", []):
            resources.append(_make_resource(
                resource_id=cert.get("CertificateArn", ""),
                cfn_type="AWS::ACM::Certificate",
                region=region,
            ))
    return resources


# --- Monitoring (2) ------------------------------------------------

def _discover_cloudwatch_alarms(region: str) -> list[DiscoveredResource]:
    client = boto3.client("cloudwatch", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_alarms")
    for page in paginator.paginate():
        for alarm in page.get("MetricAlarms", []):
            resources.append(_make_resource(
                resource_id=alarm.get("AlarmArn", alarm.get("AlarmName", "")),
                cfn_type="AWS::CloudWatch::Alarm",
                region=region,
            ))
    return resources


def _discover_log_groups(region: str) -> list[DiscoveredResource]:
    client = boto3.client("logs", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("describe_log_groups")
    for page in paginator.paginate():
        for lg in page.get("logGroups", []):
            resources.append(_make_resource(
                resource_id=lg.get("arn", lg.get("logGroupName", "")),
                cfn_type="AWS::Logs::LogGroup",
                region=region,
            ))
    return resources


# --- Content Delivery & DNS (4) ------------------------------------

def _discover_cloudfront_distributions(region: str) -> list[DiscoveredResource]:
    """CloudFront is global — use us-east-1 client."""
    client = boto3.client("cloudfront", region_name="us-east-1")
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_distributions")
    for page in paginator.paginate():
        dist_list = page.get("DistributionList", {})
        for dist in dist_list.get("Items", []):
            resources.append(_make_resource(
                resource_id=dist.get("ARN", dist.get("Id", "")),
                cfn_type="AWS::CloudFront::Distribution",
                region="us-east-1",
            ))
    return resources


def _discover_route53_hosted_zones(region: str) -> list[DiscoveredResource]:
    """Route 53 is global — use us-east-1 client."""
    client = boto3.client("route53", region_name="us-east-1")
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_hosted_zones")
    for page in paginator.paginate():
        for zone in page.get("HostedZones", []):
            resources.append(_make_resource(
                resource_id=zone.get("Id", ""),
                cfn_type="AWS::Route53::HostedZone",
                region="us-east-1",
            ))
    return resources


def _discover_apigateway_rest(region: str) -> list[DiscoveredResource]:
    client = boto3.client("apigateway", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("get_rest_apis")
    for page in paginator.paginate():
        for api in page.get("items", []):
            resources.append(_make_resource(
                resource_id=api.get("id", ""),
                cfn_type="AWS::ApiGateway::RestApi",
                region=region,
            ))
    return resources


def _discover_apigatewayv2(region: str) -> list[DiscoveredResource]:
    client = boto3.client("apigatewayv2", region_name=region)
    resources: list[DiscoveredResource] = []
    resp = client.get_apis()
    for api in resp.get("Items", []):
        resources.append(_make_resource(
            resource_id=api.get("ApiId", ""),
            cfn_type="AWS::ApiGatewayV2::Api",
            region=region,
            attributes=ResourceAttributes(
                configuration={"ProtocolType": api.get("ProtocolType")},
            ),
        ))
    return resources


# --- Machine Learning (2) ------------------------------------------

def _discover_sagemaker_endpoints(region: str) -> list[DiscoveredResource]:
    client = boto3.client("sagemaker", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_endpoints")
    for page in paginator.paginate():
        for ep in page.get("Endpoints", []):
            resources.append(_make_resource(
                resource_id=ep.get("EndpointArn", ep.get("EndpointName", "")),
                cfn_type="AWS::SageMaker::Endpoint",
                region=region,
            ))
    return resources


def _discover_sagemaker_notebooks(region: str) -> list[DiscoveredResource]:
    client = boto3.client("sagemaker", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_notebook_instances")
    for page in paginator.paginate():
        for nb in page.get("NotebookInstances", []):
            resources.append(_make_resource(
                resource_id=nb.get("NotebookInstanceArn", nb.get("NotebookInstanceName", "")),
                cfn_type="AWS::SageMaker::NotebookInstance",
                region=region,
                attributes=ResourceAttributes(
                    instance_type=nb.get("InstanceType"),
                ),
            ))
    return resources


# --- Analytics (3) -------------------------------------------------

def _discover_kinesis_streams(region: str) -> list[DiscoveredResource]:
    client = boto3.client("kinesis", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_streams")
    for page in paginator.paginate():
        for name in page.get("StreamNames", []):
            resources.append(_make_resource(
                resource_id=name,
                cfn_type="AWS::Kinesis::Stream",
                region=region,
            ))
    return resources


def _discover_glue_databases(region: str) -> list[DiscoveredResource]:
    client = boto3.client("glue", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("get_databases")
    for page in paginator.paginate():
        for db in page.get("DatabaseList", []):
            resources.append(_make_resource(
                resource_id=db.get("Name", ""),
                cfn_type="AWS::Glue::Database",
                region=region,
            ))
    return resources


def _discover_athena_workgroups(region: str) -> list[DiscoveredResource]:
    client = boto3.client("athena", region_name=region)
    resources: list[DiscoveredResource] = []
    paginator = client.get_paginator("list_work_groups")
    for page in paginator.paginate():
        for wg in page.get("WorkGroups", []):
            resources.append(_make_resource(
                resource_id=wg.get("Name", ""),
                cfn_type="AWS::Athena::WorkGroup",
                region=region,
            ))
    return resources


# ===================================================================
# Resource Type Registry — maps CFN type → discovery function
# ===================================================================

RESOURCE_TYPE_REGISTRY: dict[str, DiscoveryFunc] = {
    # Compute (9)
    "AWS::EC2::Instance": _discover_ec2_instances,
    "AWS::AutoScaling::AutoScalingGroup": _discover_autoscaling_groups,
    "AWS::Lambda::Function": _discover_lambda_functions,
    "AWS::Lambda::EventSourceMapping": _discover_lambda_esm,
    "AWS::ECS::Cluster": _discover_ecs_clusters,
    "AWS::ECS::Service": _discover_ecs_services,
    "AWS::ECS::TaskDefinition": _discover_ecs_task_definitions,
    "AWS::EKS::Cluster": _discover_eks_clusters,
    "AWS::ElasticBeanstalk::Environment": _discover_elasticbeanstalk_envs,
    # Storage (4)
    "AWS::S3::Bucket": _discover_s3_buckets,
    "AWS::EC2::Volume": _discover_ebs_volumes,
    "AWS::EC2::Snapshot": _discover_ebs_snapshots,
    "AWS::EFS::FileSystem": _discover_efs_file_systems,
    # Database (8)
    "AWS::RDS::DBInstance": _discover_rds_instances,
    "AWS::RDS::DBCluster": _discover_rds_clusters,
    "AWS::DynamoDB::Table": _discover_dynamodb_tables,
    "AWS::ElastiCache::CacheCluster": _discover_elasticache_clusters,
    "AWS::ElastiCache::ReplicationGroup": _discover_elasticache_replication_groups,
    "AWS::Redshift::Cluster": _discover_redshift_clusters,
    "AWS::Neptune::DBCluster": _discover_neptune_clusters,
    "AWS::DocDB::DBCluster": _discover_docdb_clusters,
    # Networking (11)
    "AWS::EC2::VPC": _discover_vpcs,
    "AWS::EC2::Subnet": _discover_subnets,
    "AWS::EC2::SecurityGroup": _discover_security_groups,
    "AWS::ElasticLoadBalancingV2::LoadBalancer": _discover_elbv2,
    "AWS::ElasticLoadBalancing::LoadBalancer": _discover_classic_elb,
    "AWS::EC2::NatGateway": _discover_nat_gateways,
    "AWS::EC2::VPCEndpoint": _discover_vpc_endpoints,
    "AWS::EC2::EIP": _discover_elastic_ips,
    "AWS::EC2::RouteTable": _discover_route_tables,
    "AWS::EC2::VPCPeeringConnection": _discover_vpc_peering,
    "AWS::EC2::TransitGateway": _discover_transit_gateways,
    # Application Integration (4)
    "AWS::SQS::Queue": _discover_sqs_queues,
    "AWS::SNS::Topic": _discover_sns_topics,
    "AWS::Events::Rule": _discover_eventbridge_rules,
    "AWS::StepFunctions::StateMachine": _discover_step_functions,
    # Security & Identity (3)
    "AWS::KMS::Key": _discover_kms_keys,
    "AWS::SecretsManager::Secret": _discover_secrets,
    "AWS::ACM::Certificate": _discover_acm_certificates,
    # Monitoring (2)
    "AWS::CloudWatch::Alarm": _discover_cloudwatch_alarms,
    "AWS::Logs::LogGroup": _discover_log_groups,
    # Content Delivery & DNS (4)
    "AWS::CloudFront::Distribution": _discover_cloudfront_distributions,
    "AWS::Route53::HostedZone": _discover_route53_hosted_zones,
    "AWS::ApiGateway::RestApi": _discover_apigateway_rest,
    "AWS::ApiGatewayV2::Api": _discover_apigatewayv2,
    # Machine Learning (2)
    "AWS::SageMaker::Endpoint": _discover_sagemaker_endpoints,
    "AWS::SageMaker::NotebookInstance": _discover_sagemaker_notebooks,
    # Analytics (3)
    "AWS::Kinesis::Stream": _discover_kinesis_streams,
    "AWS::Glue::Database": _discover_glue_databases,
    "AWS::Athena::WorkGroup": _discover_athena_workgroups,
}


# ===================================================================
# Tag-based filtering via Resource Groups Tagging API
# ===================================================================

def _get_tagged_arns(
    region: str,
    tag_filters: dict[str, str],
) -> set[str]:
    """Return the set of ARNs matching *tag_filters* via the Tagging API."""
    client = boto3.client("resourcegroupstaggingapi", region_name=region)
    arns: set[str] = set()

    filters = [
        {"Key": k, "Values": [v]} for k, v in tag_filters.items()
    ]

    paginator = client.get_paginator("get_resources")
    try:
        for page in paginator.paginate(TagFilters=filters):
            for mapping in page.get("ResourceTagMappingList", []):
                arn = mapping.get("ResourceARN", "")
                if arn:
                    arns.add(arn)
    except (ClientError, BotoCoreError) as exc:
        logger.error("Resource Groups Tagging API failed in %s: %s", region, exc)

    return arns


# ===================================================================
# Synchronous orchestrator (runs in thread executor)
# ===================================================================

def _discover_all_sync(
    region: str,
    *,
    tag_filters: dict[str, str] | None = None,
    service_filters: list[str] | None = None,
    exclude_resource_types: list[str] | None = None,
) -> list[DiscoveredResource]:
    """Iterate through the registry and discover all resource types.

    This is synchronous and intended to run via ``run_in_executor``.
    """
    exclude_set = {t.lower() for t in (exclude_resource_types or [])}
    service_filter_set = {s.lower() for s in (service_filters or [])} if service_filters else None

    # Pre-fetch tagged ARNs if tag filters are provided
    tagged_arns: set[str] | None = None
    if tag_filters:
        tagged_arns = _get_tagged_arns(region, tag_filters)
        if not tagged_arns:
            logger.info("No resources matched tag filters in %s — returning empty", region)
            return []

    all_resources: list[DiscoveredResource] = []

    for cfn_type, discover_fn in RESOURCE_TYPE_REGISTRY.items():
        # Apply exclude filter
        if cfn_type.lower() in exclude_set:
            continue

        # Apply service filter
        if service_filter_set is not None:
            svc = _CFN_TO_SERVICE_FILTER.get(cfn_type, "").lower()
            if svc not in service_filter_set:
                continue

        try:
            resources = discover_fn(region)
        except (ClientError, BotoCoreError) as exc:
            logger.warning(
                "Discovery failed for %s in %s: %s — skipping",
                cfn_type, region, exc,
            )
            continue
        except Exception as exc:
            logger.warning(
                "Unexpected error discovering %s in %s: %s — skipping",
                cfn_type, region, exc,
            )
            continue

        # Apply tag filter: keep only resources whose ID is in tagged ARNs
        if tagged_arns is not None:
            resources = [r for r in resources if r.resource_id in tagged_arns]

        all_resources.extend(resources)

    return all_resources


# ===================================================================
# Public async API
# ===================================================================

async def discover_resources_via_fallback(
    source_region: str,
    *,
    tag_filters: dict[str, str] | None = None,
    service_filters: list[str] | None = None,
    exclude_resource_types: list[str] | None = None,
) -> list[DiscoveredResource]:
    """Discover resources in *source_region* using direct API calls.

    This is the Tier 3 fallback when neither AWS Config nor Resource
    Explorer is available.  It covers 56 resource types across 10
    service categories.

    Parameters
    ----------
    source_region:
        AWS region code to inventory.
    tag_filters:
        Optional tag key-value pairs.  Uses the Resource Groups Tagging
        API to pre-filter; only resources whose ARN appears in the
        tagging results are returned.
    service_filters:
        Optional list of service names (e.g. ``["ec2", "lambda"]``) to
        restrict discovery to.
    exclude_resource_types:
        Optional list of CFN resource types to skip entirely.

    Returns
    -------
    list[DiscoveredResource]
        Discovered resources with attributes populated where available
        from the list/describe response.
    """
    logger.info(
        "Discovering resources via direct-api-fallback in %s "
        "(services=%s, exclude=%s, tags=%s)",
        source_region,
        service_filters,
        exclude_resource_types,
        list(tag_filters.keys()) if tag_filters else None,
    )

    loop = asyncio.get_running_loop()
    resources = await loop.run_in_executor(
        None,
        partial(
            _discover_all_sync,
            source_region,
            tag_filters=tag_filters,
            service_filters=service_filters,
            exclude_resource_types=exclude_resource_types,
        ),
    )

    logger.info(
        "Direct-api-fallback discovered %d resources in %s",
        len(resources),
        source_region,
    )

    return resources
