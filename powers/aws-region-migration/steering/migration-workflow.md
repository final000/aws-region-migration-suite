# Full Migration Assessment Workflow

Step-by-step guide for running a complete migration assessment using the AWS Region Migration tools.

## When to Use This Guide

Use this when you need a comprehensive migration readiness assessment covering service parity, resource impact, and a consolidated report.

## Workflow Steps

### Step 1: Quick Feasibility Check

Start with a parity analysis to understand the gap landscape:

```
analyze_service_parity(
    source_region="<source>",
    target_region="<target>",
    check_level="feature"
)
```

Review the summary counts. If there are hundreds of service-level gaps, the target region may be too new for your workloads.

### Step 2: Resource Impact Assessment

Run the impact assessor to see how your actual resources are affected:

```
assess_migration_impact(
    source_region="<source>",
    target_region="<target>"
)
```

This auto-runs parity analysis if you didn't pass `parity_data`. It discovers resources using a 3-tier strategy (Config → Resource Explorer → direct API fallback) and classifies each as blocked, impacted, safe, or review_needed.

### Step 3: Consolidated Report

Generate the full report for stakeholders:

```
generate_migration_report(
    source_region="<source>",
    target_region="<target>",
    audience="both"
)
```

Or use `audience="executive"` for a summary-focused report, or `audience="technical"` for per-resource detail.

### Shortcut: One-Shot Assessment

If you just want everything in one call:

```
generate_migration_report(
    source_region="<source>",
    target_region="<target>"
)
```

This auto-runs both parity analysis and impact assessment, then produces the consolidated report.

## Interpreting the Readiness Score

| Score | Assessment | Meaning |
|-------|-----------|---------|
| 80-100 | Ready | Few or no blockers. Migration is straightforward. |
| 50-79 | Ready With Caveats | Some blocked resources need remediation before migrating. |
| 0-49 | Not Ready | Significant blockers. Major rework or waiting for service launches needed. |

Formula: `100 × (safe/total) − 30 × (blocked/total) − 10 × (impacted/total)`, clamped to [0, 100].

Blocked resources carry a 30x penalty because they represent hard blockers.

## Decision Framework

After reviewing the report:

1. **All safe** → Proceed with migration planning
2. **Few blocked, clear remediations** → Remediate blocked resources, then migrate
3. **Many blocked, no workarounds** → Wait for service launches in target region, or choose a different target
4. **High review_needed count** → Manually review those resources before deciding

## Scoped Analysis

If you only care about specific services:

```
analyze_service_parity(
    source_region="us-east-1",
    target_region="eu-west-1",
    services_filter=["Amazon EC2", "AWS Lambda", "Amazon S3"]
)
```

## Deep Dependency Analysis

For thorough analysis including VPC peering, IAM ARN references, and region-locked resources:

```
assess_migration_impact(
    source_region="us-east-1",
    target_region="ap-southeast-7",
    include_dependencies=true
)
```

Note: This is slower. Run without dependencies first for a quick assessment, then enable for a thorough follow-up.
