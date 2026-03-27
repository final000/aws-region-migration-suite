"""Reusable parameter validators and structured MCP error builder.

Validators raise ``ValidationError`` on invalid input. The MCP server
catches these and returns structured error responses to the client.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Validation error
# ---------------------------------------------------------------------------

class ValidationError(Exception):
    """Raised when a tool parameter fails validation."""

    def __init__(self, parameter: str, value: str, message: str) -> None:
        self.parameter = parameter
        self.value = value
        self.message = message
        super().__init__(message)

    def to_mcp_error(self) -> dict:
        """Return a structured MCP error response dict."""
        return {
            "error": {
                "type": "invalid_params",
                "parameter": self.parameter,
                "provided_value": self.value,
                "message": self.message,
            }
        }


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Pattern: 2-3 lowercase letters, dash, region descriptor, dash, digit
_REGION_PATTERN = re.compile(
    r"^[a-z]{2,3}-[a-z]+-\d$"
)

VALID_CHECK_LEVELS = frozenset({"service", "feature", "sku"})
VALID_AUDIENCES = frozenset({"executive", "technical", "both"})


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------

def validate_region_code(value: str, parameter_name: str = "region") -> None:
    """Validate an AWS region code format (e.g. us-east-1, ap-southeast-3).

    Raises:
        ValidationError: If the value does not match the expected pattern.
    """
    if not value or not _REGION_PATTERN.match(value):
        raise ValidationError(
            parameter=parameter_name,
            value=str(value),
            message=(
                f"Invalid AWS region code: '{value}'. "
                "Expected format: us-east-1"
            ),
        )


def validate_check_level(value: str) -> None:
    """Validate a parity analysis check level.

    Raises:
        ValidationError: If the value is not one of service, feature, sku.
    """
    if value not in VALID_CHECK_LEVELS:
        raise ValidationError(
            parameter="check_level",
            value=str(value),
            message=(
                f"Invalid check_level: '{value}'. "
                f"Must be one of: {', '.join(sorted(VALID_CHECK_LEVELS))}"
            ),
        )


def validate_audience(value: str) -> None:
    """Validate a report audience type.

    Raises:
        ValidationError: If the value is not one of executive, technical, both.
    """
    if value not in VALID_AUDIENCES:
        raise ValidationError(
            parameter="audience",
            value=str(value),
            message=(
                f"Invalid audience: '{value}'. "
                f"Must be one of: {', '.join(sorted(VALID_AUDIENCES))}"
            ),
        )


# ---------------------------------------------------------------------------
# AWS credential validation
# ---------------------------------------------------------------------------

@dataclass
class CredentialCheckResult:
    """Result of an AWS credential validation check."""

    valid: bool
    account_id: str | None = None
    arn: str | None = None
    user_id: str | None = None
    error_message: str | None = None


async def check_aws_credentials() -> CredentialCheckResult:
    """Validate AWS credentials by calling ``sts:GetCallerIdentity``.

    Returns a :class:`CredentialCheckResult` indicating whether credentials
    are valid.  On success, includes the account ID, ARN, and user ID.
    On failure, includes a human-readable error message.

    This function never raises — it catches all exceptions and returns
    a result with ``valid=False``.
    """
    import boto3
    from botocore.exceptions import (
        BotoCoreError,
        ClientError,
        NoCredentialsError,
    )

    try:
        sts = boto3.client("sts")
        identity = sts.get_caller_identity()
        return CredentialCheckResult(
            valid=True,
            account_id=identity.get("Account"),
            arn=identity.get("Arn"),
            user_id=identity.get("UserId"),
        )
    except NoCredentialsError:
        msg = (
            "No AWS credentials found. Configure credentials via environment "
            "variables, ~/.aws/credentials, or an IAM role."
        )
        logger.warning("Credential check failed: %s", msg)
        return CredentialCheckResult(valid=False, error_message=msg)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "Unknown")
        msg = (
            f"AWS credentials are invalid or expired (error: {code}). "
            "Please refresh your credentials and try again."
        )
        logger.warning("Credential check failed: %s", msg)
        return CredentialCheckResult(valid=False, error_message=msg)
    except BotoCoreError as exc:
        msg = f"AWS credential check failed: {exc}"
        logger.warning("Credential check failed: %s", msg)
        return CredentialCheckResult(valid=False, error_message=msg)
    except Exception as exc:
        msg = f"Unexpected error during credential check: {exc}"
        logger.warning("Credential check failed: %s", msg)
        return CredentialCheckResult(valid=False, error_message=msg)
