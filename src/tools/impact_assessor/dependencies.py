"""Cross-resource dependency analysis for migration.

Examines dependencies that affect migration planning:

1. VPC peering connections referencing the source region
2. Replication configurations (RDS read replicas, S3 cross-region replication)
3. IAM policies with region-specific ARNs referencing the source region
4. Region-locked resources (AMIs, EBS snapshots, EBS volumes) requiring copy

Only executed when ``include_dependencies=True``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from functools import partial

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.inventory import Dependency, DiscoveredResource

logger = logging.getLogger(__name__)

# Regex to find region-specific ARNs in IAM policy documents.
# Matches patterns like arn:aws:s3:::bucket-us-east-1 or arn:aws:lambda:us-east-1:*
_ARN_REGION_RE_TEMPLATE = r"arn:aws[^:]*:[^:]+:{region}[:/]"


# ---------------------------------------------------------------------------
# VPC Peering
# ---------------------------------------------------------------------------

def _check_vpc_peering(source_region: str) -> list[Dependency]:
    """Find VPC peering connections that reference *source_region*.

    Cross-region peering connections will need reconfiguration after
    migration.
    """
    deps: list[Dependency] = []
    try:
        ec2 = boto3.client("ec2", region_name=source_region)
        paginator = ec2.get_paginator("describe_vpc_peering_connections")
        for page in paginator.paginate(
            Filters=[{"Name": "status-code", "Values": ["active", "pending-acceptance"]}],
        ):
            for pcx in page.get("VpcPeeringConnections", []):
                pcx_id = pcx.get("VpcPeeringConnectionId", "unknown")
                accepter_region = pcx.get("AccepterVpcInfo", {}).get("Region", "")
                requester_region = pcx.get("RequesterVpcInfo", {}).get("Region", "")

                # Flag cross-region peering (the other side is in a different region)
                if accepter_region and accepter_region != source_region:
                    deps.append(Dependency(
                        type="vpc_peering",
                        related_resource_id=pcx_id,
                        description=(
                            f"VPC peering {pcx_id} connects to {accepter_region}; "
                            f"will need reconfiguration after migration from {source_region}"
                        ),
                    ))
                elif requester_region and requester_region != source_region:
                    deps.append(Dependency(
                        type="vpc_peering",
                        related_resource_id=pcx_id,
                        description=(
                            f"VPC peering {pcx_id} connects to {requester_region}; "
                            f"will need reconfiguration after migration from {source_region}"
                        ),
                    ))
    except (ClientError, BotoCoreError) as exc:
        logger.warning("VPC peering check failed in %s: %s", source_region, exc)
    return deps


# ---------------------------------------------------------------------------
# Replication configurations
# ---------------------------------------------------------------------------

def _check_rds_read_replicas(source_region: str) -> list[Dependency]:
    """Find RDS read replicas that replicate from/to *source_region*."""
    deps: list[Dependency] = []
    try:
        rds = boto3.client("rds", region_name=source_region)
        paginator = rds.get_paginator("describe_db_instances")
        for page in paginator.paginate():
            for db in page.get("DBInstances", []):
                db_id = db.get("DBInstanceIdentifier", "unknown")
                # A read replica has a ReadReplicaSourceDBInstanceIdentifier
                source_id = db.get("ReadReplicaSourceDBInstanceIdentifier", "")
                if source_id:
                    deps.append(Dependency(
                        type="replication",
                        related_resource_id=db_id,
                        description=(
                            f"RDS instance {db_id} is a read replica of {source_id}; "
                            f"replication will need reconfiguration after migration"
                        ),
                    ))
                # A primary with read replicas
                replicas = db.get("ReadReplicaDBInstanceIdentifiers", [])
                for replica_id in replicas:
                    deps.append(Dependency(
                        type="replication",
                        related_resource_id=db_id,
                        description=(
                            f"RDS instance {db_id} has read replica {replica_id}; "
                            f"replication will need reconfiguration after migration"
                        ),
                    ))
    except (ClientError, BotoCoreError) as exc:
        logger.warning("RDS read replica check failed in %s: %s", source_region, exc)
    return deps


def _check_s3_replication(source_region: str) -> list[Dependency]:
    """Find S3 buckets with cross-region replication rules targeting *source_region*."""
    deps: list[Dependency] = []
    try:
        s3 = boto3.client("s3", region_name=source_region)
        buckets = s3.list_buckets().get("Buckets", [])
        for bucket in buckets:
            bucket_name = bucket["Name"]
            # Only check buckets in the source region
            try:
                loc = s3.get_bucket_location(Bucket=bucket_name)
                bucket_region = loc.get("LocationConstraint") or "us-east-1"
                if bucket_region != source_region:
                    continue
            except (ClientError, BotoCoreError):
                continue

            try:
                repl = s3.get_bucket_replication(Bucket=bucket_name)
                rules = (
                    repl.get("ReplicationConfiguration", {}).get("Rules", [])
                )
                for rule in rules:
                    dest = rule.get("Destination", {})
                    dest_bucket = dest.get("Bucket", "")
                    status = rule.get("Status", "")
                    if status == "Enabled" and dest_bucket:
                        deps.append(Dependency(
                            type="replication",
                            related_resource_id=bucket_name,
                            description=(
                                f"S3 bucket {bucket_name} has cross-region replication "
                                f"to {dest_bucket}; replication rules will need updating "
                                f"after migration from {source_region}"
                            ),
                        ))
            except ClientError as exc:
                # ReplicationConfigurationNotFoundError is expected for
                # buckets without replication — not an error.
                code = exc.response.get("Error", {}).get("Code", "")
                if code != "ReplicationConfigurationNotFoundError":
                    logger.debug(
                        "S3 replication check failed for %s: %s",
                        bucket_name,
                        exc,
                    )
            except BotoCoreError as exc:
                logger.debug(
                    "S3 replication check failed for %s: %s",
                    bucket_name,
                    exc,
                )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("S3 replication check failed in %s: %s", source_region, exc)
    return deps


# ---------------------------------------------------------------------------
# IAM policies with region-specific ARNs
# ---------------------------------------------------------------------------

def _check_iam_region_arns(source_region: str) -> list[Dependency]:
    """Detect IAM policies containing ARNs that reference *source_region*.

    Scans both customer-managed policies and inline policies attached to
    roles for region-specific ARN patterns.
    """
    deps: list[Dependency] = []
    region_pattern = re.compile(
        _ARN_REGION_RE_TEMPLATE.format(region=re.escape(source_region))
    )

    # --- Customer-managed policies ---
    try:
        iam = boto3.client("iam")
        paginator = iam.get_paginator("list_policies")
        for page in paginator.paginate(Scope="Local"):
            for policy in page.get("Policies", []):
                policy_arn = policy["Arn"]
                version_id = policy.get("DefaultVersionId", "v1")
                try:
                    version = iam.get_policy_version(
                        PolicyArn=policy_arn,
                        VersionId=version_id,
                    )
                    doc = str(
                        version.get("PolicyVersion", {}).get("Document", "")
                    )
                    if region_pattern.search(doc):
                        deps.append(Dependency(
                            type="iam_region_arn",
                            related_resource_id=policy_arn,
                            description=(
                                f"IAM policy {policy_arn} contains ARNs referencing "
                                f"{source_region}; update after migration"
                            ),
                        ))
                except (ClientError, BotoCoreError) as exc:
                    logger.debug(
                        "Failed to read policy version for %s: %s",
                        policy_arn,
                        exc,
                    )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("IAM managed policy scan failed: %s", exc)

    # --- Inline policies on roles ---
    try:
        iam = boto3.client("iam")
        role_paginator = iam.get_paginator("list_roles")
        for role_page in role_paginator.paginate():
            for role in role_page.get("Roles", []):
                role_name = role["RoleName"]
                try:
                    pol_paginator = iam.get_paginator("list_role_policies")
                    for pol_page in pol_paginator.paginate(RoleName=role_name):
                        for pol_name in pol_page.get("PolicyNames", []):
                            try:
                                inline = iam.get_role_policy(
                                    RoleName=role_name,
                                    PolicyName=pol_name,
                                )
                                doc = str(
                                    inline.get("PolicyDocument", "")
                                )
                                if region_pattern.search(doc):
                                    deps.append(Dependency(
                                        type="iam_region_arn",
                                        related_resource_id=f"role:{role_name}/policy:{pol_name}",
                                        description=(
                                            f"Inline policy {pol_name} on role {role_name} "
                                            f"contains ARNs referencing {source_region}; "
                                            f"update after migration"
                                        ),
                                    ))
                            except (ClientError, BotoCoreError) as exc:
                                logger.debug(
                                    "Failed to read inline policy %s on role %s: %s",
                                    pol_name,
                                    role_name,
                                    exc,
                                )
                except (ClientError, BotoCoreError) as exc:
                    logger.debug(
                        "Failed to list inline policies for role %s: %s",
                        role_name,
                        exc,
                    )
    except (ClientError, BotoCoreError) as exc:
        logger.warning("IAM inline policy scan failed: %s", exc)

    return deps


# ---------------------------------------------------------------------------
# Region-locked resources
# ---------------------------------------------------------------------------

_REGION_LOCKED_TYPES = {
    "AWS::EC2::Image": "AMI",
    "AWS::EC2::Snapshot": "EBS snapshot",
    "AWS::EC2::Volume": "EBS volume",
}


def _check_region_locked_resources(
    resources: list[DiscoveredResource],
    source_region: str,
    target_region: str,
) -> list[Dependency]:
    """Identify AMIs, EBS snapshots, and EBS volumes that are region-locked.

    These resources exist only in the source region and must be copied to
    the target region before migration.
    """
    deps: list[Dependency] = []
    for resource in resources:
        label = _REGION_LOCKED_TYPES.get(resource.resource_type)
        if label and resource.region == source_region:
            deps.append(Dependency(
                type="region_locked_resource",
                related_resource_id=resource.resource_id,
                description=(
                    f"{label} {resource.resource_id} is region-locked to "
                    f"{source_region}; must be copied to {target_region} "
                    f"before migration"
                ),
            ))
    return deps


# ---------------------------------------------------------------------------
# Public async API
# ---------------------------------------------------------------------------

async def analyze_dependencies(
    resources: list[DiscoveredResource],
    source_region: str,
    target_region: str,
) -> list[Dependency]:
    """Analyze cross-resource dependencies for migration.

    Runs the following checks concurrently (where possible):

    1. VPC peering connections referencing the source region
    2. RDS read replica replication configurations
    3. S3 cross-region replication rules
    4. IAM policies with region-specific ARNs
    5. Region-locked resources (AMIs, EBS snapshots, EBS volumes)

    All AWS API errors are caught and logged — the function never raises.

    Parameters
    ----------
    resources:
        Discovered resources from the inventory phase.
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate for migration.

    Returns
    -------
    list[Dependency]
        Dependencies that need attention during migration.
    """
    loop = asyncio.get_running_loop()

    # Run sync boto3 checks concurrently in the thread executor
    vpc_future = loop.run_in_executor(
        None, partial(_check_vpc_peering, source_region)
    )
    rds_future = loop.run_in_executor(
        None, partial(_check_rds_read_replicas, source_region)
    )
    s3_future = loop.run_in_executor(
        None, partial(_check_s3_replication, source_region)
    )
    iam_future = loop.run_in_executor(
        None, partial(_check_iam_region_arns, source_region)
    )

    vpc_deps, rds_deps, s3_deps, iam_deps = await asyncio.gather(
        vpc_future, rds_future, s3_future, iam_future,
    )

    # Region-locked check is pure in-memory — no need for executor
    locked_deps = _check_region_locked_resources(
        resources, source_region, target_region
    )

    all_deps = vpc_deps + rds_deps + s3_deps + iam_deps + locked_deps

    logger.info(
        "Dependency analysis found %d dependencies "
        "(vpc_peering=%d, replication=%d, iam_region_arn=%d, region_locked=%d)",
        len(all_deps),
        len(vpc_deps),
        len(rds_deps) + len(s3_deps),
        len(iam_deps),
        len(locked_deps),
    )

    return all_deps
