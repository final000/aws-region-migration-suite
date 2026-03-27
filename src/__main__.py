"""CLI entry point: python -m src

Supports two transport modes:
  python -m src              # stdio (default)
  python -m src --transport http  # streamable HTTP
"""

from __future__ import annotations

import argparse
import os


def main() -> None:
    """Entry point for the ``aws-region-migration`` console script."""
    parser = argparse.ArgumentParser(
        description="AWS Region Migration Assessment Suite — MCP Server",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("MCP_HTTP_HOST", "0.0.0.0"),
        help="HTTP host (default: 0.0.0.0, or MCP_HTTP_HOST env var)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_HTTP_PORT", "8000")),
        help="HTTP port (default: 8000, or MCP_HTTP_PORT env var)",
    )
    args = parser.parse_args()

    from src.mcp_server.server import run_http, run_stdio

    if args.transport == "http":
        run_http(host=args.host, port=args.port)
    else:
        run_stdio()


if __name__ == "__main__":
    main()
