"""Layer 0 — AWS Knowledge MCP Server integration.

Connects to the AWS Knowledge MCP Server at
``https://knowledge-mcp.global.api.aws`` via JSONRPC-over-HTTP and calls
``aws___get_regional_availability`` for both source and target regions
to retrieve service and feature availability.

Gaps are computed where the source shows ``isAvailableIn`` but the target
shows anything other than ``isAvailableIn`` (e.g. ``isPlannedIn``,
``isNotExpandingIn``, or a target quarter like ``2026 Q1``).

All gaps are labelled with confidence ``"aws_knowledge_catalog"``.

If the Knowledge MCP Server is unreachable (network error, rate limit),
the layer returns an empty result with ``knowledge_mcp_unavailable=True``.
No AWS credentials or account are required.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from src.models.parity import FeatureGap, ServiceGap

logger = logging.getLogger(__name__)

KNOWLEDGE_MCP_URL = "https://knowledge-mcp.global.api.aws"

# MCP tool name on the Knowledge MCP Server
_TOOL_NAME = "aws___get_regional_availability"

# Retry configuration for rate-limit errors
_MAX_RETRIES = 3
_INITIAL_BACKOFF_SECONDS = 1.0

# HTTP request timeout (seconds)
_REQUEST_TIMEOUT = 30


@dataclass
class Layer0Result:
    """Result from the AWS Knowledge MCP Server query."""

    service_gaps: list[ServiceGap] = field(default_factory=list)
    feature_gaps: list[FeatureGap] = field(default_factory=list)
    knowledge_mcp_unavailable: bool = False


class _MCPSession:
    """Lightweight MCP-over-HTTP session using plain JSONRPC POST requests.

    The AWS Knowledge MCP Server speaks standard JSONRPC 2.0 over HTTP
    POST (not SSE streaming), so we use ``httpx`` directly instead of
    the MCP Python SDK's ``streamablehttp_client`` which expects SSE.
    """

    def __init__(self, base_url: str) -> None:
        self._url = base_url.rstrip("/")
        self._headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self._next_id = 1
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(_REQUEST_TIMEOUT, connect=10)
        )

    async def initialize(self) -> dict[str, Any]:
        """Perform the MCP initialize handshake."""
        resp = await self._rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "parity-analyzer", "version": "1.0"},
        })
        # Store session ID if the server provides one
        session_id = resp.headers.get("mcp-session-id", "")
        if session_id:
            self._headers["mcp-session-id"] = session_id

        result = resp.json().get("result", {})

        # Send initialized notification (fire-and-forget)
        await self._notify("notifications/initialized")
        return result

    async def call_tool(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Call an MCP tool and return the parsed result."""
        resp = await self._rpc("tools/call", {
            "name": tool_name,
            "arguments": arguments,
        })
        data = resp.json()
        if "error" in data:
            raise RuntimeError(
                f"MCP tool error: {json.dumps(data['error'])}"
            )
        return data.get("result", {})

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    async def _rpc(self, method: str, params: dict[str, Any]) -> httpx.Response:
        """Send a JSONRPC request and return the raw response."""
        msg_id = self._next_id
        self._next_id += 1
        payload = {
            "jsonrpc": "2.0",
            "method": method,
            "id": msg_id,
            "params": params,
        }
        return await self._client.post(
            self._url, json=payload, headers=self._headers
        )

    async def _notify(self, method: str) -> None:
        """Send a JSONRPC notification (no id, no response expected)."""
        payload = {"jsonrpc": "2.0", "method": method}
        try:
            await self._client.post(
                self._url, json=payload, headers=self._headers
            )
        except Exception:
            pass  # Notifications are best-effort


async def _call_with_retry(
    session: _MCPSession,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Call an MCP tool with exponential backoff on rate-limit errors.

    Retries up to ``_MAX_RETRIES`` times when the server returns a
    rate-limit or transient error.  Returns the parsed tool result
    on success, or raises on permanent failure.
    """
    backoff = _INITIAL_BACKOFF_SECONDS

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            result = await session.call_tool(tool_name, arguments)
        except RuntimeError as exc:
            error_text = str(exc).lower()
            is_rate_limit = any(
                phrase in error_text
                for phrase in ("rate limit", "throttl", "too many requests", "429")
            )
            if is_rate_limit and attempt < _MAX_RETRIES:
                logger.warning(
                    "Rate limited by Knowledge MCP Server (attempt %d/%d), "
                    "retrying in %.1fs",
                    attempt, _MAX_RETRIES, backoff,
                )
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            raise

        if result.get("isError"):
            error_text = ""
            for block in result.get("content", []):
                if isinstance(block, dict) and "text" in block:
                    error_text += block["text"]
            error_lower = error_text.lower()
            is_rate_limit = any(
                phrase in error_lower
                for phrase in ("rate limit", "throttl", "too many requests", "429")
            )
            if is_rate_limit and attempt < _MAX_RETRIES:
                logger.warning(
                    "Rate limited by Knowledge MCP Server (attempt %d/%d), "
                    "retrying in %.1fs: %s",
                    attempt, _MAX_RETRIES, backoff, error_text[:200],
                )
                await asyncio.sleep(backoff)
                backoff *= 2
                continue
            raise RuntimeError(
                f"Knowledge MCP Server tool '{tool_name}' failed: {error_text[:500]}"
            )

        return result

    raise RuntimeError("Exhausted retries for Knowledge MCP Server")  # pragma: no cover


def _parse_availability_response(result: dict[str, Any]) -> dict[str, str]:
    """Parse the ``aws___get_regional_availability`` response.

    The server returns content blocks with a nested JSON structure::

        {"content": [{"type": "text", "text": "{\"content\":{\"result\":{
            \"products\":{
                \"Amazon Neptune\":{\"status\":\"isPlannedIn\",\"launch_date\":\"2026 Q3\"},
                \"Amazon DocumentDB\":{\"status\":\"isAvailableIn\"}
            },
            \"next_token\":null
        }}}"}]}

    Returns a ``{product_name: status}`` mapping.
    """
    availability: dict[str, str] = {}

    for block in result.get("content", []):
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text", "")
        if not text:
            continue

        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue

        # Navigate the nested structure
        products = (
            data.get("content", {})
            .get("result", {})
            .get("products", {})
        )
        if not products and isinstance(data, dict):
            # Fallback: maybe the structure is flat
            products = data.get("result", {}).get("products", {})
        if not products and isinstance(data, dict):
            products = data.get("products", {})

        for name, info in products.items():
            if isinstance(info, dict):
                status = info.get("status", "")
            else:
                status = str(info)
            if name and status:
                availability[name] = status

    return availability


# Availability status that means "available"
_AVAILABLE_STATUSES = {"isAvailableIn", "Available"}


def _compute_gaps(
    source_availability: dict[str, str],
    target_availability: dict[str, str],
    services_filter: list[str] | None = None,
) -> tuple[list[ServiceGap], list[FeatureGap]]:
    """Compute gaps where source is available but target is not.

    Returns ``(service_gaps, feature_gaps)``.  The Knowledge MCP Server
    returns product names like ``"Amazon Neptune"`` or
    ``"Amazon S3 / Glacier Deep Archive"``.  We treat entries containing
    a separator as feature-level and plain names as service-level.
    """
    service_gaps: list[ServiceGap] = []
    feature_gaps: list[FeatureGap] = []

    filter_set: set[str] | None = None
    if services_filter:
        filter_set = {s.lower() for s in services_filter}

    for name, source_status in source_availability.items():
        if source_status not in _AVAILABLE_STATUSES:
            continue

        target_status = target_availability.get(name, "")
        if target_status in _AVAILABLE_STATUSES:
            continue

        # Determine if this is a service-level or feature-level entry
        is_feature = False
        service_name = name
        feature_name = ""

        for sep in (" / ", " - ", ": "):
            if sep in name:
                parts = name.split(sep, 1)
                service_name = parts[0].strip()
                feature_name = parts[1].strip()
                is_feature = True
                break

        # Apply services filter
        if filter_set and service_name.lower() not in filter_set:
            continue

        if is_feature and feature_name:
            feature_gaps.append(
                FeatureGap(
                    service=service_name,
                    feature=feature_name,
                    detection_method="knowledge_catalog",
                    confidence="aws_knowledge_catalog",
                    detected_by=["layer0"],
                )
            )
        else:
            service_gaps.append(
                ServiceGap(
                    service=service_name,
                    confidence="aws_knowledge_catalog",
                    detected_by=["layer0"],
                )
            )

    service_gaps.sort(key=lambda g: g.service)
    feature_gaps.sort(key=lambda g: (g.service, g.feature))
    return service_gaps, feature_gaps


async def _query_region_availability(
    session: _MCPSession,
    region: str,
    services_filter: list[str] | None = None,
) -> dict[str, str]:
    """Query the Knowledge MCP Server for product availability in *region*.

    When *services_filter* is provided, passes it as the ``filters``
    parameter to restrict the query.  Otherwise queries all products
    (paginating via ``next_token``).

    Returns a ``{product_name: status}`` mapping.
    """
    all_availability: dict[str, str] = {}
    next_token: str | None = None

    while True:
        arguments: dict[str, Any] = {
            "resource_type": "product",
            "region": region,
        }
        if services_filter:
            arguments["filters"] = services_filter
        if next_token:
            arguments["next_token"] = next_token

        result = await _call_with_retry(session, _TOOL_NAME, arguments)
        page = _parse_availability_response(result)
        all_availability.update(page)

        # Extract next_token for pagination
        found_token: str | None = None
        for block in result.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                try:
                    data = json.loads(block["text"])
                    nt = data.get("content", {}).get("result", {}).get("next_token")
                    if nt and nt != "null":
                        found_token = nt
                        break
                except (json.JSONDecodeError, TypeError):
                    pass

        if not found_token:
            break

        # Guard against infinite loop: if token didn't change, stop
        if found_token == next_token:
            logger.warning("Pagination token unchanged, stopping to avoid infinite loop")
            break

        next_token = found_token

    return all_availability


async def detect_knowledge_gaps(
    source_region: str,
    target_region: str,
    services_filter: list[str] | None = None,
    *,
    knowledge_mcp_url: str = KNOWLEDGE_MCP_URL,
) -> Layer0Result:
    """Query the AWS Knowledge MCP Server and return parity gaps.

    Parameters
    ----------
    source_region:
        AWS region code where workloads currently run.
    target_region:
        AWS region code to evaluate.
    services_filter:
        When provided, only report gaps for services in this list.
    knowledge_mcp_url:
        Override the Knowledge MCP Server URL (useful for testing).

    Returns
    -------
    Layer0Result
        Contains service and feature gaps with ``"aws_knowledge_catalog"``
        confidence, or ``knowledge_mcp_unavailable=True`` on failure.
    """
    session = _MCPSession(knowledge_mcp_url)
    try:
        await session.initialize()

        # Query both regions concurrently
        source_task = _query_region_availability(
            session, source_region, services_filter
        )
        target_task = _query_region_availability(
            session, target_region, services_filter
        )

        source_availability, target_availability = await asyncio.gather(
            source_task, target_task
        )

        service_gaps, feature_gaps = _compute_gaps(
            source_availability,
            target_availability,
            services_filter,
        )

        return Layer0Result(
            service_gaps=service_gaps,
            feature_gaps=feature_gaps,
            knowledge_mcp_unavailable=False,
        )

    except Exception as exc:
        logger.warning(
            "AWS Knowledge MCP Server unreachable, falling back to "
            "Layers 1-3 only: %s",
            exc,
        )
        return Layer0Result(knowledge_mcp_unavailable=True)
    finally:
        try:
            await asyncio.wait_for(session.close(), timeout=5)
        except Exception:
            pass
