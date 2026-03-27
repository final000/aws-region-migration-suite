---
name: "aws-region-migration"
displayName: "AWS Region Migration Assessment"
description: "Evaluate feasibility, service readiness, and resource impact of AWS region migrations. Uses a five-layer detection strategy to compare service parity, inventory resources, and produce consolidated migration readiness reports."
keywords: ["aws", "region", "migration", "parity", "impact-assessment"]
author: "ythanit"
---

# AWS Region Migration Assessment

## Overview

An MCP-powered tool suite for assessing AWS region migrations. It answers the key question: "Can I move my workloads from region A to region B, and what will break?"

The suite uses a five-layer detection strategy to compare service and feature availability between regions, inventories your actual AWS resources, classifies each as blocked/impacted/safe, and produces a consolidated migration readiness report with a numerical score.

Three tools ship in v1:
- Parity Analyzer — compares service/feature availability across regions
- Impact Assessor — inventories resources and cross-references against parity gaps
- Report Generator — consolidates everything into a migration readiness report

## Available Steering Files

- **migration-workflow** — Full step-by-step migration assessment workflow, readiness score interpretation, and decision framework
- **parity-analysis** — Deep dive into the five-layer detection strategy, check levels, cross-validation, confidence indicators, and curated overrides
- **impact-assessment** — Resource discovery tiers, classification logic, readiness score formula, dependency analysis, and IAM permissions

Call `readSteering` to access specific guides as needed.

## Onboarding

### Prerequisites

- Python 3.10+ and `uv` installed ([install uv](https://docs.astral.sh/uv/getting-started/installation/))
- AWS credentials configured (IAM user or assumed role with read access)
- Required AWS permissions: `config:*`, `resource-explorer-2:*`, `ssm:GetParametersByPath`, `ec2:Describe*`, `pricing:GetProducts`, `sts:GetCallerIdentity`

### Installation

Install this power in Kiro and the MCP server runs automatically via `uvx` from GitHub — no manual clone or pip install needed.

For local development:

```bash
git clone https://github.com/final000/aws-region-migration-suite.git
cd aws-region-migration-suite
pip install -e '.[dev]'
```

## Common Workflows

### Quick Migration Check

Just want to know if a migration is feasible? One tool does it all:

```
generate_migration_report(
    source_region="us-east-1",
    target_region="ap-southeast-7"
)
```

This auto-runs parity analysis and impact assessment, then produces a consolidated report with a readiness score.

### Step-by-Step Analysis

For more control, run each stage independently:

1. Check service parity:
```
analyze_service_parity(
    source_region="us-east-1",
    target_region="ap-southeast-7",
    check_level="feature"
)
```

2. Assess resource impact:
```
assess_migration_impact(
    source_region="us-east-1",
    target_region="ap-southeast-7"
)
```

3. Generate a human-readable report:
```
generate_impact_report(
    source_region="us-east-1",
    target_region="ap-southeast-7"
)
```

### Scoped Analysis

Filter to specific services when you only care about a subset:

```
analyze_service_parity(
    source_region="us-east-1",
    target_region="eu-west-1",
    services_filter=["Amazon EC2", "AWS Lambda", "Amazon S3"]
)
```

### Deep Dependency Analysis

Enable cross-resource dependency scanning (slower but thorough):

```
assess_migration_impact(
    source_region="us-east-1",
    target_region="ap-southeast-7",
    include_dependencies=true
)
```

## Tool Reference

### `analyze_service_parity`

Compare service and feature availability between two regions using five detection layers:
- Layer 0: AWS Knowledge MCP (cross-validation baseline)
- Layer 1: SSM Parameter Store (service-level)
- Layer 2: botocore endpoints (sub-service/API-level)
- Layer 3: Service-specific APIs + curated overrides (feature-level)
- Layer 4: Pricing API (SKU/instance-type level)

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `check_level` | string | no | `"feature"` | `"service"`, `"feature"`, or `"sku"` |
| `services_filter` | string[] | no | all | Restrict to specific services |

### `generate_parity_report`

Runs parity analysis and returns a formatted markdown report. Same parameters as `analyze_service_parity`.

### `assess_migration_impact`

Inventory resources in the source region and classify each as blocked, impacted, or safe.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `parity_data` | object | no | — | Output from `analyze_service_parity` (auto-runs if omitted) |
| `resource_filters` | object | no | — | Filter by `tags`, `services`, or `exclude_resource_types` |
| `include_dependencies` | boolean | no | `false` | Analyze cross-resource dependencies |

### `generate_impact_report`

Runs impact assessment and returns a formatted markdown report.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `resource_filters` | object | no | — | Filter by `tags`, `services`, or `exclude_resource_types` |
| `include_dependencies` | boolean | no | `false` | Analyze cross-resource dependencies |

### `generate_migration_report`

Consolidated migration readiness report combining all analyses.

| Parameter | Type | Required | Default | Description |
|-----------|------|----------|---------|-------------|
| `source_region` | string | yes | — | Region where workloads currently run |
| `target_region` | string | yes | — | Region to evaluate |
| `cost_data` | object | no | `null` | Reserved for future Cost Comparator |
| `parity_data` | object | no | — | Output from `analyze_service_parity` (auto-runs if omitted) |
| `impact_data` | object | no | — | Output from `assess_migration_impact` (auto-runs if omitted) |
| `audience` | string | no | `"both"` | `"executive"`, `"technical"`, or `"both"` |

## Troubleshooting

### AWS Credential Errors

**Problem:** Tool returns "AWS credential error"
**Solution:**
1. Verify credentials are configured: `aws sts get-caller-identity`
2. Check that the IAM role/user has the required read permissions
3. If using temporary credentials, ensure they haven't expired

### Slow Execution

**Problem:** Analysis takes a long time
**Cause:** Dependency analysis is enabled, or the account has many resources
**Solution:**
- Set `include_dependencies=false` (the default) for faster runs
- Use `services_filter` to scope to specific services
- Use `check_level="service"` instead of `"feature"` for a quicker but less detailed scan

### Empty or Missing Resources

**Problem:** Impact assessment finds fewer resources than expected
**Cause:** Resource Explorer may not be enabled, or AWS Config isn't recording
**Solution:**
- Enable Resource Explorer in the source region
- Verify AWS Config is recording resources
- The tool falls back to direct API calls if neither is available, but coverage may be limited

### MCP Server Won't Start

**Problem:** `python -m src` fails
**Solution:**
1. Verify Python 3.10+: `python --version`
2. Install dependencies: `pip install -e '.[dev]'`
3. Check for import errors in the output

## Best Practices

- Start with `generate_migration_report` for a full picture before diving into individual tools
- Use `check_level="feature"` (the default) for the best balance of depth and speed
- Run without `include_dependencies` first, then enable it for a thorough follow-up
- Filter by services when you know which workloads you're migrating
- Re-run periodically as AWS launches new services in target regions

## MCP Config Placeholders

**No placeholders needed** — the mcp.json configuration works as-is with `uvx`. It will automatically download and run the package from GitHub.

Users just need:
- `uv` installed ([install uv](https://docs.astral.sh/uv/getting-started/installation/))
- AWS credentials configured in their environment (via `~/.aws/credentials`, environment variables, or IAM role)

---

**Repository:** `github.com/final000/aws-region-migration-suite`
**MCP Server:** aws-region-migration
