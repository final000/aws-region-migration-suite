"""Parity Analyzer orchestration — main entry point.

Routes analysis through the appropriate detection layers based on
``check_level``, assembles the :class:`ParityResult` output with gaps
grouped by layer, summary counts, and stale overrides.
"""

from __future__ import annotations

import asyncio
import logging

from src.models.parity import (
    CrossValidationDiscrepancy,
    FeatureGap,
    ParityGaps,
    ParityResult,
    ParitySummary,
    ServiceGap,
    SkuGap,
    StaleEntry,
    SubServiceGap,
)
from src.tools.parity_analyzer.cross_validation import (
    merge_feature_gaps,
    merge_service_gaps,
)
from src.tools.parity_analyzer.layer0_knowledge import Layer0Result, detect_knowledge_gaps
from src.tools.parity_analyzer.layer1_ssm import detect_service_gaps
from src.tools.parity_analyzer.layer2_botocore import detect_sub_service_gaps
from src.tools.parity_analyzer.layer3_features import detect_feature_gaps
from src.tools.parity_analyzer.layer4_sku import detect_sku_gaps

logger = logging.getLogger(__name__)

# Maps check_level values to the set of layers that should execute.
# Layer 0 (Knowledge MCP) runs at all levels.
_LEVEL_LAYERS: dict[str, set[int]] = {
    "service": {0, 1},
    "feature": {0, 1, 2, 3},
    "sku": {0, 1, 2, 3, 4},
}


async def run_parity_analysis(
    source_region: str,
    target_region: str,
    check_level: str = "feature",
    services_filter: list[str] | None = None,
) -> ParityResult:
    """Run parity analysis at the requested depth and return a :class:`ParityResult`.

    Parameters
    ----------
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate.
    check_level:
        Detection depth — ``"service"`` (Layers 0+1), ``"feature"``
        (Layers 0-3), or ``"sku"`` (all 5 layers). Defaults to ``"feature"``.
    services_filter:
        Restrict analysis to these services. Pass ``None`` or an empty list
        to analyse all services in the source region.
    """
    # Normalise empty list to None so layer functions treat it as "all services"
    effective_filter = services_filter if services_filter else None

    layers = _LEVEL_LAYERS.get(check_level, _LEVEL_LAYERS["feature"])

    # ------------------------------------------------------------------
    # Step 0: Validate AWS credentials for layers that need them
    # ------------------------------------------------------------------
    # Layers 0 (Knowledge MCP) and 2 (botocore) don't need credentials.
    # Layers 1, 3, 4 call AWS APIs and require valid credentials.
    credential_error: str | None = None
    credential_dependent_layers = layers & {1, 3, 4}

    if credential_dependent_layers:
        from src.utils.validation import check_aws_credentials

        cred_check = await check_aws_credentials()
        if not cred_check.valid:
            credential_error = (
                f"{cred_check.error_message} "
                "Only Layer 0 (Knowledge MCP) and Layer 2 (botocore) results are included."
            )
            logger.warning("Credential check failed — skipping layers %s", credential_dependent_layers)
            # Remove credential-dependent layers
            layers = layers - credential_dependent_layers

    # Collect coroutines for the layers we need to run — all layers are
    # independent so we can execute them concurrently with asyncio.gather.
    service_gaps: list[ServiceGap] = []
    sub_service_gaps: list[SubServiceGap] = []
    feature_gaps: list[FeatureGap] = []
    sku_gaps: list[SkuGap] = []
    stale_overrides: list[StaleEntry] = []
    layer0_result: Layer0Result | None = None

    coros: dict[int, asyncio.Task] = {}

    if 0 in layers:
        coros[0] = detect_knowledge_gaps(source_region, target_region, effective_filter)
    if 1 in layers:
        coros[1] = detect_service_gaps(source_region, target_region, effective_filter)
    if 2 in layers:
        coros[2] = detect_sub_service_gaps(source_region, target_region, effective_filter)
    if 3 in layers:
        coros[3] = detect_feature_gaps(source_region, target_region, effective_filter)
    if 4 in layers:
        coros[4] = detect_sku_gaps(source_region, target_region, effective_filter)

    # Gather all concurrently
    keys = sorted(coros.keys())
    results = await asyncio.gather(*(coros[k] for k in keys))

    result_map = dict(zip(keys, results))

    if 0 in result_map:
        layer0_result = result_map[0]
    if 1 in result_map:
        service_gaps = result_map[1]
    if 2 in result_map:
        sub_service_gaps = result_map[2]
    if 3 in result_map:
        feature_gaps, stale_overrides = result_map[3]
    if 4 in result_map:
        sku_gaps = result_map[4]

    # Merge Layer 0 results with live API layers
    knowledge_mcp_unavailable = False
    cross_validation_discrepancies: list[CrossValidationDiscrepancy] = []

    if layer0_result is not None:
        knowledge_mcp_unavailable = layer0_result.knowledge_mcp_unavailable

        if not knowledge_mcp_unavailable:
            service_gaps, svc_discrepancies = merge_service_gaps(
                layer0_result.service_gaps, service_gaps
            )
            feature_gaps, feat_discrepancies = merge_feature_gaps(
                layer0_result.feature_gaps, feature_gaps
            )
            cross_validation_discrepancies = svc_discrepancies + feat_discrepancies

    # Build summary
    summary = ParitySummary(
        total_gaps=(
            len(service_gaps)
            + len(sub_service_gaps)
            + len(feature_gaps)
            + len(sku_gaps)
        ),
        by_severity={
            "service": len(service_gaps),
            "sub_service": len(sub_service_gaps),
            "feature": len(feature_gaps),
            "sku": len(sku_gaps),
        },
    )

    return ParityResult(
        source_region=source_region,
        target_region=target_region,
        check_level=check_level,
        gaps=ParityGaps(
            service_level=service_gaps,
            sub_service_level=sub_service_gaps,
            feature_level=feature_gaps,
            sku_level=sku_gaps,
        ),
        summary=summary,
        stale_overrides=stale_overrides,
        knowledge_mcp_unavailable=knowledge_mcp_unavailable,
        credential_error=credential_error,
        cross_validation_discrepancies=cross_validation_discrepancies,
    )

