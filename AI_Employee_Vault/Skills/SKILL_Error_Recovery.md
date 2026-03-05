---
skill_name: error_recovery
version: 1.0
tier: gold
trigger: automatic (activated on any MCP call failure inside orchestrator)
description: >
  Detects MCP failures, retries with exponential backoff, routes unrecoverable
  tasks to /Quarantine, queues transient failures in /Queued for startup retry,
  and posts alerts to Dashboard.md so the human operator is always informed.
---

# Skill: Error Recovery & Graceful Degradation

## Purpose

Ensure no task is silently lost when an external API (Odoo, social platforms,
LinkedIn/Playwright) is temporarily or permanently unavailable.

## Modules

| File                | Role                                                     |
|---------------------|----------------------------------------------------------|
| `retry_handler.py`  | `with_retry()` — exponential backoff, `AllRetriesExhausted` |
| `orchestrator.py`   | `_quarantine_plan`, `_queue_plan`, `_notify_dashboard_error` |
| `config.py`         | `QUEUED_DIR`, `QUARANTINE_DIR` path constants            |

---

## Retry Logic (`retry_handler.with_retry`)

```
with_retry(fn, max_attempts=3, base_delay=2.0, label="")
```

| Attempt | Wait before next attempt |
|---------|--------------------------|
| 1       | 2 s                      |
| 2       | 4 s                      |
| 3       | raises `AllRetriesExhausted` |

**Handles both failure modes used by MCP servers:**
- Function raises an exception (e.g., `ConnectionError`, `RuntimeError`)
- Function returns `{"success": False, "error": "..."}` (MCP convention)

Both are treated as retryable failures.

---

## Error Flow (End-to-End)

```
orchestrator._execute_plan(plan_path)
    │
    ├── _execute_mcp_steps(task_id, plan_body)
    │       │
    │       └── _run_action(task_id, action)
    │               │
    │               ├── with_retry(lambda: create_invoice(...))
    │               │       ├── attempt 1 fails → wait 2s
    │               │       ├── attempt 2 fails → wait 4s
    │               │       └── attempt 3 fails → raise AllRetriesExhausted
    │               │
    │               └── AllRetriesExhausted → re-raised by _execute_mcp_steps
    │
    ├── except AllRetriesExhausted:
    │       ├── "cannot reach" / "connection" in error?
    │       │       └── YES → _queue_plan(plan_path, task_id, reason)
    │       │                   • moves plan to /Queued/
    │       │                   • logs "plan_queued" entry
    │       │                   • _notify_dashboard_error(...)
    │       │
    │       └── NO (auth error, bad data, etc.)
    │               └── _quarantine_plan(plan_path, task_id, reason)
    │                       • moves plan to /Quarantine/
    │                       • logs "plan_quarantined" entry
    │                       • _notify_dashboard_error(...)
    │
    └── except Exception (unexpected error):
            └── _quarantine_plan(plan_path, task_id, reason)
```

---

## Folder Semantics

### `/Queued`
Tasks routed here when an API is **temporarily unreachable** (connection error
or timeout after 3 retries).

- **Automatic retry**: on orchestrator startup `recover_pending()` moves every
  file from `/Queued` → `/Approved/` and re-attempts execution.
- **Manual retry**: move any `.md` file from `/Queued` to `/Approved/` at any
  time; the file-watcher will pick it up.

### `/Quarantine`
Tasks routed here when errors are **not transient** — authentication failures,
malformed data, or any unrecognised exception.

- **Human action required**: inspect the file, fix the underlying problem
  (e.g., update credentials, correct the plan body), then move it to
  `/Approved/` for re-execution.
- Files in `/Quarantine` are **never** auto-retried.

---

## Dashboard Notification

Every quarantined or queued plan appends an alert line to `Dashboard.md`:

```
## Recent Activity
- [2026-02-19T10:00:00+00:00] ⚠ ERROR task abc12345: Quarantined after retries — Cannot reach Odoo...
- [2026-02-19T10:05:00+00:00] ⚠ ERROR task def67890: Queued (API down) — will retry at startup: ...
```

The operator should review `Dashboard.md` as the first stop when something
goes wrong.

---

## MCP Calls Protected by Retry

| Orchestrator call site         | Label                        |
|--------------------------------|------------------------------|
| `_run_action` → `create_invoice`  | `odoo_create_invoice`     |
| `_run_action` → `post_invoice`    | `odoo_post_invoice`       |
| `_run_action` → `linkedin_post`   | `linkedin_post`           |
| `_execute_social_post` → `post_to_platforms` | `social_post_to_platforms` |
| `_execute_invoice_approval` → `post_invoice` | `odoo_post_approved_invoice` |

Social-post and LinkedIn-post **HITL file writes** (creating files in
`Pending_Approval/`) are local filesystem operations and do not need retry.

---

## Graceful Degradation for Watchers

If an external API is known to be down at task-ingestion time (file drop,
Gmail poll), the task still progresses through the normal pipeline:
`Inbox → Needs_Action → Plans → Pending_Approval → Approved`. It only hits
the retry machinery at the MCP-execution stage, so the queue never backs up
at the watcher level.

---

## Simulating a Failure (Verification)

1. **Stop Odoo** (or point `ODOO_URL` to a dead host in `.env.odoo`).
2. Drop a file into `Inbox/` with invoice content (or approve an existing plan).
3. Observe orchestrator logs:
   ```
   [odoo_create_invoice] Attempt 1/3 failed: ... — retrying in 2s
   [odoo_create_invoice] Attempt 2/3 failed: ... — retrying in 4s
   [odoo_create_invoice] All 3 attempts exhausted.
   Plan queued for later retry: PLAN_<id>.md
   ```
4. Check `Queued/` — the plan file should be there.
5. Check `Dashboard.md` — an `⚠ ERROR` line should appear.
6. **Restart Odoo**, then restart (or wait for) the orchestrator.
7. The plan moves from `Queued/ → Approved/ → Done/` automatically.

---

## Configuration

| Config key               | Default | Description                              |
|--------------------------|---------|------------------------------------------|
| `MAX_MCP_RETRIES`        | `3`     | Passed to `with_retry` (informational)   |
| `_DEFAULT_MAX_ATTEMPTS`  | `3`     | In `retry_handler.py`                    |
| `_DEFAULT_BASE_DELAY`    | `2.0 s` | First backoff delay (doubles each round) |
