"""Layer 1 — SSM-based service-level parity detection.

Queries the SSM Parameter Store public namespace
``/aws/service/global-infrastructure/regions/{region}/services``
for both source and target regions, computes the set difference,
and returns a list of :class:`ServiceGap` objects for every service
present in the source but absent from the target.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import TYPE_CHECKING

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.parity import ServiceGap

if TYPE_CHECKING:
    from mypy_boto3_ssm import SSMClient

logger = logging.getLogger(__name__)

_SSM_PATH_TEMPLATE = "/aws/service/global-infrastructure/regions/{region}/services"


def _list_services_for_region(region: str) -> set[str]:
    """Synchronously paginate SSM to collect all service names for *region*."""
    client: SSMClient = boto3.client("ssm", region_name="us-east-1")
    path = _SSM_PATH_TEMPLATE.format(region=region)
    services: set[str] = set()
    next_token: str | None = None

    try:
        while True:
            kwargs: dict = {"Path": path, "Recursive": False}
            if next_token:
                kwargs["NextToken"] = next_token

            response = client.get_parameters_by_path(**kwargs)

            for param in response.get("Parameters", []):
                # The parameter Value is the service name (e.g. "ec2")
                value = param.get("Value", "")
                if value:
                    services.add(value)

            next_token = response.get("NextToken")
            if not next_token:
                break
    except (ClientError, BotoCoreError) as exc:
        logger.error("Failed to list services for region %s: %s", region, exc)

    return services


async def detect_service_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
) -> list[ServiceGap]:
    """Return service-level gaps: services in *source_region* missing from *target_region*.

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
    list[ServiceGap]
        Each gap carries ``layer="service"`` and
        ``confidence="verified via live AWS API"``.
    """
    loop = asyncio.get_running_loop()

    # Run both boto3 calls concurrently in the default thread executor
    source_future = loop.run_in_executor(
        None, partial(_list_services_for_region, source_region)
    )
    target_future = loop.run_in_executor(
        None, partial(_list_services_for_region, target_region)
    )

    source_services, target_services = await asyncio.gather(
        source_future, target_future
    )

    missing = source_services - target_services

    if services_filter is not None:
        filter_set = set(services_filter)
        missing = missing & filter_set

    return sorted(
        [ServiceGap(service=svc) for svc in missing],
        key=lambda g: g.service,
    )
