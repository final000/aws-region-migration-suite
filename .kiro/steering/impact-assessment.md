---
inclusion: manual
---

# Impact Assessment Guidance

## Interpreting Results

The Impact Assessor classifies each resource as:

- **blocked** — depends on a service, feature, or SKU unavailable in the target region. Cannot migrate as-is.
- **impacted** — can migrate but requires configuration changes.
- **safe** — no parity gaps affect this resource.
- **review_needed** — resource type is not in the deterministic mapping registry. Check candidate gaps manually.

## Discovery Methods

The assessor uses a 3-tier discovery strategy:

1. **config-based** — AWS Config enabled. Broadest coverage (300+ resource types).
2. **resource-explorer** — Resource Explorer available. Good coverage (200+ types).
3. **direct-api-fallback** — Neither available. Covers 56 resource types across 10 categories. A coverage limitation notice is included.

If you see `direct-api-fallback`, consider enabling AWS Config or Resource Explorer for more comprehensive results.

## Handling Unmapped Resources

Resources with `review_needed` status have a `candidate_gaps` list suggesting which gaps might apply. Review these manually or use AI analysis to determine actual impact.

## Migration Readiness Score

Formula: `clamp(100 * (safe/total) - 30 * (blocked/total) - 10 * (impacted/total), 0, 100)`

- 80-100: ready
- 50-79: ready_with_caveats
- 0-49: not_ready

The score weights blocked resources heavily (30x penalty) since they represent hard blockers.

## Required IAM Permissions

Discovery method determines required permissions:

- **Config-based**: `config:DescribeConfigurationRecorderStatus`, `config:ListDiscoveredResources`, `tag:GetResources`, plus service-specific describe APIs
- **Resource Explorer**: `resource-explorer-2:ListIndexes`, `resource-explorer-2:Search`, plus service-specific describe APIs for enrichment
- **Direct API fallback**: 55+ service-specific list/describe permissions, `tag:GetResources`

The Parity Analyzer permissions are also needed when `parity_data` is omitted (auto-invoked).
