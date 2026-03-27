"""Large inventory handling utilities.

When the resource inventory exceeds 500 resources, the Impact Assessor
processes resources in batches and produces a summary (counts by
classification, grouped by service) suitable for the AI Enrichment Layer.
The full detailed resource list is stored as an appendix artifact rather
than inline in the AI-generated narrative.
"""

from __future__ import annotations

import logging
from typing import Any

from src.models.inventory import ClassifiedResource

logger = logging.getLogger(__name__)

LARGE_INVENTORY_THRESHOLD = 500
BATCH_SIZE = 500


def is_large_inventory(count: int) -> bool:
    """Return True if the inventory exceeds the large-inventory threshold."""
    return count > LARGE_INVENTORY_THRESHOLD


def build_inventory_summary(
    classified_resources: list[ClassifiedResource],
) -> dict[str, Any]:
    """Build a compact summary of classified resources for the AI layer.

    Returns a dict with:
    - total_resources: int
    - by_status: {blocked: int, impacted: int, safe: int, review_needed: int}
    - by_service: {service_name: {blocked: int, impacted: int, safe: int, review_needed: int}}
    - top_blocked: list of up to 10 blocked resource summaries
    - top_impacted: list of up to 10 impacted resource summaries
    """
    by_status: dict[str, int] = {
        "blocked": 0,
        "impacted": 0,
        "safe": 0,
        "review_needed": 0,
    }
    by_service: dict[str, dict[str, int]] = {}
    blocked_resources: list[dict[str, str]] = []
    impacted_resources: list[dict[str, str]] = []

    for cr in classified_resources:
        status = cr.status
        by_status[status] = by_status.get(status, 0) + 1

        svc = cr.resource.service
        if svc not in by_service:
            by_service[svc] = {"blocked": 0, "impacted": 0, "safe": 0, "review_needed": 0}
        by_service[svc][status] = by_service[svc].get(status, 0) + 1

        if status == "blocked" and len(blocked_resources) < 10:
            blocked_resources.append({
                "resource_id": cr.resource.resource_id,
                "resource_type": cr.resource.resource_type,
                "reason": cr.reason or "",
            })
        elif status == "impacted" and len(impacted_resources) < 10:
            impacted_resources.append({
                "resource_id": cr.resource.resource_id,
                "resource_type": cr.resource.resource_type,
                "reason": cr.reason or "",
            })

    return {
        "total_resources": len(classified_resources),
        "by_status": by_status,
        "by_service": by_service,
        "top_blocked": blocked_resources,
        "top_impacted": impacted_resources,
        "is_large_inventory": is_large_inventory(len(classified_resources)),
    }


def batch_resources(
    resources: list,
    batch_size: int = BATCH_SIZE,
) -> list[list]:
    """Split a list of resources into batches of *batch_size*."""
    return [
        resources[i : i + batch_size]
        for i in range(0, len(resources), batch_size)
    ]
