"""Impact Assessor orchestration — main entry point.

Wires the full pipeline:
  discovery → enrichment → classification → dependencies → readiness → output

If ``parity_data`` is omitted, the Parity Analyzer runs automatically.
"""

from __future__ import annotations

import logging
from typing import Any

from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    MigrationReadinessResult,
    ResourceInventoryResult,
)
from src.models.parity import ParityGaps, ParityResult
from src.tools.impact_assessor.classifier import classify_resources
from src.tools.impact_assessor.dependencies import analyze_dependencies
from src.tools.impact_assessor.discovery import select_discovery_method
from src.tools.impact_assessor.enrichment import enrich_resources
from src.tools.impact_assessor.fallback_discovery import discover_resources_via_fallback
from src.tools.impact_assessor.inventory_utils import build_inventory_summary, is_large_inventory
from src.tools.impact_assessor.readiness import calculate_readiness
from src.tools.impact_assessor.resource_explorer_discovery import discover_resources_via_explorer

logger = logging.getLogger(__name__)


def _parse_parity_data(parity_data: dict[str, Any]) -> ParityResult:
    """Parse a raw dict (from MCP JSON) back into a :class:`ParityResult`."""
    return ParityResult.model_validate(parity_data)


def _extract_filters(
    resource_filters: dict[str, Any] | None,
) -> tuple[dict[str, str] | None, list[str] | None, list[str] | None]:
    """Extract tag, service, and exclude filters from the resource_filters dict.

    Returns (tag_filters, service_filters, exclude_resource_types).
    """
    if not resource_filters:
        return None, None, None

    tags = resource_filters.get("tags") or None
    services = resource_filters.get("services") or None
    exclude = resource_filters.get("exclude_resource_types") or None
    return tags, services, exclude


async def run_impact_assessment(
    source_region: str,
    target_region: str,
    parity_data: dict[str, Any] | None = None,
    resource_filters: dict[str, Any] | None = None,
    include_dependencies: bool = False,
) -> ResourceInventoryResult:
    """Run the full impact assessment pipeline.

    Parameters
    ----------
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate.
    parity_data:
        Output from ``analyze_service_parity``.  If ``None``, the Parity
        Analyzer runs automatically at ``check_level="feature"``.
    resource_filters:
        Optional dict with keys ``tags``, ``services``,
        ``exclude_resource_types``.
    include_dependencies:
        Analyse cross-resource dependencies (IAM policy scanning, VPC
        peering, replication checks).  Defaults to ``False`` as it can
        be slow on large accounts.  Set to ``True`` for thorough analysis.

    Returns
    -------
    ResourceInventoryResult
        Classified resources with readiness score.
    """

    # ------------------------------------------------------------------
    # Step 0: Validate AWS credentials
    # ------------------------------------------------------------------
    from src.utils.validation import check_aws_credentials

    cred_check = await check_aws_credentials()
    if not cred_check.valid:
        logger.error("AWS credential check failed: %s", cred_check.error_message)
        return ResourceInventoryResult(
            source_region=source_region,
            target_region=target_region,
            discovery_method="direct-api-fallback",
            credential_error=cred_check.error_message,
            resources=[],
            readiness=MigrationReadinessResult(
                score=0.0,
                assessment="not_ready",
                summary={
                    "total_resources": 0,
                    "blocked": 0,
                    "impacted": 0,
                    "safe": 0,
                    "review_needed": 0,
                },
            ),
        )

    logger.info(
        "AWS credentials valid — account %s (%s)",
        cred_check.account_id,
        cred_check.arn,
    )

    # ------------------------------------------------------------------
    # Step 1: Obtain parity data
    # ------------------------------------------------------------------
    parity_result: ParityResult
    if parity_data is not None:
        logger.info("Using provided parity data")
        try:
            parity_result = _parse_parity_data(parity_data)
        except Exception:
            logger.exception("Failed to parse provided parity_data — running Parity Analyzer")
            parity_result = await _run_parity_analyzer(source_region, target_region)
    else:
        logger.info("No parity data provided — running Parity Analyzer automatically")
        parity_result = await _run_parity_analyzer(source_region, target_region)

    parity_gaps: ParityGaps = parity_result.gaps

    # ------------------------------------------------------------------
    # Step 2: Discover resources
    # ------------------------------------------------------------------
    tag_filters, service_filters, exclude_types = _extract_filters(resource_filters)

    discovery = await select_discovery_method(source_region)
    discovery_method = discovery.discovery_method
    coverage_notice = discovery.coverage_limitation_notice

    logger.info("Discovery method: %s", discovery_method)

    resources: list[DiscoveredResource] = []
    try:
        resources = await _discover_resources(
            discovery_method=discovery_method,
            source_region=source_region,
            tag_filters=tag_filters,
            service_filters=service_filters,
            exclude_types=exclude_types,
        )
    except Exception:
        logger.exception("Resource discovery failed")

    logger.info("Discovered %d resources", len(resources))

    # ------------------------------------------------------------------
    # Step 3: Enrich resources
    # ------------------------------------------------------------------
    try:
        resources = await enrich_resources(resources, parity_gaps, source_region)
    except Exception:
        logger.exception("Resource enrichment failed — continuing with unenriched resources")

    # ------------------------------------------------------------------
    # Step 3b: Targeted SKU check for discovered instance types
    # ------------------------------------------------------------------
    # Instead of running the full Layer 4 (which enumerates ALL instance
    # types and is very slow for large regions), we check only the specific
    # instance types found in discovered resources against the target region.
    # This also enriches EC2/RDS resources with instance types if needed.
    try:
        sku_gaps, resources = await _targeted_sku_check(resources, source_region, target_region)
        if sku_gaps:
            logger.info("Targeted SKU check found %d gaps", len(sku_gaps))
            parity_gaps = parity_gaps.model_copy(update={
                "sku_level": parity_gaps.sku_level + sku_gaps,
            })
    except Exception:
        logger.exception("Targeted SKU check failed — continuing without SKU gaps")

    # ------------------------------------------------------------------
    # Step 4: Classify resources
    # ------------------------------------------------------------------
    classification = classify_resources(resources, parity_gaps)
    classified: list[ClassifiedResource] = classification.classified_resources

    # ------------------------------------------------------------------
    # Step 5: Dependency analysis (optional)
    # ------------------------------------------------------------------
    if include_dependencies:
        try:
            deps = await analyze_dependencies(resources, source_region, target_region)
            if deps:
                logger.info("Found %d dependencies", len(deps))
                # Attach dependencies to the first classified resource as a
                # top-level list; individual resource-level attachment is done
                # inside analyze_dependencies for resource-specific deps.
                # Here we store account-wide deps (VPC peering, IAM, etc.)
                for cr in classified:
                    rid = cr.resource.resource_id
                    matching = [d for d in deps if d.related_resource_id == rid]
                    if matching:
                        cr.dependencies = matching
        except Exception:
            logger.exception("Dependency analysis failed — continuing without dependencies")

    # ------------------------------------------------------------------
    # Step 6: Calculate readiness score
    # ------------------------------------------------------------------
    readiness: MigrationReadinessResult = calculate_readiness(classified)

    # ------------------------------------------------------------------
    # Step 7: Large inventory summary (if needed)
    # ------------------------------------------------------------------
    if is_large_inventory(len(classified)):
        summary = build_inventory_summary(classified)
        logger.info(
            "Large inventory (%d resources) — summary: %s",
            len(classified),
            {k: v for k, v in summary.items() if k != "top_blocked" and k != "top_impacted"},
        )

    # ------------------------------------------------------------------
    # Step 8: Assemble output
    # ------------------------------------------------------------------
    return ResourceInventoryResult(
        source_region=source_region,
        target_region=target_region,
        discovery_method=discovery_method,
        coverage_limitation_notice=coverage_notice,
        account_id=cred_check.account_id,
        resources=classified,
        readiness=readiness,
    )



async def _targeted_sku_check(
    resources: list[DiscoveredResource],
    source_region: str,
    target_region: str,
) -> tuple[list, list[DiscoveredResource]]:
    """Check only the specific instance types used by discovered resources.

    Enriches EC2/RDS resources to get instance types if not already
    populated, then queries the target region for just those types.

    Returns (sku_gaps, updated_resources) — resources are updated with
    instance types from enrichment.
    """
    import asyncio

    import boto3
    from botocore.exceptions import BotoCoreError, ClientError

    from src.models.parity import SkuGap
    from src.tools.impact_assessor.enrichment import (
        _enrich_ec2_instance,
        _enrich_rds_cluster,
        _enrich_rds_instance,
    )

    ec2_types: set[str] = set()
    rds_types: set[str] = set()
    updated: list[DiscoveredResource] = []

    for r in resources:
        itype = r.attributes.instance_type
        if not itype:
            itype = (
                r.attributes.configuration.get("InstanceType")
                or r.attributes.configuration.get("DBInstanceClass")
            )

        # Enrich if needed
        if not itype and r.resource_type == "AWS::EC2::Instance":
            try:
                attrs = _enrich_ec2_instance(r, source_region)
                itype = attrs.instance_type
                r = r.model_copy(update={"attributes": attrs})
            except Exception:
                pass
        elif not itype and r.resource_type == "AWS::RDS::DBInstance":
            try:
                attrs = _enrich_rds_instance(r, source_region)
                itype = attrs.instance_type
                r = r.model_copy(update={"attributes": attrs})
            except Exception:
                pass
        elif not itype and r.resource_type == "AWS::RDS::DBCluster":
            try:
                attrs = _enrich_rds_cluster(r, source_region)
                itype = attrs.instance_type
                r = r.model_copy(update={"attributes": attrs})
            except Exception:
                pass

        updated.append(r)

        if not itype:
            continue
        if r.resource_type.startswith("AWS::EC2"):
            ec2_types.add(itype)
        elif r.resource_type.startswith("AWS::RDS"):
            rds_types.add(itype)

    if not ec2_types and not rds_types:
        return [], updated

    logger.info(
        "Targeted SKU check: %d EC2 types %s, %d RDS types %s",
        len(ec2_types), sorted(ec2_types),
        len(rds_types), sorted(rds_types),
    )

    def _check_ec2_sync() -> list[SkuGap]:
        if not ec2_types:
            return []
        try:
            client = boto3.client("ec2", region_name=target_region)
            resp = client.describe_instance_type_offerings(
                LocationType="region",
                Filters=[{"Name": "instance-type", "Values": list(ec2_types)}],
            )
            available = {o["InstanceType"] for o in resp["InstanceTypeOfferings"]}
            missing = ec2_types - available
            return [SkuGap(service="EC2", sku=t, instance_type=t) for t in sorted(missing)]
        except (ClientError, BotoCoreError) as exc:
            logger.warning("EC2 targeted SKU check failed: %s", exc)
            return []

    def _check_rds_sync() -> list[SkuGap]:
        if not rds_types:
            return []
        try:
            client = boto3.client("rds", region_name=target_region)
            available: set[str] = set()
            for engine in ["mysql", "postgres", "aurora-mysql", "aurora-postgresql"]:
                try:
                    paginator = client.get_paginator("describe_orderable_db_instance_options")
                    for page in paginator.paginate(Engine=engine):
                        for opt in page["OrderableDBInstanceOptions"]:
                            available.add(opt["DBInstanceClass"])
                except (ClientError, BotoCoreError):
                    pass
            missing = rds_types - available
            return [SkuGap(service="RDS", sku=t, instance_type=t) for t in sorted(missing)]
        except (ClientError, BotoCoreError) as exc:
            logger.warning("RDS targeted SKU check failed: %s", exc)
            return []

    loop = asyncio.get_running_loop()
    ec2_gaps, rds_gaps = await asyncio.gather(
        loop.run_in_executor(None, _check_ec2_sync),
        loop.run_in_executor(None, _check_rds_sync),
    )
    return ec2_gaps + rds_gaps, updated





async def _run_parity_analyzer(
    source_region: str,
    target_region: str,
) -> ParityResult:
    """Run the Parity Analyzer at feature level, then add targeted SKU checks.

    Running full SKU-level analysis (Layer 4) is too slow for large regions
    because it enumerates ALL instance types via the Pricing API.  Instead,
    we run at feature level (Layers 0-3) and then do a targeted SKU check
    only for instance types actually used by discovered resources — this
    happens during classification via the enrichment step.
    """
    from src.tools.parity_analyzer.analyzer import run_parity_analysis

    return await run_parity_analysis(
        source_region=source_region,
        target_region=target_region,
        check_level="feature",
    )


async def _discover_resources(
    discovery_method: str,
    source_region: str,
    tag_filters: dict[str, str] | None,
    service_filters: list[str] | None,
    exclude_types: list[str] | None,
) -> list[DiscoveredResource]:
    """Route to the appropriate discovery function based on method.

    For ``"config-based"`` discovery (not yet implemented), falls back to
    Resource Explorer or direct-api-fallback with a warning.
    """
    if discovery_method == "resource-explorer":
        return await discover_resources_via_explorer(
            source_region,
            tag_filters=tag_filters,
            service_filters=service_filters,
            exclude_resource_types=exclude_types,
        )

    if discovery_method == "config-based":
        # Config-based discovery not yet implemented — fall through
        logger.warning(
            "Config-based discovery not yet implemented; "
            "falling back to resource-explorer or direct-api-fallback"
        )
        try:
            return await discover_resources_via_explorer(
                source_region,
                tag_filters=tag_filters,
                service_filters=service_filters,
                exclude_resource_types=exclude_types,
            )
        except Exception:
            logger.warning(
                "Resource Explorer fallback also failed; using direct-api-fallback"
            )

    # direct-api-fallback (or final fallback from config-based)
    return await discover_resources_via_fallback(
        source_region,
        tag_filters=tag_filters,
        service_filters=service_filters,
        exclude_resource_types=exclude_types,
    )
