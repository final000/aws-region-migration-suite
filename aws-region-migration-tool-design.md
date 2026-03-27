# AWS Region Migration Assessment Suite — Design Document

## Overview

A suite of AI-integrated tools to help AWS customers evaluate their region migration journey by answering three key questions:

1. **Cost Impact** — What's the cost difference when moving to a new region?
2. **Service Gaps** — What AWS services/features are missing in the target region?
3. **Resource Impact** — Which of my current resources will be affected by those gaps?

---

## Architecture

### Hybrid AI Approach

The tools use a hybrid architecture: deterministic engines handle data and math, AI handles language and recommendations.

```
┌──────────────────────────────────────────────────────────────┐
│                   AI Agent (Orchestrator)                      │
│  • Parses user intent (natural language)                      │
│  • Decides which tools to call and in what order              │
│  • Asks clarifying questions                                  │
│  • Synthesizes final report narrative                         │
└──────────────────────────┬───────────────────────────────────┘
                           │
            ┌──────────────┼──────────────┐
            ▼              ▼              ▼
┌────────────────┐ ┌──────────────┐ ┌─────────────────┐
│  Tool 1: Cost  │ │ Tool 2:      │ │ Tool 3: Impact  │
│  Comparator    │ │ Parity       │ │ Assessor        │
│ (Deterministic)│ │ Analyzer     │ │ (Deterministic) │
│                │ │(Deterministic)│ │                 │
└────────┬───────┘ └──────┬───────┘ └────────┬────────┘
         │                │                   │
         ▼                ▼                   ▼
┌──────────────────────────────────────────────────────────────┐
│                   AI Enrichment Layer                          │
│  • Plain-language explanations of findings                    │
│  • Remediation recommendations                                │
│  • Executive summaries                                        │
│  • Guardrail: AI output validated against source data         │
└──────────────────────────────────────────────────────────────┘
```

### Key Design Principles

1. **Never let AI do math** — cost calculations and comparisons are deterministic code
2. **Never let AI assert service availability** — always source from live AWS APIs
3. **Use AI for what it's good at** — natural language synthesis, recommendations, explaining trade-offs
4. **Always show source data alongside AI interpretation** — users can verify
5. **Validate AI outputs against tool data** — flag contradictions before presenting

### Execution Flow

- Tool 1 (Cost) and Tool 2 (Parity) run **in parallel** (independent)
- Tool 3 (Impact) runs **after** Tool 2 (depends on parity results)
- AI Enrichment runs **after** all three tools complete

---

## Tool 1: Region Cost Comparator

### Purpose

Compare AWS costs between source and target regions based on current usage.

### Data Sources

| API | Purpose |
|---|---|
| `ce:GetCostAndUsage` | Current spend grouped by service + region |
| `pricing:GetProducts` | Per-service pricing in both regions |
| `ce:GetCostForecast` | Projected spend baseline |

### Agent Tool Schema

```json
{
  "name": "compare_region_costs",
  "description": "Compare AWS costs between source and target regions based on current usage. Returns exact cost deltas by service.",
  "parameters": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": {
        "type": "string",
        "description": "AWS region code where workloads currently run (e.g., us-east-1)"
      },
      "target_region": {
        "type": "string",
        "description": "AWS region code to migrate to (e.g., ap-southeast-3)"
      },
      "time_period_days": {
        "type": "integer",
        "default": 30,
        "description": "Number of days of historical cost data to analyze"
      },
      "include_data_transfer": {
        "type": "boolean",
        "default": true,
        "description": "Include estimated data transfer costs during migration"
      },
      "filters": {
        "type": "object",
        "properties": {
          "services": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Limit to specific services"
          },
          "tags": {
            "type": "object",
            "description": "Filter resources by tag key-value pairs"
          }
        }
      }
    }
  }
}
```

### Output Format

| Service | Source Region Cost | Target Region Cost | Delta ($) | Delta (%) |
|---|---|---|---|---|
| EC2 | $5,000 | $5,400 | +$400 | +8.0% |
| RDS | $2,100 | $2,300 | +$200 | +9.5% |
| **Total** | **$12,000** | **$13,200** | **+$1,200** | **+10.0%** |

### Considerations

- Handle instance type pricing differences (some types may not exist in target)
- Account for data transfer costs during and after migration
- Factor in Reserved Instances / Savings Plans that are region-locked
- Include storage pricing differences (EBS, S3, etc.)

### Implementation

```python
class CostComparator:
    """Deterministic cost comparison — no AI involved."""

    def __init__(self):
        self.ce = boto3.client('ce')
        self.pricing = boto3.client('pricing', region_name='us-east-1')

    def compare(self, source_region, target_region, days=30, tag_filters=None):
        end = datetime.utcnow().strftime('%Y-%m-%d')
        start = (datetime.utcnow() - timedelta(days=days)).strftime('%Y-%m-%d')

        # 1. Get current costs in source region
        source_costs = self._get_costs_by_service(start, end, source_region, tag_filters)

        # 2. Get pricing ratios for target region
        ratios = self._get_pricing_ratios(source_region, target_region, source_costs.keys())

        # 3. Calculate projected costs using ratios
        results = []
        for service, cost in source_costs.items():
            ratio = ratios.get(service, 1.0)
            target_cost = round(cost * ratio, 2)
            results.append({
                "service": service,
                "source_cost": cost,
                "target_cost": target_cost,
                "delta": round(target_cost - cost, 2),
                "delta_pct": round(((target_cost - cost) / cost) * 100, 2) if cost > 0 else 0,
                "ratio_source": "pricing_api" if service in ratios else "estimated"
            })
        return results
```

---

## Tool 2: Region Service Parity Analyzer

### Purpose

Compare AWS service, sub-service, feature, and SKU availability between two regions.

### The Problem: Service Availability Is Not Binary

Service availability is a hierarchy with gaps at every level:

```
Service (e.g., API Gateway)
  └── Sub-service / API variant
       ├── apigateway (REST APIs — v1)        ✅ available
       └── apigatewayv2 (HTTP/WebSocket — v2)  ❌ missing
  └── Features within sub-service
       ├── Custom domains                      ✅
       └── Mutual TLS                          ❌
  └── SKU / resource types
       ├── Edge-optimized endpoints            ❌
       └── Regional endpoints                  ✅
```

### Four-Layer Detection Strategy

```
Layer   What it detects                  Data Source              Automated?
──────────────────────────────────────────────────────────────────────────────
1       Service exists                   SSM Parameter Store      ✅ fully
2       Sub-service API exists           botocore endpoints.json  ✅ fully
3       Feature works within service     Service-specific APIs    ✅ partially
4       SKU / instance type exists       Pricing API              ✅ fully
+       Features no API can detect       Curated YAML file        ❌ manual
```

#### Layer 1: SSM Parameter Store (Service-Level)

AWS publishes service availability as public SSM parameters:

```bash
aws ssm get-parameters-by-path \
  --path /aws/service/global-infrastructure/regions/ap-southeast-3/services \
  --query "Parameters[].Value" \
  --output text
```

- Free to query, no special IAM permissions needed
- Only tells you if a **service** exists, not sub-services or features

#### Layer 2: Botocore `endpoints.json` (Sub-Service Level)

Every AWS SDK ships an endpoint metadata file mapping services to regions. **AWS maintains this — you don't need to.**

```python
import botocore.loaders

def get_all_endpoints_by_region(region: str) -> set:
    loader = botocore.loaders.Loader()
    data = loader.load_data('endpoints')
    available = set()
    for partition in data['partitions']:
        if region not in partition.get('regions', {}):
            continue
        for svc_key, svc_data in partition['services'].items():
            if region in svc_data.get('endpoints', {}):
                available.add(svc_key)
    return available
```

This catches sub-services with distinct API endpoints:

| Endpoint Key | What It Represents |
|---|---|
| `apigateway` | REST APIs (v1) |
| `apigatewayv2` | HTTP & WebSocket APIs (v2) |
| `elasticache` | ElastiCache standard |
| `elasticache-serverless` | ElastiCache Serverless |
| `edge.lambda` | Lambda@Edge |

**Limitation:** Does NOT catch features that share the same endpoint as their parent (e.g., Fargate uses the same `ecs` endpoint, SnapStart uses the same `lambda` endpoint).

#### Layer 3: Service-Specific API Calls (Feature-Level)

For features behind the same endpoint, probe the API directly:

```python
FEATURE_CHECKS = [
    {
        "service": "RDS",
        "feature": "Aurora Serverless v2",
        "detection": "api_call",
        "check": {
            "client": "rds",
            "method": "describe_orderable_db_instance_options",
            "params": {"Engine": "aurora-mysql", "DBInstanceClass": "db.serverless"},
            "available_if": "len(response['OrderableDBInstanceOptions']) > 0"
        }
    },
    {
        "service": "ECS",
        "feature": "Fargate",
        "detection": "api_call",
        "check": {
            "client": "ecs",
            "method": "describe_capacity_providers",
            "params": {"capacityProviders": ["FARGATE"]},
            "available_if": "len(response['capacityProviders']) > 0"
        }
    },
    {
        "service": "API Gateway",
        "feature": "HTTP APIs (v2)",
        "detection": "api_call",
        "check": {
            "client": "apigatewayv2",
            "method": "get_apis",
            "params": {"MaxResults": "1"},
            "available_if": "True"  # if no EndpointConnectionError, it exists
        }
    }
]
```

#### Layer 4: Pricing API (SKU-Level)

```bash
aws pricing get-products \
  --service-code AmazonEC2 \
  --filters "Type=TERM_MATCH,Field=instanceType,Value=p4d.24xlarge" \
             "Type=TERM_MATCH,Field=regionCode,Value=ap-southeast-3" \
  --max-results 1
```

Empty result = instance type not available in that region.

#### Curated Feature List (Manual Maintenance)

For features that no API can detect (~20-30% of features):

```yaml
# feature_overrides.yaml — the ONLY thing you maintain manually

metadata:
  last_reviewed: 2026-03-25
  next_review: 2026-04-25

features:
  - service: Lambda
    feature: SnapStart
    available_regions: [us-east-1, us-east-2, us-west-2, eu-west-1, ap-northeast-1]
    source_url: https://docs.aws.amazon.com/lambda/latest/dg/snapstart.html
    last_verified: 2026-03-25

  - service: S3
    feature: Express One Zone
    available_regions: [us-east-1, us-west-2, ap-northeast-1]
    source_url: https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-express-one-zone.html
    last_verified: 2026-03-25
```

Run a weekly validation job to flag stale entries (>30 days since last verification).

### Detection Coverage Summary

```
Detection Method          Automated?   Covers                         Approx Coverage
──────────────────────────────────────────────────────────────────────────────────────
endpoints.json            ✅ fully     ~370 sub-service APIs          }
Pricing API               ✅ fully     instance types, SKUs           } ~70-80%
Service API calls         ✅ fully     ~20-30 checkable features      }
Curated YAML              ❌ monthly   everything else (~50-100)        +15-20%
──────────────────────────────────────────────────────────────────────────────────────
Total with curated list maintained monthly:                            ~95%+
```

### Agent Tool Schema

```json
{
  "name": "analyze_service_parity",
  "description": "Compare AWS service and feature availability between two regions. Returns exact gaps sourced from live AWS APIs.",
  "parameters": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": {"type": "string"},
      "target_region": {"type": "string"},
      "check_level": {
        "type": "string",
        "enum": ["service", "feature", "sku"],
        "default": "feature",
        "description": "Depth: service (fast), feature (detailed), sku (instance types)"
      },
      "services_filter": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Only check specific services. If empty, checks all."
      }
    }
  }
}
```

### Output Format

```
Service Gap Analysis: us-east-1 → ap-southeast-3

SERVICE-LEVEL GAPS (completely unavailable):
  ❌ Amazon Braket
  ❌ AWS Ground Station

SUB-SERVICE GAPS (service exists but variant missing):
  ⚠️  API Gateway — REST APIs (v1) ✅ | HTTP APIs (v2) ❌ | WebSocket ❌
  ⚠️  ElastiCache — Standard ✅ | Serverless ❌

FEATURE GAPS (service exists but specific features missing):
  ⚠️  Lambda — SnapStart unavailable
  ⚠️  ECS — Fargate Spot unavailable
  ⚠️  RDS — Aurora Serverless v2 (MySQL) unavailable

SKU GAPS (instance types / resource classes missing):
  ⚠️  EC2 — p4d.24xlarge, c7g.*, r7g.* unavailable
  ⚠️  SageMaker — ml.p4d.* unavailable

Detection confidence:
  🟢 Service/Sub-service/SKU: verified via live AWS APIs
  🟡 Features: mix of live API checks + curated data (last updated: YYYY-MM-DD)
```

### Known Sub-Service Gap Examples

| Service | What's available | What might be missing | Detection method |
|---|---|---|---|
| API Gateway | REST API (v1) | HTTP API (v2), WebSocket | endpoints.json |
| Lambda | Core functions | SnapStart, Lambda@Edge | endpoints.json + curated |
| ECS | EC2 launch type | Fargate, Fargate Spot | API call |
| SageMaker | Core service | Studio, Canvas, specific instances | Pricing API + curated |
| RDS | MySQL, PostgreSQL | Aurora Serverless v2, engine versions | API call |
| ElastiCache | Standard | Serverless | endpoints.json |
| S3 | Standard | Express One Zone, Multi-Region Access Points | Curated |

---

## Tool 3: Migration Impact Assessor

### Purpose

Inventory resources in the source region and cross-reference against service gaps to identify blocked, impacted, and safe resources.

### Data Sources

| API | Purpose |
|---|---|
| `config:ListDiscoveredResources` | Resource inventory |
| `resourcegroupstaggingapi:GetResources` | Tag-based resource discovery |
| `ec2:DescribeInstances`, `rds:DescribeDBInstances`, etc. | Resource details |
| Tool 2 output (parity data) | Service/feature gaps |

### Agent Tool Schema

```json
{
  "name": "assess_migration_impact",
  "description": "Inventory resources in source region and cross-reference against service gaps to identify blocked, impacted, and safe resources.",
  "parameters": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": {"type": "string"},
      "target_region": {"type": "string"},
      "resource_filters": {
        "type": "object",
        "properties": {
          "tags": {"type": "object"},
          "services": {"type": "array", "items": {"type": "string"}},
          "exclude_resource_types": {"type": "array", "items": {"type": "string"}}
        }
      },
      "include_dependencies": {
        "type": "boolean",
        "default": true,
        "description": "Analyze cross-resource dependencies"
      }
    }
  }
}
```

### Output Format

```
Impact Assessment: us-east-1 → ap-southeast-3

BLOCKED (cannot migrate as-is): 2 resources
  🔴 Lambda function "payment-processor" — uses SnapStart (unavailable)
     → Remediation: Remove SnapStart, accept cold start latency
  🔴 EC2 instance "ml-training-01" (p4d.24xlarge) — instance type unavailable
     → Remediation: Use p3.16xlarge or redesign for SageMaker

REQUIRES CHANGES: 4 resources
  🟡 SageMaker endpoint "recommender" — ml.p4d not available
     → Remediation: Switch to ml.g5 instance type
  🟡 RDS cluster "main-db" — Aurora Serverless v2 unavailable
     → Remediation: Use provisioned Aurora instead

NO IMPACT: 142 resources
  🟢 All S3 buckets, DynamoDB tables, standard EC2 instances...

Migration Readiness Score: 96/100
```

### Considerations

- Check IAM policies referencing region-specific ARNs
- Flag resources with cross-region dependencies (VPC peering, replication)
- Identify region-locked resources (AMIs, snapshots, EBS volumes) that need copying

---

## Tool 4: Consolidated Report Generator

### Agent Tool Schema

```json
{
  "name": "generate_migration_report",
  "description": "Combine outputs from all three tools into a consolidated migration readiness report.",
  "parameters": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": {"type": "string"},
      "target_region": {"type": "string"},
      "cost_data": {"type": "object", "description": "Output from compare_region_costs"},
      "parity_data": {"type": "object", "description": "Output from analyze_service_parity"},
      "impact_data": {"type": "object", "description": "Output from assess_migration_impact"},
      "audience": {
        "type": "string",
        "enum": ["executive", "technical", "both"],
        "default": "both"
      }
    }
  }
}
```

### Report Sections

1. **Executive Summary** — total cost delta, number of gaps, readiness score
2. **Cost Analysis** — service-by-service cost comparison table
3. **Service Gap Analysis** — four-layer gap findings with confidence levels
4. **Resource Impact** — blocked / impacted / safe resource breakdown
5. **Recommendations** — prioritized actions with estimated effort and savings
6. **Migration Readiness** — Ready / Ready with caveats / Not ready

---

## AI Integration: Pros, Cons, and Mitigations

### Pros

- Natural language interface — users don't need to know which tool to run
- Dynamic workflow — agent adapts based on intermediate results
- Contextual follow-ups — "what if I move to eu-west-1 instead?"
- Automatic synthesis of multi-tool outputs into coherent narrative

### Cons and Mitigations

| Risk | Mitigation |
|---|---|
| Non-deterministic outputs | All numbers come from deterministic engines, not AI |
| Hallucination of service availability | Always source from live APIs, never LLM knowledge |
| Latency (30-60s for full assessment) | Run Tool 1 + Tool 2 in parallel |
| LLM cost at scale | AI only used for enrichment, not data processing |
| Token overflow with large inventories | Paginate and summarize at tool layer, not AI layer |
| Stale data from LLM training | All data from live API calls, curated list has `last_verified` dates |
| Confidentiality of cost/resource data | Ensure LLM provider data handling meets compliance requirements |

### What AI Handles vs. What It Doesn't

| Layer | Uses AI? | Responsibility |
|---|---|---|
| Agent Orchestrator | Yes | Intent parsing, tool selection, follow-ups |
| Cost Engine | No | Exact cost math |
| Parity Engine | No | Exact service/feature comparison |
| Impact Engine | No | Exact resource-to-gap matching |
| AI Enrichment | Yes | Recommendations, summaries, narratives |
| Validation | No | Ensure AI didn't alter deterministic data |

---

## Data Maintenance Summary

| Data Source | Maintained By | Your Effort | Update Frequency |
|---|---|---|---|
| `endpoints.json` (botocore) | AWS | Zero — keep SDK updated | Every SDK release |
| SSM Parameter Store | AWS | Zero — live queries | Real-time |
| Pricing API | AWS | Zero — live queries | Real-time |
| Service-specific API checks | AWS | Low — add new checks as needed | As new features launch |
| `feature_overrides.yaml` | You | Medium — ~20-30 entries | Monthly review |

---

## Common Cost Optimization Patterns to Check

### Compute
- Underutilized EC2 instances (< 40% CPU)
- Instances running 24/7 that could be scheduled
- Opportunities for Reserved Instances or Savings Plans (region-locked — need repurchasing)
- Outdated instance types (previous generation)

### Storage
- Old EBS snapshots, unattached EBS volumes
- S3 buckets without lifecycle policies
- Infrequently accessed data in expensive storage classes

### Data Transfer
- High inter-region data transfer costs
- NAT Gateway costs reducible with VPC endpoints
- CloudFront opportunities for frequently accessed content

### Database
- Oversized or idle RDS instances
- RDS without Reserved Instance pricing

---

## Required IAM Permissions

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "ce:GetCostForecast",
        "ce:GetDimensionValues",
        "ce:GetAnomalies",
        "ce:GetAnomalyMonitors",
        "pricing:GetProducts",
        "ssm:GetParametersByPath",
        "config:ListDiscoveredResources",
        "config:SelectAggregateResourceCounts",
        "tag:GetResources",
        "ec2:DescribeInstances",
        "ec2:DescribeVolumes",
        "ec2:DescribeSnapshots",
        "rds:DescribeDBInstances",
        "rds:DescribeOrderableDBInstanceOptions",
        "lambda:ListFunctions",
        "ecs:ListClusters",
        "ecs:DescribeCapacityProviders",
        "s3:ListAllMyBuckets",
        "budgets:ViewBudget",
        "budgets:DescribeBudgets"
      ],
      "Resource": "*"
    }
  ]
}
```

---

## Next Steps

1. Implement the three deterministic engines (Cost, Parity, Impact)
2. Build the feature registry with automated + curated detection
3. Define the AI enrichment prompts with guardrails
4. Wire up the agent orchestrator with tool schemas
5. Build the consolidated report generator
6. Set up the weekly curated list validation job
7. Test against real multi-region AWS accounts
