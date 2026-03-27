"""Scenario tests for the Impact Assessor classification pipeline.

Each scenario builds realistic resources and parity gaps, then runs the
classifier to verify correct classification, reasons, and remediation.
These tests exercise the full classify_resources path without any AWS
API calls.
"""

from __future__ import annotations

import pytest

from src.models.inventory import (
    ClassifiedResource,
    DiscoveredResource,
    ResourceAttributes,
)
from src.models.parity import (
    FeatureGap,
    ParityGaps,
    ServiceGap,
    SkuGap,
    SubServiceGap,
)
from src.tools.impact_assessor.classifier import classify_resources
from src.tools.impact_assessor.readiness import calculate_readiness


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resource(
    resource_id: str,
    resource_type: str,
    service: str,
    instance_type: str | None = None,
    config: dict | None = None,
) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=resource_id,
        resource_type=resource_type,
        service=service,
        region="ap-southeast-1",
        attributes=ResourceAttributes(
            instance_type=instance_type,
            configuration=config or {},
        ),
    )


# ---------------------------------------------------------------------------
# Scenario 1: Lambda SnapStart + ESM with MSK
# ---------------------------------------------------------------------------


class TestScenario1LambdaSnapStartAndMskEsm:
    """Lambda with SnapStart → blocked (feature gap).
    Lambda ESM with MSK source → blocked (feature gap).
    """

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            feature_level=[
                FeatureGap(
                    service="Lambda",
                    feature="SnapStart",
                    detection_method="curated",
                    confidence="curated data",
                ),
                FeatureGap(
                    service="Lambda",
                    feature="ESM — Amazon MSK",
                    detection_method="api_call",
                    confidence="verified via live AWS API",
                ),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource(
                "fn-snapstart",
                "AWS::Lambda::Function",
                "Lambda",
                config={
                    "Configuration": {
                        "SnapStart": {"ApplyOn": "PublishedVersions"}
                    }
                },
            ),
            _resource(
                "esm-msk-001",
                "AWS::Lambda::EventSourceMapping",
                "Lambda",
                config={
                    "EventSourceArn": "arn:aws:kafka:ap-southeast-1:123456789012:cluster/my-cluster/abc-123",
                },
            ),
        ]

    def test_snapstart_lambda_blocked(self, gaps, resources):
        result = classify_resources(resources, gaps)
        fn = next(c for c in result.classified_resources if c.resource.resource_id == "fn-snapstart")
        assert fn.status == "blocked"
        assert "SnapStart" in fn.reason

    def test_msk_esm_blocked(self, gaps, resources):
        result = classify_resources(resources, gaps)
        esm = next(c for c in result.classified_resources if c.resource.resource_id == "esm-msk-001")
        assert esm.status == "blocked"
        assert "MSK" in esm.reason

    def test_both_have_remediation(self, gaps, resources):
        result = classify_resources(resources, gaps)
        for cr in result.classified_resources:
            assert cr.remediation is not None


# ---------------------------------------------------------------------------
# Scenario 2: EC2 with p4d.24xlarge (SKU gap)
# ---------------------------------------------------------------------------


class TestScenario2Ec2SkuGap:
    """EC2 instance using p4d.24xlarge → blocked (SKU gap), suggest alternative."""

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            sku_level=[
                SkuGap(service="EC2", sku="p4d.24xlarge", instance_type="p4d.24xlarge"),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource(
                "i-p4d-001",
                "AWS::EC2::Instance",
                "EC2",
                instance_type="p4d.24xlarge",
            ),
        ]

    def test_p4d_blocked(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "blocked"
        assert "p4d.24xlarge" in cr.reason

    def test_alternative_suggested(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        # The heuristic should suggest p5d.24xlarge or similar next-gen
        assert cr.remediation is not None
        assert "p5d.24xlarge" in cr.remediation or "Consider migrating" in cr.remediation


# ---------------------------------------------------------------------------
# Scenario 3: Neptune cluster (service-level gap)
# ---------------------------------------------------------------------------


class TestScenario3NeptuneServiceGap:
    """Neptune cluster → blocked (service-level gap)."""

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            service_level=[
                ServiceGap(service="Amazon Neptune"),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource(
                "neptune-cluster-001",
                "AWS::Neptune::DBCluster",
                "Neptune",
            ),
        ]

    def test_neptune_blocked(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "blocked"
        assert "Amazon Neptune" in cr.reason

    def test_matching_gap_attached(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert len(cr.matching_gaps) == 1
        assert cr.matching_gaps[0]["service"] == "Amazon Neptune"

    def test_remediation_present(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert "alternative" in cr.remediation.lower() or "wait" in cr.remediation.lower()


# ---------------------------------------------------------------------------
# Scenario 4: Standard EC2 + S3 + DynamoDB → all safe
# ---------------------------------------------------------------------------


class TestScenario4AllSafe:
    """Standard resources with no matching gaps → all safe."""

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        # Gaps exist but don't affect these resources
        return ParityGaps(
            service_level=[
                ServiceGap(service="Amazon Neptune"),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource("i-ec2-001", "AWS::EC2::Instance", "EC2", instance_type="m6i.large"),
            _resource("bucket-001", "AWS::S3::Bucket", "S3"),
            _resource("table-001", "AWS::DynamoDB::Table", "DynamoDB"),
        ]

    def test_all_safe(self, gaps, resources):
        result = classify_resources(resources, gaps)
        for cr in result.classified_resources:
            assert cr.status == "safe", f"{cr.resource.resource_id} should be safe"

    def test_no_unmapped(self, gaps, resources):
        result = classify_resources(resources, gaps)
        assert len(result.unmapped_resources) == 0

    def test_readiness_score_100(self, gaps, resources):
        result = classify_resources(resources, gaps)
        readiness = calculate_readiness(result.classified_resources)
        assert readiness.score == 100.0
        assert readiness.assessment == "ready"


# ---------------------------------------------------------------------------
# Scenario 5: API Gateway v2 WebSocket API → blocked
# ---------------------------------------------------------------------------


class TestScenario5ApiGatewayWebSocket:
    """API Gateway v2 with ProtocolType=WEBSOCKET → blocked (feature gap)."""

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            feature_level=[
                FeatureGap(
                    service="API Gateway",
                    feature="WebSockets API",
                    detection_method="curated",
                    confidence="curated data",
                ),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource(
                "ws-api-001",
                "AWS::ApiGatewayV2::Api",
                "API Gateway",
                config={"ProtocolType": "WEBSOCKET"},
            ),
            # HTTP API should be safe (different protocol)
            _resource(
                "http-api-001",
                "AWS::ApiGatewayV2::Api",
                "API Gateway",
                config={"ProtocolType": "HTTP"},
            ),
        ]

    def test_websocket_blocked(self, gaps, resources):
        result = classify_resources(resources, gaps)
        ws = next(c for c in result.classified_resources if c.resource.resource_id == "ws-api-001")
        assert ws.status == "blocked"
        assert "WebSockets API" in ws.reason

    def test_http_api_safe(self, gaps, resources):
        result = classify_resources(resources, gaps)
        http = next(c for c in result.classified_resources if c.resource.resource_id == "http-api-001")
        assert http.status == "safe"


# ---------------------------------------------------------------------------
# Scenario 6: Mixed account → verify readiness score
# ---------------------------------------------------------------------------


class TestScenario6MixedReadinessScore:
    """Mixed account with blocked, safe, and review_needed resources.
    Verify readiness score formula:
      score = clamp(100*(safe/total) - 30*(blocked/total) - 10*(impacted/total), 0, 100)
    """

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            service_level=[
                ServiceGap(service="Amazon Neptune"),
            ],
            sku_level=[
                SkuGap(service="EC2", sku="p3.2xlarge", instance_type="p3.2xlarge"),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            # 1 blocked (Neptune)
            _resource("neptune-001", "AWS::Neptune::DBCluster", "Neptune"),
            # 1 blocked (SKU gap)
            _resource("i-p3-001", "AWS::EC2::Instance", "EC2", instance_type="p3.2xlarge"),
            # 3 safe
            _resource("i-m6i-001", "AWS::EC2::Instance", "EC2", instance_type="m6i.large"),
            _resource("bucket-001", "AWS::S3::Bucket", "S3"),
            _resource("table-001", "AWS::DynamoDB::Table", "DynamoDB"),
        ]

    def test_classification_counts(self, gaps, resources):
        result = classify_resources(resources, gaps)
        blocked = [c for c in result.classified_resources if c.status == "blocked"]
        safe = [c for c in result.classified_resources if c.status == "safe"]
        assert len(blocked) == 2
        assert len(safe) == 3

    def test_readiness_score_formula(self, gaps, resources):
        result = classify_resources(resources, gaps)
        readiness = calculate_readiness(result.classified_resources)
        # 5 total: 3 safe, 2 blocked, 0 impacted
        # score = 100*(3/5) - 30*(2/5) - 10*(0/5) = 60 - 12 = 48
        assert readiness.score == pytest.approx(48.0, abs=0.1)
        assert readiness.assessment == "not_ready"

    def test_readiness_summary(self, gaps, resources):
        result = classify_resources(resources, gaps)
        readiness = calculate_readiness(result.classified_resources)
        assert readiness.summary["total_resources"] == 5
        assert readiness.summary["blocked"] == 2
        assert readiness.summary["safe"] == 3

    def test_by_service_breakdown(self, gaps, resources):
        result = classify_resources(resources, gaps)
        readiness = calculate_readiness(result.classified_resources)
        assert "Neptune" in readiness.by_service
        assert readiness.by_service["Neptune"]["blocked"] == 1
        assert "EC2" in readiness.by_service
        assert readiness.by_service["EC2"]["blocked"] == 1
        assert readiness.by_service["EC2"]["safe"] == 1


# ---------------------------------------------------------------------------
# Scenario 7: Unmapped resource (FSx OpenZFS)
# ---------------------------------------------------------------------------


class TestScenario7UnmappedResource:
    """FSx OpenZFS → unmapped, appears in unmapped_resources with candidate_gaps."""

    @pytest.fixture()
    def gaps(self) -> ParityGaps:
        return ParityGaps(
            service_level=[
                ServiceGap(service="Amazon FSx"),
            ],
        )

    @pytest.fixture()
    def resources(self) -> list[DiscoveredResource]:
        return [
            _resource(
                "fs-openzfs-001",
                "AWS::FSx::FileSystem",
                "FSx",
                config={"FileSystemType": "OPENZFS"},
            ),
        ]

    def test_unmapped_resource_detected(self, gaps, resources):
        result = classify_resources(resources, gaps)
        assert len(result.unmapped_resources) == 1
        assert result.unmapped_resources[0].resource_type == "AWS::FSx::FileSystem"

    def test_candidate_gaps_populated(self, gaps, resources):
        result = classify_resources(resources, gaps)
        unmapped = result.unmapped_resources[0]
        # "fsx" keyword should match "Amazon FSx" service gap
        assert len(unmapped.candidate_gaps) > 0
        assert any("FSx" in c for c in unmapped.candidate_gaps)

    def test_classified_as_review_needed(self, gaps, resources):
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "review_needed"
        assert "mapping registry" in cr.reason.lower()

    def test_unmapped_with_no_matching_gaps_is_safe(self):
        """An unmapped resource with no candidate gaps → safe."""
        gaps = ParityGaps()  # No gaps at all
        resources = [
            _resource("fs-openzfs-002", "AWS::FSx::FileSystem", "FSx"),
        ]
        result = classify_resources(resources, gaps)
        cr = result.classified_resources[0]
        assert cr.status == "safe"
        assert len(result.unmapped_resources) == 1
        assert result.unmapped_resources[0].candidate_gaps == []
