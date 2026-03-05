"""Local Orchestrator — Platinum Tier.

Runs on the LOCAL machine only. Holds all secrets and executes final,
irreversible actions (Odoo invoice posting, social publishing, payments,
WhatsApp sends).

Work-zone responsibilities
--------------------------
Local (this orchestrator):
  - Watches Updates/ for LOCAL_HANDOFF_<id>.md files synced from cloud vault.
    Logs them and prompts human to review, then move to Approved/.
  - Watches Approved/ for approved plans and executes with full MCP credentials.
  - Watches Inbox/ for tasks entered directly on the local machine.
  - Watches Needs_Action/ for local-only triage (domain route + plan).

Cloud (orchestrator_cloud.py):
  - Triage, draft creation, plan generation only.
  - Never calls live MCP APIs.
  - Writes LOCAL_HANDOFF files to Updates/ for this machine to pick up.

Security contract:
  This orchestrator imports all live MCP servers (Odoo, social, LinkedIn).
  It is NEVER run on the cloud VM.  Secrets stay local.

Usage:
    python orchestrator_local.py           # Start local watcher loop
    python orchestrator_local.py --help
    python orchestrator_local.py --run-audit [--dry-run] [--days N]
"""

import json
import logging
import shutil
import sys
import time
import threading
from datetime import datetime, timezone
from pathlib import Path

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Re-use all handler classes from the base local orchestrator
from orchestrator import (
    InboxHandler,
    NeedsActionHandler,
    ApprovedHandler,
    gmail_poll_loop,
    recover_pending,
)
from config import (
    INBOX_DIR,
    NEEDS_ACTION_DIR,
    APPROVED_DIR,
    UPDATES_DIR,
    SIGNALS_DIR,
    GMAIL_POLL_INTERVAL_SECONDS,
    ORCHESTRATOR_SCAN_INTERVAL_SECONDS,
    ensure_directories,
)
from logger import log_action, purge_old_logs
from claim_by_move import claim, release, AGENT_LOCAL
from offline_recovery import recover_on_startup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("orchestrator_local")

ACTOR = "orchestrator_local"


# ── Local Needs_Action Handler — claim-by-move before routing ────────────────

class LocalNeedsActionHandler(NeedsActionHandler):
    """Extends NeedsActionHandler with claim-by-move for the local agent.

    Before routing a task, this handler atomically claims the file so a
    simultaneously-running cloud agent (on a synced vault) cannot process
    the same task.  Only zone: local tasks should reach this machine, but
    the claim adds an explicit duplicate-prevention layer.
    """

    def on_created(self, event):
        if event.is_directory:
            return
        filepath = Path(event.src_path)
        if filepath.suffix != ".md" or filepath.name.endswith("_metadata.md"):
            return
        time.sleep(1)
        if not filepath.exists():
            return

        logger.info("[Local] New task: %s", filepath.name)

        claimed = claim(filepath, AGENT_LOCAL)
        if claimed is None:
            logger.info("[Local] Task already claimed — skipping: %s", filepath.name)
            return

        try:
            from domain_router import route_file
            from planner import process_needs_action_file
            from zone_router import read_zone

            routed_path = route_file(claimed)
            plan_path   = process_needs_action_file(routed_path)
            if plan_path:
                logger.info("[Local] Plan generated: %s (zone=%s)",
                            plan_path.name, read_zone(plan_path))
        except Exception as exc:
            logger.error("[Local] Plan generation failed for %s: %s", claimed.name, exc)
            release(claimed, AGENT_LOCAL, reason=str(exc))


# ── Signals Handler — receives HANDOFF_*.json signals from cloud ──────────────

class SignalsHandler(FileSystemEventHandler):
    """Watches Signals/ for HANDOFF_*.json notification files from the cloud agent.

    When the cloud orchestrator writes a LOCAL_HANDOFF file to Updates/, it also
    writes a companion signal here.  This handler alerts the human immediately
    rather than waiting for the next Updates/ directory scan.

    Human action: move ``Updates/LOCAL_HANDOFF_<id>.md`` to ``Approved/``.
    """

    def on_created(self, event):
        if event.is_directory:
            return
        filepath = Path(event.src_path)
        if filepath.suffix != ".json":
            return
        if not filepath.name.startswith("HANDOFF_"):
            return
        time.sleep(0.3)
        if not filepath.exists():
            return
        self._handle(filepath)

    def _handle(self, signal_path: Path):
        try:
            signal  = json.loads(signal_path.read_text(encoding="utf-8"))
            task_id = signal.get("task_id", "?")
            file_ref = signal.get("file", f"Updates/LOCAL_HANDOFF_{task_id}.md")
            ts       = signal.get("timestamp", "")

            logger.info("[Local] Handoff signal received: task %s from cloud", task_id)
            log_action("handoff_signal_received", "hitl_pending", task_id,
                       f"Signal: {signal_path.name}", actor=ACTOR)

            print(
                "\n" + "=" * 60 + "\n"
                f"[SIGNAL] Cloud Handoff Ready — Task {task_id}\n"
                f"File  : {file_ref}\n"
                f"Time  : {ts}\n"
                f"Action: Move {file_ref} -> Approved/  to execute\n"
                "=" * 60 + "\n"
            )
        except Exception as exc:
            logger.warning("[Local] Could not parse signal %s: %s", signal_path.name, exc)


# ── Updates Handler — receives LOCAL_HANDOFF files from cloud vault ───────────

class UpdatesHandler(FileSystemEventHandler):
    """Watches Updates/ for LOCAL_HANDOFF_*.md files synced from the cloud VM.

    The cloud orchestrator writes LOCAL_HANDOFF files here when it encounters a
    zone: local plan.  Vault sync (Step 3) copies them to this machine.

    This handler:
    - Logs the incoming handoff.
    - Prints a human-readable alert to stdout.
    - Does NOT auto-execute — a human must review and move the file to Approved/.

    Flow:
        Updates/LOCAL_HANDOFF_<id>.md
                |
                v  (human review — read the plan body)
                |
        Approved/LOCAL_HANDOFF_<id>.md
                |
                v
        ApprovedHandler._execute_plan()  [live MCP calls]
    """

    def on_created(self, event):
        if event.is_directory:
            return
        filepath = Path(event.src_path)
        if filepath.suffix != ".md":
            return
        # Only process LOCAL_HANDOFF files
        if not filepath.name.startswith("LOCAL_HANDOFF_"):
            return

        time.sleep(0.5)
        if not filepath.exists():
            return

        self._notify(filepath)

    def _notify(self, filepath: Path):
        task_id = filepath.stem.replace("LOCAL_HANDOFF_", "")
        logger.info("[Local] Incoming cloud handoff: %s", filepath.name)
        log_action(
            "local_handoff_received",
            "hitl_pending",
            task_id,
            f"Cloud handoff queued for human review: {filepath.name}",
            actor=ACTOR,
        )
        # Human-readable console alert
        print(
            "\n"
            "=" * 60 + "\n"
            f"[LOCAL ORCHESTRATOR] Cloud Handoff Received\n"
            f"File : {filepath.name}\n"
            f"Task : {task_id}\n"
            "Action: Review the plan below, then move the file to Approved/\n"
            "        to trigger local MCP execution.\n"
            "=" * 60
        )
        try:
            preview = filepath.read_text(encoding="utf-8")[:800]
            print(preview)
            print("..." if len(preview) == 800 else "")
            print("=" * 60 + "\n")
        except Exception:
            pass


# ── Startup: scan Updates/ for any pending handoffs not yet reviewed ──────────

def recover_pending_handoffs():
    """Notify about any LOCAL_HANDOFF files left in Updates/ from a prior run."""
    if not UPDATES_DIR.exists():
        return
    pending = list(UPDATES_DIR.glob("LOCAL_HANDOFF_*.md"))
    if not pending:
        return
    logger.info("[Local] %d cloud handoff(s) awaiting human review in Updates/:", len(pending))
    for p in pending:
        task_id = p.stem.replace("LOCAL_HANDOFF_", "")
        logger.info("  -> %s  (move to Approved/ to execute)", p.name)
        log_action(
            "local_handoff_pending",
            "hitl_pending",
            task_id,
            "Handoff awaiting review from previous session",
            actor=ACTOR,
        )


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="Platinum-Tier Local Orchestrator — final MCP execution"
    )
    parser.add_argument(
        "--run-audit",
        action="store_true",
        help="Generate the weekly CEO briefing and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="(with --run-audit) Print briefing to stdout instead of writing to disk",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="(with --run-audit) Audit period in days (default: 7)",
    )
    args = parser.parse_args()

    if args.run_audit:
        from audit_logic import run_audit

        ensure_directories()
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        path = run_audit(days=args.days, dry_run=args.dry_run)
        if not args.dry_run:
            print(f"CEO Briefing written to: {path}")
        return

    ensure_directories()
    purge_old_logs()

    logger.info("=" * 60)
    logger.info("Platinum-Tier LOCAL Orchestrator starting")
    logger.info("Mode: LIVE EXECUTION — full MCP credentials active")
    logger.info("Watching: Inbox/ | Needs_Action/ | Approved/ | Updates/ | Signals/")
    logger.info("=" * 60)

    log_action(
        "startup",
        "success",
        "local_orchestrator",
        "Platinum Local Orchestrator started (live execution mode)",
        actor=ACTOR,
    )

    # Full offline recovery: scan Updates/ + Pending_Approval/, update Dashboard.md
    recover_on_startup()

    # Recovery pass for any unprocessed local tasks in Needs_Action/
    recover_pending()

    observer = Observer()
    observer.schedule(InboxHandler(),             str(INBOX_DIR),        recursive=False)
    observer.schedule(LocalNeedsActionHandler(),  str(NEEDS_ACTION_DIR), recursive=False)
    observer.schedule(ApprovedHandler(),          str(APPROVED_DIR),     recursive=False)
    observer.schedule(UpdatesHandler(),           str(UPDATES_DIR),      recursive=False)
    observer.schedule(SignalsHandler(),           str(SIGNALS_DIR),      recursive=False)
    observer.start()
    logger.info("[Local] All watchers active (claim-by-move enabled)")

    # Gmail polling (optional — local machine may also have Gmail credentials)
    stop_event = threading.Event()
    gmail_thread = None
    try:
        from gmail_watcher import GmailWatcher
        from config import GMAIL_CLIENT_SECRET

        if GMAIL_CLIENT_SECRET.exists():
            gw = GmailWatcher()
            gmail_thread = threading.Thread(
                target=gmail_poll_loop,
                args=(gw, stop_event),
                daemon=True,
                name="gmail_watcher_local",
            )
            gmail_thread.start()
            logger.info("[Local] Gmail watcher started")
        else:
            logger.info("[Local] Gmail credentials not found — skipping Gmail polling")
    except Exception as exc:
        logger.warning("[Local] Gmail watcher unavailable: %s", exc)

    try:
        while True:
            time.sleep(ORCHESTRATOR_SCAN_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logger.info("[Local] Shutting down...")
        stop_event.set()
    finally:
        observer.stop()
        observer.join()
        if gmail_thread:
            gmail_thread.join(timeout=5)
        log_action(
            "shutdown",
            "success",
            "local_orchestrator",
            "Local Orchestrator shut down cleanly",
            actor=ACTOR,
        )
        logger.info("[Local] Stopped.")


if __name__ == "__main__":
    main()
