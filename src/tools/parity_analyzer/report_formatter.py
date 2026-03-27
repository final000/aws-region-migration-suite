"""Format a ParityResult into a structured markdown report.

Sections: Summary, Service-Level Gaps, Sub-Service Gaps, Feature-Level Gaps,
SKU-Level Gaps, Stale Overrides, Cross-Validation Discrepancies.
"""

from __future__ import annotations

from src.models.parity import ParityResult


def format_parity_report(result: ParityResult) -> str:
    """Return a markdown-formatted parity report from *result*."""
    lines: list[str] = []

    # Title
    lines.append(
        f"# Parity Analysis: {result.source_region} → {result.target_region}"
    )
    lines.append("")

    # Summary
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Check level: `{result.check_level}`")
    lines.append(f"- Total gaps: {result.summary.total_gaps}")
    sev = result.summary.by_severity
    lines.append(f"  - Service-level: {sev.get('service', 0)}")
    lines.append(f"  - Sub-service-level: {sev.get('sub_service', 0)}")
    lines.append(f"  - Feature-level: {sev.get('feature', 0)}")
    lines.append(f"  - SKU-level: {sev.get('sku', 0)}")
    if result.knowledge_mcp_unavailable:
        lines.append("")
        lines.append(
            "> ⚠️ AWS Knowledge MCP Server was unreachable. "
            "Results are based on live API layers only."
        )
    if result.credential_error:
        lines.append("")
        lines.append(
            f"> ⛔ **AWS Credential Error:** {result.credential_error}"
        )
    lines.append("")

    # Service-Level Gaps
    _section_service(lines, result)

    # Sub-Service Gaps
    _section_sub_service(lines, result)

    # Feature-Level Gaps
    _section_feature(lines, result)

    # SKU-Level Gaps
    _section_sku(lines, result)

    # Stale Overrides
    _section_stale(lines, result)

    # Cross-Validation Discrepancies
    _section_discrepancies(lines, result)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Section helpers
# ---------------------------------------------------------------------------

def _section_service(lines: list[str], result: ParityResult) -> None:
    gaps = result.gaps.service_level
    lines.append("## Service-Level Gaps")
    lines.append("")
    if not gaps:
        lines.append("No service-level gaps detected.")
        lines.append("")
        return
    lines.append(f"{len(gaps)} service(s) unavailable in {result.target_region}:")
    lines.append("")
    lines.append("| Service | Confidence | Detected By |")
    lines.append("|---------|------------|-------------|")
    for g in gaps:
        lines.append(f"| {g.service} | {g.confidence} | {', '.join(g.detected_by)} |")
    lines.append("")


def _section_sub_service(lines: list[str], result: ParityResult) -> None:
    gaps = result.gaps.sub_service_level
    lines.append("## Sub-Service Gaps")
    lines.append("")
    if not gaps:
        lines.append("No sub-service gaps detected.")
        lines.append("")
        return
    lines.append(
        f"{len(gaps)} sub-service endpoint(s) unavailable in {result.target_region}:"
    )
    lines.append("")
    lines.append("| Service | Sub-Service | Endpoint Key | Confidence | Detected By |")
    lines.append("|---------|-------------|--------------|------------|-------------|")
    for g in gaps:
        lines.append(
            f"| {g.service} | {g.sub_service} | `{g.endpoint_key}` "
            f"| {g.confidence} | {', '.join(g.detected_by)} |"
        )
    lines.append("")


def _section_feature(lines: list[str], result: ParityResult) -> None:
    gaps = result.gaps.feature_level
    lines.append("## Feature-Level Gaps")
    lines.append("")
    if not gaps:
        lines.append("No feature-level gaps detected.")
        lines.append("")
        return
    lines.append(
        f"{len(gaps)} feature(s) unavailable in {result.target_region}:"
    )
    lines.append("")
    lines.append("| Service | Feature | Detection | Confidence | Stale |")
    lines.append("|---------|---------|-----------|------------|-------|")
    for g in gaps:
        stale = "⚠️ Yes" if g.is_stale else "No"
        lines.append(
            f"| {g.service} | {g.feature} | {g.detection_method} "
            f"| {g.confidence} | {stale} |"
        )
    lines.append("")


def _section_sku(lines: list[str], result: ParityResult) -> None:
    gaps = result.gaps.sku_level
    lines.append("## SKU-Level Gaps")
    lines.append("")
    if not gaps:
        lines.append("No SKU-level gaps detected.")
        lines.append("")
        return
    lines.append(
        f"{len(gaps)} SKU(s) unavailable in {result.target_region}:"
    )
    lines.append("")
    lines.append("| Service | SKU | Instance Type | Confidence |")
    lines.append("|---------|-----|---------------|------------|")
    for g in gaps:
        inst = g.instance_type or "—"
        lines.append(f"| {g.service} | {g.sku} | {inst} | {g.confidence} |")
    lines.append("")


def _section_stale(lines: list[str], result: ParityResult) -> None:
    entries = result.stale_overrides
    lines.append("## Stale Overrides")
    lines.append("")
    if not entries:
        lines.append("No stale override entries.")
        lines.append("")
        return
    lines.append(
        f"{len(entries)} curated override(s) have not been verified in over 30 days:"
    )
    lines.append("")
    lines.append("| Service | Feature | Last Verified | Source |")
    lines.append("|---------|---------|---------------|--------|")
    for e in entries:
        lines.append(
            f"| {e.service} | {e.feature} | {e.last_verified} | {e.source_url} |"
        )
    lines.append("")


def _section_discrepancies(lines: list[str], result: ParityResult) -> None:
    discs = result.cross_validation_discrepancies
    lines.append("## Cross-Validation Discrepancies")
    lines.append("")
    if not discs:
        lines.append("No discrepancies between AWS Knowledge catalog and live APIs.")
        lines.append("")
        return
    lines.append(
        f"{len(discs)} discrepancy(ies) detected between Knowledge catalog and live APIs:"
    )
    lines.append("")
    lines.append("| Service | Feature | Knowledge Status | Live API Status | Resolution | Note |")
    lines.append("|---------|---------|------------------|-----------------|------------|------|")
    for d in discs:
        feat = d.feature or "—"
        lines.append(
            f"| {d.service} | {feat} | {d.layer0_status} "
            f"| {d.live_api_status} | {d.resolution} | {d.note} |"
        )
    lines.append("")
