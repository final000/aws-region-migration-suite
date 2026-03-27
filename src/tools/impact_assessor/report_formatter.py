"""Format a ResourceInventoryResult into a structured markdown report.

Sections: Summary, Discovery Method, Blocked Resources, Impacted Resources,
Safe Resources (count only), Unmapped Resources, Dependencies, Migration
Readiness Score.
"""

from __future__ import annotations

from src.models.inventory import ClassifiedResource, ResourceInventoryResult


def format_impact_report(result: ResourceInventoryResult) -> str:
    """Return a markdown-formatted impact assessment report from *result*."""
    lines: list[str] = []

    lines.append(
        f"# Impact Assessment: {result.source_region} → {result.target_region}"
    )
    lines.append("")

    _section_summary(lines, result)
    _section_credential_error(lines, result)
    _section_discovery_method(lines, result)
    _section_blocked(lines, result)
    _section_impacted(lines, result)
    _section_safe(lines, result)
    _section_unmapped(lines, result)
    _section_dependencies(lines, result)
    _section_readiness(lines, result)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Section helpers
# ---------------------------------------------------------------------------


def _by_status(
    resources: list[ClassifiedResource], status: str
) -> list[ClassifiedResource]:
    return [r for r in resources if r.status == status]


def _section_summary(lines: list[str], result: ResourceInventoryResult) -> None:
    s = result.readiness.summary
    lines.append("## Summary")
    lines.append("")
    if result.account_id:
        lines.append(f"- AWS Account: {result.account_id}")
    lines.append(f"- Total resources: {s.get('total_resources', 0)}")
    lines.append(f"- Blocked: {s.get('blocked', 0)}")
    lines.append(f"- Impacted: {s.get('impacted', 0)}")
    lines.append(f"- Safe: {s.get('safe', 0)}")
    lines.append(f"- Review needed: {s.get('review_needed', 0)}")
    lines.append(f"- Readiness score: {result.readiness.score:.1f}/100 ({result.readiness.assessment})")
    lines.append("")


def _section_credential_error(
    lines: list[str], result: ResourceInventoryResult
) -> None:
    if not result.credential_error:
        return
    lines.append("## ⛔ AWS Credential Error")
    lines.append("")
    lines.append(f"> **{result.credential_error}**")
    lines.append("")
    lines.append(
        "Resource discovery could not run. The results below are empty "
        "and do not reflect your actual account resources. Please fix your "
        "AWS credentials and re-run the assessment."
    )
    lines.append("")


def _section_discovery_method(
    lines: list[str], result: ResourceInventoryResult
) -> None:
    lines.append("## Discovery Method")
    lines.append("")
    lines.append(f"Resources were discovered using: **{result.discovery_method}**")
    if result.coverage_limitation_notice:
        lines.append("")
        lines.append(f"> ⚠️ {result.coverage_limitation_notice}")
    lines.append("")


def _section_blocked(lines: list[str], result: ResourceInventoryResult) -> None:
    blocked = _by_status(result.resources, "blocked")
    lines.append("## Blocked Resources")
    lines.append("")
    if not blocked:
        lines.append("No blocked resources detected.")
        lines.append("")
        return
    lines.append(
        f"{len(blocked)} resource(s) cannot migrate without changes:"
    )
    lines.append("")
    lines.append("| Resource ID | Type | Service | Reason | Remediation | Matching Gap |")
    lines.append("|-------------|------|---------|--------|-------------|--------------|")
    for cr in blocked:
        gap_summary = _gap_summary(cr)
        lines.append(
            f"| {cr.resource.resource_id} | {cr.resource.resource_type} "
            f"| {cr.resource.service} | {cr.reason or '—'} "
            f"| {cr.remediation or '—'} | {gap_summary} |"
        )
    lines.append("")


def _section_impacted(lines: list[str], result: ResourceInventoryResult) -> None:
    impacted = _by_status(result.resources, "impacted")
    lines.append("## Impacted Resources")
    lines.append("")
    if not impacted:
        lines.append("No impacted resources detected.")
        lines.append("")
        return
    lines.append(
        f"{len(impacted)} resource(s) require configuration changes:"
    )
    lines.append("")
    lines.append("| Resource ID | Type | Service | Reason | Remediation |")
    lines.append("|-------------|------|---------|--------|-------------|")
    for cr in impacted:
        lines.append(
            f"| {cr.resource.resource_id} | {cr.resource.resource_type} "
            f"| {cr.resource.service} | {cr.reason or '—'} "
            f"| {cr.remediation or '—'} |"
        )
    lines.append("")


def _section_safe(lines: list[str], result: ResourceInventoryResult) -> None:
    safe = _by_status(result.resources, "safe")
    lines.append("## Safe Resources")
    lines.append("")
    lines.append(f"{len(safe)} resource(s) can migrate without changes.")
    lines.append("")


def _section_unmapped(lines: list[str], result: ResourceInventoryResult) -> None:
    review = _by_status(result.resources, "review_needed")
    lines.append("## Unmapped Resources")
    lines.append("")
    if not review:
        lines.append("No unmapped resources requiring review.")
        lines.append("")
        return
    lines.append(
        f"{len(review)} resource(s) could not be deterministically mapped to parity gaps:"
    )
    lines.append("")
    lines.append("| Resource ID | Type | Reason |")
    lines.append("|-------------|------|--------|")
    display = review[:50]
    for cr in display:
        lines.append(
            f"| {cr.resource.resource_id} | {cr.resource.resource_type} "
            f"| {cr.reason or '—'} |"
        )
    if len(review) > 50:
        lines.append(
            f"| ... | ... | *{len(review) - 50} more unmapped resources omitted* |"
        )
    lines.append("")


def _section_dependencies(
    lines: list[str], result: ResourceInventoryResult
) -> None:
    all_deps = []
    for cr in result.resources:
        for dep in cr.dependencies:
            all_deps.append((cr.resource.resource_id, dep))

    lines.append("## Dependencies")
    lines.append("")
    if not all_deps:
        lines.append("No cross-resource dependencies detected.")
        lines.append("")
        return
    lines.append(f"{len(all_deps)} dependency(ies) detected:")
    lines.append("")
    lines.append("| Resource | Type | Related Resource | Description |")
    lines.append("|----------|------|------------------|-------------|")
    for rid, dep in all_deps:
        lines.append(
            f"| {rid} | {dep.type} | {dep.related_resource_id} "
            f"| {dep.description} |"
        )
    lines.append("")


def _section_readiness(
    lines: list[str], result: ResourceInventoryResult
) -> None:
    r = result.readiness
    lines.append("## Migration Readiness Score")
    lines.append("")
    lines.append(f"**Score: {r.score:.1f} / 100** — {r.assessment}")
    lines.append("")
    if r.by_service:
        lines.append("### Breakdown by Service")
        lines.append("")
        lines.append("| Service | Blocked | Impacted | Safe | Review Needed |")
        lines.append("|---------|---------|----------|------|---------------|")
        for svc, counts in sorted(r.by_service.items()):
            lines.append(
                f"| {svc} | {counts.get('blocked', 0)} "
                f"| {counts.get('impacted', 0)} | {counts.get('safe', 0)} "
                f"| {counts.get('review_needed', 0)} |"
            )
        lines.append("")


def _gap_summary(cr: ClassifiedResource) -> str:
    """Build a short summary of the matching gap(s) for a classified resource."""
    if not cr.matching_gaps:
        return "—"
    parts = []
    for gap in cr.matching_gaps:
        if isinstance(gap, dict):
            layer = gap.get("layer", "")
            svc = gap.get("service", "")
            feat = gap.get("feature", "")
            sku = gap.get("sku", "")
            if feat:
                parts.append(f"{svc}: {feat} ({layer})")
            elif sku:
                parts.append(f"{svc}: {sku} ({layer})")
            else:
                parts.append(f"{svc} ({layer})")
        else:
            parts.append(str(gap))
    return "; ".join(parts)
