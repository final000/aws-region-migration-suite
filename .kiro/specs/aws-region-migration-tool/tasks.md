# Implementation Plan: AWS Region Migration Assessment Suite

## Overview

Python implementation using a phased approach. Each phase delivers a fully working MCP tool that can be used independently. The MCP server infrastructure is set up first so each phase can register its tool immediately. Property-based tests use Hypothesis with minimum 100 iterations per property.

## Tasks

- [x] 1. Set up project structure and MCP server infrastructure
  - [x] 1.1 Create project skeleton and dependencies
    - Create directory structure: `src/mcp_server/`, `src/tools/`, `src/models/`, `src/utils/`, `tests/`
    - Create `pyproject.toml` with dependencies: `mcp`, `boto3`, `hypothesis`, `pytest`, `pyyaml`
    - Define shared data model classes in `src/models/` (Pydantic models for `ServiceGap`, `SubServiceGap`, `FeatureGap`, `SkuGap`, `ParityResult`, `DiscoveredResource`, `ClassifiedResource`, `CostComparisonResult`, `ConsolidatedReport`, etc.)
    - _Requirements: 22.1, 22.2_

  - [x] 1.2 Implement MCP server with stdio and HTTP/SSE transport
    - Create `src/mcp_server/server.py` with MCP server setup supporting stdio and HTTP/SSE transports
    - Implement tool discovery endpoint that returns registered tools with their schemas
    - Implement tool invocation dispatcher with parameter validation
    - Implement structured error responses for invalid/missing parameters
    - Implement concurrent request handling (each invocation independent, non-blocking)
    - _Requirements: 22.1, 22.3, 22.4, 22.5, 22.6, 22.8_

  - [x] 1.3 Implement parameter validation framework
    - Create `src/utils/validation.py` with reusable validators for region codes, check levels, audience types
    - Implement structured MCP error response builder for validation failures
    - _Requirements: 22.5_

  - [ ]* 1.4 Write property tests for MCP server
    - **Property 26: MCP tool schemas contain all required fields**
    - **Validates: Requirements 22.2**
    - **Property 27: MCP invalid parameter handling**
    - **Validates: Requirements 22.5**
    - **Property 28: MCP valid invocation returns MCP-formatted result**
    - **Validates: Requirements 22.4**

  - [ ]* 1.5 Write unit tests for MCP server
    - Test tool discovery returns registered tools with schemas
    - Test parameter validation rejects invalid region codes, check levels, audience values
    - Test structured error response format for missing required parameters
    - Test concurrent request handling
    - _Requirements: 22.1, 22.3, 22.5, 22.6, 22.8_

- [x] 2. Checkpoint - MCP server infrastructure
  - Ensure all tests pass, ask the user if questions arise.

- [x] 3. Phase 1: Parity Analyzer engine and MCP tool
  - [x] 3.0 Implement Layer 0 — AWS Knowledge MCP Server integration
    - Create `src/tools/parity_analyzer/layer0_knowledge.py`
    - Implement MCP client to connect to `https://knowledge-mcp.global.api.aws` via Streamable HTTP transport
    - Call `get_regional_availability` for both source and target regions to retrieve service and feature availability
    - Parse availability states: `Available`, `Planning`, `Not Expanding`, or target quarter (e.g., `2026 Q1`)
    - Compute gaps: source shows `Available` but target shows anything other than `Available`
    - Label all gaps with confidence `"aws_knowledge_catalog"`
    - Implement fallback: if Knowledge MCP Server is unreachable (network error, rate limit), return empty result with `knowledge_mcp_unavailable=True`
    - Implement retry with exponential backoff (max 3 retries) for rate limit errors
    - No AWS credentials or account required
    - _Requirements: 4.1, 4.2, 5.1, 5.2, 6.1, 6.2_

  - [x] 3.1 Implement Layer 1 — SSM service-level detection (cross-validation)
    - Create `src/tools/parity_analyzer/layer1_ssm.py`
    - Query SSM Parameter Store (`/aws/service/global-infrastructure/regions/{region}/services`) for both regions
    - Compute set difference: services in source but absent from target
    - Label all gaps with confidence `"verified via live AWS API"`
    - _Requirements: 4.1, 4.2, 4.3_

  - [x] 3.2 Implement Layer 2 — botocore sub-service detection (cross-validation)
    - Create `src/tools/parity_analyzer/layer2_botocore.py`
    - Parse botocore `endpoints.json` to enumerate sub-service API endpoints per region
    - Compute set difference for sub-service endpoints
    - Label all gaps with confidence `"verified via live AWS API"`
    - _Requirements: 5.1, 5.2, 5.3_

  - [x] 3.3 Implement Layer 3 — feature-level detection (cross-validation)
    - Create `src/tools/parity_analyzer/layer3_features.py`
    - Implement configurable feature check registry (service-specific API probes)
    - Execute feature probes against target region to detect feature availability
    - Create `src/tools/parity_analyzer/overrides.py` to parse `feature_overrides.yaml`
    - Validate YAML schema (metadata with `last_reviewed`/`next_review`, feature entries with `service`, `feature`, `available_regions`, `source_url`, `last_verified`)
    - Flag entries with `last_verified` older than 30 days as stale
    - Label API-detected gaps as `"verified via live AWS API"`, curated gaps as `"curated data"` with `last_verified` date
    - _Requirements: 6.1, 6.2, 6.3, 6.4, 10.1, 10.2, 10.3_

  - [x] 3.4 Implement Layer 4 — SKU-level detection
    - Create `src/tools/parity_analyzer/layer4_sku.py`
    - Query Pricing API (`pricing:GetProducts`) to compare instance types and SKUs between regions
    - Compute set difference for SKUs
    - Label all gaps with confidence `"verified via live AWS API"`
    - _Requirements: 7.1, 7.2, 7.3_

  - [x] 3.5 Implement Parity Analyzer orchestration and check_level logic
    - Create `src/tools/parity_analyzer/analyzer.py` as the main entry point
    - Implement check_level routing: `"service"` → Layers 0+1, `"feature"` → Layers 0-3, `"sku"` → all 5 layers
    - Default `check_level` to `"feature"` when not specified
    - Implement `services_filter` to restrict analysis to specified services
    - When no filter provided, analyze all services in source region
    - Implement cross-validation merge: combine gaps from Layer 0 with Layers 1-3, deduplicate
    - Implement confidence enrichment: gaps found by both Layer 0 and a live API layer get `"verified via aws_knowledge_catalog + live AWS API"`
    - Implement discrepancy detection: log mismatches between Layer 0 and live API layers in `cross_validation_discrepancies`; live API takes precedence
    - Set `knowledge_mcp_unavailable` flag when Layer 0 is unreachable
    - Assemble `ParityResult` output structure with gaps grouped by layer, summary counts, stale overrides, cross-validation discrepancies
    - _Requirements: 8.1, 8.2, 8.3, 8.4, 9.1, 9.2_

  - [x] 3.5a Implement cross-validation merge and discrepancy detection
    - Create `src/tools/parity_analyzer/cross_validation.py`
    - Merge gaps from Layer 0 (Knowledge MCP Server) with gaps from Layers 1-3 (live APIs)
    - Deduplicate: match gaps by service name (Layer 1) or service+feature (Layer 3)
    - Enrich confidence: gaps confirmed by both sources get `"verified via aws_knowledge_catalog + live AWS API"`
    - Detect discrepancies: Layer 0 says available but live API says gap (or vice versa)
    - Log discrepancies as `CrossValidationDiscrepancy` objects with `layer0_status`, `live_api_status`, `resolution: "live_api_wins"`, and human-readable note
    - Live API result always takes precedence in discrepancy resolution
    - _Requirements: 4.2, 5.2, 6.2_

  - [x] 3.6 Register Parity Analyzer as MCP tool
    - Register `analyze_service_parity` tool with the MCP server using the schema from the design document
    - Wire tool invocation to the analyzer entry point
    - Verify tool appears in discovery and can be invoked end-to-end
    - _Requirements: 22.1, 22.2, 22.4_

  - [ ]* 3.7 Write property tests for Parity Analyzer
    - **Property 8: Parity gaps are the set difference of source minus target availability**
    - **Validates: Requirements 4.2, 5.2, 6.2, 7.2**
    - **Property 9: API-detected gaps have "verified via live AWS API" confidence**
    - **Validates: Requirements 4.3, 5.3, 6.4, 7.3**
    - **Property 9a: Knowledge catalog gaps have "aws_knowledge_catalog" confidence**
    - **Validates: Requirements 4.2, 6.2**
    - **Property 9b: Cross-validated gaps have enriched confidence**
    - **Validates: Requirements 4.2, 6.2**
    - **Property 10: Curated feature gaps carry "curated data" confidence with last_verified date**
    - **Validates: Requirements 6.4**
    - **Property 11: Check level controls which detection layers execute**
    - **Validates: Requirements 8.1, 8.2, 8.3**
    - **Property 12: Services filter restricts parity output**
    - **Validates: Requirements 9.1, 9.2**
    - **Property 13: Feature overrides YAML round-trip**
    - **Validates: Requirements 10.1**
    - **Property 14: Stale override entries are flagged**
    - **Validates: Requirements 10.2**

  - [ ]* 3.8 Write unit tests for Parity Analyzer
    - Test Layer 0 Knowledge MCP Server query and gap computation with mocked responses
    - Test Layer 0 fallback when Knowledge MCP Server is unreachable (knowledge_mcp_unavailable=True)
    - Test Layer 0 retry on rate limit errors
    - Test cross-validation merge: gap found by both Layer 0 and Layer 1 gets enriched confidence
    - Test cross-validation discrepancy: Layer 0 says available but Layer 1 says gap → live API wins
    - Test cross-validation discrepancy: Layer 0 says gap but Layer 1 says available → live API wins
    - Test Layer 1 SSM query construction for specific regions
    - Test Layer 2 botocore endpoints.json parsing for known sub-service gaps
    - Test Layer 3 feature check registry execution with mocked API responses
    - Test Layer 4 Pricing API query for specific instance types
    - Test default check_level = "feature" when omitted
    - Test feature overrides file with missing metadata section
    - _Requirements: 4.1, 5.1, 6.1, 7.1, 8.4, 10.3_

  - [x] 3.9 Write scenario tests for ap-southeast-1 vs ap-southeast-7 (mocked)
    - Created `tests/test_parity_apse1_vs_apse7.py` with 33 tests using mocked data mirroring real-world differences
    - Layer 1 (7 tests): Detects CloudShell, Neptune, DocumentDB, Lightsail, AppRunner, WorkSpaces, and 20+ services missing from Thailand; confirms core services not flagged; tests services_filter narrowing
    - Layer 2 (6 tests): Detects 13 botocore endpoint gaps (CodePipeline, VPC Lattice, SES, EMR Serverless, Grafana, QuickSight, etc.); confirms shared endpoints not flagged
    - Layer 3 (6 tests): Detects Aurora Serverless v2 via API probe; API Gateway v2 HTTP APIs and Lambda ESM for MSK via curated overrides; confirms Fargate NOT a gap; validates stale curated entries flagged
    - Layer 4 (7 tests): Detects older EC2 families (t2, m4, c4, r4, m1, m3) and GPU instances (p3, p4d, g4dn); confirms current-gen not flagged; detects older RDS classes (db.r5, db.m4, db.r4)
    - Full orchestration (7 tests): End-to-end at each check_level, summary consistency, stale overrides, services_filter across layers, JSON serialization
    - _Requirements: 4.2, 5.2, 6.2, 6.4, 7.2, 8.1, 8.2, 8.3, 9.1, 10.2_

  - [x] 3.10 Write integration tests for ap-southeast-1 vs ap-southeast-7 (live AWS APIs)
    - Create `tests/test_parity_apse1_vs_apse7_integration.py` with tests that call real AWS APIs
    - Mark all tests with `@pytest.mark.skipif` when AWS credentials are not available
    - Layer 0: Call AWS Knowledge MCP Server for both regions, verify known service and feature gaps (no credentials needed)
    - Layer 1: Call SSM Parameter Store for both regions, verify known service gaps (e.g., Neptune, DocumentDB not in ap-southeast-7)
    - Layer 2: Parse real botocore endpoints.json (no credentials needed), verify known endpoint gaps
    - Layer 3: Execute real feature probes (Aurora Serverless v2, ECS Fargate) against both regions
    - Layer 4: Call EC2 DescribeInstanceTypeOfferings and RDS DescribeOrderableDBInstanceOptions for both regions, verify older instance families missing from ap-southeast-7
    - Cross-validation: Run full analysis and verify cross-validation discrepancies are logged when Layer 0 and live APIs disagree
    - Full orchestration: Run `run_parity_analysis` at all check_levels against live APIs
    - _Requirements: 4.1, 4.2, 5.1, 5.2, 6.1, 6.2, 7.1, 7.2, 8.1, 8.2, 8.3_

- [x] 4. Checkpoint - Parity Analyzer complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 4a. Release-ready: Parity Analyzer standalone MCP tool
  - [x] 4a.1 Isolate MCP server to expose only Parity Analyzer tool
    - Refactor `src/mcp_server/server.py` to only register `analyze_service_parity` for now
    - Remove or gate the 3 unimplemented tool registrations (Impact Assessor, Cost Comparator, Report Generator) behind a feature flag or conditional import so they don't appear in tool discovery
    - Ensure the server starts cleanly with only the Parity Analyzer tool available
    - Verify tool discovery returns exactly 1 tool
    - _Requirements: 22.1, 22.2, 22.3_

  - [x] 4a.2 Implement standalone parity report formatter
    - Create `src/tools/parity_analyzer/report_formatter.py`
    - Accept a `ParityResult` and produce a structured markdown report with sections: Summary, Service-Level Gaps, Sub-Service Gaps, Feature-Level Gaps, SKU-Level Gaps, Stale Overrides, Cross-Validation Discrepancies
    - Include gap counts, confidence indicators, and detection layer info in each section
    - Register a lightweight `generate_parity_report` MCP tool that takes `source_region`, `target_region`, and optional `check_level`/`services_filter`, runs the analyzer, and returns the formatted markdown
    - _Requirements: 4.2, 5.2, 6.2, 7.2, 8.1, 10.2_

  - [x] 4a.3 Packaging, entry point, and README
    - Verify `python -m src` starts the MCP server cleanly over stdio
    - Add a `README.md` with: project description, installation instructions (`pip install -e ".[dev]"`), MCP config example for Kiro (`mcp.json` snippet), MCP config example for Claude Code, usage examples, required IAM permissions for each check_level
    - Ensure `pyproject.toml` has correct entry point metadata and scripts section
    - _Requirements: 22.6, 22.7_

  - [x] 4a.4 End-to-end MCP smoke test
    - Create `tests/test_mcp_e2e.py`
    - Test: start MCP server, discover tools, verify `analyze_service_parity` and `generate_parity_report` are listed with correct schemas
    - Test: invoke `analyze_service_parity` with mocked AWS responses through the MCP tool interface, verify ParityResult structure returned
    - Test: invoke with invalid region code, verify structured MCP error returned
    - Test: invoke `generate_parity_report`, verify markdown output contains expected sections
    - _Requirements: 22.1, 22.3, 22.4, 22.5_

- [x] 4b. Checkpoint - Parity Analyzer release-ready
  - Ensure all tests pass (including new e2e tests)
  - Verify `python -m src` starts cleanly
  - Ask the user to test with their Kiro/Claude Code setup

- [x] 5. Phase 2: Impact Assessor engine and MCP tool
  - [x] 5.1 Implement 3-tier discovery method selection
    - Create `src/tools/impact_assessor/discovery.py`
    - Tier 1: Call `config:DescribeConfigurationRecorderStatus` to check if AWS Config is enabled → `"config-based"`
    - Tier 2: If Config not enabled, call `resource-explorer-2:ListIndexes` to check if Resource Explorer has an index → `"resource-explorer"`
    - Tier 3: If neither available → `"direct-api-fallback"`
    - Include `coverage_limitation_notice` only for direct-api-fallback
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5_

  - [x] 5.1a Implement Resource Explorer discovery (Tier 2)
    - Create `src/tools/impact_assessor/resource_explorer_discovery.py`
    - Use `resource-explorer-2:Search` API to discover resources in source region
    - Normalize Resource Explorer resource types (`ec2:instance`) to CloudFormation format (`AWS::EC2::Instance`)
    - Support native tag-based search via query syntax
    - For resources whose service has feature/SKU gaps, call service-specific describe APIs for selective enrichment
    - _Requirements: 11.2, 11.3, 11.6, 11.7_

  - [x] 5.2 Implement direct-api-fallback resource discovery (56 resource types)
    - Create `src/tools/impact_assessor/fallback_discovery.py`
    - Implement discovery for all 56 resource types across 10 service categories as specified in the design:
      - Compute (9): EC2 instances, ASGs, Lambda functions, Lambda ESMs, ECS clusters/services/task defs, EKS clusters, Elastic Beanstalk
      - Storage (4): S3 buckets (with GetBucketLocation filter), EBS volumes, EBS snapshots, EFS
      - Database (8): RDS instances, RDS/Aurora clusters, DynamoDB, ElastiCache clusters/replication groups, Redshift, Neptune, DocumentDB
      - Networking (11): VPCs, subnets, security groups, ALB/NLB, CLB, NAT gateways, VPC endpoints, EIPs, route tables, VPC peering, transit gateways
      - Application Integration (4): SQS, SNS, EventBridge, Step Functions
      - Security & Identity (3): KMS, Secrets Manager, ACM
      - Monitoring (2): CloudWatch alarms, CloudWatch log groups
      - Content Delivery & DNS (4): CloudFront, Route 53, API Gateway REST, API Gateway v2
      - Machine Learning (2): SageMaker endpoints, SageMaker notebooks
      - Analytics (3): Kinesis, Glue, Athena
    - Implement pagination for all list/describe calls
    - Combine with Resource Groups Tagging API for tag-based filtering
    - _Requirements: 11.3, 11.6, 11.7_

  - [x] 5.3 Implement resource detail enrichment and filtering
    - Create `src/tools/impact_assessor/enrichment.py`
    - Retrieve detailed resource attributes (instance type, engine version, configuration) via service-specific describe APIs
    - Implement tag-based filtering, service-level filtering, and `exclude_resource_types` filtering
    - _Requirements: 11.6, 11.7, 11.8, 11.9_

  - [x] 5.4 Implement resource impact classification engine
    - Create `src/tools/impact_assessor/classifier.py`
    - Implement 3-level resource-to-gap mapping registries:
      - Level 1: `RESOURCE_TYPE_TO_SERVICE` — CFN prefix → service names for service-level gap matching (with prefix matching for Layer 0 names)
      - Level 2: `RESOURCE_TYPE_TO_ENDPOINT` — CFN prefix → botocore endpoint keys for sub-service gap matching
      - Level 3: `FEATURE_DETECTION_RULES` — attribute inspection rules for feature-level gap matching
    - Implement Lambda ESM source type classifier (`classify_esm_source_type`) using multiple response fields:
      - `SelfManagedEventSource` → self_managed_kafka
      - `DocumentDBEventSourceConfig` → documentdb
      - `Queues` → amazon_mq
      - `EventSourceArn` patterns → dynamodb_streams, kinesis, sqs, amazon_msk
    - Implement SKU-level matching for instance types
    - Implement unmapped resource detection for AI-assisted mapping fallback
    - Cross-reference each resource against parity gaps using the mapping execution flow
    - Classify as blocked / impacted / safe / review_needed
    - Attach reason and remediation suggestion for blocked and impacted resources
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5_

  - [x] 5.5 Implement dependency analysis
    - Create `src/tools/impact_assessor/dependencies.py`
    - Analyze VPC peering connections referencing source region
    - Analyze replication configurations (RDS read replicas, S3 cross-region replication)
    - Detect IAM policies with region-specific ARNs referencing source region
    - Identify region-locked resources (AMIs, EBS snapshots, EBS volumes) requiring copy to target
    - Only execute when `include_dependencies=true`
    - _Requirements: 13.1, 13.2, 13.3_

  - [x] 5.6 Implement Migration Readiness Score calculation
    - Create `src/tools/impact_assessor/readiness.py`
    - Calculate score: `clamp(100 * (safe / total) - (30 * blocked / total) - (10 * impacted / total), 0, 100)`
    - _Requirements: 14.1, 14.2_

  - [x] 5.7 Implement large inventory handling
    - Add pagination and batch processing when inventory exceeds 500 resources
    - Produce summary (counts by classification, grouped by service) for AI Enrichment Layer
    - Full detailed resource list stored as appendix artifact
    - _Requirements: 21.1, 21.2, 21.3_

  - [x] 5.8 Assemble Impact Assessor entry point and register as MCP tool
    - Create `src/tools/impact_assessor/assessor.py` as the main entry point
    - Wire discovery → enrichment → classification → dependencies → readiness score → output assembly
    - If `parity_data` is omitted, automatically invoke Parity Analyzer first
    - Register `assess_migration_impact` tool with the MCP server using the schema from the design document
    - Verify tool appears in discovery and can be invoked end-to-end
    - _Requirements: 22.1, 22.2, 22.4_

  - [ ]* 5.9 Write property tests for Impact Assessor
    - **Property 15: Inventory filters are correctly applied**
    - **Validates: Requirements 11.6, 11.7, 11.8**
    - **Property 15a: Config check determines discovery method**
    - **Validates: Requirements 11.1, 11.2, 11.3**
    - **Property 15b: Discovery method output and coverage notice**
    - **Validates: Requirements 11.4, 11.5**
    - **Property 16: Resource classification is deterministic and correct**
    - **Validates: Requirements 12.1, 12.2, 12.3, 12.4, 12.5**
    - **Property 17: Migration readiness score is bounded and formula-consistent**
    - **Validates: Requirements 14.1, 14.2**
    - **Property 18: Region-specific ARNs in IAM policies are detected**
    - **Validates: Requirements 13.2**
    - **Property 19: Region-locked resources are identified**
    - **Validates: Requirements 13.3**
    - **Property 25: Large inventory pagination and summarization**
    - **Validates: Requirements 21.1, 21.2, 21.3**

  - [ ]* 5.10 Write unit tests for Impact Assessor
    - Test 3-tier discovery: Config enabled → "config-based", no coverage notice
    - Test 3-tier discovery: Config not enabled, Resource Explorer available → "resource-explorer", no coverage notice
    - Test 3-tier discovery: Neither available → "direct-api-fallback", coverage notice present
    - Test Resource Explorer API error → falls back to direct-api-fallback
    - Test Resource Explorer resource type normalization (ec2:instance → AWS::EC2::Instance)
    - Test Resource Explorer selective enrichment: only resources with feature/SKU gaps get describe calls
    - Test Config recorder status check fails → error returned
    - Test fallback path discovers all 56 resource types in the registry
    - Test fallback path combined with tag filters restricts results correctly
    - Test Level 1 mapping: Neptune resource → matches "Amazon Neptune" service gap → blocked
    - Test Level 1 mapping: prefix match catches "Amazon Neptune clusters Auto Scaling" gap
    - Test Level 2 mapping: apigatewayv2 resource → matches apigatewayv2 endpoint gap → blocked
    - Test Level 3 mapping: Lambda with SnapStart config → matches SnapStart feature gap → blocked
    - Test Level 3 mapping: Lambda ESM with SelfManagedEventSource → classified as self_managed_kafka
    - Test Level 3 mapping: Lambda ESM with DocumentDBEventSourceConfig → classified as documentdb
    - Test Level 3 mapping: Lambda ESM with Queues field → classified as amazon_mq
    - Test Level 3 mapping: Lambda ESM with kafka EventSourceArn → classified as amazon_msk
    - Test Level 3 mapping: ECS service with Fargate launch type → matches Fargate gap → blocked
    - Test Level 3 mapping: API Gateway v2 with ProtocolType=WEBSOCKET → matches WebSockets API gap
    - Test unmapped resource → included in unmapped_resources with candidate_gaps
    - Test classification: EC2 with available instance type → safe
    - Test classification: RDS cluster needing engine version change → impacted
    - Test readiness score = 100 when all safe, 0 when all blocked
    - Test dependency analysis with VPC peering across regions
    - Test inventory boundary: exactly 500 resources (no pagination), 501 triggers pagination
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5, 12.2, 12.3, 12.4, 14.1, 13.1, 21.1_

- [x] 6. Checkpoint - Impact Assessor complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 6a. Release-ready: Impact Assessor standalone MCP tool
  - [x] 6a.1 Register Impact Assessor as MCP tool alongside Parity Analyzer
    - Update `src/mcp_server/server.py` to register `assess_migration_impact` tool
    - Keep existing `analyze_service_parity` and `generate_parity_report` tools
    - Ensure tool discovery returns exactly 3 tools
    - Wire `assess_migration_impact` to auto-invoke Parity Analyzer when `parity_data` is omitted
    - _Requirements: 22.1, 22.2, 22.3, 22.4_

  - [x] 6a.2 Implement impact assessment report formatter
    - Create `src/tools/impact_assessor/report_formatter.py`
    - Accept classified resources and produce a structured markdown report with sections: Summary, Discovery Method, Blocked Resources, Impacted Resources, Safe Resources (count only), Unmapped Resources, Dependencies, Migration Readiness Score
    - Include resource-to-gap mapping details (which gap caused each classification)
    - Register a `generate_impact_report` MCP tool that takes `source_region`, `target_region`, runs the assessor, and returns formatted markdown
    - _Requirements: 12.5, 14.2_

  - [x] 6a.3 End-to-end MCP smoke test for Impact Assessor
    - Update `tests/test_mcp_e2e.py` with Impact Assessor tests
    - Test: discover tools, verify `assess_migration_impact` and `generate_impact_report` are listed
    - Test: invoke `assess_migration_impact` with mocked AWS responses, verify classified resources returned
    - Test: invoke with `parity_data` omitted, verify Parity Analyzer runs automatically
    - Test: invoke with invalid region code, verify structured MCP error
    - Test: invoke `generate_impact_report`, verify markdown output contains expected sections
    - _Requirements: 22.1, 22.3, 22.4, 22.5_

  - [x] 6a.4 Write scenario tests for Impact Assessor (mocked)
    - Create `tests/test_impact_scenario.py` with realistic mocked scenarios
    - Scenario 1: Account with Lambda functions using SnapStart + ESM with MSK → Lambda blocked (SnapStart gap), ESM blocked (MSK gap)
    - Scenario 2: Account with EC2 instances using p4d.24xlarge → blocked (SKU gap), suggest alternative
    - Scenario 3: Account with Neptune cluster → blocked (service-level gap)
    - Scenario 4: Account with standard EC2 + S3 + DynamoDB → all safe
    - Scenario 5: Account with API Gateway v2 WebSocket API → blocked (WebSockets API gap)
    - Scenario 6: Mixed account → verify readiness score calculation
    - Scenario 7: Unmapped resource (e.g., FSx OpenZFS) → appears in unmapped_resources with candidate_gaps
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5, 14.1_

  - [x] 6a.5 Update POWER.md and steering files for Phase 2
    - Update `POWER.md` to document `assess_migration_impact` and `generate_impact_report` tools
    - Create `steering/impact-assessment.md` with guidance on interpreting results, handling unmapped resources, understanding readiness score
    - Update `manifest.json` to list new tools
    - _Requirements: 22.7_

  - [x] 6a.6 Packaging and README update
    - Verify `python -m src` starts with all 4 tools (2 parity + 2 impact)
    - Update `README.md` with Impact Assessor usage examples, required IAM permissions, discovery method explanation
    - _Requirements: 22.6, 22.7_

- [x] 6b. Checkpoint - Impact Assessor release-ready
  - Ensure all tests pass (including e2e and scenario tests)
  - Verify `python -m src` starts cleanly with all tools
  - Ask the user to test with their Kiro setup using the parity-tester agent or a new impact-tester agent

- [x] 6c. Fix false-positive service-level gap matching from Layer 0 product names
  - [x] 6c.1 Refine service-level gap matching to distinguish core services from features/sub-products
    - Layer 0 (AWS Knowledge MCP Server) returns granular product names like "Lambda Code Scanning", "Amazon CloudWatch Logs Data Protection", "Amazon DynamoDB Accelerator", "Amazon ElastiCache Data tiering" as service-level gaps
    - The current `_check_service_level` prefix matching in `src/tools/impact_assessor/classifier.py` incorrectly matches these against ALL resources of the parent service (e.g., "Lambda Code Scanning" blocks all Lambda functions, not just those using Code Scanning)
    - Implement a distinction between "core service" gaps (e.g., "Amazon Neptune" — the whole service is unavailable) and "feature-as-product" gaps (e.g., "Lambda Code Scanning" — only a feature within Lambda)
    - Options: (a) maintain an allowlist of core service names that should trigger service-level blocking, (b) reclassify multi-word Layer 0 product names that contain a known service prefix as feature-level gaps during cross-validation merge, or (c) require exact match (not prefix) for service-level gap matching and move prefix matches to feature-level
    - Update `src/tools/parity_analyzer/cross_validation.py` or `src/tools/impact_assessor/classifier.py` accordingly
    - _Requirements: 12.1, 12.2_

  - [x] 6c.2 Add tests for refined service-level matching
    - Test: "Amazon Neptune" (core service gap) → blocks Neptune resources
    - Test: "Lambda Code Scanning" (feature-as-product) → does NOT block all Lambda functions
    - Test: "Amazon CloudWatch Logs Data Protection" → does NOT block all CloudWatch log groups
    - Test: "Amazon DynamoDB Accelerator" (DAX) → does NOT block all DynamoDB tables
    - Test: "Amazon ElastiCache Data tiering" → does NOT block all ElastiCache resources
    - Update existing scenario tests if classification behavior changes
    - _Requirements: 12.1, 12.2, 12.4_

- [x] 6d. Add AWS credential validation before tool execution
  - [x] 6d.1 Implement credential pre-check in Impact Assessor
    - Before resource discovery, call `sts:GetCallerIdentity` to validate that AWS credentials are present and valid
    - If credentials are invalid/expired/missing, return a clear error in the MCP response with: error type ("invalid_credentials"), a human-readable message ("AWS credentials are invalid or expired. Please refresh your credentials and try again."), and the account/identity info if partially available
    - Do NOT silently return 0 resources with 100% readiness — this is misleading
    - Include the validated account ID and identity ARN in the successful response output for transparency
    - _Requirements: 19.1, 19.2_

  - [x] 6d.2 Implement credential pre-check in Parity Analyzer (Layers 1, 3, 4)
    - Layer 0 (Knowledge MCP) and Layer 2 (botocore) don't need credentials — skip check for those
    - For Layers 1, 3, 4 that call AWS APIs: validate credentials before execution
    - If credentials are invalid, skip credential-dependent layers and include a notice in the output: `"credential_error": "AWS credentials are invalid. Only Layer 0 (Knowledge MCP) and Layer 2 (botocore) results are included."`
    - Still return Layer 0 + Layer 2 results (they work without credentials)
    - _Requirements: 19.1, 19.2_

  - [x] 6d.3 Add tests for credential validation
    - Test: Invalid credentials → Impact Assessor returns structured error, NOT empty results
    - Test: Invalid credentials → Parity Analyzer returns Layer 0 + Layer 2 results with credential_error notice
    - Test: Valid credentials → normal execution, account ID included in output
    - _Requirements: 19.1, 19.2_

- [ ] 7. ~~Phase 3: Cost Comparator engine and MCP tool~~ **DEFERRED — will be added in a future release**
  - _Requirements 1, 2, 3 are deferred. The v1 product launches without cost comparison._

  - [ ] 7.1 Implement source region cost retrieval
    - Create `src/tools/cost_comparator/retrieval.py`
    - Query Cost Explorer API (`ce:GetCostAndUsage`) grouped by service for source region and time period
    - Default time period to 30 days when not specified
    - Apply tag-based filters and service-level filters to the Cost Explorer request
    - Return descriptive error message on Cost Explorer API failure
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5_

  - [ ] 7.2 Implement pricing ratio calculation and cost projection
    - Create `src/tools/cost_comparator/pricing.py`
    - Retrieve pricing ratios from Pricing API for each service in both regions
    - Calculate projected target cost: `source_cost * pricing_ratio` rounded to 2 decimal places
    - Flag services with no target pricing data as `"pricing_unavailable"`
    - Track ratio source as `"pricing_api"` or `"estimated"` for each service
    - _Requirements: 2.1, 2.4, 2.7_

  - [ ] 7.3 Implement per-service cost comparison and totals
    - Create `src/tools/cost_comparator/comparison.py`
    - Produce per-service comparison: service name, source cost, target cost, delta ($), delta (%), ratio source
    - Include total row summing all services (excluding "pricing_unavailable")
    - Format all currency values in USD with 2 decimal places
    - _Requirements: 2.2, 2.3, 2.6, 2.7_

  - [ ] 7.4 Implement Reserved Instance and Savings Plan awareness
    - Create `src/tools/cost_comparator/commitments.py`
    - Identify region-locked Reserved Instances and Savings Plans in source region
    - Calculate remaining commitment value for non-transferable commitments
    - Include as separate section in cost comparison output
    - _Requirements: 3.1, 3.2, 3.3_

  - [ ] 7.5 Implement data transfer cost estimation
    - Add data transfer estimation logic to `src/tools/cost_comparator/comparison.py`
    - Include estimate only when `include_data_transfer=true`
    - _Requirements: 2.5_

  - [ ] 7.6 Assemble Cost Comparator entry point and register as MCP tool
    - Create `src/tools/cost_comparator/comparator.py` as the main entry point
    - Wire retrieval → pricing → comparison → commitments → data transfer → output assembly
    - Register `compare_region_costs` tool with the MCP server using the schema from the design document
    - Verify tool appears in discovery and can be invoked end-to-end
    - _Requirements: 22.1, 22.2, 22.4_

  - [ ]* 7.7 Write property tests for Cost Comparator
    - **Property 1: Cost retrieval filters are correctly applied**
    - **Validates: Requirements 1.3, 1.4**
    - **Property 2: Cost comparison output contains all required fields**
    - **Validates: Requirements 2.2, 2.4, 2.6**
    - **Property 3: Cost comparison totals are consistent with per-service data**
    - **Validates: Requirements 2.3, 2.7**
    - **Property 4: Projected target cost equals source cost times pricing ratio**
    - **Validates: Requirements 2.1**
    - **Property 5: Data transfer estimate presence matches flag**
    - **Validates: Requirements 2.5**
    - **Property 6: Region-locked commitments are identified and valued**
    - **Validates: Requirements 3.1, 3.2, 3.3**
    - **Property 7: Cost Explorer errors produce descriptive error messages**
    - **Validates: Requirements 1.5**

  - [ ]* 7.8 Write unit tests for Cost Comparator
    - Test default time period = 30 days
    - Test currency formatting to 2 decimal places
    - Test service with no target pricing → "pricing_unavailable", excluded from totals
    - Test zero-cost service handling (avoid division by zero in percentage)
    - _Requirements: 1.2, 2.6, 2.7_

- [ ] 8. ~~Checkpoint - Cost Comparator complete~~ **DEFERRED**

- [x] 9. Phase 3 (was Phase 4): Report Generator, AI Enrichment Layer, and Orchestrator
  - [x] 9.1 Implement AI Enrichment Layer
    - Create `src/ai/enrichment.py`
    - Generate plain-language explanations for parity gaps and resource impacts from deterministic outputs (cost explanations deferred until Cost Comparator is built)
    - Generate prioritized remediation recommendations with effort levels (Low/Medium/High)
    - Generate executive summary narrative (gap count by severity, readiness score, top actions — no cost delta until Cost Comparator is available)
    - Enforce constraint: AI SHALL NOT perform cost calculations or assert service availability
    - _Requirements: 17.1, 17.2, 17.3, 18.3_

  - [x] 9.2 Implement AI output validation
    - Create `src/ai/validation.py`
    - Validate all AI-generated text against source deterministic data before inclusion
    - Discard contradicting statements (e.g., AI says service available when Parity Analyzer found it unavailable)
    - Log discrepancies in validation log with timestamp, AI statement, source data reference, contradiction type, and action taken
    - _Requirements: 18.1, 18.2_

  - [x] 9.3 Implement Report Generator
    - Create `src/tools/report_generator/generator.py`
    - Produce consolidated report with sections: Executive Summary, Service Gap Analysis, Resource Impact, Recommendations, Migration Readiness
    - Cost Analysis section is omitted in v1 (no Cost Comparator data); the report gracefully handles `cost_data=None`
    - Implement `audience` parameter: `"executive"` (summary, readiness, top recommendations), `"technical"` (per-resource detail, remediation steps, confidence levels), `"both"` (all sections full detail)
    - Default audience to `"both"` when not specified
    - Display original deterministic data alongside AI-generated interpretation in each section
    - Include full detailed resource list as appendix for large inventories
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 17.4_

  - [x] 9.4 Register Report Generator as MCP tool
    - Register `generate_migration_report` tool with the MCP server using the schema from the design document
    - `cost_data` parameter remains optional (None by default) — report generates without it
    - Verify tool appears in discovery and can be invoked end-to-end
    - _Requirements: 22.1, 22.2, 22.4_

  - [x] 9.5 Implement Orchestrator
    - Create `src/orchestrator/orchestrator.py`
    - Parse natural language requests to determine which tools to invoke with appropriate parameters
    - Ask clarifying questions when source/target region or intent is ambiguous
    - Execute tools in dependency order: Parity Analyzer → Impact Assessor → AI Enrichment → Report (Cost Comparator step skipped in v1)
    - For subset requests, execute only requested tools and their dependencies
    - Reuse prior context for follow-up questions (e.g., "what if eu-west-1 instead?")
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 20.1, 20.2, 20.3_

  - [x] 9.6 Implement IAM permission pre-check
    - Create `src/utils/iam_check.py`
    - Validate required IAM permissions before tool execution using `iam:SimulatePrincipalPolicy` or dry-run calls
    - Return error listing specific missing permissions and the tool that requires them
    - Note: `ce:GetCostAndUsage` permission check deferred until Cost Comparator is built
    - _Requirements: 19.1, 19.2_

  - [ ]* 9.7 Write property tests for Report Generator and AI Enrichment
    - **Property 21: Consolidated report contains all required sections (excluding Cost Analysis in v1)**
    - **Validates: Requirements 16.1**
    - **Property 22: Deterministic data is displayed alongside AI interpretation**
    - **Validates: Requirements 17.4**
    - **Property 23: AI output contradiction detection and handling**
    - **Validates: Requirements 18.1, 18.2, 18.3**

  - [ ]* 9.8 Write property tests for Orchestrator
    - **Property 20: Execution order respects dependency DAG (Parity → Impact → AI → Report)**
    - **Validates: Requirements 15.1, 15.2, 15.3, 15.4**
    - **Property 24: IAM permission pre-check with specific error reporting**
    - **Validates: Requirements 19.1, 19.2**

  - [ ]* 9.9 Write unit tests for Report Generator, AI Enrichment, and Orchestrator
    - Test default audience = "both"
    - Test executive audience emphasizes summary sections
    - Test technical audience includes per-resource detail
    - Test AI states service available when Parity Analyzer found unavailable → discarded
    - Test validation log entry created for each discrepancy
    - Test full assessment: Parity → Impact → AI → Report (no Cost Comparator in v1)
    - Test parity-only request: only Parity executes
    - Test report with cost_data=None → Cost Analysis section omitted gracefully
    - _Requirements: 16.3, 16.4, 16.5, 18.1, 18.2, 15.1, 15.4, 19.2_

- [x] 10. Phase 3 Checkpoint - Report Generator, AI Enrichment, and Orchestrator complete
  - Ensure all tests pass, ask the user if questions arise.

- [x] 11. Final wiring and packaging
  - [x] 11.1 Create Kiro Power manifest and entry point
    - Create `manifest.json` with skill name, description, version, provided tools (Parity Analyzer, Impact Assessor, Report Generator — 3 tools), transport protocols, and installation instructions
    - Create CLI entry point (`__main__.py`) for running the MCP server via stdio
    - Create HTTP/SSE entry point for remote clients
    - _Requirements: 22.6, 22.7_

  - [ ]* 11.2 Write integration tests for end-to-end tool invocation
    - Test full assessment flow: MCP client → tool discovery → invoke Parity Analyzer → Impact Assessor → Report Generator in dependency order → consolidated report
    - Test partial assessment: invoke single tool via MCP
    - Test error propagation: invalid parameters → structured MCP error
    - _Requirements: 22.1, 22.3, 22.4, 22.5_

- [x] 12. Final checkpoint - All v1 tools integrated and packaged
  - Ensure all tests pass, ask the user if questions arise.
  - v1 ships with: Parity Analyzer, Impact Assessor, Report Generator (3 tools)
  - Cost Comparator deferred to future release

## Notes

- Tasks marked with `*` are optional and can be skipped for faster MVP
- Each phase delivers a working, release-ready MCP tool usable independently by Kiro or Claude Code
- Phase 1 (Parity Analyzer) includes a release-readiness step (4a) that isolates the server, adds a standalone report formatter, packaging, and e2e tests before moving to Phase 2
- **Cost Comparator (Tasks 7-8) is deferred** — Requirements 1-3 will be implemented in a future release. The v1 product ships with Parity Analyzer, Impact Assessor, and Report Generator (3 tools). The Report Generator gracefully handles `cost_data=None` by omitting the Cost Analysis section.
- Property-based tests use Hypothesis with minimum 100 iterations per property
- All AWS API calls use mocked responses in tests (boto3 stubber or moto)
- The 56 resource types for direct-api-fallback are fully enumerated in the design document
- Layer 0 (AWS Knowledge MCP Server) requires no AWS credentials or account; it is a free managed service at `https://knowledge-mcp.global.api.aws`
- Layer 0 failures are non-blocking — the analyzer falls back to Layers 1-3 when the Knowledge MCP Server is unreachable
