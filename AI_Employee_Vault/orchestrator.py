"""Gold-Tier Orchestrator — Central event loop for the AI Employee.

Watches directories and dispatches actions:
  - Inbox/                    → copy to Needs_Action/ with metadata (file watcher)
  - Needs_Action/             → domain-route via SKILL_Domain_Router, then generate plan
  - Personal/Needs_Action/    → generate plan (personal domain)
  - Business/Needs_Action/    → generate plan (business domain)
  - Approved/                 → execute MCP actions, move to Done/

Also polls Gmail on a configurable interval.

Usage:
    python orchestrator.py                # Start the live watcher loop
    python orchestrator.py --run-audit    # Generate CEO briefing and exit
    python orchestrator.py --run-audit --dry-run   # Print briefing to stdout
    python orchestrator.py --run-audit --days 14   # Audit past 14 days
"""

import argparse
import logging
import shutil
import sys
import time
import threading
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    INBOX_DIR,
    NEEDS_ACTION_DIR,
    PERSONAL_NEEDS_ACTION_DIR,
    BUSINESS_NEEDS_ACTION_DIR,
    PLANS_DIR,
    PENDING_APPROVAL_DIR,
    APPROVED_DIR,
    DONE_DIR,
    QUEUED_DIR,
    QUARANTINE_DIR,
    DASHBOARD_FILE,
    GMAIL_POLL_INTERVAL_SECONDS,
    ORCHESTRATOR_SCAN_INTERVAL_SECONDS,
    ensure_directories,
)
from retry_handler import with_retry, AllRetriesExhausted
from logger import log_action, purge_old_logs
from planner import process_needs_action_file, parse_frontmatter
from domain_router import route_file
from gmail_watcher import GmailWatcher
from mcp_browser_server import linkedin_post
from odoo_mcp_server import create_invoice, post_invoice, log_transaction
from social_mcp_server import post_to_platforms
from mcp_dispatcher import dispatch, summary as dispatch_summary, ActionType, MCPName

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("orchestrator")


# ── Inbox Handler (File Watcher → Needs_Action) ────────────────────────────

class InboxHandler(FileSystemEventHandler):
    """Watches Inbox/ for new files and copies them to Needs_Action/."""

    def on_created(self, event):
        if event.is_directory:
            return

        source = Path(event.src_path)
        if source.name.startswith(".") or ".tmp" in source.name:
            return

        time.sleep(0.5)
        if not source.exists():
            return

        self._process_file(source)

    def _process_file(self, source: Path):
        try:
            task_id = str(uuid4())[:8]
            timestamp = datetime.now(timezone.utc).isoformat()

            # Copy original file
            dest = NEEDS_ACTION_DIR / source.name
            shutil.copy2(source, dest)
            logger.info("Copied '%s' to Needs_Action/", source.name)

            # Create metadata with unified frontmatter
            metadata_content = (
                "---\n"
                f"id: {task_id}\n"
                "source: file_drop\n"
                f"timestamp: {timestamp}\n"
                "status: new\n"
                f"original_name: {source.name}\n"
                "---\n"
                f"\n# File Drop: {source.name}\n\n"
                f"File '{source.name}' was dropped into the Inbox.\n"
            )
            metadata_path = NEEDS_ACTION_DIR / f"{task_id}.md"
            metadata_path.write_text(metadata_content, encoding="utf-8")
            logger.info("Created task file '%s'", metadata_path.name)

            log_action("file_drop", "success", task_id, f"File dropped: {source.name}",
                       actor="orchestrator")

        except Exception as e:
            logger.error("Failed to process '%s': %s", source.name, e)
            log_action("file_drop", "failed", "unknown", str(e), actor="orchestrator")


# ── Needs_Action Handler (Plan Generation) ──────────────────────────────────

class NeedsActionHandler(FileSystemEventHandler):
    """Watches Needs_Action/ for new task files and generates plans."""

    def on_created(self, event):
        if event.is_directory:
            return

        filepath = Path(event.src_path)

        # Only process .md task files (not raw dropped files or metadata)
        if not filepath.suffix == ".md":
            return
        if filepath.name.endswith("_metadata.md"):
            return

        time.sleep(1)  # Let the file fully write
        if not filepath.exists():
            return

        logger.info("New task detected: %s", filepath.name)
        try:
            # Gold Tier: classify domain and route before planning
            routed_path = route_file(filepath)
            plan_path = process_needs_action_file(routed_path)
            if plan_path:
                logger.info("Plan generated: %s", plan_path.name)
        except Exception as e:
            logger.error("Plan generation failed for %s: %s", filepath.name, e)


# ── Approved Handler (MCP Execution) ────────────────────────────────────────

class ApprovedHandler(FileSystemEventHandler):
    """Watches Approved/ for approved plans and executes MCP actions."""

    def on_created(self, event):
        if event.is_directory:
            return

        filepath = Path(event.src_path)
        if not filepath.suffix == ".md":
            return

        time.sleep(0.5)
        if not filepath.exists():
            return

        logger.info("Approved plan detected: %s", filepath.name)
        self._execute_plan(filepath)

    def _execute_plan(self, plan_path: Path):
        """Parse an approved plan and execute its MCP actions."""
        # Set a default so task_id is always available in the except blocks
        task_id = plan_path.stem.replace("PLAN_", "")
        try:
            fm, body = parse_frontmatter(plan_path)
            task_id = fm.get("task_id", task_id)

            log_action("plan_approved", "success", task_id, f"Plan approved: {plan_path.name}",
                       actor="orchestrator")

            hitl_type = fm.get("type", "")
            if hitl_type == "invoice_approval":
                executed = self._execute_invoice_approval(fm, task_id)
            elif hitl_type == "social_approval":
                executed = self._execute_social_post(fm, task_id)
            else:
                # Extract and execute MCP actions from the plan body
                executed = self._execute_mcp_steps(task_id, body)

            # Move approved plan to Done
            done_path = DONE_DIR / plan_path.name
            shutil.move(str(plan_path), str(done_path))

            # Update plan status in Plans/ if it exists
            plans_copy = PLANS_DIR / plan_path.name
            if plans_copy.exists():
                text = plans_copy.read_text(encoding="utf-8")
                updated = re.sub(
                    r"^status:\s*.*$",
                    "status: done",
                    text,
                    count=1,
                    flags=re.MULTILINE,
                )
                plans_copy.write_text(updated, encoding="utf-8")

            # Also move the original task to Done if it exists
            task_file = NEEDS_ACTION_DIR / f"{task_id}.md"
            if task_file.exists():
                shutil.move(str(task_file), str(DONE_DIR / task_file.name))

            self._update_dashboard(task_id, executed)
            logger.info("Plan %s executed and moved to Done/", plan_path.name)

        except AllRetriesExhausted as e:
            logger.error("All retries exhausted for plan %s: %s", plan_path.name, e)
            log_action("mcp_execute", "failed", task_id, str(e), actor="orchestrator")
            # Connection errors → queue for retry at next startup
            # Other failures (auth, bad data) → quarantine for human review
            err_lower = str(e).lower()
            if "cannot reach" in err_lower or "connection" in err_lower:
                self._queue_plan(plan_path, task_id, str(e))
            else:
                self._quarantine_plan(plan_path, task_id, str(e))

        except Exception as e:
            logger.error("Failed to execute plan %s: %s", plan_path.name, e)
            log_action("mcp_execute", "failed", task_id, str(e), actor="orchestrator")
            self._quarantine_plan(plan_path, task_id, str(e))

    def _execute_mcp_steps(self, task_id: str, plan_body: str) -> bool:
        """Dispatch all MCP actions found in a plan body via mcp_dispatcher.

        Returns True if at least one action was detected (executed or HITL-queued).
        """
        actions = dispatch(plan_body)
        if not actions:
            return False

        logger.info("Dispatcher found %d action(s) for task %s: %s",
                    len(actions), task_id, dispatch_summary(actions))

        for action in actions:
            try:
                self._run_action(task_id, action)
            except AllRetriesExhausted:
                raise  # propagate to _execute_plan for quarantine/queue
            except Exception as exc:
                logger.error("Action %s failed for task %s: %s",
                             action.action.value, task_id, exc)
                log_action("mcp_dispatch", "failed", task_id,
                           f"{action.action.value}: {exc}", actor="orchestrator")

        return True

    def _run_action(self, task_id: str, action) -> None:
        """Execute or HITL-queue a single MCPAction.

        MCP calls are wrapped with with_retry (3 attempts, exponential backoff).
        AllRetriesExhausted propagates to _execute_mcp_steps → _execute_plan.
        """

        # ── Odoo invoice ───────────────────────────────────────────────────
        if action.action == ActionType.ODOO_INVOICE:
            p = action.params
            partner = p.get("partner", "Unknown")
            amount  = float(p.get("amount", 0))
            desc    = p.get("description", f"Services for {partner}")

            logger.info("Odoo invoice: %s $%.2f (hitl=%s)", partner, amount, action.requires_hitl)
            result = with_retry(
                lambda: create_invoice(partner, amount, desc),
                label="odoo_create_invoice",
            )
            # result.success is True here (with_retry raises on False)
            if action.requires_hitl:
                self._create_invoice_hitl(task_id, result["invoice_id"], partner, amount)
                log_action("odoo_invoice", "hitl_pending", task_id,
                           f"Invoice #{result['invoice_id']} awaiting approval",
                           actor="orchestrator")
            else:
                post_result = with_retry(
                    lambda: post_invoice(result["invoice_id"]),
                    label="odoo_post_invoice",
                )
                log_action("odoo_invoice", "success", task_id,
                           post_result.get("message", ""), actor="orchestrator")
                log_transaction(f"Invoice #{result['invoice_id']} — {partner}", amount, task_id)

        # ── Social post (always HITL — file write, no API call) ───────────
        elif action.action == ActionType.SOCIAL_POST:
            self._create_social_hitl(task_id, action.params)
            log_action("social_post", "hitl_pending", task_id,
                       f"Platforms: {action.params.get('platforms')}", actor="orchestrator")

        # ── LinkedIn post ──────────────────────────────────────────────────
        elif action.action == ActionType.LINKEDIN_POST:
            content = action.params.get("content", "")
            logger.info("LinkedIn post for task %s", task_id)
            result = with_retry(
                lambda: linkedin_post(content),
                label="linkedin_post",
            )
            log_action("linkedin_post", "success", task_id,
                       result.get("message", ""), actor="orchestrator")

    @staticmethod
    def _create_social_hitl(task_id: str, post_data: dict):
        """Write a HITL social-approval request to Pending_Approval/."""
        PENDING_APPROVAL_DIR.mkdir(parents=True, exist_ok=True)
        platforms  = post_data.get("platforms", "")
        text       = post_data.get("text", "")
        image_url  = post_data.get("image_url", "")
        content = (
            "---\n"
            "type: social_approval\n"
            f"task_id: {task_id}\n"
            f"platforms: {platforms}\n"
            f"text: |\n  {text}\n"
            + (f"image_url: {image_url}\n" if image_url else "")
            + "status: pending\n"
            "reason: Social media post requires human review before publishing\n"
            "---\n\n"
            f"# Social Post Approval — Task `{task_id}`\n\n"
            f"**Platforms:** {platforms}  \n"
            + (f"**Image:** {image_url}  \n" if image_url else "")
            + f"\n**Draft text:**\n\n> {text}\n\n"
            "## Action\n"
            "- **Approve**: move this file to `Approved/`\n"
            "- **Edit**: change `text` or `platforms` above, then move to `Approved/`\n"
            "- **Reject**: delete this file\n"
        )
        hitl_path = PENDING_APPROVAL_DIR / f"SOCIAL_{task_id}.md"
        hitl_path.write_text(content, encoding="utf-8")
        logger.info("Social HITL request created: %s", hitl_path.name)

    @staticmethod
    def _execute_social_post(fm: dict, task_id: str) -> bool:
        """Execute an approved social post (type: social_approval)."""
        platforms_str = fm.get("platforms", "")
        text          = fm.get("text", "").strip()
        image_url     = fm.get("image_url", "").strip()

        if not platforms_str or not text:
            logger.error("Social approval missing platforms or text for task %s", task_id)
            return False

        platforms = [p.strip() for p in platforms_str.split(",") if p.strip()]
        logger.info("Posting to %s for task %s", platforms, task_id)

        result = with_retry(
            lambda: post_to_platforms(platforms, text, image_url),
            label="social_post_to_platforms",
        )
        overall_status = "success" if result.get("success") else "partial"
        log_action("social_post_executed", overall_status, task_id,
                   f"Platforms: {platforms} | Results: {result.get('results', {})}",
                   actor="orchestrator")

        # Append post IDs to Social_Summary.md post log
        from config import SOCIAL_DIR, SOCIAL_SUMMARY_FILE
        SOCIAL_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for platform, res in result.get("results", {}).items():
            if res.get("success"):
                post_id = (
                    res.get("post_id") or res.get("media_id") or res.get("tweet_id", "?")
                )
                row = (
                    f"| {timestamp} | {platform} | {post_id} "
                    f"| {text[:60].replace('|', '-')}{'…' if len(text) > 60 else ''} |\n"
                )
                if SOCIAL_SUMMARY_FILE.exists():
                    with open(SOCIAL_SUMMARY_FILE, "a", encoding="utf-8") as fh:
                        fh.write(row)

        return result.get("success", False)

    @staticmethod
    def _create_invoice_hitl(task_id: str, invoice_id: int, partner: str, amount: float):
        """Write a HITL invoice-approval request to Pending_Approval/."""
        PENDING_APPROVAL_DIR.mkdir(parents=True, exist_ok=True)
        content = (
            "---\n"
            "type: invoice_approval\n"
            f"task_id: {task_id}\n"
            f"invoice_id: {invoice_id}\n"
            f"partner: {partner}\n"
            f"amount: {amount:.2f}\n"
            "status: pending\n"
            f"reason: Amount ${amount:.2f} exceeds $500 HITL threshold\n"
            "---\n\n"
            f"# Invoice Approval Required\n\n"
            f"**Partner:** {partner}  \n"
            f"**Amount:** ${amount:.2f}  \n"
            f"**Odoo Invoice ID:** {invoice_id}  \n\n"
            "## Action\n"
            "Move this file to `Approved/` to post the invoice in Odoo.\n"
        )
        hitl_path = PENDING_APPROVAL_DIR / f"INVOICE_APPROVAL_{task_id}.md"
        hitl_path.write_text(content, encoding="utf-8")
        logger.info("Invoice HITL request created: %s", hitl_path.name)

    @staticmethod
    def _execute_invoice_approval(fm: dict, task_id: str) -> bool:
        """Handle an approved invoice_approval HITL file — post the invoice."""
        invoice_id = fm.get("invoice_id")
        partner    = fm.get("partner", "Unknown")
        amount     = float(fm.get("amount", 0))

        if not invoice_id:
            logger.error("Invoice approval missing invoice_id for task %s", task_id)
            return False

        logger.info("Posting approved invoice #%s for %s $%.2f", invoice_id, partner, amount)
        result = with_retry(
            lambda: post_invoice(int(invoice_id)),
            label="odoo_post_approved_invoice",
        )
        log_action("odoo_invoice_approved", "success", task_id,
                   result.get("message", ""), actor="orchestrator")

        if result.get("success"):
            log_transaction(
                f"Invoice #{invoice_id} posted (HITL approved) — {partner}",
                amount,
                task_id,
            )

        return result.get("success", False)

    # ── Error Recovery ────────────────────────────────────────────────────

    @staticmethod
    def _quarantine_plan(plan_path: Path, task_id: str, reason: str):
        """Move a failed plan to /Quarantine and notify the Dashboard.

        Called when all retries are exhausted and the failure is not a simple
        connectivity issue (e.g., auth error, malformed data).  A human must
        inspect the quarantined file before re-queuing.
        """
        QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)
        quarantine_path = QUARANTINE_DIR / plan_path.name
        try:
            if plan_path.exists():
                shutil.move(str(plan_path), str(quarantine_path))
            logger.warning("Plan quarantined: %s — %s", plan_path.name, reason)
        except Exception as mv_err:
            logger.error("Could not move plan to Quarantine: %s", mv_err)

        log_action("plan_quarantined", "failed", task_id, reason[:200], actor="orchestrator")
        ApprovedHandler._notify_dashboard_error(
            task_id, f"Quarantined after retries — {reason[:120]}"
        )

    @staticmethod
    def _queue_plan(plan_path: Path, task_id: str, reason: str):
        """Move a plan to /Queued for automatic retry on next orchestrator start.

        Called when all retries fail due to a transient connectivity error
        (e.g., Odoo / social API unreachable).  The startup recovery pass
        will move Queued plans back to Approved/ and re-attempt execution.
        """
        QUEUED_DIR.mkdir(parents=True, exist_ok=True)
        queued_path = QUEUED_DIR / plan_path.name
        try:
            if plan_path.exists():
                shutil.move(str(plan_path), str(queued_path))
            logger.info("Plan queued for later retry: %s — %s", plan_path.name, reason)
        except Exception as mv_err:
            logger.error("Could not move plan to Queued: %s", mv_err)

        log_action("plan_queued", "pending", task_id, reason[:200], actor="orchestrator")
        ApprovedHandler._notify_dashboard_error(
            task_id, f"Queued (API down) — will retry at startup: {reason[:100]}"
        )

    @staticmethod
    def _notify_dashboard_error(task_id: str, reason: str):
        """Append an error/alert line to Dashboard.md → Recent Activity."""
        try:
            if not DASHBOARD_FILE.exists():
                return
            text = DASHBOARD_FILE.read_text(encoding="utf-8")
            timestamp = datetime.now(timezone.utc).isoformat()
            alert_line = (
                f"- [{timestamp}] ⚠ ERROR task {task_id}: {reason}\n"
            )
            if "## Recent Activity" in text:
                text = text.replace(
                    "## Recent Activity\n",
                    f"## Recent Activity\n{alert_line}",
                )
            else:
                text += f"\n## Recent Activity\n{alert_line}"
            DASHBOARD_FILE.write_text(text, encoding="utf-8")
        except Exception as dash_err:
            logger.error("Failed to write error to Dashboard: %s", dash_err)

    @staticmethod
    def _update_dashboard(task_id: str, had_mcp: bool):
        """Update Dashboard.md with completion info."""
        try:
            if not DASHBOARD_FILE.exists():
                return

            text = DASHBOARD_FILE.read_text(encoding="utf-8")
            timestamp = datetime.now(timezone.utc).isoformat()
            action_desc = "MCP action executed" if had_mcp else "Plan completed (internal)"

            # Increment completed counter
            text = re.sub(
                r"Completed Items:\s*(\d+)",
                lambda m: f"Completed Items: {int(m.group(1)) + 1}",
                text,
            )

            # Append activity
            activity_line = f"- [{timestamp}] {action_desc}: task {task_id}\n"
            if "## Recent Activity" in text:
                text = text.replace(
                    "## Recent Activity\n",
                    f"## Recent Activity\n{activity_line}",
                )
            else:
                text += f"\n## Recent Activity\n{activity_line}"

            DASHBOARD_FILE.write_text(text, encoding="utf-8")
        except Exception as e:
            logger.error("Failed to update dashboard: %s", e)


# ── Gmail Polling Thread ────────────────────────────────────────────────────

def gmail_poll_loop(watcher: GmailWatcher, stop_event: threading.Event):
    """Background thread that polls Gmail periodically."""
    logger.info("Gmail polling started (interval: %ds)", GMAIL_POLL_INTERVAL_SECONDS)
    while not stop_event.is_set():
        try:
            new_files = watcher.poll()
            if new_files:
                logger.info("Gmail: %d new tasks created", len(new_files))
        except Exception as e:
            logger.error("Gmail poll error: %s", e)

        stop_event.wait(GMAIL_POLL_INTERVAL_SECONDS)
    logger.info("Gmail polling stopped")


# ── Startup Recovery ────────────────────────────────────────────────────────

def recover_pending():
    """On startup, check for unprocessed files and resume."""
    # Check Needs_Action for unrouted tasks (not yet domain-classified)
    for f in NEEDS_ACTION_DIR.glob("*.md"):
        if f.name.endswith("_metadata.md"):
            continue
        fm, _ = parse_frontmatter(f)
        if fm.get("status") in ("new", ""):
            logger.info("Recovery: routing unprocessed task %s", f.name)
            try:
                routed = route_file(f)
                process_needs_action_file(routed)
            except Exception as e:
                logger.error("Recovery failed for %s: %s", f.name, e)

    # Check domain subfolders for tasks that were routed but not planned
    for domain_dir in (PERSONAL_NEEDS_ACTION_DIR, BUSINESS_NEEDS_ACTION_DIR):
        for f in domain_dir.glob("*.md"):
            fm, _ = parse_frontmatter(f)
            if fm.get("status") in ("new", ""):
                logger.info("Recovery: planning routed task %s", f.name)
                try:
                    process_needs_action_file(f)
                except Exception as e:
                    logger.error("Recovery failed for %s: %s", f.name, e)

    # Check Approved for unexecuted plans
    handler = ApprovedHandler()
    for f in APPROVED_DIR.glob("*.md"):
        logger.info("Recovery: found unapproved plan %s", f.name)
        handler._execute_plan(f)

    # Drain Queued/ — plans that failed due to API being down last time
    for f in QUEUED_DIR.glob("*.md"):
        logger.info("Recovery: retrying previously queued plan %s", f.name)
        approved_path = APPROVED_DIR / f.name
        try:
            shutil.move(str(f), str(approved_path))
            handler._execute_plan(approved_path)
        except Exception as e:
            logger.error("Recovery failed for queued plan %s: %s", f.name, e)


# ── Main ────────────────────────────────────────────────────────────────────

def main():
    ensure_directories()

    # Purge log files older than the retention window
    purge_old_logs()

    # Update Dashboard to Gold tier
    if DASHBOARD_FILE.exists():
        text = DASHBOARD_FILE.read_text(encoding="utf-8")
        for old, new in [("Bronze Tier", "Gold Tier"), ("Silver Tier", "Gold Tier")]:
            text = text.replace(old, new)
        DASHBOARD_FILE.write_text(text, encoding="utf-8")

    logger.info("=" * 60)
    logger.info("Gold-Tier Orchestrator starting")
    logger.info("=" * 60)

    # Recovery pass
    recover_pending()

    # Set up file watchers
    observer = Observer()
    observer.schedule(InboxHandler(), str(INBOX_DIR), recursive=False)
    observer.schedule(NeedsActionHandler(), str(NEEDS_ACTION_DIR), recursive=False)
    observer.schedule(ApprovedHandler(), str(APPROVED_DIR), recursive=False)
    observer.start()
    logger.info("Watching: Inbox/, Needs_Action/, Personal/Needs_Action/, Business/Needs_Action/, Approved/")

    # Start Gmail polling in background
    gmail_watcher = GmailWatcher()
    stop_event = threading.Event()
    gmail_thread = threading.Thread(
        target=gmail_poll_loop,
        args=(gmail_watcher, stop_event),
        daemon=True,
    )
    gmail_thread.start()

    log_action("orchestrator", "success", "startup", "Gold-Tier Orchestrator started",
               actor="orchestrator")

    try:
        while True:
            time.sleep(ORCHESTRATOR_SCAN_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logger.info("Shutting down orchestrator...")
        stop_event.set()
        observer.stop()

    gmail_thread.join(timeout=5)
    observer.join()
    log_action("orchestrator", "success", "shutdown", "Gold-Tier Orchestrator stopped",
               actor="orchestrator")
    logger.info("Orchestrator stopped.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Gold-Tier AI Employee Orchestrator")
    parser.add_argument(
        "--run-audit",
        action="store_true",
        help="Generate the weekly CEO briefing and exit (does not start the watcher loop)",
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
    else:
        main()
