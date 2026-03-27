"""Scenario tests: ap-southeast-1 (Singapore) vs ap-southeast-7 (Thailand).

These tests use mocked AWS responses that mirror known real-world
differences between the two regions, validating that the Parity Analyzer
correctly detects gaps at every layer.

Known differences (as of early 2026):
- Service-level: Neptune, DocumentDB, Lightsail, AppRunner, CloudShell,
  WorkSpaces, etc. are in Singapore but not Thailand.
- Sub-service (botocore endpoints): 129 endpoint entries in SE-1 missing
  from SE-7 including codepipeline, emr-serverless, vpc-lattice, etc.
- Feature-level: API Gateway v2 (HTTP APIs), Lambda ESM for MSK, and
  Aurora Serverless v2 are available in Singapore but not Thailand.
- SKU-level: Older EC2 instance families (t2, m4, c4, r4, m1, etc.) and
  GPU instances (p4d, p3) are in Singapore but not Thailand.
"""

from __future__ import annotations

from datetime import date
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.models.parity import (
    FeatureGap,
    ParityResult,
    ServiceGap,
    SkuGap,
    StaleEntry,
    SubServiceGap,
)
from src.tools.parity_analyzer.analyzer import run_parity_analysis
from src.tools.parity_analyzer.layer1_ssm import detect_service_gaps
from src.tools.parity_analyzer.layer2_botocore import detect_sub_service_gaps
from src.tools.parity_analyzer.layer3_features import (
    _detect_api_gaps,
    _detect_curated_gaps,
    detect_feature_gaps,
)
from src.tools.parity_analyzer.layer4_sku import detect_sku_gaps
from src.tools.parity_analyzer.overrides import FeatureOverrideEntry

# =========================================================================
# Realistic mock data for ap-southeast-1 vs ap-southeast-7
# =========================================================================


@pytest.fixture(autouse=True)
def _always_valid_credentials():
    """All parity scenario tests assume valid credentials."""
    from src.utils.validation import CredentialCheckResult

    valid = CredentialCheckResult(
        valid=True, account_id="123456789012",
        arn="arn:aws:iam::123456789012:user/test",
    )
    with patch("src.utils.validation.check_aws_credentials", AsyncMock(return_value=valid)):
        yield


SOURCE = "ap-southeast-1"
TARGET = "ap-southeast-7"

# --- Layer 1: SSM service sets ---
# Singapore has ~181 services; Thailand has ~116.
# We model a representative subset focusing on known gaps.
SSM_SERVICES = {
    SOURCE: {
        "ec2", "s3", "lambda", "rds", "ecs", "eks", "dynamodb", "sqs", "sns",
        "cloudformation", "cloudwatch", "iam", "kms", "secretsmanager",
        "elasticloadbalancing", "autoscaling", "apigateway", "stepfunctions",
        "kinesis", "glue", "athena", "redshift", "elasticache", "route53",
        "cloudfront", "acm", "waf", "shield", "guardduty", "inspector",
        # Services present in SE-1 but NOT in SE-7
        "neptune", "docdb", "lightsail", "apprunner", "cloudshell",
        "workspaces", "cloud9", "quicksight", "comprehend", "rekognition",
        "textract", "translate", "polly", "personalize", "forecast",
        "pinpoint", "grafana", "vpc-lattice", "emr-serverless",
        "codepipeline", "codebuild", "codecommit", "codeartifact",
        "glacier", "dax", "memorydb", "cloudhsm",
    },
    TARGET: {
        "ec2", "s3", "lambda", "rds", "ecs", "eks", "dynamodb", "sqs", "sns",
        "cloudformation", "cloudwatch", "iam", "kms", "secretsmanager",
        "elasticloadbalancing", "autoscaling", "apigateway", "stepfunctions",
        "kinesis", "glue", "athena", "redshift", "elasticache", "route53",
        "cloudfront", "acm", "waf", "shield", "guardduty", "inspector",
    },
}

# Services we expect to be flagged as gaps
EXPECTED_SERVICE_GAPS = SSM_SERVICES[SOURCE] - SSM_SERVICES[TARGET]

# --- Layer 2: botocore endpoints (subset) ---
BOTOCORE_PARTITIONS = [
    {
        "partition": "aws",
        "services": {
            "ec2": {"endpoints": {SOURCE: {}, TARGET: {}}},
            "lambda": {"endpoints": {SOURCE: {}, TARGET: {}}},
            "rds": {"endpoints": {SOURCE: {}, TARGET: {}}},
            "apigateway": {"endpoints": {SOURCE: {}, TARGET: {}}},
            "s3": {"endpoints": {SOURCE: {}, TARGET: {}}},
            "dynamodb": {"endpoints": {SOURCE: {}, TARGET: {}}},
            # Sub-services in SE-1 but NOT SE-7
            "neptune": {"endpoints": {SOURCE: {}}},
            "docdb": {"endpoints": {SOURCE: {}}},
            "lightsail": {"endpoints": {SOURCE: {}}},
            "apprunner": {"endpoints": {SOURCE: {}}},
            "codepipeline": {"endpoints": {SOURCE: {}}},
            "codebuild": {"endpoints": {SOURCE: {}}},
            "codecommit": {"endpoints": {SOURCE: {}}},
            "emr-serverless": {"endpoints": {SOURCE: {}}},
            "vpc-lattice": {"endpoints": {SOURCE: {}}},
            "memory-db": {"endpoints": {SOURCE: {}}},
            "grafana": {"endpoints": {SOURCE: {}}},
            "quicksight": {"endpoints": {SOURCE: {}}},
            "email": {"endpoints": {SOURCE: {}}},  # SES
        },
    }
]

EXPECTED_SUB_SERVICE_GAPS = {
    "neptune", "docdb", "lightsail", "apprunner", "codepipeline",
    "codebuild", "codecommit", "emr-serverless", "vpc-lattice",
    "memory-db", "grafana", "quicksight", "email",
}

# --- Layer 4: EC2 instance types ---
# Singapore has ~801 instance types; Thailand has ~285.
# Older families (t2, m4, c4, r4, m1, p3, p4d) are NOT in Thailand.
EC2_INSTANCE_TYPES = {
    SOURCE: {
        # Current gen (both regions)
        "t3.micro", "t3.small", "t3.medium", "t3.large",
        "t4g.micro", "t4g.small", "t4g.medium",
        "m6g.medium", "m6g.large", "m6g.xlarge",
        "m7g.medium", "m7g.large", "m7g.xlarge",
        "c6g.medium", "c6g.large", "c6g.xlarge",
        "c7g.medium", "c7g.large",
        "r6g.medium", "r6g.large",
        "r7g.medium", "r7g.large",
        # Older gen (Singapore only)
        "t2.micro", "t2.small", "t2.medium", "t2.large",
        "m4.large", "m4.xlarge", "m4.2xlarge",
        "c4.large", "c4.xlarge", "c4.2xlarge",
        "r4.large", "r4.xlarge",
        "m1.small", "m1.medium", "m1.large",
        "m3.medium", "m3.large",
        # GPU (Singapore only)
        "p3.2xlarge", "p3.8xlarge",
        "p4d.24xlarge",
        "g4dn.xlarge", "g4dn.2xlarge",
    },
    TARGET: {
        # Current gen only
        "t3.micro", "t3.small", "t3.medium", "t3.large",
        "t4g.micro", "t4g.small", "t4g.medium",
        "m6g.medium", "m6g.large", "m6g.xlarge",
        "m7g.medium", "m7g.large", "m7g.xlarge",
        "c6g.medium", "c6g.large", "c6g.xlarge",
        "c7g.medium", "c7g.large",
        "r6g.medium", "r6g.large",
        "r7g.medium", "r7g.large",
    },
}

EXPECTED_EC2_SKU_GAPS = EC2_INSTANCE_TYPES[SOURCE] - EC2_INSTANCE_TYPES[TARGET]

# --- Layer 4: RDS instance classes ---
RDS_INSTANCE_CLASSES = {
    SOURCE: {"db.r5.large", "db.r6g.large", "db.r7g.large", "db.t3.micro", "db.t3.small",
             "db.m4.large", "db.m5.large", "db.m6g.large", "db.r4.large"},
    TARGET: {"db.r6g.large", "db.r7g.large", "db.t3.micro", "db.t3.small",
             "db.m5.large", "db.m6g.large"},
}

EXPECTED_RDS_SKU_GAPS = RDS_INSTANCE_CLASSES[SOURCE] - RDS_INSTANCE_CLASSES[TARGET]


# =========================================================================
# Patch targets
# =========================================================================

_L1_PATCH = "src.tools.parity_analyzer.layer1_ssm._list_services_for_region"
_L2_PATCH = "src.tools.parity_analyzer.layer2_botocore._load_endpoints_data"
_L3_API_PATCH = "src.tools.parity_analyzer.layer3_features.boto3.client"
_L3_OVERRIDES_PATCH = "src.tools.parity_analyzer.layer3_features.load_feature_overrides"
_L4_EC2_PATCH = "src.tools.parity_analyzer.layer4_sku._get_ec2_instance_types"
_L4_RDS_PATCH = "src.tools.parity_analyzer.layer4_sku._get_rds_instance_classes"
_L4_ELASTICACHE_PATCH = "src.tools.parity_analyzer.layer4_sku._get_elasticache_node_types"


def _mock_ssm(region: str) -> set[str]:
    return SSM_SERVICES.get(region, set())


def _mock_ec2_types(region: str) -> set[str]:
    return EC2_INSTANCE_TYPES.get(region, set())


def _mock_rds_classes(region: str) -> set[str]:
    return RDS_INSTANCE_CLASSES.get(region, set())


def _mock_elasticache(region: str) -> set[str]:
    # Same in both regions for this scenario
    return {"cache.r6g.large", "cache.m6g.large"}


# =========================================================================
# Layer 1 — Service-level gaps (CloudShell, Neptune, etc.)
# =========================================================================


class TestLayer1ServiceGaps:
    """Validate that Layer 1 detects known service-level gaps between
    ap-southeast-1 and ap-southeast-7."""

    @pytest.mark.asyncio
    async def test_detects_all_expected_service_gaps(self) -> None:
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        gap_names = {g.service for g in gaps}
        assert gap_names == EXPECTED_SERVICE_GAPS

    @pytest.mark.asyncio
    async def test_cloudshell_detected_as_gap(self) -> None:
        """CloudShell is a known gap — available in Singapore, not Thailand."""
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        gap_names = {g.service for g in gaps}
        assert "cloudshell" in gap_names

    @pytest.mark.asyncio
    async def test_neptune_detected_as_gap(self) -> None:
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        gap_names = {g.service for g in gaps}
        assert "neptune" in gap_names

    @pytest.mark.asyncio
    async def test_docdb_detected_as_gap(self) -> None:
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        gap_names = {g.service for g in gaps}
        assert "docdb" in gap_names

    @pytest.mark.asyncio
    async def test_core_services_not_flagged(self) -> None:
        """EC2, S3, Lambda, RDS, ECS, EKS should NOT be gaps."""
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        gap_names = {g.service for g in gaps}
        for svc in ["ec2", "s3", "lambda", "rds", "ecs", "eks"]:
            assert svc not in gap_names

    @pytest.mark.asyncio
    async def test_all_gaps_have_correct_confidence(self) -> None:
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET)

        for gap in gaps:
            assert gap.confidence == "verified via live AWS API"
            assert gap.layer == "service"

    @pytest.mark.asyncio
    async def test_services_filter_narrows_to_database_gaps(self) -> None:
        """Filter to database services — should only get neptune, docdb, dax."""
        db_filter = ["neptune", "docdb", "dax", "rds", "dynamodb"]
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            gaps = await detect_service_gaps(SOURCE, TARGET, services_filter=db_filter)

        gap_names = {g.service for g in gaps}
        assert gap_names == {"neptune", "docdb", "dax"}
        # rds and dynamodb are in both regions
        assert "rds" not in gap_names


# =========================================================================
# Layer 2 — Sub-service endpoint gaps
# =========================================================================


class TestLayer2SubServiceGaps:
    """Validate that Layer 2 detects known botocore endpoint gaps."""

    @pytest.mark.asyncio
    async def test_detects_expected_sub_service_gaps(self) -> None:
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        gap_services = {g.service for g in gaps}
        assert gap_services == EXPECTED_SUB_SERVICE_GAPS

    @pytest.mark.asyncio
    async def test_codepipeline_detected_as_gap(self) -> None:
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        gap_services = {g.service for g in gaps}
        assert "codepipeline" in gap_services

    @pytest.mark.asyncio
    async def test_vpc_lattice_detected_as_gap(self) -> None:
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        gap_services = {g.service for g in gaps}
        assert "vpc-lattice" in gap_services

    @pytest.mark.asyncio
    async def test_ses_email_detected_as_gap(self) -> None:
        """SES (email endpoint) is in Singapore but not Thailand."""
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        gap_services = {g.service for g in gaps}
        assert "email" in gap_services

    @pytest.mark.asyncio
    async def test_shared_services_not_flagged(self) -> None:
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        gap_services = {g.service for g in gaps}
        for svc in ["ec2", "lambda", "rds", "apigateway", "s3", "dynamodb"]:
            assert svc not in gap_services

    @pytest.mark.asyncio
    async def test_all_gaps_have_correct_model_fields(self) -> None:
        with patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS):
            gaps = await detect_sub_service_gaps(SOURCE, TARGET)

        for gap in gaps:
            assert isinstance(gap, SubServiceGap)
            assert gap.layer == "sub_service"
            assert gap.confidence == "verified via live AWS API"


# =========================================================================
# Layer 3 — Feature-level gaps (API Gateway v2, Lambda ESM MSK, etc.)
# =========================================================================


def _make_layer3_mock_client(service_name: str, region_name: str = ""):
    """Build a mock boto3 client that simulates feature availability
    differences between ap-southeast-1 and ap-southeast-7."""
    client = MagicMock()

    if region_name == SOURCE:
        # Singapore: all features available
        client.describe_orderable_db_instance_options.return_value = {
            "OrderableDBInstanceOptions": [{"DBInstanceClass": "db.serverless"}]
        }
        client.describe_capacity_providers.return_value = {
            "capacityProviders": [{"name": "FARGATE"}]
        }
        client.list_functions.return_value = {"Functions": [{"FunctionName": "test"}]}
    elif region_name == TARGET:
        # Thailand: Aurora Serverless v2 not available, Fargate available,
        # Lambda SnapStart not available
        client.describe_orderable_db_instance_options.return_value = {
            "OrderableDBInstanceOptions": []  # Aurora Serverless v2 NOT available
        }
        client.describe_capacity_providers.return_value = {
            "capacityProviders": [{"name": "FARGATE"}]  # Fargate IS available
        }
        client.list_functions.side_effect = Exception("SnapStart not available")
    else:
        client.describe_orderable_db_instance_options.side_effect = Exception("unknown region")
        client.describe_capacity_providers.side_effect = Exception("unknown region")
        client.list_functions.side_effect = Exception("unknown region")

    return client


# Curated overrides for features that can't be API-probed
CURATED_OVERRIDES = [
    FeatureOverrideEntry(
        service="API Gateway",
        feature="HTTP APIs (API Gateway v2)",
        available_regions=[SOURCE, "us-east-1", "eu-west-1"],
        source_url="https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api.html",
        last_verified=date.today().isoformat(),
        is_stale=False,
    ),
    FeatureOverrideEntry(
        service="Lambda",
        feature="Event Source Mapping — MSK (Managed Streaming for Kafka)",
        available_regions=[SOURCE, "us-east-1", "eu-west-1"],
        source_url="https://docs.aws.amazon.com/lambda/latest/dg/with-msk.html",
        last_verified=date.today().isoformat(),
        is_stale=False,
    ),
    FeatureOverrideEntry(
        service="Lambda",
        feature="Event Source Mapping — Self-Managed Kafka",
        available_regions=[SOURCE, "us-east-1", "eu-west-1"],
        source_url="https://docs.aws.amazon.com/lambda/latest/dg/with-kafka.html",
        last_verified="2025-01-15",  # Stale entry for testing
        is_stale=True,
    ),
]


class TestLayer3FeatureGaps:
    """Validate that Layer 3 detects known feature-level gaps."""

    @pytest.mark.asyncio
    async def test_aurora_serverless_v2_detected_as_gap(self) -> None:
        """Aurora Serverless v2 is in Singapore but not Thailand."""
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=[]):
            gaps, _ = await detect_feature_gaps(SOURCE, TARGET)

        rds_gaps = [g for g in gaps if g.service == "RDS"]
        assert any(g.feature == "Aurora Serverless v2" for g in rds_gaps)

    @pytest.mark.asyncio
    async def test_fargate_not_flagged_as_gap(self) -> None:
        """ECS Fargate IS available in Thailand — should not be a gap."""
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=[]):
            gaps, _ = await detect_feature_gaps(SOURCE, TARGET)

        ecs_gaps = [g for g in gaps if g.service == "ECS"]
        assert not any(g.feature == "Fargate" for g in ecs_gaps)

    @pytest.mark.asyncio
    async def test_api_gateway_v2_detected_via_curated(self) -> None:
        """API Gateway v2 (HTTP APIs) gap detected via curated overrides."""
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            gaps, _ = await detect_feature_gaps(SOURCE, TARGET)

        apigw_gaps = [g for g in gaps if g.service == "API Gateway"]
        assert len(apigw_gaps) == 1
        assert apigw_gaps[0].feature == "HTTP APIs (API Gateway v2)"
        assert apigw_gaps[0].detection_method == "curated"
        assert apigw_gaps[0].confidence == "curated data"

    @pytest.mark.asyncio
    async def test_lambda_esm_msk_detected_via_curated(self) -> None:
        """Lambda ESM for MSK gap detected via curated overrides."""
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            gaps, _ = await detect_feature_gaps(SOURCE, TARGET)

        msk_gaps = [g for g in gaps
                    if g.service == "Lambda" and "MSK" in g.feature]
        assert len(msk_gaps) == 1
        assert msk_gaps[0].detection_method == "curated"

    @pytest.mark.asyncio
    async def test_stale_curated_entry_flagged(self) -> None:
        """Self-Managed Kafka override has old last_verified — should be stale."""
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            gaps, stale = await detect_feature_gaps(SOURCE, TARGET)

        kafka_gaps = [g for g in gaps if "Self-Managed Kafka" in g.feature]
        assert len(kafka_gaps) == 1
        assert kafka_gaps[0].is_stale is True

        stale_features = {s.feature for s in stale}
        assert "Event Source Mapping — Self-Managed Kafka" in stale_features

    @pytest.mark.asyncio
    async def test_api_detected_gaps_have_correct_confidence(self) -> None:
        with patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=[]):
            gaps, _ = await detect_feature_gaps(SOURCE, TARGET)

        for gap in gaps:
            if gap.detection_method == "api_call":
                assert gap.confidence == "verified via live AWS API"
            elif gap.detection_method == "curated":
                assert gap.confidence == "curated data"


# =========================================================================
# Layer 4 — SKU-level gaps (older EC2 families, GPU instances)
# =========================================================================


class TestLayer4SkuGaps:
    """Validate that Layer 4 detects known instance type / SKU gaps."""

    @pytest.mark.asyncio
    async def test_detects_older_ec2_families_as_gaps(self) -> None:
        """t2, m4, c4, r4, m1, m3 families are in Singapore but not Thailand."""
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        ec2_gap_skus = {g.sku for g in gaps if g.service == "EC2"}
        # Older families should be gaps
        for instance in ["t2.micro", "t2.small", "m4.large", "c4.large",
                         "r4.large", "m1.small", "m3.medium"]:
            assert instance in ec2_gap_skus, f"{instance} should be a gap"

    @pytest.mark.asyncio
    async def test_detects_gpu_instances_as_gaps(self) -> None:
        """p3, p4d, g4dn GPU instances are in Singapore but not Thailand."""
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        ec2_gap_skus = {g.sku for g in gaps if g.service == "EC2"}
        for instance in ["p3.2xlarge", "p3.8xlarge", "p4d.24xlarge",
                         "g4dn.xlarge", "g4dn.2xlarge"]:
            assert instance in ec2_gap_skus, f"{instance} should be a gap"

    @pytest.mark.asyncio
    async def test_current_gen_not_flagged(self) -> None:
        """t3, t4g, m6g, m7g, c6g, c7g, r6g, r7g should NOT be gaps."""
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        ec2_gap_skus = {g.sku for g in gaps if g.service == "EC2"}
        for instance in ["t3.micro", "t4g.micro", "m6g.medium", "m7g.medium",
                         "c6g.medium", "c7g.medium", "r6g.medium", "r7g.medium"]:
            assert instance not in ec2_gap_skus, f"{instance} should NOT be a gap"

    @pytest.mark.asyncio
    async def test_detects_older_rds_classes_as_gaps(self) -> None:
        """db.r5, db.m4, db.r4 are in Singapore but not Thailand."""
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        rds_gap_skus = {g.sku for g in gaps if g.service == "RDS"}
        assert "db.r5.large" in rds_gap_skus
        assert "db.m4.large" in rds_gap_skus
        assert "db.r4.large" in rds_gap_skus

    @pytest.mark.asyncio
    async def test_total_ec2_sku_gap_count(self) -> None:
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        ec2_gaps = [g for g in gaps if g.service == "EC2"]
        assert len(ec2_gaps) == len(EXPECTED_EC2_SKU_GAPS)

    @pytest.mark.asyncio
    async def test_ec2_filter_only_returns_ec2_gaps(self) -> None:
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types):
            gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["EC2"])

        assert all(g.service == "EC2" for g in gaps)
        assert len(gaps) == len(EXPECTED_EC2_SKU_GAPS)

    @pytest.mark.asyncio
    async def test_all_sku_gaps_have_correct_fields(self) -> None:
        with patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            gaps = await detect_sku_gaps(SOURCE, TARGET)

        for gap in gaps:
            assert isinstance(gap, SkuGap)
            assert gap.layer == "sku"
            assert gap.confidence == "verified via live AWS API"
            assert gap.instance_type is not None


# =========================================================================
# Full orchestration — all layers combined
# =========================================================================


_L0_ANALYZER_PATCH = "src.tools.parity_analyzer.analyzer.detect_knowledge_gaps"


class TestFullOrchestration:
    """End-to-end orchestration tests for ap-southeast-1 → ap-southeast-7."""

    @pytest.fixture(autouse=True)
    def _mock_layer0(self):
        """Patch Layer 0 (Knowledge MCP) to return empty result for all orchestration tests."""
        from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

        with patch(_L0_ANALYZER_PATCH, AsyncMock(return_value=Layer0Result())):
            yield

    @pytest.mark.asyncio
    async def test_service_level_only(self) -> None:
        """check_level='service' should only run Layer 1."""
        with patch(_L1_PATCH, side_effect=_mock_ssm):
            result = await run_parity_analysis(
                SOURCE, TARGET, check_level="service"
            )

        assert isinstance(result, ParityResult)
        assert result.source_region == SOURCE
        assert result.target_region == TARGET
        assert result.check_level == "service"
        assert len(result.gaps.service_level) == len(EXPECTED_SERVICE_GAPS)
        assert result.gaps.sub_service_level == []
        assert result.gaps.feature_level == []
        assert result.gaps.sku_level == []
        assert result.summary.by_severity["service"] == len(EXPECTED_SERVICE_GAPS)
        assert result.summary.by_severity["sub_service"] == 0

    @pytest.mark.asyncio
    async def test_feature_level_runs_layers_1_2_3(self) -> None:
        """check_level='feature' (default) runs Layers 1-3."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            result = await run_parity_analysis(SOURCE, TARGET, check_level="feature")

        assert result.check_level == "feature"
        assert len(result.gaps.service_level) > 0
        assert len(result.gaps.sub_service_level) > 0
        assert len(result.gaps.feature_level) > 0
        assert result.gaps.sku_level == []  # Layer 4 not run

        # Verify specific known gaps are present
        svc_gap_names = {g.service for g in result.gaps.service_level}
        assert "cloudshell" in svc_gap_names
        assert "neptune" in svc_gap_names

        sub_svc_gap_names = {g.service for g in result.gaps.sub_service_level}
        assert "codepipeline" in sub_svc_gap_names

        feature_gap_names = {g.feature for g in result.gaps.feature_level}
        assert "Aurora Serverless v2" in feature_gap_names
        assert "HTTP APIs (API Gateway v2)" in feature_gap_names

    @pytest.mark.asyncio
    async def test_sku_level_runs_all_layers(self) -> None:
        """check_level='sku' runs all 4 layers."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES), \
             patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")

        assert result.check_level == "sku"
        assert len(result.gaps.service_level) > 0
        assert len(result.gaps.sub_service_level) > 0
        assert len(result.gaps.feature_level) > 0
        assert len(result.gaps.sku_level) > 0

        # Verify SKU gaps include older EC2 families
        sku_gap_names = {g.sku for g in result.gaps.sku_level if g.service == "EC2"}
        assert "t2.micro" in sku_gap_names
        assert "p4d.24xlarge" in sku_gap_names

    @pytest.mark.asyncio
    async def test_summary_counts_are_consistent(self) -> None:
        """Summary counts should match actual gap list lengths."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES), \
             patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")

        assert result.summary.by_severity["service"] == len(result.gaps.service_level)
        assert result.summary.by_severity["sub_service"] == len(result.gaps.sub_service_level)
        assert result.summary.by_severity["feature"] == len(result.gaps.feature_level)
        assert result.summary.by_severity["sku"] == len(result.gaps.sku_level)
        assert result.summary.total_gaps == (
            len(result.gaps.service_level)
            + len(result.gaps.sub_service_level)
            + len(result.gaps.feature_level)
            + len(result.gaps.sku_level)
        )

    @pytest.mark.asyncio
    async def test_stale_overrides_in_full_result(self) -> None:
        """Stale curated entries should appear in the result."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            result = await run_parity_analysis(SOURCE, TARGET, check_level="feature")

        assert len(result.stale_overrides) >= 1
        stale_features = {s.feature for s in result.stale_overrides}
        assert "Event Source Mapping — Self-Managed Kafka" in stale_features

    @pytest.mark.asyncio
    async def test_services_filter_narrows_all_layers(self) -> None:
        """Filtering to 'Lambda' should only return Lambda-related gaps."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES):
            result = await run_parity_analysis(
                SOURCE, TARGET,
                check_level="feature",
                services_filter=["Lambda"],
            )

        # Layer 1: "lambda" is in both regions → no service gap
        assert result.gaps.service_level == []
        # Layer 2: "lambda" endpoint is in both → no sub-service gap
        assert result.gaps.sub_service_level == []
        # Layer 3: Lambda SnapStart (API) + Lambda ESM MSK + Self-Managed Kafka (curated)
        lambda_features = {g.feature for g in result.gaps.feature_level}
        assert "Event Source Mapping — MSK (Managed Streaming for Kafka)" in lambda_features

    @pytest.mark.asyncio
    async def test_result_serializable_via_model_dump(self) -> None:
        """The full result should be JSON-serializable for MCP transport."""
        with patch(_L1_PATCH, side_effect=_mock_ssm), \
             patch(_L2_PATCH, return_value=BOTOCORE_PARTITIONS), \
             patch(_L3_API_PATCH, side_effect=_make_layer3_mock_client), \
             patch(_L3_OVERRIDES_PATCH, return_value=CURATED_OVERRIDES), \
             patch(_L4_EC2_PATCH, side_effect=_mock_ec2_types), \
             patch(_L4_RDS_PATCH, side_effect=_mock_rds_classes), \
             patch(_L4_ELASTICACHE_PATCH, side_effect=_mock_elasticache):
            result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")

        dumped = result.model_dump()
        assert isinstance(dumped, dict)
        assert dumped["source_region"] == SOURCE
        assert dumped["target_region"] == TARGET
        assert isinstance(dumped["gaps"]["service_level"], list)
        assert isinstance(dumped["gaps"]["sku_level"], list)
        assert isinstance(dumped["summary"]["total_gaps"], int)
        assert dumped["summary"]["total_gaps"] > 0
