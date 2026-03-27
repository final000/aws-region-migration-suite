# Parity Analysis Deep Dive

Detailed guide for understanding and using the five-layer parity detection strategy.

## Five Detection Layers

The Parity Analyzer uses concurrent detection layers, each targeting a different level of service availability:

| Layer | What It Detects | Data Source | Needs Credentials? |
|-------|----------------|-------------|-------------------|
| 0 | Service + feature availability (comprehensive) | AWS Knowledge MCP Server | No |
| 1 | Service exists in region | SSM Parameter Store | Yes |
| 2 | Sub-service API endpoint exists | botocore endpoints.json | No |
| 3 | Feature works within a service | Service-specific APIs + curated YAML | Partially |
| 4 | Instance type / SKU exists | EC2/RDS describe APIs | Yes |

Layers run concurrently via `asyncio.gather`. If any layer fails, the others continue.

## Check Levels

| Level | Layers Executed | Speed | Detail |
|-------|----------------|-------|--------|
| `"service"` | 0, 1 | Fast | Service-level gaps only |
| `"feature"` (default) | 0, 1, 2, 3 | Medium | Service + sub-service + feature gaps |
| `"sku"` | 0, 1, 2, 3, 4 | Slower | All gaps including instance types |

Use `"service"` for a quick sanity check. Use `"feature"` (default) for most assessments. Use `"sku"` when you need to know about specific instance types.

## Cross-Validation

When Layer 0 (Knowledge MCP) is available, Layers 1-3 serve as cross-validation:

- Gaps found by both Layer 0 and a live API layer get enhanced confidence: `"verified via aws_knowledge_catalog + live AWS API"`
- If Layer 0 and a live API disagree, the live API result takes precedence (it reflects real-time state)
- Discrepancies are logged in `cross_validation_discrepancies` in the output

## Confidence Indicators

| Confidence | Meaning |
|-----------|---------|
| `"aws_knowledge_catalog"` | Detected only by Layer 0 (Knowledge MCP) |
| `"verified via aws_knowledge_catalog + live AWS API"` | Confirmed by both Layer 0 and a live API |
| `"verified via live AWS API"` | Detected only by Layers 1-4 |
| `"curated data (last_verified: YYYY-MM-DD)"` | From feature_overrides.yaml |
| `"stale curated data"` | Curated entry older than 30 days |

## Curated Feature Overrides

Some features can't be detected via API (e.g., Lambda SnapStart, ECS Service Connect). These are maintained in `feature_overrides.yaml` with:
- `service` and `feature` names
- `available_regions` list
- `source_url` for documentation reference
- `last_verified` date (entries older than 30 days are flagged as stale)

## Gap Categories

### Service-Level Gaps
The entire service is unavailable in the target region. Any resource using this service is blocked.

Example: Amazon Neptune unavailable in ap-southeast-7 → all Neptune clusters are blocked.

### Sub-Service Gaps
The parent service exists but a specific API variant is missing.

Example: API Gateway exists in ap-southeast-7, but `apigatewayv2` (HTTP/WebSocket APIs) does not.

### Feature-Level Gaps
The service and sub-service exist, but a specific feature within them is unavailable.

Example: Lambda exists, but SnapStart is not available. Only Lambda functions with SnapStart enabled are affected.

### SKU-Level Gaps
The service exists but specific instance types or SKUs are missing.

Example: EC2 exists, but `t2.micro` is not available. Migrate to `t3.micro` instead.

## When Layer 0 Is Unavailable

If the AWS Knowledge MCP Server is unreachable:
- `knowledge_mcp_unavailable` will be `true` in the output
- Layers 1-3 still provide sufficient coverage
- You lose the broad catalog from Layer 0, but live API checks compensate
- This is not a fatal error — the analysis continues

## Using services_filter

Filter to specific services for focused analysis:

```
analyze_service_parity(
    source_region="us-east-1",
    target_region="ap-southeast-7",
    services_filter=["Amazon EC2", "AWS Lambda", "Amazon RDS"]
)
```

Every gap in the output will reference only the filtered services. When no filter is provided, all services are analyzed.
