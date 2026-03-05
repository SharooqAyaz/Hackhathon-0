"""offline_recovery.py — Local orchestrator startup recovery.

Detects tasks that arrived via vault sync while the local machine was offline
and surfaces them for immediate human review.

Called by orchestrator_local.py at every startup (via recover_on_startup()).
Safe to call repeatedly — it only reads files and writes to Dashboard.md.

Return value
------------
RecoveryReport
    .handoffs       — LOCAL_HANDOFF_*.md files found in Updates/
    .pending_drafts — CLOUD_DRAFT_*.md files found in Pending_Approval/
    .invoice_approvals — type:invoice_approval files found in Updates/ or
                         Pending_Approval/
    .total          — total pending items (sum of all three lists)

Dashboard output
----------------
Appends a "Pending Actions on Boot" section to Dashboard.md so the human
has a single-file view of everything that needs attention.
"""

import dataclasses
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import List
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    UPDATES_DIR,
    PENDING_APPROVAL_DIR,
    DASHBOARD_FILE,
    BASE_DIR,
)
from logger import log_action

try:
    from planner import parse_frontmatter
except ImportError:
    # Fallback parser if planner not available
    def parse_frontmatter(path):  # type: ignore[misc]
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---"):
            return {}, text
        parts = text.split("---", 2)
        if len(parts) < 3:
            return {}, text
        fm: dict = {}
        for line in parts[1].splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                fm[k.strip()] = v.strip()
        return fm, parts[2]

logger = logging.getLogger(__name__)

ACTOR = "offline_recovery"


# ── Data model ────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class PendingItem:
    """One item that needs human attention on local boot."""
    filepath: Path
    item_type: str        # "local_handoff" | "cloud_draft" | "invoice_approval"
    task_id: str
    subject: str
    domain: str
    amount: str           # e.g. "1200.00" for invoices, "" otherwise
    created_at: str


@dataclasses.dataclass
class RecoveryReport:
    """Summary of all items detected by recover_on_startup()."""
    handoffs: List[PendingItem] = dataclasses.field(default_factory=list)
    pending_drafts: List[PendingItem] = dataclasses.field(default_factory=list)
    invoice_approvals: List[PendingItem] = dataclasses.field(default_factory=list)
    scanned_at: str = ""

    @property
    def total(self) -> int:
        return len(self.handoffs) + len(self.pending_drafts) + len(self.invoice_approvals)

    @property
    def all_items(self) -> List[PendingItem]:
        return self.handoffs + self.invoice_approvals + self.pending_drafts


# ── Core scan ─────────────────────────────────────────────────────────────────

def _scan_file(filepath: Path) -> "PendingItem | None":
    """Parse a pending file and return a PendingItem, or None on error."""
    try:
        fm, _ = parse_frontmatter(filepath)
    except Exception as exc:
        logger.warning("[Recovery] Cannot parse %s: %s", filepath.name, exc)
        return None

    item_type = fm.get("type", "")
    task_id   = fm.get("task_id", filepath.stem)
    subject   = fm.get("subject", fm.get("reason", filepath.name))
    domain    = fm.get("domain", "business")
    amount    = fm.get("amount", "")
    created   = fm.get("created_at", fm.get("generated_at", ""))

    # Classify by frontmatter type or filename convention
    if item_type == "invoice_approval" or "INVOICE_APPROVAL" in filepath.name:
        canonical = "invoice_approval"
    elif item_type == "local_handoff" or filepath.name.startswith("LOCAL_HANDOFF_"):
        canonical = "local_handoff"
    elif item_type == "cloud_draft" or filepath.name.startswith("CLOUD_DRAFT_"):
        canonical = "cloud_draft"
    else:
        canonical = item_type or "unknown"

    return PendingItem(
        filepath=filepath,
        item_type=canonical,
        task_id=task_id,
        subject=subject,
        domain=domain,
        amount=str(amount),
        created_at=created,
    )


def recover_on_startup(quiet: bool = False) -> RecoveryReport:
    """Scan vault directories for pending tasks from the offline period.

    Parameters
    ----------
    quiet:
        If True, suppress console output (useful in tests).

    Returns
    -------
    RecoveryReport with lists of pending items and total count.
    """
    now = datetime.now(timezone.utc).isoformat()
    report = RecoveryReport(scanned_at=now)

    # ── Scan Updates/ ──────────────────────────────────────────────────────
    if UPDATES_DIR.exists():
        for f in sorted(UPDATES_DIR.glob("LOCAL_HANDOFF_*.md")):
            item = _scan_file(f)
            if item is None:
                continue
            if item.item_type == "invoice_approval":
                report.invoice_approvals.append(item)
            else:
                report.handoffs.append(item)

    # ── Scan Pending_Approval/ ─────────────────────────────────────────────
    if PENDING_APPROVAL_DIR.exists():
        for f in sorted(PENDING_APPROVAL_DIR.glob("*.md")):
            item = _scan_file(f)
            if item is None:
                continue
            if item.item_type == "invoice_approval":
                report.invoice_approvals.append(item)
            elif item.item_type == "cloud_draft":
                report.pending_drafts.append(item)
            # Plans and other types are not surfaced here

    report.scanned_at = now
    _write_dashboard_section(report)

    if not quiet:
        _print_report(report)

    total = report.total
    log_action(
        "offline_recovery",
        "success" if total == 0 else "hitl_pending",
        "startup_scan",
        f"Recovery scan complete: {total} pending item(s) — "
        f"{len(report.handoffs)} handoff(s), "
        f"{len(report.invoice_approvals)} invoice approval(s), "
        f"{len(report.pending_drafts)} cloud draft(s)",
        actor=ACTOR,
    )
    return report


# ── Dashboard output ──────────────────────────────────────────────────────────

def _write_dashboard_section(report: RecoveryReport) -> None:
    """Append a Pending Actions section to Dashboard.md."""
    if report.total == 0:
        return

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"\n---\n",
        f"## Pending Actions on Boot — {timestamp}\n\n",
        f"**{report.total} item(s)** require attention after local restart.\n\n",
    ]

    if report.handoffs:
        lines.append("### Cloud Handoffs (move to `Approved/` to execute)\n\n")
        for item in report.handoffs:
            lines.append(
                f"- `{item.filepath.name}` — **{item.subject}** "
                f"({item.domain}, task `{item.task_id}`)\n"
            )
        lines.append("\n")

    if report.invoice_approvals:
        lines.append("### Invoice Approvals (review Odoo draft, then move to `Approved/`)\n\n")
        for item in report.invoice_approvals:
            amount_str = f" — **${item.amount}**" if item.amount else ""
            lines.append(
                f"- `{item.filepath.name}` — **{item.subject}**{amount_str} "
                f"(task `{item.task_id}`)\n"
            )
        lines.append("\n")

    if report.pending_drafts:
        lines.append("### Cloud Drafts (review content, then move to `Approved/`)\n\n")
        for item in report.pending_drafts:
            lines.append(
                f"- `{item.filepath.name}` — **{item.subject}** "
                f"({item.domain}, task `{item.task_id}`)\n"
            )
        lines.append("\n")

    try:
        with open(DASHBOARD_FILE, "a", encoding="utf-8") as fh:
            fh.writelines(lines)
    except Exception as exc:
        logger.warning("[Recovery] Could not update Dashboard.md: %s", exc)


# ── Console output ────────────────────────────────────────────────────────────

def _print_report(report: RecoveryReport) -> None:
    """Print a human-readable recovery summary to stdout."""
    if report.total == 0:
        print("[Recovery] No pending items detected — vault is up to date.")
        return

    banner = "=" * 62
    print(f"\n{banner}")
    print(f"  OFFLINE RECOVERY — {report.total} pending item(s) detected")
    print(f"  Scanned at: {report.scanned_at}")
    print(banner)

    if report.handoffs:
        print(f"\n  Cloud Handoffs ({len(report.handoffs)}) — move to Approved/ to execute:")
        for item in report.handoffs:
            print(f"    [{item.task_id}] {item.filepath.name}")
            print(f"           Subject : {item.subject}")
            print(f"           Domain  : {item.domain}")
            if item.created_at:
                print(f"           Received: {item.created_at}")

    if report.invoice_approvals:
        print(f"\n  Invoice Approvals ({len(report.invoice_approvals)}) — "
              "verify Odoo draft, then move to Approved/:")
        for item in report.invoice_approvals:
            print(f"    [{item.task_id}] {item.filepath.name}")
            print(f"           Subject : {item.subject}")
            if item.amount:
                print(f"           Amount  : ${item.amount}")
            if item.created_at:
                print(f"           Created : {item.created_at}")

    if report.pending_drafts:
        print(f"\n  Cloud Drafts ({len(report.pending_drafts)}) — "
              "review content, then move to Approved/:")
        for item in report.pending_drafts:
            print(f"    [{item.task_id}] {item.filepath.name}")
            print(f"           Subject : {item.subject}")

    print(f"\n  Dashboard.md updated with pending actions.")
    print(banner + "\n")


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    parser = argparse.ArgumentParser(description="Offline recovery scanner")
    parser.add_argument("--quiet", action="store_true", help="Suppress console output")
    args = parser.parse_args()

    rpt = recover_on_startup(quiet=args.quiet)
    sys.exit(0 if rpt.total == 0 else 1)
