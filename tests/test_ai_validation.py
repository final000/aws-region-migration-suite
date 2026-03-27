"""Tests for the AI Output Validation layer (src/ai/validation.py).

Validates that AI-generated text is checked against source deterministic
data and contradictions are discarded and logged.

Requirements: 18.1, 18.2
"""

from __future__ import annotations

from src.ai.validation import ValidationResult, validate_enrichment
from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    MigrationReadinessResult,
    ResourceInventoryResult,
)
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ParityResult,
    ParitySummary,
    ServiceGap,
    SkuGap,
)
from src.models.report import ValidationEntry


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parity_with_service_gaps() -> ParityResult:
    """Parity result with 3 service-level gaps."""
    return ParityResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        check_level="feature",
        gaps=ParityGaps(
            service_level=[
                ServiceGap(service="Amazon Neptune"),
                ServiceGap(service="Amazon DocumentDB"),
            ],
            feature_level=[
                FeatureGap(
                    service="Lambda",
                    feature="SnapStart",
                    detection_method="curated",
                    confidence="curated data",
                ),
            ],
        ),
        summary=ParitySummary(
            total_gaps=3,
            by_severity={"service": 2, "sub_service": 0, "feature": 1, "sku": 0},
        ),
    )


def _inventory_with_blocked() -> ResourceInventoryResult:
    """Inventory with a blocked Neptune resource."""
    return ResourceInventoryResult(
        source_region="ap-southeast-1",
        target_region="ap-southeast-7",
        discovery_method="direct-api-fallback",
        resources=[
            ClassifiedResource(
                resource=DiscoveredResource(
                    resource_id="arn:aws:neptune:ap-southeast-1:123:db/my-db",
                    resource_type="AWS::Neptune::DBCluster",
                    service="Neptune",
                    region="ap-southeast-1",
                ),
                status="blocked",
                reason="Service unavailable in target region",
            ),
            ClassifiedResource(
                resource=DiscoveredResource(
                    resource_id="arn:aws:s3:::my-bucket",
                    resource_type="AWS::S3::Bucket",
                    service="S3",
                    region="ap-southeast-1",
                ),
                status="safe",
            ),
        ],
        readiness=MigrationReadinessResult(
            score=35.0,
            assessment="not_ready",
            summary={
                "total_resources": 2,
                "blocked": 1,
                "impacted": 0,
                "safe": 1,
                "review_needed": 0,
            },
        ),
    )


def _empty_parity() -> ParityResult:
    return ParityResult(
        source_region="us-east-1",
        target_region="ap-southeast-7",
        check_level="feature",
    )


# ---------------------------------------------------------------------------
# Test: service available when it's a gap → contradiction detected
# ---------------------------------------------------------------------------

class TestServiceAvailableContradiction:
    def test_claims_service_available_when_gap(self) -> None:
        parity = _parity_with_service_gaps()
        text = "Amazon Neptune is available in the target region. Migration looks good."
        result = validate_enrichment(text, parity)

        assert not result.is_valid
        assert len(result.entries) == 1
        assert result.entries[0].contradiction_type == "service_available_when_gap"
        assert "Amazon Neptune" not in result.validated_text

    def test_multiple_service_contradictions(self) -> None:
        parity = _parity_with_service_gaps()
        text = (
            "Amazon Neptune is available in ap-southeast-7. "
            "Amazon DocumentDB is also available there."
        )
        result = validate_enrichment(text, parity)

        assert not result.is_valid
        assert len(result.entries) == 2
        types = {e.contradiction_type for e in result.entries}
        assert types == {"service_available_when_gap"}


# ---------------------------------------------------------------------------
# Test: resource safe when it's blocked → contradiction detected
# ---------------------------------------------------------------------------

class TestResourceSafeContradiction:
    def test_claims_resource_safe_when_blocked(self) -> None:
        parity = _parity_with_service_gaps()
        inventory = _inventory_with_blocked()
        text = "Neptune resources are safe to migrate without changes."
        result = validate_enrichment(text, parity, inventory)

        assert not result.is_valid
        safe_entries = [
            e for e in result.entries
            if e.contradiction_type == "resource_safe_when_blocked"
        ]
        assert len(safe_entries) >= 1
        assert "Neptune" not in result.validated_text or "safe" not in result.validated_text


# ---------------------------------------------------------------------------
# Test: "no gaps" when gaps exist → contradiction detected
# ---------------------------------------------------------------------------

class TestNoGapsContradiction:
    def test_claims_no_gaps_when_gaps_exist(self) -> None:
        parity = _parity_with_service_gaps()
        text = "There are no gaps between the source and target regions."
        result = validate_enrichment(text, parity)

        assert not result.is_valid
        no_gap_entries = [
            e for e in result.entries
            if e.contradiction_type == "no_gaps_when_gaps_exist"
        ]
        assert len(no_gap_entries) == 1
        assert "no gaps" not in result.validated_text.lower()

    def test_no_parity_gaps_variant(self) -> None:
        parity = _parity_with_service_gaps()
        text = "No parity gaps were detected."
        result = validate_enrichment(text, parity)

        assert not result.is_valid
        assert any(
            e.contradiction_type == "no_gaps_when_gaps_exist"
            for e in result.entries
        )

    def test_no_gaps_allowed_when_zero_gaps(self) -> None:
        parity = _empty_parity()
        text = "No parity gaps were detected between the regions."
        result = validate_enrichment(text, parity)

        assert result.is_valid
        assert len(result.entries) == 0
        assert result.validated_text == text


# ---------------------------------------------------------------------------
# Test: incorrect gap count → contradiction detected
# ---------------------------------------------------------------------------

class TestGapCountContradiction:
    def test_wrong_gap_count(self) -> None:
        parity = _parity_with_service_gaps()  # total_gaps = 3
        text = "Analysis found 10 gaps in the target region."
        result = validate_enrichment(text, parity)

        assert not result.is_valid
        count_entries = [
            e for e in result.entries
            if e.contradiction_type == "incorrect_gap_count"
        ]
        assert len(count_entries) >= 1

    def test_correct_gap_count_passes(self) -> None:
        parity = _parity_with_service_gaps()  # total_gaps = 3
        text = "Analysis found 3 gap(s) in the target region."
        result = validate_enrichment(text, parity)

        count_entries = [
            e for e in result.entries
            if e.contradiction_type == "incorrect_gap_count"
        ]
        assert len(count_entries) == 0


# ---------------------------------------------------------------------------
# Test: valid text passes through unchanged
# ---------------------------------------------------------------------------

class TestValidTextPassthrough:
    def test_clean_text_unchanged(self) -> None:
        parity = _parity_with_service_gaps()
        text = (
            "Parity analysis found 3 gap(s) between ap-southeast-1 and ap-southeast-7. "
            "Amazon Neptune is unavailable in the target region. "
            "Lambda SnapStart is a feature-level gap."
        )
        result = validate_enrichment(text, parity)

        assert result.is_valid
        assert result.validated_text == text
        assert result.entries == []

    def test_empty_text(self) -> None:
        parity = _parity_with_service_gaps()
        result = validate_enrichment("", parity)

        assert result.is_valid
        assert result.validated_text == ""
        assert result.entries == []


# ---------------------------------------------------------------------------
# Test: validation log entries have correct structure
# ---------------------------------------------------------------------------

class TestValidationEntryStructure:
    def test_entry_fields(self) -> None:
        parity = _parity_with_service_gaps()
        text = "Amazon Neptune is available in the target region."
        result = validate_enrichment(text, parity)

        assert len(result.entries) >= 1
        entry = result.entries[0]

        # All required fields present
        assert isinstance(entry.timestamp, str)
        assert len(entry.timestamp) > 0
        # ISO 8601 timestamp should contain 'T' and timezone info
        assert "T" in entry.timestamp

        assert isinstance(entry.ai_statement, str)
        assert len(entry.ai_statement) > 0

        assert isinstance(entry.source_data_reference, str)
        assert len(entry.source_data_reference) > 0

        assert isinstance(entry.contradiction_type, str)
        assert entry.contradiction_type in {
            "service_available_when_gap",
            "resource_safe_when_blocked",
            "no_gaps_when_gaps_exist",
            "incorrect_gap_count",
        }

        assert entry.action_taken == "discarded"

    def test_entry_serializes_correctly(self) -> None:
        parity = _parity_with_service_gaps()
        text = "Amazon Neptune is available in the target region."
        result = validate_enrichment(text, parity)

        entry = result.entries[0]
        d = entry.model_dump()
        assert set(d.keys()) == {
            "timestamp",
            "ai_statement",
            "source_data_reference",
            "contradiction_type",
            "action_taken",
        }


# ---------------------------------------------------------------------------
# Test: ValidationResult.is_valid is True when no contradictions
# ---------------------------------------------------------------------------

class TestIsValidFlag:
    def test_is_valid_true_when_clean(self) -> None:
        parity = _empty_parity()
        text = "No parity gaps were detected."
        result = validate_enrichment(text, parity)

        assert result.is_valid is True
        assert result.entries == []

    def test_is_valid_false_when_contradiction(self) -> None:
        parity = _parity_with_service_gaps()
        text = "There are no gaps between the regions."
        result = validate_enrichment(text, parity)

        assert result.is_valid is False
        assert len(result.entries) > 0

    def test_validation_result_is_pydantic_model(self) -> None:
        result = ValidationResult(validated_text="clean", entries=[], is_valid=True)
        d = result.model_dump()
        assert "validated_text" in d
        assert "entries" in d
        assert "is_valid" in d
