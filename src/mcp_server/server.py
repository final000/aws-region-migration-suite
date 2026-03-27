"""MCP server exposing the AWS Region Migration Assessment Suite tools.

Supports stdio and HTTP/SSE transports. Each tool is registered with a
machine-readable schema and invoked via the standard MCP protocol.

v1 tools registered:
  - analyze_service_parity (Parity Analyzer)
  - generate_parity_report (Parity Report Formatter)
  - assess_migration_impact (Impact Assessor)
  - generate_impact_report (Impact Report Formatter)
  - generate_migration_report (Consolidated Report Generator)

The Cost Comparator tool is gated behind the ENABLE_ALL_TOOLS feature flag
and will be enabled in a future release.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.utils.validation import (
    ValidationError,
    validate_audience,
    validate_check_level,
    validate_region_code,
)

logger = logging.getLogger(__name__)

# Feature flag: set ENABLE_ALL_TOOLS=1 to register all tools (for future phases)
_ENABLE_ALL_TOOLS = os.environ.get("ENABLE_ALL_TOOLS", "0") == "1"

# Create the MCP server instance
mcp = FastMCP(
    "aws-region-migration-suite",
    json_response=True,
)


# ---------------------------------------------------------------------------
# Tool: Parity Analyzer
# ---------------------------------------------------------------------------
@mcp.tool()
async def analyze_service_parity(
    source_region: str,
    target_region: str,
    check_level: str = "feature",
    services_filter: list[str] | None = None,
) -> dict[str, Any]:
    """Compare AWS service and feature availability between two regions.

    Returns gaps sourced from the AWS Knowledge MCP Server, live AWS APIs,
    and curated data.

    Args:
        source_region: AWS region code where workloads currently run (e.g. us-east-1).
        target_region: AWS region code to evaluate (e.g. ap-southeast-3).
        check_level: Detection depth — 'service' (Layers 0-1), 'feature' (Layers 0-3),
                     or 'sku' (all 5 layers). Defaults to 'feature'.
        services_filter: Restrict analysis to these services. Empty means all.

    Returns:
        ParityResult as a dict with gaps grouped by layer, summary counts,
        and stale overrides list.
    """
    validate_region_code(source_region, "source_region")
    validate_region_code(target_region, "target_region")
    validate_check_level(check_level)

    from src.tools.parity_analyzer.analyzer import run_parity_analysis

    result = await run_parity_analysis(
        source_region=source_region,
        target_region=target_region,
        check_level=check_level,
        services_filter=services_filter or [],
    )
    return result.model_dump()


# ---------------------------------------------------------------------------
# Tool: Parity Report Formatter
# ---------------------------------------------------------------------------
@mcp.tool()
async def generate_parity_report(
    source_region: str,
    target_region: str,
    check_level: str = "feature",
    services_filter: list[str] | None = None,
) -> str:
    """Run parity analysis and return a formatted markdown report.

    This is a convenience tool that runs analyze_service_parity and formats
    the result as a human-readable markdown report.

    Args:
        source_region: AWS region code where workloads currently run (e.g. us-east-1).
        target_region: AWS region code to evaluate (e.g. ap-southeast-3).
        check_level: Detection depth — 'service', 'feature', or 'sku'.
                     Defaults to 'feature'.
        services_filter: Restrict analysis to these services. Empty means all.

    Returns:
        Markdown-formatted parity report string.
    """
    validate_region_code(source_region, "source_region")
    validate_region_code(target_region, "target_region")
    validate_check_level(check_level)

    from src.tools.parity_analyzer.analyzer import run_parity_analysis
    from src.tools.parity_analyzer.report_formatter import format_parity_report

    result = await run_parity_analysis(
        source_region=source_region,
        target_region=target_region,
        check_level=check_level,
        services_filter=services_filter or [],
    )
    return format_parity_report(result)


# ---------------------------------------------------------------------------
# Tool: Impact Assessor
# ---------------------------------------------------------------------------
@mcp.tool()
async def assess_migration_impact(
    source_region: str,
    target_region: str,
    parity_data: dict[str, Any] | None = None,
    resource_filters: dict[str, Any] | None = None,
    include_dependencies: bool = False,
) -> dict[str, Any]:
    """Inventory resources in source region and classify each as blocked,
    impacted, or safe based on parity gaps.

    Args:
        source_region: AWS region code where workloads currently run.
        target_region: AWS region code to evaluate.
        parity_data: Output from analyze_service_parity. If omitted, Parity
                     Analyzer runs automatically.
        resource_filters: Optional dict with keys 'tags', 'services',
                          'exclude_resource_types'.
        include_dependencies: Analyze cross-resource dependencies (IAM policy
                              scanning, VPC peering, replication checks).
                              Defaults to False as it can be slow on large
                              accounts. Set to True for thorough analysis.

    Returns:
        ResourceInventoryResult as a dict with classified resources and
        readiness score.
    """
    validate_region_code(source_region, "source_region")
    validate_region_code(target_region, "target_region")

    from src.tools.impact_assessor.assessor import run_impact_assessment

    result = await run_impact_assessment(
        source_region=source_region,
        target_region=target_region,
        parity_data=parity_data,
        resource_filters=resource_filters or {},
        include_dependencies=include_dependencies,
    )

    if result.credential_error:
        raise ValueError(
            f"AWS credential error: {result.credential_error} "
            "Please configure valid AWS credentials and try again."
        )

    # For large inventories, return a summary instead of the full resource
    # list to avoid exceeding MCP response size limits.
    data = result.model_dump()
    if len(result.resources) > 200:
        blocked = [r for r in data["resources"] if r["status"] == "blocked"]
        impacted = [r for r in data["resources"] if r["status"] == "impacted"]
        review_sample = [r for r in data["resources"] if r["status"] == "review_needed"][:20]
        data["resources"] = blocked + impacted + review_sample
        data["_truncated"] = True
        data["_truncation_note"] = (
            f"Response truncated: showing {len(blocked)} blocked, "
            f"{len(impacted)} impacted, and up to 20 review_needed resources. "
            f"Use generate_impact_report for the full formatted report."
        )

    return data


# ---------------------------------------------------------------------------
# Tool: Impact Assessment Report Formatter
# ---------------------------------------------------------------------------
@mcp.tool()
async def generate_impact_report(
    source_region: str,
    target_region: str,
    resource_filters: dict[str, Any] | None = None,
    include_dependencies: bool = False,
) -> str:
    """Run impact assessment and return a formatted markdown report.

    This is a convenience tool that runs assess_migration_impact and formats
    the result as a human-readable markdown report.

    Args:
        source_region: AWS region code where workloads currently run (e.g. us-east-1).
        target_region: AWS region code to evaluate (e.g. ap-southeast-3).
        resource_filters: Optional dict with keys 'tags', 'services',
                          'exclude_resource_types'.
        include_dependencies: Analyze cross-resource dependencies (IAM policy
                              scanning, VPC peering, replication checks).
                              Defaults to False as it can be slow on large
                              accounts. Set to True for thorough analysis.

    Returns:
        Markdown-formatted impact assessment report string.
    """
    validate_region_code(source_region, "source_region")
    validate_region_code(target_region, "target_region")

    from src.tools.impact_assessor.assessor import run_impact_assessment
    from src.tools.impact_assessor.report_formatter import format_impact_report

    result = await run_impact_assessment(
        source_region=source_region,
        target_region=target_region,
        resource_filters=resource_filters or {},
        include_dependencies=include_dependencies,
    )

    if result.credential_error:
        raise ValueError(
            f"AWS credential error: {result.credential_error} "
            "Please configure valid AWS credentials and try again."
        )

    return format_impact_report(result)


# ---------------------------------------------------------------------------
# Tool: Report Generator
# ---------------------------------------------------------------------------
@mcp.tool()
async def generate_migration_report(
    source_region: str,
    target_region: str,
    cost_data: dict[str, Any] | None = None,
    parity_data: dict[str, Any] | None = None,
    impact_data: dict[str, Any] | None = None,
    audience: str = "both",
) -> dict[str, Any]:
    """Produce a consolidated migration readiness report from cost, parity,
    and impact data.

    Args:
        source_region: AWS region code where workloads currently run.
        target_region: AWS region code to evaluate.
        cost_data: Output from compare_region_costs.
        parity_data: Output from analyze_service_parity.
        impact_data: Output from assess_migration_impact.
        audience: Report detail level — 'executive', 'technical', or 'both'.
                  Defaults to 'both'.

    Returns:
        ConsolidatedReport as a dict with all report sections.
    """
    validate_region_code(source_region, "source_region")
    validate_region_code(target_region, "target_region")
    validate_audience(audience)

    from src.tools.report_generator.generator import run_report_generation

    # Pre-check credentials before running the full report pipeline,
    # so the agent gets a clear error instead of a misleading empty report.
    from src.utils.validation import check_aws_credentials

    cred_check = await check_aws_credentials()
    if not cred_check.valid:
        raise ValueError(
            f"AWS credential error: {cred_check.error_message} "
            "Please configure valid AWS credentials and try again."
        )

    result = await run_report_generation(
        source_region=source_region,
        target_region=target_region,
        cost_data=cost_data,
        parity_data=parity_data,
        impact_data=impact_data,
        audience=audience,
    )
    return result.model_dump()


# ---------------------------------------------------------------------------
# Future tools — gated behind ENABLE_ALL_TOOLS feature flag
# ---------------------------------------------------------------------------

if _ENABLE_ALL_TOOLS:

    @mcp.tool()
    async def compare_region_costs(
        source_region: str,
        target_region: str,
        time_period_days: int = 30,
        include_data_transfer: bool = False,
        filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compare AWS costs between source and target regions.

        Returns per-service cost deltas with pricing ratio sources.

        Args:
            source_region: AWS region code where workloads currently run.
            target_region: AWS region code to evaluate.
            time_period_days: Days of historical cost data to analyze. Default 30.
            include_data_transfer: Include estimated data transfer costs. Default False.
            filters: Optional dict with keys 'services' and/or 'tags'.

        Returns:
            CostComparisonResult as a dict with per-service comparisons and totals.
        """
        validate_region_code(source_region, "source_region")
        validate_region_code(target_region, "target_region")

        from src.tools.cost_comparator.comparator import run_cost_comparison

        result = await run_cost_comparison(
            source_region=source_region,
            target_region=target_region,
            time_period_days=time_period_days,
            include_data_transfer=include_data_transfer,
            filters=filters or {},
        )
        return result.model_dump()


# ---------------------------------------------------------------------------
# Server entry points
# ---------------------------------------------------------------------------

def run_stdio() -> None:
    """Run the MCP server over stdio transport."""
    mcp.run(transport="stdio")


def run_http(host: str = "0.0.0.0", port: int = 8000) -> None:
    """Run the MCP server over streamable HTTP transport."""
    mcp.run(transport="streamable-http", host=host, port=port)
