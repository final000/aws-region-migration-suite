# Bugfix Requirements Document

## Introduction

The Resource Explorer discovery in the Impact Assessor uses the `resource-explorer-2:Search` API to inventory resources in a source region. This API has a hard cap of 1,000 results total, even when paginating with `NextToken`. Accounts with more than 1,000 resources receive an incomplete inventory, which leads to inaccurate migration readiness scores and potentially missed blocked or impacted resources. The fix is to replace the `Search` API with the `ListResources` API, which supports unlimited pagination and does not have the 1,000 result cap.

## Bug Analysis

### Current Behavior (Defect)

1.1 WHEN an AWS account has more than 1,000 resources in the source region THEN the system returns exactly 1,000 resources because the `resource-explorer-2:Search` API enforces a hard 1,000 result maximum regardless of pagination

1.2 WHEN the `_search_resources_sync` function paginates through all available `NextToken` pages THEN the system still caps at 1,000 total results because the `Search` API itself will not return more than 1,000 results across all pages

1.3 WHEN the incomplete 1,000-resource inventory is used for classification and readiness scoring THEN the system produces inaccurate migration readiness scores because resources beyond the 1,000 cap are silently omitted

### Expected Behavior (Correct)

2.1 WHEN an AWS account has more than 1,000 resources in the source region THEN the system SHALL discover all resources by using the `resource-explorer-2:ListResources` API which does not have the 1,000 result cap

2.2 WHEN the discovery function paginates through `ListResources` results THEN the system SHALL follow all `NextToken` pages until exhausted, returning the complete set of resources

2.3 WHEN the complete resource inventory is used for classification and readiness scoring THEN the system SHALL produce accurate migration readiness scores reflecting the full resource count

### Unchanged Behavior (Regression Prevention)

3.1 WHEN an AWS account has fewer than 1,000 resources THEN the system SHALL CONTINUE TO discover all resources and return correct results

3.2 WHEN tag filters, service filters, or exclude resource type filters are provided THEN the system SHALL CONTINUE TO apply those filters correctly to the discovery results

3.3 WHEN the Resource Explorer API returns an error (e.g., AccessDeniedException) THEN the system SHALL CONTINUE TO catch the error gracefully and return an empty resource list

3.4 WHEN resources are discovered THEN the system SHALL CONTINUE TO normalize resource types from Resource Explorer format to CloudFormation format (e.g., `ec2:instance` → `AWS::EC2::Instance`)

3.5 WHEN resources have tags in their properties THEN the system SHALL CONTINUE TO extract and include those tags in the discovered resource objects

3.6 WHEN the async entry point `discover_resources_via_explorer` is called THEN the system SHALL CONTINUE TO run the synchronous discovery in a thread executor and return `list[DiscoveredResource]`

3.7 WHEN the `build_search_query` function is called with region, tag, or service filters THEN the system SHALL CONTINUE TO produce a valid query/filter structure for the API call
