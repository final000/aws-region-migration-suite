# Implementation Plan

- [x] 1. Write bug condition exploration test
  - **Property 1: Bug Condition** - Search API 1,000 Result Cap Truncation
  - **CRITICAL**: This test MUST FAIL on unfixed code - failure confirms the bug exists
  - **DO NOT attempt to fix the test or the code when it fails**
  - **NOTE**: This test encodes the expected behavior - it will validate the fix when it passes after implementation
  - **GOAL**: Surface counterexamples that demonstrate the Search API silently truncates results at 1,000
  - **Scoped PBT Approach**: Stub `client.search()` to simulate >1,000 resources; the Search API stops returning NextToken after 1,000 results regardless of total count
  - Test that `_search_resources_sync` with a stubbed Search API returning 1,500 resources only yields 1,000 (demonstrates bug on unfixed code)
  - The test assertions should match Expected Behavior: after fix, `list_resources` returns all 1,500 resources
  - Run test on UNFIXED code
  - **EXPECTED OUTCOME**: Test FAILS (this is correct - it proves the bug exists because Search caps at 1,000)
  - Document counterexamples found to understand root cause
  - Mark task complete when test is written, run, and failure is documented
  - _Requirements: 1.1, 1.2, 2.1, 2.2_

- [x] 2. Write preservation property tests (BEFORE implementing fix)
  - **Property 2: Preservation** - Filter Behavior, Normalization, Error Handling, and Tag Extraction
  - **IMPORTANT**: Follow observation-first methodology
  - Observe: `build_search_query()` with no filters returns `"*"` on unfixed code
  - Observe: `build_search_query(tag_filters={"Env": "prod"})` contains `tag.key:Env` and `tag.value:prod`
  - Observe: `build_search_query(service_filters=["ec2"])` contains `service:ec2`
  - Observe: `normalize_resource_type("ec2:instance")` returns `"AWS::EC2::Instance"`
  - Observe: API errors (ClientError, BotoCoreError) return empty list
  - Observe: Tags are extracted correctly from resource properties
  - Write property-based tests using hypothesis for filter combinations: for all tag/service filter inputs, `build_search_query` produces valid filter structure
  - Write property-based test: for all known resource types, normalization is consistent
  - Verify tests pass on UNFIXED code
  - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.7_

- [x] 3. Fix for Search API 1,000 result cap - replace with ListResources API

  - [x] 3.1 Implement the fix
    - Update `build_search_query` return type from `str` to `list[dict[str, str]]` (Filters format)
    - Each filter becomes `{"FilterString": "region:us-east-1"}` instead of concatenated query string
    - Empty filters returns `[]` instead of `"*"`
    - Update `_search_resources_sync` to call `client.list_resources()` instead of `client.search()`
    - Replace `QueryString` parameter with `Filters` parameter in kwargs
    - Rename `query_string` parameter to `filters` (type `list[dict[str, str]]`)
    - Update `discover_resources_via_explorer` variable name from `query` to `filters` and log message
    - Update module docstring to reference `ListResources` instead of `Search`
    - _Bug_Condition: isBugCondition(input) where totalResourceCount > 1000 AND apiUsed == Search_
    - _Expected_Behavior: list_resources returns all resources with no 1,000 cap_
    - _Preservation: All filter, normalization, tag extraction, error handling behavior unchanged_
    - _Requirements: 1.1, 1.2, 1.3, 2.1, 2.2, 2.3, 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7_

  - [x] 3.2 Verify bug condition exploration test now passes
    - **Property 1: Expected Behavior** - Search API 1,000 Result Cap Truncation
    - **IMPORTANT**: Re-run the SAME test from task 1 - do NOT write a new test
    - The test from task 1 encodes the expected behavior
    - When this test passes, it confirms the expected behavior is satisfied
    - Run bug condition exploration test from step 1
    - **EXPECTED OUTCOME**: Test PASSES (confirms bug is fixed)
    - _Requirements: 2.1, 2.2_

  - [x] 3.3 Verify preservation tests still pass
    - **Property 2: Preservation** - Filter Behavior, Normalization, Error Handling, and Tag Extraction
    - **IMPORTANT**: Re-run the SAME tests from task 2 - do NOT write new tests
    - Run preservation property tests from step 2
    - **EXPECTED OUTCOME**: Tests PASS (confirms no regressions)
    - Confirm all tests still pass after fix (no regressions)

  - [x] 3.4 Update existing tests to use list_resources instead of search
    - Update `TestSearchResourcesSync._make_stubbed_search` to stub `list_resources` instead of `search`
    - Update `TestSearchResourcesSync.test_exclude_resource_types` stubber to use `list_resources`
    - Update `TestSearchResourcesSync.test_exclude_cfn_format` stubber to use `list_resources`
    - Update `TestSearchResourcesSync.test_api_error_returns_empty` stubber to use `list_resources`
    - Update `TestDiscoverResourcesViaExplorer` async tests to stub `list_resources` instead of `search`
    - Update `TestBuildSearchQuery` assertions to check for `list[dict]` Filters format instead of query strings
    - _Requirements: 3.1, 3.2, 3.3, 3.4, 3.5, 3.6, 3.7_

- [x] 4. Checkpoint - Ensure all tests pass
  - Run full test suite for resource explorer discovery
  - Ensure all tests pass, ask the user if questions arise
