"""Orchestrator — deterministic coordination layer for tool execution.

Accepts structured requests (regions, tool list, filters), resolves the
dependency graph, executes tools in the correct order, and maintains
session context for follow-up requests.

The actual natural-language parsing is handled by the calling AI agent
(Kiro / Claude Code).  This module is a thin coordination layer.

Requirements: 15.1, 15.2, 15.3, 15.4, 20.1, 20.2, 20.3
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

from src.models.inventory import ResourceInventoryResult
from src.models.parity import ParityResult
from src.models.report import ConsolidatedReport
from src.utils.validation import (
    ValidationError,
    validate_audience,
    validate_check_level,
    validate_region_code,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Valid tool names and dependency graph
# ---------------------------------------------------------------------------

VALID_TOOLS = frozenset({"parity", "impact", "report"})

# Each key depends on the values (must run before it).
_DEPENDENCIES: dict[str, list[str]] = {
    "parity": [],
    "impact": ["parity"],
    "report": ["parity", "impact"],
}


# ---------------------------------------------------------------------------
# Request / Result models
# ---------------------------------------------------------------------------

class OrchestratorRequest(BaseModel):
    """Structured request accepted by the Orchestrator."""

    source_region: str
    target_region: str
    tools: list[str] = Field(default_factory=lambda: ["parity", "impact", "report"])
    check_level: str = "feature"
    services_filter: list[str] | None = None
    resource_filters: dict[str, Any] | None = None
    include_dependencies: bool = True
    audience: str = "both"


class OrchestratorResult(BaseModel):
    """Structured result returned by the Orchestrator."""

    parity_result: ParityResult | None = None
    impact_result: ResourceInventoryResult | None = None
    report: ConsolidatedReport | None = None
    tools_executed: list[str] = Field(default_factory=list)
    execution_order: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

class Orchestrator:
    """Coordinates tool execution and maintains session context."""

    def __init__(self) -> None:
        self._context: dict[str, Any] = {}

    # -- public API --------------------------------------------------------

    async def execute(self, request: OrchestratorRequest) -> OrchestratorResult:
        """Execute the requested tools in dependency order.

        Validates parameters, resolves the dependency graph, runs each
        tool sequentially, and stores results in session context.
        """
        result = OrchestratorResult()

        # 1. Validate parameters
        try:
            self._validate(request)
        except ValidationError as exc:
            result.errors.append(exc.message)
            return result

        # 2. Resolve execution order
        execution_order = self._resolve_order(request.tools)
        result.execution_order = list(execution_order)

        # 3. Store request in context for follow-ups
        self._context.update(
            source_region=request.source_region,
            target_region=request.target_region,
            check_level=request.check_level,
            services_filter=request.services_filter,
            resource_filters=request.resource_filters,
            include_dependencies=request.include_dependencies,
            audience=request.audience,
        )

        # 4. Execute tools in order
        parity_result: ParityResult | None = None
        impact_result: ResourceInventoryResult | None = None

        for tool_name in execution_order:
            try:
                if tool_name == "parity":
                    parity_result = await self._run_parity(request)
                    result.parity_result = parity_result
                    result.tools_executed.append("parity")

                elif tool_name == "impact":
                    impact_result = await self._run_impact(request, parity_result)
                    result.impact_result = impact_result
                    result.tools_executed.append("impact")

                elif tool_name == "report":
                    report = await self._run_report(
                        request, parity_result, impact_result,
                    )
                    result.report = report
                    result.tools_executed.append("report")

            except Exception as exc:
                msg = f"{tool_name} failed: {exc}"
                logger.exception(msg)
                result.errors.append(msg)

        # 5. Cache results for follow-ups
        if result.parity_result is not None:
            self._context["parity_result"] = result.parity_result
        if result.impact_result is not None:
            self._context["impact_result"] = result.impact_result
        if result.report is not None:
            self._context["report"] = result.report

        return result

    def update_context(self, **kwargs: Any) -> None:
        """Update session context (e.g. change target_region for a follow-up)."""
        self._context.update(kwargs)

    def get_context(self) -> dict[str, Any]:
        """Return the current session context."""
        return dict(self._context)

    # -- internal helpers --------------------------------------------------

    @staticmethod
    def _validate(request: OrchestratorRequest) -> None:
        """Validate all request parameters."""
        validate_region_code(request.source_region, "source_region")
        validate_region_code(request.target_region, "target_region")
        validate_check_level(request.check_level)
        validate_audience(request.audience)

        invalid_tools = set(request.tools) - VALID_TOOLS
        if invalid_tools:
            raise ValidationError(
                parameter="tools",
                value=str(request.tools),
                message=f"Invalid tool name(s): {', '.join(sorted(invalid_tools))}. "
                        f"Valid tools: {', '.join(sorted(VALID_TOOLS))}",
            )

    @staticmethod
    def _resolve_order(requested: list[str]) -> list[str]:
        """Return a deduplicated, dependency-resolved execution order."""
        needed: set[str] = set()

        def _add(tool: str) -> None:
            if tool in needed:
                return
            for dep in _DEPENDENCIES.get(tool, []):
                _add(dep)
            needed.add(tool)

        for t in requested:
            _add(t)

        # Stable topological order: parity → impact → report
        canonical = ["parity", "impact", "report"]
        return [t for t in canonical if t in needed]

    # -- tool runners ------------------------------------------------------

    @staticmethod
    async def _run_parity(request: OrchestratorRequest) -> ParityResult:
        from src.tools.parity_analyzer.analyzer import run_parity_analysis

        return await run_parity_analysis(
            source_region=request.source_region,
            target_region=request.target_region,
            check_level=request.check_level,
            services_filter=request.services_filter,
        )

    @staticmethod
    async def _run_impact(
        request: OrchestratorRequest,
        parity_result: ParityResult | None,
    ) -> ResourceInventoryResult:
        from src.tools.impact_assessor.assessor import run_impact_assessment

        parity_data = parity_result.model_dump() if parity_result else None
        return await run_impact_assessment(
            source_region=request.source_region,
            target_region=request.target_region,
            parity_data=parity_data,
            resource_filters=request.resource_filters,
            include_dependencies=request.include_dependencies,
        )

    @staticmethod
    async def _run_report(
        request: OrchestratorRequest,
        parity_result: ParityResult | None,
        impact_result: ResourceInventoryResult | None,
    ) -> ConsolidatedReport:
        from src.tools.report_generator.generator import run_report_generation

        parity_data = parity_result.model_dump() if parity_result else None
        impact_data = impact_result.model_dump() if impact_result else None
        return await run_report_generation(
            source_region=request.source_region,
            target_region=request.target_region,
            parity_data=parity_data,
            impact_data=impact_data,
            audience=request.audience,
        )
