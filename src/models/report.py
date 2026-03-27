"""Data models for the Report Generator and AI Enrichment Layer."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.models.cost import CostComparisonResult
from src.models.inventory import (
    ClassifiedResource,
    MigrationReadinessResult,
    ResourceInventoryResult,
)
from src.models.parity import ParityResult


class Recommendation(BaseModel):
    """A prioritized remediation recommendation."""

    priority: int
    action: str
    effort: Literal["low", "medium", "high"]
    affected_resources: list[str] = Field(default_factory=list)
    rationale: str = ""


class ValidationEntry(BaseModel):
    """A logged AI output contradiction."""

    timestamp: str
    ai_statement: str
    source_data_reference: str
    contradiction_type: str
    action_taken: Literal["discarded"] = "discarded"


class ReportSections(BaseModel):
    """All sections of the consolidated report."""

    executive_summary: str = ""
    cost_analysis: Optional[CostComparisonResult] = None
    service_gap_analysis: Optional[ParityResult] = None
    resource_impact: Optional[ResourceInventoryResult] = None
    recommendations: list[Recommendation] = Field(default_factory=list)
    migration_readiness: Optional[MigrationReadinessResult] = None


class ReportAppendix(BaseModel):
    """Appendix for large inventories."""

    detailed_resource_list: list[ClassifiedResource] = Field(default_factory=list)


class ConsolidatedReport(BaseModel):
    """Complete output of the Report Generator."""

    source_region: str
    target_region: str
    audience: Literal["executive", "technical", "both"] = "both"
    sections: ReportSections = Field(default_factory=ReportSections)
    validation_log: list[ValidationEntry] = Field(default_factory=list)
    appendix: Optional[ReportAppendix] = None
