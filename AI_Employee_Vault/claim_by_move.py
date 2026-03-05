"""Claim-by-Move — atomic task claiming for multi-agent vaults.

Implements the delegation protocol described in Skills/SKILL_Delegation.md.

## How it works

When a task file appears in Needs_Action/, multiple agents (cloud, local) may
see it at the same time.  The first agent to rename the file into its own
In_Progress/<agent>/ sub-directory wins the claim.  `os.rename()` is atomic
on a single filesystem: the loser gets FileNotFoundError and walks away.

## Distributed (synced vault) scenario

When running on two machines with a synced vault (Git / Syncthing):
- Each machine has its own copy of the file.
- Rename-atomicity is local to each machine — it cannot prevent both machines
  from claiming the same file on their respective disks.
- **Solution:** zone-based routing (see zone_router.py) is the primary
  exclusion gate.  Cloud agents only process zone:cloud tasks; local agents
  only process zone:local tasks.  Claim-by-move adds an audit trail and
  prevents duplicate processing by *multiple processes* on the *same machine*.

## Signal protocol

After a successful claim or handoff, a lightweight JSON signal is written to
Signals/ so the other agent can react without polling.

Public API
----------
    claim(filepath, agent)            -> Path | None
    release(filepath, agent, reason)  -> bool
    is_claimed(task_id)               -> str | None
    write_handoff_signal(task_id, handoff_file, source_agent)
    resolve_conflict(filepath, agent) -> Path | None
"""

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from config import IN_PROGRESS_DIR, NEEDS_ACTION_DIR, SIGNALS_DIR
from logger import log_action

logger = logging.getLogger(__name__)

# Agent name constants
AGENT_CLOUD = "cloud"
AGENT_LOCAL = "local"


# ── Core claim / release ──────────────────────────────────────────────────────

def claim(filepath: Path, agent: str) -> "Path | None":
    """Atomically claim a task file for *agent*.

    Moves *filepath* to ``In_Progress/<agent>/<filename>`` using ``os.rename()``,
    which is a single syscall and therefore atomic on a single filesystem.

    Args:
        filepath: Absolute path to the task file in Needs_Action/ (or anywhere).
        agent:    Agent identifier, e.g. ``'cloud'`` or ``'local'``.

    Returns:
        The new ``Path`` inside ``In_Progress/<agent>/`` on success.
        ``None`` if the file no longer exists (already claimed by someone else).
    """
    dest_dir = IN_PROGRESS_DIR / agent
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filepath.name

    try:
        os.rename(str(filepath), str(dest))
    except FileNotFoundError:
        logger.info("[claim] Already claimed elsewhere: %s", filepath.name)
        return None
    except OSError as exc:
        # Windows: can also raise PermissionError if dest exists
        logger.info("[claim] Rename failed (%s): %s", type(exc).__name__, filepath.name)
        return None

    logger.info("[claim] %s claimed by '%s'", filepath.name, agent)
    log_action("claim_by_move", "success", filepath.stem,
               f"Claimed by {agent}: {filepath.name}", actor=agent)
    _write_signal("claimed", filepath.stem, agent)
    return dest


def release(filepath: Path, agent: str, reason: str = "processing_failed") -> bool:
    """Release a previously claimed file back to Needs_Action/ for retry.

    Call this when processing fails after a successful claim, so another agent
    or a future run can pick the task up again.

    Args:
        filepath: Path inside ``In_Progress/<agent>/`` (the claimed location).
        agent:    Agent that holds the claim.
        reason:   Human-readable explanation written to the audit log.

    Returns:
        ``True`` if the file was moved back; ``False`` on error.
    """
    dest = NEEDS_ACTION_DIR / filepath.name
    try:
        shutil.move(str(filepath), str(dest))
        logger.warning("[claim] Released: %s -> Needs_Action/ (%s)", filepath.name, reason)
        log_action("claim_release", "pending", filepath.stem,
                   f"{agent} released claim: {reason}", actor=agent)
        return True
    except Exception as exc:
        logger.error("[claim] Could not release %s: %s", filepath.name, exc)
        return False


# ── Query helpers ─────────────────────────────────────────────────────────────

def is_claimed(task_id: str) -> "str | None":
    """Return the agent name if *task_id* is currently in-progress, else None.

    Example::

        agent = is_claimed("abc12345")
        if agent:
            print(f"Task already held by: {agent}")
    """
    if not IN_PROGRESS_DIR.exists():
        return None
    for agent_dir in IN_PROGRESS_DIR.iterdir():
        if not agent_dir.is_dir():
            continue
        candidate = agent_dir / f"{task_id}.md"
        if candidate.exists():
            return agent_dir.name
    return None


# ── Conflict resolution ───────────────────────────────────────────────────────

def resolve_conflict(filepath: Path, agent: str) -> "Path | None":
    """Resolve a concurrent claim using file modification timestamps.

    Used when a file unexpectedly already exists in ``In_Progress/<agent>/``
    (e.g. after a crash left stale state).  The file with the **newer**
    modification time wins.

    - If *filepath* is newer  → attempt a fresh ``claim()``.
    - If existing dest is newer → the existing claim stands; return ``None``.

    Args:
        filepath: Incoming task file path.
        agent:    Agent attempting the claim.

    Returns:
        Claimed ``Path`` if this agent wins, ``None`` otherwise.
    """
    dest = IN_PROGRESS_DIR / agent / filepath.name

    if not dest.exists():
        return claim(filepath, agent)

    try:
        existing_mtime = dest.stat().st_mtime
        source_mtime   = filepath.stat().st_mtime if filepath.exists() else 0.0
    except OSError:
        return claim(filepath, agent)

    if source_mtime > existing_mtime:
        logger.info("[claim] Conflict resolved: incoming file is newer — claiming %s", filepath.name)
        try:
            dest.unlink()   # remove stale In_Progress entry
        except OSError:
            pass
        return claim(filepath, agent)
    else:
        logger.info("[claim] Conflict: existing In_Progress entry is newer — skipping %s", filepath.name)
        log_action("claim_conflict_skipped", "pending", filepath.stem,
                   f"Existing claim by {agent} is newer; skipping incoming file", actor=agent)
        return None


# ── Signal writing ────────────────────────────────────────────────────────────

def write_handoff_signal(
    task_id: str,
    handoff_file: str,
    source_agent: str = AGENT_CLOUD,
    target_agent: str = AGENT_LOCAL,
    urgent: bool = False,
) -> None:
    """Write a HANDOFF_<task_id>.json signal to Signals/ and optionally via A2A HTTP.

    Delivery is two-tier:
      1. File — always written to Signals/ as the reliable audit record.
      2. A2A  — if a2a_client is installed and A2A_TARGET_URL is configured,
                 also POSTs to the target agent's A2A server for real-time
                 delivery. Failures are logged but never raise.

    Args:
        task_id:      Task identifier (e.g. ``'abc12345'``).
        handoff_file: Relative path of the handoff file, e.g.
                      ``'Updates/LOCAL_HANDOFF_abc12345.md'``.
        source_agent: Agent that created the handoff (default ``'cloud'``).
        target_agent: Agent expected to execute it (default ``'local'``).
        urgent:       If True, signal is priority="urgent" and A2A is always
                      attempted even if the server health cache is cold.
    """
    # Tier 1 — always write the file signal (backward-compatible, reliable)
    _write_signal(
        "handoff_ready",
        task_id,
        source_agent,
        extra={
            "target_agent": target_agent,
            "file": handoff_file,
        },
        filename=f"HANDOFF_{task_id}.json",
    )
    logger.info("[signal] Handoff signal written for task %s -> %s", task_id, target_agent)

    # Tier 2 — attempt A2A HTTP for real-time delivery (best-effort)
    try:
        from a2a_client import send_handoff_signal, is_configured  # noqa: PLC0415
        if is_configured():
            result = send_handoff_signal(
                task_id=task_id,
                handoff_file=handoff_file,
                source_agent=source_agent,
                target_agent=target_agent,
                urgent=urgent,
            )
            if result.get("method") in ("a2a", "both"):
                logger.info(
                    "[signal] A2A delivery successful for task %s (method=%s)",
                    task_id, result["method"],
                )
    except ImportError:
        pass   # a2a_client not installed — file-only mode
    except Exception as exc:
        logger.warning("[signal] A2A delivery attempt failed (non-fatal): %s", exc)


# ── Internal helpers ──────────────────────────────────────────────────────────

def _write_signal(
    signal_type: str,
    task_id: str,
    source_agent: str,
    extra: dict | None = None,
    filename: str | None = None,
) -> None:
    """Write a JSON signal file to Signals/."""
    SIGNALS_DIR.mkdir(parents=True, exist_ok=True)

    signal: dict = {
        "type":         signal_type,
        "task_id":      task_id,
        "source_agent": source_agent,
        "timestamp":    datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        signal.update(extra)

    name = filename or f"{signal_type.upper()}_{task_id}.json"
    signal_path = SIGNALS_DIR / name
    signal_path.write_text(json.dumps(signal, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.debug("[signal] Written: %s", signal_path.name)
