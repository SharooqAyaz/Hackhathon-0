"""Retry handler with exponential backoff for MCP API calls.

Usage:
    from retry_handler import with_retry, AllRetriesExhausted

    try:
        result = with_retry(
            lambda: create_invoice(partner, amount, desc),
            label="odoo_create_invoice",
        )
    except AllRetriesExhausted:
        # all 3 attempts failed — orchestrator quarantines the plan
        raise

Design notes:
- MCP server functions follow the convention of returning
  {"success": False, "error": "..."} on failure rather than raising.
  with_retry treats a "success": False result as a retryable failure.
- Exponential backoff schedule (base_delay=2.0 s):
    attempt 1 fails → wait 2 s
    attempt 2 fails → wait 4 s
    attempt 3 fails → raise AllRetriesExhausted
"""

import logging
import time
from typing import Any, Callable

logger = logging.getLogger("retry_handler")

_DEFAULT_MAX_ATTEMPTS = 3
_DEFAULT_BASE_DELAY = 2.0   # seconds; doubles each round: 2 → 4 → 8


class AllRetriesExhausted(Exception):
    """Raised when every retry attempt for an MCP call has failed."""


def with_retry(
    fn: Callable[[], Any],
    *,
    max_attempts: int = _DEFAULT_MAX_ATTEMPTS,
    base_delay: float = _DEFAULT_BASE_DELAY,
    label: str = "",
) -> Any:
    """Call *fn* up to *max_attempts* times with exponential backoff.

    *fn* is a zero-argument callable (use ``lambda`` to capture arguments).
    It may either:
      - raise an exception on failure, OR
      - return a dict with ``{"success": False, "error": "..."}`` (MCP pattern).

    In both cases the attempt is counted as failed and a retry is scheduled.

    Args:
        fn:           Zero-argument callable that performs the operation.
        max_attempts: Total attempts before giving up (default 3).
        base_delay:   Seconds to wait after the first failure; doubles each
                      subsequent round (2 s → 4 s → 8 s …).
        label:        Human-readable name used in log messages.

    Returns:
        The successful return value of *fn*.

    Raises:
        AllRetriesExhausted: If every attempt fails.
    """
    name = label or getattr(fn, "__name__", repr(fn))
    last_exc: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            result = fn()

            # Detect MCP-style {"success": False, "error": "..."} failures
            if isinstance(result, dict) and not result.get("success", True):
                error_msg = result.get("error", "MCP returned success=False")
                raise RuntimeError(f"MCP failure: {error_msg}")

            return result

        except Exception as exc:
            last_exc = exc
            if attempt < max_attempts:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    "[%s] Attempt %d/%d failed: %s — retrying in %.0fs",
                    name, attempt, max_attempts, exc, delay,
                )
                time.sleep(delay)
            else:
                logger.error(
                    "[%s] All %d attempts exhausted. Last error: %s",
                    name, max_attempts, exc,
                )

    raise AllRetriesExhausted(
        f"{name} failed after {max_attempts} attempt(s): {last_exc}"
    ) from last_exc


# ── CLI smoke-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    call_count = 0

    def _failing_then_ok():
        global call_count
        call_count += 1
        if call_count < 3:
            raise ConnectionError(f"Simulated connection error (attempt {call_count})")
        return {"success": True, "message": "Connected on attempt 3"}

    print("Test 1 - succeeds on 3rd attempt (base_delay=0 for speed):")
    try:
        res = with_retry(_failing_then_ok, base_delay=0, label="test_conn")
        print(f"  Result: {res}")
    except AllRetriesExhausted as e:
        print(f"  FAILED (unexpected): {e}")
        sys.exit(1)

    def _always_fail():
        raise ConnectionError("Odoo unreachable")

    print("\nTest 2 - always fails -> AllRetriesExhausted:")
    try:
        with_retry(_always_fail, base_delay=0, label="test_always_fail")
        print("  FAILED (should have raised)")
        sys.exit(1)
    except AllRetriesExhausted as e:
        print(f"  Correctly raised: {e}")

    def _mcp_fail():
        return {"success": False, "error": "API timeout"}

    print("\nTest 3 - MCP-style success=False -> AllRetriesExhausted:")
    try:
        with_retry(_mcp_fail, base_delay=0, label="test_mcp_fail")
        print("  FAILED (should have raised)")
        sys.exit(1)
    except AllRetriesExhausted as e:
        print(f"  Correctly raised: {e}")

    print("\nAll tests passed.")
