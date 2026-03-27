"""Generate full impact assessment report to a markdown file."""
from __future__ import annotations

import asyncio
import json
import logging

logging.disable(logging.WARNING)

from src.tools.impact_assessor.assessor import run_impact_assessment
from src.tools.impact_assessor.report_formatter import format_impact_report


async def main():
    import sys
    source_region = sys.argv[1] if len(sys.argv) > 1 else "ap-southeast-1"
    target_region = sys.argv[2] if len(sys.argv) > 2 else "ap-southeast-7"
    print(f"Running impact assessment: {source_region} → {target_region}...")

    result = await run_impact_assessment(
        source_region, target_region, include_dependencies=False
    )

    # Write the formatted markdown report
    report = format_impact_report(result)
    slug = f"{source_region.replace('-','')}_vs_{target_region.replace('-','')}"
    with open(f"reports/impact_report_{slug}.md", "w") as f:
        f.write(report)

    # Also write a detailed CSV-style breakdown
    lines = []
    lines.append(f"# Detailed Resource Classification: {source_region} → {target_region}")
    lines.append(f"\nAWS Account: {result.account_id}")
    lines.append(f"Discovery method: {result.discovery_method}")
    lines.append(f"Total: {len(result.resources)} | Safe: {sum(1 for r in result.resources if r.status == 'safe')} | Blocked: {sum(1 for r in result.resources if r.status == 'blocked')} | Impacted: {sum(1 for r in result.resources if r.status == 'impacted')} | Review: {sum(1 for r in result.resources if r.status == 'review_needed')}")
    lines.append(f"Readiness: {result.readiness.score:.1f}/100 ({result.readiness.assessment})")
    lines.append("")

    # Group by status
    for status in ["blocked", "impacted", "review_needed", "safe"]:
        resources = [r for r in result.resources if r.status == status]
        if not resources:
            continue
        icon = {"blocked": "🚫", "impacted": "⚠️", "review_needed": "🔍", "safe": "✅"}[status]
        lines.append(f"## {icon} {status.upper()} ({len(resources)})")
        lines.append("")
        lines.append("| # | Resource Type | Resource ID | Region | Reason |")
        lines.append("|---|--------------|-------------|--------|--------|")
        for i, cr in enumerate(resources, 1):
            rid = cr.resource.resource_id
            # Shorten ARN for readability
            if len(rid) > 80:
                rid = "..." + rid[-77:]
            rtype = cr.resource.resource_type
            region = cr.resource.region
            reason = (cr.reason or "—")[:100]
            lines.append(f"| {i} | {rtype} | {rid} | {region} | {reason} |")
        lines.append("")

    with open(f"reports/impact_detail_{slug}.md", "w") as f:
        f.write("\n".join(lines))

    print(f"Reports written to reports/impact_report_{slug}.md and reports/impact_detail_{slug}.md")
    print(f"Total: {len(result.resources)} resources")
    print(f"  Safe: {sum(1 for r in result.resources if r.status == 'safe')}")
    print(f"  Blocked: {sum(1 for r in result.resources if r.status == 'blocked')}")
    print(f"  Impacted: {sum(1 for r in result.resources if r.status == 'impacted')}")
    print(f"  Review needed: {sum(1 for r in result.resources if r.status == 'review_needed')}")

asyncio.run(main())
