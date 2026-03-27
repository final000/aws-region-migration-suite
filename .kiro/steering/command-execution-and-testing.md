---
inclusion: always
---

# Command Execution & Testing Guidelines

## Timeout Discipline

- Cap all command executions (tests, builds, scripts) to a maximum of 3 minutes.
- If a command produces no output or progress within 2 minutes, kill it immediately and investigate.
- Never let a hanging process block the workflow — abort, diagnose, and retry with a different approach.

## Running Tests

- Always use `pytest` with a timeout flag: `pytest --timeout=120` (2-minute per-test ceiling).
- Run targeted tests first (`pytest tests/test_specific.py`) before full suite runs.
- For async tests, watch for event loop hangs — if a test stalls, it's likely an unawaited coroutine or missing mock.
- Prefer `pytest -x` (fail-fast) during development to catch issues early without burning time.

## Debugging Stalls

When a command hangs or takes too long:

1. Stop the process immediately — don't wait hoping it will finish.
2. Check for common causes:
   - Real AWS API calls leaking through mocks (missing `moto` decorators or patches).
   - Infinite loops or retry logic without backoff limits.
   - Network calls to unavailable endpoints (e.g., MCP servers, pricing APIs).
   - `asyncio.gather` waiting on a coroutine that never resolves.
3. Add targeted logging or run a smaller subset to isolate the problem.
4. Re-run with `--timeout=30` on the suspect test to confirm it's the culprit.

## General Execution Hygiene

- Never run long-lived processes (dev servers, watchers) via bash — suggest the user run those manually.
- For any shell command, set an explicit timeout (e.g., `timeout 180 pytest ...` on Linux/macOS).
- If a command fails twice with the same error, stop and rethink the approach rather than retrying blindly.
- Always check exit codes — a silent failure is worse than a loud one.
