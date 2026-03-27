"""Tests for IAM permission pre-check (Task 9.6).

Validates:
- Tool with all permissions allowed → is_sufficient=True
- Tool with some permissions denied → is_sufficient=False, denied list populated
- SimulatePrincipalPolicy itself fails → fallback to STS check with warning
- Unknown tool name → empty permissions, is_sufficient=True
- Report tool → no permissions needed, is_sufficient=True
- check_all_permissions returns results for each tool

All AWS calls are mocked — no real API calls.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from src.utils.iam_check import (
    IAMCheckResult,
    TOOL_PERMISSIONS,
    check_all_permissions,
    check_tool_permissions,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

CALLER_ARN = "arn:aws:iam::123456789012:user/testuser"


def _make_sts_mock() -> MagicMock:
    """Return a mock STS client that succeeds on get_caller_identity."""
    mock = MagicMock()
    mock.get_caller_identity.return_value = {
        "Account": "123456789012",
        "Arn": CALLER_ARN,
        "UserId": "AIDAEXAMPLE",
    }
    return mock


def _make_iam_all_allowed(actions: list[str]) -> MagicMock:
    """Return a mock IAM client where all actions are allowed."""
    mock = MagicMock()
    mock.simulate_principal_policy.return_value = {
        "EvaluationResults": [
            {"EvalActionName": a, "EvalDecision": "allowed"} for a in actions
        ]
    }
    return mock


def _make_iam_mixed(allowed: list[str], denied: list[str]) -> MagicMock:
    """Return a mock IAM client with mixed allow/deny decisions."""
    mock = MagicMock()
    results = [
        {"EvalActionName": a, "EvalDecision": "allowed"} for a in allowed
    ] + [
        {"EvalActionName": a, "EvalDecision": "implicitDeny"} for a in denied
    ]
    mock.simulate_principal_policy.return_value = {"EvaluationResults": results}
    return mock


def _client_dispatcher(**mocks: MagicMock):
    """Return a side_effect for ``boto3.client`` that dispatches by service."""
    def _factory(service_name, **kwargs):
        if service_name in mocks:
            return mocks[service_name]
        return MagicMock()
    return _factory


# ---------------------------------------------------------------------------
# Tests: check_tool_permissions
# ---------------------------------------------------------------------------


class TestCheckToolPermissions:
    @pytest.mark.asyncio
    async def test_all_permissions_allowed(self):
        """Tool with all permissions allowed → is_sufficient=True."""
        actions = TOOL_PERMISSIONS["parity"]
        sts = _make_sts_mock()
        iam = _make_iam_all_allowed(actions)

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            result = await check_tool_permissions("parity")

        assert result.is_sufficient is True
        assert set(result.allowed) == set(actions)
        assert result.denied == []
        assert result.errors == []
        assert result.tool == "parity"

    @pytest.mark.asyncio
    async def test_some_permissions_denied(self):
        """Tool with some permissions denied → is_sufficient=False, denied populated."""
        actions = TOOL_PERMISSIONS["parity"]
        allowed_actions = actions[:2]
        denied_actions = actions[2:]

        sts = _make_sts_mock()
        iam = _make_iam_mixed(allowed_actions, denied_actions)

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            result = await check_tool_permissions("parity")

        assert result.is_sufficient is False
        assert set(result.allowed) == set(allowed_actions)
        assert set(result.denied) == set(denied_actions)
        assert result.errors == []

    @pytest.mark.asyncio
    async def test_simulate_fails_fallback_to_sts(self):
        """SimulatePrincipalPolicy fails → fallback with warning, is_sufficient=True."""
        from botocore.exceptions import ClientError

        sts = _make_sts_mock()
        iam = MagicMock()
        iam.simulate_principal_policy.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Not authorized"}},
            "SimulatePrincipalPolicy",
        )

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            result = await check_tool_permissions("parity")

        assert result.is_sufficient is True  # advisory — don't block
        assert result.allowed == []
        assert result.denied == []
        assert len(result.errors) == 1
        assert "SimulatePrincipalPolicy denied or failed" in result.errors[0]
        assert "Falling back to STS identity check" in result.errors[0]

    @pytest.mark.asyncio
    async def test_sts_call_fails(self):
        """STS GetCallerIdentity fails → is_sufficient=False, all actions denied."""
        from botocore.exceptions import NoCredentialsError

        sts = MagicMock()
        sts.get_caller_identity.side_effect = NoCredentialsError()

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts)):
            result = await check_tool_permissions("parity")

        assert result.is_sufficient is False
        assert set(result.denied) == set(TOOL_PERMISSIONS["parity"])
        assert len(result.errors) == 1
        assert "STS call failed" in result.errors[0]

    @pytest.mark.asyncio
    async def test_unknown_tool(self):
        """Unknown tool name → empty permissions, is_sufficient=True."""
        result = await check_tool_permissions("nonexistent_tool")

        assert result.is_sufficient is True
        assert result.allowed == []
        assert result.denied == []
        assert result.errors == []
        assert result.tool == "nonexistent_tool"

    @pytest.mark.asyncio
    async def test_report_tool_no_permissions(self):
        """Report tool has no required permissions → is_sufficient=True."""
        result = await check_tool_permissions("report")

        assert result.is_sufficient is True
        assert result.allowed == []
        assert result.denied == []
        assert result.errors == []
        assert result.tool == "report"

    @pytest.mark.asyncio
    async def test_region_passed_to_simulate(self):
        """When region is provided, it's used in the simulate call."""
        actions = TOOL_PERMISSIONS["parity"]
        sts = _make_sts_mock()
        iam = _make_iam_all_allowed(actions)

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            result = await check_tool_permissions("parity", region="us-east-1")

        assert result.is_sufficient is True
        call_kwargs = iam.simulate_principal_policy.call_args[1]
        assert "ResourceArns" in call_kwargs
        assert "us-east-1" in call_kwargs["ResourceArns"][0]


# ---------------------------------------------------------------------------
# Tests: check_all_permissions
# ---------------------------------------------------------------------------


class TestCheckAllPermissions:
    @pytest.mark.asyncio
    async def test_returns_result_per_tool(self):
        """check_all_permissions returns one result per tool."""
        tools = ["parity", "impact", "report"]
        all_actions = TOOL_PERMISSIONS["parity"] + TOOL_PERMISSIONS["impact"]

        sts = _make_sts_mock()
        iam = _make_iam_all_allowed(all_actions)

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            results = await check_all_permissions(tools)

        assert len(results) == 3
        assert results[0].tool == "parity"
        assert results[1].tool == "impact"
        assert results[2].tool == "report"
        assert results[2].is_sufficient is True

    @pytest.mark.asyncio
    async def test_empty_tool_list(self):
        """Empty tool list → empty results."""
        results = await check_all_permissions([])
        assert results == []

    @pytest.mark.asyncio
    async def test_mixed_results(self):
        """One tool allowed, another denied → mixed results."""
        parity_actions = TOOL_PERMISSIONS["parity"]
        impact_actions = TOOL_PERMISSIONS["impact"]

        sts = _make_sts_mock()

        def simulate_side_effect(**kwargs):
            actions = kwargs.get("ActionNames", [])
            results = []
            for a in actions:
                if a in parity_actions:
                    results.append({"EvalActionName": a, "EvalDecision": "allowed"})
                else:
                    results.append({"EvalActionName": a, "EvalDecision": "implicitDeny"})
            return {"EvaluationResults": results}

        iam = MagicMock()
        iam.simulate_principal_policy.side_effect = simulate_side_effect

        with patch("boto3.client", side_effect=_client_dispatcher(sts=sts, iam=iam)):
            results = await check_all_permissions(["parity", "impact"])

        assert results[0].is_sufficient is True   # parity all allowed
        assert results[1].is_sufficient is False   # impact all denied


# ---------------------------------------------------------------------------
# Tests: IAMCheckResult model
# ---------------------------------------------------------------------------


class TestIAMCheckResultModel:
    def test_defaults(self):
        """Model defaults are correct."""
        result = IAMCheckResult(tool="test")
        assert result.tool == "test"
        assert result.allowed == []
        assert result.denied == []
        assert result.errors == []
        assert result.is_sufficient is True

    def test_serialization(self):
        """Model serializes to dict correctly."""
        result = IAMCheckResult(
            tool="parity",
            allowed=["ssm:GetParametersByPath"],
            denied=["pricing:GetProducts"],
            errors=[],
            is_sufficient=False,
        )
        data = result.model_dump()
        assert data["tool"] == "parity"
        assert data["is_sufficient"] is False
        assert len(data["allowed"]) == 1
        assert len(data["denied"]) == 1


# ---------------------------------------------------------------------------
# Tests: TOOL_PERMISSIONS constant
# ---------------------------------------------------------------------------


class TestToolPermissions:
    def test_parity_permissions_defined(self):
        assert "parity" in TOOL_PERMISSIONS
        assert len(TOOL_PERMISSIONS["parity"]) > 0

    def test_impact_permissions_defined(self):
        assert "impact" in TOOL_PERMISSIONS
        assert len(TOOL_PERMISSIONS["impact"]) > 0

    def test_report_has_no_permissions(self):
        assert "report" in TOOL_PERMISSIONS
        assert TOOL_PERMISSIONS["report"] == []

    def test_cost_is_commented_out(self):
        """Cost Comparator permissions are deferred — not in the dict."""
        assert "cost" not in TOOL_PERMISSIONS
