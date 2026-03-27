"""Layer 4 — SKU-level parity detection.

Queries AWS APIs to compare instance type and SKU availability between
regions.  For each supported service category (EC2, RDS, ElastiCache),
fetches the set of available instance types / SKUs in both the source
and target regions, computes the set difference, and returns a list of
:class:`SkuGap` objects for every SKU present in the source but absent
from the target.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.parity import SkuGap

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Per-service SKU fetch functions
# ---------------------------------------------------------------------------


def _get_ec2_instance_types(region: str) -> set[str]:
    """Return the set of EC2 instance types offered in *region*."""
    client = boto3.client("ec2", region_name=region)
    instance_types: set[str] = set()
    paginator = client.get_paginator("describe_instance_type_offerings")
    for page in paginator.paginate(LocationType="region"):
        for offering in page["InstanceTypeOfferings"]:
            instance_types.add(offering["InstanceType"])
    return instance_types


def _get_rds_instance_classes(region: str) -> set[str]:
    """Return the set of RDS instance classes offered in *region*."""
    client = boto3.client("rds", region_name=region)
    classes: set[str] = set()
    paginator = client.get_paginator("describe_orderable_db_instance_options")
    for page in paginator.paginate(Engine="mysql"):
        for opt in page["OrderableDBInstanceOptions"]:
            classes.add(opt["DBInstanceClass"])
    return classes


def _get_elasticache_node_types(region: str) -> set[str]:
    """Return the set of ElastiCache node types offered in *region*."""
    client = boto3.client("elasticache", region_name=region)
    node_types: set[str] = set()
    paginator = client.get_paginator("describe_reserved_cache_nodes_offerings")
    for page in paginator.paginate():
        for offering in page["ReservedCacheNodesOfferings"]:
            node_types.add(offering["CacheNodeType"])
    return node_types


# ---------------------------------------------------------------------------
# SKU check registry
# ---------------------------------------------------------------------------

SKU_CHECKS: list[dict[str, Any]] = [
    {"service": "EC2", "fetch_fn_name": "_get_ec2_instance_types", "sku_label": "instance_type"},
    {"service": "RDS", "fetch_fn_name": "_get_rds_instance_classes", "sku_label": "instance_class"},
    {"service": "ElastiCache", "fetch_fn_name": "_get_elasticache_node_types", "sku_label": "node_type"},
]

# Map of fetch function names to actual callables — allows patching in tests.
_FETCH_FNS: dict[str, Callable[[str], set[str]]] = {
    "_get_ec2_instance_types": _get_ec2_instance_types,
    "_get_rds_instance_classes": _get_rds_instance_classes,
    "_get_elasticache_node_types": _get_elasticache_node_types,
}


# ---------------------------------------------------------------------------
# Core synchronous logic
# ---------------------------------------------------------------------------


def _compute_sku_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[SkuGap]:
    """Synchronous core logic for SKU gap detection."""
    checks = SKU_CHECKS
    if services_filter is not None:
        filter_set = {s.lower() for s in services_filter}
        checks = [c for c in checks if c["service"].lower() in filter_set]

    gaps: list[SkuGap] = []

    import src.tools.parity_analyzer.layer4_sku as _self_mod

    for check in checks:
        service = check["service"]
        fetch_fn: Callable[[str], set[str]] = getattr(
            _self_mod, check["fetch_fn_name"]
        )

        try:
            source_skus = fetch_fn(source_region)
        except (ClientError, BotoCoreError, Exception) as exc:
            logger.warning(
                "Failed to fetch %s SKUs for source region %s: %s",
                service,
                source_region,
                exc,
            )
            continue

        try:
            target_skus = fetch_fn(target_region)
        except (ClientError, BotoCoreError, Exception) as exc:
            logger.warning(
                "Failed to fetch %s SKUs for target region %s: %s",
                service,
                target_region,
                exc,
            )
            continue

        missing = source_skus - target_skus
        for sku in missing:
            gaps.append(
                SkuGap(
                    service=service,
                    sku=sku,
                    instance_type=sku,
                )
            )

    return sorted(gaps, key=lambda g: (g.service, g.sku))


# ---------------------------------------------------------------------------
# Public async entry point
# ---------------------------------------------------------------------------


async def detect_sku_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[SkuGap]:
    """Return SKU-level gaps: instance types in *source_region* missing from *target_region*.

    Parameters
    ----------
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate.
    services_filter:
        When provided, only report gaps for services in this list.

    Returns
    -------
    list[SkuGap]
        Each gap carries ``layer="sku"`` and
        ``confidence="verified via live AWS API"``.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        partial(_compute_sku_gaps, source_region, target_region, services_filter),
    )
