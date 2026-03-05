"""Audit Logic — Gold Tier CEO Briefing engine.

Entry point:
    from audit_logic import run_audit
    briefing_path = run_audit()

Or from the CLI:
    python audit_logic.py [--dry-run] [--days N]

Steps:
  1. gather_data()     — collect metrics from Odoo, vault, logs
  2. generate_narrative() — call Claude CLI for bottleneck + suggestion text
  3. render_briefing() — fill Template.md placeholders
  4. write_briefing()  — save to Briefings/YYYY-MM-DD.md
"""

import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from ralph_loop import run_loop, COMPLETE_TOKEN

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    DONE_DIR,
    PLANS_DIR,
    NEEDS_ACTION_DIR,
    PENDING_APPROVAL_DIR,
    LOGS_DIR,
    ACCOUNTING_DIR,
    ACCOUNTING_CURRENT_MONTH,
    SOCIAL_SUMMARY_FILE,
    BRIEFINGS_DIR,
    BRIEFINGS_TEMPLATE,
    BUSINESS_GOALS_FILE,
    BASE_DIR,
    ensure_directories,
)
from logger import log_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class AuditData:
    period_start: str
    period_end: str
    generated_at: str

    # Accounting (from Odoo + vault log)
    invoices_created: int  = 0
    invoices_posted: int   = 0
    total_invoiced: float  = 0.0
    total_received: float  = 0.0
    mtd_invoiced: float    = 0.0
    odoo_balances: list    = field(default_factory=list)
    recent_transactions: list = field(default_factory=list)

    # Operations (from vault)
    tasks_completed: int   = 0
    tasks_pending: int     = 0
    tasks_needs_action: int = 0
    pending_approvals: int = 0
    errors_this_week: int  = 0
    action_counts: dict    = field(default_factory=dict)

    # Social
    social_posts_this_week: int = 0
    social_summary_snippet: str = ""

    # Goals (from Business_Goals.md)
    goals_text: str = ""

    # AI narrative (filled by Claude)
    executive_summary: str = ""
    bottlenecks: str       = ""
    suggestions: str       = ""
    next_steps: str        = ""


# ── Data gathering ────────────────────────────────────────────────────────────

def gather_data(days: int = 7) -> AuditData:
    """Collect all metrics for the past `days` days."""
    now         = datetime.now(timezone.utc)
    period_end  = now.strftime("%Y-%m-%d")
    period_start = (now - timedelta(days=days)).strftime("%Y-%m-%d")

    data = AuditData(
        period_start=period_start,
        period_end=period_end,
        generated_at=now.isoformat(),
    )

    _gather_odoo(data)
    _gather_vault_accounting(data, days)
    _gather_operations(data, days)
    _gather_social(data)
    _gather_goals(data)

    return data


def _gather_odoo(data: AuditData) -> None:
    """Query Odoo for invoices and account balances."""
    try:
        from odoo_mcp_server import _authenticate, _execute_kw, ODOO_DB, ODOO_PASSWORD

        uid = _authenticate()

        # Invoices created this period
        invoices = _execute_kw(
            "account.move", "search_read",
            [[
                ["move_type", "=", "out_invoice"],
                ["create_date", ">=", data.period_start],
            ]],
            {"fields": ["name", "state", "amount_total", "invoice_date", "partner_id"], "limit": 50},
        )
        data.invoices_created = len(invoices)
        data.invoices_posted  = sum(1 for i in invoices if i.get("state") == "posted")
        data.total_invoiced   = sum(i.get("amount_total", 0) for i in invoices if i.get("state") == "posted")

        # Payments received this period
        payments = _execute_kw(
            "account.payment", "search_read",
            [[
                ["payment_type", "=", "inbound"],
                ["date", ">=", data.period_start],
                ["state", "=", "posted"],
            ]],
            {"fields": ["name", "amount", "date"], "limit": 50},
        )
        data.total_received = sum(p.get("amount", 0) for p in payments)

        # Month-to-date invoiced (full month)
        month_start = datetime.now(timezone.utc).replace(day=1).strftime("%Y-%m-%d")
        mtd_invoices = _execute_kw(
            "account.move", "search_read",
            [[["move_type", "=", "out_invoice"], ["create_date", ">=", month_start], ["state", "=", "posted"]]],
            {"fields": ["amount_total"]},
        )
        data.mtd_invoiced = sum(i.get("amount_total", 0) for i in mtd_invoices)

        # Account balances
        balances = _execute_kw(
            "account.account", "search_read",
            [[["account_type", "in", ["asset_cash", "asset_receivable", "liability_payable"]]]],
            {"fields": ["name", "code", "account_type", "current_balance"], "limit": 20},
        )
        data.odoo_balances = balances

        # Recent transactions (last 10)
        data.recent_transactions = [
            {"name": i.get("name", ""), "amount": i.get("amount_total", 0),
             "state": i.get("state", ""), "date": i.get("invoice_date", ""),
             "partner": i.get("partner_id", [None, "?"])[1] if i.get("partner_id") else "?"}
            for i in invoices[:10]
        ]

        logger.info("Odoo data gathered: %d invoices, $%.2f invoiced, $%.2f received",
                    data.invoices_created, data.total_invoiced, data.total_received)

    except Exception as exc:
        logger.warning("Odoo unavailable — skipping live data: %s", exc)
        data.odoo_balances = [{"name": "Odoo unavailable", "current_balance": "N/A"}]


def _gather_vault_accounting(data: AuditData, days: int) -> None:
    """Read Accounting/Current_Month.md for transaction log entries."""
    if not ACCOUNTING_CURRENT_MONTH.exists():
        return

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    rows = []
    for line in ACCOUNTING_CURRENT_MONTH.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("|") if p.strip()]
        # Table row: timestamp | description | amount | reference
        if len(parts) >= 3 and not parts[0].startswith("-") and not parts[0].startswith("Timestamp"):
            ts = parts[0][:10]  # date portion
            if ts >= cutoff:
                rows.append({"timestamp": parts[0], "description": parts[1],
                             "amount": parts[2], "reference": parts[3] if len(parts) > 3 else ""})

    if rows and not data.recent_transactions:
        data.recent_transactions = rows[:10]


def _gather_operations(data: AuditData, days: int) -> None:
    """Count tasks from vault directories and parse log files."""
    cutoff_ts = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()

    # Completed tasks this week
    data.tasks_completed = sum(
        1 for f in DONE_DIR.glob("*.md")
        if f.stat().st_mtime >= cutoff_ts
    )

    # Current queue sizes
    data.tasks_pending     = len(list(PLANS_DIR.glob("PLAN_*.md")))
    data.tasks_needs_action = sum(
        1 for f in NEEDS_ACTION_DIR.glob("*.md")
        if not f.name.endswith("_metadata.md")
    )
    data.pending_approvals = len(list(PENDING_APPROVAL_DIR.glob("*.md")))

    # Parse log files for this period
    action_counts: dict[str, int] = {}
    errors = 0
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    for log_file in sorted(LOGS_DIR.glob("*.json")):
        if log_file.stem < cutoff_date:
            continue
        try:
            entries = json.loads(log_file.read_text(encoding="utf-8"))
            for e in entries:
                atype = e.get("action_type", "unknown")
                action_counts[atype] = action_counts.get(atype, 0) + 1
                if e.get("status") == "failed":
                    errors += 1
        except (json.JSONDecodeError, ValueError):
            pass

    data.action_counts    = action_counts
    data.errors_this_week = errors
    logger.info("Operations: %d completed, %d pending, %d errors",
                data.tasks_completed, data.tasks_pending, errors)


def _gather_social(data: AuditData) -> None:
    """Read Social/Social_Summary.md for recent post count."""
    if not SOCIAL_SUMMARY_FILE.exists():
        return

    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    post_count = 0
    snippet_lines = []

    for line in SOCIAL_SUMMARY_FILE.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("|") if p.strip()]
        if len(parts) >= 3 and not parts[0].startswith("-") and not parts[0].startswith("Date"):
            date_str = parts[0][:10]
            if date_str >= cutoff:
                post_count += 1
                snippet_lines.append(f"- {parts[0]} | {parts[1]} | {parts[2]}")

    data.social_posts_this_week = post_count
    data.social_summary_snippet = (
        "\n".join(snippet_lines[:10]) if snippet_lines
        else "_No social posts this week._"
    )


def _gather_goals(data: AuditData) -> None:
    """Read Business_Goals.md."""
    if BUSINESS_GOALS_FILE.exists():
        data.goals_text = BUSINESS_GOALS_FILE.read_text(encoding="utf-8")


# ── AI narrative generation ───────────────────────────────────────────────────

# Prefixes that mark a section as "not yet successfully generated"
_PLACEHOLDER_PREFIXES = ("_[Generation", "_[Claude CLI")

NARRATIVE_SECTIONS: dict[str, str] = {
    "executive_summary": (
        "Write a 3-sentence executive summary of this week's business performance. "
        "Be direct and CEO-appropriate. Mention revenue, task completion, and one key highlight."
    ),
    "bottlenecks": (
        "Identify 2-3 specific bottlenecks or risks from the data. "
        "Format as a bullet list. Be specific — reference actual numbers."
    ),
    "suggestions": (
        "Give 3 proactive, actionable suggestions the CEO should act on this week. "
        "Each suggestion should reference a specific metric or goal from the data. "
        "Format as a numbered list."
    ),
    "next_steps": (
        "List 3 concrete next steps for the AI Employee system this week. "
        "Focus on automation, pending approvals, and goal gaps. Format as a numbered list."
    ),
}


def _section_needs_retry(text: str) -> bool:
    """Return True if *text* is empty or a failure placeholder."""
    if not text:
        return True
    return any(text.startswith(p) for p in _PLACEHOLDER_PREFIXES)


def _generate_section(field_name: str, task_prompt: str, context: str) -> str:
    """Call Claude CLI for one narrative section.  Returns the text or a placeholder."""
    prompt = (
        "You are generating a section for a Monday morning CEO briefing.\n\n"
        f"TASK: {task_prompt}\n\n"
        f"BUSINESS DATA:\n{context}\n\n"
        "Output ONLY the requested section content, no headings, no preamble."
    )
    try:
        result = subprocess.run(
            ["claude", "--print", "--model", "sonnet", prompt],
            capture_output=True, text=True, timeout=120,
            cwd=str(BASE_DIR),
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        return f"_[Generation failed: {result.stderr[:100]}]_"
    except FileNotFoundError:
        return "_[Claude CLI not in PATH]_"
    except subprocess.TimeoutExpired:
        return "_[Generation timed out]_"


def generate_narrative(data: AuditData, max_attempts: int = 3) -> AuditData:
    """Generate all four narrative sections using the Ralph Wiggum Loop.

    Each loop iteration tries to fill any section that is still empty or shows
    a failure placeholder.  The loop emits TASK_COMPLETE once every section
    has been successfully generated, or stops after *max_attempts* iterations.

    Args:
        data:         AuditData populated by gather_data().
        max_attempts: Maximum Ralph Loop iterations (default 3).

    Returns:
        AuditData with narrative fields populated (best-effort on failure).
    """
    context = _build_narrative_context(data)

    # Initialise empty fields so _section_needs_retry works correctly
    for field_name in NARRATIVE_SECTIONS:
        if not getattr(data, field_name, ""):
            setattr(data, field_name, "")

    def narrative_step() -> str:
        """One Ralph Loop iteration: try to fill all pending sections."""
        pending = [
            name for name in NARRATIVE_SECTIONS
            if _section_needs_retry(getattr(data, name, ""))
        ]

        if not pending:
            # All sections already have good content
            return COMPLETE_TOKEN

        logger.info("Narrative sections still pending: %s", pending)

        for field_name in pending:
            task_prompt = NARRATIVE_SECTIONS[field_name]
            logger.info("Generating section: %s", field_name)
            text = _generate_section(field_name, task_prompt, context)
            setattr(data, field_name, text)
            if not _section_needs_retry(text):
                logger.info("Section %s — OK (%d chars)", field_name, len(text))
            else:
                logger.warning("Section %s — still placeholder: %s", field_name, text[:60])

        # Check if we're done now
        still_pending = [
            name for name in NARRATIVE_SECTIONS
            if _section_needs_retry(getattr(data, name, ""))
        ]
        if not still_pending:
            logger.info("All narrative sections generated successfully.")
            return COMPLETE_TOKEN

        return f"Still pending after this iteration: {still_pending}"

    loop_result = run_loop(
        "ceo-briefing-narrative",
        narrative_step,
        label="CEO Briefing Narrative",
        max_iterations=max_attempts,
        poll_interval=0.5,
    )

    if loop_result.success:
        logger.info(
            "Narrative complete in %d iteration(s) — reason: %s",
            loop_result.iterations, loop_result.reason,
        )
    else:
        logger.warning(
            "Narrative incomplete after %d iteration(s) — reason: %s. "
            "Some sections may show placeholder text.",
            loop_result.iterations, loop_result.reason,
        )

    return data


def _build_narrative_context(data: AuditData) -> str:
    """Build the structured context block passed to Claude for narrative generation."""
    balances_text = "\n".join(
        f"  {b.get('code', '')} {b.get('name', '')}: {b.get('current_balance', 0)}"
        for b in data.odoo_balances[:8]
    ) or "  (Odoo unavailable)"

    actions_text = "\n".join(
        f"  {k}: {v}" for k, v in sorted(data.action_counts.items(), key=lambda x: -x[1])[:10]
    ) or "  (no log data)"

    return (
        f"Period: {data.period_start} to {data.period_end}\n\n"
        f"FINANCIAL:\n"
        f"  Invoices created: {data.invoices_created}\n"
        f"  Invoices posted: {data.invoices_posted}\n"
        f"  Total invoiced (week): ${data.total_invoiced:,.2f}\n"
        f"  Total received (week): ${data.total_received:,.2f}\n"
        f"  Month-to-date invoiced: ${data.mtd_invoiced:,.2f}\n"
        f"  Account balances:\n{balances_text}\n\n"
        f"OPERATIONS:\n"
        f"  Tasks completed: {data.tasks_completed}\n"
        f"  Tasks pending: {data.tasks_pending}\n"
        f"  Needs action: {data.tasks_needs_action}\n"
        f"  Awaiting approval: {data.pending_approvals}\n"
        f"  Errors this week: {data.errors_this_week}\n"
        f"  Action counts:\n{actions_text}\n\n"
        f"SOCIAL:\n"
        f"  Posts this week: {data.social_posts_this_week}\n"
        f"{data.social_summary_snippet}\n\n"
        f"GOALS:\n{data.goals_text[:2000]}"
    )


# ── Briefing renderer ─────────────────────────────────────────────────────────

def render_briefing(data: AuditData) -> str:
    """Fill Template.md placeholders with audit data."""
    if not BRIEFINGS_TEMPLATE.exists():
        raise FileNotFoundError(f"Briefing template missing: {BRIEFINGS_TEMPLATE}")

    template = BRIEFINGS_TEMPLATE.read_text(encoding="utf-8")

    # Account balances table
    if data.odoo_balances:
        def _fmt_balance(b: dict) -> str:
            raw = b.get('current_balance', 0)
            try:
                return f"${float(raw):,.2f}"
            except (TypeError, ValueError):
                return str(raw)

        bal_rows = "\n".join(
            f"| {b.get('code', '—')} | {b.get('name', '—')} "
            f"| {b.get('account_type', '—')} | {_fmt_balance(b)} |"
            for b in data.odoo_balances[:10]
        )
        balances_md = (
            "| Code | Account | Type | Balance |\n"
            "|------|---------|------|--------|\n"
            + bal_rows
        )
    else:
        balances_md = "_Odoo unavailable — no balance data._"

    # Transaction log table
    if data.recent_transactions:
        tx_rows = "\n".join(
            f"| {t.get('date', t.get('timestamp', '—'))[:10]} "
            f"| {t.get('partner', t.get('description', '—'))[:40]} "
            f"| {t.get('amount', t.get('amount', '—'))} "
            f"| {t.get('state', '—')} |"
            for t in data.recent_transactions[:10]
        )
        tx_md = (
            "| Date | Partner / Description | Amount | Status |\n"
            "|------|----------------------|--------|-------|\n"
            + tx_rows
        )
    else:
        tx_md = "_No transactions recorded this week._"

    # Action breakdown table
    action_rows = "\n".join(
        f"| {k} | {v} |"
        for k, v in sorted(data.action_counts.items(), key=lambda x: -x[1])[:12]
    ) or "| (none) | 0 |"
    action_md = "| Action Type | Count |\n|------------|-------|\n" + action_rows

    # Monthly goal pace
    monthly_goal = 10000.0  # from Business_Goals.md Q1 target
    days_in_month = 28
    day_of_month = datetime.now(timezone.utc).day
    pace = (data.mtd_invoiced / day_of_month * days_in_month) if day_of_month else 0

    replacements = {
        "{DATE}":           datetime.now(timezone.utc).strftime("%B %d, %Y"),
        "{TIMESTAMP}":      data.generated_at,
        "{PERIOD_START}":   data.period_start,
        "{PERIOD_END}":     data.period_end,
        "{EXECUTIVE_SUMMARY}": data.executive_summary or "_Pending generation._",
        "{INVOICES_CREATED}": str(data.invoices_created),
        "{INVOICES_POSTED}":  str(data.invoices_posted),
        "{TOTAL_INVOICED}":   f"${data.total_invoiced:,.2f}",
        "{MTD_INVOICED}":     f"${data.mtd_invoiced:,.2f}",
        "{MONTHLY_GOAL_PACE}": f"${pace:,.0f} / ${monthly_goal:,.0f}",
        "{TOTAL_RECEIVED}":   f"${data.total_received:,.2f}",
        "{ACCOUNT_BALANCES}": balances_md,
        "{TRANSACTION_LOG}":  tx_md,
        "{TASKS_COMPLETED}":  str(data.tasks_completed),
        "{TASKS_PENDING}":    str(data.tasks_pending),
        "{TASKS_NEEDS_ACTION}": str(data.tasks_needs_action),
        "{PENDING_APPROVALS}":  str(data.pending_approvals),
        "{ERRORS_THIS_WEEK}":   str(data.errors_this_week),
        "{ACTION_BREAKDOWN}":   action_md,
        "{SOCIAL_SUMMARY}":     data.social_summary_snippet or "_No social data._",
        "{GOALS_PROGRESS}":     data.goals_text[:3000] if data.goals_text else "_Business_Goals.md not found._",
        "{BOTTLENECKS}":        data.bottlenecks or "_Pending generation._",
        "{SUGGESTIONS}":        data.suggestions or "_Pending generation._",
        "{NEXT_STEPS}":         data.next_steps or "_Pending generation._",
    }

    content = template
    for placeholder, value in replacements.items():
        content = content.replace(placeholder, value)

    return content


def write_briefing(content: str, date_str: str | None = None) -> Path:
    """Write the rendered briefing to Briefings/YYYY-MM-DD.md."""
    BRIEFINGS_DIR.mkdir(parents=True, exist_ok=True)
    date_str = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = BRIEFINGS_DIR / f"{date_str}.md"
    path.write_text(content, encoding="utf-8")
    logger.info("CEO Briefing written: %s", path)
    return path


# ── Main entry point ──────────────────────────────────────────────────────────

def run_audit(days: int = 7, dry_run: bool = False) -> Path:
    """Full audit pipeline: gather → narrative → render → write.

    Returns the path to the generated briefing file.
    """
    ensure_directories()
    logger.info("Starting weekly audit (period: last %d days)", days)

    # Step 1 — Gather
    data = gather_data(days)
    logger.info("Data gathered. Invoiced: $%.2f | Completed tasks: %d",
                data.total_invoiced, data.tasks_completed)

    # Step 2 — Narrative (Claude)
    logger.info("Generating AI narrative sections...")
    data = generate_narrative(data)

    # Step 3 — Render
    content = render_briefing(data)

    if dry_run:
        print(content)
        log_action("ceo_briefing", "dry_run", "audit",
                   f"Period: {data.period_start} to {data.period_end}")
        return BRIEFINGS_DIR / f"{data.period_end}.md"

    # Step 4 — Write
    path = write_briefing(content, data.period_end)
    log_action("ceo_briefing", "success", "audit",
               f"Briefing written: {path.name}")
    logger.info("Audit complete. Briefing: %s", path)
    return path


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Generate CEO Weekly Briefing")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print briefing to stdout, don't write to disk")
    parser.add_argument("--days", type=int, default=7,
                        help="Audit period in days (default: 7)")
    args = parser.parse_args()

    path = run_audit(days=args.days, dry_run=args.dry_run)
    if not args.dry_run:
        print(f"CEO Briefing written to: {path}")
