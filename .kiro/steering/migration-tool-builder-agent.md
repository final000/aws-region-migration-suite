---
inclusion: always
---

# AWS Region Migration Tool — Steering Rules

## Project Overview

This is an MCP-based tool suite for assessing AWS region migrations. The v1 product ships with three tools:
1. Parity Analyzer (implemented) — compares service/feature availability between regions
2. Impact Assessor (implemented) — inventories resources and cross-references against parity gaps
3. Report Generator (in progress) — consolidates outputs into a migration readiness report

Deferred to a future release:
4. Cost Comparator (deferred) — compares costs between source and target regions

The design document lives at `#[[file:aws-region-migration-tool-design.md]]`.

## Architecture Rules

- All data processing is deterministic — never use AI/LLM for math, availability checks, or resource matching
- All service availability data must come from live AWS APIs or curated overrides, never from LLM knowledge
- Pydantic models in `src/models/` define all tool input/output schemas
- MCP tools are registered in `src/mcp_server/server.py` using FastMCP decorators
- Input validation uses `src/utils/validation.py` — always validate region codes, check levels, and audience params via the existing helpers
- Future tools (Cost Comparator) are gated behind the `ENABLE_ALL_TOOLS` env var feature flag

## Parity Analyzer Layers

The parity analyzer uses a multi-layer detection strategy. Each layer is independent and runs concurrently:
- Layer 0: AWS Knowledge MCP Server (cross-validation baseline)
- Layer 1: SSM Parameter Store (service-level availability)
- Layer 2: botocore endpoints.json (sub-service/API-level)
- Layer 3: Service-specific API calls + curated YAML overrides (feature-level)
- Layer 4: Pricing API (SKU/instance-type level)

Layer implementations live in `src/tools/parity_analyzer/layer{N}_*.py`. The orchestrator is `src/tools/parity_analyzer/analyzer.py`.

## Coding Conventions

- Python 3.10+ with `from __future__ import annotations`
- Use `async/await` for all tool entry points and layer detection functions
- Use `asyncio.gather` for concurrent layer execution
- Pydantic v2 `BaseModel` for all data models with `Field(default_factory=...)` for mutable defaults
- Type hints on all function signatures using `list[str]`, `dict[str, Any]`, `X | None` syntax (not `Optional` or `List`)
- Logging via `logging.getLogger(__name__)` — no print statements
- Imports use absolute paths from `src.*` (e.g. `from src.models.parity import ParityResult`)

## Testing Conventions

- Tests live in `tests/` and use pytest with `asyncio_mode = "auto"`
- AWS service mocking uses `moto` library
- Use `hypothesis` for property-based testing where appropriate
- Test files follow `test_{module_name}.py` naming
- Integration tests that hit real AWS APIs are in separate `test_*_integration_*.py` files

## Curated Overrides

- Feature overrides that can't be detected via API live in `src/tools/parity_analyzer/feature_overrides.yaml`
- Entries older than 30 days should be flagged as stale
- Each entry must include `service`, `feature`, `available_regions`, `source_url`, and `last_verified`

## AWS Knowledge Verification

During design and implementation, always use the available AWS knowledge tools to verify information and fill gaps:
- Use `search_documentation` and `read_documentation` (AWS Documentation MCP) to check for latest service details, feature availability, API behavior, and best practices
- Use `get_regional_availability` (AWS Knowledge MCP) to verify service/feature availability in specific regions
- Use `recommend` to discover related or newly released documentation pages

Never rely on stale or assumed knowledge about AWS services. If something is unclear or potentially outdated — look it up. This is especially important for:
- Region-specific service availability and feature support
- API parameters, limits, and quotas
- Pricing model details and instance type availability
- New features or recent changes to existing services

## Spec Alignment

Whenever a change is made to the codebase, implementation approach, or project scope, always keep the three spec documents in sync:
- `#[[file:.kiro/specs/aws-region-migration-tool/requirements.md]]` — what we're building and why
- `#[[file:.kiro/specs/aws-region-migration-tool/design.md]]` — how we're building it
- `#[[file:.kiro/specs/aws-region-migration-tool/tasks.md]]` — what's left to do and current status

If a change affects any of these, update all three to reflect the current state. For example:
- New feature or scope change → update requirements, then propagate to design and tasks
- Architecture or implementation change → update design, check requirements still hold, update task status
- Task completed or reprioritized → update tasks, verify design and requirements are still accurate

Never leave the spec docs out of date — they are the source of truth for the project.

## Error Handling

- Tool-level validation errors use `ValidationError` from `src/utils/validation.py` which produces structured MCP error responses via `.to_mcp_error()`
- AWS API errors should be caught and logged, not propagated — degrade gracefully (e.g. if Layer 0 Knowledge MCP is unavailable, continue with other layers)
