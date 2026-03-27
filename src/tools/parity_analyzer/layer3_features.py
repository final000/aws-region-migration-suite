"""Layer 3 — feature-level parity detection.

Runs service-specific API probes from a configurable registry against
the target region, and supplements results with curated entries from
``feature_overrides.yaml``.  Returns :class:`FeatureGap` objects for
features present in the source but absent from the target.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any

import boto3

from src.models.parity import FeatureGap, StaleEntry
from src.tools.parity_analyzer.overrides import (
    FeatureOverrideEntry,
    get_stale_entries,
    load_feature_overrides,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Feature check registry — service-specific API probes
# ---------------------------------------------------------------------------

FEATURE_CHECKS: list[dict[str, Any]] = [
    {
        "service": "RDS",
        "feature": "Aurora Serverless v2",
        "check": {
            "client": "rds",
            "method": "describe_orderable_db_instance_options",
            "params": {"Engine": "aurora-mysql", "DBInstanceClass": "db.serverless"},
            "available_if": "len(response['OrderableDBInstanceOptions']) > 0",
        },
    },
    {
        "service": "ECS",
        "feature": "Fargate",
        "check": {
            "client": "ecs",
            "method": "describe_capacity_providers",
            "params": {"capacityProviders": ["FARGATE"]},
            "available_if": "len(response['capacityProviders']) > 0",
        },
    },
    # SnapStart is curated in feature_overrides.yaml — no reliable API probe exists.
    # Lambda ESM source types (MSK, Self-Managed Kafka, DocumentDB) are
    # curated in feature_overrides.yaml — the API probe technique
    # (CreateEventSourceMapping with fake ARNs) is unreliable because
    # AccessDeniedException fires before the service validates source
    # type support, making results ambiguous.
]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _run_feature_check(
    check_entry: dict[str, Any],
    region: str,
) -> bool:
    """Execute a single feature probe against *region*.

    Returns ``True`` when the feature is available, ``False`` otherwise.
    Any exception (e.g. service not available in region) is treated as
    the feature being unavailable.
    """
    check = check_entry["check"]

    # Standard method-based check
    try:
        client = boto3.client(check["client"], region_name=region)
        method = getattr(client, check["method"])
        response = method(**check["params"])
        # Evaluate the availability expression with `response` in scope
        return bool(eval(check["available_if"], {"response": response, "len": len}))  # noqa: S307
    except Exception:
        logger.debug(
            "Feature check failed for %s/%s in %s — treating as unavailable",
            check_entry["service"],
            check_entry["feature"],
            region,
        )
        return False


def _detect_api_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[FeatureGap]:
    """Run all registry checks and return gaps (synchronous)."""
    gaps: list[FeatureGap] = []

    checks = FEATURE_CHECKS
    if services_filter is not None:
        filter_set = {s.lower() for s in services_filter}
        checks = [c for c in checks if c["service"].lower() in filter_set]

    for entry in checks:
        available_in_source = _run_feature_check(entry, source_region)
        if not available_in_source:
            # Feature not in source — no gap to report
            continue

        available_in_target = _run_feature_check(entry, target_region)
        if not available_in_target:
            gaps.append(
                FeatureGap(
                    service=entry["service"],
                    feature=entry["feature"],
                    detection_method="api_call",
                    confidence="verified via live AWS API",
                )
            )

    return gaps


def _detect_curated_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> tuple[list[FeatureGap], list[StaleEntry]]:
    """Check curated overrides and return (gaps, stale_entries)."""
    overrides: list[FeatureOverrideEntry] = load_feature_overrides()

    if services_filter is not None:
        filter_set = {s.lower() for s in services_filter}
        overrides = [o for o in overrides if o.service.lower() in filter_set]

    gaps: list[FeatureGap] = []
    for entry in overrides:
        source_has = source_region in entry.available_regions
        target_has = target_region in entry.available_regions
        if source_has and not target_has:
            gaps.append(
                FeatureGap(
                    service=entry.service,
                    feature=entry.feature,
                    detection_method="curated",
                    confidence="curated data",
                    last_verified=entry.last_verified,
                    is_stale=entry.is_stale,
                )
            )

    stale = get_stale_entries(overrides)
    return gaps, stale


# ---------------------------------------------------------------------------
# Public async entry point
# ---------------------------------------------------------------------------


async def detect_feature_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> tuple[list[FeatureGap], list[StaleEntry]]:
    """Return ``(feature_gaps, stale_overrides)`` for the given region pair.

    Combines API-based probes (from the feature check registry) with
    curated entries from ``feature_overrides.yaml``.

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
    tuple[list[FeatureGap], list[StaleEntry]]
        A tuple of feature-level gaps and any stale override entries.
    """
    loop = asyncio.get_running_loop()

    api_gaps = await loop.run_in_executor(
        None,
        partial(_detect_api_gaps, source_region, target_region, services_filter),
    )

    curated_gaps, stale_entries = await loop.run_in_executor(
        None,
        partial(_detect_curated_gaps, source_region, target_region, services_filter),
    )

    all_gaps = sorted(api_gaps + curated_gaps, key=lambda g: (g.service, g.feature))
    return all_gaps, stale_entries
