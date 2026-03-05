"""Cloud Orchestrator — Platinum Tier.

Runs on the 24/7 cloud VM.  Handles intake, triage, domain routing, plan
generation, and DRAFT creation.  Never calls live MCP APIs.

Work-zone responsibilities
--------------------------
Cloud (this orchestrator):
  - Watches Inbox/ for new tasks
  - Routes tasks via domain_router (personal / business / cross)
  - Stamps zone: cloud or zone: local on every plan
  - zone: cloud plans  -> writes CLOUD_DRAFT_<id>.md to Pending_Approval/
  - zone: local plans  -> writes LOCAL_HANDOFF_<id>.md to Updates/
    (picked up by the local-to-cloud sync and moved to local Approved/)

Local (orchestrator.py):
  - Reads LOCAL_HANDOFF files from Updates/ after sync
  - Executes zone: local plans with full MCP access (invoices, posts, etc.)
  - Writes approved results back through the normal HITL flow

Security guarantee:
  This module does NOT import social_mcp_server or mcp_browser_server.
  It will not make social or browser MCP calls from the cloud VM.

  Odoo invoice CREATION (not posting) is permitted when ODOO_MODE=cloud
  is set in .env.odoo.  odoo_mcp_server is imported lazily inside
  _handle_cloud_invoice_draft() only in that case.  post_invoice() is
  blocked at the MCP server level; posting always happens on local.

Usage:
    python orchestrator_cloud.py          # Start cloud watcher loop
    python orchestrator_cloud.py --help
"""

import argparse
import logging
import os
import re
import shutil
import sys
import time
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    INBOX_DIR,
    NEEDS_ACTION_DIR,
    PLANS_DIR,
    PENDING_APPROVAL_DIR,
    APPROVED_DIR,
    DONE_DIR,
    UPDATES_DIR,
    CLOUD_DRY_RUN,
    GMAIL_POLL_INTERVAL_SECONDS,
    ORCHESTRATOR_SCAN_INTERVAL_SECONDS,
    ensure_directories,
)
from logger import log_action, purge_old_logs
from planner import process_needs_action_file, parse_frontmatter
from domain_router import route_file
from zone_router import ZONE_CLOUD, ZONE_LOCAL, read_zone, classify_zone
from claim_by_move import claim, release, AGENT_CLOUD, write_handoff_signal


# ── Cloud dry-run enforcement ─────────────────────────────────────────────────

def _assert_cloud_dry_run() -> None:
    """Raise RuntimeError if the cloud is misconfigured for live execution.

    Checks:
    1. CLOUD_DRY_RUN must be True in config.py.
    2. social_mcp_server and mcp_browser_server must NOT be in sys.modules.
       These are always forbidden on cloud.
    3. odoo_mcp_server is permitted ONLY when ODOO_MODE=cloud in environment
       (restricts it to create_invoice/get_balance; post_invoice is blocked
       at the MCP server level).  At startup it is never imported yet, so
       this check passes; the lazy import in _handle_cloud_invoice_draft()
       is safe.

    Called at module load time so misconfiguration fails loudly at startup.
    """
    if not CLOUD_DRY_RUN:
        raise RuntimeError(
            "SECURITY VIOLATION: CLOUD_DRY_RUN is False in config.py. "
            "The cloud orchestrator must never run in live-execution mode. "
            "Set CLOUD_DRY_RUN = True or use orchestrator_local.py instead."
        )
    # social and browser MCPs are never permitted on cloud
    _FORBIDDEN_MODULES = ("social_mcp_server", "mcp_browser_server")
    loaded = [m for m in _FORBIDDEN_MODULES if m in sys.modules]
    if loaded:
        raise RuntimeError(
            f"SECURITY VIOLATION: Forbidden MCP module(s) detected in cloud process: "
            f"{loaded}. social_mcp_server and mcp_browser_server must never run on cloud."
        )


_assert_cloud_dry_run()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("orchestrator_cloud")

ACTOR = "orchestrator_cloud"


# ── Inbox Handler — identical behaviour to local orchestrator ─────────────────

class InboxHandler(FileSystemEventHandler):
    """Watches Inbox/ and copies new files to Needs_Action/ with metadata."""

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
            task_id   = str(uuid4())[:8]
            timestamp = datetime.now(timezone.utc).isoformat()

            dest = NEEDS_ACTION_DIR / source.name
            shutil.copy2(source, dest)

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
            logger.info("[Cloud] Inbox -> Needs_Action/: %s", task_id)
            log_action("file_drop", "success", task_id,
                       f"Cloud intake: {source.name}", actor=ACTOR)

        except Exception as exc:
            logger.error("[Cloud] Inbox processing failed: %s", exc)
            log_action("file_drop", "failed", "unknown", str(exc), actor=ACTOR)


# ── Needs_Action Handler — domain route + plan generation ─────────────────────

class NeedsActionHandler(FileSystemEventHandler):
    """Watches Needs_Action/ for new task files, routes domain, generates plans."""

    def on_created(self, event):
        if event.is_directory:
            return
        filepath = Path(event.src_path)
        if filepath.suffix != ".md" or filepath.name.endswith("_metadata.md"):
            return
        time.sleep(1)
        if not filepath.exists():
            return

        logger.info("[Cloud] New task: %s", filepath.name)

        # Atomically claim the file before processing (prevents duplicate work
        # when multiple processes or synced agents see the same Needs_Action/ file)
        claimed = claim(filepath, AGENT_CLOUD)
        if claimed is None:
            logger.info("[Cloud] Task already claimed — skipping: %s", filepath.name)
            return

        try:
            routed_path = route_file(claimed)      # stamps domain: AND zone:
            plan_path   = process_needs_action_file(routed_path)
            if plan_path:
                logger.info("[Cloud] Plan generated: %s (zone=%s)",
                            plan_path.name, read_zone(plan_path))
        except Exception as exc:
            logger.error("[Cloud] Plan generation failed for %s: %s", claimed.name, exc)
            release(claimed, AGENT_CLOUD, reason=str(exc))


# ── Cloud Approved Handler — DRAFT mode, no live MCP calls ────────────────────

class CloudApprovedHandler(FileSystemEventHandler):
    """Watches Approved/ for plans — creates drafts instead of executing live.

    zone: cloud  -> writes CLOUD_DRAFT_<id>.md to Pending_Approval/ for human
                   review; the draft contains the extracted action content.
    zone: local  -> writes LOCAL_HANDOFF_<id>.md to Updates/ so the local
                   machine can pick it up via vault sync and execute it.
    """

    def on_created(self, event):
        if event.is_directory:
            return
        filepath = Path(event.src_path)
        if filepath.suffix != ".md":
            return
        time.sleep(0.5)
        if not filepath.exists():
            return

        logger.info("[Cloud] Approved plan detected: %s", filepath.name)
        self._handle_plan(filepath)

    def _handle_plan(self, plan_path: Path):
        task_id = plan_path.stem.replace("PLAN_", "")
        try:
            fm, body = parse_frontmatter(plan_path)
            task_id  = fm.get("task_id", task_id)
            zone     = fm.get("zone") or classify_zone(body)

            log_action("plan_approved_cloud", "pending", task_id,
                       f"Cloud received plan: zone={zone}", actor=ACTOR)

            # Invoice creation is allowed on cloud when ODOO_MODE=cloud.
            # The cloud VM drafts the invoice; local posts it after HITL approval.
            odoo_mode = os.environ.get("ODOO_MODE", "local").lower()
            if "ODOO_CREATE_INVOICE:" in body and odoo_mode == "cloud":
                self._handle_cloud_invoice_draft(plan_path, task_id, fm, body)
            elif zone == ZONE_CLOUD:
                self._write_cloud_draft(plan_path, task_id, fm, body)
            else:
                # zone: local (or unzoned) — hand off to local machine
                self._write_local_handoff(plan_path, task_id, fm, body)

            # Move the approved plan to Done/ on cloud side
            done_path = DONE_DIR / plan_path.name
            shutil.move(str(plan_path), str(done_path))
            logger.info("[Cloud] Plan handled and moved to Done/: %s", plan_path.name)

        except Exception as exc:
            logger.error("[Cloud] Failed to handle plan %s: %s", plan_path.name, exc)
            log_action("plan_approved_cloud", "failed", task_id, str(exc), actor=ACTOR)

    def _handle_cloud_invoice_draft(
        self, plan_path: Path, task_id: str, fm: dict, body: str
    ):
        """Create an Odoo draft invoice on the cloud VM and queue HITL for posting.

        Parses ODOO_CREATE_INVOICE: block from the plan body, calls
        create_invoice() (allowed in ODOO_MODE=cloud), then writes a
        LOCAL_HANDOFF with type: invoice_approval so the local machine
        can post it after human approval.

        Plan body format::

            ODOO_CREATE_INVOICE:
              partner: Acme Corp
              amount: 1200.00
              description: Web development — Feb 2026
        """
        # Parse the ODOO_CREATE_INVOICE: block
        pattern = re.compile(
            r"ODOO_CREATE_INVOICE:\s*\n"
            r"(?:[ \t]+partner:\s*(.+)\n)?"
            r"(?:[ \t]+amount:\s*([0-9.]+)\n)?"
            r"(?:[ \t]+description:\s*(.+)\n)?",
            re.MULTILINE,
        )
        match = pattern.search(body)
        if not match:
            logger.warning(
                "[Cloud] ODOO_CREATE_INVOICE: block found but could not be parsed "
                "in %s — falling back to local handoff", plan_path.name
            )
            self._write_local_handoff(plan_path, task_id, fm, body)
            return

        partner     = (match.group(1) or "Unknown").strip()
        amount      = float(match.group(2) or 0)
        description = (match.group(3) or f"Services — {partner}").strip()

        logger.info(
            "[Cloud] Creating Odoo draft invoice: partner=%s amount=%.2f",
            partner, amount
        )

        # Lazy import — only happens when ODOO_MODE=cloud is confirmed
        try:
            from odoo_mcp_server import create_invoice  # noqa: PLC0415
        except ImportError as exc:
            logger.error("[Cloud] Cannot import odoo_mcp_server: %s", exc)
            log_action("cloud_invoice_draft", "failed", task_id,
                       f"odoo_mcp_server import failed: {exc}", actor=ACTOR)
            self._write_local_handoff(plan_path, task_id, fm, body)
            return

        result = create_invoice(partner, amount, description)

        if not result.get("success"):
            logger.error("[Cloud] create_invoice failed: %s", result.get("error"))
            log_action("cloud_invoice_draft", "failed", task_id,
                       result.get("error", "unknown"), actor=ACTOR)
            # Fall back: hand off to local so it can retry
            self._write_local_handoff(plan_path, task_id, fm, body)
            return

        invoice_id = result["invoice_id"]
        logger.info("[Cloud] Draft invoice created: id=%s", invoice_id)
        log_action("cloud_invoice_draft", "success", task_id,
                   f"Draft invoice #{invoice_id} for {partner} ${amount:.2f}",
                   actor=ACTOR)

        # Write LOCAL_HANDOFF as type: invoice_approval so local can post it
        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        domain    = fm.get("domain", "business")
        timestamp = datetime.now(timezone.utc).isoformat()

        content = (
            "---\n"
            "type: invoice_approval\n"
            f"task_id: {task_id}\n"
            "zone: local\n"
            f"domain: {domain}\n"
            f"invoice_id: {invoice_id}\n"
            f"partner: {partner}\n"
            f"amount: {amount:.2f}\n"
            f"origin: cloud\n"
            f"created_at: {timestamp}\n"
            "status: pending\n"
            f"reason: Draft invoice #{invoice_id} created on cloud VM — "
            "move to Approved/ to post\n"
            "---\n\n"
            f"# Invoice Approval — Task `{task_id}`\n\n"
            f"**Partner:** {partner}  \n"
            f"**Amount:** ${amount:.2f}  \n"
            f"**Description:** {description}  \n"
            f"**Odoo Invoice ID:** `{invoice_id}`  \n"
            f"**Created on:** Cloud VM ({timestamp})  \n\n"
            "## Action Required\n\n"
            "1. Open Odoo and verify draft invoice looks correct.\n"
            f"2. Move this file to `Approved/` to trigger `post_invoice({invoice_id})`.\n"
            "3. The local orchestrator will post the invoice and log the transaction.\n\n"
            "**To reject:** delete this file.  The draft invoice will remain in "
            "Odoo and can be cancelled manually.\n"
        )
        handoff_path = UPDATES_DIR / f"LOCAL_HANDOFF_{task_id}.md"
        handoff_path.write_text(content, encoding="utf-8")
        logger.info("[Cloud] Invoice approval handoff created: %s", handoff_path.name)
        log_action("local_handoff_created", "hitl_pending", task_id,
                   f"Invoice #{invoice_id} queued for local posting approval",
                   actor=ACTOR)

        write_handoff_signal(
            task_id=task_id,
            handoff_file=f"Updates/{handoff_path.name}",
            source_agent=ACTOR,
        )

    def _write_cloud_draft(self, plan_path: Path, task_id: str, fm: dict, body: str):
        """Write a cloud-generated draft to Pending_Approval/ for human review."""
        PENDING_APPROVAL_DIR.mkdir(parents=True, exist_ok=True)

        # Extract any EMAIL_DRAFT or SOCIAL_DRAFT blocks from the body
        draft_content = _extract_draft_content(body)
        subject = fm.get("subject", fm.get("task_id", task_id))
        domain  = fm.get("domain", "business")
        timestamp = datetime.now(timezone.utc).isoformat()

        content = (
            "---\n"
            "type: cloud_draft\n"
            f"task_id: {task_id}\n"
            f"zone: cloud\n"
            f"domain: {domain}\n"
            f"subject: {subject}\n"
            f"generated_at: {timestamp}\n"
            "status: pending\n"
            "reason: Cloud-generated draft — review and approve or edit before sending\n"
            "---\n\n"
            f"# Cloud Draft — Task `{task_id}`\n\n"
            f"**Subject:** {subject}  \n"
            f"**Domain:** {domain}  \n"
            f"**Generated by:** Cloud Orchestrator  \n\n"
            "## Draft Content\n\n"
            f"{draft_content}\n\n"
            "## Original Plan Body\n\n"
            f"```\n{body[:2000]}\n```\n\n"
            "## Action\n"
            "- **Approve draft**: review content above, then move this file to `Approved/`\n"
            "- **Edit draft**: modify content in **Draft Content** section, then move to `Approved/`\n"
            "- **Reject**: delete this file\n"
        )
        draft_path = PENDING_APPROVAL_DIR / f"CLOUD_DRAFT_{task_id}.md"
        draft_path.write_text(content, encoding="utf-8")
        logger.info("[Cloud] Draft created: %s", draft_path.name)
        log_action("cloud_draft_created", "hitl_pending", task_id,
                   f"Draft ready for review: {draft_path.name}", actor=ACTOR)

    def _write_local_handoff(self, plan_path: Path, task_id: str, fm: dict, body: str):
        """Write a LOCAL_HANDOFF file to Updates/ for the local machine to execute."""
        UPDATES_DIR.mkdir(parents=True, exist_ok=True)

        domain    = fm.get("domain", "business")
        subject   = fm.get("subject", task_id)
        timestamp = datetime.now(timezone.utc).isoformat()

        content = (
            "---\n"
            "type: local_handoff\n"
            f"task_id: {task_id}\n"
            "zone: local\n"
            f"domain: {domain}\n"
            f"subject: {subject}\n"
            f"origin: cloud\n"
            f"created_at: {timestamp}\n"
            "status: pending_local_execution\n"
            "reason: Plan requires local execution (live API / secrets needed)\n"
            "---\n\n"
            f"# Local Execution Handoff — Task `{task_id}`\n\n"
            f"**Subject:** {subject}  \n"
            f"**Domain:** {domain}  \n"
            f"**Origin:** Cloud Orchestrator  \n\n"
            "## Plan Body\n\n"
            f"{body}\n\n"
            "## Instructions for Local Machine\n"
            "1. This file was generated on the cloud VM and synced to your local vault.\n"
            "2. Review the plan body above.\n"
            "3. If approved, move this file to `Approved/` on your local machine.\n"
            "4. The local orchestrator will execute the MCP actions.\n"
        )
        handoff_path = UPDATES_DIR / f"LOCAL_HANDOFF_{task_id}.md"
        handoff_path.write_text(content, encoding="utf-8")
        logger.info("[Cloud] Local handoff created: %s", handoff_path.name)
        log_action("local_handoff_created", "pending", task_id,
                   f"Handoff queued for local sync: {handoff_path.name}", actor=ACTOR)

        # Write a signal so the local agent knows a handoff is ready
        write_handoff_signal(
            task_id=task_id,
            handoff_file=f"Updates/{handoff_path.name}",
            source_agent=ACTOR,
        )


# ── Helpers ───────────────────────────────────────────────────────────────────

def _extract_draft_content(body: str) -> str:
    """Pull out EMAIL_DRAFT:, SOCIAL_DRAFT:, or other draft blocks from a plan body.

    Returns the content block if found, or the full body trimmed to 1500 chars.
    """
    # Look for explicit draft markers
    for marker in ("EMAIL_DRAFT:", "SOCIAL_DRAFT:", "DRAFT_CONTENT:", "REPLY_DRAFT:"):
        if marker in body:
            idx = body.index(marker) + len(marker)
            snippet = body[idx:idx + 2000].strip()
            return snippet

    # Fallback: use the body up to a reasonable length
    return body[:1500].strip()


# ── Startup recovery — move queued Updates/ handoffs to log ──────────────────

def recover_pending_handoffs():
    """Log any LOCAL_HANDOFF files left in Updates/ from a previous run."""
    if not UPDATES_DIR.exists():
        return
    pending = list(UPDATES_DIR.glob("LOCAL_HANDOFF_*.md"))
    if pending:
        logger.info("[Cloud] %d pending local handoff(s) awaiting sync.", len(pending))
        for p in pending:
            log_action("local_handoff_pending", "pending", p.stem,
                       "Handoff file awaiting local sync pickup", actor=ACTOR)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Platinum-Tier Cloud Orchestrator — triage and draft mode only"
    )
    parser.add_argument(
        "--no-gmail", action="store_true",
        help="Skip Gmail polling (useful if Gmail credentials not on cloud VM)",
    )
    args = parser.parse_args()

    ensure_directories()
    purge_old_logs()
    recover_pending_handoffs()

    logger.info("=" * 60)
    logger.info("Platinum-Tier Cloud Orchestrator starting")
    logger.info("Mode: DRAFT ONLY — no live MCP calls")
    logger.info("Watching: Inbox/ | Needs_Action/ | Approved/")
    logger.info("=" * 60)

    log_action("startup", "success", "cloud_orchestrator",
               "Platinum Cloud Orchestrator started (draft mode)", actor=ACTOR)

    observer = Observer()
    observer.schedule(InboxHandler(),        str(INBOX_DIR),       recursive=False)
    observer.schedule(NeedsActionHandler(),  str(NEEDS_ACTION_DIR), recursive=False)
    observer.schedule(CloudApprovedHandler(), str(APPROVED_DIR),    recursive=False)
    observer.start()

    # Optional Gmail polling (only if --no-gmail not set and credentials exist)
    gmail_thread = None
    if not args.no_gmail:
        try:
            from gmail_watcher import GmailWatcher
            from config import GMAIL_CLIENT_SECRET
            if GMAIL_CLIENT_SECRET.exists():
                gw = GmailWatcher()
                gmail_thread = threading.Thread(
                    target=_gmail_loop,
                    args=(gw,),
                    daemon=True,
                    name="gmail_watcher",
                )
                gmail_thread.start()
                logger.info("[Cloud] Gmail watcher started")
            else:
                logger.info("[Cloud] Gmail credentials not found — skipping Gmail polling")
        except Exception as exc:
            logger.warning("[Cloud] Gmail watcher unavailable: %s", exc)

    try:
        while True:
            time.sleep(ORCHESTRATOR_SCAN_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        logger.info("[Cloud] Shutting down...")
    finally:
        observer.stop()
        observer.join()
        log_action("shutdown", "success", "cloud_orchestrator",
                   "Cloud Orchestrator shut down cleanly", actor=ACTOR)


def _gmail_loop(gw):
    """Run Gmail polling in a background thread."""
    while True:
        try:
            gw.poll()
        except Exception as exc:
            logger.warning("[Cloud] Gmail poll error: %s", exc)
        time.sleep(GMAIL_POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
