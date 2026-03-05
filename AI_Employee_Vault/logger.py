"""Append-safe JSON audit logging system for the Gold-tier AI Employee.

Logs all actions to Logs/YYYY-MM-DD.json as a JSON array of entries.

Schema (one entry per action):
    {
        "timestamp":    "2026-02-19T10:00:00.123456+00:00",  # UTC ISO-8601
        "action_type":  "odoo_create_invoice",               # event identifier
        "status":       "success",                           # success | failed | pending | ...
        "actor":        "orchestrator",                      # component that fired the event
        "reference_id": "abc12345",                          # task id or resource id
        "details":      "Draft invoice #42 for Acme $750"   # human-readable note
    }

Public API:
    log_action(action_type, status, reference_id, details="", actor="system") -> dict
    purge_old_logs(retention_days=90) -> int   (returns number of files deleted)
    query_logs(days=7, action_type=None, status=None, actor=None) -> list[dict]
"""

import json
import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from filelock import FileLock

from config import LOGS_DIR, LOG_RETENTION_DAYS

_logger = logging.getLogger("logger")


# ── Internal helpers ──────────────────────────────────────────────────────────

def _log_path_for(date_str: str) -> Path:
    """Return the log file path for a given date string (YYYY-MM-DD)."""
    return LOGS_DIR / f"{date_str}.json"


def _log_path_for_today() -> Path:
    return _log_path_for(datetime.now(timezone.utc).strftime("%Y-%m-%d"))


def _read_log(path: Path) -> list:
    """Read and parse the existing log array, recovering from corruption."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except (json.JSONDecodeError, ValueError):
        # Corrupted file — back it up and start fresh
        backup = path.with_suffix(".json.bak")
        shutil.copy2(path, backup)
        _logger.warning("Corrupted log backed up to %s", backup.name)
    return []


# ── Public API ────────────────────────────────────────────────────────────────

def log_action(
    action_type: str,
    status: str,
    reference_id: str,
    details: str = "",
    *,
    actor: str = "system",
) -> dict:
    """Append a structured log entry to today's Logs/YYYY-MM-DD.json.

    Args:
        action_type:  Event identifier, e.g. ``odoo_create_invoice``,
                      ``plan_generated``, ``gmail_fetch``, ``file_drop``.
        status:       ``success``, ``failed``, ``pending``, ``hitl_pending``,
                      ``dry_run``, ``quarantined``, ``queued``, etc.
        reference_id: The task id, resource id, or ``"startup"``/``"shutdown"``.
        details:      Free-text description (≤ 500 chars recommended).
        actor:        Component that fired this event.  Use one of:
                        ``orchestrator``, ``planner``, ``gmail_watcher``,
                        ``odoo_mcp``, ``social_mcp``, ``browser_mcp``,
                        ``retry_handler``, ``audit``, ``system`` (default).

    Returns:
        The log entry dict that was appended.
    """
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    entry = {
        "timestamp":    datetime.now(timezone.utc).isoformat(),
        "action_type":  action_type,
        "status":       status,
        "actor":        actor,
        "reference_id": reference_id,
        "details":      details,
    }

    log_path  = _log_path_for_today()
    lock_path = log_path.with_suffix(".json.lock")

    with FileLock(str(lock_path), timeout=5):
        entries = _read_log(log_path)
        entries.append(entry)
        log_path.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    return entry


def purge_old_logs(retention_days: int = LOG_RETENTION_DAYS) -> int:
    """Delete log files older than *retention_days* days.

    Removes ``*.json``, ``*.json.bak``, and ``*.json.lock`` files whose
    date-stem is older than the cutoff.  Safe to call at every startup.

    Args:
        retention_days: Files strictly older than this are removed (default 90).

    Returns:
        Number of files deleted.
    """
    if not LOGS_DIR.exists():
        return 0

    cutoff_date = (
        datetime.now(timezone.utc) - timedelta(days=retention_days)
    ).strftime("%Y-%m-%d")

    deleted = 0
    for f in LOGS_DIR.iterdir():
        # Only touch files whose stem looks like a date (YYYY-MM-DD)
        stem = f.name.split(".")[0]      # strip all extensions
        if len(stem) == 10 and stem < cutoff_date:
            try:
                f.unlink()
                deleted += 1
                _logger.info("Purged old log file: %s", f.name)
            except OSError as exc:
                _logger.warning("Could not delete %s: %s", f.name, exc)

    if deleted:
        _logger.info("Log purge complete: %d file(s) removed (retention=%d days)",
                     deleted, retention_days)
    return deleted


def query_logs(
    days: int = 7,
    *,
    action_type: str | None = None,
    status: str | None = None,
    actor: str | None = None,
    reference_id: str | None = None,
) -> list[dict]:
    """Return log entries from the past *days* days, with optional filters.

    Reads all relevant daily log files and returns a flat, time-ordered list.
    All filter arguments are exact-match (case-sensitive).

    Args:
        days:         How many past days to include (default 7).
        action_type:  Filter by action_type string (optional).
        status:       Filter by status string (optional).
        actor:        Filter by actor string (optional).
        reference_id: Filter by reference_id (optional).

    Returns:
        List of matching log-entry dicts, oldest first.

    Example::

        errors = query_logs(days=1, status="failed")
        invoice_logs = query_logs(days=30, action_type="odoo_create_invoice")
    """
    if not LOGS_DIR.exists():
        return []

    cutoff_date = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).strftime("%Y-%m-%d")

    results: list[dict] = []

    for log_file in sorted(LOGS_DIR.glob("*.json")):
        stem = log_file.stem
        if len(stem) != 10 or stem < cutoff_date:
            continue
        try:
            entries = json.loads(log_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue

        for entry in entries:
            if action_type is not None and entry.get("action_type") != action_type:
                continue
            if status is not None and entry.get("status") != status:
                continue
            if actor is not None and entry.get("actor") != actor:
                continue
            if reference_id is not None and entry.get("reference_id") != reference_id:
                continue
            results.append(entry)

    return results


# ── CLI inspection tool ───────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Inspect and manage AI Employee audit logs"
    )
    parser.add_argument("--days", type=int, default=1,
                        help="How many past days to show (default: 1)")
    parser.add_argument("--action-type", metavar="TYPE",
                        help="Filter by action_type")
    parser.add_argument("--status", help="Filter by status")
    parser.add_argument("--actor", help="Filter by actor")
    parser.add_argument("--purge", action="store_true",
                        help=f"Delete logs older than {LOG_RETENTION_DAYS} days and exit")
    parser.add_argument("--count", action="store_true",
                        help="Print entry count only, not full JSON")
    args = parser.parse_args()

    if args.purge:
        n = purge_old_logs()
        print(f"Purged {n} file(s).")
        sys.exit(0)

    entries = query_logs(
        days=args.days,
        action_type=args.action_type,
        status=args.status,
        actor=args.actor,
    )

    if args.count:
        print(f"{len(entries)} entries")
    else:
        print(json.dumps(entries, indent=2, ensure_ascii=False))
