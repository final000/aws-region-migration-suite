"""Tests for AWS credential validation (Task 6d).

Verifies that:
- Invalid credentials → Impact Assessor returns credential_error, NOT empty results with 100% score
- Invalid credentials → Parity Analyzer returns Layer 0 + Layer 2 results with credential_error notice
- Valid credentials → normal execution with account_id in output
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.utils.validation import CredentialCheckResult, check_aws_credentials


# ===================================================================
# Unit tests: check_aws_credentials
# ===================================================================


class TestCheckAwsCredentials:
    @pytest.mark.asyncio
    async def test_valid_credentials(self):
        mock_sts = MagicMock()
        mock_sts.get_caller_identity.return_value = {
            "Account": "123456789012",
            "Arn": "arn:aws:iam::123456789012:user/testuser",
            "UserId": "AIDAEXAMPLE",
        }
        with patch("boto3.client", return_value=mock_sts):
            result = await check_aws_credentials()
        assert result.valid is True
        assert result.account_id == "123456789012"
        assert result.arn == "arn:aws:iam::123456789012:user/testuser"
        assert result.error_message is None

    @pytest.mark.asyncio
    async def test_no_credentials(self):
        from botocore.exceptions import NoCredentialsError

        mock_sts = MagicMock()
        mock_sts.get_caller_identity.side_effect = NoCredentialsError()
        with patch("boto3.client", return_value=mock_sts):
            result = await check_aws_credentials()
        assert result.valid is False
        assert "No AWS credentials found" in result.error_message

    @pytest.mark.asyncio
    async def test_expired_credentials(self):
        from botocore.exceptions import ClientError

        mock_sts = MagicMock()
        mock_sts.get_caller_identity.side_effect = ClientError(
            {"Error": {"Code": "ExpiredTokenException", "Message": "Token expired"}},
            "GetCallerIdentity",
        )
        with patch("boto3.client", return_value=mock_sts):
            result = await check_aws_credentials()
        assert result.valid is False
        assert "invalid or expired" in result.error_message
        assert "ExpiredTokenException" in result.error_message

    @pytest.mark.asyncio
    async def test_invalid_token(self):
        from botocore.exceptions import ClientError

        mock_sts = MagicMock()
        mock_sts.get_caller_identity.side_effect = ClientError(
            {"Error": {"Code": "InvalidClientTokenId", "Message": "Invalid token"}},
            "GetCallerIdentity",
        )
        with patch("boto3.client", return_value=mock_sts):
            result = await check_aws_credentials()
        assert result.valid is False
        assert "invalid or expired" in result.error_message


# ===================================================================
# Integration tests: Impact Assessor with credential check
# ===================================================================


class TestImpactAssessorCredentialCheck:
    @pytest.mark.asyncio
    async def test_invalid_credentials_returns_error_not_empty_success(self):
        """Invalid credentials must return credential_error, NOT 0 resources with 100% score."""
        invalid_cred = CredentialCheckResult(
            valid=False,
            error_message="AWS credentials are invalid or expired (error: InvalidClientTokenId). Please refresh your credentials and try again.",
        )
        with patch(
            "src.utils.validation.check_aws_credentials",
            new_callable=AsyncMock,
            return_value=invalid_cred,
        ):
            from src.tools.impact_assessor.assessor import run_impact_assessment

            result = await run_impact_assessment("us-east-1", "ap-southeast-7")

        assert result.credential_error is not None
        assert "invalid or expired" in result.credential_error
        assert result.readiness.score == 0.0
        assert result.readiness.assessment == "not_ready"
        assert len(result.resources) == 0
        assert result.account_id is None

    @pytest.mark.asyncio
    async def test_valid_credentials_includes_account_id(self):
        """Valid credentials → account_id in output, no credential_error."""
        valid_cred = CredentialCheckResult(
            valid=True,
            account_id="123456789012",
            arn="arn:aws:iam::123456789012:user/test",
        )
        with patch(
            "src.utils.validation.check_aws_credentials",
            new_callable=AsyncMock,
            return_value=valid_cred,
        ), patch(
            "src.tools.impact_assessor.assessor.select_discovery_method",
            new_callable=AsyncMock,
        ) as mock_discovery, patch(
            "src.tools.impact_assessor.assessor._discover_resources",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "src.tools.impact_assessor.assessor.enrich_resources",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "src.tools.impact_assessor.assessor._targeted_sku_check",
            new_callable=AsyncMock,
            return_value=([], []),
        ), patch(
            "src.tools.impact_assessor.assessor.analyze_dependencies",
            new_callable=AsyncMock,
            return_value=[],
        ), patch(
            "src.tools.impact_assessor.assessor._run_parity_analyzer",
            new_callable=AsyncMock,
        ) as mock_parity:
            from src.models.parity import ParityGaps, ParityResult, ParitySummary

            mock_discovery.return_value = MagicMock(
                discovery_method="direct-api-fallback",
                coverage_limitation_notice="test notice",
            )
            mock_parity.return_value = ParityResult(
                source_region="us-east-1",
                target_region="ap-southeast-7",
                check_level="feature",
                gaps=ParityGaps(),
                summary=ParitySummary(),
            )

            from src.tools.impact_assessor.assessor import run_impact_assessment

            result = await run_impact_assessment("us-east-1", "ap-southeast-7")

        assert result.credential_error is None
        assert result.account_id == "123456789012"


# ===================================================================
# Integration tests: Parity Analyzer with credential check
# ===================================================================


class TestParityAnalyzerCredentialCheck:
    @pytest.mark.asyncio
    async def test_invalid_credentials_still_returns_layer0_and_layer2(self):
        """Invalid credentials → skip layers 1,3,4 but still return layer 0 + layer 2."""
        invalid_cred = CredentialCheckResult(
            valid=False,
            error_message="AWS credentials are invalid or expired.",
        )
        with patch(
            "src.utils.validation.check_aws_credentials",
            new_callable=AsyncMock,
            return_value=invalid_cred,
        ), patch(
            "src.tools.parity_analyzer.analyzer.detect_knowledge_gaps",
            new_callable=AsyncMock,
        ) as mock_l0, patch(
            "src.tools.parity_analyzer.analyzer.detect_sub_service_gaps",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_l2:
            from src.models.parity import FeatureGap, ServiceGap
            from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

            mock_l0.return_value = Layer0Result(
                service_gaps=[ServiceGap(service="Amazon Neptune", confidence="aws_knowledge_catalog", detected_by=["layer0"])],
                feature_gaps=[],
                knowledge_mcp_unavailable=False,
            )

            from src.tools.parity_analyzer.analyzer import run_parity_analysis

            result = await run_parity_analysis("us-east-1", "ap-southeast-7", check_level="feature")

        # Should have credential_error
        assert result.credential_error is not None
        assert "invalid or expired" in result.credential_error
        assert "Layer 0" in result.credential_error

        # Layer 0 results should still be present
        assert len(result.gaps.service_level) >= 1

        # Layers 1, 3 should NOT have been called (they need credentials)
        # Layer 0 and Layer 2 should have been called
        mock_l0.assert_called_once()
        mock_l2.assert_called_once()

    @pytest.mark.asyncio
    async def test_valid_credentials_runs_all_layers(self):
        """Valid credentials → all layers execute, no credential_error."""
        valid_cred = CredentialCheckResult(
            valid=True,
            account_id="123456789012",
            arn="arn:aws:iam::123456789012:user/test",
        )
        with patch(
            "src.utils.validation.check_aws_credentials",
            new_callable=AsyncMock,
            return_value=valid_cred,
        ), patch(
            "src.tools.parity_analyzer.analyzer.detect_knowledge_gaps",
            new_callable=AsyncMock,
        ) as mock_l0, patch(
            "src.tools.parity_analyzer.analyzer.detect_service_gaps",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_l1, patch(
            "src.tools.parity_analyzer.analyzer.detect_sub_service_gaps",
            new_callable=AsyncMock,
            return_value=[],
        ) as mock_l2, patch(
            "src.tools.parity_analyzer.analyzer.detect_feature_gaps",
            new_callable=AsyncMock,
            return_value=([], []),
        ) as mock_l3:
            from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

            mock_l0.return_value = Layer0Result(
                service_gaps=[],
                feature_gaps=[],
                knowledge_mcp_unavailable=False,
            )

            from src.tools.parity_analyzer.analyzer import run_parity_analysis

            result = await run_parity_analysis("us-east-1", "ap-southeast-7", check_level="feature")

        assert result.credential_error is None
        # All 4 layers should have been called (0, 1, 2, 3)
        mock_l0.assert_called_once()
        mock_l1.assert_called_once()
        mock_l2.assert_called_once()
        mock_l3.assert_called_once()

    @pytest.mark.asyncio
    async def test_service_level_check_skips_credential_check_when_only_layer0(self):
        """check_level='service' uses layers 0+1. If creds invalid, only layer 0 runs."""
        invalid_cred = CredentialCheckResult(
            valid=False,
            error_message="No AWS credentials found.",
        )
        with patch(
            "src.utils.validation.check_aws_credentials",
            new_callable=AsyncMock,
            return_value=invalid_cred,
        ), patch(
            "src.tools.parity_analyzer.analyzer.detect_knowledge_gaps",
            new_callable=AsyncMock,
        ) as mock_l0:
            from src.tools.parity_analyzer.layer0_knowledge import Layer0Result

            mock_l0.return_value = Layer0Result(
                service_gaps=[],
                feature_gaps=[],
                knowledge_mcp_unavailable=False,
            )

            from src.tools.parity_analyzer.analyzer import run_parity_analysis

            result = await run_parity_analysis("us-east-1", "ap-southeast-7", check_level="service")

        assert result.credential_error is not None
        mock_l0.assert_called_once()
