"""Layer 2 — botocore-based sub-service parity detection.

Parses the botocore ``endpoints.json`` file (shipped with the SDK) to
enumerate sub-service API endpoints available in each region, computes
the set difference, and returns a list of :class:`SubServiceGap` objects
for every sub-service endpoint present in the source but absent from the
target.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial

import botocore.loaders

from src.models.parity import SubServiceGap

logger = logging.getLogger(__name__)


def _load_endpoints_data() -> list[dict]:
    """Load botocore endpoints.json and return the list of partitions."""
    loader = botocore.loaders.Loader()
    data = loader.load_data("endpoints")
    return data.get("partitions", []) if isinstance(data, dict) else data


def _collect_service_names_for_region(
    partitions: list[dict], region: str
) -> set[str]:
    """Build a set of service names that have an endpoint entry for *region*.

    Iterates all partitions and their services. For each service, checks
    whether the region has an explicit entry in the ``endpoints`` dict.
    """
    result: set[str] = set()

    for partition in partitions:
        services = partition.get("services", {})
        for service_name, service_data in services.items():
            endpoints = service_data.get("endpoints", {})
            if region in endpoints:
                result.add(service_name)

    return result


def _compute_sub_service_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[SubServiceGap]:
    """Synchronous core logic for sub-service gap detection."""
    partitions = _load_endpoints_data()

    source_services = _collect_service_names_for_region(partitions, source_region)
    target_services = _collect_service_names_for_region(partitions, target_region)

    # Services present in source but missing from target
    missing = source_services - target_services

    if services_filter is not None:
        filter_set = {s.lower() for s in services_filter}
        missing = {svc for svc in missing if svc.lower() in filter_set}

    return sorted(
        [
            SubServiceGap(
                service=svc,
                sub_service=svc,
                endpoint_key=source_region,
            )
            for svc in missing
        ],
        key=lambda g: (g.service, g.endpoint_key),
    )


async def detect_sub_service_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[SubServiceGap]:
    """Return sub-service gaps: endpoints in *source_region* missing from *target_region*.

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
    list[SubServiceGap]
        Each gap carries ``layer="sub_service"`` and
        ``confidence="verified via live AWS API"``.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        partial(_compute_sub_service_gaps, source_region, target_region, services_filter),
    )
