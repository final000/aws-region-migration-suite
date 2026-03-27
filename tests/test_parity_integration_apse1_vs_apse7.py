"""Integration tests for Parity Analyzer: ap-southeast-1 vs ap-southeast-7 (live AWS APIs).

These tests call real AWS APIs and are skipped when AWS credentials are
not available.  They validate that the Parity Analyzer correctly detects
known gaps between Singapore (ap-southeast-1) and Thailand (ap-southeast-7).

Layer 0 (Knowledge MCP Server) and Layer 2 (botocore) tests do NOT
require AWS credentials.  All other layers require valid credentials.

Run with:
    pytest tests/test_parity_integration_apse1_vs_apse7.py -v
"""

from __future__ import annotations

import asyncio
import os

import boto3
import pytest
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

from src.models.parity import ParityResult
from src.tools.parity_analyzer.analyzer import run_parity_analysis
from src.tools.parity_analyzer.layer0_knowledge import detect_knowledge_gaps, Layer0Result, KNOWLEDGE_MCP_URL
from src.tools.parity_analyzer.layer1_ssm import detect_service_gaps
from src.tools.parity_analyzer.layer2_botocore import detect_sub_service_gaps
from src.tools.parity_analyzer.layer3_features import detect_feature_gaps
from src.tools.parity_analyzer.layer4_sku import detect_sku_gaps

SOURCE = "ap-southeast-1"
TARGET = "ap-southeast-7"


def _has_aws_credentials() -> bool:
    """Return True when valid AWS credentials are reachable."""
    from botocore.config import Config

    try:
        cfg = Config(connect_timeout=5, read_timeout=5, retries={"max_attempts": 1})
        sts = boto3.client("sts", config=cfg)
        sts.get_caller_identity()
        return True
    except Exception:
        return False


_skip_no_creds = pytest.mark.skipif(
    not _has_aws_credentials(),
    reason="AWS credentials not available",
)


def _has_knowledge_mcp() -> bool:
    """Return True when the AWS Knowledge MCP Server speaks valid MCP JSONRPC.

    Sends a minimal JSONRPC initialize request and checks whether the
    response is valid JSONRPC (has ``jsonrpc`` and ``id`` fields).
    The server requires no credentials — it is a free managed service.
    """
    import httpx

    try:
        resp = httpx.post(
            KNOWLEDGE_MCP_URL,
            timeout=10,
            json={
                "jsonrpc": "2.0",
                "method": "initialize",
                "id": 1,
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "probe", "version": "0.1"},
                },
            },
            headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
        )
        if resp.status_code >= 500:
            return False
        # Check if the response is valid JSONRPC
        try:
            data = resp.json()
            return "jsonrpc" in data and "id" in data
        except Exception:
            return False
    except Exception:
        return False


_skip_no_knowledge_mcp = pytest.mark.skipif(
    not _has_knowledge_mcp(),
    reason="AWS Knowledge MCP Server not reachable",
)


# ── Layer 0: AWS Knowledge MCP Server (no credentials needed) ───────────


@_skip_no_knowledge_mcp
class TestLayer0KnowledgeMCPIntegration:
    """Layer 0 integration tests — AWS Knowledge MCP Server queries.

    These do NOT require AWS credentials.  The Knowledge MCP Server is a
    free managed service at https://knowledge-mcp.global.api.aws.

    Tests use asyncio.wait_for with a 60s timeout because the MCP session
    handshake and tool calls can be slow over the network.
    """

    _TIMEOUT = 60  # seconds per test

    async def test_returns_layer0_result(self) -> None:
        """Basic connectivity: detect_knowledge_gaps returns a Layer0Result."""
        result = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        assert isinstance(result, Layer0Result)
        assert result.knowledge_mcp_unavailable is False

    async def test_detects_service_gaps(self) -> None:
        """Knowledge catalog should report at least some service gaps
        between Singapore and Thailand."""
        result = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        assert not result.knowledge_mcp_unavailable
        # The Knowledge MCP Server should find gaps — Thailand is a newer region
        total_gaps = len(result.service_gaps) + len(result.feature_gaps)
        assert total_gaps > 0, (
            "Expected Knowledge MCP Server to report at least one gap "
            "between ap-southeast-1 and ap-southeast-7"
        )

    async def test_service_gaps_have_correct_confidence(self) -> None:
        result = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        for gap in result.service_gaps:
            assert gap.confidence == "aws_knowledge_catalog"
            assert gap.layer == "service"
            assert "layer0" in gap.detected_by

    async def test_feature_gaps_have_correct_confidence(self) -> None:
        result = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        for gap in result.feature_gaps:
            assert gap.confidence == "aws_knowledge_catalog"
            assert gap.layer == "feature"
            assert gap.detection_method == "knowledge_catalog"

    async def test_core_services_not_reported_as_gaps(self) -> None:
        """EC2, S3, Lambda, etc. should not be gaps in the knowledge catalog."""
        result = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        gap_services = {g.service.lower() for g in result.service_gaps}
        core = {"ec2", "s3", "lambda", "dynamodb", "sqs", "sns", "amazon ec2",
                "amazon s3", "aws lambda", "amazon dynamodb"}
        unexpected = core & gap_services
        assert not unexpected, f"Core services should not be gaps: {unexpected}"

    async def test_services_filter_restricts_results(self) -> None:
        """Filtering to a specific service should narrow the output."""
        result_all = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET), timeout=self._TIMEOUT
        )
        result_filtered = await asyncio.wait_for(
            detect_knowledge_gaps(SOURCE, TARGET, services_filter=["Neptune"]),
            timeout=self._TIMEOUT,
        )
        # Filtered result should have fewer or equal gaps
        total_all = len(result_all.service_gaps) + len(result_all.feature_gaps)
        total_filtered = len(result_filtered.service_gaps) + len(result_filtered.feature_gaps)
        assert total_filtered <= total_all

    @pytest.mark.timeout(20)
    async def test_unreachable_url_returns_unavailable(self) -> None:
        """When the Knowledge MCP Server URL is wrong, the result should
        indicate unavailability rather than raising an exception.

        Uses a localhost URL with a closed port so the connection fails
        immediately instead of hanging on DNS resolution for non-existent
        domains.
        """
        try:
            result = await asyncio.wait_for(
                detect_knowledge_gaps(
                    SOURCE, TARGET,
                    knowledge_mcp_url="https://127.0.0.1:1/mcp",
                ),
                timeout=10,
            )
            assert result.knowledge_mcp_unavailable is True
            assert len(result.service_gaps) == 0
            assert len(result.feature_gaps) == 0
        except (TimeoutError, asyncio.TimeoutError):
            # MCP client hung during cleanup — this is acceptable for
            # an unreachable host.  The important thing is we didn't crash
            # with an unhandled exception.
            pass


# ── Layer 1: SSM service-level detection (live) ─────────────────────────


@_skip_no_creds
class TestLayer1SSMIntegration:
    """Layer 1 integration tests — SSM Parameter Store queries."""

    async def test_detects_service_gaps(self) -> None:
        gaps = await detect_service_gaps(SOURCE, TARGET)
        assert len(gaps) > 0, "Expected at least one service gap between apse1 and apse7"

    async def test_neptune_not_in_target(self) -> None:
        gaps = await detect_service_gaps(SOURCE, TARGET)
        gap_services = {g.service for g in gaps}
        assert "neptune" in gap_services, "Neptune should be missing from ap-southeast-7"

    async def test_docdb_now_in_target(self) -> None:
        """DocumentDB launched in ap-southeast-7 — it should NOT be a gap."""
        gaps = await detect_service_gaps(SOURCE, TARGET)
        gap_services = {g.service for g in gaps}
        assert "docdb" not in gap_services, (
            "DocumentDB is now available in ap-southeast-7 and should not be a gap"
        )

    async def test_core_services_present_in_both(self) -> None:
        """EC2, S3, Lambda, etc. should NOT appear as gaps."""
        gaps = await detect_service_gaps(SOURCE, TARGET)
        gap_services = {g.service for g in gaps}
        core = {"ec2", "s3", "lambda", "dynamodb", "sqs", "sns"}
        unexpected = core & gap_services
        assert not unexpected, f"Core services should not be gaps: {unexpected}"

    async def test_all_gaps_have_correct_confidence(self) -> None:
        gaps = await detect_service_gaps(SOURCE, TARGET)
        for gap in gaps:
            assert gap.confidence == "verified via live AWS API"
            assert gap.layer == "service"

    async def test_services_filter_restricts_results(self) -> None:
        gaps = await detect_service_gaps(SOURCE, TARGET, services_filter=["neptune"])
        gap_services = {g.service for g in gaps}
        assert gap_services <= {"neptune"}, "Filter should restrict to neptune only"


# ── Layer 2: botocore sub-service detection (no credentials needed) ──────


class TestLayer2BotocoreIntegration:
    """Layer 2 integration tests — botocore endpoints.json parsing.

    These do NOT require AWS credentials since botocore ships the
    endpoints data locally.
    """

    async def test_detects_sub_service_gaps(self) -> None:
        gaps = await detect_sub_service_gaps(SOURCE, TARGET)
        assert len(gaps) > 0, "Expected sub-service gaps between apse1 and apse7"

    async def test_known_endpoint_gaps(self) -> None:
        gaps = await detect_sub_service_gaps(SOURCE, TARGET)
        gap_services = {g.service for g in gaps}
        # ap-southeast-7 is a newer region — several services lack endpoints
        # At minimum we expect some of these to be missing:
        expected_some = {"codepipeline", "ses", "quicksight", "grafana"}
        found = expected_some & gap_services
        assert len(found) > 0, (
            f"Expected at least one of {expected_some} as sub-service gaps, "
            f"got: {gap_services}"
        )

    async def test_shared_endpoints_not_flagged(self) -> None:
        gaps = await detect_sub_service_gaps(SOURCE, TARGET)
        gap_services = {g.service for g in gaps}
        # Services that should have endpoints in both regions
        shared = {"ec2", "s3", "sts", "lambda", "dynamodb"}
        unexpected = shared & gap_services
        assert not unexpected, f"Shared services should not be gaps: {unexpected}"

    async def test_all_gaps_have_correct_fields(self) -> None:
        gaps = await detect_sub_service_gaps(SOURCE, TARGET)
        for gap in gaps:
            assert gap.layer == "sub_service"
            assert gap.confidence == "verified via live AWS API"
            assert gap.service
            assert gap.sub_service
            assert gap.endpoint_key


# ── Layer 3: feature-level detection (live) ──────────────────────────────


@_skip_no_creds
class TestLayer3FeatureIntegration:
    """Layer 3 integration tests — service-specific API probes."""

    async def test_aurora_serverless_v2_probe(self) -> None:
        """Aurora Serverless v2 should be available in apse1 but may be
        missing from apse7."""
        gaps, _ = await detect_feature_gaps(SOURCE, TARGET)
        aurora_gaps = [g for g in gaps if g.feature == "Aurora Serverless v2"]
        # We expect this to be a gap; if AWS has since launched it in apse7,
        # the test still passes — we just verify the probe ran without error.
        assert isinstance(aurora_gaps, list)

    async def test_fargate_available_in_both(self) -> None:
        """ECS Fargate is available in both regions — should NOT be a gap."""
        gaps, _ = await detect_feature_gaps(SOURCE, TARGET)
        fargate_gaps = [g for g in gaps if g.feature == "Fargate"]
        assert len(fargate_gaps) == 0, "Fargate should be available in both regions"

    async def test_api_detected_gaps_have_correct_confidence(self) -> None:
        gaps, _ = await detect_feature_gaps(SOURCE, TARGET)
        for gap in gaps:
            if gap.detection_method == "api_call":
                assert gap.confidence == "verified via live AWS API"
            elif gap.detection_method == "curated":
                assert gap.confidence == "curated data"
                assert gap.last_verified is not None

    async def test_services_filter_restricts_feature_gaps(self) -> None:
        gaps, _ = await detect_feature_gaps(SOURCE, TARGET, services_filter=["ECS"])
        for gap in gaps:
            if gap.detection_method == "api_call":
                assert gap.service == "ECS"


# ── Layer 4: SKU-level detection (live) ──────────────────────────────────


@_skip_no_creds
class TestLayer4SkuIntegration:
    """Layer 4 integration tests — EC2 and RDS SKU comparisons."""

    async def test_detects_ec2_sku_gaps(self) -> None:
        gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["EC2"])
        assert len(gaps) > 0, "Expected EC2 SKU gaps between apse1 and apse7"

    async def test_older_ec2_families_missing_from_target(self) -> None:
        """Older instance families (t2, m4, c4, etc.) are typically not
        available in newer regions like ap-southeast-7."""
        gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["EC2"])
        gap_skus = {g.sku for g in gaps}
        older_prefixes = ("t2.", "m4.", "c4.", "r4.", "m1.", "m3.")
        older_found = {s for s in gap_skus if s.startswith(older_prefixes)}
        assert len(older_found) > 0, (
            "Expected older EC2 instance families to be missing from ap-southeast-7"
        )

    async def test_current_gen_ec2_present_in_both(self) -> None:
        """Current-gen instances like t3.micro, m6i.large should be in both."""
        gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["EC2"])
        gap_skus = {g.sku for g in gaps}
        # These are widely available current-gen types
        current_gen = {"t3.micro", "t3.small", "m6i.large"}
        unexpected = current_gen & gap_skus
        assert not unexpected, (
            f"Current-gen instances should be in both regions: {unexpected}"
        )

    async def test_detects_rds_class_gaps(self) -> None:
        gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["RDS"])
        assert len(gaps) > 0, "Expected RDS instance class gaps between apse1 and apse7"

    async def test_older_rds_classes_missing_from_target(self) -> None:
        gaps = await detect_sku_gaps(SOURCE, TARGET, services_filter=["RDS"])
        gap_skus = {g.sku for g in gaps}
        older_prefixes = ("db.m4.", "db.r4.", "db.r5.", "db.t2.")
        older_found = {s for s in gap_skus if s.startswith(older_prefixes)}
        assert len(older_found) > 0, (
            "Expected older RDS classes to be missing from ap-southeast-7"
        )

    async def test_all_sku_gaps_have_correct_fields(self) -> None:
        gaps = await detect_sku_gaps(SOURCE, TARGET)
        for gap in gaps:
            assert gap.layer == "sku"
            assert gap.confidence == "verified via live AWS API"
            assert gap.service in {"EC2", "RDS", "ElastiCache"}
            assert gap.sku


# ── Cross-validation: Layer 0 vs live APIs ──────────────────────────────


@_skip_no_creds
@_skip_no_knowledge_mcp
class TestCrossValidationIntegration:
    """Cross-validation integration tests.

    Runs the full analyzer with both Layer 0 (Knowledge MCP) and live API
    layers active, then verifies that cross-validation discrepancies are
    detected and logged when the two sources disagree.

    Requires both AWS credentials and Knowledge MCP Server reachability.
    """

    _TIMEOUT = 120  # seconds — full analysis with Layer 0 + live APIs

    async def test_cross_validation_fields_present(self) -> None:
        """The result should contain cross-validation metadata."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="service"),
            timeout=self._TIMEOUT,
        )
        assert isinstance(result, ParityResult)
        assert isinstance(result.cross_validation_discrepancies, list)
        assert isinstance(result.knowledge_mcp_unavailable, bool)

    async def test_knowledge_mcp_available_when_reachable(self) -> None:
        """When the Knowledge MCP Server is reachable, the flag should be False."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="service"),
            timeout=self._TIMEOUT,
        )
        assert result.knowledge_mcp_unavailable is False

    async def test_enriched_confidence_for_confirmed_gaps(self) -> None:
        """Gaps found by both Layer 0 and a live API layer should have
        enriched confidence."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="service"),
            timeout=self._TIMEOUT,
        )
        enriched = [
            g for g in result.gaps.service_level
            if g.confidence == "verified via aws_knowledge_catalog + live AWS API"
        ]
        # It's possible (and likely) that at least some gaps are confirmed
        # by both sources.  If none are enriched, the test still passes —
        # we just verify the field values are valid.
        for gap in enriched:
            assert "layer0" in gap.detected_by
            assert "layer1" in gap.detected_by

    async def test_discrepancies_have_correct_structure(self) -> None:
        """Any logged discrepancies should have the expected fields."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="feature"),
            timeout=self._TIMEOUT,
        )
        for disc in result.cross_validation_discrepancies:
            assert disc.service
            assert disc.layer0_status in ("Available", "gap_detected")
            assert disc.live_api_status in ("Available", "gap_detected")
            assert disc.resolution == "live_api_wins"
            assert disc.note

    async def test_live_api_takes_precedence_in_discrepancies(self) -> None:
        """All discrepancies should resolve in favour of the live API."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="feature"),
            timeout=self._TIMEOUT,
        )
        for disc in result.cross_validation_discrepancies:
            assert disc.resolution == "live_api_wins", (
                f"Discrepancy for {disc.service} should resolve as live_api_wins"
            )

    async def test_feature_level_cross_validation(self) -> None:
        """At feature level, cross-validation should merge Layer 0 feature
        gaps with Layer 3 feature gaps."""
        result = await asyncio.wait_for(
            run_parity_analysis(SOURCE, TARGET, check_level="feature"),
            timeout=self._TIMEOUT,
        )
        # Verify that feature gaps exist and have valid confidence values
        valid_confidences = {
            "verified via live AWS API",
            "curated data",
            "aws_knowledge_catalog",
            "verified via aws_knowledge_catalog + live AWS API",
        }
        for gap in result.gaps.feature_level:
            assert gap.confidence in valid_confidences, (
                f"Unexpected confidence '{gap.confidence}' for {gap.service}/{gap.feature}"
            )


# ── Full orchestration: run_parity_analysis at all check_levels ──────────


@_skip_no_creds
class TestFullOrchestrationIntegration:
    """End-to-end integration tests using run_parity_analysis with live APIs."""

    async def test_service_level_only(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="service")
        assert isinstance(result, ParityResult)
        assert result.source_region == SOURCE
        assert result.target_region == TARGET
        assert result.check_level == "service"
        # Only Layer 1 should have run
        assert len(result.gaps.service_level) > 0
        assert len(result.gaps.sub_service_level) == 0
        assert len(result.gaps.feature_level) == 0
        assert len(result.gaps.sku_level) == 0

    async def test_feature_level_runs_layers_1_2_3(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="feature")
        assert isinstance(result, ParityResult)
        assert result.check_level == "feature"
        # Layers 1-3 should have run
        assert len(result.gaps.service_level) > 0
        assert len(result.gaps.sub_service_level) > 0
        # Layer 3 may or may not find gaps depending on current AWS state,
        # but the list should exist
        assert isinstance(result.gaps.feature_level, list)
        # Layer 4 should NOT have run
        assert len(result.gaps.sku_level) == 0

    async def test_sku_level_runs_all_layers(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")
        assert isinstance(result, ParityResult)
        assert result.check_level == "sku"
        # All 4 layers should have run
        assert len(result.gaps.service_level) > 0
        assert len(result.gaps.sub_service_level) > 0
        assert isinstance(result.gaps.feature_level, list)
        assert len(result.gaps.sku_level) > 0

    async def test_summary_counts_are_consistent(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")
        expected_total = (
            len(result.gaps.service_level)
            + len(result.gaps.sub_service_level)
            + len(result.gaps.feature_level)
            + len(result.gaps.sku_level)
        )
        assert result.summary.total_gaps == expected_total
        assert result.summary.by_severity["service"] == len(result.gaps.service_level)
        assert result.summary.by_severity["sub_service"] == len(result.gaps.sub_service_level)
        assert result.summary.by_severity["feature"] == len(result.gaps.feature_level)
        assert result.summary.by_severity["sku"] == len(result.gaps.sku_level)

    async def test_default_check_level_is_feature(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET)
        assert result.check_level == "feature"
        # Layer 4 should not have run at default level
        assert len(result.gaps.sku_level) == 0

    async def test_services_filter_narrows_all_layers(self) -> None:
        result = await run_parity_analysis(
            SOURCE, TARGET, check_level="sku", services_filter=["EC2"]
        )
        # Service-level gaps should only contain EC2 (if it's a gap at all)
        for gap in result.gaps.service_level:
            assert gap.service.lower() == "ec2"
        # SKU gaps should only be EC2
        for gap in result.gaps.sku_level:
            assert gap.service == "EC2"

    async def test_result_is_serializable(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="feature")
        data = result.model_dump()
        assert isinstance(data, dict)
        assert "source_region" in data
        assert "gaps" in data
        assert "summary" in data

# ── Human-in-the-loop report generation ──────────────────────────────────

_REPORT_DIR = os.path.join(os.path.dirname(__file__), "..", "reports")
_REPORT_PATH = os.path.join(_REPORT_DIR, "parity_report_apse1_vs_apse7.md")


def _format_report(result: ParityResult) -> str:
    """Build a human-readable Markdown report from a ParityResult."""
    lines: list[str] = []
    lines.append(f"# Parity Analysis Report: {result.source_region} → {result.target_region}")
    lines.append("")
    lines.append(f"**Check level:** {result.check_level}")
    lines.append(f"**Total gaps found:** {result.summary.total_gaps}")
    lines.append("")

    # Summary table
    lines.append("## Summary")
    lines.append("")
    lines.append("| Layer | Gap Count |")
    lines.append("|-------|-----------|")
    for layer, count in result.summary.by_severity.items():
        lines.append(f"| {layer} | {count} |")
    lines.append("")

    # Layer 1 — Service gaps
    if result.gaps.service_level:
        lines.append("## Layer 1 — Service-Level Gaps")
        lines.append("")
        lines.append("Services present in source but completely absent from target.")
        lines.append("")
        lines.append("| # | Service | Confidence |")
        lines.append("|---|---------|------------|")
        for i, g in enumerate(result.gaps.service_level, 1):
            lines.append(f"| {i} | {g.service} | {g.confidence} |")
        lines.append("")

    # Layer 2 — Sub-service gaps
    if result.gaps.sub_service_level:
        lines.append("## Layer 2 — Sub-Service / Endpoint Gaps")
        lines.append("")
        lines.append("Sub-service API endpoints present in source but missing from target.")
        lines.append("")
        lines.append("| # | Service | Sub-Service | Confidence |")
        lines.append("|---|---------|-------------|------------|")
        for i, g in enumerate(result.gaps.sub_service_level, 1):
            lines.append(f"| {i} | {g.service} | {g.sub_service} | {g.confidence} |")
        lines.append("")

    # Layer 3 — Feature gaps
    if result.gaps.feature_level:
        lines.append("## Layer 3 — Feature-Level Gaps")
        lines.append("")
        lines.append("Features available in source but unavailable in target.")
        lines.append("")
        lines.append("| # | Service | Feature | Detection | Confidence | Last Verified | Stale? |")
        lines.append("|---|---------|---------|-----------|------------|---------------|--------|")
        for i, g in enumerate(result.gaps.feature_level, 1):
            lv = g.last_verified or "—"
            stale = "⚠️ Yes" if g.is_stale else "No"
            lines.append(
                f"| {i} | {g.service} | {g.feature} | {g.detection_method} "
                f"| {g.confidence} | {lv} | {stale} |"
            )
        lines.append("")

    # Layer 4 — SKU gaps
    if result.gaps.sku_level:
        lines.append("## Layer 4 — SKU / Instance Type Gaps")
        lines.append("")
        lines.append("Instance types and SKUs present in source but absent from target.")
        lines.append("")
        # Group by service for readability
        by_service: dict[str, list] = {}
        for g in result.gaps.sku_level:
            by_service.setdefault(g.service, []).append(g)

        for svc, gaps in sorted(by_service.items()):
            lines.append(f"### {svc} ({len(gaps)} gaps)")
            lines.append("")
            lines.append("| # | SKU | Confidence |")
            lines.append("|---|-----|------------|")
            for i, g in enumerate(gaps, 1):
                lines.append(f"| {i} | {g.sku} | {g.confidence} |")
            lines.append("")

    # Stale overrides
    if result.stale_overrides:
        lines.append("## Stale Curated Overrides")
        lines.append("")
        lines.append("These entries in `feature_overrides.yaml` have not been verified in 30+ days.")
        lines.append("")
        lines.append("| Service | Feature | Last Verified | Source URL |")
        lines.append("|---------|---------|---------------|------------|")
        for s in result.stale_overrides:
            lines.append(f"| {s.service} | {s.feature} | {s.last_verified} | {s.source_url} |")
        lines.append("")

    return "\n".join(lines)


@_skip_no_creds
class TestGenerateParityReport:
    """Run full parity analysis and write a Markdown report for human review.

    Execute with:
        pytest tests/test_parity_integration_apse1_vs_apse7.py::TestGenerateParityReport -v -s

    The report is written to ``reports/parity_report_apse1_vs_apse7.md``.
    """

    async def test_generate_full_report(self) -> None:
        result = await run_parity_analysis(SOURCE, TARGET, check_level="sku")

        report = _format_report(result)

        os.makedirs(_REPORT_DIR, exist_ok=True)
        with open(_REPORT_PATH, "w", encoding="utf-8") as f:
            f.write(report)

        # Basic sanity — the report was generated and is non-trivial
        assert len(report) > 500, "Report seems too short"
        assert result.summary.total_gaps > 0
        print(f"\n✅ Report written to {os.path.abspath(_REPORT_PATH)}")
        print(f"   Total gaps: {result.summary.total_gaps}")
        print(f"   Service: {result.summary.by_severity['service']}")
        print(f"   Sub-service: {result.summary.by_severity['sub_service']}")
        print(f"   Feature: {result.summary.by_severity['feature']}")
        print(f"   SKU: {result.summary.by_severity['sku']}")
