# SKILL: CEO Briefing (Weekly Business Audit)

**Trigger keywords:** `ceo briefing`, `weekly audit`, `business review`, `weekly report`, `--run-audit`

---

## Purpose

Generate a comprehensive Monday morning CEO briefing that covers financial performance,
operational metrics, social media activity, goal progress, and AI-generated insights.
Pulls live data from Odoo, vault directories, log files, and the Social Summary.

---

## When to Use

- Every Monday morning (automated via Windows Task Scheduler)
- When the CEO requests a business review or status report
- After any significant week of activity
- Manually via: `python orchestrator.py --run-audit`

---

## Data Sources

| Source | What It Provides |
|--------|-----------------|
| Odoo MCP | Invoice counts, amounts posted, payments received, account balances |
| `Accounting/Current_Month.md` | Vault transaction log (fallback when Odoo is offline) |
| `Done/` directory | Task completion count for the period |
| `Plans/`, `Needs_Action/`, `Pending_Approval/` | Queue sizes |
| `Logs/*.json` | Action type breakdown, error count |
| `Social/Social_Summary.md` | Posts published, platforms, engagement |
| `Business_Goals.md` | Q1 / Annual goal targets for gap analysis |
| Claude CLI | Narrative: executive summary, bottlenecks, suggestions, next steps |

---

## Output

A Markdown file written to `Briefings/YYYY-MM-DD.md` containing:

1. **Executive Summary** — 3-sentence CEO-level overview (AI-generated)
2. **Financial Performance** — Invoice table, account balances, transaction log
3. **Operations** — Task counts, action breakdown, error count
4. **Social Media** — Weekly post log snippet
5. **Goals Progress** — Full `Business_Goals.md` content for manual review
6. **Bottlenecks & Risk Flags** — AI-identified issues with specific numbers
7. **Proactive Suggestions** — 3 numbered CEO action items
8. **Next Steps** — 3 AI Employee automation priorities

---

## Pipeline

```
gather_data()
  ├── _gather_odoo()             → live Odoo query (gracefully skipped if offline)
  ├── _gather_vault_accounting() → Current_Month.md fallback
  ├── _gather_operations()       → Done/ + Plans/ + Logs/
  ├── _gather_social()           → Social_Summary.md
  └── _gather_goals()            → Business_Goals.md

generate_narrative()  ← wrapped in Ralph Wiggum Loop (max 3 iterations)
  └── Each iteration fills any section that is still empty or shows a placeholder:
        executive_summary | bottlenecks | suggestions | next_steps
  └── Loop emits <promise>TASK_COMPLETE</promise> when all 4 sections are filled
  └── If Claude CLI times out on one section, only that section is retried next round

render_briefing()
  └── fills Briefings/Template.md placeholders

write_briefing()
  └── saves Briefings/YYYY-MM-DD.md
```

---

## Ralph Wiggum Loop Integration

The CEO Briefing uses the **Ralph Wiggum Loop** (`ralph_loop.py`) inside
`generate_narrative()` to ensure all four AI-generated sections are produced
even if individual Claude CLI calls time out or fail.

```
Ralph Loop: "CEO Briefing Narrative"  max_iterations=3
│
├── Iteration 1: try all 4 sections
│       ├── executive_summary → OK
│       ├── bottlenecks       → TIMEOUT → placeholder
│       ├── suggestions       → OK
│       └── next_steps        → OK
│       → 1 section still pending — continue
│
├── Iteration 2: retry only "bottlenecks"
│       └── bottlenecks → OK this time
│       → all sections filled → emit <promise>TASK_COMPLETE</promise>
│
└── Loop complete in 2 iterations (reason: token)
```

### COMPLETE_TOKEN

`generate_narrative()` emits this token internally when all sections are
successfully generated:

```
<promise>TASK_COMPLETE</promise>
```

You can also invoke the full briefing pipeline as a Ralph Loop from the
Claude Code CLI:

```
/ralph-loop "Generate CEO briefing for this week --max-iterations 5"
```

---

## Trigger (Automated — Windows Task Scheduler)

```
schtasks /Query /TN "AIEmployee_WeeklyAudit"
```

Runs every Monday at 07:00 AM:
```
python orchestrator.py --run-audit
```

---

## Manual Trigger

```bash
# Preview to stdout (no file written)
python audit_logic.py --dry-run

# Write briefing for last 7 days
python orchestrator.py --run-audit

# Custom period (e.g., last 14 days)
python audit_logic.py --days 14
```

---

## HITL Rules

The CEO Briefing is **read-only** — it does not create invoices or post to social media.
No HITL approval is required. The output is a `.md` file for the CEO to review.

If any goals are flagged:
- **At Risk**: goal is >20% behind pace → highlighted in red in the briefing
- **Stalled**: no progress in 2 weeks → called out in Bottlenecks section

---

## Error Handling

| Failure | Behavior |
|---------|----------|
| Odoo offline | Skips live data; uses `Accounting/Current_Month.md` fallback; logs warning |
| Claude CLI unavailable | Narrative sections show `_[Claude CLI not in PATH]_` |
| Claude CLI timeout (>120s) | Sections show `_[Generation timed out]_` |
| Template missing | Raises `FileNotFoundError` — check `Briefings/Template.md` exists |

---

## Related Files

- `audit_logic.py` — Full audit engine
- `Briefings/Template.md` — Markdown template with `{PLACEHOLDER}` tokens
- `Business_Goals.md` — Q1 and annual targets (edit to update goals)
- `Accounting/Current_Month.md` — Monthly transaction log
- `Social/Social_Summary.md` — Weekly social post log
- `orchestrator.py --run-audit` — CLI entry point
- `scheduled_daily.py` — Monday 07:00 UTC hook
