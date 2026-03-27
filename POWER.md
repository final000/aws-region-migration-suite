# AWS Region Migration Assessment Suite

MCP-based tools for evaluating AWS region migration feasibility, service readiness, and resource impact.

## Tools

### `analyze_service_parity`

Compare AWS service and feature availability between two regions using a five-layer detection strategy.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `check_level` | string | no | `"feature"` | `"service"`, `"feature"`, or `"sku"` |
| `services_filter` | string[] | no | all | Restrict to specific services |

Returns structured JSON with gaps grouped by detection layer, summary counts, stale overrides, and cross-validation discrepancies.

### `generate_parity_report`

Runs parity analysis and returns a formatted markdown report. Same parameters as `analyze_service_parity`.

### `assess_migration_impact`

Inventory resources in the source region and classify each as blocked, impacted, or safe based on parity gaps.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `parity_data` | object | no | — | Output from `analyze_service_parity`. Auto-runs if omitted |
| `resource_filters` | object | no | — | Filter by `tags`, `services`, or `exclude_resource_types` |
| `include_dependencies` | boolean | no | `true` | Analyze cross-resource dependencies |

Returns classified resources with readiness score. Discovery uses AWS Config, Resource Explorer, or direct API fallback depending on what's available.

### `generate_impact_report`

Runs impact assessment and returns a formatted markdown report.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `resource_filters` | object | no | — | Filter by `tags`, `services`, or `exclude_resource_types` |
| `include_dependencies` | boolean | no | `true` | Analyze cross-resource dependencies |

### `generate_migration_report`

Produce a consolidated migration readiness report combining parity and impact data with AI-enriched narratives.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `cost_data` | object | no | `null` | Reserved for future Cost Comparator output |
| `parity_data` | object | no | — | Output from `analyze_service_parity`. Auto-runs if omitted |
| `impact_data` | object | no | — | Output from `assess_migration_impact`. Auto-runs if omitted |
| `audience` | string | no | `"both"` | `"executive"`, `"technical"`, or `"both"` |

Returns a consolidated report with sections: Executive Summary, Service Gap Analysis, Resource Impact, Recommendations, and Migration Readiness. Audience parameter controls detail level.

## Typical Workflow

1. Run `analyze_service_parity` to identify gaps between regions
2. Run `assess_migration_impact` to classify your resources against those gaps
3. Use `generate_impact_report` for a human-readable summary

The Impact Assessor auto-invokes the Parity Analyzer when `parity_data` is omitted, so step 2 alone covers both.

For a full consolidated report, use `generate_migration_report` — it auto-runs both upstream tools if their data isn't provided.

## Installation

```bash
pip install -e '.[dev]'
```

## Running the MCP Server

```bash
# stdio transport (default — for Kiro, Claude Code, etc.)
python -m src

# streamable HTTP transport (for remote clients)
python -m src --transport http --host 0.0.0.0 --port 8000
```

### MCP Config (Kiro / Claude Code)

```json
{
  "mcpServers": {
    "aws-region-migration": {
      "command": "python",
      "args": ["-m", "src"],
      "cwd": "/path/to/aws-region-migration-suite"
    }
  }
}
```
