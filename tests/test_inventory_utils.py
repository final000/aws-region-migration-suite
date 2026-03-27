"""Tests for large inventory handling utilities."""

from __future__ import annotations

from src.models.inventory import ClassifiedResource, DiscoveredResource
from src.tools.impact_assessor.inventory_utils import (
    LARGE_INVENTORY_THRESHOLD,
    batch_resources,
    build_inventory_summary,
    is_large_inventory,
)


def _classified(
    status: str,
    service: str = "EC2",
    resource_id: str = "r-1",
    reason: str | None = None,
) -> ClassifiedResource:
    return ClassifiedResource(
        resource=DiscoveredResource(
            resource_id=resource_id,
            resource_type=f"AWS::{service}::Instance",
            service=service,
            region="us-east-1",
        ),
        status=status,
        reason=reason,
    )


class TestIsLargeInventory:
    def test_below_threshold(self):
        assert is_large_inventory(500) is False

    def test_above_threshold(self):
        assert is_large_inventory(501) is True

    def test_zero(self):
        assert is_large_inventory(0) is False


class TestBatchResources:
    def test_single_batch(self):
        items = list(range(10))
        batches = batch_resources(items, batch_size=500)
        assert len(batches) == 1
        assert batches[0] == items

    def test_multiple_batches(self):
        items = list(range(1200))
        batches = batch_resources(items, batch_size=500)
        assert len(batches) == 3
        assert len(batches[0]) == 500
        assert len(batches[1]) == 500
        assert len(batches[2]) == 200

    def test_exact_boundary(self):
        items = list(range(500))
        batches = batch_resources(items, batch_size=500)
        assert len(batches) == 1

    def test_empty(self):
        assert batch_resources([]) == []


class TestBuildInventorySummary:
    def test_empty_resources(self):
        summary = build_inventory_summary([])
        assert summary["total_resources"] == 0
        assert summary["by_status"]["blocked"] == 0

    def test_counts_by_status(self):
        resources = [
            _classified("safe", resource_id="s-1"),
            _classified("safe", resource_id="s-2"),
            _classified("blocked", resource_id="b-1"),
            _classified("impacted", resource_id="i-1"),
            _classified("review_needed", resource_id="rn-1"),
        ]
        summary = build_inventory_summary(resources)
        assert summary["total_resources"] == 5
        assert summary["by_status"]["safe"] == 2
        assert summary["by_status"]["blocked"] == 1
        assert summary["by_status"]["impacted"] == 1
        assert summary["by_status"]["review_needed"] == 1

    def test_counts_by_service(self):
        resources = [
            _classified("safe", service="EC2", resource_id="e-1"),
            _classified("blocked", service="Neptune", resource_id="n-1"),
            _classified("safe", service="EC2", resource_id="e-2"),
        ]
        summary = build_inventory_summary(resources)
        assert summary["by_service"]["EC2"]["safe"] == 2
        assert summary["by_service"]["Neptune"]["blocked"] == 1

    def test_top_blocked_capped_at_10(self):
        resources = [
            _classified("blocked", resource_id=f"b-{i}", reason=f"reason-{i}")
            for i in range(15)
        ]
        summary = build_inventory_summary(resources)
        assert len(summary["top_blocked"]) == 10

    def test_top_impacted_capped_at_10(self):
        resources = [
            _classified("impacted", resource_id=f"i-{i}", reason=f"reason-{i}")
            for i in range(15)
        ]
        summary = build_inventory_summary(resources)
        assert len(summary["top_impacted"]) == 10

    def test_top_blocked_includes_reason(self):
        resources = [_classified("blocked", resource_id="b-1", reason="Service unavailable")]
        summary = build_inventory_summary(resources)
        assert summary["top_blocked"][0]["reason"] == "Service unavailable"

    def test_large_inventory_flag(self):
        resources = [_classified("safe", resource_id=f"s-{i}") for i in range(501)]
        summary = build_inventory_summary(resources)
        assert summary["is_large_inventory"] is True

    def test_small_inventory_flag(self):
        resources = [_classified("safe", resource_id=f"s-{i}") for i in range(100)]
        summary = build_inventory_summary(resources)
        assert summary["is_large_inventory"] is False
