"""3-tier discovery method selection for the Impact Assessor.

Determines the best available resource discovery strategy in the source
region by checking AWS Config, then Resource Explorer, then falling back
to direct service API calls.

Tier 1: AWS Config — broadest coverage (300+ resource types)
Tier 2: AWS Resource Explorer — good coverage (200+ resource types)
Tier 3: Direct API Fallback — limited coverage (56 resource types)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from src.models.inventory import DiscoveryMethod

logger = logging.getLogger(__name__)

_FALLBACK_COVERAGE_NOTICE = (
    "Resource discovery used the direct-api-fallback method, which covers "
    "56 resource types across 10 service categories. This may not cover all "
    "resource types that AWS Config or Resource Explorer tracks. Enable AWS "
    "Config or Resource Explorer for comprehensive resource discovery."
)


@dataclass(frozen=True)
class DiscoverySelection:
    """Result of the 3-tier discovery method selection."""

    discovery_method: DiscoveryMethod
    coverage_limitation_notice: Optional[str] = None


async def select_discovery_method(source_region: str) -> DiscoverySelection:
    """Determine the best resource discovery method for *source_region*.

    The function checks availability in order:

    1. **Tier 1 — AWS Config**: Calls
       ``config:DescribeConfigurationRecorderStatus``.  If at least one
       recorder is recording, returns ``"config-based"``.
    2. **Tier 2 — Resource Explorer**: Calls
       ``resource-explorer-2:ListIndexes``.  If at least one index exists,
       returns ``"resource-explorer"``.
    3. **Tier 3 — Direct API Fallback**: Returns
       ``"direct-api-fallback"`` with a ``coverage_limitation_notice``.

    All AWS API errors are caught and logged — the function never raises.
    If a tier's API call fails, it falls through to the next tier.
    """

    # --- Tier 1: AWS Config ---------------------------------------------------
    if (method := _check_config(source_region)) is not None:
        return method

    # --- Tier 2: Resource Explorer --------------------------------------------
    if (method := _check_resource_explorer(source_region)) is not None:
        return method

    # --- Tier 3: Direct API Fallback ------------------------------------------
    logger.info(
        "Neither AWS Config nor Resource Explorer available in %s; "
        "using direct-api-fallback",
        source_region,
    )
    return DiscoverySelection(
        discovery_method="direct-api-fallback",
        coverage_limitation_notice=_FALLBACK_COVERAGE_NOTICE,
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _check_config(region: str) -> Optional[DiscoverySelection]:
    """Return a config-based selection if AWS Config is recording, else None."""
    try:
        client = boto3.client("config", region_name=region)
        response = client.describe_configuration_recorder_status()
        recorders = response.get("ConfigurationRecordersStatus", [])
        if any(r.get("recording", False) for r in recorders):
            logger.info("AWS Config is enabled in %s — using config-based discovery", region)
            return DiscoverySelection(discovery_method="config-based")
        logger.info("AWS Config recorder(s) found but none recording in %s", region)
    except (ClientError, BotoCoreError) as exc:
        logger.warning("AWS Config check failed in %s: %s — falling through to Tier 2", region, exc)
    return None


def _check_resource_explorer(region: str) -> Optional[DiscoverySelection]:
    """Return a resource-explorer selection if an index exists, else None."""
    try:
        client = boto3.client("resource-explorer-2", region_name=region)
        response = client.list_indexes()
        indexes = response.get("Indexes", [])
        if indexes:
            logger.info(
                "Resource Explorer index found in %s — using resource-explorer discovery",
                region,
            )
            return DiscoverySelection(discovery_method="resource-explorer")
        logger.info("No Resource Explorer indexes found in %s", region)
    except (ClientError, BotoCoreError) as exc:
        logger.warning(
            "Resource Explorer check failed in %s: %s — falling through to Tier 3",
            region,
            exc,
        )
    return None
