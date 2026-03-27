"""Report Generator — assembles a consolidated migration readiness report.

Combines outputs from the Parity Analyzer, Impact Assessor, and AI
Enrichment Layer into a single ``ConsolidatedReport``.  Supports
audience-based filtering (executive, technical, both).

Cost Analysis section is omitted in v1 (``cost_data`` is always None).

Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 17.4
"""

from __future__ import annotations

import logging
from typing import Any

from src.ai.enrichment import enrich_report
from src.ai.validation import validate_enrichment
from src.models.inventory import ResourceInventoryResult
from src.models.parity import ParityResult
from src.models.report import (
    ConsolidatedReport,
    ReportAppendix,
    ReportSections,
)
from src.utils.validation import validate_audience

logger = logging.getLogger(__name__)

_LARGE_INVENTORY_THRESHOLD = 500


async def run_report_generation(
    source_region: str,
    target_region: str,
    cost_data: dict[str, Any] | None = None,
    parity_data: dict[str, Any] | None = None,
    impact_data: dict[str, Any] | None = None,
    audience: str = "both",
) -> ConsolidatedReport:
    """Produce a consolidated migration readiness report.

    Parameters
    ----------
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate.
    cost_data:
        Output from ``compare_region_costs``.  Always ``None`` in v1.
    parity_data:
        Output from ``analyze_service_parity`` (dict).  If ``None``,
        the Parity Analyzer runs automatically.
    impact_data:
        Output from ``assess_migration_impact`` (dict).  If ``None``,
        the Impact Assessor runs automatically.
    audience:
        Report detail level — ``"executive"``, ``"technical"``, or
        ``"both"`` (default).
    """
    validate_audience(audience)

    # ------------------------------------------------------------------
    # Step 1: Reconstruct or generate parity data
    # ------------------------------------------------------------------
    parity_result = await _resolve_parity(source_region, target_region, parity_data)

    # ------------------------------------------------------------------
    # Step 2: Reconstruct or generate impact data
    # ------------------------------------------------------------------
    inventory_result = await _resolve_impact(
        source_region, target_region, parity_result, impact_data,
    )

    # ------------------------------------------------------------------
    # Step 3: AI enrichment
    # ------------------------------------------------------------------
    enrichment = await enrich_report(parity_result, inventory_result, cost_data)

    # ------------------------------------------------------------------
    # Step 4: Validate executive summary against source data
    # ------------------------------------------------------------------
    validation_result = validate_enrichment(
        enrichment.executive_summary, parity_result, inventory_result,
    )
    validated_summary = validation_result.validated_text

    # ------------------------------------------------------------------
    # Step 5: Assemble report sections
    # ------------------------------------------------------------------
    sections = ReportSections(
        executive_summary=validated_summary,
        cost_analysis=None,  # v1: no cost data
        service_gap_analysis=parity_result,
        resource_impact=inventory_result,
        recommendations=enrichment.recommendations,
        migration_readiness=inventory_result.readiness if inventory_result else None,
    )

    # ------------------------------------------------------------------
    # Step 6: Appendix for large inventories
    # ------------------------------------------------------------------
    appendix: ReportAppendix | None = None
    if inventory_result and len(inventory_result.resources) > _LARGE_INVENTORY_THRESHOLD:
        appendix = ReportAppendix(
            detailed_resource_list=inventory_result.resources,
        )
        logger.info(
            "Large inventory (%d resources) — detailed list moved to appendix",
            len(inventory_result.resources),
        )

    # ------------------------------------------------------------------
    # Step 7: Build consolidated report
    # ------------------------------------------------------------------
    report = ConsolidatedReport(
        source_region=source_region,
        target_region=target_region,
        audience=audience,
        sections=sections,
        validation_log=validation_result.entries,
        appendix=appendix,
    )

    # ------------------------------------------------------------------
    # Step 8: Apply audience filtering
    # ------------------------------------------------------------------
    report = _apply_audience_filter(report, audience)

    logger.info(
        "Report generated for %s → %s (audience=%s)",
        source_region, target_region, audience,
    )
    return report


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _resolve_parity(
    source_region: str,
    target_region: str,
    parity_data: dict[str, Any] | None,
) -> ParityResult:
    """Reconstruct ``ParityResult`` from dict or run the Parity Analyzer."""
    if parity_data is not None:
        logger.info("Reconstructing ParityResult from provided dict")
        return ParityResult.model_validate(parity_data)

    logger.info("No parity data provided — running Parity Analyzer")
    from src.tools.parity_analyzer.analyzer import run_parity_analysis

    return await run_parity_analysis(
        source_region=source_region,
        target_region=target_region,
        check_level="feature",
    )


async def _resolve_impact(
    source_region: str,
    target_region: str,
    parity_result: ParityResult,
    impact_data: dict[str, Any] | None,
) -> ResourceInventoryResult:
    """Reconstruct ``ResourceInventoryResult`` from dict or run the Impact Assessor."""
    if impact_data is not None:
        logger.info("Reconstructing ResourceInventoryResult from provided dict")
        return ResourceInventoryResult.model_validate(impact_data)

    logger.info("No impact data provided — running Impact Assessor")
    from src.tools.impact_assessor.assessor import run_impact_assessment

    return await run_impact_assessment(
        source_region=source_region,
        target_region=target_region,
        parity_data=parity_result.model_dump(),
        include_dependencies=False,
    )


def _apply_audience_filter(
    report: ConsolidatedReport,
    audience: str,
) -> ConsolidatedReport:
    """Filter report sections based on audience type.

    - ``"executive"``: Keep executive_summary, migration_readiness,
      recommendations.  Clear service_gap_analysis and resource_impact
      detail.  Remove appendix.
    - ``"technical"``: Keep all detail sections.  Executive summary is
      still included but readiness is the primary focus alongside
      per-resource detail.
    - ``"both"``: No filtering — all sections at full detail.
    """
    if audience == "both":
        return report

    if audience == "executive":
        filtered_sections = report.sections.model_copy(update={
            "service_gap_analysis": None,
            "resource_impact": None,
        })
        return report.model_copy(update={
            "sections": filtered_sections,
            "appendix": None,
        })

    # "technical" — keep everything (same as "both" but audience label differs)
    return report
