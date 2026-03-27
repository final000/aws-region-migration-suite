"""IAM permission pre-check for tool execution.

Validates required IAM permissions before tool execution using
``iam:SimulatePrincipalPolicy``.  If the caller lacks permission to
simulate, falls back to a simple ``sts:GetCallerIdentity`` check and
returns a warning.

Requirements: 19.1, 19.2
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Required permissions per tool
# ---------------------------------------------------------------------------

TOOL_PERMISSIONS: dict[str, list[str]] = {
    "parity": [
        "ssm:GetParametersByPath",                  # Layer 1
        "ec2:DescribeInstanceTypeOfferings",         # Layer 4
        "rds:DescribeOrderableDBInstanceOptions",    # Layer 4
        "pricing:GetProducts",                       # Layer 4
    ],
    "impact": [
        "sts:GetCallerIdentity",
        "config:DescribeConfigurationRecorderStatus",
        "resource-explorer-2:ListIndexes",
        "resource-explorer-2:Search",
        "ec2:DescribeInstances",
        "rds:DescribeDBInstances",
        "rds:DescribeDBClusters",
        "lambda:ListFunctions",
        "lambda:ListEventSourceMappings",
        "ecs:ListClusters",
        "ecs:ListServices",
        "s3:ListAllMyBuckets",
        "dynamodb:ListTables",
        "tag:GetResources",
    ],
    "report": [],  # Report generator doesn't call AWS APIs directly
    # "cost": ["ce:GetCostAndUsage", "pricing:GetProducts"]  # DEFERRED
}


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------

class IAMCheckResult(BaseModel):
    """Structured result of an IAM permission check for a single tool."""

    tool: str
    allowed: list[str] = Field(default_factory=list)
    denied: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    is_sufficient: bool = True


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _get_caller_arn() -> str:
    """Return the ARN of the current caller via STS."""
    import boto3

    sts = boto3.client("sts")
    identity = sts.get_caller_identity()
    return identity["Arn"]


async def _simulate_permissions(
    caller_arn: str,
    actions: list[str],
    region: str | None = None,
) -> dict[str, str]:
    """Simulate IAM permissions and return a mapping of action → decision.

    Raises on any AWS error so the caller can handle fallback.
    """
    import boto3

    kwargs: dict[str, Any] = {
        "PolicySourceArn": caller_arn,
        "ActionNames": actions,
    }
    if region:
        kwargs["ResourceArns"] = [f"arn:aws:*:{region}:*:*"]

    iam = boto3.client("iam")
    response = iam.simulate_principal_policy(**kwargs)

    results: dict[str, str] = {}
    for item in response.get("EvaluationResults", []):
        action = item.get("EvalActionName", "")
        decision = item.get("EvalDecision", "implicitDeny")
        results[action] = decision
    return results


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def check_tool_permissions(
    tool: str,
    region: str | None = None,
) -> IAMCheckResult:
    """Check whether the caller has the IAM permissions required by *tool*.

    Uses ``iam:SimulatePrincipalPolicy`` to evaluate each permission.
    If SimulatePrincipalPolicy itself is denied, falls back to a simple
    ``sts:GetCallerIdentity`` check and returns a warning in ``errors``.

    Returns an :class:`IAMCheckResult` with allowed/denied lists.
    """
    actions = TOOL_PERMISSIONS.get(tool, [])

    # No permissions needed → trivially sufficient
    if not actions:
        return IAMCheckResult(tool=tool, is_sufficient=True)

    try:
        caller_arn = await _get_caller_arn()
    except Exception as exc:
        logger.warning("Failed to get caller identity: %s", exc)
        return IAMCheckResult(
            tool=tool,
            denied=list(actions),
            errors=[f"Unable to verify permissions — STS call failed: {exc}"],
            is_sufficient=False,
        )

    try:
        decisions = await _simulate_permissions(caller_arn, actions, region)
    except Exception as exc:
        # SimulatePrincipalPolicy itself failed — fall back to STS check
        logger.warning(
            "SimulatePrincipalPolicy failed (%s); falling back to STS identity check",
            exc,
        )
        return IAMCheckResult(
            tool=tool,
            allowed=[],
            denied=[],
            errors=[
                f"Unable to simulate IAM permissions (SimulatePrincipalPolicy denied or failed: {exc}). "
                "Falling back to STS identity check — credentials are valid but "
                "individual permissions could not be verified."
            ],
            is_sufficient=True,  # advisory — we can't confirm, so don't block
        )

    allowed: list[str] = []
    denied: list[str] = []
    for action in actions:
        decision = decisions.get(action, "implicitDeny")
        if decision == "allowed":
            allowed.append(action)
        else:
            denied.append(action)

    return IAMCheckResult(
        tool=tool,
        allowed=allowed,
        denied=denied,
        is_sufficient=len(denied) == 0,
    )


async def check_all_permissions(
    tools: list[str],
    region: str | None = None,
) -> list[IAMCheckResult]:
    """Check permissions for multiple tools.

    Returns one :class:`IAMCheckResult` per tool in the same order as
    the input list.
    """
    results: list[IAMCheckResult] = []
    for tool in tools:
        result = await check_tool_permissions(tool, region)
        results.append(result)
    return results
