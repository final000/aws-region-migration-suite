"""Tests for the Orchestrator coordination layer.

All actual tool calls (parity analyzer, impact assessor, report generator)
are mocked — no real AWS calls.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from src.models.inventory import (
    MigrationReadinessResult,
    ResourceInventoryResult,
)
from src.models.parity import ParityGaps, ParityResult, ParitySummary
from src.models.report import ConsolidatedReport, ReportSections
from src.orchestrator.orchestrator import (
    Orchestrator,
    OrchestratorRequest,
    OrchestratorResult,
)
from src.utils.validation import ValidationError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_parity_result(
    source: str = "us-east-1",
    target: str = "ap-southeast-7",
) -> ParityResult:
    return ParityResult(
        source_region=source,
        target_region=target,
        check_level="feature",
        gaps=ParityGaps(),
        summary=ParitySummary(total_gaps=0),
    )


def _make_impact_result(
    source: str = "us-east-1",
    target: str = "ap-southeast-7",
) -> ResourceInventoryResult:
    return ResourceInventoryResult(
        source_region=source,
        target_region=target,
        discovery_method="direct-api-fallback",
        readiness=MigrationReadinessResult(
            score=100.0,
            assessment="ready",
            summary={
                "total_resources": 0,
                "blocked": 0,
                "impacted": 0,
                "safe": 0,
                "review_needed": 0,
            },
        ),
    )


def _make_report(
    source: str = "us-east-1",
    target: str = "ap-southeast-7",
) -> ConsolidatedReport:
    return ConsolidatedReport(
        source_region=source,
        target_region=target,
        audience="both",
        sections=ReportSections(executive_summary="Test summary"),
    )


@pytest.fixture
def orchestrator() -> Orchestrator:
    return Orchestrator()


@pytest.fixture
def mock_parity():
    with patch(
        "src.orchestrator.orchestrator.Orchestrator._run_parity",
        new_callable=AsyncMock,
        return_value=_make_parity_result(),
    ) as m:
        yield m


@pytest.fixture
def mock_impact():
    with patch(
        "src.orchestrator.orchestrator.Orchestrator._run_impact",
        new_callable=AsyncMock,
        return_value=_make_impact_result(),
    ) as m:
        yield m


@pytest.fixture
def mock_report():
    with patch(
        "src.orchestrator.orchestrator.Orchestrator._run_report",
        new_callable=AsyncMock,
        return_value=_make_report(),
    ) as m:
        yield m


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestFullAssessment:
    """Full assessment executes parity → impact → report in order."""

    async def test_full_assessment_executes_all_tools_in_order(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
        )
        result = await orchestrator.execute(request)

        assert result.execution_order == ["parity", "impact", "report"]
        assert result.tools_executed == ["parity", "impact", "report"]
        assert result.parity_result is not None
        assert result.impact_result is not None
        assert result.report is not None
        assert result.errors == []

    async def test_full_assessment_passes_parity_to_impact(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
        )
        await orchestrator.execute(request)

        # impact runner should have received the parity result
        mock_impact.assert_called_once()
        call_args = mock_impact.call_args
        assert call_args[0][1] is not None  # parity_result arg


class TestParityOnly:
    """Parity-only request executes only parity."""

    async def test_parity_only(self, orchestrator, mock_parity):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert result.execution_order == ["parity"]
        assert result.tools_executed == ["parity"]
        assert result.parity_result is not None
        assert result.impact_result is None
        assert result.report is None


class TestDependencyResolution:
    """Impact request auto-includes parity; report auto-includes both."""

    async def test_impact_auto_includes_parity(
        self, orchestrator, mock_parity, mock_impact,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["impact"],
        )
        result = await orchestrator.execute(request)

        assert result.execution_order == ["parity", "impact"]
        assert "parity" in result.tools_executed
        assert "impact" in result.tools_executed

    async def test_report_auto_includes_parity_and_impact(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["report"],
        )
        result = await orchestrator.execute(request)

        assert result.execution_order == ["parity", "impact", "report"]
        assert result.tools_executed == ["parity", "impact", "report"]


class TestExecutionOrder:
    """execution_order reflects actual execution sequence."""

    async def test_execution_order_matches_dependency_graph(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["report", "parity"],  # reversed input
        )
        result = await orchestrator.execute(request)

        # Order must always be parity → impact → report regardless of input order
        assert result.execution_order == ["parity", "impact", "report"]


class TestFollowUpContext:
    """Follow-up with updated target_region reuses context."""

    async def test_update_context_changes_target_region(
        self, orchestrator, mock_parity,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["parity"],
        )
        await orchestrator.execute(request)

        ctx = orchestrator.get_context()
        assert ctx["target_region"] == "ap-southeast-7"

        orchestrator.update_context(target_region="eu-west-1")
        ctx = orchestrator.get_context()
        assert ctx["target_region"] == "eu-west-1"

    async def test_context_stores_results(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
        )
        await orchestrator.execute(request)

        ctx = orchestrator.get_context()
        assert "parity_result" in ctx
        assert "impact_result" in ctx
        assert "report" in ctx


class TestErrorHandling:
    """Errors list populated when a tool fails."""

    async def test_tool_failure_recorded_in_errors(self, orchestrator, mock_parity):
        mock_parity.side_effect = RuntimeError("Boom")

        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "parity failed" in result.errors[0]
        assert result.parity_result is None

    async def test_partial_failure_continues(
        self, orchestrator, mock_parity, mock_impact, mock_report,
    ):
        """If impact fails, parity still succeeds and report still attempts."""
        mock_impact.side_effect = RuntimeError("Impact boom")

        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="ap-southeast-7",
        )
        result = await orchestrator.execute(request)

        assert "parity" in result.tools_executed
        assert "impact" not in result.tools_executed
        assert "report" in result.tools_executed
        assert any("impact failed" in e for e in result.errors)


class TestValidation:
    """Invalid region raises ValidationError."""

    async def test_invalid_source_region(self, orchestrator):
        request = OrchestratorRequest(
            source_region="not-a-region-",
            target_region="us-east-1",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "Invalid AWS region code" in result.errors[0]
        assert result.tools_executed == []

    async def test_invalid_target_region(self, orchestrator):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="bad",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "Invalid AWS region code" in result.errors[0]

    async def test_invalid_check_level(self, orchestrator):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="eu-west-1",
            check_level="ultra",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "Invalid check_level" in result.errors[0]

    async def test_invalid_audience(self, orchestrator):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="eu-west-1",
            audience="ceo",
            tools=["parity"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "Invalid audience" in result.errors[0]

    async def test_invalid_tool_name(self, orchestrator):
        request = OrchestratorRequest(
            source_region="us-east-1",
            target_region="eu-west-1",
            tools=["parity", "cost"],
        )
        result = await orchestrator.execute(request)

        assert len(result.errors) == 1
        assert "Invalid tool name" in result.errors[0]
