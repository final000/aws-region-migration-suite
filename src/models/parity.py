"""Data models for the Parity Analyzer."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class ServiceGap(BaseModel):
    """A service available in source but absent from target (Layer 0/1)."""

    service: str
    layer: Literal["service"] = "service"
    confidence: Literal[
        "verified via live AWS API",
        "aws_knowledge_catalog",
        "verified via aws_knowledge_catalog + live AWS API",
    ] = "verified via live AWS API"
    detected_by: list[str] = Field(default_factory=lambda: ["layer1"])


class SubServiceGap(BaseModel):
    """A sub-service endpoint available in source but absent from target (Layer 0/2)."""

    service: str
    sub_service: str
    endpoint_key: str
    layer: Literal["sub_service"] = "sub_service"
    confidence: Literal[
        "verified via live AWS API",
        "aws_knowledge_catalog",
        "verified via aws_knowledge_catalog + live AWS API",
    ] = "verified via live AWS API"
    detected_by: list[str] = Field(default_factory=lambda: ["layer2"])


class FeatureGap(BaseModel):
    """A feature available in source but absent from target (Layer 0/3)."""

    service: str
    feature: str
    layer: Literal["feature"] = "feature"
    detection_method: Literal["api_call", "curated", "knowledge_catalog"]
    confidence: Literal[
        "verified via live AWS API",
        "curated data",
        "aws_knowledge_catalog",
        "verified via aws_knowledge_catalog + live AWS API",
    ]
    last_verified: Optional[str] = None
    is_stale: Optional[bool] = None


class SkuGap(BaseModel):
    """An instance type or SKU available in source but absent from target (Layer 4)."""

    service: str
    sku: str
    instance_type: Optional[str] = None
    layer: Literal["sku"] = "sku"
    confidence: Literal["verified via live AWS API"] = "verified via live AWS API"


class StaleEntry(BaseModel):
    """A curated feature override entry flagged as stale."""

    service: str
    feature: str
    last_verified: str
    source_url: str


class CrossValidationDiscrepancy(BaseModel):
    """A mismatch between Layer 0 (Knowledge MCP) and a live API layer."""

    service: str
    feature: Optional[str] = None
    layer0_status: str
    live_api_status: str
    resolution: Literal["live_api_wins"] = "live_api_wins"
    note: str


class ParitySummary(BaseModel):
    """Summary counts of parity gaps by severity."""

    total_gaps: int = 0
    by_severity: dict[str, int] = Field(
        default_factory=lambda: {
            "service": 0,
            "sub_service": 0,
            "feature": 0,
            "sku": 0,
        }
    )


class ParityGaps(BaseModel):
    """Gaps grouped by detection layer."""

    service_level: list[ServiceGap] = Field(default_factory=list)
    sub_service_level: list[SubServiceGap] = Field(default_factory=list)
    feature_level: list[FeatureGap] = Field(default_factory=list)
    sku_level: list[SkuGap] = Field(default_factory=list)


class ParityResult(BaseModel):
    """Complete output of the Parity Analyzer."""

    source_region: str
    target_region: str
    check_level: str
    gaps: ParityGaps = Field(default_factory=ParityGaps)
    summary: ParitySummary = Field(default_factory=ParitySummary)
    stale_overrides: list[StaleEntry] = Field(default_factory=list)
    knowledge_mcp_unavailable: bool = False
    credential_error: Optional[str] = None
    cross_validation_discrepancies: list[CrossValidationDiscrepancy] = Field(
        default_factory=list
    )
