"""Resource impact classification engine.

Cross-references discovered resources against parity gaps using a 3-level
mapping registry to classify each resource as blocked, impacted, safe, or
review_needed.

This module is a pure function — no AWS API calls.  It operates on
already-enriched :class:`DiscoveredResource` objects and
:class:`ParityGaps` from the parity analyzer.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from src.models.inventory import ClassifiedResource, DiscoveredResource, ImpactStatus
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Level 1: CFN prefix → service names (service-level gap matching)
# ---------------------------------------------------------------------------

RESOURCE_TYPE_TO_SERVICE: dict[str, list[str]] = {
    "AWS::EC2": ["EC2"],
    "AWS::Lambda": ["Lambda"],
    "AWS::RDS": ["Amazon RDS", "RDS"],
    "AWS::DynamoDB": ["DynamoDB", "Amazon DynamoDB"],
    "AWS::ECS": ["ECS", "Amazon ECS"],
    "AWS::EKS": ["EKS", "Amazon EKS"],
    "AWS::S3": ["S3", "Amazon S3"],
    "AWS::ElastiCache": ["ElastiCache", "Amazon ElastiCache"],
    "AWS::Neptune": ["Amazon Neptune", "Neptune"],
    "AWS::DocDB": ["Amazon DocumentDB", "DocumentDB"],
    "AWS::Redshift": ["Amazon Redshift", "Redshift"],
    "AWS::SQS": ["SQS", "Amazon SQS"],
    "AWS::SNS": ["SNS", "Amazon SNS"],
    "AWS::StepFunctions": ["Step Functions", "AWS Step Functions"],
    "AWS::KMS": ["KMS", "AWS KMS"],
    "AWS::SecretsManager": ["Secrets Manager", "AWS Secrets Manager"],
    "AWS::SageMaker": ["SageMaker", "Amazon SageMaker"],
    "AWS::Kinesis": ["Kinesis", "Amazon Kinesis"],
    "AWS::Glue": ["Glue", "AWS Glue"],
    "AWS::Athena": ["Athena", "Amazon Athena"],
    "AWS::ElasticLoadBalancingV2": ["ELB", "Elastic Load Balancing"],
    "AWS::ApiGateway": ["API Gateway", "Amazon API Gateway"],
    "AWS::ApiGatewayV2": ["API Gateway", "Amazon API Gateway"],
    "AWS::CloudWatch": ["CloudWatch", "Amazon CloudWatch"],
    "AWS::Logs": ["CloudWatch Logs", "Amazon CloudWatch Logs"],
    "AWS::Events": ["EventBridge", "Amazon EventBridge"],
    "AWS::CloudFront": ["CloudFront", "Amazon CloudFront"],
    "AWS::Route53": ["Route 53", "Amazon Route 53"],
    "AWS::ACM": ["ACM", "AWS Certificate Manager"],
    "AWS::EFS": ["EFS", "Amazon EFS"],
    "AWS::Backup": ["AWS Backup"],
    "AWS::Connect": ["Amazon Connect"],
    "AWS::Rekognition": ["Amazon Rekognition"],
    "AWS::Comprehend": ["Amazon Comprehend"],
    "AWS::Translate": ["Amazon Translate"],
    "AWS::Lex": ["Amazon Lex"],
    "AWS::Kendra": ["Amazon Kendra"],
    "AWS::IoT": ["AWS IoT Core", "AWS IoT"],
}


# ---------------------------------------------------------------------------
# Level 2: CFN prefix → botocore endpoint keys (sub-service gap matching)
# ---------------------------------------------------------------------------

RESOURCE_TYPE_TO_ENDPOINT: dict[str, list[str]] = {
    "AWS::EC2": ["ec2"],
    "AWS::Lambda": ["lambda"],
    "AWS::RDS": ["rds", "rds-data"],
    "AWS::DynamoDB": ["dynamodb"],
    "AWS::ECS": ["ecs"],
    "AWS::EKS": ["eks"],
    "AWS::S3": ["s3", "s3-control", "s3-outposts"],
    "AWS::ElastiCache": ["elasticache"],
    "AWS::Neptune": ["neptune"],
    "AWS::DocDB": ["docdb"],
    "AWS::Redshift": ["redshift", "redshift-data", "redshift-serverless"],
    "AWS::SQS": ["sqs"],
    "AWS::SNS": ["sns"],
    "AWS::StepFunctions": ["stepfunctions"],
    "AWS::ApiGateway": ["apigateway"],
    "AWS::ApiGatewayV2": ["apigatewayv2"],
    "AWS::CloudWatch": ["monitoring"],
    "AWS::Logs": ["logs"],
    "AWS::Events": ["events"],
    "AWS::Kinesis": ["kinesis", "kinesisvideo"],
    "AWS::Glue": ["glue"],
    "AWS::SageMaker": ["sagemaker", "sagemaker-runtime"],
    "AWS::Connect": ["connect"],
    "AWS::Rekognition": ["rekognition"],
    "AWS::IoT": ["iot", "iotevents", "iotsitewise"],
}


# ---------------------------------------------------------------------------
# Level 3: Feature detection rules (attribute inspection)
# ---------------------------------------------------------------------------

@dataclass
class FeatureDetectionRule:
    """A rule that inspects resource attributes to detect feature usage."""

    resource_type: str
    attribute_path: str
    description: str
    attribute_value: Any = None
    attribute_pattern: str | None = None
    maps_to_feature: tuple[str, str] | None = None


FEATURE_DETECTION_RULES: list[FeatureDetectionRule] = [
    FeatureDetectionRule(
        resource_type="AWS::Lambda::Function",
        attribute_path="Configuration.SnapStart.ApplyOn",
        attribute_value="PublishedVersions",
        maps_to_feature=("Lambda", "SnapStart"),
        description="Lambda function with SnapStart enabled",
    ),
    # --- Lambda ESM Source Type Detection ---
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="EventSourceArn",
        attribute_pattern=r".*:dynamodb:.*:.*:table/",
        maps_to_feature=("Lambda", "ESM — DynamoDB Streams"),
        description="Lambda ESM with DynamoDB Streams source",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="EventSourceArn",
        attribute_pattern=r".*:kinesis:.*:.*:stream/",
        maps_to_feature=("Lambda", "ESM — Kinesis"),
        description="Lambda ESM with Kinesis source",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="EventSourceArn",
        attribute_pattern=r".*:sqs:.*:.*:",
        maps_to_feature=("Lambda", "ESM — SQS"),
        description="Lambda ESM with SQS source",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="EventSourceArn",
        attribute_pattern=r".*:kafka:.*:.*:cluster/",
        maps_to_feature=("Lambda", "ESM — Amazon MSK"),
        description="Lambda ESM with Amazon MSK source",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="SelfManagedEventSource",
        attribute_value="__exists__",
        maps_to_feature=("Lambda", "ESM — Self-Managed Kafka"),
        description="Lambda ESM with self-managed Kafka",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="EventSourceArn",
        attribute_pattern=r".*:mq:.*:.*:broker:",
        maps_to_feature=("Lambda", "ESM — Amazon MQ"),
        description="Lambda ESM with Amazon MQ source",
    ),
    FeatureDetectionRule(
        resource_type="AWS::Lambda::EventSourceMapping",
        attribute_path="DocumentDBEventSourceConfig",
        attribute_value="__exists__",
        maps_to_feature=("Lambda", "ESM — DocumentDB"),
        description="Lambda ESM with DocumentDB source",
    ),
    # --- ECS ---
    FeatureDetectionRule(
        resource_type="AWS::ECS::Service",
        attribute_path="LaunchType",
        attribute_value="FARGATE",
        maps_to_feature=("ECS", "Fargate"),
        description="ECS service using Fargate launch type",
    ),
    FeatureDetectionRule(
        resource_type="AWS::ECS::Service",
        attribute_path="ServiceConnectConfiguration.Enabled",
        attribute_value=True,
        maps_to_feature=("ECS", "Service Connect"),
        description="ECS service with Service Connect enabled",
    ),
    # --- RDS ---
    FeatureDetectionRule(
        resource_type="AWS::RDS::DBCluster",
        attribute_path="ServerlessV2ScalingConfiguration",
        attribute_value="__exists__",
        maps_to_feature=("RDS", "Aurora Serverless v2"),
        description="RDS cluster with Aurora Serverless v2 scaling",
    ),
    # --- API Gateway v2 ---
    FeatureDetectionRule(
        resource_type="AWS::ApiGatewayV2::Api",
        attribute_path="ProtocolType",
        attribute_value="WEBSOCKET",
        maps_to_feature=("API Gateway", "WebSockets API"),
        description="API Gateway v2 WebSocket API",
    ),
    FeatureDetectionRule(
        resource_type="AWS::ApiGatewayV2::Api",
        attribute_path="ProtocolType",
        attribute_value="HTTP",
        maps_to_feature=("API Gateway", "HTTP APIs (API Gateway v2)"),
        description="API Gateway v2 HTTP API",
    ),
    # --- SKU checks ---
    FeatureDetectionRule(
        resource_type="AWS::EC2::Instance",
        attribute_path="InstanceType",
        attribute_value="__sku_check__",
        maps_to_feature=None,
        description="EC2 instance type checked against SKU-level gaps",
    ),
    FeatureDetectionRule(
        resource_type="AWS::RDS::DBInstance",
        attribute_path="DBInstanceClass",
        attribute_value="__sku_check__",
        maps_to_feature=None,
        description="RDS instance class checked against SKU-level gaps",
    ),
]



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_cfn_prefix(resource_type: str) -> str:
    """Extract the CFN prefix from a full resource type.

    ``AWS::Neptune::DBCluster`` → ``AWS::Neptune``
    ``AWS::Lambda::Function`` → ``AWS::Lambda``
    """
    parts = resource_type.split("::")
    if len(parts) >= 2:
        return f"{parts[0]}::{parts[1]}"
    return resource_type


def _resolve_attribute(config: dict[str, Any], path: str) -> Any:
    """Navigate a dotted attribute path in a nested dict.

    ``_resolve_attribute({"A": {"B": 1}}, "A.B")`` → ``1``

    Returns ``None`` if any segment is missing.
    """
    current: Any = config
    for segment in path.split("."):
        if isinstance(current, dict):
            current = current.get(segment)
        else:
            return None
        if current is None:
            return None
    return current


def _rule_matches(rule: FeatureDetectionRule, config: dict[str, Any]) -> bool:
    """Check whether a single feature detection rule matches the config."""
    value = _resolve_attribute(config, rule.attribute_path)

    if rule.attribute_value == "__exists__":
        return value is not None

    if rule.attribute_value == "__sku_check__":
        # SKU checks are handled separately; the rule "matches" if the
        # attribute has a non-None value (i.e. there is an instance type).
        return value is not None

    if rule.attribute_pattern is not None:
        return isinstance(value, str) and bool(re.match(rule.attribute_pattern, value))

    # Exact value match
    return value == rule.attribute_value


# ---------------------------------------------------------------------------
# ESM source type classifier
# ---------------------------------------------------------------------------

def classify_esm_source_type(esm_config: dict[str, Any]) -> str:
    """Determine the ESM source type from enriched configuration.

    Parameters
    ----------
    esm_config:
        The ``configuration`` dict from a Lambda ESM resource's
        :class:`ResourceAttributes`.

    Returns
    -------
    str
        One of: ``self_managed_kafka``, ``documentdb``, ``amazon_mq``,
        ``dynamodb_streams``, ``kinesis``, ``sqs``, ``amazon_msk``,
        ``unknown``.
    """
    if esm_config.get("SelfManagedEventSource"):
        return "self_managed_kafka"
    if esm_config.get("DocumentDBEventSourceConfig"):
        return "documentdb"
    if esm_config.get("Queues"):
        return "amazon_mq"

    arn = esm_config.get("EventSourceArn", "")
    if ":dynamodb:" in arn:
        return "dynamodb_streams"
    if ":kinesis:" in arn:
        return "kinesis"
    if ":sqs:" in arn:
        return "sqs"
    if ":kafka:" in arn:
        return "amazon_msk"

    return "unknown"


# ---------------------------------------------------------------------------
# Gap matching helpers
# ---------------------------------------------------------------------------

def _check_service_level(
    cfn_prefix: str,
    service_gaps: list[ServiceGap],
) -> ServiceGap | None:
    """Check if a resource's service is in the service-level gaps.

    Uses exact (case-insensitive) matching only.  Layer 0 (AWS Knowledge
    MCP Server) returns granular product names like "Lambda Code Scanning"
    or "Amazon DynamoDB Accelerator" as service-level gaps.  These are
    *features within a service*, not the core service itself.  Prefix
    matching would incorrectly block ALL resources of the parent service
    (e.g. every Lambda function blocked by "Lambda Code Scanning").

    Only gaps whose name exactly matches one of the resource's known
    service names will trigger a service-level block.  Granular product
    names that don't match are left for feature-level or SKU-level checks.
    """
    service_names = RESOURCE_TYPE_TO_SERVICE.get(cfn_prefix)
    if not service_names:
        return None

    lower_names = {n.lower() for n in service_names}

    for gap in service_gaps:
        gap_lower = gap.service.lower()
        if gap_lower in lower_names:
            return gap
    return None


def _check_sub_service_level(
    cfn_prefix: str,
    sub_service_gaps: list[SubServiceGap],
) -> SubServiceGap | None:
    """Check if a resource's sub-service endpoint is in the gaps."""
    endpoint_keys = RESOURCE_TYPE_TO_ENDPOINT.get(cfn_prefix)
    if not endpoint_keys:
        return None

    for gap in sub_service_gaps:
        if gap.endpoint_key in endpoint_keys:
            return gap
    return None


def _check_feature_level(
    resource: DiscoveredResource,
    feature_gaps: list[FeatureGap],
) -> tuple[FeatureGap | None, FeatureDetectionRule | None]:
    """Check if a resource uses a feature that is in the feature-level gaps.

    Returns the matching gap and rule, or (None, None).
    """
    config = resource.attributes.configuration
    # Also check top-level attributes (instance_type, engine_version)
    merged_config = {**config}
    if resource.attributes.instance_type:
        merged_config["InstanceType"] = resource.attributes.instance_type
    if resource.attributes.engine_version:
        merged_config["EngineVersion"] = resource.attributes.engine_version

    gap_lookup: dict[tuple[str, str], FeatureGap] = {
        (g.service.lower(), g.feature.lower()): g for g in feature_gaps
    }

    for rule in FEATURE_DETECTION_RULES:
        if rule.resource_type != resource.resource_type:
            continue
        if rule.attribute_value == "__sku_check__":
            # SKU checks handled separately
            continue
        if not _rule_matches(rule, merged_config):
            continue
        if rule.maps_to_feature is None:
            continue

        svc, feat = rule.maps_to_feature
        gap = gap_lookup.get((svc.lower(), feat.lower()))
        if gap is not None:
            return gap, rule

    return None, None


def _check_sku_level(
    resource: DiscoveredResource,
    sku_gaps: list[SkuGap],
) -> SkuGap | None:
    """Check if a resource's instance type / SKU is in the SKU-level gaps."""
    # Determine the instance type from the resource
    instance_type: str | None = resource.attributes.instance_type
    if instance_type is None:
        # Try configuration dict for common keys
        config = resource.attributes.configuration
        instance_type = (
            config.get("InstanceType")
            or config.get("DBInstanceClass")
        )

    if not instance_type:
        return None

    for gap in sku_gaps:
        sku_val = gap.instance_type or gap.sku
        if sku_val and sku_val.lower() == instance_type.lower():
            return gap
    return None


def _suggest_alternative_sku(
    blocked_sku: str,
    sku_gaps: list[SkuGap],
    all_service_skus: list[str] | None = None,
) -> str | None:
    """Suggest an alternative instance type when one is blocked.

    Simple heuristic: suggest the next generation in the same family.
    E.g. ``m4.xlarge`` → ``m5.xlarge``, ``db.r4.large`` → ``db.r5.large``.
    """
    # Extract family and size from instance type like "m4.xlarge" or "db.r4.large"
    blocked_lower = blocked_sku.lower()
    blocked_skus = {(g.instance_type or g.sku or "").lower() for g in sku_gaps}

    # Try incrementing the generation number
    # Pattern: optional "db." prefix + family letter(s) + generation digit(s) + "." + size
    match = re.match(r"^(db\.)?([a-z]+)(\d+)(d?n?)(\..*)?$", blocked_lower)
    if not match:
        return None

    prefix, family, gen_str, suffix_letters, size = match.groups()
    prefix = prefix or ""
    size = size or ""
    gen = int(gen_str)

    # Try next 3 generations
    for next_gen in range(gen + 1, gen + 4):
        candidate = f"{prefix}{family}{next_gen}{suffix_letters}{size}"
        if candidate not in blocked_skus:
            return candidate

    return None



# ---------------------------------------------------------------------------
# Unmapped resource detection
# ---------------------------------------------------------------------------

@dataclass
class UnmappedResource:
    """A resource whose CFN type is not in the mapping registries."""

    resource_id: str
    resource_type: str
    attributes: dict[str, Any] = field(default_factory=dict)
    candidate_gaps: list[str] = field(default_factory=list)
    ai_mapping_hint: str = (
        "The following resources could not be deterministically mapped to "
        "parity gaps. Review the candidate_gaps list for each resource to "
        "determine if any gap affects this resource."
    )


def _find_candidate_gaps(
    resource_type: str,
    parity_gaps: ParityGaps,
) -> list[str]:
    """Pre-filter candidate gaps for an unmapped resource using keyword matching.

    Extracts keywords from the CFN resource type and fuzzy-matches against
    gap service names.
    """
    # Extract keywords: "AWS::FSx::FileSystem" → ["fsx", "filesystem"]
    parts = resource_type.replace("::", " ").split()
    keywords = [p.lower() for p in parts if p.lower() != "aws"]

    candidates: list[str] = []
    seen: set[str] = set()

    all_gaps: list[tuple[str, str]] = []
    for g in parity_gaps.service_level:
        all_gaps.append((g.service, g.service))
    for g in parity_gaps.sub_service_level:
        all_gaps.append((g.service, f"{g.service} — {g.sub_service}"))
    for g in parity_gaps.feature_level:
        all_gaps.append((g.service, f"{g.service} — {g.feature}"))
    for g in parity_gaps.sku_level:
        all_gaps.append((g.service, f"{g.service} — {g.sku}"))

    for service_name, display_name in all_gaps:
        if display_name in seen:
            continue
        svc_lower = service_name.lower()
        for kw in keywords:
            if kw in svc_lower or svc_lower in kw:
                candidates.append(display_name)
                seen.add(display_name)
                break

    return candidates


# ---------------------------------------------------------------------------
# Classification result container
# ---------------------------------------------------------------------------

@dataclass
class ClassificationResult:
    """Output of :func:`classify_resources`."""

    classified_resources: list[ClassifiedResource] = field(default_factory=list)
    unmapped_resources: list[UnmappedResource] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Main classification entry point
# ---------------------------------------------------------------------------

def classify_resources(
    resources: list[DiscoveredResource],
    parity_gaps: ParityGaps,
) -> ClassificationResult:
    """Classify each resource as blocked / impacted / safe / review_needed.

    Implements the mapping execution flow:
      1. Service-level check (Level 1)
      2. Sub-service check (Level 2)
      3. Feature check (Level 3)
      4. SKU check (Level 4)
      5. If no gaps → SAFE

    Unmapped resources (CFN prefix not in any registry) are collected
    separately with candidate gaps for AI-assisted mapping.

    Parameters
    ----------
    resources:
        Enriched discovered resources.
    parity_gaps:
        Parity gaps from the parity analyzer.

    Returns
    -------
    ClassificationResult
        Classified resources and unmapped resources.
    """
    result = ClassificationResult()

    for resource in resources:
        cfn_prefix = _extract_cfn_prefix(resource.resource_type)

        # Check if this resource type is in any mapping registry
        is_mapped = (
            cfn_prefix in RESOURCE_TYPE_TO_SERVICE
            or cfn_prefix in RESOURCE_TYPE_TO_ENDPOINT
        )

        if not is_mapped:
            # Unmapped resource — collect for AI-assisted mapping
            candidates = _find_candidate_gaps(resource.resource_type, parity_gaps)
            unmapped = UnmappedResource(
                resource_id=resource.resource_id,
                resource_type=resource.resource_type,
                attributes=resource.attributes.configuration,
                candidate_gaps=candidates,
            )
            result.unmapped_resources.append(unmapped)

            # Still classify as review_needed if there are candidate gaps,
            # or safe if no gaps could possibly apply
            if candidates:
                status: ImpactStatus = "review_needed"
                reason = (
                    f"Resource type {resource.resource_type} is not in the "
                    f"deterministic mapping registry. {len(candidates)} "
                    f"candidate gap(s) found that may affect this resource."
                )
                result.classified_resources.append(
                    ClassifiedResource(
                        resource=resource,
                        status=status,
                        reason=reason,
                        remediation="Review candidate gaps and verify manually or via AI analysis.",
                    )
                )
            else:
                result.classified_resources.append(
                    ClassifiedResource(resource=resource, status="safe")
                )
            continue

        # --- Step 1: Service-level check ---
        svc_gap = _check_service_level(cfn_prefix, parity_gaps.service_level)
        if svc_gap is not None:
            result.classified_resources.append(
                ClassifiedResource(
                    resource=resource,
                    status="blocked",
                    reason=f"Service '{svc_gap.service}' is unavailable in the target region.",
                    remediation=f"Find an alternative to {svc_gap.service} or wait for regional availability.",
                    matching_gaps=[svc_gap.model_dump()],
                )
            )
            continue

        # --- Step 2: Sub-service check ---
        sub_gap = _check_sub_service_level(cfn_prefix, parity_gaps.sub_service_level)
        if sub_gap is not None:
            result.classified_resources.append(
                ClassifiedResource(
                    resource=resource,
                    status="blocked",
                    reason=(
                        f"Sub-service endpoint '{sub_gap.endpoint_key}' "
                        f"({sub_gap.sub_service}) is unavailable in the target region."
                    ),
                    remediation=f"Check if an alternative API endpoint exists for {sub_gap.service}.",
                    matching_gaps=[sub_gap.model_dump()],
                )
            )
            continue

        # --- Step 3: Feature check ---
        feat_gap, feat_rule = _check_feature_level(resource, parity_gaps.feature_level)
        if feat_gap is not None and feat_rule is not None:
            result.classified_resources.append(
                ClassifiedResource(
                    resource=resource,
                    status="blocked",
                    reason=(
                        f"Feature '{feat_gap.feature}' ({feat_gap.service}) "
                        f"is unavailable in the target region. "
                        f"Detected: {feat_rule.description}."
                    ),
                    remediation=(
                        f"Disable or replace the '{feat_gap.feature}' feature "
                        f"before migrating."
                    ),
                    matching_gaps=[feat_gap.model_dump()],
                )
            )
            continue

        # --- Step 4: SKU check ---
        sku_gap = _check_sku_level(resource, parity_gaps.sku_level)
        if sku_gap is not None:
            blocked_sku = sku_gap.instance_type or sku_gap.sku
            alternative = _suggest_alternative_sku(blocked_sku, parity_gaps.sku_level)
            remediation = (
                f"Instance type '{blocked_sku}' is unavailable in the target region."
            )
            if alternative:
                remediation += f" Consider migrating to '{alternative}'."
            else:
                remediation += " Check available instance types in the target region."

            result.classified_resources.append(
                ClassifiedResource(
                    resource=resource,
                    status="blocked",
                    reason=(
                        f"SKU '{blocked_sku}' ({sku_gap.service}) is unavailable "
                        f"in the target region."
                    ),
                    remediation=remediation,
                    matching_gaps=[sku_gap.model_dump()],
                )
            )
            continue

        # --- Step 5: No gaps matched → SAFE ---
        result.classified_resources.append(
            ClassifiedResource(resource=resource, status="safe")
        )

    logger.info(
        "Classification complete: %d resources — %d blocked, %d safe, "
        "%d review_needed, %d unmapped",
        len(resources),
        sum(1 for c in result.classified_resources if c.status == "blocked"),
        sum(1 for c in result.classified_resources if c.status == "safe"),
        sum(1 for c in result.classified_resources if c.status == "review_needed"),
        len(result.unmapped_resources),
    )

    return result
