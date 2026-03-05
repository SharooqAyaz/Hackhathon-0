"""Scheduled Daily Summary — runs at 08:00 via Windows Task Scheduler.

Generates a daily summary report and updates the Dashboard.

Actions (every day):
  1. Scan Plans/ for open/pending plans
  2. Scan Pending_Approval/ for items awaiting review
  3. Read today's log file
  4. Generate Dashboard_Daily_<date>.md
  5. Update Dashboard.md with current counts

Extra action (Mondays only):
  6. Run weekly CEO briefing audit → Briefings/YYYY-MM-DD.md

Extra action (Sundays only):
  7. Generate Social/Social_Summary.md from tracked post IDs
  8. Append social metrics to Dashboard.md
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    PLANS_DIR,
    PENDING_APPROVAL_DIR,
    NEEDS_ACTION_DIR,
    DONE_DIR,
    LOGS_DIR,
    DASHBOARD_FILE,
    SOCIAL_SUMMARY_FILE,
    BASE_DIR,
    ensure_directories,
)
from planner import parse_frontmatter
from logger import log_action


def generate_daily_summary() -> Path:
    """Generate and write the daily summary report."""
    ensure_directories()

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    timestamp = datetime.now(timezone.utc).isoformat()

    # ── Gather data ─────────────────────────────────────────────────────

    # Open plans (not done/rejected)
    open_plans = []
    for f in PLANS_DIR.glob("PLAN_*.md"):
        fm, _ = parse_frontmatter(f)
        if fm.get("status") not in ("done", "rejected"):
            open_plans.append({
                "file": f.name,
                "task_id": fm.get("task_id", "?"),
                "source": fm.get("source", "?"),
                "status": fm.get("status", "?"),
            })

    # Pending approvals
    pending_approvals = list(PENDING_APPROVAL_DIR.glob("*.md"))

    # Items in Needs_Action
    needs_action = [f for f in NEEDS_ACTION_DIR.glob("*.md") if not f.name.endswith("_metadata.md")]

    # Done today (check timestamp in frontmatter or modification time)
    done_today = []
    for f in DONE_DIR.glob("*.md"):
        if f.stat().st_mtime > datetime.now().replace(hour=0, minute=0, second=0).timestamp():
            done_today.append(f.name)

    # Today's log entries
    log_path = LOGS_DIR / f"{today}.json"
    log_entries = []
    if log_path.exists():
        try:
            log_entries = json.loads(log_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, ValueError):
            pass

    # Count actions by type
    action_counts = {}
    for entry in log_entries:
        atype = entry.get("action_type", "unknown")
        action_counts[atype] = action_counts.get(atype, 0) + 1

    # ── Build report ────────────────────────────────────────────────────

    lines = [
        f"# Daily Summary — {today}",
        f"\nGenerated at: {timestamp}\n",
        "## Overview\n",
        f"| Metric | Count |",
        f"|--------|-------|",
        f"| Open Plans | {len(open_plans)} |",
        f"| Pending Approval | {len(pending_approvals)} |",
        f"| Needs Action | {len(needs_action)} |",
        f"| Completed Today | {len(done_today)} |",
        f"| Log Entries Today | {len(log_entries)} |",
        "",
    ]

    if open_plans:
        lines.append("## Open Plans\n")
        for p in open_plans:
            lines.append(f"- **{p['file']}** (task: {p['task_id']}, source: {p['source']}, status: {p['status']})")
        lines.append("")

    if pending_approvals:
        lines.append("## Awaiting Approval\n")
        for f in pending_approvals:
            lines.append(f"- {f.name}")
        lines.append("")

    if action_counts:
        lines.append("## Action Summary\n")
        for atype, count in sorted(action_counts.items()):
            lines.append(f"- {atype}: {count}")
        lines.append("")

    if done_today:
        lines.append("## Completed Today\n")
        for name in done_today:
            lines.append(f"- {name}")
        lines.append("")

    # ── Write report ────────────────────────────────────────────────────

    report_content = "\n".join(lines) + "\n"
    report_path = BASE_DIR / f"Dashboard_Daily_{today}.md"
    report_path.write_text(report_content, encoding="utf-8")

    # ── Update Dashboard.md ─────────────────────────────────────────────

    _update_dashboard(len(needs_action), len(pending_approvals), len(done_today))

    log_action("daily_summary", "success", f"daily-{today}", f"Summary generated: {report_path.name}")

    # ── Weekly CEO briefing (Mondays only) ──────────────────────────────
    if datetime.now(timezone.utc).weekday() == 0:  # 0 = Monday
        _run_weekly_audit()

    # ── Weekly social summary (Sundays only) ────────────────────────────
    if datetime.now(timezone.utc).weekday() == 6:  # 6 = Sunday
        _generate_weekly_social_summary()

    return report_path


def _run_weekly_audit():
    """Run the CEO briefing audit on Monday mornings.

    Calls audit_logic.run_audit() and logs the result.
    Gracefully handles failures so daily summary is not interrupted.
    """
    try:
        from audit_logic import run_audit
        print("Monday: running weekly CEO briefing audit...")
        briefing_path = run_audit(days=7, dry_run=False)
        print(f"CEO Briefing written: {briefing_path}")
        log_action("ceo_briefing", "success", "weekly-audit",
                   f"Briefing: {briefing_path.name}")
    except Exception as exc:
        print(f"Weekly audit failed: {exc}")
        log_action("ceo_briefing", "failed", "weekly-audit", str(exc))


def _generate_weekly_social_summary():
    """Read tracked post IDs from Social_Summary.md and refresh metrics.

    Parses the Post Log table for (platform, post_id) pairs, fetches current
    engagement metrics via social_mcp_server, and rewrites Social_Summary.md.
    Also appends a social metrics section to Dashboard.md.
    """
    try:
        from social_mcp_server import generate_weekly_summary, get_post_summary
    except ImportError:
        print("social_mcp_server not available — skipping weekly social summary")
        return

    # Extract post IDs from the Post Log table in Social_Summary.md
    post_ids: dict[str, list[str]] = {}
    if SOCIAL_SUMMARY_FILE.exists():
        for line in SOCIAL_SUMMARY_FILE.read_text(encoding="utf-8").splitlines():
            # Table row format: | date | platform | post_id | preview |
            parts = [p.strip() for p in line.split("|") if p.strip()]
            if len(parts) >= 3 and not parts[0].startswith("-") and not parts[0].startswith("Date"):
                platform = parts[1].lower()
                pid      = parts[2]
                if platform and pid:
                    post_ids.setdefault(platform, []).append(pid)

    summary_path = generate_weekly_summary(post_ids if post_ids else None)
    print(f"Weekly social summary written to: {summary_path}")

    # Append social section to Dashboard.md
    if DASHBOARD_FILE.exists() and post_ids:
        week = datetime.now(timezone.utc).strftime("Week of %B %d")
        section_lines = [f"\n## Social Media ({week})\n"]
        for platform, ids in post_ids.items():
            totals = {"likes": 0, "comments": 0, "shares": 0, "retweets": 0, "impressions": 0}
            for pid in ids:
                m = get_post_summary(platform, pid)
                if m.get("success"):
                    for k in totals:
                        totals[k] += m.get(k, 0)
            line = f"- **{platform.capitalize()}**: {totals['likes']} likes"
            if totals["comments"]:
                line += f", {totals['comments']} comments"
            if totals["shares"]:
                line += f", {totals['shares']} shares"
            if totals["retweets"]:
                line += f", {totals['retweets']} retweets"
            if totals["impressions"]:
                line += f", {totals['impressions']} impressions"
            section_lines.append(line)

        with open(DASHBOARD_FILE, "a", encoding="utf-8") as fh:
            fh.write("\n".join(section_lines) + "\n")


def _update_dashboard(needs_action_count: int, pending_count: int, done_today: int):
    """Update Dashboard.md with current counts."""
    if not DASHBOARD_FILE.exists():
        return

    text = DASHBOARD_FILE.read_text(encoding="utf-8")

    import re
    text = re.sub(
        r"Pending Items:\s*\d+",
        f"Pending Items: {needs_action_count}",
        text,
    )
    text = re.sub(
        r"Plans Pending Approval:\s*\d+",
        f"Plans Pending Approval: {pending_count}",
        text,
    )

    DASHBOARD_FILE.write_text(text, encoding="utf-8")


# ── Main ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running daily summary...")
    report_path = generate_daily_summary()
    print(f"Summary written to: {report_path}")
