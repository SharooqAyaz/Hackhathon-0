---
skill_name: odoo_accounting
version: 2.0
tier: platinum
trigger: plan_approved | whatsapp | gmail | local_handoff
description: >
  Manages Odoo invoicing across two zones.  Cloud VM creates draft invoices
  and queues HITL handoffs; local machine posts confirmed invoices.
  Full Ralph Wiggum loop with zone-aware routing.
---

# Skill: Odoo Accounting (v2.0 — Platinum Tier)

## Purpose
Handle the full invoice lifecycle across the cloud-local split:
- **Cloud zone**: detect invoice tasks, create draft invoices in Odoo,
  write `LOCAL_HANDOFF` files with `type: invoice_approval` for HITL review.
- **Local zone**: receive handoffs, post confirmed invoices after human approval,
  log every action to `Accounting/Current_Month.md`.

## MCP Server
`odoo_mcp_server.py` — Python MCP stdio server.

| Tool | Cloud mode | Local mode |
|------|-----------|------------|
| `create_invoice` | Allowed | Allowed |
| `get_balance` | Allowed | Allowed |
| `post_invoice` | **Blocked** | Allowed |
| `log_transaction` | Allowed | Allowed |

`ODOO_MODE=cloud` in `.env.odoo` enforces the restriction at the MCP server level.

## Platinum Tier — Cloud Draft Flow

```
┌───────────────────────────────────────────────────────────────────┐
│               PLATINUM TIER — CLOUD DRAFT FLOW                    │
│                                                                    │
│  CLOUD VM                          LOCAL MACHINE                  │
│  ─────────────────────────         ─────────────────────────────  │
│  Approved plan with                Updates/ receives synced        │
│  ODOO_CREATE_INVOICE: block        LOCAL_HANDOFF_<id>.md           │
│       │                                    │                       │
│       ▼                                    ▼                       │
│  create_invoice()              [HITL] Human reviews plan          │
│  (cloud VM, ODOO_MODE=cloud)           │                           │
│       │                          Moves to Approved/               │
│       ▼                                    │                       │
│  Draft invoice #{id}                       ▼                       │
│  created in Odoo               post_invoice(invoice_id)           │
│       │                        (local, full credentials)          │
│       ▼                                    │                       │
│  LOCAL_HANDOFF written                     ▼                       │
│  type: invoice_approval        log_transaction()                  │
│  invoice_id: {id}                          │                       │
│       │                                    ▼                       │
│       └──── vault sync ──────────►     Done/                      │
└───────────────────────────────────────────────────────────────────┘
```

### Cloud Steps (orchestrator_cloud.py)

1. **Detect** — `CloudApprovedHandler._handle_plan()` finds `ODOO_CREATE_INVOICE:`
   in the approved plan body and `ODOO_MODE=cloud` in environment.
2. **Parse** — Extract `partner`, `amount`, `description` via regex.
3. **Create draft** — Call `create_invoice(partner, amount, description)`.
   Returns `invoice_id`.
4. **Write handoff** — Write `Updates/LOCAL_HANDOFF_<id>.md` with
   `type: invoice_approval`, `invoice_id: <id>`, `amount`, `partner`.
5. **Signal** — Write `Signals/HANDOFF_<id>.json` to alert local agent.
6. **Archive** — Move approved plan to `Done/`.

### Local Steps (orchestrator_local.py → orchestrator.py:ApprovedHandler)

1. **Receive** — `UpdatesHandler` detects `LOCAL_HANDOFF_<id>.md` in `Updates/`.
   Logs + prints console alert for human review.
2. **HITL** — Human reads the handoff, verifies the Odoo draft, moves file to
   `Approved/`.
3. **Post** — `ApprovedHandler._execute_invoice_approval(fm, task_id)` reads
   `invoice_id` from frontmatter and calls `post_invoice(invoice_id)`.
4. **Log** — Appends row to `Accounting/Current_Month.md` via
   `odoo_mcp_server._append_to_monthly_log()`.
5. **Done** — Task moved to `Done/`.

---

## Gold Tier — Local-Only Flow (single machine)

```
┌─────────────────────────────────────────────────────────────────┐
│                     RALPH WIGGUM LOOP                           │
│                                                                  │
│  Approved Plan                                                   │
│       │                                                          │
│       ▼                                                          │
│  [Step 1] create_invoice(partner, amount, description)          │
│       │                                                          │
│       ├── amount ≤ $500 ──► [Step 2a] post_invoice(id)          │
│       │                          │                               │
│       │                          ▼                               │
│       │                    log_transaction()                     │
│       │                          │                               │
│       │                          ▼                               │
│       │                       Done/                              │
│       │                                                          │
│       └── amount > $500 ──► [HITL] Pending_Approval/            │
│                                  │                               │
│                            Human approves                        │
│                                  │                               │
│                                  ▼                               │
│                        Approved/ → post_invoice(id)             │
│                                  │                               │
│                                  ▼                               │
│                           log_transaction()                      │
│                                  │                               │
│                                  ▼                               │
│                               Done/                              │
└─────────────────────────────────────────────────────────────────┘
```

---

## Plan Format

For the orchestrator to detect and execute an Odoo invoice action,
the approved plan **must** contain this structured block:

```
ODOO_CREATE_INVOICE:
  partner: Client Corp
  amount: 1200.00
  description: Web development services — February 2026
```

## HITL Approval File Format (invoice_approval)

Written to `Updates/LOCAL_HANDOFF_<id>.md` (Platinum) or
`Pending_Approval/INVOICE_APPROVAL_<id>.md` (Gold):

```yaml
---
type: invoice_approval
task_id: <id>
zone: local
domain: business
invoice_id: <odoo_id>
partner: Client Corp
amount: 1200.00
origin: cloud
created_at: 2026-02-19T02:00:00+00:00
status: pending
reason: Draft invoice #42 created on cloud VM — move to Approved/ to post
---
```

## Trigger Sources

| Source | Detection |
|--------|-----------|
| WhatsApp | Message contains "invoice", "bill", amount |
| Gmail | Subject/body contains invoice keywords |
| File drop | `.md` file in `Inbox/` with invoice content |
| Manual plan | Any approved plan with `ODOO_CREATE_INVOICE:` |
| Cloud handoff | `LOCAL_HANDOFF_*.md` with `type: invoice_approval` |

## Error Handling

| Error | Action |
|-------|--------|
| Odoo unreachable | Log failure, fall back to `_write_local_handoff()` |
| odoo_mcp_server import fails | Log error, fall back to local handoff |
| `create_invoice` returns `success: false` | Log error, fall back to local handoff |
| `post_invoice` blocked (cloud mode) | Log warning, return error dict |
| Partner not found | Auto-create partner in Odoo, log creation |
| Post failure (missing fields) | Log error, keep draft open |

## Constraints
- NEVER call `post_invoice()` from the cloud VM (blocked by `ODOO_MODE=cloud`)
- NEVER post an invoice without prior HITL approval if amount > $500
- NEVER modify posted invoices (Odoo locks them)
- Always log to `Accounting/Current_Month.md` after any Odoo action
- Always log to `Logs/YYYY-MM-DD.json` via `logger.log_action()`

## Module Reference

| File | Role |
|------|------|
| `odoo_mcp_server.py` | MCP server; enforces `ODOO_MODE` guard on `post_invoice` |
| `orchestrator_cloud.py` | `CloudApprovedHandler._handle_cloud_invoice_draft()` |
| `orchestrator.py` | `ApprovedHandler._execute_invoice_approval()` |
| `orchestrator_local.py` | `UpdatesHandler` receives cloud handoffs |
| `deploy/cloud_setup.sh` | Installs Odoo 17 + Nginx + backup cron on VM |
| `deploy/nginx_odoo.conf` | Nginx HTTPS reverse proxy for Odoo |
| `deploy/backup_odoo.sh` | Daily pg_dump backup with rotation + integrity check |

## Company Handbook Cross-Reference
See **HITL Thresholds**, **Business Domain**, **Work-Zone Specialization**,
and **Cloud Security Rule** sections in `Company_Handbook.md`.
