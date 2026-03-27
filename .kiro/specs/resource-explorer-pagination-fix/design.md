# Resource Explorer Pagination Fix — Bugfix Design

## Overview

The `_search_resources_sync` function in `src/tools/impact_assessor/resource_explorer_discovery.py` uses the `resource-explorer-2:Search` API to discover resources. This API has a hard cap of 1,000 results total, even across paginated requests. Accounts with more than 1,000 resources receive a silently truncated inventory, leading to inaccurate migration readiness assessments.

The fix replaces the `Search` API call with `ListResources`, which supports unlimited pagination. The `build_search_query` function is updated to produce a `Filters` parameter (array of filter objects) instead of a `QueryString`. All other logic (normalization, tag extraction, async wrapper, error handling) remains unchanged.

## Glossary

- **Bug_Condition (C)**: The account has more than 1,000 resources in the source region, causing the `Search` API to silently truncate results at 1,000
- **Property (P)**: The discovery function returns the complete set of resources by using `ListResources` which has no result cap
- **Preservation**: All existing behaviors (filtering, normalization, tag extraction, error handling, async wrapper) must remain unchanged
- **`_search_resources_sync`**: The synchronous function in `resource_explorer_discovery.py` that paginates the Resource Explorer API and returns `list[DiscoveredResource]`
- **`build_search_query`**: The function that constructs query/filter parameters from region, tag, and service filter inputs
- **`ListResources`**: The replacement API (`resource-explorer-2:ListResources`) that uses `Filters` parameter instead of `QueryString` and has no 1,000 result cap

## Bug Details

### Bug Condition

The bug manifests when an AWS account has more than 1,000 resources in the source region. The `_search_resources_sync` function correctly paginates via `NextToken`, but the underlying `resource-explorer-2:Search` API enforces a hard 1,000 result maximum across all pages. Resources beyond this cap are silently dropped.

**Formal Specification:**
```
FUNCTION isBugCondition(input)
  INPUT: input of type { region: string, totalResourceCount: int }
  OUTPUT: boolean

  RETURN input.totalResourceCount > 1000
         AND apiUsed == "resource-explorer-2:Search"
         AND resultCount < input.totalResourceCount
END FUNCTION
```

### Examples

- Account with 1,500 EC2 instances, Lambda functions, and S3 buckets in `ap-southeast-1`: `Search` returns exactly 1,000 resources, 500 are silently omitted → migration readiness score is inaccurate
- Account with 3,000 resources across 20 services: `Search` returns 1,000, missing 2,000 resources → entire services may be absent from the inventory
- Account with 999 resources: `Search` returns all 999 → no bug, works correctly
- Account with exactly 1,000 resources: `Search` returns all 1,000 → borderline case, works correctly

## Expected Behavior

### Preservation Requirements

**Unchanged Behaviors:**
- Resource type normalization from Resource Explorer format to CloudFormation format (e.g., `ec2:instance` → `AWS::EC2::Instance`) must continue to work identically
- Tag extraction from resource properties must continue to produce the same `dict[str, str]` output
- The `exclude_resource_types` filter must continue to filter out resources by both RE and CFN format types
- API errors (`ClientError`, `BotoCoreError`) must continue to be caught gracefully, returning an empty list
- The `discover_resources_via_explorer` async wrapper must continue to run the sync function via `loop.run_in_executor`
- Logging behavior (info on start/completion, error on failure) must remain unchanged
- The `DiscoveredResource` objects returned must have the same fields populated (resource_id=ARN, resource_type=CFN format, service, region, tags, attributes)

**Scope:**
All inputs that do NOT involve the 1,000 result cap should be completely unaffected by this fix. This includes:
- Accounts with fewer than 1,000 resources
- All filter combinations (tag, service, exclude)
- All resource type normalization paths
- All error handling paths

## Hypothesized Root Cause

Based on the bug description, the root cause is straightforward:

1. **Wrong API Choice**: The `_search_resources_sync` function calls `resource-explorer-2:Search` which has a documented hard cap of 1,000 results. The `ListResources` API does not have this cap and supports full pagination.

2. **Query Parameter Format Mismatch**: `Search` uses `QueryString` (a single string like `"region:us-east-1 service:ec2"`), while `ListResources` uses `Filters` (an array of filter objects with `FilterString` fields). The `build_search_query` function currently returns a query string, but needs to return a `Filters` list for `ListResources`.

3. **No Detection of Truncation**: The current code has no way to detect that results were truncated at 1,000 because the `Search` API simply stops returning `NextToken` after the cap is reached, making the truncation invisible.

## Correctness Properties

Property 1: Bug Condition - Complete Resource Discovery Beyond 1,000

_For any_ input where the account has more than 1,000 resources in the source region (isBugCondition returns true), the fixed `_search_resources_sync` function SHALL return all resources by using the `resource-explorer-2:ListResources` API and following all `NextToken` pages until exhausted, with no artificial result cap.

**Validates: Requirements 2.1, 2.2**

Property 2: Preservation - Consistent Results for Sub-1,000 Accounts

_For any_ input where the account has 1,000 or fewer resources (isBugCondition returns false), the fixed function SHALL produce the same `list[DiscoveredResource]` as the original function, preserving identical resource_id, resource_type, service, region, and tags for each discovered resource.

**Validates: Requirements 3.1, 3.2, 3.4, 3.5, 3.6**

Property 3: Preservation - Filter Behavior

_For any_ combination of tag_filters, service_filters, and exclude_resource_types inputs, the fixed `build_search_query` function SHALL produce a `Filters` list that, when passed to `ListResources`, returns the same filtered resource set as the equivalent `QueryString` passed to `Search`.

**Validates: Requirements 3.2, 3.7**

Property 4: Preservation - Error Handling

_For any_ API error (ClientError, BotoCoreError) raised during the `ListResources` call, the fixed function SHALL catch the error, log it, and return an empty list, exactly as the original function does for `Search` errors.

**Validates: Requirements 3.3**

## Fix Implementation

### Changes Required

Assuming our root cause analysis is correct:

**File**: `src/tools/impact_assessor/resource_explorer_discovery.py`

**Function**: `build_search_query`

**Specific Changes**:
1. **Return type change**: Change return type from `str` to `list[dict[str, str]]` (a list of filter objects)
2. **Filter format**: Each filter becomes `{"FilterString": "region:us-east-1"}` instead of a concatenated query string
3. **Wildcard handling**: When no filters are provided, return an empty list `[]` instead of `"*"` (ListResources with no Filters returns all resources)
4. **Region filter**: `region:us-east-1` becomes `{"FilterString": "region:us-east-1"}`
5. **Tag filters**: `tag.key:Env tag.value:prod` becomes `{"FilterString": "tag.key:Env"}, {"FilterString": "tag.value:prod"}`
6. **Service filters**: `service:ec2` becomes `{"FilterString": "service:ec2"}`

**Function**: `_search_resources_sync`

**Specific Changes**:
1. **API call**: Replace `client.search(**kwargs)` with `client.list_resources(**kwargs)`
2. **Parameter name**: Replace `QueryString` key in kwargs with `Filters` key
3. **Filter value**: Pass the list of filter dicts from `build_search_query` instead of a query string
4. **Response structure**: `ListResources` returns `Resources` array with the same structure (Arn, ResourceType, Region, Properties), so the response parsing logic remains unchanged

**Function**: `discover_resources_via_explorer`

**Specific Changes**:
1. **Variable name**: Rename `query` variable to `filters` for clarity
2. **Log message**: Update log message to reflect `filters=` instead of `query=`

**Module docstring**:
1. Update the module docstring to reference `ListResources` instead of `Search`

## Testing Strategy

### Validation Approach

The testing strategy follows a two-phase approach: first, surface counterexamples that demonstrate the bug on unfixed code, then verify the fix works correctly and preserves existing behavior.

### Exploratory Bug Condition Checking

**Goal**: Surface counterexamples that demonstrate the bug BEFORE implementing the fix. Confirm or refute the root cause analysis. If we refute, we will need to re-hypothesize.

**Test Plan**: Write tests that stub the `Search` API to return >1,000 resources across multiple pages and verify that the function truncates at 1,000. Run these tests on the UNFIXED code to observe the truncation behavior.

**Test Cases**:
1. **Truncation Test**: Stub `Search` to simulate 1,500 resources across pages — verify only 1,000 are returned (will demonstrate bug on unfixed code)
2. **Silent Drop Test**: Stub `Search` with 2,000 resources — verify `NextToken` stops being returned after 1,000 results (will demonstrate bug on unfixed code)
3. **Boundary Test**: Stub `Search` with exactly 1,000 resources — verify all 1,000 are returned (borderline case)

**Expected Counterexamples**:
- `_search_resources_sync` returns exactly 1,000 resources when the account has more
- The `Search` API stops providing `NextToken` after the 1,000 result cap is reached

### Fix Checking

**Goal**: Verify that for all inputs where the bug condition holds, the fixed function produces the expected behavior.

**Pseudocode:**
```
FOR ALL input WHERE isBugCondition(input) DO
  result := _search_resources_sync_fixed(input.region, filters)
  ASSERT len(result) == input.totalResourceCount
  ASSERT all resources have valid resource_type, service, region, tags
END FOR
```

### Preservation Checking

**Goal**: Verify that for all inputs where the bug condition does NOT hold, the fixed function produces the same result as the original function.

**Pseudocode:**
```
FOR ALL input WHERE NOT isBugCondition(input) DO
  ASSERT _search_resources_sync_fixed(input) == _search_resources_sync_original(input)
END FOR
```

**Testing Approach**: Property-based testing is recommended for preservation checking because:
- It generates many combinations of filter inputs (tags, services, excludes) automatically
- It catches edge cases in the filter format conversion that manual tests might miss
- It provides strong guarantees that the `Filters` parameter produces equivalent results to `QueryString`

**Test Plan**: Observe behavior on UNFIXED code first for filter combinations and small resource sets, then write property-based tests capturing that behavior.

**Test Cases**:
1. **Filter Equivalence**: For random tag/service filter combinations, verify `build_search_query` produces valid `Filters` list with correct `FilterString` values
2. **Small Account Preservation**: For accounts with <1,000 resources, verify the fixed function returns identical `DiscoveredResource` objects
3. **Normalization Preservation**: For random resource type strings, verify `normalize_resource_type` returns the same CFN type before and after the fix
4. **Error Handling Preservation**: Verify `ClientError` and `BotoCoreError` still result in empty list return

### Unit Tests

- Test `build_search_query` returns correct `Filters` list for each filter type (region, tag, service, combined, empty)
- Test `_search_resources_sync` calls `list_resources` instead of `search`
- Test pagination with `NextToken` works correctly with `ListResources`
- Test `exclude_resource_types` filtering still works
- Test error handling catches `ClientError` and `BotoCoreError`

### Property-Based Tests

- Generate random filter combinations (tags with arbitrary keys/values, service lists, exclude lists) and verify `build_search_query` produces valid `Filters` format
- Generate random resource counts (1 to 5,000) across multiple pages and verify all resources are returned
- Generate random resource type strings and verify normalization is unchanged

### Integration Tests

- Test full `discover_resources_via_explorer` async flow with stubbed `ListResources` returning >1,000 resources
- Test that the async wrapper correctly passes filters through to the sync function
- Test end-to-end with tag and service filters producing correct filtered results
