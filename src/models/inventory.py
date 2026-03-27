"""Data models for the Impact Assessor resource inventory."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


DiscoveryMethod = Literal["config-based", "resource-explorer", "direct-api-fallback"]
ImpactStatus = Literal["blocked", "impacted", "safe", "review_needed"]


class ResourceAttributes(BaseModel):
    """Detailed attributes retrieved via service-specific describe APIs."""

    instance_type: Optional[str] = None
    engine_version: Optional[str] = None
    configuration: dict[str, Any] = Field(default_factory=dict)


class DiscoveredResource(BaseModel):
    """A resource discovered during inventory."""

    resource_id: str
    resource_type: str
    service: str
    region: str
    tags: dict[str, str] = Field(default_factory=dict)
    attributes: ResourceAttributes = Field(default_factory=ResourceAttributes)


class Dependency(BaseModel):
    """A cross-resource dependency."""

    type: Literal[
        "vpc_peering", "replication", "iam_region_arn", "region_locked_resource"
    ]
    related_resource_id: str
    description: str


class ClassifiedResource(BaseModel):
    """A resource with its migration impact classification."""

    resource: DiscoveredResource
    status: ImpactStatus
    reason: Optional[str] = None
    remediation: Optional[str] = None
    matching_gaps: list = Field(default_factory=list)
    dependencies: list[Dependency] = Field(default_factory=list)


class MigrationReadinessResult(BaseModel):
    """Migration readiness score and breakdown."""

    score: float
    assessment: Literal["ready", "ready_with_caveats", "not_ready"]
    summary: dict[str, int] = Field(
        default_factory=lambda: {
            "total_resources": 0,
            "blocked": 0,
            "impacted": 0,
            "safe": 0,
            "review_needed": 0,
        }
    )
    by_service: dict[str, dict[str, int]] = Field(default_factory=dict)


class ResourceInventoryResult(BaseModel):
    """Complete output of the Impact Assessor."""

    source_region: str
    target_region: str
    discovery_method: DiscoveryMethod
    coverage_limitation_notice: Optional[str] = None
    account_id: Optional[str] = None
    credential_error: Optional[str] = None
    resources: list[ClassifiedResource] = Field(default_factory=list)
    readiness: MigrationReadinessResult = Field(
        default_factory=lambda: MigrationReadinessResult(
            score=0.0, assessment="not_ready"
        )
    )
