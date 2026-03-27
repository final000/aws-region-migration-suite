"""Data models for the Cost Comparator."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class ServiceCostComparison(BaseModel):
    """Per-service cost comparison between source and target regions."""

    service: str
    source_cost: float
    target_cost: float
    delta: float
    delta_pct: float
    ratio_source: Literal["pricing_api", "estimated", "pricing_unavailable"]


class CommitmentItem(BaseModel):
    """A region-locked Reserved Instance or Savings Plan."""

    id: str
    type: Literal["reserved_instance", "savings_plan"]
    service: str
    remaining_value: float
    expiration_date: str


class Commitments(BaseModel):
    """Region-locked financial commitments."""

    reserved_instances: list[CommitmentItem] = Field(default_factory=list)
    savings_plans: list[CommitmentItem] = Field(default_factory=list)
    total_stranded_value: float = 0.0


class CostTotals(BaseModel):
    """Aggregate cost totals across all services."""

    source_total: float = 0.0
    target_total: float = 0.0
    delta: float = 0.0
    delta_pct: float = 0.0


class CostComparisonResult(BaseModel):
    """Complete output of the Cost Comparator."""

    source_region: str
    target_region: str
    time_period_days: int = 30
    services: list[ServiceCostComparison] = Field(default_factory=list)
    totals: CostTotals = Field(default_factory=CostTotals)
    commitments: Commitments = Field(default_factory=Commitments)
    data_transfer_estimate: Optional[float] = None
    error: Optional[str] = None
