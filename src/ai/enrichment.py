"""AI Enrichment Layer — deterministic plain-language text generation.

Generates narratives, recommendations, and executive summaries from
structured Parity Analyzer and Impact Assessor outputs.  This module
does **not** call an LLM — it uses templates and string formatting to
produce human-readable text that is verifiable against source data.

Future improvement: Replace the template-based generation with actual
LLM calls for richer, more contextual narratives. The validation layer
in ``src/ai/validation.py`` is already built to catch LLM contradictions
against source data — no changes needed there when switching to LLM.

Constraints (Requirement 18.3):
  - SHALL NOT perform cost calculations.
  - SHALL NOT assert service availability.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

from src.models.inventory import (
    ClassifiedResource,
    ResourceInventoryResult,
)
from src.models.parity import (
    FeatureGap,
    ParityResult,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)
from src.models.report import Recommendation

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# EnrichmentResult model
# ---------------------------------------------------------------------------

class EnrichmentResult(BaseModel):
    """Structured output of the AI Enrichment Layer."""

    parity_explanation: str = ""
    impact_explanation: str = ""
    recommendations: list[Recommendation] = Field(default_factory=list)
    executive_summary: str = ""


# ---------------------------------------------------------------------------
# Severity helpers
# ---------------------------------------------------------------------------

_SEVERITY_LABELS: dict[str, str] = {
    "service": "Service-level (critical)",
    "sub_service": "Sub-service-level (high)",
    "feature": "Feature-level (medium)",
    "sku": "SKU-level (low)",
}

_SEVERITY_ORDER: list[str] = ["service", "sub_service", "feature", "sku"]


# ---------------------------------------------------------------------------
# 1. explain_parity_gaps
# ---------------------------------------------------------------------------

def explain_parity_gaps(parity_result: ParityResult) -> str:
    """Generate a plain-language explanation of parity gaps grouped by severity.

    Validates: Requirement 17.1
    """
    total = parity_result.summary.total_gaps
    if total == 0:
        return (
            f"No parity gaps were detected between {parity_result.source_region} "
            f"and {parity_result.target_region}. All analysed services, features, "
            "and SKUs appear to be available in the target region."
        )

    lines: list[str] = [
        f"Parity analysis between {parity_result.source_region} and "
        f"{parity_result.target_region} found {total} gap(s):\n",
    ]

    gaps = parity_result.gaps

    # Service-level
    if gaps.service_level:
        lines.append(f"**Service-level gaps ({len(gaps.service_level)})** — "
                      "these services are entirely unavailable in the target region:")
        for g in gaps.service_level:
            lines.append(f"  - {g.service} (confidence: {g.confidence})")
        lines.append("")

    # Sub-service-level
    if gaps.sub_service_level:
        lines.append(f"**Sub-service gaps ({len(gaps.sub_service_level)})** — "
                      "specific API endpoints missing in the target region:")
        for g in gaps.sub_service_level:
            lines.append(f"  - {g.service} / {g.sub_service} (confidence: {g.confidence})")
        lines.append("")

    # Feature-level
    if gaps.feature_level:
        lines.append(f"**Feature-level gaps ({len(gaps.feature_level)})** — "
                      "features within available services that are missing:")
        for g in gaps.feature_level:
            lines.append(f"  - {g.service}: {g.feature} (confidence: {g.confidence})")
        lines.append("")

    # SKU-level
    if gaps.sku_level:
        lines.append(f"**SKU-level gaps ({len(gaps.sku_level)})** — "
                      "instance types or SKUs unavailable in the target region:")
        for g in gaps.sku_level:
            label = g.instance_type or g.sku
            lines.append(f"  - {g.service}: {label} (confidence: {g.confidence})")
        lines.append("")

    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# 2. explain_resource_impacts
# ---------------------------------------------------------------------------

def explain_resource_impacts(inventory_result: ResourceInventoryResult) -> str:
    """Generate a plain-language explanation of resource impact classifications.

    Validates: Requirement 17.1
    """
    resources = inventory_result.resources
    if not resources:
        return (
            "No resources were discovered in the source region "
            f"({inventory_result.source_region}). This may indicate an empty "
            "account, restrictive filters, or missing IAM permissions."
        )

    readiness = inventory_result.readiness
    summary = readiness.summary

    lines: list[str] = [
        f"Impact assessment for {summary.get('total_resources', len(resources))} "
        f"resource(s) in {inventory_result.source_region} targeting "
        f"{inventory_result.target_region}:\n",
    ]

    blocked = [r for r in resources if r.status == "blocked"]
    impacted = [r for r in resources if r.status == "impacted"]
    safe = [r for r in resources if r.status == "safe"]
    review = [r for r in resources if r.status == "review_needed"]

    if blocked:
        lines.append(f"**Blocked ({len(blocked)})** — cannot migrate without remediation:")
        for r in blocked:
            name = _resource_label(r)
            lines.append(f"  - {name}: {r.reason or 'no reason provided'}")
        lines.append("")

    if impacted:
        lines.append(f"**Impacted ({len(impacted)})** — can migrate with configuration changes:")
        for r in impacted:
            name = _resource_label(r)
            lines.append(f"  - {name}: {r.reason or 'no reason provided'}")
        lines.append("")

    if safe:
        lines.append(f"**Safe ({len(safe)})** — ready to migrate with no changes required.\n")

    if review:
        lines.append(f"**Needs review ({len(review)})** — could not be automatically classified:")
        for r in review:
            name = _resource_label(r)
            lines.append(f"  - {name}: {r.reason or 'manual review recommended'}")
        lines.append("")

    lines.append(
        f"Migration readiness score: **{readiness.score:.0f}/100** "
        f"({readiness.assessment.replace('_', ' ')})."
    )

    return "\n".join(lines).rstrip()


def _resource_label(cr: ClassifiedResource) -> str:
    """Return a short human-readable label for a classified resource."""
    rid = cr.resource.resource_id
    # Use the tail of an ARN for brevity
    if "/" in rid:
        rid = rid.rsplit("/", 1)[-1]
    elif ":" in rid and rid.startswith("arn:"):
        rid = rid.rsplit(":", 1)[-1]
    return f"{cr.resource.service} ({rid})"


# ---------------------------------------------------------------------------
# 3. generate_recommendations
# ---------------------------------------------------------------------------

_EFFORT_BY_SEVERITY: dict[str, str] = {
    "service": "high",
    "sub_service": "medium",
    "feature": "medium",
    "sku": "low",
}


def generate_recommendations(
    parity_result: ParityResult,
    inventory_result: ResourceInventoryResult,
) -> list[Recommendation]:
    """Generate prioritised remediation recommendations with effort levels.

    Validates: Requirement 17.2
    """
    recs: list[Recommendation] = []
    priority = 1

    # --- Recommendations from blocked resources ---
    blocked = [r for r in inventory_result.resources if r.status == "blocked"]
    # Group blocked resources by their reason to avoid duplicate recs
    reason_groups: dict[str, list[ClassifiedResource]] = {}
    for r in blocked:
        key = r.reason or "unknown"
        reason_groups.setdefault(key, []).append(r)

    for reason, group in reason_groups.items():
        affected = [_resource_label(r) for r in group]
        effort = _infer_effort(group)
        recs.append(Recommendation(
            priority=priority,
            action=f"Resolve blocker: {reason}",
            effort=effort,
            affected_resources=affected,
            rationale=(
                f"{len(group)} resource(s) are blocked from migrating. "
                "Address this gap before proceeding with migration."
            ),
        ))
        priority += 1

    # --- Recommendations from impacted resources ---
    impacted = [r for r in inventory_result.resources if r.status == "impacted"]
    imp_groups: dict[str, list[ClassifiedResource]] = {}
    for r in impacted:
        key = r.reason or "unknown"
        imp_groups.setdefault(key, []).append(r)

    for reason, group in imp_groups.items():
        affected = [_resource_label(r) for r in group]
        recs.append(Recommendation(
            priority=priority,
            action=f"Plan configuration change: {reason}",
            effort="medium",
            affected_resources=affected,
            rationale=(
                f"{len(group)} resource(s) require configuration changes. "
                "These can be migrated but need adjustments."
            ),
        ))
        priority += 1

    # --- Recommendation for service-level gaps with no discovered resources ---
    service_gap_names = {g.service for g in parity_result.gaps.service_level}
    blocked_services = {
        g.service
        for r in blocked
        for g in r.matching_gaps
        if hasattr(g, "service")
    }
    unmatched_service_gaps = service_gap_names - blocked_services
    if unmatched_service_gaps:
        recs.append(Recommendation(
            priority=priority,
            action=(
                "Verify no workloads depend on unavailable services: "
                + ", ".join(sorted(unmatched_service_gaps))
            ),
            effort="low",
            affected_resources=[],
            rationale=(
                "These services are unavailable in the target region but no "
                "resources were discovered using them. Confirm this is expected."
            ),
        ))
        priority += 1

    # --- Recommendation for review-needed resources ---
    review = [r for r in inventory_result.resources if r.status == "review_needed"]
    if review:
        affected = [_resource_label(r) for r in review]
        recs.append(Recommendation(
            priority=priority,
            action="Manually review unclassified resources",
            effort="medium",
            affected_resources=affected,
            rationale=(
                f"{len(review)} resource(s) could not be automatically classified. "
                "Manual inspection is needed to determine migration impact."
            ),
        ))

    return recs


def _infer_effort(resources: list[ClassifiedResource]) -> str:
    """Infer effort level from the matching gaps of blocked resources."""
    for r in resources:
        for g in r.matching_gaps:
            layer = getattr(g, "layer", None)
            if layer and layer in _EFFORT_BY_SEVERITY:
                return _EFFORT_BY_SEVERITY[layer]
    return "high"


# ---------------------------------------------------------------------------
# 4. generate_executive_summary
# ---------------------------------------------------------------------------

def generate_executive_summary(
    parity_result: ParityResult,
    inventory_result: ResourceInventoryResult | None,
    cost_data: Any | None = None,
) -> str:
    """Generate an executive summary narrative.

    Covers gap count by severity, readiness score, and top actions.
    cost_data is always None in v1 — no cost delta is included.

    Validates: Requirement 17.3
    """
    lines: list[str] = [
        "## Executive Summary\n",
        f"Migration assessment from **{parity_result.source_region}** to "
        f"**{parity_result.target_region}**.\n",
    ]

    # Gap summary
    total = parity_result.summary.total_gaps
    by_sev = parity_result.summary.by_severity
    if total == 0:
        lines.append("No service parity gaps were detected.\n")
    else:
        lines.append(f"**{total} parity gap(s)** detected:")
        for sev in _SEVERITY_ORDER:
            count = by_sev.get(sev, 0)
            if count:
                lines.append(f"  - {_SEVERITY_LABELS.get(sev, sev)}: {count}")
        lines.append("")

    # Readiness
    if inventory_result is not None:
        r = inventory_result.readiness
        assessment_label = r.assessment.replace("_", " ").title()
        lines.append(
            f"**Migration readiness score: {r.score:.0f}/100** — {assessment_label}.\n"
        )
        s = r.summary
        lines.append(
            f"Resources: {s.get('total_resources', 0)} total, "
            f"{s.get('blocked', 0)} blocked, "
            f"{s.get('impacted', 0)} impacted, "
            f"{s.get('safe', 0)} safe."
        )
        lines.append("")
    else:
        lines.append(
            "Resource impact assessment was not performed. "
            "Run the Impact Assessor for a readiness score.\n"
        )

    # Cost stub (v1 — always None)
    if cost_data is not None:
        # Future: include cost delta summary here
        pass
    else:
        lines.append(
            "_Cost comparison data is not yet available. "
            "The Cost Comparator will be included in a future release._\n"
        )

    # Top actions
    if inventory_result is not None:
        blocked = [r for r in inventory_result.resources if r.status == "blocked"]
        if blocked:
            lines.append("**Top recommended actions:**")
            # Deduplicate reasons
            seen: set[str] = set()
            count = 0
            for res in blocked:
                reason = res.reason or "unknown blocker"
                if reason not in seen and count < 3:
                    seen.add(reason)
                    count += 1
                    lines.append(f"  {count}. Resolve: {reason}")
            lines.append("")

    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# 5. enrich_report  (main entry point)
# ---------------------------------------------------------------------------

async def enrich_report(
    parity_result: ParityResult,
    inventory_result: ResourceInventoryResult | None = None,
    cost_data: Any | None = None,
) -> EnrichmentResult:
    """Main entry point — generate all enrichment text from deterministic data.

    This function is deterministic (no LLM calls).  It produces
    template-based plain-language text from structured tool outputs.

    Validates: Requirements 17.1, 17.2, 17.3, 18.3
    """
    logger.info("Generating AI enrichment narratives (deterministic)")

    parity_explanation = explain_parity_gaps(parity_result)

    impact_explanation = ""
    recommendations: list[Recommendation] = []
    if inventory_result is not None:
        impact_explanation = explain_resource_impacts(inventory_result)
        recommendations = generate_recommendations(parity_result, inventory_result)

    executive_summary = generate_executive_summary(
        parity_result, inventory_result, cost_data
    )

    return EnrichmentResult(
        parity_explanation=parity_explanation,
        impact_explanation=impact_explanation,
        recommendations=recommendations,
        executive_summary=executive_summary,
    )
