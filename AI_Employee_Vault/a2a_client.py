"""
a2a_client.py — Agent-to-Agent HTTP Client with File Fallback

Provides send_signal() that implements the two-tier delivery protocol:

  Tier 1 (real-time): HTTP POST to A2A_TARGET_URL, if configured and reachable.
  Tier 2 (reliable) : Write JSON file to Signals/ — always done as audit record.

Priority controls which tier is attempted first (urgent skips the
availability cache; normal tolerates the latency of the file sync path).

Configuration (from .env.a2a or environment)
--------------------------------------------
    A2A_API_KEY        Shared secret matching the server's key (REQUIRED)
    A2A_TARGET_URL     URL of the target agent's A2A server
                       e.g. http://127.0.0.1:5001  (local demo)
                            https://yourdomain.com/a2a  (cloud→local via Nginx)
    A2A_TIMEOUT_SECONDS HTTP call timeout (default: 5)

Usage
-----
    from a2a_client import send_signal

    result = send_signal(
        task_id      = "abc12345",
        signal_type  = "handoff_ready",
        source_agent = "cloud",
        target_agent = "local",
        payload      = {"file": "Updates/LOCAL_HANDOFF_abc12345.md"},
        priority     = "urgent",   # tries A2A first even if health cache is cold
    )
    # result: {"success": True, "method": "a2a"} or {"method": "file"} or error
"""

import json
import logging
import os
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import SIGNALS_DIR, BASE_DIR
from logger import log_action

logger = logging.getLogger(__name__)

ACTOR = "a2a_client"

# ── Load .env.a2a ─────────────────────────────────────────────────────────────

_ENV_FILE = BASE_DIR / ".env.a2a"


def _load_env_file(path: Path = _ENV_FILE) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()

A2A_API_KEY    = os.environ.get("A2A_API_KEY", "")
A2A_TARGET_URL = os.environ.get("A2A_TARGET_URL", "").rstrip("/")
A2A_TIMEOUT    = float(os.environ.get("A2A_TIMEOUT_SECONDS", "5"))

# Simple in-process cache: True/False/None (None = unchecked)
_server_available: "bool | None" = None


# ── Public interface ──────────────────────────────────────────────────────────

def is_configured() -> bool:
    """Return True if A2A_API_KEY and A2A_TARGET_URL are both set."""
    return bool(A2A_API_KEY and A2A_TARGET_URL)


def is_available(url: "str | None" = None, timeout: float = 1.0) -> bool:
    """Check if the A2A server is reachable via its /health endpoint.

    Uses a short timeout so callers are not blocked in the hot path.
    Result is cached in-process to avoid repeated health checks.

    Args:
        url:     Override the configured A2A_TARGET_URL (optional).
        timeout: HTTP timeout in seconds (default: 1.0).

    Returns:
        True if /health returns HTTP 200, False otherwise.
    """
    global _server_available

    target = (url or A2A_TARGET_URL).rstrip("/")
    if not target:
        return False

    try:
        with urllib.request.urlopen(f"{target}/health", timeout=timeout) as resp:
            available = resp.status == 200
    except Exception:
        available = False

    _server_available = available
    return available


def send_signal(
    task_id: str,
    signal_type: str,
    source_agent: str = "cloud",
    target_agent: str = "local",
    payload: "dict | None" = None,
    priority: str = "normal",
    force_file: bool = False,
) -> dict:
    """Send an A2A signal with automatic file fallback.

    Delivery logic
    --------------
    1. If force_file=True or A2A not configured → file only.
    2. If priority="urgent" → always attempt HTTP (skip cache).
    3. If priority="normal" → attempt HTTP only if server known available.
    4. File is written in ALL cases as the authoritative audit record.
    5. Failures in HTTP are logged and silenced; file delivery is the guarantee.

    Args:
        task_id:      Unique task identifier.
        signal_type:  Signal type string, e.g. "handoff_ready", "urgent_alert".
        source_agent: Sending agent name (default "cloud").
        target_agent: Intended recipient agent (default "local").
        payload:      Additional data to include in the signal.
        priority:     "normal" or "urgent" — urgent always tries HTTP first.
        force_file:   If True, skip HTTP and use file only.

    Returns:
        dict with keys:
            success  (bool)
            method   ("a2a" | "file" | "both")
            error    (str, only on total failure)
    """
    payload = payload or {}
    a2a_ok  = False

    # ── Step 1: Always write the file (audit + reliable delivery) ─────────────
    file_ok = _file_signal(
        task_id=task_id,
        signal_type=signal_type,
        source_agent=source_agent,
        target_agent=target_agent,
        payload=payload,
        priority=priority,
    )

    if force_file or not is_configured():
        _log(task_id, signal_type, "file", priority)
        return {"success": file_ok, "method": "file"}

    # ── Step 2: Attempt HTTP (best-effort, real-time) ─────────────────────────
    should_try_http = (
        priority == "urgent"          # always for urgent
        or _server_available is True  # cached as available
        or _server_available is None  # unchecked yet — try once
    )

    if should_try_http:
        a2a_ok = _http_send(
            task_id=task_id,
            signal_type=signal_type,
            source_agent=source_agent,
            target_agent=target_agent,
            payload=payload,
            priority=priority,
        )

    method = "both" if (a2a_ok and file_ok) else ("a2a" if a2a_ok else "file")
    _log(task_id, signal_type, method, priority)

    if not a2a_ok and priority == "urgent":
        logger.warning(
            "[A2A] Urgent signal %s for task %s fell back to file-only delivery. "
            "A2A server may be unreachable at %s",
            signal_type, task_id, A2A_TARGET_URL,
        )

    return {"success": file_ok or a2a_ok, "method": method}


# ── Internal helpers ──────────────────────────────────────────────────────────

def _http_send(
    task_id: str,
    signal_type: str,
    source_agent: str,
    target_agent: str,
    payload: dict,
    priority: str,
) -> bool:
    """POST the signal to A2A_TARGET_URL/signal. Returns True on success."""
    global _server_available

    body = json.dumps({
        "task_id":      task_id,
        "type":         signal_type,
        "source_agent": source_agent,
        "target_agent": target_agent,
        "priority":     priority,
        "payload":      payload,
        "sent_at":      datetime.now(timezone.utc).isoformat(),
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{A2A_TARGET_URL}/signal",
        data=body,
        headers={
            "Content-Type":  "application/json",
            "Authorization": f"Bearer {A2A_API_KEY}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=A2A_TIMEOUT) as resp:
            ok = resp.status in (200, 201)
            _server_available = ok
            if ok:
                logger.info(
                    "[A2A] HTTP signal sent: type=%s task=%s -> %s",
                    signal_type, task_id, A2A_TARGET_URL,
                )
            return ok

    except urllib.error.HTTPError as exc:
        logger.warning(
            "[A2A] HTTP signal failed: HTTP %d for task %s (%s)",
            exc.code, task_id, signal_type,
        )
        _server_available = False
        return False

    except Exception as exc:
        logger.warning(
            "[A2A] HTTP signal unavailable for task %s: %s — using file fallback",
            task_id, exc,
        )
        _server_available = False
        return False


def _file_signal(
    task_id: str,
    signal_type: str,
    source_agent: str,
    target_agent: str,
    payload: dict,
    priority: str,
) -> bool:
    """Write a JSON signal file to Signals/ as the reliable delivery path."""
    SIGNALS_DIR.mkdir(parents=True, exist_ok=True)

    ts       = datetime.now(timezone.utc).isoformat()
    ts_short = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    # Use conventional HANDOFF_ name for handoff_ready signals (backward compat)
    if signal_type == "handoff_ready":
        fname = f"HANDOFF_{task_id}.json"
    else:
        fname = f"A2A_{ts_short}_{task_id}_{signal_type}.json"

    signal = {
        "type":         signal_type,
        "task_id":      task_id,
        "source_agent": source_agent,
        "target_agent": target_agent,
        "priority":     priority,
        "payload":      payload,
        "timestamp":    ts,
        "delivery":     "file",
    }

    try:
        path = SIGNALS_DIR / fname
        path.write_text(json.dumps(signal, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.debug("[A2A] File signal written: %s", path.name)
        return True
    except Exception as exc:
        logger.error("[A2A] Could not write file signal: %s", exc)
        return False


def _log(task_id: str, signal_type: str, method: str, priority: str) -> None:
    """Write an audit log entry for the signal delivery."""
    try:
        log_action(
            f"a2a_send_{signal_type}",
            "success",
            task_id,
            f"[A2A] {signal_type} delivered via {method}"
            + (" [URGENT]" if priority == "urgent" else ""),
            actor=ACTOR,
        )
    except Exception:
        pass  # never let logging break the hot path


# ── Convenience wrapper for backward-compatible handoff signals ───────────────

def send_handoff_signal(
    task_id: str,
    handoff_file: str,
    source_agent: str = "cloud",
    target_agent: str = "local",
    urgent: bool = False,
) -> dict:
    """Send a handoff_ready signal (convenience wrapper).

    Compatible with claim_by_move.write_handoff_signal() semantics.
    """
    return send_signal(
        task_id=task_id,
        signal_type="handoff_ready",
        source_agent=source_agent,
        target_agent=target_agent,
        payload={"file": handoff_file},
        priority="urgent" if urgent else "normal",
    )


# ── CLI smoke test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s")

    parser = argparse.ArgumentParser(description="A2A client smoke test")
    parser.add_argument("--task-id", default="test_client_smoketest")
    parser.add_argument("--type",    default="health_check")
    parser.add_argument("--urgent",  action="store_true")
    args = parser.parse_args()

    print(f"A2A client config:")
    print(f"  Configured : {is_configured()}")
    print(f"  Target URL : {A2A_TARGET_URL or '(not set)'}")
    print(f"  API key    : {'set' if A2A_API_KEY else 'NOT SET'}")

    if is_configured():
        avail = is_available()
        print(f"  Available  : {avail}")

    result = send_signal(
        task_id     = args.task_id,
        signal_type = args.type,
        source_agent= "a2a_client_test",
        target_agent= "local",
        payload     = {"note": "smoke test"},
        priority    = "urgent" if args.urgent else "normal",
    )
    print(f"\nResult: {result}")
    sys.exit(0 if result.get("success") else 1)
