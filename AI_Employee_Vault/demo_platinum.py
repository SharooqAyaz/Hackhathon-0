#!/usr/bin/env python3
"""
demo_platinum.py — Platinum Tier Offline Resilience Demo

Demonstrates the full cloud-local split with offline recovery:

  Phase 1 [CLOUD]        Test task dropped into Inbox/
  Phase 2 [CLOUD]        Route domain + zone, generate plan
  Phase 3 [CLOUD]        Create Odoo draft invoice (cloud VM)
  Phase 4 [CLOUD]        Write LOCAL_HANDOFF to Updates/
  Phase 5 [LOCAL OFFLINE] Local machine simulated offline — no action taken
  Phase 6 [SYNC]         Vault sync delivers Updates/ handoff to local
  Phase 7 [LOCAL BOOT]   offline_recovery scans and surfaces pending items
  Phase 8 [HUMAN]        Human approval simulated — file moved to Approved/
  Phase 9 [LOCAL EXEC]   ApprovedHandler executes (dry-run or live)
  Phase 10 [RESULTS]     Audit log tail + summary

Usage
-----
    python demo_platinum.py               # full dry-run (no live Odoo/social calls)
    python demo_platinum.py --live        # attempt real Odoo calls (requires .env.odoo)
    python demo_platinum.py --no-cleanup  # keep demo files in vault for inspection
    python demo_platinum.py --task invoice  # default: invoice flow
    python demo_platinum.py --task social   # social post flow (no Odoo)
"""

import argparse
import json
import logging
import os
import re
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    INBOX_DIR,
    NEEDS_ACTION_DIR,
    PLANS_DIR,
    APPROVED_DIR,
    UPDATES_DIR,
    DONE_DIR,
    PENDING_APPROVAL_DIR,
    SIGNALS_DIR,
    LOGS_DIR,
    ensure_directories,
)
from logger import log_action
from offline_recovery import recover_on_startup

logging.basicConfig(
    level=logging.WARNING,           # Quiet background logging during demo
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("demo_platinum")

ACTOR = "demo_platinum"

# ── ANSI colours (Windows-safe: only used if terminal supports it) ─────────────
_USE_COLOUR = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None

def _c(code: str, text: str) -> str:
    if not _USE_COLOUR:
        return text
    return f"\033[{code}m{text}\033[0m"

CYAN   = lambda t: _c("36", t)
GREEN  = lambda t: _c("32", t)
YELLOW = lambda t: _c("33", t)
BOLD   = lambda t: _c("1", t)
DIM    = lambda t: _c("2", t)


# ── Demo helpers ──────────────────────────────────────────────────────────────

_DEMO_FILES: list[Path] = []   # track files to clean up


def _phase(number: int, zone: str, title: str) -> None:
    """Print a phase banner."""
    width = 62
    tag = f"[{zone}]"
    header = f"  Phase {number}  {tag:15s}  {title}"
    print("\n" + BOLD("=" * width))
    print(BOLD(header))
    print(BOLD("=" * width))


def _step(msg: str) -> None:
    print(f"  {CYAN('>>>')} {msg}")


def _ok(msg: str) -> None:
    print(f"  {GREEN('[OK]')} {msg}")


def _note(msg: str) -> None:
    print(f"  {YELLOW('[NOTE]')} {msg}")


def _pause(seconds: float = 0.3) -> None:
    time.sleep(seconds)


def _track(path: Path) -> Path:
    """Register a file for cleanup."""
    _DEMO_FILES.append(path)
    return path


# ── Phase implementations ─────────────────────────────────────────────────────

def phase1_drop_task(task_type: str) -> tuple[str, Path]:
    """Phase 1 — Simulate email arriving as a task file in Inbox/."""
    task_id   = str(uuid4())[:8]
    timestamp = datetime.now(timezone.utc).isoformat()

    if task_type == "invoice":
        subject  = "Invoice request: Acme Corp web services"
        body = (
            f"# Invoice Request\n\n"
            f"Client email received:\n\n"
            f"> Hi, please invoice Acme Corp for the web development work "
            f"completed in February 2026. Amount: $1,200.00.\n\n"
            f"ODOO_CREATE_INVOICE:\n"
            f"  partner: Acme Corp\n"
            f"  amount: 1200.00\n"
            f"  description: Web development services — February 2026\n"
        )
    else:  # social
        subject  = "LinkedIn post: AI Employee launch announcement"
        body = (
            f"# Social Post Request\n\n"
            f"Please post the following on LinkedIn:\n\n"
            f"SOCIAL_DRAFT:\n"
            f"Excited to announce the launch of our AI Employee system!\n"
            f"Powered by Claude — handling emails, invoices, and social media\n"
            f"autonomously with full human-in-the-loop oversight.\n"
            f"#AI #Automation #ProductLaunch\n"
        )

    content = (
        "---\n"
        f"id: {task_id}\n"
        "source: email\n"
        f"timestamp: {timestamp}\n"
        "status: new\n"
        f"subject: {subject}\n"
        "---\n\n"
        f"{body}"
    )

    ensure_directories()
    inbox_path = INBOX_DIR / f"EMAIL_{task_id}.md"
    inbox_path.write_text(content, encoding="utf-8")
    _track(inbox_path)

    _step(f"Task file created in Inbox/: EMAIL_{task_id}.md")
    _step(f"Subject: {subject}")
    log_action("demo_task_drop", "success", task_id, subject, actor=ACTOR)
    return task_id, inbox_path


def phase2_cloud_route(task_id: str, inbox_path: Path) -> Path:
    """Phase 2 — Cloud routes and generates a plan."""
    _step("Cloud NeedsActionHandler picks up the task ...")
    _pause()

    # Copy to Needs_Action with metadata header (as the InboxHandler would)
    na_path = NEEDS_ACTION_DIR / inbox_path.name
    shutil.copy2(inbox_path, na_path)
    _track(na_path)

    # Add domain/zone stamps (simulate domain_router + zone_router)
    original = na_path.read_text(encoding="utf-8")
    if "---" in original:
        stamped = original.replace(
            "status: new",
            "status: routed\ndomain: business\nzone: local",
        )
        na_path.write_text(stamped, encoding="utf-8")

    _ok(f"Task routed: domain=business, zone=local")
    log_action("demo_route", "success", task_id, "domain=business zone=local", actor=ACTOR)

    # Generate plan
    plan_name = f"PLAN_{task_id}.md"
    plan_content = na_path.read_text(encoding="utf-8")  # plan = enriched task
    plan_path = PLANS_DIR / plan_name
    plan_path.write_text(plan_content, encoding="utf-8")
    _track(plan_path)

    _ok(f"Plan generated: {plan_name}")
    return plan_path


def phase3_cloud_invoice_draft(task_id: str, plan_path: Path, dry_run: bool) -> "int | None":
    """Phase 3 — Cloud creates Odoo draft invoice (ODOO_MODE=cloud)."""
    plan_body = plan_path.read_text(encoding="utf-8")

    # Parse ODOO_CREATE_INVOICE: block
    match = re.search(
        r"ODOO_CREATE_INVOICE:\s*\n"
        r"(?:[ \t]+partner:\s*(.+)\n)?"
        r"(?:[ \t]+amount:\s*([0-9.]+)\n)?"
        r"(?:[ \t]+description:\s*(.+)\n)?",
        plan_body,
        re.MULTILINE,
    )
    if not match:
        _note("No ODOO_CREATE_INVOICE: block found — skipping invoice creation")
        return None

    partner     = (match.group(1) or "Unknown").strip()
    amount      = float(match.group(2) or 0)
    description = (match.group(3) or "Services").strip()

    _step(f"Creating Odoo draft invoice: {partner} / ${amount:.2f}")
    _pause()

    invoice_id: "int | None" = None

    if not dry_run:
        try:
            os.environ.setdefault("ODOO_MODE", "cloud")
            from odoo_mcp_server import create_invoice  # noqa: PLC0415
            result = create_invoice(partner, amount, description)
            if result.get("success"):
                invoice_id = result["invoice_id"]
                _ok(f"Draft invoice created in Odoo: id={invoice_id}")
            else:
                _note(f"Odoo returned error: {result.get('error')} — using mock id=9999")
                invoice_id = 9999
        except Exception as exc:
            _note(f"Odoo unavailable ({exc}) — using mock invoice_id=9999")
            invoice_id = 9999
    else:
        invoice_id = 9999   # mock id for dry-run
        _ok(f"[DRY-RUN] Mock draft invoice created: id={invoice_id}, partner={partner}, amount=${amount:.2f}")

    log_action("demo_create_invoice", "success", task_id,
               f"Draft invoice #{invoice_id} for {partner} ${amount:.2f}", actor=ACTOR)
    return invoice_id


def phase3_cloud_social_draft(task_id: str, plan_path: Path) -> str:
    """Phase 3 (social variant) — Cloud writes SOCIAL_DRAFT to Pending_Approval/."""
    plan_body = plan_path.read_text(encoding="utf-8")
    match = re.search(r"SOCIAL_DRAFT:\s*\n((?:.+\n?)+)", plan_body)
    draft_content = match.group(1).strip() if match else "Social post content here."

    _step("Cloud writing CLOUD_DRAFT to Pending_Approval/ ...")
    _pause()
    return draft_content


def phase4_write_handoff(
    task_id: str,
    plan_path: Path,
    invoice_id: "int | None",
    draft_content: str,
    task_type: str,
) -> Path:
    """Phase 4 — Cloud writes LOCAL_HANDOFF to Updates/."""
    _step("Cloud writing LOCAL_HANDOFF to Updates/ ...")
    _pause()

    timestamp = datetime.now(timezone.utc).isoformat()
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)

    if task_type == "invoice" and invoice_id is not None:
        content = (
            "---\n"
            "type: invoice_approval\n"
            f"task_id: {task_id}\n"
            "zone: local\n"
            "domain: business\n"
            f"invoice_id: {invoice_id}\n"
            "partner: Acme Corp\n"
            "amount: 1200.00\n"
            "origin: cloud\n"
            f"created_at: {timestamp}\n"
            "status: pending\n"
            f"reason: Draft invoice #{invoice_id} created on cloud VM — "
            "move to Approved/ to post\n"
            "---\n\n"
            f"# Invoice Approval — Task `{task_id}`\n\n"
            "**Partner:** Acme Corp  \n"
            "**Amount:** $1,200.00  \n"
            "**Description:** Web development services — February 2026  \n"
            f"**Odoo Invoice ID:** `{invoice_id}`  \n"
            f"**Created on cloud VM:** {timestamp}  \n\n"
            "## Action Required\n\n"
            "1. Open Odoo and verify draft invoice looks correct.\n"
            f"2. Move this file to `Approved/` to trigger `post_invoice({invoice_id})`.\n"
            "3. The local orchestrator will post the invoice and log the transaction.\n\n"
            "**To reject:** delete this file.\n"
        )
    else:
        content = (
            "---\n"
            "type: local_handoff\n"
            f"task_id: {task_id}\n"
            "zone: local\n"
            "domain: business\n"
            "origin: cloud\n"
            f"created_at: {timestamp}\n"
            "status: pending_local_execution\n"
            "reason: Social post draft ready for local publishing\n"
            "---\n\n"
            f"# Local Handoff — Task `{task_id}`\n\n"
            "**Action:** Publish LinkedIn post  \n"
            f"**Created on cloud VM:** {timestamp}  \n\n"
            "## Draft Content\n\n"
            f"{draft_content}\n\n"
            "## Instructions\n"
            "1. Review the draft content above.\n"
            "2. Edit if needed.\n"
            "3. Move this file to `Approved/` to publish.\n"
        )

    handoff_path = UPDATES_DIR / f"LOCAL_HANDOFF_{task_id}.md"
    handoff_path.write_text(content, encoding="utf-8")
    _track(handoff_path)
    _ok(f"LOCAL_HANDOFF_{task_id}.md written to Updates/")

    # Write HANDOFF signal
    SIGNALS_DIR.mkdir(parents=True, exist_ok=True)
    signal = {
        "event": "handoff_ready",
        "task_id": task_id,
        "timestamp": timestamp,
        "source_agent": "orchestrator_cloud",
        "target_agent": "orchestrator_local",
        "file": f"Updates/LOCAL_HANDOFF_{task_id}.md",
    }
    signal_path = SIGNALS_DIR / f"HANDOFF_{task_id}.json"
    signal_path.write_text(json.dumps(signal, indent=2), encoding="utf-8")
    _track(signal_path)
    _ok(f"Handoff signal written: HANDOFF_{task_id}.json")

    log_action("demo_handoff_written", "hitl_pending", task_id,
               f"Updates/LOCAL_HANDOFF_{task_id}.md", actor=ACTOR)
    return handoff_path


def phase5_local_offline() -> None:
    """Phase 5 — Simulate local machine being offline."""
    _step("Local machine is OFFLINE — cloud handoff queued in Updates/")
    _step("Cloud continues processing other emails ...")
    _note("(In production: local may be offline for hours or days)")
    _pause(0.5)


def phase6_vault_sync(task_id: str) -> None:
    """Phase 6 — Simulate vault sync delivering Updates/ to local."""
    _step("Vault sync running (git pull / Syncthing) ...")
    _pause(0.4)
    _ok(f"Updates/LOCAL_HANDOFF_{task_id}.md synced to local machine")
    _note("(In production: automated by cron or Syncthing real-time sync)")


def phase7_local_boot() -> None:
    """Phase 7 — Local machine reboots; offline_recovery runs."""
    _step("Local orchestrator starting up ...")
    _pause(0.3)
    _step("Running offline_recovery.recover_on_startup() ...")
    _pause(0.2)
    print()
    report = recover_on_startup(quiet=False)
    if report.total == 0:
        _note("No pending items (unexpected in demo — check Updates/ dir)")
    return report


def phase8_human_approve(handoff_path: Path, task_id: str) -> Path:
    """Phase 8 — Simulate human moving handoff to Approved/."""
    _step("HUMAN ACTION: Reviewing handoff file ...")
    _pause(0.4)
    _step(f"  Reading: {handoff_path.name}")
    try:
        preview = handoff_path.read_text(encoding="utf-8")
        for line in preview.splitlines()[:12]:
            print(f"    {DIM(line)}")
        print(f"    {DIM('...')}")
    except Exception:
        pass

    _pause(0.3)
    _step("HUMAN ACTION: Approving — moving to Approved/ ...")
    APPROVED_DIR.mkdir(parents=True, exist_ok=True)
    approved_path = APPROVED_DIR / handoff_path.name
    shutil.move(str(handoff_path), str(approved_path))
    _track(approved_path)
    _ok(f"Moved to Approved/: {approved_path.name}")
    log_action("demo_human_approve", "success", task_id,
               f"Human approved: {approved_path.name}", actor=ACTOR)
    return approved_path


def phase9_local_execute(approved_path: Path, task_id: str, dry_run: bool, task_type: str) -> None:
    """Phase 9 — ApprovedHandler executes the plan."""
    _step("Local ApprovedHandler detected file in Approved/ ...")
    _pause(0.3)

    # Parse the frontmatter
    from planner import parse_frontmatter  # noqa: PLC0415
    fm, _ = parse_frontmatter(approved_path)

    hitl_type = fm.get("type", "")
    invoice_id_str = fm.get("invoice_id", "")

    if hitl_type == "invoice_approval" and invoice_id_str:
        invoice_id = int(invoice_id_str)
        _step(f"Detected type=invoice_approval — calling post_invoice({invoice_id}) ...")
        _pause(0.3)

        if dry_run:
            _ok(f"[DRY-RUN] post_invoice({invoice_id}) — invoice would be posted in Odoo")
            _ok(f"[DRY-RUN] log_transaction() — row appended to Accounting/Current_Month.md")
            log_action("demo_post_invoice", "dry_run", task_id,
                       f"[DRY-RUN] Would post invoice #{invoice_id}", actor=ACTOR)
        else:
            try:
                from odoo_mcp_server import post_invoice, log_transaction  # noqa: PLC0415
                result = post_invoice(invoice_id)
                if result.get("success"):
                    _ok(f"Invoice #{invoice_id} posted in Odoo!")
                    log_transaction(
                        f"Invoice #{invoice_id} posted via demo",
                        amount=float(fm.get("amount", 0)),
                        reference=str(invoice_id),
                    )
                    _ok("Transaction logged to Accounting/Current_Month.md")
                else:
                    _note(f"post_invoice returned: {result.get('error')}")
            except Exception as exc:
                _note(f"Odoo unavailable: {exc}")
                _note("In production, this would retry via SKILL_Error_Recovery.md")

    elif hitl_type == "local_handoff":
        _step("Detected type=local_handoff — publishing social post ...")
        _pause(0.3)
        if dry_run:
            _ok("[DRY-RUN] LinkedIn post would be published via mcp__browser-mcp__linkedin_post")
            log_action("demo_publish_social", "dry_run", task_id,
                       "[DRY-RUN] Would publish LinkedIn post", actor=ACTOR)
        else:
            _note("Live social publishing requires LinkedIn MCP credentials")
    else:
        _note(f"Unknown type '{hitl_type}' — no action taken (would route to planner)")

    # Move to Done/
    DONE_DIR.mkdir(parents=True, exist_ok=True)
    done_path = DONE_DIR / approved_path.name
    shutil.move(str(approved_path), str(done_path))
    _track(done_path)
    _ok(f"Task archived to Done/: {done_path.name}")
    log_action("demo_task_done", "success", task_id, "Task completed", actor=ACTOR)


def phase10_results(task_id: str) -> None:
    """Phase 10 — Show audit log tail."""
    _step("Reading audit log for this demo run ...")
    _pause(0.2)

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_file = LOGS_DIR / f"{today}.json"
    if not log_file.exists():
        _note("No log file found for today")
        return

    try:
        all_entries = json.loads(log_file.read_text(encoding="utf-8"))
        entries = [
            e for e in all_entries
            if e.get("reference_id") == task_id or e.get("actor") == ACTOR
        ]

        if entries:
            print(f"\n  {BOLD('Audit Log (this demo run):')}")
            for e in entries:
                ts  = e.get("timestamp", "")[:19]
                act = e.get("action_type", "?")
                st  = e.get("status", "?")
                msg = e.get("details", "")
                print(f"    {DIM(ts)}  {CYAN(act):38s}  [{st}]  {msg}")
        else:
            _note("No matching log entries found")
    except Exception as exc:
        _note(f"Could not read log: {exc}")


# ── Cleanup ───────────────────────────────────────────────────────────────────

def cleanup_demo_files() -> None:
    """Remove all files created during the demo."""
    removed = 0
    for path in _DEMO_FILES:
        try:
            if path.exists():
                path.unlink()
                removed += 1
        except Exception:
            pass
    if removed:
        print(f"\n  {DIM(f'[Cleanup] Removed {removed} demo file(s)')}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Platinum Tier Offline Resilience Demo",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--live", action="store_true",
        help="Attempt real Odoo/social API calls (requires configured .env.odoo)",
    )
    parser.add_argument(
        "--no-cleanup", action="store_true",
        help="Keep demo files in vault after demo completes",
    )
    parser.add_argument(
        "--task", choices=["invoice", "social"], default="invoice",
        help="Demo scenario: invoice (default) or social post",
    )
    args = parser.parse_args()
    dry_run = not args.live

    width = 62
    print("\n" + BOLD("=" * width))
    print(BOLD("  PLATINUM TIER — OFFLINE RESILIENCE DEMO"))
    print(BOLD(f"  Scenario : {args.task.upper()}"))
    print(BOLD(f"  Mode     : {'LIVE' if not dry_run else 'DRY-RUN (no real API calls)'}"))
    print(BOLD("=" * width))

    task_id = None
    handoff_path = None

    try:
        # ── Phase 1: Drop task ──────────────────────────────────────────
        _phase(1, "CLOUD", "Simulate email arriving as Inbox task")
        task_id, inbox_path = phase1_drop_task(args.task)

        # ── Phase 2: Cloud routes + plans ──────────────────────────────
        _phase(2, "CLOUD", "Route domain/zone + generate plan")
        plan_path = phase2_cloud_route(task_id, inbox_path)

        # ── Phase 3: Cloud processing ──────────────────────────────────
        if args.task == "invoice":
            _phase(3, "CLOUD", "Create Odoo draft invoice (ODOO_MODE=cloud)")
            invoice_id = phase3_cloud_invoice_draft(task_id, plan_path, dry_run)
            draft_content = ""
        else:
            _phase(3, "CLOUD", "Generate social post draft")
            invoice_id = None
            draft_content = phase3_cloud_social_draft(task_id, plan_path)

        # ── Phase 4: Write handoff ──────────────────────────────────────
        _phase(4, "CLOUD", "Write LOCAL_HANDOFF to Updates/")
        handoff_path = phase4_write_handoff(
            task_id, plan_path, invoice_id, draft_content, args.task
        )

        # ── Phase 5: Local offline ──────────────────────────────────────
        _phase(5, "LOCAL OFFLINE", "Local machine offline — cloud queues handoff")
        phase5_local_offline()

        # ── Phase 6: Vault sync ─────────────────────────────────────────
        _phase(6, "SYNC", "Vault sync delivers Updates/ to local machine")
        phase6_vault_sync(task_id)

        # ── Phase 7: Local boots + offline recovery ─────────────────────
        _phase(7, "LOCAL BOOT", "Local orchestrator starts; offline_recovery runs")
        report = phase7_local_boot()
        if report.total == 0:
            print(f"  {YELLOW('[WARN]')} Recovery found 0 items — "
                  "handoff may already be missing. Continuing demo anyway.")

        # ── Phase 8: Human approves ────────────────────────────────────
        _phase(8, "HUMAN", "Human reviews and approves the handoff")
        # handoff_path may have been consumed by recovery; reload from Updates/
        if not handoff_path.exists():
            candidates = list(UPDATES_DIR.glob(f"LOCAL_HANDOFF_{task_id}.md"))
            if candidates:
                handoff_path = candidates[0]
            else:
                _note("Handoff file not found in Updates/ — may already be in Approved/")
                candidates = list(APPROVED_DIR.glob(f"LOCAL_HANDOFF_{task_id}.md"))
                if candidates:
                    handoff_path = candidates[0]
        if handoff_path and handoff_path.exists():
            approved_path = phase8_human_approve(handoff_path, task_id)
        else:
            _note("Could not locate handoff file — skipping approval simulation")
            approved_path = None

        # ── Phase 9: Local executes ────────────────────────────────────
        if approved_path and approved_path.exists():
            _phase(9, "LOCAL EXEC", "ApprovedHandler executes the plan")
            phase9_local_execute(approved_path, task_id, dry_run, args.task)

        # ── Phase 10: Results ──────────────────────────────────────────
        _phase(10, "RESULTS", "Audit log tail")
        phase10_results(task_id)

    except KeyboardInterrupt:
        print("\n\n  Demo interrupted by user.")
    except Exception as exc:
        logger.exception("Demo failed: %s", exc)
        print(f"\n  {YELLOW('[ERROR]')} Demo error: {exc}")

    # ── Summary ────────────────────────────────────────────────────────────
    width = 62
    print("\n" + BOLD("=" * width))
    print(BOLD("  DEMO COMPLETE"))
    print(f"  Task ID  : {task_id or 'n/a'}")
    print(f"  Scenario : {args.task}")
    print(f"  Mode     : {'LIVE' if not dry_run else 'DRY-RUN'}")
    print(BOLD("=" * width))
    print()
    print("  What this demonstrated:")
    print("    1. Cloud VM received and processed a task while local was offline.")
    print("    2. Draft invoice created on cloud (no posting credentials needed).")
    print("    3. LOCAL_HANDOFF synced to local machine via vault.")
    print("    4. offline_recovery surfaced pending item at local startup.")
    print("    5. Human approval gate enforced before any irreversible action.")
    print("    6. Local orchestrator posted invoice / published post after approval.")
    print()

    if not args.no_cleanup:
        cleanup_demo_files()
    else:
        print(f"  {DIM('Demo files retained (--no-cleanup). Check: Updates/, Approved/, Done/')}")

    print()


if __name__ == "__main__":
    main()
