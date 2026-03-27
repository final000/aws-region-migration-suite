# Design Document: AWS Region Migration Assessment Suite

## Overview

The AWS Region Migration Assessment Suite is a set of deterministic tools orchestrated by an AI agent to evaluate the feasibility and service readiness of migrating AWS workloads between regions. The suite follows a hybrid architecture: deterministic engines handle all data retrieval, calculations, and comparisons, while AI handles natural language synthesis, recommendations, and report narratives.

The v1 tools are:

1. **Parity Analyzer** — Compares service, sub-service, feature, and SKU availability between two regions using a five-layer detection strategy: the AWS Knowledge MCP Server as the primary comprehensive catalog, supplemented by SSM, botocore endpoints.json, service-specific API calls, and Pricing API for cross-validation and SKU-level detail.
2. **Impact Assessor** — Inventories resources in the source region via AWS Config and Tagging APIs, cross-references them against parity gaps, and classifies each resource as blocked, impacted, or safe.
3. **Report Generator** — Combines outputs from the Parity Analyzer and Impact Assessor into a consolidated migration readiness report with AI-enriched narratives, validated against source data.

**Planned for future release:**
4. **Cost Comparator** — Retrieves current spending from Cost Explorer, applies pricing ratios from the Pricing API, and produces per-service cost deltas between source and target regions. When available, the Report Generator will include a Cost Analysis section.

All tools are exposed via a Model Context Protocol (MCP) server for integration with Kiro, Claude Code, and other MCP-compatible agents. The suite is packageable as agent skills (Kiro Powers).

### Key Design Principles

- **Never let AI do math** — cost calculations and comparisons are deterministic code.
- **Never let AI assert service availability** — always source from live AWS APIs or curated data with `last_verified` dates.
- **Use AI for what it's good at** — natural language synthesis, recommendations, explaining trade-offs.
- **Always show source data alongside AI interpretation** — users can verify.
- **Validate AI outputs against tool data** — flag contradictions before presenting.

### Implementation Priority

Per user preference, the Parity Analyzer and Impact Assessor are prioritized for implementation. The Cost Comparator is deferred to a future release — the v1 product ships with Parity Analyzer, Impact Assessor, and Report Generator.

## Architecture

```mermaid
graph TD
    User[User / MCP Client] --> MCP[MCP Server<br/>stdio + HTTP/SSE]
    MCP --> Orch[Orchestrator<br/>Intent Parsing + Tool Selection]

    Orch --> PA[Parity Analyzer<br/>Deterministic]
    PA -->|parity gaps| IA[Impact Assessor<br/>Deterministic]

    PA --> AIE[AI Enrichment Layer<br/>Narratives + Recommendations]
    IA --> AIE

    AIE --> VAL[Validation Layer<br/>AI vs Source Data Check]
    VAL --> RG[Report Generator<br/>Consolidated Output]

    PA -->|Layer 0<br/>Primary| KMCP[AWS Knowledge MCP Server<br/>get_regional_availability]
    PA -->|Layer 1<br/>Cross-validation| SSM[SSM Parameter Store]
    PA -->|Layer 2<br/>Cross-validation| BOTO[botocore endpoints.json]
    PA -->|Layer 3<br/>Cross-validation| SAPI[Service-Specific APIs]
    PA -->|Layer 3+| YAML[feature_overrides.yaml]
    PA -->|Layer 4| PRICE[Pricing API]

    IA --> CONFIG[AWS Config API]
    IA --> TAG[Resource Groups Tagging API]
    IA --> DESC[Service Describe APIs]

    CC[Cost Comparator<br/>DEFERRED] -.->|future| Orch
    CC -.-> CE[Cost Explorer API]
    CC -.-> PRICE
```

### Execution Flow (v1)

1. **Parity phase**: Parity Analyzer executes first.
2. **Impact phase**: Impact Assessor executes after Parity Analyzer completes, consuming parity gap output.
3. **Enrichment phase**: AI Enrichment Layer runs after both deterministic tools complete.
4. **Validation phase**: AI-generated text is validated against source deterministic data; contradictions are discarded and logged.
5. **Report phase**: Report Generator assembles the consolidated output (Cost Analysis section omitted until Cost Comparator is available).

### IAM Permission Pre-Check

Before any tool executes, the Orchestrator performs a dry-run IAM permission check using `iam:SimulatePrincipalPolicy` or equivalent STS calls. If required permissions are missing, execution halts with a clear error listing the missing permissions and the tool that needs them.


## Components and Interfaces

### Component 1: Parity Analyzer (`analyze_service_parity`)

Compares AWS service availability between two regions using a five-layer detection strategy. Layer 0 (AWS Knowledge MCP Server) provides the primary comprehensive catalog of service and feature availability. Layers 1-3 serve as cross-validation against live AWS APIs. Layer 4 provides SKU-level detail not available from the Knowledge MCP Server.

#### MCP Tool Schema

```json
{
  "name": "analyze_service_parity",
  "description": "Compare AWS service and feature availability between two regions. Returns gaps sourced from the AWS Knowledge MCP Server, live AWS APIs, and curated data.",
  "inputSchema": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": {
        "type": "string",
        "description": "AWS region code where workloads currently run (e.g., us-east-1)"
      },
      "target_region": {
        "type": "string",
        "description": "AWS region code to evaluate (e.g., ap-southeast-3)"
      },
      "check_level": {
        "type": "string",
        "enum": ["service", "feature", "sku"],
        "default": "feature",
        "description": "Detection depth: 'service' = Layers 0-1, 'feature' = Layers 0-3, 'sku' = all 5 layers"
      },
      "services_filter": {
        "type": "array",
        "items": { "type": "string" },
        "description": "Restrict analysis to these services. Empty = all services."
      }
    }
  }
}
```

#### Five-Layer Detection Strategy

| Layer | What It Detects | Data Source | Automated | Role |
|-------|----------------|-------------|-----------|------|
| 0 | Service + feature availability (comprehensive) | AWS Knowledge MCP Server (`get_regional_availability`) | Fully | **Primary** — broad catalog of services and features |
| 1 | Service exists in region | SSM Parameter Store (`/aws/service/global-infrastructure/regions/{region}/services`) | Fully | Cross-validation of Layer 0 service data |
| 2 | Sub-service API endpoint exists | botocore `endpoints.json` (shipped with SDK) | Fully | Cross-validation of Layer 0 + sub-service endpoint gaps |
| 3 | Feature works within a service | Service-specific API calls from configurable registry + `feature_overrides.yaml` | Partially | Cross-validation of Layer 0 feature data + ESM probes |
| 4 | Instance type / SKU exists | EC2/RDS/ElastiCache describe APIs | Fully | SKU-level detail (not covered by Layer 0) |

#### Layer 0: AWS Knowledge MCP Server

The primary data source for service and feature availability. Queries the AWS Knowledge MCP Server's `get_regional_availability` tool for both source and target regions.

**Endpoint**: `https://knowledge-mcp.global.api.aws` (Streamable HTTP transport)

**Characteristics**:
- No AWS credentials required
- No AWS account required
- Free, subject to rate limits
- Always up-to-date (managed by AWS)
- Covers services, features, API operations, and CloudFormation resources
- Provides availability states: `Available`, `Planning`, `Not Expanding`, or a target quarter (e.g., `2026 Q1`)

**Query approach**:
1. Call `get_regional_availability` for each service in both source and target regions
2. Compare availability states: a gap exists when the source shows `Available` but the target shows anything other than `Available`
3. Gaps from Layer 0 are labeled with confidence `"aws_knowledge_catalog"`

**Fallback behavior**:
- If the Knowledge MCP Server is unreachable (network error, rate limit), the analyzer falls back to Layers 1-3 only and includes a notice in the output: `"knowledge_mcp_unavailable": true`
- Layer 0 failures do not block the analysis — the existing layers provide sufficient coverage

#### Cross-Validation Strategy (Layers 1-3 vs Layer 0)

When Layer 0 data is available, Layers 1-3 serve as cross-validation:

1. **Merge**: Gaps from all layers are merged into a unified set. A gap found by any layer is included.
2. **Confidence enrichment**: Gaps found by both Layer 0 and a live API layer get enhanced confidence: `"verified via aws_knowledge_catalog + live AWS API"`.
3. **Discrepancy detection**: If Layer 0 says a service/feature is available but a live API layer detects it as a gap (or vice versa), the discrepancy is logged in the output under `"cross_validation_discrepancies"`. The live API result takes precedence since it reflects real-time state.
4. **Coverage extension**: Layer 0 may report gaps for services/features that Layers 1-3 don't cover (e.g., services without SSM entries, features without API probes). These are included with `"aws_knowledge_catalog"` confidence.

#### Layer Execution by Check Level

| `check_level` | Layers Executed |
|---------------|----------------|
| `"service"` | Layers 0, 1 |
| `"feature"` (default) | Layers 0, 1, 2, 3 |
| `"sku"` | Layers 0, 1, 2, 3, 4 |

#### Feature Check Registry

A configurable list of service-specific API probes for Layer 3 detection. The registry supports two types of checks: standard method-based probes and custom check functions.

```python
FEATURE_CHECKS = [
    # Standard method-based probes
    {
        "service": "RDS",
        "feature": "Aurora Serverless v2",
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
        "check": {
            "client": "ecs",
            "method": "describe_capacity_providers",
            "params": {"capacityProviders": ["FARGATE"]},
            "available_if": "len(response['capacityProviders']) > 0"
        }
    },
    # SnapStart is curated in feature_overrides.yaml — no reliable API probe exists.
    # Lambda ESM source types (MSK, Self-Managed Kafka, DocumentDB) are
    # curated in feature_overrides.yaml — the API probe technique
    # (CreateEventSourceMapping with fake ARNs) is unreliable because
    # AccessDeniedException fires before the service validates source
    # type support, making results ambiguous.
]
```

**Curated overrides:** SnapStart, Lambda ESM source types (MSK, Self-Managed Kafka, DocumentDB), and other features that can't be reliably probed via API are maintained in `feature_overrides.yaml`. Each entry lists the regions where the feature is confirmed available, along with a `last_verified` date. Entries older than 30 days are flagged as stale.

#### Confidence Indicators

- **"aws_knowledge_catalog"** — for gaps detected only by Layer 0 (Knowledge MCP Server).
- **"verified via aws_knowledge_catalog + live AWS API"** — for gaps confirmed by both Layer 0 and a live API layer.
- **"verified via live AWS API"** — for gaps detected only by Layers 1, 2, 3 (API-detected), or 4.
- **"curated data (last_verified: YYYY-MM-DD)"** — for Layer 3 entries from `feature_overrides.yaml`.
- **"stale curated data"** — when `last_verified` is older than 30 days.

#### Output Structure

```python
ParityResult = {
    "source_region": str,
    "target_region": str,
    "check_level": str,
    "gaps": {
        "service_level": [ServiceGap],      # Layer 0 + Layer 1
        "sub_service_level": [SubServiceGap], # Layer 0 + Layer 2
        "feature_level": [FeatureGap],       # Layer 0 + Layer 3
        "sku_level": [SkuGap]                # Layer 4
    },
    "summary": {
        "total_gaps": int,
        "by_severity": {"service": int, "sub_service": int, "feature": int, "sku": int}
    },
    "stale_overrides": [StaleEntry],
    "knowledge_mcp_unavailable": bool,       # True when Layer 0 was unreachable
    "cross_validation_discrepancies": [CrossValidationDiscrepancy]  # Layer 0 vs live API mismatches
}
```

### Component 2: Impact Assessor (`assess_migration_impact`)

Inventories resources in the source region and cross-references against parity gaps.

#### MCP Tool Schema

```json
{
  "name": "assess_migration_impact",
  "description": "Inventory resources in source region and classify each as blocked, impacted, or safe based on parity gaps.",
  "inputSchema": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": { "type": "string" },
      "target_region": { "type": "string" },
      "parity_data": {
        "type": "object",
        "description": "Output from analyze_service_parity. If omitted, Parity Analyzer runs automatically."
      },
      "resource_filters": {
        "type": "object",
        "properties": {
          "tags": { "type": "object", "description": "Filter by tag key-value pairs" },
          "services": { "type": "array", "items": { "type": "string" } },
          "exclude_resource_types": { "type": "array", "items": { "type": "string" } }
        }
      },
      "include_dependencies": {
        "type": "boolean",
        "default": true,
        "description": "Analyze cross-resource dependencies (VPC peering, IAM ARNs, region-locked resources)"
      }
    }
  },
  "outputSchema": {
    "type": "object",
    "properties": {
      "discovery_method": {
        "type": "string",
        "enum": ["config-based", "resource-explorer", "direct-api-fallback"],
        "description": "Indicates whether resource discovery used AWS Config, AWS Resource Explorer, or fell back to direct service APIs"
      },
      "coverage_limitation_notice": {
        "type": "string",
        "description": "Present only when discovery_method is 'direct-api-fallback'. States that fallback covers 56 resource types across 10 service categories but may not cover all types AWS Config or Resource Explorer tracks."
      }
    }
  }
}
```

#### Resource Discovery Strategy

A 3-tier discovery strategy that progressively falls back to less comprehensive methods:

0. **Config availability check**: Call `config:DescribeConfigurationRecorderStatus` to determine whether AWS Config is enabled in the source region.

**Tier 1: AWS Config** (if enabled) — broadest coverage (300+ resource types):
1. **Primary**: AWS Config API (`config:ListDiscoveredResources`) for broad resource inventory.
2. **Secondary**: Resource Groups Tagging API (`tag:GetResources`) for tag-based filtering.
3. **Detail enrichment**: Service-specific describe APIs (`ec2:DescribeInstances`, `rds:DescribeDBInstances`, etc.) for attributes like instance type, engine version, configuration.
4. Set `discovery_method` to `"config-based"`.

**Tier 2: AWS Resource Explorer** (if Config not enabled, check if Resource Explorer is available) — 200+ resource types:
1. Call `resource-explorer-2:ListIndexes` to check if Resource Explorer has an index in the source region.
2. If available, use `resource-explorer-2:Search` API to discover resources.
3. Supports native tag-based search via query syntax (e.g., `tag.key:Environment tag.value:production`).
4. Covers 200+ resource types across 100+ AWS services.
5. Minimal setup required — auto-enables with appropriate permissions.
6. For feature-level and SKU-level gap matching, service-specific describe APIs are called for resources whose service has feature/SKU gaps (selective enrichment).
7. Set `discovery_method` to `"resource-explorer"`.
8. No coverage limitation notice needed (coverage is comparable to Config).

**Key advantages of Resource Explorer over direct API fallback:**
- Covers 200+ resource types vs 56 in our registry
- Single API call (`Search`) vs 56+ individual describe/list calls
- Native tag-based filtering built into query syntax
- Much smaller IAM permission footprint (3 permissions vs 55+)
- No per-resource-type pagination logic needed
- Auto-enables with appropriate permissions, no manual setup like Config

**Tier 3: Direct API Fallback** (if neither Config nor Resource Explorer available) — limited coverage (56 resource types):
1. **Primary**: Direct service-specific describe/list API calls for resource discovery across the following resource type registry (56 resource types):

   **Compute (9 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | EC2 Instances | `ec2:DescribeInstances` | |
   | EC2 Auto Scaling Groups | `autoscaling:DescribeAutoScalingGroups` | |
   | Lambda Functions | `lambda:ListFunctions` | |
   | Lambda Event Source Mappings | `lambda:ListEventSourceMappings` | ESM availability varies by region; check source type compatibility |
   | ECS Clusters | `ecs:ListClusters` | |
   | ECS Services | `ecs:ListServices` | Per cluster |
   | ECS Task Definitions | `ecs:ListTaskDefinitions` | |
   | EKS Clusters | `eks:ListClusters` | |
   | Elastic Beanstalk Environments | `elasticbeanstalk:DescribeEnvironments` | |

   **Storage (4 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | S3 Buckets | `s3:ListAllMyBuckets` | Filter by region via `s3:GetBucketLocation` |
   | EBS Volumes | `ec2:DescribeVolumes` | |
   | EBS Snapshots | `ec2:DescribeSnapshots` | `owner-id=self` |
   | EFS File Systems | `efs:DescribeFileSystems` | |

   **Database (8 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | RDS Instances | `rds:DescribeDBInstances` | |
   | RDS Clusters (Aurora) | `rds:DescribeDBClusters` | |
   | DynamoDB Tables | `dynamodb:ListTables` + `dynamodb:DescribeTable` | |
   | ElastiCache Clusters | `elasticache:DescribeCacheClusters` | |
   | ElastiCache Replication Groups | `elasticache:DescribeReplicationGroups` | |
   | Redshift Clusters | `redshift:DescribeClusters` | |
   | Neptune Clusters | `neptune:DescribeDBClusters` | |
   | DocumentDB Clusters | `docdb:DescribeDBClusters` | |

   **Networking (11 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | VPCs | `ec2:DescribeVpcs` | |
   | Subnets | `ec2:DescribeSubnets` | |
   | Security Groups | `ec2:DescribeSecurityGroups` | |
   | Elastic Load Balancers (ALB/NLB) | `elbv2:DescribeLoadBalancers` | |
   | Classic Load Balancers | `elb:DescribeLoadBalancers` | |
   | NAT Gateways | `ec2:DescribeNatGateways` | |
   | VPC Endpoints | `ec2:DescribeVpcEndpoints` | |
   | Elastic IPs | `ec2:DescribeAddresses` | |
   | Route Tables | `ec2:DescribeRouteTables` | |
   | VPC Peering Connections | `ec2:DescribeVpcPeeringConnections` | |
   | Transit Gateways | `ec2:DescribeTransitGateways` | |

   **Application Integration (4 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | SQS Queues | `sqs:ListQueues` | |
   | SNS Topics | `sns:ListTopics` | |
   | EventBridge Rules | `events:ListRules` | |
   | Step Functions State Machines | `stepfunctions:ListStateMachines` | |

   **Security & Identity (3 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | KMS Keys | `kms:ListKeys` + `kms:DescribeKey` | |
   | Secrets Manager Secrets | `secretsmanager:ListSecrets` | |
   | ACM Certificates | `acm:ListCertificates` | |

   **Monitoring & Management (2 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | CloudWatch Alarms | `cloudwatch:DescribeAlarms` | |
   | CloudWatch Log Groups | `logs:DescribeLogGroups` | |

   **Content Delivery & DNS (4 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | CloudFront Distributions | `cloudfront:ListDistributions` | Global; origin may be regional |
   | Route 53 Hosted Zones | `route53:ListHostedZones` | Global; records may reference regional resources |
   | API Gateway REST APIs | `apigateway:GetRestApis` | |
   | API Gateway v2 APIs (HTTP + WebSocket) | `apigatewayv2:GetApis` | Returns both HTTP and WebSocket APIs; distinguish via `protocolType` |

   **Machine Learning (2 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | SageMaker Endpoints | `sagemaker:ListEndpoints` | |
   | SageMaker Notebook Instances | `sagemaker:ListNotebookInstances` | |

   **Analytics (3 resource types)**

   | Resource Type | API Call | Notes |
   |---|---|---|
   | Kinesis Streams | `kinesis:ListStreams` | |
   | Glue Databases | `glue:GetDatabases` | |
   | Athena Work Groups | `athena:ListWorkGroups` | |

2. **Secondary**: Resource Groups Tagging API (`tag:GetResources`) for tag-based filtering.
3. **Detail enrichment**: Same service-specific describe APIs as above for attribute retrieval.
4. Set `discovery_method` to `"direct-api-fallback"`.

**Output metadata**:
- The `discovery_method` field in the output indicates which path was used: `"config-based"`, `"resource-explorer"`, or `"direct-api-fallback"`.
- For `"config-based"`: no coverage limitation notice.
- For `"resource-explorer"`: no coverage limitation notice (coverage is comparable to Config).
- For `"direct-api-fallback"`: a `coverage_limitation_notice` is included stating: "Resource discovery used the direct-api-fallback method, which covers 56 resource types across 10 service categories. This may not cover all resource types that AWS Config or Resource Explorer tracks. Enable AWS Config or Resource Explorer for comprehensive resource discovery."

#### Discovery Method Data Comparison

Each discovery tier returns different data, which affects how well resources can be mapped to each gap level:

| Data Field | AWS Config | Resource Explorer | Direct API Fallback |
|-----------|-----------|-------------------|---------------------|
| Resource type format | CloudFormation (`AWS::EC2::Instance`) | Service-style (`ec2:instance`) | Service-specific (varies) |
| Service name | Derived from resource type prefix | `Service` field (e.g., `ec2`, `lambda`) | Known per API call |
| Resource ARN | ✅ Yes | ✅ Yes | ✅ Yes (most APIs) |
| Tags | ✅ Yes | ✅ Yes (via Properties) | Via Tagging API |
| Resource configuration (JSON) | ✅ Full config via `configuration` field | ❌ Not available | ✅ Full config from describe APIs |
| Instance type / SKU | ✅ In configuration JSON | ❌ Not available | ✅ In describe response |
| Feature-specific attributes (SnapStart, Fargate, etc.) | ✅ In configuration JSON | ❌ Not available | ✅ In describe response |
| Relationships to other resources | ✅ Via `relationships` field | ❌ Not available | Partial (per-API) |
| Supplementary configuration | ✅ Via `supplementaryConfiguration` | ❌ Not available | ❌ Not available |

**Key finding: Resource Explorer does NOT return resource configuration details.** It provides resource type, ARN, region, and tags — but not the actual resource configuration (instance type, engine version, SnapStart settings, Fargate launch type, etc.). This means:

- Service-level gap matching: ✅ Works — Resource Explorer returns `Service` and `ResourceType` which can be mapped to service names
- Sub-service gap matching: ✅ Works — Resource Explorer's `ResourceType` (e.g., `apigatewayv2:api`) maps to botocore endpoint keys
- Feature-level gap matching: ❌ Requires enrichment — Resource Explorer cannot tell you if a Lambda function uses SnapStart or if an ECS service uses Fargate. Service-specific describe APIs are still needed.
- SKU-level gap matching: ❌ Requires enrichment — Resource Explorer doesn't return instance types or SKUs.

**Enrichment strategy for Resource Explorer (Tier 2):**

When using Resource Explorer for discovery, the Impact Assessor must still call service-specific describe APIs to get resource configuration for feature-level and SKU-level matching. The workflow is:

1. Use Resource Explorer `Search` API to discover all resources (fast, broad coverage)
2. For each discovered resource, check if it needs feature/SKU-level inspection:
   - If the resource's service has NO feature-level or SKU-level gaps → skip enrichment (SAFE at service level)
   - If the resource's service HAS feature-level or SKU-level gaps → call the service-specific describe API to get configuration details
3. This is an optimization: only enrich resources whose service is affected by feature/SKU gaps, not all resources

This means Resource Explorer is still valuable as Tier 2 because:
- It discovers resources much faster than 56+ individual API calls
- Service-level and sub-service-level matching works without enrichment
- Enrichment is only needed for the subset of resources whose services have feature/SKU gaps
- The enrichment calls are the same describe APIs used in Tier 3, but targeted rather than exhaustive

**Resource type format normalization:**

The three tiers use different resource type formats that must be normalized for consistent gap matching:

```python
# Resource Explorer format → CloudFormation format mapping
RESOURCE_EXPLORER_TO_CFN = {
    "ec2:instance": "AWS::EC2::Instance",
    "ec2:volume": "AWS::EC2::Volume",
    "ec2:security-group": "AWS::EC2::SecurityGroup",
    "ec2:vpc": "AWS::EC2::VPC",
    "ec2:subnet": "AWS::EC2::Subnet",
    "lambda:function": "AWS::Lambda::Function",
    "rds:db": "AWS::RDS::DBInstance",
    "rds:cluster": "AWS::RDS::DBCluster",
    "s3:bucket": "AWS::S3::Bucket",
    "ecs:cluster": "AWS::ECS::Cluster",
    "ecs:service": "AWS::ECS::Service",
    "eks:cluster": "AWS::EKS::Cluster",
    "dynamodb:table": "AWS::DynamoDB::Table",
    "elasticache:cluster": "AWS::ElastiCache::CacheCluster",
    "sqs:queue": "AWS::SQS::Queue",
    "sns:topic": "AWS::SNS::Topic",
    "kms:key": "AWS::KMS::Key",
    "apigateway:restapi": "AWS::ApiGateway::RestApi",
    "apigatewayv2:api": "AWS::ApiGatewayV2::Api",
    "sagemaker:endpoint": "AWS::SageMaker::Endpoint",
    # ... extensible — can be auto-generated from Resource Explorer's ListSupportedResourceTypes
}
```

Alternatively, since both formats follow predictable patterns, a programmatic converter can handle most cases:
- Resource Explorer: `{service}:{resource-type}` (lowercase, hyphenated)
- CloudFormation: `AWS::{Service}::{ResourceType}` (PascalCase)

A hybrid approach is recommended: programmatic conversion for common patterns + lookup table for exceptions.

#### Classification Logic

```
For each resource:
  1. Identify the resource's service, features used, and SKU/instance type
  2. Check against parity gaps:
     - If service is a service-level gap (exact match only) → BLOCKED
       NOTE: Layer 0 returns granular product names like "Lambda Code Scanning"
       or "Amazon DynamoDB Accelerator" as service-level gaps.  These are
       features within a service, not the core service itself.  Only exact
       matches against known service names (e.g. "Lambda", "Amazon Neptune")
       trigger service-level blocking.  Granular product names that don't
       exactly match pass through to feature/SKU checks.
     - If resource uses a missing feature → BLOCKED
     - If resource uses a missing SKU → BLOCKED (with alternative SKU suggestion)
     - If resource uses a partially available feature → IMPACTED
     - If no gaps affect the resource → SAFE
  3. For BLOCKED and IMPACTED: attach reason + remediation suggestion
  7. If resource was unmapped and AI suggests a match → classification per AI suggestion with "ai_suggested" confidence
  8. If resource was unmapped and AI returns "uncertain" → REVIEW_NEEDED
```

#### Resource-to-Gap Mapping Strategy

The Impact Assessor must map each discovered resource to the relevant parity gaps. This requires three mapping registries, one per gap level:

##### Level 1: Resource Type → Service Name Mapping

Maps CloudFormation resource type prefixes to the service names used in service-level gaps.

```python
# Maps CFN resource type prefix → service names used in parity gaps
RESOURCE_TYPE_TO_SERVICE = {
    "AWS::EC2": ["EC2"],
    "AWS::Lambda": ["Lambda"],
    "AWS::RDS": ["Amazon RDS", "RDS"],
    "AWS::DynamoDB": ["DynamoDB", "Amazon DynamoDB"],
    "AWS::ECS": ["ECS", "Amazon ECS"],
    "AWS::EKS": ["EKS", "Amazon EKS"],
    "AWS::S3": ["S3", "Amazon S3"],
    "AWS::ElastiCache": ["ElastiCache", "Amazon ElastiCache"],
    "AWS::Neptune": ["Amazon Neptune", "Neptune"],
    "AWS::DocDB": ["Amazon DocumentDB", "DocumentDB"],
    "AWS::Redshift": ["Amazon Redshift", "Redshift"],
    "AWS::SQS": ["SQS", "Amazon SQS"],
    "AWS::SNS": ["SNS", "Amazon SNS"],
    "AWS::StepFunctions": ["Step Functions", "AWS Step Functions"],
    "AWS::KMS": ["KMS", "AWS KMS"],
    "AWS::SecretsManager": ["Secrets Manager", "AWS Secrets Manager"],
    "AWS::SageMaker": ["SageMaker", "Amazon SageMaker"],
    "AWS::Kinesis": ["Kinesis", "Amazon Kinesis"],
    "AWS::Glue": ["Glue", "AWS Glue"],
    "AWS::Athena": ["Athena", "Amazon Athena"],
    "AWS::ElasticLoadBalancingV2": ["ELB", "Elastic Load Balancing"],
    "AWS::ApiGateway": ["API Gateway", "Amazon API Gateway"],
    "AWS::ApiGatewayV2": ["API Gateway", "Amazon API Gateway"],
    "AWS::CloudWatch": ["CloudWatch", "Amazon CloudWatch"],
    "AWS::Logs": ["CloudWatch Logs", "Amazon CloudWatch Logs"],
    "AWS::Events": ["EventBridge", "Amazon EventBridge"],
    "AWS::CloudFront": ["CloudFront", "Amazon CloudFront"],
    "AWS::Route53": ["Route 53", "Amazon Route 53"],
    "AWS::ACM": ["ACM", "AWS Certificate Manager"],
    "AWS::EFS": ["EFS", "Amazon EFS"],
    "AWS::Backup": ["AWS Backup"],
    "AWS::Connect": ["Amazon Connect"],
    "AWS::Rekognition": ["Amazon Rekognition"],
    "AWS::Comprehend": ["Amazon Comprehend"],
    "AWS::Translate": ["Amazon Translate"],
    "AWS::Lex": ["Amazon Lex"],
    "AWS::Kendra": ["Amazon Kendra"],
    "AWS::IoT": ["AWS IoT Core", "AWS IoT"],
    # ... extensible
}
```

**Matching logic**: For a resource with type `AWS::Neptune::DBCluster`, extract the prefix `AWS::Neptune`, look up the service names `["Amazon Neptune", "Neptune"]`, and check if any of those names appear in the service-level gaps (case-insensitive). If yes → BLOCKED.

**Challenge**: Layer 0 (Knowledge MCP) uses product names like "Amazon Neptune clusters Auto Scaling" which don't match the simple service name "Amazon Neptune". The mapping needs to handle both exact matches and prefix matches (e.g., any gap starting with "Amazon Neptune" affects Neptune resources).

##### Level 2: Resource Type → Botocore Endpoint Mapping

Maps CloudFormation resource type prefixes to botocore endpoint keys used in sub-service gaps.

```python
# Maps CFN resource type prefix → botocore endpoint key(s)
RESOURCE_TYPE_TO_ENDPOINT = {
    "AWS::EC2": ["ec2"],
    "AWS::Lambda": ["lambda"],
    "AWS::RDS": ["rds", "rds-data"],
    "AWS::DynamoDB": ["dynamodb"],
    "AWS::ECS": ["ecs"],
    "AWS::EKS": ["eks"],
    "AWS::S3": ["s3", "s3-control", "s3-outposts"],
    "AWS::ElastiCache": ["elasticache"],
    "AWS::Neptune": ["neptune"],
    "AWS::DocDB": ["docdb"],
    "AWS::Redshift": ["redshift", "redshift-data", "redshift-serverless"],
    "AWS::SQS": ["sqs"],
    "AWS::SNS": ["sns"],
    "AWS::StepFunctions": ["stepfunctions"],
    "AWS::ApiGateway": ["apigateway"],
    "AWS::ApiGatewayV2": ["apigatewayv2"],
    "AWS::CloudWatch": ["monitoring"],
    "AWS::Logs": ["logs"],
    "AWS::Events": ["events"],
    "AWS::Kinesis": ["kinesis", "kinesisvideo"],
    "AWS::Glue": ["glue"],
    "AWS::SageMaker": ["sagemaker", "sagemaker-runtime"],
    "AWS::Connect": ["connect"],
    "AWS::Rekognition": ["rekognition"],
    "AWS::IoT": ["iot", "iotevents", "iotsitewise"],
    # ... extensible
}
```

**Matching logic**: For a resource with type `AWS::Neptune::DBCluster`, look up endpoint keys `["neptune"]`, and check if any of those keys appear in the sub-service gaps. If yes → BLOCKED.

##### Level 3: Feature Detection Rules (Attribute Inspection)

Maps resource attributes to feature-level gaps. This is the most complex level because it requires inspecting resource configuration to determine which features are in use.

```python
# Each rule inspects resource attributes to detect feature usage
FEATURE_DETECTION_RULES = [
    {
        "resource_type": "AWS::Lambda::Function",
        "attribute_path": "Configuration.SnapStart.ApplyOn",
        "attribute_value": "PublishedVersions",
        "maps_to_feature": ("Lambda", "SnapStart"),
        "description": "Lambda function with SnapStart enabled"
    },
    # --- Lambda ESM Source Type Detection ---
    # ESM source types are detected from multiple response fields, not just EventSourceArn.
    # Self-managed sources don't have EventSourceArn at all.
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "EventSourceArn",
        "attribute_pattern": ".*:dynamodb:.*:.*:table/",
        "maps_to_feature": ("Lambda", "ESM — DynamoDB Streams"),
        "description": "Lambda ESM with DynamoDB Streams source"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "EventSourceArn",
        "attribute_pattern": ".*:kinesis:.*:.*:stream/",
        "maps_to_feature": ("Lambda", "ESM — Kinesis"),
        "description": "Lambda ESM with Kinesis source"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "EventSourceArn",
        "attribute_pattern": ".*:sqs:.*:.*:",
        "maps_to_feature": ("Lambda", "ESM — SQS"),
        "description": "Lambda ESM with SQS source"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "EventSourceArn",
        "attribute_pattern": ".*:kafka:.*:.*:cluster/",
        "maps_to_feature": ("Lambda", "ESM — Amazon MSK"),
        "description": "Lambda ESM with Amazon MSK source"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "SelfManagedEventSource",
        "attribute_value": "__exists__",
        "maps_to_feature": ("Lambda", "ESM — Self-Managed Kafka"),
        "description": "Lambda ESM with self-managed Apache Kafka (no EventSourceArn; uses SelfManagedEventSource field)"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "EventSourceArn",
        "attribute_pattern": ".*:mq:.*:.*:broker:",
        "maps_to_feature": ("Lambda", "ESM — Amazon MQ"),
        "description": "Lambda ESM with Amazon MQ (ActiveMQ or RabbitMQ) source"
    },
    {
        "resource_type": "AWS::Lambda::EventSourceMapping",
        "attribute_path": "DocumentDBEventSourceConfig",
        "attribute_value": "__exists__",
        "maps_to_feature": ("Lambda", "ESM — DocumentDB"),
        "description": "Lambda ESM with DocumentDB change streams source (detected via DocumentDBEventSourceConfig field)"
    },
    {
        "resource_type": "AWS::ECS::Service",
        "attribute_path": "LaunchType",
        "attribute_value": "FARGATE",
        "maps_to_feature": ("ECS", "Fargate"),
        "description": "ECS service using Fargate launch type"
    },
    {
        "resource_type": "AWS::ECS::Service",
        "attribute_path": "ServiceConnectConfiguration.Enabled",
        "attribute_value": True,
        "maps_to_feature": ("ECS", "Service Connect"),
        "description": "ECS service with Service Connect enabled"
    },
    {
        "resource_type": "AWS::RDS::DBCluster",
        "attribute_path": "ServerlessV2ScalingConfiguration",
        "attribute_value": "__exists__",  # any non-null value
        "maps_to_feature": ("RDS", "Aurora Serverless v2"),
        "description": "RDS cluster with Aurora Serverless v2 scaling"
    },
    {
        "resource_type": "AWS::ApiGatewayV2::Api",
        "attribute_path": "ProtocolType",
        "attribute_value": "WEBSOCKET",
        "maps_to_feature": ("API Gateway", "WebSockets API"),
        "description": "API Gateway v2 WebSocket API"
    },
    {
        "resource_type": "AWS::ApiGatewayV2::Api",
        "attribute_path": "ProtocolType",
        "attribute_value": "HTTP",
        "maps_to_feature": ("API Gateway", "HTTP API"),
        "description": "API Gateway v2 HTTP API"
    },
    {
        "resource_type": "AWS::EC2::Instance",
        "attribute_path": "InstanceType",
        "attribute_value": "__sku_check__",  # special: check against SKU gaps
        "maps_to_feature": None,  # handled by SKU matching
        "description": "EC2 instance type checked against SKU-level gaps"
    },
    {
        "resource_type": "AWS::RDS::DBInstance",
        "attribute_path": "DBInstanceClass",
        "attribute_value": "__sku_check__",
        "maps_to_feature": None,
        "description": "RDS instance class checked against SKU-level gaps"
    },
    # ... extensible
]
```

**Matching logic**: For each resource, iterate through rules matching its resource type. For each matching rule:
1. Navigate the `attribute_path` in the resource's attributes
2. Compare against `attribute_value` (exact match), `attribute_pattern` (regex), or `__exists__` (non-null check)
3. If matched, look up the `maps_to_feature` tuple in the feature-level gaps
4. For `__sku_check__`, extract the attribute value (e.g., instance type) and check against SKU-level gaps

##### Lambda ESM Source Type Detection

Lambda Event Source Mappings (ESMs) require special handling because:
1. There are 7 distinct source types, each with different regional availability
2. The source type is NOT a single field — it must be inferred from multiple response fields
3. Self-managed sources (Kafka) don't have an `EventSourceArn` at all
4. Some source types (DynamoDB, Kinesis, SQS) are available everywhere Lambda is, so they rarely cause migration issues
5. Other source types (MSK, Self-Managed Kafka, MQ, DocumentDB) have limited regional availability

**ESM Source Type Detection Matrix:**

| Source Type | Detection Field | Detection Logic | Regional Risk |
|---|---|---|---|
| DynamoDB Streams | `EventSourceArn` | Contains `:dynamodb:` and `:table/` | Low — available wherever DynamoDB is |
| Kinesis | `EventSourceArn` | Contains `:kinesis:` and `:stream/` | Low — available wherever Kinesis is |
| SQS | `EventSourceArn` | Contains `:sqs:` | Low — available wherever SQS is |
| Amazon MSK | `EventSourceArn` | Contains `:kafka:` and `:cluster/` | Medium — MSK not in all regions |
| Self-Managed Kafka | `SelfManagedEventSource` | Field exists (non-null) | Medium — ESM Kafka support varies |
| Amazon MQ | `EventSourceArn` | Contains `:mq:` and `:broker:` | Medium — MQ not in all regions |
| DocumentDB | `DocumentDBEventSourceConfig` | Field exists (non-null) | High — DocumentDB limited regions |

**Optimization: Skip low-risk source types (assumption — validate during testing)**

For DynamoDB Streams, Kinesis, and SQS ESMs, the source type availability is tied to the parent service (DynamoDB, Kinesis, SQS). If the parent service is available in the target region (checked at service-level), the ESM will work. These can be skipped for feature-level gap checking unless the parent service itself is a gap.

> **Note:** This assumption is based on the reasoning that DynamoDB Streams, Kinesis, and SQS are foundational services that launched alongside Lambda's ESM feature, not from explicit AWS documentation. If testing reveals cases where the parent service is available but the ESM integration is not, remove this optimization and check all 7 source types equally.

Only MSK, Self-Managed Kafka, MQ, and DocumentDB ESMs need explicit feature-level gap checking because their availability is independent of the Lambda service being present.

**ESM detection from ListEventSourceMappings response:**

```python
def classify_esm_source_type(esm: dict) -> str:
    """Determine the ESM source type from the ListEventSourceMappings response."""
    # Self-managed Kafka: no EventSourceArn, uses SelfManagedEventSource
    if esm.get("SelfManagedEventSource"):
        return "self_managed_kafka"
    
    # DocumentDB: has DocumentDBEventSourceConfig
    if esm.get("DocumentDBEventSourceConfig"):
        return "documentdb"
    
    # Amazon MQ: has Queues field
    if esm.get("Queues"):
        return "amazon_mq"
    
    # Remaining types detected via EventSourceArn pattern
    arn = esm.get("EventSourceArn", "")
    if ":dynamodb:" in arn:
        return "dynamodb_streams"
    elif ":kinesis:" in arn:
        return "kinesis"
    elif ":sqs:" in arn:
        return "sqs"
    elif ":kafka:" in arn:
        return "amazon_msk"
    
    return "unknown"
```

**Mapping ESM source types to parity gaps:**

The ESM source type maps to parity gaps at two levels:
1. The ESM's source service must be available in the target region (service-level check)
2. The specific ESM integration feature must be available (feature-level check)

For example, a DocumentDB ESM requires:
- DocumentDB service available in target region (service-level gap check)
- Lambda ESM DocumentDB integration available (feature-level gap check — this is the ESM-specific part)

##### Mapping Execution Flow

```
For each discovered resource:
  1. Extract CFN resource type prefix (e.g., "AWS::Lambda" from "AWS::Lambda::Function")
  
  2. SERVICE-LEVEL CHECK:
     - Look up service names via RESOURCE_TYPE_TO_SERVICE
     - For each service name, check against service_level gaps (case-insensitive)
     - Also check prefix matches for Layer 0 gaps (e.g., "Amazon Neptune" prefix matches "Amazon Neptune clusters Auto Scaling")
     - If any match → BLOCKED (entire service unavailable)
  
  3. SUB-SERVICE CHECK (only if not already blocked):
     - Look up endpoint keys via RESOURCE_TYPE_TO_ENDPOINT
     - Check against sub_service_level gaps
     - If any match → BLOCKED (sub-service API unavailable)
  
  4. FEATURE CHECK (only if not already blocked):
     - Iterate FEATURE_DETECTION_RULES for this resource type
     - Inspect resource attributes per each rule
     - If a feature is detected AND that feature is in feature_level gaps → BLOCKED or IMPACTED
     - BLOCKED if the feature is essential (no workaround)
     - IMPACTED if there's a configuration alternative
  
  5. SKU CHECK (only if not already blocked):
     - For resources with instance types/SKUs, check against sku_level gaps
     - If instance type is in SKU gaps → BLOCKED (with alternative SKU suggestion if available)
  
  6. If no gaps matched at any level → SAFE
```

##### Handling Layer 0 Naming Granularity

Layer 0 gaps use product names that may be more granular than the service-level mapping (e.g., "Amazon Neptune clusters Auto Scaling" vs "Amazon Neptune"). The matching strategy uses prefix matching:

- A resource of type `AWS::Neptune::DBCluster` maps to service name "Amazon Neptune"
- Any service-level gap whose name starts with "Amazon Neptune" (case-insensitive) is considered a match
- This catches both "Amazon Neptune" (whole service gap) and "Amazon Neptune clusters Auto Scaling" (feature-level gap reported at service level due to KNOWN-ISSUE-001)

This is a pragmatic approach until KNOWN-ISSUE-001 is resolved. Once Layer 0 properly classifies granular products as feature-level gaps, the prefix matching can be tightened.

##### AI-Assisted Mapping Fallback

When the deterministic mapping registries cannot match a resource to any gap, the resource is flagged as "unmapped" rather than immediately classified as SAFE. These unmapped resources are then passed to the AI layer for fuzzy matching.

**When it triggers:**
- A resource's CloudFormation type prefix is not found in `RESOURCE_TYPE_TO_SERVICE`
- Or the resource's service name doesn't match any service-level or sub-service gap
- Or the resource has attributes that don't match any `FEATURE_DETECTION_RULES`
- AND there are parity gaps that could potentially affect this resource type

**How it works:**

Since this tool runs as an MCP server consumed by AI agents (Kiro, Claude Code), the AI capability is already present in the calling agent. The Impact Assessor doesn't need its own LLM — it returns the unmapped resources in a structured format that the calling agent can reason about.

There are two approaches:

**Approach A: Agent-side reasoning (recommended for MCP)**

The `assess_migration_impact` tool returns unmapped resources in a dedicated section of the output:

```python
{
    "unmapped_resources": [
        {
            "resource_id": "arn:aws:fsx:ap-southeast-1:123456789:file-system/fs-abc123",
            "resource_type": "AWS::FSx::FileSystem",
            "attributes": {"FileSystemType": "OPENZFS", "StorageType": "SSD"},
            "candidate_gaps": [
                "FSx Open ZFS",
                "FSx Windows and Lustre",
                "FSx Intelligent-Tiering storage class"
            ]
        }
    ],
    "unmapped_resource_count": 1,
    "ai_mapping_hint": "The following resources could not be deterministically mapped to parity gaps. Review the candidate_gaps list for each resource to determine if any gap affects this resource."
}
```

The calling AI agent (Kiro/Claude Code) sees this in the tool response and can reason: "This FSx file system uses OpenZFS, and 'FSx Open ZFS' is in the candidate gaps — this resource is BLOCKED."

The agent then presents this to the user with an `"ai_suggested"` confidence label.

**Approach B: Built-in LLM call (for standalone/CLI usage)**

For cases where the tool runs without an AI agent (e.g., CLI, CI/CD pipeline), the Impact Assessor can optionally call an LLM directly via the AI Enrichment Layer:

```python
UNMAPPED_RESOURCE_PROMPT = """
You are an AWS migration expert. Given a resource and a list of service/feature gaps,
determine if any gap affects this resource.

Resource:
- Type: {resource_type}
- ID: {resource_id}
- Attributes: {attributes_json}

Parity gaps in the target region:
{gaps_list}

For each gap that affects this resource, respond with:
- gap_name: the exact gap name from the list
- impact: "blocked" or "impacted"
- reason: why this gap affects the resource
- remediation: suggested workaround

If no gaps affect this resource, respond with: "no_impact"

IMPORTANT:
- Only match gaps that genuinely affect this specific resource based on its type and attributes
- Do NOT guess — if you're unsure, respond with "uncertain" and explain why
- Do NOT assert service availability — only match against the provided gap list
"""
```

**Candidate gap selection:**

Not all gaps are relevant to every unmapped resource. To reduce noise and AI token usage, the Impact Assessor pre-filters candidate gaps before passing them to the AI:

1. Extract keywords from the resource type (e.g., `AWS::FSx::FileSystem` → "fsx", "filesystem")
2. Filter gaps whose service name contains any of those keywords (case-insensitive)
3. Also include gaps whose service name fuzzy-matches the resource's service attribute
4. Pass only the filtered candidate gaps to the AI, not the full gap list

**Confidence labeling:**

AI-suggested mappings use a distinct confidence level:

```python
{
    "status": "blocked",
    "confidence": "ai_suggested",
    "reason": "AI analysis suggests this FSx OpenZFS file system is affected by the 'FSx Open ZFS' gap",
    "remediation": "Consider migrating to a supported FSx file system type",
    "deterministic_verified": False
}
```

**Guardrails:**

1. AI suggestions are ALWAYS labeled with `"ai_suggested"` confidence — never mixed with deterministic results
2. AI NEVER overrides a deterministic classification — it only fills gaps where registries have no mapping
3. AI NEVER asserts service availability — it only matches resources against the provided gap list
4. If AI returns "uncertain", the resource is classified as "review_needed" (a 4th status alongside blocked/impacted/safe)
5. The unmapped resource list is logged so the deterministic registry can be grown over time
6. In the report, AI-suggested impacts are shown in a separate section with a notice: "The following impacts were suggested by AI analysis and should be manually verified"

**Registry growth feedback loop:**

Each time the AI successfully maps an unmapped resource, the mapping is logged:

```python
{
    "resource_type": "AWS::FSx::FileSystem",
    "attribute_path": "FileSystemType",
    "attribute_value": "OPENZFS",
    "mapped_to_gap": "FSx Open ZFS",
    "suggested_registry_entry": {
        "resource_type": "AWS::FSx::FileSystem",
        "attribute_path": "FileSystemType",
        "attribute_value": "OPENZFS",
        "maps_to_feature": ("FSx", "Open ZFS")
    }
}
```

This log can be reviewed periodically to add new entries to `FEATURE_DETECTION_RULES`, reducing reliance on AI over time.

#### Dependency Analysis (when `include_dependencies=true`)

- VPC peering connections referencing source region
- Replication configurations (RDS read replicas, S3 cross-region replication)
- IAM policies with region-specific ARNs referencing source region
- Region-locked resources: AMIs, EBS snapshots, EBS volumes (require copy to target)

#### Migration Readiness Score

Calculated as:

```
score = 100 * (safe_count / total_count) - (blocked_weight * blocked_count / total_count) - (impacted_weight * impacted_count / total_count)
```

Where `blocked_weight = 30`, `impacted_weight = 10`. Score is clamped to [0, 100].

#### Large Inventory Handling

- When inventory exceeds 500 resources, paginate retrieval and process in batches.
- Summarize results (counts by classification, grouped by service) before passing to AI Enrichment Layer.
- Full detailed resource list is included as an appendix artifact, not inline in AI narrative.

### Component 3: Cost Comparator (`compare_region_costs`) — **DEFERRED (future release)**

Retrieves and compares AWS service costs between source and target regions. This component is deferred to a future release. The design below is preserved for when implementation begins.

#### MCP Tool Schema

```json
{
  "name": "compare_region_costs",
  "description": "Compare AWS costs between source and target regions. Returns per-service cost deltas with pricing ratio sources.",
  "inputSchema": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": { "type": "string" },
      "target_region": { "type": "string" },
      "time_period_days": {
        "type": "integer",
        "default": 30,
        "description": "Days of historical cost data to analyze"
      },
      "include_data_transfer": {
        "type": "boolean",
        "default": false,
        "description": "Include estimated data transfer costs during/after migration"
      },
      "filters": {
        "type": "object",
        "properties": {
          "services": { "type": "array", "items": { "type": "string" } },
          "tags": { "type": "object" }
        }
      }
    }
  }
}
```

#### Cost Calculation Pipeline

1. Retrieve source region costs from Cost Explorer API grouped by service.
2. Retrieve pricing ratios from Pricing API for each service in both regions.
3. Calculate projected target region cost: `source_cost * pricing_ratio`.
4. Identify region-locked Reserved Instances and Savings Plans; calculate remaining commitment value.
5. Produce per-service comparison with: service name, source cost, target cost, delta ($), delta (%), ratio source.
6. Include total row with aggregate sums.
7. Flag services with no target pricing data as "pricing unavailable" and exclude from totals.
8. Format all currency values in USD with two decimal places.

### Component 4: Report Generator (`generate_migration_report`)

Combines outputs from the Parity Analyzer and Impact Assessor into a consolidated report. Cost data integration will be added when the Cost Comparator is available in a future release.

#### MCP Tool Schema

```json
{
  "name": "generate_migration_report",
  "description": "Produce a consolidated migration readiness report from cost, parity, and impact data.",
  "inputSchema": {
    "type": "object",
    "required": ["source_region", "target_region"],
    "properties": {
      "source_region": { "type": "string" },
      "target_region": { "type": "string" },
      "cost_data": { "type": "object", "description": "Output from compare_region_costs" },
      "parity_data": { "type": "object", "description": "Output from analyze_service_parity" },
      "impact_data": { "type": "object", "description": "Output from assess_migration_impact" },
      "audience": {
        "type": "string",
        "enum": ["executive", "technical", "both"],
        "default": "both",
        "description": "Tailor report detail level"
      }
    }
  }
}
```

#### Report Sections

1. **Executive Summary** — gap count by severity, readiness score, top actions. (Cost delta will be added when Cost Comparator is available.)
2. **Service Gap Analysis** — five-layer gap findings with confidence indicators.
3. **Resource Impact** — blocked / impacted / safe breakdown with reasons and remediations.
4. **Recommendations** — prioritized actions with estimated effort levels.
5. **Migration Readiness** — score and overall assessment (Ready / Ready with caveats / Not ready).
6. **Cost Analysis** _(future)_ — per-service cost comparison table with ratio sources. Omitted when `cost_data` is None.

#### Audience Tailoring

| Audience | Emphasis |
|----------|----------|
| `"executive"` | Summary, readiness score, top-level recommendations |
| `"technical"` | Per-resource impact, specific remediation steps, detection confidence levels |
| `"both"` (default) | All sections at full detail |

### Component 5: AI Enrichment Layer

Generates plain-language narratives and recommendations from deterministic tool outputs.

#### Responsibilities

- Plain-language explanations for parity gaps and resource impacts. (Cost delta explanations will be added when Cost Comparator is available.)
- Prioritized remediation recommendations with estimated effort (Low/Medium/High).
- Executive summary narrative.

#### Constraints

- SHALL NOT perform cost calculations or assert service availability.
- All generated text is validated against source deterministic data before inclusion.
- Contradictions are discarded and logged in a validation log.
- Original deterministic data is always displayed alongside AI interpretation.

### Component 6: MCP Server

Exposes the v1 tools (Parity Analyzer, Impact Assessor, Report Generator) via the Model Context Protocol. Cost Comparator will be added in a future release.

#### Transport Protocols

- **stdio** — for local CLI and IDE integration (Kiro, Claude Code).
- **HTTP with Server-Sent Events (SSE)** — for remote/web-based clients.

#### Capabilities

- Tool discovery: returns all available tools with their schemas.
- Tool invocation: executes requested tool with validated parameters, returns MCP response.
- Parameter validation: returns structured error on invalid/missing parameters.
- Concurrent request handling: each invocation is independent, non-blocking.
- Packageable as a Kiro Power with a manifest file (`manifest.json`) describing skill name, description, provided tools, and installation instructions.

### Component 7: Orchestrator

The AI agent layer that handles user interaction and tool coordination.

#### Responsibilities

- Parse natural language requests into tool invocations with parameters.
- Ask clarifying questions when source/target region or intent is ambiguous.
- Execute tools in correct dependency order: Parity Analyzer → Impact Assessor → AI Enrichment → Report. (Cost Comparator will be added to the parallel phase when available.)
- Reuse prior context for follow-up questions (e.g., "what if eu-west-1 instead?").
- Validate IAM permissions before tool execution.

### Component 8: Agent Skill (Kiro Power)

The suite is packaged as a Kiro Power that bundles both the MCP server and agent skill documentation. When a user installs the power, they get the MCP tools AND the AI instructions for how to use them effectively — deployed in one shot.

#### Power Structure

```
aws-region-migration-suite/
├── POWER.md                          # Main skill documentation (read by agent on activation)
├── manifest.json                     # Power manifest (MCP server config + metadata)
├── steering/
│   ├── migration-assessment.md       # Steering file for full migration assessment workflow
│   ├── parity-analysis.md            # Steering file for parity analysis workflow
│   └── impact-assessment.md          # Steering file for impact assessment workflow
├── src/                              # MCP server source code
│   ├── __main__.py
│   ├── mcp_server/
│   ├── tools/
│   ├── models/
│   └── utils/
├── feature_overrides.yaml            # Curated feature data
├── pyproject.toml
└── README.md
```

#### POWER.md (Main Skill Documentation)

This is the primary file the AI agent reads when the power is activated. It instructs the agent on:
- What tools are available and when to use each one
- How to interpret tool outputs
- How to handle unmapped resources (AI-assisted mapping)
- How to present results to users
- Guardrails and constraints

```markdown
# AWS Region Migration Assessment Suite

## Overview
This power provides tools to evaluate AWS region migration feasibility by analyzing
service parity, resource impact, and cost differences between regions.

## Available Tools

### analyze_service_parity
Compare service/feature availability between two AWS regions.
- Use when: User asks about service gaps, feature availability, or region readiness
- Required params: source_region, target_region
- Optional: check_level (service/feature/sku), services_filter

### generate_parity_report
Run parity analysis and return a formatted markdown report.
- Use when: User wants a readable report rather than raw JSON
- Same params as analyze_service_parity

### assess_migration_impact
Inventory resources and classify each as blocked/impacted/safe based on parity gaps.
- Use when: User wants to know which of their resources are affected
- Required params: source_region, target_region
- Optional: parity_data (pass output from analyze_service_parity to avoid re-running it)

### compare_region_costs — **DEFERRED (future release)**
Compare AWS costs between source and target regions.
- Use when: User asks about cost impact of migration
- Required params: source_region, target_region
- _This tool will be available in a future release._

### generate_migration_report
Produce a consolidated migration readiness report.
- Use when: User wants a complete assessment combining all tools
- Required params: source_region, target_region
- Note: Cost Analysis section is omitted until compare_region_costs is available

## Workflow

For a full migration assessment (v1):
1. Run analyze_service_parity
2. Pass parity results to assess_migration_impact
3. Combine outputs in generate_migration_report (cost section omitted in v1)

For quick checks, run individual tools as needed.

_When Cost Comparator is available in a future release, it will run in parallel with the Parity Analyzer in step 1._

## Handling Unmapped Resources

When assess_migration_impact returns unmapped_resources:
1. For each unmapped resource, review its attributes against the candidate_gaps list
2. If a candidate gap clearly affects the resource based on its type and attributes,
   classify it as blocked or impacted
3. ALWAYS label your classification as "AI suggested" — never present it as verified
4. If you're unsure whether a gap affects a resource, mark it as "needs manual review"
5. NEVER assert service availability from your own knowledge — only match against
   the provided gap list
6. Present AI-suggested impacts in a separate section from deterministic results

## Presenting Results

- Show deterministic results (verified via live AWS API) first
- Show AI-suggested results separately with a clear notice
- Always include the confidence level for each finding
- For parity gaps, mention the detection source (Knowledge catalog, SSM, botocore, etc.)
- For cost comparisons, always show source data alongside any interpretation
- Highlight critical blockers first, then impacted resources, then safe resources

## Constraints

- Do NOT perform cost calculations yourself — use the compare_region_costs tool (available in a future release)
- Do NOT assert service availability from your training data — use analyze_service_parity
- Do NOT override deterministic tool results with your own judgment
- Always show the discovery_method used (config-based, resource-explorer, direct-api-fallback)
- If knowledge_mcp_unavailable is true, mention that the Knowledge catalog was unreachable
```

#### Steering Files

Steering files provide detailed workflow guidance for specific use cases:

**migration-assessment.md** — Full migration assessment workflow:
- Step-by-step guide for running all tools in the correct order
- How to interpret the consolidated report
- Decision framework: Ready / Ready with caveats / Not ready

**parity-analysis.md** — Parity analysis deep dive:
- When to use each check_level
- How to interpret service vs sub-service vs feature gaps
- How to use services_filter for focused analysis
- Understanding confidence levels and cross-validation discrepancies

**impact-assessment.md** — Impact assessment deep dive:
- Understanding the 3-tier discovery strategy
- How to interpret blocked/impacted/safe/review_needed classifications
- How to handle unmapped resources
- Understanding the migration readiness score

#### manifest.json

```json
{
  "name": "aws-region-migration-suite",
  "displayName": "AWS Region Migration Assessment Suite",
  "description": "Evaluate feasibility and service readiness of AWS region migrations. Includes parity analysis, resource impact assessment, and consolidated reporting. Cost comparison coming in a future release.",
  "version": "1.0.0",
  "keywords": [
    "aws", "migration", "region", "parity", "cost",
    "service availability", "impact assessment", "readiness"
  ],
  "mcpServers": {
    "aws-region-migration": {
      "command": "python",
      "args": ["-m", "src"],
      "env": {},
      "disabled": false,
      "autoApprove": [
        "analyze_service_parity",
        "generate_parity_report"
      ]
    }
  },
  "steeringFiles": [
    "steering/migration-assessment.md",
    "steering/parity-analysis.md",
    "steering/impact-assessment.md"
  ]
}
```

Note: `autoApprove` includes the read-only parity tools by default. Impact assessment and cost comparison require AWS credentials and modify nothing, but are not auto-approved by default since they access account-specific data.


## Data Models

### Parity Gap Types

```typescript
interface ServiceGap {
  service: string;
  layer: "service";
  confidence: "verified via live AWS API" | "aws_knowledge_catalog" | "verified via aws_knowledge_catalog + live AWS API";
  detected_by: string[];  // e.g., ["layer0", "layer1"] — which layers found this gap
}

interface SubServiceGap {
  service: string;
  sub_service: string;
  endpoint_key: string;
  layer: "sub_service";
  confidence: "verified via live AWS API" | "aws_knowledge_catalog" | "verified via aws_knowledge_catalog + live AWS API";
  detected_by: string[];
}

interface FeatureGap {
  service: string;
  feature: string;
  layer: "feature";
  detection_method: "api_call" | "curated" | "knowledge_catalog";
  confidence: "verified via live AWS API" | "curated data" | "aws_knowledge_catalog" | "verified via aws_knowledge_catalog + live AWS API";
  last_verified?: string; // ISO date, present when detection_method = "curated"
  is_stale?: boolean;     // true when last_verified > 30 days ago
}

interface SkuGap {
  service: string;
  sku: string;
  instance_type?: string;
  layer: "sku";
  confidence: "verified via live AWS API";
}

interface CrossValidationDiscrepancy {
  service: string;
  feature?: string;
  layer0_status: string;       // What Knowledge MCP Server reported (e.g., "Available", "Not Expanding")
  live_api_status: string;     // What the live API layer found (e.g., "gap_detected", "available")
  resolution: "live_api_wins"; // Live API always takes precedence
  note: string;                // Human-readable explanation
}
```

### Feature Overrides File Schema

```yaml
# feature_overrides.yaml
metadata:
  last_reviewed: "2026-03-25"
  next_review: "2026-04-25"

features:
  - service: string          # AWS service name
    feature: string          # Feature name
    available_regions: [str]  # List of region codes where feature is available
    source_url: string       # Documentation URL
    last_verified: string    # ISO date of last manual verification
```

### Resource Inventory

```typescript
type DiscoveryMethod = "config-based" | "resource-explorer" | "direct-api-fallback";

interface ResourceInventoryResult {
  discovery_method: DiscoveryMethod;
  coverage_limitation_notice?: string; // Present when discovery_method is "direct-api-fallback"
  resources: DiscoveredResource[];
}

interface DiscoveredResource {
  resource_id: string;
  resource_type: string;       // e.g., "AWS::EC2::Instance"
  service: string;             // e.g., "EC2"
  region: string;
  tags: Record<string, string>;
  attributes: ResourceAttributes;
}

interface ResourceAttributes {
  instance_type?: string;
  engine_version?: string;
  configuration?: Record<string, any>;
}
```

### Impact Classification

```typescript
type ImpactStatus = "blocked" | "impacted" | "safe" | "review_needed";

interface ClassifiedResource {
  resource: DiscoveredResource;
  status: ImpactStatus;
  reason?: string;             // Why blocked or impacted
  remediation?: string;        // Suggested fix
  matching_gaps: ParityGap[];  // Which gaps affect this resource
  dependencies?: Dependency[]; // Cross-resource dependencies (when include_dependencies=true)
}

interface Dependency {
  type: "vpc_peering" | "replication" | "iam_region_arn" | "region_locked_resource";
  related_resource_id: string;
  description: string;
}
```

### Cost Comparison

```typescript
interface ServiceCostComparison {
  service: string;
  source_cost: number;         // USD, 2 decimal places
  target_cost: number;         // USD, 2 decimal places
  delta: number;               // target_cost - source_cost
  delta_pct: number;           // percentage change
  ratio_source: "pricing_api" | "estimated" | "pricing_unavailable";
}

interface CostComparisonResult {
  source_region: string;
  target_region: string;
  time_period_days: number;
  services: ServiceCostComparison[];
  totals: {
    source_total: number;
    target_total: number;
    delta: number;
    delta_pct: number;
  };
  commitments: {
    reserved_instances: CommitmentItem[];
    savings_plans: CommitmentItem[];
    total_stranded_value: number;
  };
  data_transfer_estimate?: number; // Present when include_data_transfer=true
}

interface CommitmentItem {
  id: string;
  type: "reserved_instance" | "savings_plan";
  service: string;
  remaining_value: number;     // USD
  expiration_date: string;     // ISO date
}
```

### Migration Readiness

```typescript
interface MigrationReadinessResult {
  score: number;               // 0-100
  assessment: "ready" | "ready_with_caveats" | "not_ready";
  summary: {
    total_resources: number;
    blocked: number;
    impacted: number;
    safe: number;
  };
  by_service: Record<string, { blocked: number; impacted: number; safe: number }>;
}
```

### Report Output

```typescript
interface ConsolidatedReport {
  source_region: string;
  target_region: string;
  audience: "executive" | "technical" | "both";
  sections: {
    executive_summary: string;          // AI-generated narrative
    cost_analysis: CostComparisonResult;
    service_gap_analysis: ParityResult;
    resource_impact: ImpactResult;
    recommendations: Recommendation[];
    migration_readiness: MigrationReadinessResult;
  };
  validation_log: ValidationEntry[];    // AI contradiction flags
  appendix?: {
    detailed_resource_list: ClassifiedResource[]; // Full list for large inventories
  };
}

interface Recommendation {
  priority: number;
  action: string;
  effort: "low" | "medium" | "high";
  affected_resources: string[];
  rationale: string;                    // AI-generated
}

interface ValidationEntry {
  timestamp: string;
  ai_statement: string;
  source_data_reference: string;
  contradiction_type: string;
  action_taken: "discarded";
}
```

### MCP Server Manifest (Kiro Power)

```json
{
  "name": "aws-region-migration-suite",
  "description": "Evaluate feasibility, cost impact, and service readiness of AWS region migrations",
  "version": "1.0.0",
  "tools": [
    "analyze_service_parity",
    "assess_migration_impact",
    "compare_region_costs",
    "generate_migration_report"
  ],
  "transport": ["stdio", "http+sse"],
  "required_permissions": "See IAM policy in documentation"
}
```

### Deployment & Packaging

The suite is designed for one-shot deployment as a Kiro Power. Installing the power gives the user:
1. The MCP server with all tools registered
2. The POWER.md skill documentation that instructs the AI agent
3. Steering files for guided workflows
4. The feature_overrides.yaml curated data file

**Installation methods:**

1. **Kiro Power (recommended)**: Install via the Kiro Powers panel. The power bundles the MCP server, skill docs, and steering files. One click to install, auto-configures the MCP server.

2. **Manual MCP setup**: Add to `.kiro/settings/mcp.json`:
```json
{
  "mcpServers": {
    "aws-region-migration": {
      "command": "python",
      "args": ["-m", "src"],
      "cwd": "/path/to/aws-region-migration-suite",
      "disabled": false
    }
  }
}
```

3. **pip install**: `pip install aws-region-migration-suite` — installs the package and provides the `aws-region-migration` CLI entry point for stdio transport.

4. **uvx (zero-install)**: `uvx aws-region-migration-suite` — runs the MCP server without installation, similar to how other MCP servers are distributed.

**Phased availability:**

Since the project is built in phases, the power is published incrementally:
- Phase 1: Parity Analyzer tools only (analyze_service_parity, generate_parity_report)
- Phase 2: + Impact Assessor (assess_migration_impact)
- Phase 3: + Cost Comparator (compare_region_costs)
- Phase 4: + Report Generator (generate_migration_report) + full POWER.md + all steering files

Each phase is a usable release — users get working tools immediately, with more added over time.

### Required IAM Permissions

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "ParityAnalyzer",
      "Effect": "Allow",
      "Action": [
        "ssm:GetParametersByPath",
        "pricing:GetProducts",
        "rds:DescribeOrderableDBInstanceOptions",
        "ecs:DescribeCapacityProviders",
        "apigateway:GetRestApis"
      ],
      "Resource": "*"
    },
    {
      "Sid": "ImpactAssessor",
      "Effect": "Allow",
      "Action": [
        "config:DescribeConfigurationRecorderStatus",
        "resource-explorer-2:ListIndexes",
        "resource-explorer-2:Search",
        "resource-explorer-2:ListSupportedResourceTypes",
        "config:ListDiscoveredResources",
        "config:BatchGetResourceConfig",
        "tag:GetResources",
        "iam:SimulatePrincipalPolicy",

        "ec2:DescribeInstances",
        "ec2:DescribeVolumes",
        "ec2:DescribeSnapshots",
        "ec2:DescribeVpcs",
        "ec2:DescribeSubnets",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeNatGateways",
        "ec2:DescribeVpcEndpoints",
        "ec2:DescribeAddresses",
        "ec2:DescribeRouteTables",
        "ec2:DescribeVpcPeeringConnections",
        "ec2:DescribeTransitGateways",

        "autoscaling:DescribeAutoScalingGroups",

        "lambda:ListFunctions",
        "lambda:ListEventSourceMappings",
        "lambda:GetFunction",

        "ecs:ListClusters",
        "ecs:ListServices",
        "ecs:ListTaskDefinitions",

        "eks:ListClusters",

        "elasticbeanstalk:DescribeEnvironments",

        "s3:ListAllMyBuckets",
        "s3:GetBucketLocation",

        "efs:DescribeFileSystems",

        "rds:DescribeDBInstances",
        "rds:DescribeDBClusters",

        "dynamodb:ListTables",
        "dynamodb:DescribeTable",

        "elasticache:DescribeCacheClusters",
        "elasticache:DescribeReplicationGroups",

        "redshift:DescribeClusters",

        "neptune:DescribeDBClusters",

        "docdb:DescribeDBClusters",

        "elbv2:DescribeLoadBalancers",
        "elb:DescribeLoadBalancers",

        "sqs:ListQueues",
        "sns:ListTopics",
        "events:ListRules",
        "stepfunctions:ListStateMachines",

        "kms:ListKeys",
        "kms:DescribeKey",
        "secretsmanager:ListSecrets",
        "acm:ListCertificates",

        "cloudwatch:DescribeAlarms",
        "logs:DescribeLogGroups",

        "cloudfront:ListDistributions",
        "route53:ListHostedZones",
        "apigateway:GetRestApis",
        "apigatewayv2:GetApis",

        "sagemaker:ListEndpoints",
        "sagemaker:ListNotebookInstances",

        "kinesis:ListStreams",
        "glue:GetDatabases",
        "athena:ListWorkGroups"
      ],
      "Resource": "*"
    },
    {
      "Sid": "CostComparator",
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "ce:GetCostForecast",
        "ce:GetReservationUtilization",
        "ce:GetSavingsPlansUtilization",
        "pricing:GetProducts"
      ],
      "Resource": "*"
    }
  ]
}
```


## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Cost retrieval filters are correctly applied

*For any* combination of tag filters and service filters provided to the Cost Comparator, the constructed Cost Explorer API request SHALL include exactly those filters as dimensions, and the returned cost data SHALL only contain entries matching all specified filters.

**Validates: Requirements 1.3, 1.4**

### Property 2: Cost comparison output contains all required fields

*For any* cost comparison result, every per-service entry SHALL contain: service name, source region cost (USD, 2 decimal places), target region cost (USD, 2 decimal places), absolute delta in USD, percentage delta, and a ratio_source indicator that is one of "pricing_api", "estimated", or "pricing_unavailable".

**Validates: Requirements 2.2, 2.4, 2.6**

### Property 3: Cost comparison totals are consistent with per-service data

*For any* cost comparison result, the total row's source_total SHALL equal the sum of all per-service source_cost values (excluding "pricing_unavailable" services), and the total row's target_total SHALL equal the sum of all per-service target_cost values (excluding "pricing_unavailable" services).

**Validates: Requirements 2.3, 2.7**

### Property 4: Projected target cost equals source cost times pricing ratio

*For any* service with a known pricing ratio, the projected target region cost SHALL equal `source_cost * pricing_ratio`, rounded to two decimal places.

**Validates: Requirements 2.1**

### Property 5: Data transfer estimate presence matches flag

*For any* cost comparison invocation, the output SHALL contain a data transfer estimate if and only if `include_data_transfer` is set to true.

**Validates: Requirements 2.5**

### Property 6: Region-locked commitments are identified and valued

*For any* set of Reserved Instances and Savings Plans in the source region, the Cost Comparator SHALL identify those that are region-locked, calculate their remaining commitment value, and include the total stranded value as a separate section in the cost comparison output.

**Validates: Requirements 3.1, 3.2, 3.3**

### Property 7: Cost Explorer errors produce descriptive error messages

*For any* Cost Explorer API error (timeout, access denied, throttling, etc.), the Cost Comparator SHALL return a result containing a descriptive error message with the failure reason rather than an unhandled exception.

**Validates: Requirements 1.5**

### Property 8: Parity gaps are the set difference of source minus target availability

*For any* detection layer (service, sub-service, feature, SKU) and any pair of regions, the reported gaps SHALL be exactly the set of items available in the source region but absent from the target region. That is: `gaps = source_available - target_available`.

**Validates: Requirements 4.2, 5.2, 6.2, 7.2**

### Property 9: API-detected gaps have "verified via live AWS API" confidence

*For any* gap detected via SSM (Layer 1), botocore endpoints (Layer 2), service-specific API calls (Layer 3 API-detected), or Pricing API (Layer 4), the confidence indicator SHALL be "verified via live AWS API".

**Validates: Requirements 4.3, 5.3, 6.4, 7.3**

### Property 10: Curated feature gaps carry "curated data" confidence with last_verified date

*For any* feature gap sourced from the Feature_Overrides_File, the confidence indicator SHALL be "curated data" and SHALL include the `last_verified` date from the overrides entry.

**Validates: Requirements 6.4**

### Property 11: Check level controls which detection layers execute

*For any* parity analysis invocation, when `check_level` is "service" the output SHALL contain only Layer 1 gaps; when "feature" the output SHALL contain Layers 1-3 gaps but no Layer 4; when "sku" the output SHALL contain gaps from all four layers.

**Validates: Requirements 8.1, 8.2, 8.3**

### Property 12: Services filter restricts parity output

*For any* parity analysis invocation with a `services_filter`, every gap in the output SHALL reference a service that is in the filter list. When no filter is provided, gaps MAY reference any service available in the source region.

**Validates: Requirements 9.1, 9.2**

### Property 13: Feature overrides YAML round-trip

*For any* valid `feature_overrides.yaml` file conforming to the defined schema (with `metadata.last_reviewed`, `metadata.next_review`, and feature entries with `service`, `feature`, `available_regions`, `source_url`, `last_verified`), parsing the file and re-serializing SHALL produce an equivalent data structure.

**Validates: Requirements 10.1**

### Property 14: Stale override entries are flagged

*For any* feature entry in the Feature_Overrides_File where `last_verified` is more than 30 days before the current date, the parity analysis output SHALL flag that entry as stale.

**Validates: Requirements 10.2**

### Property 15: Inventory filters are correctly applied

*For any* combination of tag filters, service filters, and exclude_resource_types provided to the Impact Assessor, the returned inventory SHALL contain only resources matching all inclusion filters and SHALL contain no resources matching any exclusion filter. This holds regardless of whether the discovery method is "config-based" or "direct-api-fallback".

**Validates: Requirements 11.6, 11.7, 11.8**

### Property 15a: 3-tier discovery method selection

*For any* source region, the Impact Assessor SHALL check Config first, then Resource Explorer, then fall back to direct APIs. Specifically: (1) call `config:DescribeConfigurationRecorderStatus` — if AWS Config is enabled, the discovery method SHALL be "config-based"; (2) if Config is not enabled, call `resource-explorer-2:ListIndexes` — if Resource Explorer has an index in the source region, the discovery method SHALL be "resource-explorer"; (3) if neither is available, the discovery method SHALL be "direct-api-fallback" and resource discovery SHALL use direct service-specific describe/list API calls.

**Validates: Requirements 11.1, 11.2, 11.3**

### Property 15b: Discovery method output and coverage notice

*For any* Impact Assessor output, the `discovery_method` field SHALL be present and SHALL be one of "config-based", "resource-explorer", or "direct-api-fallback". A `coverage_limitation_notice` SHALL be present if and only if `discovery_method` is "direct-api-fallback".

**Validates: Requirements 11.4, 11.5**

### Property 16: Resource classification is deterministic and correct

*For any* resource and set of parity gaps: if the resource depends on a service, feature, or SKU that is completely unavailable in the target region, it SHALL be classified as "blocked"; if it requires configuration changes due to partial gaps, it SHALL be classified as "impacted"; if no gaps affect it, it SHALL be classified as "safe". Every blocked or impacted resource SHALL have a non-empty reason and remediation suggestion.

**Validates: Requirements 12.1, 12.2, 12.3, 12.4, 12.5**

### Property 17: Migration readiness score is bounded and formula-consistent

*For any* set of classified resources, the Migration_Readiness_Score SHALL be in the range [0, 100] and SHALL equal `clamp(100 * (safe / total) - (30 * blocked / total) - (10 * impacted / total), 0, 100)`.

**Validates: Requirements 14.1, 14.2**

### Property 18: Region-specific ARNs in IAM policies are detected

*For any* IAM policy containing an ARN with the source region code (e.g., `arn:aws:*:us-east-1:*`), the Impact Assessor SHALL flag the associated resource as having a region-specific dependency when `include_dependencies` is true.

**Validates: Requirements 13.2**

### Property 19: Region-locked resources are identified

*For any* resource of type AMI, EBS snapshot, or EBS volume, the Impact Assessor SHALL identify it as region-locked and requiring a copy to the target region.

**Validates: Requirements 13.3**

### Property 20: Execution order respects dependency DAG

*For any* full migration assessment, the Orchestrator SHALL ensure: (a) Cost Comparator and Parity Analyzer may execute concurrently, (b) Impact Assessor executes only after Parity Analyzer completes and receives its output, (c) AI Enrichment executes only after all three deterministic tools complete. For subset requests, only requested tools and their transitive dependencies SHALL execute.

**Validates: Requirements 15.1, 15.2, 15.3, 15.4**

### Property 21: Consolidated report contains all required sections

*For any* complete set of tool outputs (cost, parity, impact), the generated report SHALL contain all six sections: Executive Summary, Cost Analysis, Service Gap Analysis, Resource Impact, Recommendations, and Migration Readiness.

**Validates: Requirements 16.1**

### Property 22: Deterministic data is displayed alongside AI interpretation

*For any* report section containing AI-generated narrative, the original deterministic data SHALL also be present in the same section, enabling user verification.

**Validates: Requirements 17.4**

### Property 23: AI output contradiction detection and handling

*For any* AI-generated statement, if it contradicts the source deterministic data (e.g., asserts a service is available when the Parity Analyzer found it unavailable, or states a cost value different from the Cost Comparator output), the statement SHALL be discarded and the discrepancy SHALL be logged in the validation log.

**Validates: Requirements 18.1, 18.2, 18.3**

### Property 24: IAM permission pre-check with specific error reporting

*For any* tool invocation, the Orchestrator SHALL verify required IAM permissions before execution. If any required permission is missing, the Orchestrator SHALL return an error listing the specific missing permissions and the tool that requires them, without executing the tool.

**Validates: Requirements 19.1, 19.2**

### Property 25: Large inventory pagination and summarization

*For any* resource inventory exceeding 500 resources, the Impact Assessor SHALL paginate retrieval, process in batches, and produce a summary (counts by classification, grouped by service) for the AI Enrichment Layer. The full detailed resource list SHALL appear in the report appendix, not inline in the AI narrative.

**Validates: Requirements 21.1, 21.2, 21.3**

### Property 26: MCP tool schemas contain all required fields

*For any* tool registered with the MCP Server, the schema SHALL contain: tool name, description, input parameters with types and constraints, and return type.

**Validates: Requirements 22.2**

### Property 27: MCP invalid parameter handling

*For any* tool invocation request with invalid or missing required parameters, the MCP Server SHALL return a structured error response containing the specific validation failure details rather than executing the tool.

**Validates: Requirements 22.5**

### Property 28: MCP valid invocation returns MCP-formatted result

*For any* tool invocation request with valid parameters, the MCP Server SHALL execute the tool and return the result in the standard MCP response format.

**Validates: Requirements 22.4**


## Error Handling

### AWS API Errors

| Error Type | Handling Strategy |
|-----------|-------------------|
| AWS Knowledge MCP Server unreachable | Not a fatal error. Set `knowledge_mcp_unavailable: true` in output. Fall back to Layers 1-3 which provide sufficient coverage. Log warning. |
| AWS Knowledge MCP Server rate limited | Retry with exponential backoff (max 3 retries). If still failing, treat as unreachable (see above). |
| Cost Explorer API unreachable/error | Return descriptive error with failure reason (Req 1.5). Do not proceed with cost comparison. |
| SSM Parameter Store error | Return error indicating Layer 1 detection failed. Parity analysis may continue with remaining layers if check_level allows. |
| Pricing API throttling | Implement exponential backoff with jitter. After max retries, flag affected services as "pricing unavailable". |
| AWS Config API error | If Config is enabled but API errors, return error indicating resource inventory failed. Impact assessment cannot proceed. |
| AWS Config not enabled | Not an error. Fall back to Tier 2 (Resource Explorer). |
| Resource Explorer not available | Not an error. Fall back to Tier 3 (direct API fallback). Set `discovery_method` to "direct-api-fallback" and include `coverage_limitation_notice` in output. |
| Resource Explorer API error | Log warning, fall back to Tier 3 (direct API fallback). Set `discovery_method` to "direct-api-fallback" and include `coverage_limitation_notice` in output. |
| Service-specific describe API error | Log warning for the specific resource. Continue with partial attributes. Flag resource as "attributes incomplete". |

### IAM Permission Errors

- Before any tool execution, validate required permissions using `iam:SimulatePrincipalPolicy` or a dry-run API call.
- If permissions are missing, return a structured error listing:
  - The tool that requires the permission
  - The specific IAM action(s) missing
  - The IAM policy statement needed to grant access
- Do not attempt partial execution with insufficient permissions.

### Input Validation Errors

| Input Error | Response |
|------------|----------|
| Invalid region code | Return error: "Invalid AWS region code: {value}. Expected format: us-east-1" |
| Invalid check_level | Return error: "Invalid check_level: {value}. Must be one of: service, feature, sku" |
| Invalid audience | Return error: "Invalid audience: {value}. Must be one of: executive, technical, both" |
| Missing required parameters | Return MCP structured error with validation failure details per parameter |
| Malformed feature_overrides.yaml | Return error listing schema violations. Do not proceed with curated data. |

### AI Enrichment Errors

- If AI enrichment fails (LLM timeout, rate limit), the report is still generated with deterministic data only. AI sections are marked as "AI enrichment unavailable".
- If AI output contradicts deterministic data, the contradicting statement is discarded and logged in the validation log. The deterministic data stands alone.
- AI is never allowed to perform calculations or assert availability — these constraints are enforced at the prompt level and validated post-generation.

### Large Inventory Handling

- Inventories exceeding 500 resources trigger automatic pagination and batch processing.
- If a batch fails, the error is logged and processing continues with remaining batches. The final output notes incomplete coverage.
- Token limit protection: summaries (counts by classification, grouped by service) are passed to AI, not raw resource lists.

## Known Issues

Issues discovered during live testing of the Parity Analyzer against real AWS regions (ap-southeast-1 vs ap-southeast-7).

### KNOWN-ISSUE-001: False discrepancies from naming mismatch between Layer 0 and curated overrides

**Status**: Open

The Knowledge MCP catalog uses flat product names (e.g. `"HTTP API"`, `"Lambda SnapStart"`) which get classified as service-level gaps. Curated overrides in `feature_overrides.yaml` use a service/feature hierarchy (e.g. service=`"API Gateway"`, feature=`"HTTP APIs (API Gateway v2)"`). When `merge_feature_gaps` runs, it cannot match these because they live in different gap categories with different naming conventions.

This causes false discrepancies like: "Layer 0 reports API Gateway/HTTP APIs as available but live API detected it as a gap" — when Layer 0 does detect the gap, just under a different name in the service_level list.

**Affected examples:**
- `"HTTP API"` (Layer 0 service gap) vs `"API Gateway / HTTP APIs (API Gateway v2)"` (curated feature) — false discrepancy, Layer 0 does detect this gap
- `"Lambda SnapStart"` (Layer 0) vs `"Lambda / SnapStart"` (curated) — genuine discrepancy, Knowledge MCP says SnapStart IS available in ap-southeast-7
- `"ECS Service Connect"` (Layer 0) vs `"ECS / Service Connect"` (curated) — genuine discrepancy, Knowledge MCP says available
- `"S3 Object Lambda"` — not tracked by Knowledge MCP catalog at all

**Recommended fix (Option 3):** Add a product-to-service-feature mapping table in `layer0_knowledge.py`'s `_compute_gaps` function that maps known flat product names to their parent service/feature hierarchy before classification. E.g. `"HTTP API"` → `("API Gateway", "HTTP API")`. This fixes the root cause by teaching Layer 0 to classify these as feature-level gaps under the correct parent service.

### KNOWN-ISSUE-002: Layer 0 pagination was broken (FIXED)

**Status**: Fixed

The `_query_region_availability` function in `layer0_knowledge.py` had a pagination bug where it always broke after the first page of results. Products on later pages (like `"WebSockets API"`) were never fetched. Fixed by properly following `next_token` through all pages with an infinite-loop guard.

### KNOWN-ISSUE-003: Cross-validation incorrectly dismissed Layer 0 gaps (FIXED)

**Status**: Fixed

SSM Parameter Store (Layer 1) uses short service identifiers (e.g. `"chime"`) that represent broad service categories, while the Knowledge MCP Server uses granular product names (e.g. `"Amazon Chime SDK"`). The original `merge_service_gaps` matched by exact name (case-insensitive), so Layer 0 gaps with no SSM match were incorrectly dismissed as "live API says available". Fixed by keeping Layer 0 gaps when there's no exact match in the live API layers.


## Testing Strategy

### Dual Testing Approach

The suite uses both unit tests and property-based tests for comprehensive coverage:

- **Unit tests**: Verify specific examples, edge cases, error conditions, and integration points.
- **Property-based tests**: Verify universal properties across randomly generated inputs with minimum 100 iterations per property.

Both are complementary — unit tests catch concrete bugs at known boundaries, property tests verify general correctness across the input space.

### Property-Based Testing Configuration

- **Library**: [Hypothesis](https://hypothesis.readthedocs.io/) (Python)
- **Minimum iterations**: 100 per property test
- **Tag format**: Each property test is tagged with a comment referencing the design property:
  ```python
  # Feature: aws-region-migration-tool, Property 8: Parity gaps are the set difference of source minus target availability
  ```
- Each correctness property from the design document is implemented by a single property-based test.

### Test Categories

#### Parity Analyzer Tests (Priority 1)

**Property tests:**
- Property 8: Gap set difference correctness across all layers
- Property 9: API-detected confidence labels
- Property 10: Curated confidence labels with dates
- Property 11: Check level controls layer execution
- Property 12: Services filter restricts output
- Property 13: Feature overrides YAML round-trip
- Property 14: Stale entry detection (30-day threshold)

**Unit tests:**
- Layer 1 SSM query construction for specific regions
- Layer 2 botocore endpoints.json parsing for known sub-service gaps (e.g., apigatewayv2)
- Layer 3 feature check registry execution with mocked API responses
- Layer 4 Pricing API query for specific instance types
- Default check_level = "feature" when omitted (Req 8.4)
- Feature overrides file with missing metadata section (Req 10.3)

#### Impact Assessor Tests (Priority 1)

**Property tests:**
- Property 15: Inventory filter correctness (both discovery methods)
- Property 15a: 3-tier discovery method selection
- Property 15b: Discovery method output and coverage notice
- Property 16: Resource classification determinism
- Property 17: Readiness score bounds and formula
- Property 18: Region-specific ARN detection in IAM policies
- Property 19: Region-locked resource identification
- Property 25: Large inventory pagination and summarization

**Unit tests:**
- Config enabled → discovery_method is "config-based", no coverage notice
- Config not enabled, Resource Explorer available → discovery_method is "resource-explorer", no coverage notice
- Config not enabled, Resource Explorer not available → discovery_method is "direct-api-fallback", coverage notice present
- Resource Explorer API error → falls back to direct-api-fallback with coverage notice
- Config recorder status check fails → error returned (not silent fallback)
- Fallback path discovers EC2 instances, RDS instances, Lambda functions, ECS clusters, S3 buckets, and all 55 resource types in the registry
- Fallback path combined with tag filters restricts results correctly
- Classification of a Lambda function using SnapStart against a feature gap → blocked
- Classification of an EC2 instance with available instance type → safe
- Classification of an RDS cluster needing engine version change → impacted
- Readiness score = 100 when all resources are safe
- Readiness score = 0 when all resources are blocked
- Dependency analysis with VPC peering across regions
- Inventory with exactly 500 resources (boundary)
- Inventory with 501 resources triggers pagination

#### Cost Comparator Tests (Priority 2)

**Property tests:**
- Property 1: Filter application correctness
- Property 2: Output field completeness
- Property 3: Total row consistency
- Property 4: Projected cost = source × ratio
- Property 5: Data transfer estimate presence
- Property 6: Region-locked commitment identification
- Property 7: Error message on API failure

**Unit tests:**
- Default time period = 30 days (Req 1.2)
- Currency formatting to 2 decimal places
- Service with no target pricing → "pricing unavailable", excluded from totals
- Zero-cost service handling (avoid division by zero in percentage)

#### Report Generator Tests (Priority 2)

**Property tests:**
- Property 21: All required sections present
- Property 22: Deterministic data alongside AI interpretation

**Unit tests:**
- Default audience = "both" (Req 16.3)
- Executive audience emphasizes summary sections (Req 16.4)
- Technical audience includes per-resource detail (Req 16.5)

#### AI Validation Tests (Priority 2)

**Property tests:**
- Property 23: Contradiction detection and handling

**Unit tests:**
- AI states service is available when Parity Analyzer found it unavailable → discarded
- AI states a cost value different from Cost Comparator → discarded
- Validation log entry created for each discrepancy

#### Orchestrator Tests (Priority 2)

**Property tests:**
- Property 20: Execution order respects dependency DAG
- Property 24: IAM permission pre-check

**Unit tests:**
- Full assessment: Cost + Parity parallel, then Impact, then AI
- Parity-only request: only Parity executes
- Missing ce:GetCostAndUsage permission → error listing permission and tool

#### MCP Server Tests (Priority 1)

**Property tests:**
- Property 26: Tool schema completeness
- Property 27: Invalid parameter error handling
- Property 28: Valid invocation returns MCP-formatted result

**Unit tests:**
- Tool discovery returns exactly 4 tools (Req 22.1, 22.3)
- Manifest file contains required fields (Req 22.7)

