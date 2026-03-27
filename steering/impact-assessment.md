# Impact Assessment Deep Dive

Detailed guide for understanding resource discovery, classification, and the migration readiness score.

## Resource Discovery Strategy

The Impact Assessor uses a 3-tier discovery strategy, falling back progressively:

| Tier | Method | Coverage | How It's Detected |
|------|--------|----------|-------------------|
| 1 | AWS Config | 300+ resource types | `config:DescribeConfigurationRecorderStatus` returns enabled |
| 2 | Resource Explorer | 200+ resource types | `resource-explorer-2:ListIndexes` finds an index |
| 3 | Direct API Fallback | 56 resource types | Neither Config nor Resource Explorer available |

The `discovery_method` field in the output tells you which tier was used. A `coverage_limitation_notice` is included only for `direct-api-fallback`.

If you see `direct-api-fallback`, consider enabling AWS Config or Resource Explorer for more comprehensive results.

## Resource Classification

Each discovered resource is classified against the parity gaps:

| Status | Meaning | Action Required |
|--------|---------|-----------------|
| `blocked` | Depends on a service, feature, or SKU unavailable in target region | Cannot migrate as-is. Needs remediation or must wait for service launch. |
| `impacted` | Can migrate but requires configuration changes | Plan configuration changes before migration. |
| `safe` | No parity gaps affect this resource | Ready to migrate. |
| `review_needed` | Resource type not in the deterministic mapping registry | Check candidate gaps manually. |

### Classification Logic

For each resource, the classifier checks in order:

1. **Service-level**: Is the entire service unavailable? → blocked
2. **Sub-service level**: Is the specific API variant missing? → blocked
3. **Feature-level**: Does the resource use a missing feature? → blocked or impacted
4. **SKU-level**: Is the instance type/SKU missing? → blocked (with alternative suggestion)
5. **No gaps matched** → safe

### Handling `review_needed` Resources

Resources with `review_needed` status have a `candidate_gaps` list suggesting which gaps might apply. These are resources whose type isn't in the deterministic mapping registry.

To resolve them:
- Review the `candidate_gaps` for each resource
- Check if any gap genuinely affects the resource based on its type and attributes
- If a gap clearly applies, treat the resource as blocked or impacted
- If no gaps apply, the resource is effectively safe

## Migration Readiness Score

Formula: `100 × (safe/total) − 30 × (blocked/total) − 10 × (impacted/total)`, clamped to [0, 100].

| Score | Assessment | Meaning |
|-------|-----------|---------|
| 80-100 | Ready | Few or no blockers |
| 50-79 | Ready With Caveats | Some blockers need remediation |
| 0-49 | Not Ready | Significant blockers |

The 30x penalty for blocked resources reflects that they're hard blockers requiring remediation before migration.

## Required IAM Permissions

Permissions depend on the discovery method:

### Config-based (Tier 1)
- `config:DescribeConfigurationRecorderStatus`
- `config:ListDiscoveredResources`
- `tag:GetResources`
- Service-specific describe APIs for enrichment

### Resource Explorer (Tier 2)
- `resource-explorer-2:ListIndexes`
- `resource-explorer-2:ListResources`
- Service-specific describe APIs for feature/SKU enrichment

### Direct API Fallback (Tier 3)
- 55+ service-specific list/describe permissions
- `tag:GetResources`

The Parity Analyzer permissions are also needed when `parity_data` is omitted (auto-invoked).

## Dependency Analysis

When `include_dependencies=true`, the assessor also checks:

- **VPC peering** connections referencing the source region
- **Replication configs** (RDS read replicas, S3 cross-region replication)
- **IAM policies** with region-specific ARNs referencing the source region
- **Region-locked resources** (AMIs, EBS snapshots, EBS volumes) that need copying

This is off by default because it can be slow on large accounts. Run without it first for a quick assessment.

## Filtering Resources

You can scope the assessment:

```
assess_migration_impact(
    source_region="us-east-1",
    target_region="ap-southeast-7",
    resource_filters={
        "services": ["EC2", "Lambda"],
        "tags": {"Environment": "production"},
        "exclude_resource_types": ["AWS::CloudWatch::Alarm"]
    }
)
```

## Large Inventories

For accounts with 500+ resources:
- Discovery is paginated automatically
- Results are summarized (counts by classification, grouped by service)
- The full resource list is available in the detailed output
- The MCP response may be truncated for very large inventories — use `generate_impact_report` for the complete formatted report
