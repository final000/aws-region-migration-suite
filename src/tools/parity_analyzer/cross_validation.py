"""Cross-validation merge and discrepancy detection.

Merges gaps from Layer 0 (AWS Knowledge MCP Server) with gaps from
Layers 1-3 (live AWS APIs).  Deduplicates by service name (Layer 1)
or service+feature (Layer 3), enriches confidence for gaps confirmed
by both sources, and detects discrepancies where the two sources
disagree.

**Important**: SSM Parameter Store (Layer 1) uses short service
identifiers (e.g. ``"chime"``, ``"neptune"``) that represent broad
service categories, while the Knowledge MCP Server (Layer 0) uses
granular product names (e.g. ``"Amazon Chime SDK"``).  Because of
this naming granularity mismatch, Layer 0 gaps that have no exact
match in Layer 1 are *kept* with their original confidence rather
than dismissed.  Only when both layers agree on the exact same
service name does the live API take precedence.

Known Issues
------------
**KNOWN-ISSUE-001: False discrepancies from naming mismatch between
Layer 0 service-level gaps and curated feature-level overrides.**

The Knowledge MCP catalog uses flat product names (e.g. ``"HTTP API"``,
``"Lambda SnapStart"``) which get classified as service-level gaps.
Curated overrides in ``feature_overrides.yaml`` use a service/feature
hierarchy (e.g. service=``"API Gateway"``, feature=``"HTTP APIs
(API Gateway v2)"``).  When ``merge_feature_gaps`` runs, it cannot
match these because they live in different gap categories (service vs
feature) with different naming conventions.

This causes false discrepancies like: "Layer 0 reports API Gateway /
HTTP APIs (API Gateway v2) as available but live API detected it as a
gap" — when in reality Layer 0 *does* detect the gap, just under a
different name in the service_level list.

**Fix approach**: Build a cross-layer alias map that links Layer 0
service-level product names to their curated feature-level equivalents.
Before running ``merge_feature_gaps``, check if a curated feature gap
already has a matching Layer 0 *service-level* gap (by alias lookup).
If so, enrich the confidence to ``"verified via aws_knowledge_catalog
+ curated data"`` and suppress the false discrepancy.  The alias map
could be:
  1. A static mapping in ``feature_overrides.yaml`` (add an optional
     ``knowledge_catalog_name`` field to each curated entry), or
  2. A fuzzy matcher that checks if any Layer 0 service-level gap name
     is a substring of the curated feature name (or vice versa), or
  3. A normalisation step in ``_compute_gaps`` (Layer 0) that maps
     known flat product names to their parent service/feature hierarchy
     before gap classification.

Option 3 is cleanest — it fixes the root cause by teaching Layer 0 to
recognise that ``"HTTP API"`` belongs under ``"API Gateway"`` as a
feature, not as a standalone service.
"""

from __future__ import annotations

from src.models.parity import (
    CrossValidationDiscrepancy,
    FeatureGap,
    ServiceGap,
    SubServiceGap,
)


def _ssm_name_matches_layer0(ssm_key: str, layer0_key: str) -> bool:
    """Check if an SSM short name plausibly refers to the same service as a Layer 0 name.

    SSM uses identifiers like ``"chime"`` while Layer 0 uses full product
    names like ``"amazon chime sdk"``.  We check whether the SSM name
    appears as a word boundary within the Layer 0 name.
    """
    # Direct match already handled by caller
    if ssm_key == layer0_key:
        return True
    # SSM short name is a substring of the Layer 0 product name
    # e.g. "chime" in "amazon chime sdk"
    return ssm_key in layer0_key.split()


def merge_service_gaps(
    layer0_gaps: list[ServiceGap],
    live_gaps: list[ServiceGap],
) -> tuple[list[ServiceGap], list[CrossValidationDiscrepancy]]:
    """Merge Layer 0 service gaps with live API (Layer 1) service gaps.

    * Gaps found by both (exact name match) → enriched confidence
      ``"verified via aws_knowledge_catalog + live AWS API"``.
    * Gaps found only by live API → included with
      ``"verified via live AWS API"``; discrepancy logged.
    * Gaps found only by Layer 0 with no SSM match → **kept** with
      ``"aws_knowledge_catalog"`` confidence (SSM doesn't track this
      product at this granularity).
    * Gaps found only by Layer 0 where SSM has a fuzzy match (e.g.
      SSM "chime" vs Layer 0 "Amazon Chime SDK") → **kept** with
      ``"aws_knowledge_catalog"`` confidence; informational discrepancy
      logged noting the naming granularity mismatch.

    Returns ``(merged_gaps, discrepancies)``.
    """
    layer0_by_svc = {g.service.lower(): g for g in layer0_gaps}
    live_by_svc = {g.service.lower(): g for g in live_gaps}

    # Build a set of all SSM service names that are NOT gaps (i.e. present
    # in the target region).  We need this to distinguish "SSM doesn't track
    # this product" from "SSM says the parent service exists".
    # live_gaps only contains services MISSING from target, so any SSM name
    # NOT in live_by_svc is available in the target per SSM.
    # We don't have the full SSM target set here, so we use the live_by_svc
    # keys as the set of SSM-detected gaps.

    all_services = set(layer0_by_svc.keys()) | set(live_by_svc.keys())
    merged: list[ServiceGap] = []
    discrepancies: list[CrossValidationDiscrepancy] = []

    for svc_key in sorted(all_services):
        in_layer0 = svc_key in layer0_by_svc
        in_live = svc_key in live_by_svc

        if in_layer0 and in_live:
            # Both sources agree this is a gap — enriched confidence
            gap = live_by_svc[svc_key].model_copy()
            gap.confidence = "verified via aws_knowledge_catalog + live AWS API"
            gap.detected_by = ["layer0", "layer1"]
            merged.append(gap)
        elif in_live and not in_layer0:
            # Only SSM says gap — include it, log discrepancy
            gap = live_by_svc[svc_key]
            merged.append(gap)
            discrepancies.append(
                CrossValidationDiscrepancy(
                    service=gap.service,
                    layer0_status="Available",
                    live_api_status="gap_detected",
                    note=(
                        f"Layer 0 (Knowledge MCP) reports {gap.service} as available "
                        f"but Layer 1 (SSM) detected it as a gap. Live API takes precedence."
                    ),
                )
            )
        elif in_layer0 and not in_live:
            # Layer 0 says gap but no exact SSM match.
            # SSM uses coarse names (e.g. "chime") that don't map 1:1 to
            # Layer 0 product names (e.g. "Amazon Chime SDK").  We keep
            # the Layer 0 gap because SSM can't confirm/deny at this
            # granularity.
            l0_gap = layer0_by_svc[svc_key]
            merged.append(l0_gap)

            # Check if there's a fuzzy SSM match — log informational note
            fuzzy_ssm_match = None
            for live_key in live_by_svc:
                if _ssm_name_matches_layer0(live_key, svc_key):
                    fuzzy_ssm_match = live_key
                    break

            if fuzzy_ssm_match:
                discrepancies.append(
                    CrossValidationDiscrepancy(
                        service=l0_gap.service,
                        layer0_status="gap_detected",
                        live_api_status="gap_detected",
                        note=(
                            f"Layer 0 reports {l0_gap.service} as a gap. "
                            f"SSM also reports '{fuzzy_ssm_match}' as a gap "
                            f"(naming granularity mismatch). Both agree."
                        ),
                    )
                )

    return merged, discrepancies


def merge_sub_service_gaps(
    layer0_gaps: list[SubServiceGap],
    live_gaps: list[SubServiceGap],
) -> tuple[list[SubServiceGap], list[CrossValidationDiscrepancy]]:
    """Merge Layer 0 sub-service gaps with live API (Layer 2) sub-service gaps.

    Keyed on ``(service, sub_service)`` (case-insensitive).

    * Gaps found by both → enriched confidence.
    * Gaps found only by live API → included; discrepancy logged.
    * Gaps found only by Layer 0 → **kept** with ``"aws_knowledge_catalog"``
      confidence.  Layer 2 (botocore) may not cover all sub-service
      endpoints that the Knowledge catalog tracks.

    Returns ``(merged_gaps, discrepancies)``.
    """
    layer0_by_key = {
        (g.service.lower(), g.sub_service.lower()): g for g in layer0_gaps
    }
    live_by_key = {
        (g.service.lower(), g.sub_service.lower()): g for g in live_gaps
    }

    all_keys = set(layer0_by_key.keys()) | set(live_by_key.keys())
    merged: list[SubServiceGap] = []
    discrepancies: list[CrossValidationDiscrepancy] = []

    for key in sorted(all_keys):
        in_layer0 = key in layer0_by_key
        in_live = key in live_by_key

        if in_layer0 and in_live:
            gap = live_by_key[key].model_copy()
            gap.confidence = "verified via aws_knowledge_catalog + live AWS API"
            gap.detected_by = ["layer0", "layer2"]
            merged.append(gap)
        elif in_live and not in_layer0:
            gap = live_by_key[key]
            merged.append(gap)
            discrepancies.append(
                CrossValidationDiscrepancy(
                    service=gap.service,
                    feature=gap.sub_service,
                    layer0_status="Available",
                    live_api_status="gap_detected",
                    note=(
                        f"Layer 0 (Knowledge MCP) reports {gap.service}/{gap.sub_service} "
                        f"as available but Layer 2 (botocore) detected it as a gap. "
                        f"Live API takes precedence."
                    ),
                )
            )
        elif in_layer0 and not in_live:
            # Layer 0 says gap, Layer 2 has no matching endpoint.
            # Keep the Layer 0 gap.
            l0_gap = layer0_by_key[key]
            merged.append(l0_gap)

    return merged, discrepancies


def merge_feature_gaps(
    layer0_gaps: list[FeatureGap],
    live_gaps: list[FeatureGap],
) -> tuple[list[FeatureGap], list[CrossValidationDiscrepancy]]:
    """Merge Layer 0 feature gaps with live API (Layer 3) feature gaps.

    Keyed on ``(service, feature)`` (case-insensitive).

    * Gaps found by both → enriched confidence.
    * Gaps found only by live API → included; discrepancy logged.
    * Gaps found only by Layer 0 → **kept** with ``"aws_knowledge_catalog"``
      confidence.  Layer 3 only probes a small registry of features, so
      absence from Layer 3 does not mean the feature is available.

    Returns ``(merged_gaps, discrepancies)``.
    """
    layer0_by_key = {
        (g.service.lower(), g.feature.lower()): g for g in layer0_gaps
    }
    live_by_key = {
        (g.service.lower(), g.feature.lower()): g for g in live_gaps
    }

    all_keys = set(layer0_by_key.keys()) | set(live_by_key.keys())
    merged: list[FeatureGap] = []
    discrepancies: list[CrossValidationDiscrepancy] = []

    for key in sorted(all_keys):
        in_layer0 = key in layer0_by_key
        in_live = key in live_by_key

        if in_layer0 and in_live:
            gap = live_by_key[key].model_copy()
            gap.confidence = "verified via aws_knowledge_catalog + live AWS API"
            merged.append(gap)
        elif in_live and not in_layer0:
            gap = live_by_key[key]
            merged.append(gap)
            discrepancies.append(
                CrossValidationDiscrepancy(
                    service=gap.service,
                    feature=gap.feature,
                    layer0_status="Available",
                    live_api_status="gap_detected",
                    note=(
                        f"Layer 0 (Knowledge MCP) reports {gap.service}/{gap.feature} "
                        f"as available but live API detected it as a gap. "
                        f"Live API takes precedence."
                    ),
                )
            )
        elif in_layer0 and not in_live:
            # Layer 0 says gap, Layer 3 has no probe for this feature.
            # Keep the Layer 0 gap — Layer 3 only covers a small registry.
            l0_gap = layer0_by_key[key]
            merged.append(l0_gap)

    return merged, discrepancies
