---
skill_name: audit_log
version: 2.0
tier: gold
trigger: automatic (called after every action in every module)
description: >
  Append-safe, thread-safe JSON audit logging. Every action in the AI Employee
  system writes a structured entry to Logs/YYYY-MM-DD.json. Entries are
  retained for 90 days and queryable via query_logs().
---

# Skill: Audit Logging

## Purpose

Maintain a complete, tamper-resistant audit trail of every action the system
takes — from file drops and Gmail fetches to MCP calls and CEO briefing
generation.  The log is the single source of truth for debugging, compliance,
and the CEO briefing data pipeline.

## Module

`logger.py` — three public functions:

| Function | Signature | Purpose |
|----------|-----------|---------|
| `log_action` | `(action_type, status, reference_id, details="", *, actor="system") -> dict` | Append one entry |
| `purge_old_logs` | `(retention_days=90) -> int` | Delete files older than N days |
| `query_logs` | `(days=7, *, action_type=None, status=None, actor=None, reference_id=None) -> list[dict]` | Programmatic query |

---

## Log Schema

Each entry is a JSON object with six fields:

```json
{
    "timestamp":    "2026-02-19T10:32:45.123456+00:00",
    "action_type":  "odoo_create_invoice",
    "status":       "success",
    "actor":        "orchestrator",
    "reference_id": "abc12345",
    "details":      "Draft invoice #42 for Acme Corp $750.00"
}
```

### Field reference

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | ISO-8601 UTC | When the action occurred |
| `action_type` | string | What happened (see catalogue below) |
| `status` | string | Outcome (see values below) |
| `actor` | string | Which component fired the event |
| `reference_id` | string | Task ID, invoice ID, `"startup"`, etc. |
| `details` | string | Human-readable note (≤ 500 chars) |

### Status values

| Value | Meaning |
|-------|---------|
| `success` | Completed normally |
| `failed` | Error — check `details` |
| `pending` | Deferred (e.g., queued for retry) |
| `hitl_pending` | Awaiting human approval |
| `dry_run` | Simulated, no side effects |
| `quarantined` | Moved to `/Quarantine` after exhausted retries |
| `queued` | Moved to `/Queued` for startup retry |

### Actor values

| Actor | Source module |
|-------|---------------|
| `orchestrator` | `orchestrator.py` |
| `planner` | `planner.py` |
| `gmail_watcher` | `gmail_watcher.py` |
| `odoo_mcp` | `odoo_mcp_server.py` |
| `social_mcp` | `social_mcp_server.py` |
| `browser_mcp` | `mcp_browser_server.py` |
| `retry_handler` | `retry_handler.py` |
| `audit` | `audit_logic.py` |
| `system` | default / unspecified |

---

## Action Type Catalogue

### Orchestrator

| action_type | Fired when |
|-------------|-----------|
| `orchestrator` | System startup / shutdown |
| `file_drop` | File copied from `Inbox/` → `Needs_Action/` |
| `plan_approved` | Approved plan detected in `Approved/` |
| `mcp_execute` | MCP execution failed (all retries exhausted) |
| `mcp_dispatch` | Individual action dispatch error |
| `plan_quarantined` | Plan moved to `/Quarantine` |
| `plan_queued` | Plan moved to `/Queued` for retry |

### MCP Actions

| action_type | Fired when |
|-------------|-----------|
| `odoo_invoice` | Invoice created or HITL-pending |
| `odoo_invoice_approved` | HITL-approved invoice posted |
| `social_post` | Social post HITL request created |
| `social_post_executed` | Social post published after HITL approval |
| `linkedin_post` | LinkedIn post published |

### Planner

| action_type | Fired when |
|-------------|-----------|
| `plan_generated` | Plan file written to `Plans/` |

### Gmail

| action_type | Fired when |
|-------------|-----------|
| `gmail_fetch` | Gmail poll completed |

### Odoo MCP Server (internal)

| action_type | Fired when |
|-------------|-----------|
| `odoo_create_invoice` | Invoice draft created in Odoo |
| `odoo_post_invoice` | Invoice confirmed in Odoo |
| `odoo_get_balance` | Balance query executed |
| `odoo_log_transaction` | Transaction appended to vault |

### Social MCP Server (internal)

| action_type | Fired when |
|-------------|-----------|
| `social_facebook_post` | Facebook post attempt |
| `social_instagram_post` | Instagram post attempt |
| `social_x_post` | X (Twitter) post attempt |
| `social_post_multi` | Multi-platform post attempt |
| `social_weekly_summary` | Social_Summary.md refreshed |

### Audit / CEO Briefing

| action_type | Fired when |
|-------------|-----------|
| `ceo_briefing` | Briefing written or dry-run |

---

## Storage Layout

```
Logs/
  2026-02-19.json          ← today (active file)
  2026-02-19.json.lock     ← held during writes (auto-released)
  2026-02-18.json          ← yesterday (read-only)
  2026-02-18.json.bak      ← backup if corruption was detected
  …
  2025-11-21.json          ← oldest within 90-day window
```

Files older than **90 days** are automatically deleted at orchestrator startup
via `purge_old_logs()`.  The constant `LOG_RETENTION_DAYS = 90` is defined in
`config.py`.

---

## Thread Safety

`log_action` uses `filelock.FileLock` on a `.json.lock` sidecar file so
concurrent writes from the orchestrator, Gmail poller thread, and MCP servers
never produce corrupted JSON.  Lock timeout is 5 seconds; if the lock cannot
be acquired the write is lost but the system continues.

Corruption recovery: if a log file fails JSON parsing, it is renamed
`*.json.bak` and a fresh file is started.

---

## How to Add `log_action` to a New Module

```python
from logger import log_action

# Successful action
log_action(
    "my_action_type",
    "success",
    task_id,
    "Human-readable summary of what happened",
    actor="my_module",       # use a short, consistent identifier
)

# Failed action
log_action(
    "my_action_type",
    "failed",
    task_id,
    str(exception)[:500],
    actor="my_module",
)
```

Rules:
1. Call `log_action` **after** the action completes (success or failure).
2. Keep `details` under 500 characters.
3. Always pass `actor=` so entries are attributable.
4. Never call `log_action` inside a `FileLock` — it acquires its own lock.

---

## Programmatic Querying

```python
from logger import query_logs

# All errors in the past 24 hours
errors = query_logs(days=1, status="failed")

# All Odoo invoice logs this week
invoices = query_logs(days=7, action_type="odoo_create_invoice")

# Everything the orchestrator did today
orch_entries = query_logs(days=1, actor="orchestrator")

# Specific task trace
task_trace = query_logs(days=7, reference_id="abc12345")
```

`query_logs` reads all matching daily files and returns a flat list ordered
oldest-first.  It is used by `audit_logic.py` for the CEO briefing and by
`logger.py --action-type` for CLI inspection.

---

## CLI Inspection

```bash
# Show all log entries from the past 24 hours
python logger.py --days 1

# Show only failures
python logger.py --days 7 --status failed

# Show all orchestrator events today
python logger.py --days 1 --actor orchestrator

# Count entries for the past week
python logger.py --days 7 --count

# Purge logs older than 90 days
python logger.py --purge
```

---

## Retention Policy

| Setting | Value | Location |
|---------|-------|----------|
| Retention window | **90 days** | `config.LOG_RETENTION_DAYS` |
| Purge trigger | Every orchestrator startup | `orchestrator.main()` |
| Manual purge | `python logger.py --purge` | CLI |

Files deleted by purge: `*.json`, `*.json.bak`, `*.json.lock` whose date stem
is strictly older than the cutoff.

---

## Verification Checklist

After running any task, confirm audit integrity:

```bash
# 1. Check today's log exists and is valid JSON
python -m json.tool Logs/$(date +%Y-%m-%d).json

# 2. Verify entry count increased
python logger.py --days 1 --count

# 3. Check for any failures
python logger.py --days 1 --status failed

# 4. Inspect a specific task
python logger.py --days 1  # then search for task id in output

# 5. Confirm actor field is present in recent entries
python logger.py --days 1 --actor orchestrator --count
```

Expected output for a file-drop task:
```json
[
  {
    "timestamp": "2026-02-19T10:00:01.000000+00:00",
    "action_type": "file_drop",
    "status": "success",
    "actor": "orchestrator",
    "reference_id": "abc12345",
    "details": "File dropped: invoice_request.txt"
  },
  {
    "timestamp": "2026-02-19T10:00:03.000000+00:00",
    "action_type": "plan_generated",
    "status": "success",
    "actor": "system",
    "reference_id": "abc12345",
    "details": "Plan created. Approval required: False"
  }
]
```
