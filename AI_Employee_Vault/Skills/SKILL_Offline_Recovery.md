---
skill_name: offline_recovery
version: 1.0
tier: platinum
trigger: local_startup
description: >
  On local machine boot, scan Updates/ and Pending_Approval/ for tasks that
  arrived via vault sync during the offline period. Merge findings into
  Dashboard.md and alert the human before the orchestrator enters its main loop.
---

# Skill: Offline Recovery

## Purpose

The local machine may be offline for hours or days while the cloud VM
continues receiving emails, generating plans, and creating draft handoffs.

When the local machine restarts, this skill surfaces every pending item
so the human can review and approve before the main watcher loop starts.

## Flow Diagram

```
Local machine boots
       │
       ▼
orchestrator_local.py main()
       │
       ▼
offline_recovery.recover_on_startup()
       │
       ├── Scan Updates/ ─────────────────────────────────────────────┐
       │    LOCAL_HANDOFF_*.md   → report.handoffs                    │
       │    type:invoice_approval → report.invoice_approvals          │
       │                                                               │
       ├── Scan Pending_Approval/ ─────────────────────────────────────┤
       │    CLOUD_DRAFT_*.md     → report.pending_drafts              │
       │    type:invoice_approval → report.invoice_approvals          │
       │                                                               │
       ▼                                                               │
  RecoveryReport (counts + file lists)                                │
       │                                                               │
       ├── Append "Pending Actions on Boot" to Dashboard.md ◄─────────┘
       │
       ├── Print console banner with all pending items
       │
       ▼
log_action("offline_recovery", "hitl_pending", ...)
       │
       ▼
orchestrator_local.py enters main watcher loop
```

## Trigger

Called automatically by `orchestrator_local.py` at every startup:

```python
from offline_recovery import recover_on_startup
report = recover_on_startup()
```

Also callable standalone:

```bash
python offline_recovery.py          # scan and print
python offline_recovery.py --quiet  # scan, update Dashboard, no console output
```

Returns exit code `0` if no items pending, `1` if items need attention.

## Item Types Detected

| Item type | Source directory | Frontmatter `type` | Action required |
|-----------|-----------------|-------------------|-----------------|
| `local_handoff` | `Updates/` | `local_handoff` | Review plan → move to `Approved/` |
| `invoice_approval` | `Updates/` or `Pending_Approval/` | `invoice_approval` | Verify Odoo draft → move to `Approved/` |
| `cloud_draft` | `Pending_Approval/` | `cloud_draft` | Review draft content → move to `Approved/` |

## Recovery Steps (Human)

1. **Read the console banner** printed by `orchestrator_local.py` at boot.
   It lists every file needing attention.

2. **Open `Dashboard.md`** — the "Pending Actions on Boot" section appended
   at the bottom gives a Markdown-formatted summary.

3. **For each LOCAL_HANDOFF**:
   - Read the plan body inside the file.
   - Confirm the action is correct and authorised.
   - Move the file from `Updates/` → `Approved/`.
   - `ApprovedHandler` executes the plan automatically.

4. **For each invoice_approval**:
   - Open Odoo and verify the draft invoice matches expectations.
   - Move the file from `Updates/` or `Pending_Approval/` → `Approved/`.
   - `ApprovedHandler._execute_invoice_approval()` posts the invoice.

5. **For each CLOUD_DRAFT**:
   - Review the draft content (email reply, social post, etc.).
   - Edit if needed, then move from `Pending_Approval/` → `Approved/`.

## Dashboard Integration

`recover_on_startup()` appends a timestamped section to `Dashboard.md`:

```markdown
---
## Pending Actions on Boot — 2026-02-19 09:15 UTC

**3 item(s)** require attention after local restart.

### Cloud Handoffs (move to `Approved/` to execute)
- `LOCAL_HANDOFF_a1b2c3d4.md` — **LinkedIn post: AI launch** (business, task `a1b2c3d4`)

### Invoice Approvals (review Odoo draft, then move to `Approved/`)
- `LOCAL_HANDOFF_e5f6g7h8.md` — **Draft invoice #42 for Acme Corp** — **$1200.00**

### Cloud Drafts (review content, then move to `Approved/`)
- `CLOUD_DRAFT_i9j0k1l2.md` — **Email reply to client@example.com** (business)
```

## Offline Scenario Walkthrough

```
T+00:00  Local goes offline (suspend / power off)
T+00:30  Email arrives: "Please invoice Acme Corp $1,200"
T+00:31  Cloud routes to business domain, zone: local
T+00:32  Cloud creates draft invoice in Odoo (#42)
T+00:32  Cloud writes Updates/LOCAL_HANDOFF_abc123.md
          (type: invoice_approval, invoice_id: 42)
T+00:32  Cloud writes Signals/HANDOFF_abc123.json
T+06:00  Vault sync (git pull / Syncthing) delivers Updates/ to local
T+09:00  Local machine boots
T+09:01  orchestrator_local.py starts
T+09:01  offline_recovery.recover_on_startup() runs
          → finds LOCAL_HANDOFF_abc123.md
          → prints console alert, updates Dashboard.md
T+09:02  Human reads alert, opens Odoo, verifies invoice #42
T+09:03  Human moves LOCAL_HANDOFF_abc123.md → Approved/
T+09:03  ApprovedHandler._execute_invoice_approval() posts invoice #42
T+09:03  log_transaction() appends row to Accounting/Current_Month.md
T+09:03  Task moved to Done/
```

## Edge Cases

| Situation | Behaviour |
|-----------|-----------|
| No pending items | `recover_on_startup()` prints "vault is up to date", exits 0 |
| File appears after scan | Caught by watchdog UpdatesHandler in main loop |
| Malformed frontmatter | File skipped with warning; logged as `offline_recovery / skipped` |
| Dashboard.md missing | Created automatically by the append open() call |
| Same file in Updates/ and Pending_Approval/ | Counted once per directory; human resolves duplicates |

## Error Handling

- Unreadable files → `logger.warning()` + skip (never crash the startup sequence)
- Dashboard write failure → `logger.warning()` + continue (recovery scan still runs)
- Log write failure → ignored (non-fatal)

## Module Reference

| File | Role |
|------|------|
| `offline_recovery.py` | Recovery scanner; `recover_on_startup()` entry point |
| `orchestrator_local.py` | Calls `recover_on_startup()` before starting watcher loop |
| `config.py` | `UPDATES_DIR`, `PENDING_APPROVAL_DIR`, `DASHBOARD_FILE` |
| `logger.py` | `log_action()` for audit trail |
| `planner.py` | `parse_frontmatter()` for reading task metadata |
| `demo_platinum.py` | End-to-end demo script simulating the offline scenario |

## Company Handbook Cross-Reference

See **Work-Zone Specialization**, **Local Zone** responsibilities, and
**HITL Thresholds** in `Company_Handbook.md`.
