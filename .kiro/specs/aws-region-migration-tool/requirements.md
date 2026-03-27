# Requirements Document

## Introduction

The AWS Region Migration Assessment Suite is a set of integrated tools that help AWS customers evaluate the feasibility, cost impact, and service readiness of migrating workloads from one AWS region to another. The suite uses a hybrid architecture where deterministic engines handle all data retrieval, calculations, and comparisons, while AI handles natural language synthesis, recommendations, and report narratives. The v1 tools are: Region Service Parity Analyzer, Migration Impact Assessor, and Consolidated Report Generator. The Region Cost Comparator is planned for a future release. The suite exposes all tools via a Model Context Protocol (MCP) server, enabling any MCP-compatible AI agent (such as Kiro or Claude Code) to discover and invoke the tools programmatically. The tools are also packageable as agent skills for easy installation into AI-powered development environments.

## Glossary

- **Cost_Comparator**: _(Deferred to future release)_ The deterministic engine (Tool 1) that retrieves and compares AWS service costs between a source region and a target region using Cost Explorer and Pricing APIs.
- **Parity_Analyzer**: The deterministic engine (Tool 2) that compares AWS service, sub-service, feature, and SKU availability between two regions using a four-layer detection strategy.
- **Impact_Assessor**: The deterministic engine (Tool 3) that inventories resources in the source region and cross-references them against parity gaps to classify each resource as blocked, impacted, or safe.
- **Report_Generator**: The component (Tool 4) that combines outputs from the Parity_Analyzer and Impact_Assessor into a consolidated migration readiness report with AI-enriched narratives and recommendations. (Cost data integration will be added when Cost_Comparator is available.)
- **AI_Enrichment_Layer**: The AI-powered component that generates plain-language explanations, remediation recommendations, and executive summaries from deterministic tool outputs.
- **Orchestrator**: The AI agent that parses user intent, decides which tools to invoke and in what order, asks clarifying questions, and synthesizes the final report.
- **Source_Region**: The AWS region where workloads currently run.
- **Target_Region**: The AWS region to which workloads are being evaluated for migration.
- **Parity_Gap**: A service, sub-service, feature, or SKU that is available in the Source_Region but unavailable in the Target_Region.
- **Feature_Overrides_File**: A curated YAML file (`feature_overrides.yaml`) containing manually maintained entries for features whose availability cannot be detected via any AWS API.
- **Detection_Layer**: One of four automated strategies (SSM, botocore endpoints.json, service-specific API calls, Pricing API) used by the Parity_Analyzer to determine service availability.
- **Migration_Readiness_Score**: A numeric score (0–100) representing the overall readiness of a workload set to migrate from Source_Region to Target_Region.
- **Blocked_Resource**: A resource that cannot be migrated as-is because it depends on a service, feature, or SKU that is completely unavailable in the Target_Region.
- **Impacted_Resource**: A resource that can be migrated but requires configuration changes due to partial Parity_Gaps in the Target_Region.
- **Safe_Resource**: A resource that can be migrated without any changes.
- **Discovery_Method**: The strategy used by the Impact_Assessor to inventory resources — either "config-based" (using AWS Config API) or "direct-api-fallback" (using service-specific describe/list API calls when AWS Config is not enabled).
- **MCP_Server**: The Model Context Protocol server that exposes the suite's tools (Parity_Analyzer, Impact_Assessor, Report_Generator) as discoverable, invocable tools for MCP-compatible AI agents such as Kiro and Claude Code. (Cost_Comparator will be added in a future release.)

## Requirements

### Requirement 1: Region Cost Retrieval — **DEFERRED (future release)**

**User Story:** As a cloud finance analyst, I want to retrieve current AWS spending grouped by service for a given region and time period, so that I can establish a cost baseline for migration comparison.

_This requirement is deferred to a future release. The v1 product launches without cost comparison capabilities._

#### Acceptance Criteria

1. WHEN a Source_Region and a time period (in days) are provided, THE Cost_Comparator SHALL retrieve cost data from the AWS Cost Explorer API grouped by service for that region and time period.
2. THE Cost_Comparator SHALL default the time period to 30 days WHEN no time period is specified.
3. WHEN tag-based filters are provided, THE Cost_Comparator SHALL restrict cost retrieval to resources matching those tag key-value pairs.
4. WHEN service-level filters are provided, THE Cost_Comparator SHALL restrict cost retrieval to the specified services only.
5. IF the Cost Explorer API returns an error or is unreachable, THEN THE Cost_Comparator SHALL return a descriptive error message indicating the failure reason.

### Requirement 2: Region Cost Comparison — **DEFERRED (future release)**

**User Story:** As a cloud finance analyst, I want to compare AWS costs between a source and target region on a per-service basis, so that I can understand the financial impact of migrating.

_This requirement is deferred to a future release._

#### Acceptance Criteria

1. WHEN Source_Region and Target_Region are provided, THE Cost_Comparator SHALL calculate the projected cost in the Target_Region for each service by applying pricing ratios obtained from the AWS Pricing API.
2. THE Cost_Comparator SHALL produce a per-service comparison containing: service name, source region cost, target region cost, absolute delta in USD, and percentage delta.
3. THE Cost_Comparator SHALL include a total row summing all service costs for both regions with the aggregate delta and percentage.
4. THE Cost_Comparator SHALL indicate for each service whether the pricing ratio was sourced from the Pricing API or estimated.
5. WHEN the `include_data_transfer` flag is set to true, THE Cost_Comparator SHALL include estimated data transfer costs incurred during and after migration.
6. THE Cost_Comparator SHALL format all currency values in USD with two decimal places.
7. IF a service exists in the Source_Region but has no pricing data in the Target_Region, THEN THE Cost_Comparator SHALL flag that service as "pricing unavailable" and exclude it from the total calculation.

### Requirement 3: Reserved Instance and Savings Plan Awareness — **DEFERRED (future release)**

**User Story:** As a cloud finance analyst, I want the cost comparison to account for region-locked Reserved Instances and Savings Plans, so that I understand the true cost of migration including commitment losses.

_This requirement is deferred to a future release._

#### Acceptance Criteria

1. WHEN comparing costs between regions, THE Cost_Comparator SHALL identify Reserved Instances and Savings Plans that are locked to the Source_Region.
2. THE Cost_Comparator SHALL calculate the remaining commitment value of region-locked Reserved Instances and Savings Plans that cannot transfer to the Target_Region.
3. THE Cost_Comparator SHALL include the remaining commitment value as a separate line item in the cost comparison output.

### Requirement 4: Service-Level Parity Detection (Layer 1)

**User Story:** As a solutions architect, I want to know which AWS services are completely unavailable in the target region, so that I can identify fundamental blockers early.

#### Acceptance Criteria

1. WHEN Source_Region and Target_Region are provided, THE Parity_Analyzer SHALL query the AWS SSM Parameter Store to retrieve the list of available services in both regions.
2. THE Parity_Analyzer SHALL identify services present in the Source_Region but absent from the Target_Region and classify them as service-level gaps.
3. THE Parity_Analyzer SHALL label all service-level gap findings with a confidence indicator of "verified via live AWS API."

### Requirement 5: Sub-Service Parity Detection (Layer 2)

**User Story:** As a solutions architect, I want to detect sub-service API variants that are missing in the target region, so that I can identify gaps that are not visible at the service level.

#### Acceptance Criteria

1. WHEN Source_Region and Target_Region are provided, THE Parity_Analyzer SHALL parse the botocore `endpoints.json` file to enumerate sub-service API endpoints available in each region.
2. THE Parity_Analyzer SHALL identify sub-service endpoints present in the Source_Region but absent from the Target_Region and classify them as sub-service gaps.
3. THE Parity_Analyzer SHALL label all sub-service gap findings with a confidence indicator of "verified via live AWS API."

### Requirement 6: Feature-Level Parity Detection (Layer 3)

**User Story:** As a solutions architect, I want to detect specific features within a service that are unavailable in the target region even when the parent service exists, so that I can plan for feature-level workarounds.

#### Acceptance Criteria

1. WHEN Source_Region and Target_Region are provided, THE Parity_Analyzer SHALL execute service-specific API calls from a configurable registry of feature checks to probe feature availability in the Target_Region.
2. THE Parity_Analyzer SHALL identify features available in the Source_Region but unavailable in the Target_Region and classify them as feature-level gaps.
3. THE Parity_Analyzer SHALL consult the Feature_Overrides_File for features that cannot be detected via any AWS API.
4. THE Parity_Analyzer SHALL label API-detected feature gaps with a confidence indicator of "verified via live AWS API" and curated feature gaps with "curated data" along with the `last_verified` date.

### Requirement 7: SKU-Level Parity Detection (Layer 4)

**User Story:** As a solutions architect, I want to detect instance types and SKUs that are unavailable in the target region, so that I can plan compute and database resource changes.

#### Acceptance Criteria

1. WHEN Source_Region and Target_Region are provided, THE Parity_Analyzer SHALL query the AWS Pricing API to compare instance type and SKU availability between the two regions.
2. THE Parity_Analyzer SHALL identify instance types and SKUs available in the Source_Region but absent from the Target_Region and classify them as SKU-level gaps.
3. THE Parity_Analyzer SHALL label all SKU-level gap findings with a confidence indicator of "verified via live AWS API."

### Requirement 8: Parity Analysis Check Levels

**User Story:** As a solutions architect, I want to choose the depth of parity analysis (service, feature, or SKU), so that I can get fast results when I only need a high-level view or detailed results when planning migration.

#### Acceptance Criteria

1. WHEN the `check_level` parameter is set to "service", THE Parity_Analyzer SHALL execute only Layer 1 (SSM) detection.
2. WHEN the `check_level` parameter is set to "feature", THE Parity_Analyzer SHALL execute Layers 1 through 3 (SSM, botocore endpoints, service-specific API calls, and Feature_Overrides_File).
3. WHEN the `check_level` parameter is set to "sku", THE Parity_Analyzer SHALL execute all four detection layers.
4. THE Parity_Analyzer SHALL default the `check_level` to "feature" WHEN no value is specified.

### Requirement 9: Parity Analysis Service Filtering

**User Story:** As a solutions architect, I want to limit the parity analysis to specific services, so that I can focus on the services relevant to my workload.

#### Acceptance Criteria

1. WHEN a `services_filter` list is provided, THE Parity_Analyzer SHALL restrict parity analysis to only the specified services.
2. WHEN no `services_filter` is provided, THE Parity_Analyzer SHALL analyze all services available in the Source_Region.


### Requirement 10: Feature Overrides File Maintenance

**User Story:** As a platform engineer, I want the curated feature overrides file to be validated regularly, so that stale entries are flagged and the data remains accurate.

#### Acceptance Criteria

1. THE Parity_Analyzer SHALL read feature availability data from a `feature_overrides.yaml` file that follows a defined schema including `service`, `feature`, `available_regions`, `source_url`, and `last_verified` fields.
2. WHEN a feature entry in the Feature_Overrides_File has a `last_verified` date older than 30 days, THE Parity_Analyzer SHALL flag that entry as stale in the parity analysis output.
3. THE Feature_Overrides_File SHALL include a `metadata` section with `last_reviewed` and `next_review` dates.

### Requirement 11: Resource Inventory

**User Story:** As a migration engineer, I want to inventory all resources in the source region, so that I can understand the full scope of what needs to migrate.

#### Acceptance Criteria

1. WHEN a Source_Region is provided, THE Impact_Assessor SHALL first check whether AWS Config is enabled in the Source_Region by calling the AWS Config API (e.g., `config:DescribeConfigurationRecorderStatus`).
2. WHEN AWS Config is enabled in the Source_Region, THE Impact_Assessor SHALL discover resources using the AWS Config API and the Resource Groups Tagging API.
3. WHEN AWS Config is NOT enabled in the Source_Region, THE Impact_Assessor SHALL fall back to direct service-specific describe and list API calls (including but not limited to `ec2:DescribeInstances`, `rds:DescribeDBInstances`, `lambda:ListFunctions`, `ecs:ListClusters`, `s3:ListAllMyBuckets`) combined with the Resource Groups Tagging API.
4. THE Impact_Assessor SHALL include in its output a `discovery_method` field indicating whether "config-based" or "direct-api-fallback" was used for resource discovery.
5. WHEN the "direct-api-fallback" discovery method is used, THE Impact_Assessor SHALL include a coverage limitation notice stating that the fallback approach covers common resource types but may not cover all resource types that AWS Config tracks.
6. WHEN tag-based filters are provided, THE Impact_Assessor SHALL restrict the inventory to resources matching those tags.
7. WHEN service-level filters are provided, THE Impact_Assessor SHALL restrict the inventory to resources belonging to the specified services.
8. WHEN `exclude_resource_types` are provided, THE Impact_Assessor SHALL omit those resource types from the inventory.
9. THE Impact_Assessor SHALL retrieve detailed resource attributes (instance type, engine version, configuration) using service-specific describe APIs for each discovered resource.

### Requirement 12: Resource Impact Classification

**User Story:** As a migration engineer, I want each resource classified as blocked, impacted, or safe based on parity gaps, so that I can prioritize remediation work.

#### Acceptance Criteria

1. WHEN the resource inventory and parity gap data are available, THE Impact_Assessor SHALL cross-reference each resource against the Parity_Gaps to determine its migration status.
2. THE Impact_Assessor SHALL classify a resource as a Blocked_Resource when the resource depends on a service, feature, or SKU that is completely unavailable in the Target_Region.
3. THE Impact_Assessor SHALL classify a resource as an Impacted_Resource when the resource can migrate but requires configuration changes due to partial Parity_Gaps.
4. THE Impact_Assessor SHALL classify a resource as a Safe_Resource when no Parity_Gaps affect the resource.
5. THE Impact_Assessor SHALL provide a specific reason and a remediation suggestion for each Blocked_Resource and Impacted_Resource.

### Requirement 13: Resource Dependency Analysis

**User Story:** As a migration engineer, I want to understand cross-resource dependencies, so that I can identify cascading impacts where one blocked resource affects others.

#### Acceptance Criteria

1. WHEN the `include_dependencies` flag is set to true, THE Impact_Assessor SHALL analyze cross-resource dependencies including VPC peering, replication configurations, and IAM policy region references.
2. THE Impact_Assessor SHALL flag resources with IAM policies containing region-specific ARNs that reference the Source_Region.
3. THE Impact_Assessor SHALL identify region-locked resources (AMIs, snapshots, EBS volumes) that require copying to the Target_Region before migration.

### Requirement 14: Migration Readiness Score

**User Story:** As a migration program manager, I want a single numeric score representing migration readiness, so that I can quickly assess and communicate the overall feasibility.

#### Acceptance Criteria

1. WHEN the resource impact classification is complete, THE Impact_Assessor SHALL calculate a Migration_Readiness_Score from 0 to 100 based on the ratio of Safe_Resources to total resources, weighted by the severity of Blocked_Resources and Impacted_Resources.
2. THE Impact_Assessor SHALL include the Migration_Readiness_Score in its output.

### Requirement 15: Tool Execution Orchestration

**User Story:** As a user, I want the tools to execute in the correct dependency order with maximum parallelism, so that I get results as fast as possible.

#### Acceptance Criteria

1. WHEN a full migration assessment is requested, THE Orchestrator SHALL execute the Parity_Analyzer first, followed by the Impact_Assessor using the parity gap output. (Cost_Comparator execution is deferred to a future release; when available, it will run in parallel with the Parity_Analyzer.)
2. THE Orchestrator SHALL execute the Impact_Assessor (Tool 3) only after the Parity_Analyzer (Tool 2) has completed, using the parity gap output as input.
3. THE Orchestrator SHALL invoke the AI_Enrichment_Layer only after all deterministic tools have completed.
4. WHEN a user requests only a subset of tools (parity only, impact only), THE Orchestrator SHALL execute only the requested tools and their dependencies.

### Requirement 16: Consolidated Report Generation

**User Story:** As a migration program manager, I want a single consolidated report combining cost, parity, and impact findings, so that I can present a complete migration assessment to stakeholders.

#### Acceptance Criteria

1. WHEN parity data and impact data are available, THE Report_Generator SHALL produce a consolidated report containing: Executive Summary, Service Gap Analysis, Resource Impact, Recommendations, and Migration Readiness sections. (Cost Analysis section will be added when Cost_Comparator is available in a future release; the report gracefully handles `cost_data=None`.)
2. THE Report_Generator SHALL support an `audience` parameter with values "executive", "technical", or "both" to tailor the report detail level.
3. THE Report_Generator SHALL default the `audience` parameter to "both" WHEN no value is specified.
4. WHEN the audience is "executive", THE Report_Generator SHALL emphasize the summary, cost deltas, readiness score, and top-level recommendations.
5. WHEN the audience is "technical", THE Report_Generator SHALL include detailed per-resource impact data, specific remediation steps, and detection confidence levels.

### Requirement 17: AI Enrichment of Reports

**User Story:** As a migration program manager, I want plain-language explanations and actionable recommendations in the report, so that both technical and non-technical stakeholders can understand the findings.

#### Acceptance Criteria

1. THE AI_Enrichment_Layer SHALL generate plain-language explanations for parity gaps and resource impacts using the deterministic tool outputs as source data. (Cost delta explanations will be added when Cost_Comparator is available in a future release.)
2. THE AI_Enrichment_Layer SHALL generate prioritized remediation recommendations with estimated effort levels for each Blocked_Resource and Impacted_Resource.
3. THE AI_Enrichment_Layer SHALL generate an executive summary narrative covering number of gaps by severity, readiness score, and top recommended actions. (Total cost delta will be included when Cost_Comparator is available.)
4. THE Report_Generator SHALL display the original deterministic data alongside any AI-generated interpretation, so that users can verify AI outputs against source data.

### Requirement 18: AI Output Validation

**User Story:** As a user, I want assurance that AI-generated content does not contradict the deterministic data, so that I can trust the report findings.

#### Acceptance Criteria

1. THE AI_Enrichment_Layer SHALL validate all AI-generated text against the source deterministic data before including it in the report.
2. IF an AI-generated statement contradicts the deterministic data (e.g., states a service is available when the Parity_Analyzer found it unavailable), THEN THE AI_Enrichment_Layer SHALL discard the contradicting statement and flag the discrepancy in a validation log.
3. THE AI_Enrichment_Layer SHALL restrict its outputs to language synthesis and recommendations, and SHALL NOT perform cost calculations or assert service availability.

### Requirement 19: IAM Permission Validation

**User Story:** As a platform engineer, I want the suite to validate that required IAM permissions are in place before executing, so that I get clear error messages instead of partial failures.

#### Acceptance Criteria

1. WHEN a tool is invoked, THE Orchestrator SHALL verify that the required IAM permissions for that tool's AWS API calls are available.
2. IF required IAM permissions are missing, THEN THE Orchestrator SHALL return an error listing the specific missing permissions and the tool that requires them.

### Requirement 20: Natural Language Interface

**User Story:** As a user, I want to describe my migration assessment needs in natural language, so that I do not need to know the specific tool names or parameters.

#### Acceptance Criteria

1. WHEN a user provides a natural language request describing a migration assessment need, THE Orchestrator SHALL parse the intent and determine which tools to invoke with the appropriate parameters.
2. THE Orchestrator SHALL ask clarifying questions WHEN the user's request is ambiguous or missing required parameters (source region, target region).
3. WHEN a user asks a follow-up question (e.g., "what if I move to eu-west-1 instead?"), THE Orchestrator SHALL reuse prior context and re-execute only the affected tools with the updated parameters.

### Requirement 21: Large Inventory Handling

**User Story:** As a migration engineer working with large AWS accounts, I want the suite to handle accounts with thousands of resources without exceeding token limits or timing out, so that the assessment is complete and reliable.

#### Acceptance Criteria

1. WHEN the resource inventory exceeds 500 resources, THE Impact_Assessor SHALL paginate the inventory retrieval and process resources in batches.
2. THE Impact_Assessor SHALL summarize results at the tool layer (counts by classification, grouped by service) before passing data to the AI_Enrichment_Layer, so that token limits are not exceeded.
3. THE Report_Generator SHALL include the full detailed resource list as an appendix or downloadable artifact rather than inline in the AI-generated narrative.

### Requirement 22: MCP Server Integration

**User Story:** As a developer using an MCP-compatible AI agent (such as Kiro or Claude Code), I want the suite's tools exposed via a Model Context Protocol server, so that I can discover and invoke migration assessment tools directly from my AI-powered development environment.

#### Acceptance Criteria

1. THE MCP_Server SHALL expose the Parity_Analyzer, Impact_Assessor, and Report_Generator as individual MCP tools following the Model Context Protocol specification. (Cost_Comparator will be added in a future release.)
2. THE MCP_Server SHALL register each tool with a machine-readable schema containing the tool name, description, input parameters (with types and constraints), and return type.
3. WHEN an MCP-compatible client sends a tool discovery request, THE MCP_Server SHALL return the list of all available tools with their schemas.
4. WHEN an MCP-compatible client sends a tool invocation request with valid parameters, THE MCP_Server SHALL execute the requested tool and return the result in the MCP response format.
5. IF an MCP-compatible client sends a tool invocation request with invalid or missing parameters, THEN THE MCP_Server SHALL return a structured error response containing the validation failure details.
6. THE MCP_Server SHALL support the standard MCP transport protocols (stdio and HTTP with Server-Sent Events) for client-server communication.
7. THE MCP_Server SHALL be packageable as an agent skill (e.g., Kiro Power) with a manifest file describing the skill name, description, provided tools, and installation instructions.
8. WHEN the MCP_Server receives concurrent tool invocation requests, THE MCP_Server SHALL handle each request independently without blocking other requests.
