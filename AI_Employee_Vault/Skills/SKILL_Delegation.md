---
skill_name: delegation
version: 2.0
tier: platinum
trigger: auto | cross_zone_plan
description: >
  Manages task handoff between cloud and local agents using claim-by-move
  atomicity, two-tier signal delivery (file + A2A HTTP), and conflict
  resolution by timestamp.  Prevents duplicate execution when multiple agents
  share a synced vault.
---

# Skill: Delegation (Cloud ↔ Local Handoff)

## Purpose
Ensure every task is processed by **exactly one agent** even when the vault
is replicated across machines (Git sync or Syncthing).  Three mechanisms work
together:

1. **Zone-based routing** — primary exclusion gate (cloud only touches
   `zone: cloud` tasks, local only executes `zone: local` tasks).
2. **Claim-by-move** — secondary guard for single-machine multi-process
   scenarios; writes an audit trail for every claim.
3. **Two-tier signal delivery** — every handoff writes a durable file signal
   (Tier 1) and, when available, also POSTs an HTTP signal to the target
   agent's A2A server (Tier 2) for real-time delivery.

---

## Folder Structure

```
AI_Employee_Vault/
├── Needs_Action/                  # New tasks land here (shared via sync)
│   ├── personal/                  # Alias: Personal/Needs_Action/
│   └── business/                  # Alias: Business/Needs_Action/
├── In_Progress/
│   ├── cloud/                     # Tasks atomically claimed by cloud agent
│   └── local/                     # Tasks atomically claimed by local agent
├── Plans/
│   ├── personal/                  # Plans for personal-domain tasks
│   └── business/                  # Plans for business-domain tasks
├── Pending_Approval/
│   ├── CLOUD_DRAFT_<id>.md        # Cloud drafts awaiting human review
│   ├── personal/                  # Personal-domain HITL reviews
│   └── business/                  # Business-domain HITL reviews
├── Updates/                       # Cloud → local handoff staging
│   └── LOCAL_HANDOFF_<id>.md      # Synced to local machine for execution
├── Signals/                       # Lightweight inter-agent notifications
│   ├── HANDOFF_<id>.json          # Cloud signals local: handoff is ready (Tier 1)
│   ├── CLAIMED_<id>.json          # Agent signals: file has been claimed
│   └── A2A_<ts>_<id>_<type>.json  # A2A server-received signals (Tier 2, acked)
└── Approved/                      # Human-approved files ready for execution
```

---

## Two-Tier Signal Delivery

Every call to `write_handoff_signal()` delivers the signal via both tiers:

| Tier | Mechanism | When written | Failure mode |
|------|-----------|--------------|--------------|
| **1 — File** | `Signals/HANDOFF_<id>.json` written to disk | Always, first | Cannot fail (local disk write) |
| **2 — A2A HTTP** | POST to `<A2A_TARGET_URL>/signal` | If `A2A_API_KEY` + `A2A_TARGET_URL` are set | Logged as warning; Tier 1 is the fallback |

Tier 1 is the **reliable audit record**.  Tier 2 adds real-time wakeup for the
target agent without polling delays.

### Delivery priority policy

| Signal priority | Tier 1 | Tier 2 (HTTP) |
|-----------------|--------|----------------|
| `normal` | Always | Only if server was reachable on last check |
| `urgent` | Always | Always attempted (bypasses cache) |

### Fallback sequence

```
write_handoff_signal(task_id, file, urgent=False)
  │
  ├─ [Tier 1] _write_signal("handoff_ready", ...)  → Signals/HANDOFF_<id>.json
  │    (always succeeds)
  │
  └─ [Tier 2] a2a_client.send_handoff_signal(...)
        │
        ├─ is_configured() == False  →  skip (file-only mode)
        │
        ├─ is_configured() == True
        │    │
        │    ├─ urgent=True  →  always attempt HTTP
        │    │
        │    └─ urgent=False →  attempt HTTP only if server recently healthy
        │
        └─ HTTP POST /signal  →  {"success": true, "method": "a2a"|"both"}
             │
             ├─ 200 OK  →  log success, update health cache
             └─ Error   →  log warning (non-fatal), Tier 1 already delivered
```

---

## Delegation Protocol

### Step 1 — Task Arrives in Needs_Action/

A new `.md` task file appears in `Needs_Action/` (via Gmail watcher, file
drop, or vault sync from the cloud machine).

### Step 2 — Agent Claims the File (Claim-by-Move)

```python
from claim_by_move import claim, AGENT_CLOUD

claimed_path = claim(filepath, AGENT_CLOUD)
if claimed_path is None:
    return  # another agent already claimed it — stop
```

`os.rename()` is atomic on a single filesystem.  The first agent to call it
wins; all others see `FileNotFoundError` and skip the file.

**Audit trail:** `claim_by_move` logs to `Logs/` and writes a
`Signals/CLAIMED_<id>.json` signal.

### Step 3 — Cloud Generates Plan and Routes by Zone

```
claimed: In_Progress/cloud/<id>.md
         |
         v  domain_router.route_file()
         |  → stamps domain: business
         |  → stamps zone: cloud | local
         v
Business/Needs_Action/<id>.md
         |
         v  planner.process_needs_action_file()
         v
Plans/PLAN_<id>.md
```

### Step 4 — Zone Routing Determines Execution Path

```
zone: cloud
  → CloudApprovedHandler._write_cloud_draft()
  → Pending_Approval/CLOUD_DRAFT_<id>.md
  → Human reviews and approves
  → (Cloud draft is final — no local execution needed)

zone: local
  → CloudApprovedHandler._write_local_handoff()
  → Updates/LOCAL_HANDOFF_<id>.md
  → write_handoff_signal(task_id, file)
      [Tier 1] Signals/HANDOFF_<id>.json  (always)
      [Tier 2] POST /signal to A2A server  (if configured)
  → Vault sync copies both files to local machine
  → Local SignalsHandler prints alert
  → Human reviews Updates/ file, moves to Approved/
  → LocalOrchestrator.ApprovedHandler executes with full MCP credentials
```

---

## Cross-Zone Handoff — Detailed Flow

```
CLOUD VM                                    LOCAL MACHINE
─────────────────────────────               ─────────────────────────────
Inbox/ receives email task
  │
  ▼
NeedsActionHandler.on_created()
  │  claim("cloud")  → In_Progress/cloud/
  ▼
domain_router → zone: local stamped
planner → Plans/PLAN_<id>.md
  │
  ▼
[Human approves plan]
  │  Approved/PLAN_<id>.md
  ▼
CloudApprovedHandler._write_local_handoff()
  │  Updates/LOCAL_HANDOFF_<id>.md
  │
  ├─ [Tier 1] Signals/HANDOFF_<id>.json ──────────────────────────────────┐
  │                                                                        │
  └─ [Tier 2] POST /signal ──────────────────────────────────────────────►│
       (A2A HTTP, if configured)                                           │
                                                                           │
[Vault sync: git push / Syncthing]                                         │
                                            ◀── git pull / Syncthing sync  │
                                            Updates/LOCAL_HANDOFF_<id>.md  │
                                            + Signals/HANDOFF_<id>.json ◄──┘
                                              │
                                              ▼
                                            SignalsHandler._handle()
                                              │  Prints console alert
                                              │  Logs hitl_pending
                                              ▼
                                            [Human reviews LOCAL_HANDOFF_<id>.md]
                                              │  moves to Approved/
                                              ▼
                                            ApprovedHandler._execute_plan()
                                              │  live Odoo / social / WhatsApp MCP calls
                                              ▼
                                            Done/LOCAL_HANDOFF_<id>.md
```

> **Note:** When A2A is configured, the local agent receives the signal
> immediately via HTTP (real-time).  When A2A is not available (offline,
> unconfigured), the local agent picks up the signal on the next watchdog
> poll cycle after vault sync completes — typically within 60 seconds.

---

## Conflict Resolution

### Single-machine race (two processes, same filesystem)
`os.rename()` atomicity guarantees exactly-once claiming.  No additional
logic needed.

### Synced vault (two machines)
Each machine has its own copy of the file; rename atomicity is local.
Primary solution: **zone-based routing** (cloud never executes local-zone
tasks, local never processes cloud-zone drafts).

If stale `In_Progress/` entries are found after a crash, use:

```python
from claim_by_move import resolve_conflict

# If modification timestamp of incoming file > existing In_Progress file:
#   → discard stale entry, claim fresh
# Otherwise:
#   → skip (existing claim is newer / valid)
claimed = resolve_conflict(filepath, agent)
```

### Signal conflict
Two agents write a signal for the same task at nearly the same time.
Both signals are kept (different filenames: `HANDOFF_<id>.json`,
`CLAIMED_<id>.json`).  The **timestamp** field inside each JSON file is the
authoritative ordering.

---

## A2A Server Operation

### Start the server (PM2 — recommended)

```bash
# Start all services including a2a_server
pm2 start ecosystem.config.js

# Or start only the A2A server
pm2 start ecosystem.config.js --only a2a_server

# Tail logs
pm2 logs a2a_server
```

### Start the server (manual)

```bash
# From the vault directory
python3 a2a_server.py --host 127.0.0.1 --port 5001

# With debug logging
python3 a2a_server.py --debug

# Self-test (verifies connectivity)
python3 a2a_server.py --test
```

### Nginx reverse proxy snippet (optional, for HTTPS access)

Add to the `server { ... }` block in `deploy/nginx_odoo.conf` if the local
machine needs to reach the cloud A2A server over HTTPS:

```nginx
location /a2a/ {
    proxy_pass         http://127.0.0.1:5001/;
    proxy_set_header   Host $host;
    proxy_set_header   X-Real-IP $remote_addr;
    proxy_read_timeout 10s;
}
```

Then set `A2A_TARGET_URL=https://yourdomain.com/a2a` in `.env.a2a` on the
local machine.

### Client configuration (.env.a2a)

```ini
# Shared secret — generate with:
#   python -c "import secrets; print(secrets.token_hex(32))"
A2A_API_KEY=<strong-random-key>

# Server bind (on the machine running a2a_server.py)
A2A_HOST=127.0.0.1
A2A_PORT=5001

# Target URL (on the machine sending signals)
A2A_TARGET_URL=http://127.0.0.1:5001       # same-machine demo
# A2A_TARGET_URL=https://yourdomain.com/a2a  # cloud → local via HTTPS

# Timeout for HTTP calls (keep short; file fallback handles the rest)
A2A_TIMEOUT_SECONDS=5
```

### A2A API reference

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| `GET`  | `/health` | None | Server liveness check |
| `POST` | `/signal` | Bearer | Submit a signal; body: `{task_id, type, source_agent?, target_agent?, payload?, priority?}` |
| `GET`  | `/pending` | Bearer | List unacknowledged signals |
| `POST` | `/ack/<signal_id>` | Bearer | Acknowledge a signal (renames file to `*_acked.json`) |

### Python usage examples

```python
# Sending an urgent handoff signal
from claim_by_move import write_handoff_signal
write_handoff_signal(
    task_id="abc12345",
    handoff_file="Updates/LOCAL_HANDOFF_abc12345.md",
    urgent=True,   # bypasses health cache, always tries HTTP
)

# Sending a generic signal via the client directly
from a2a_client import send_signal
result = send_signal(
    task_id="abc12345",
    signal_type="invoice_approval",
    source_agent="cloud",
    target_agent="local",
    payload={"invoice_id": 42, "amount": 250.00},
    priority="urgent",
)
print(result)  # {"success": True, "method": "both"}

# Checking if A2A is configured
from a2a_client import is_configured, is_available
if is_configured():
    reachable = is_available("http://127.0.0.1:5001")
```

---

## Signal Types Reference

| Signal type | Written by | Filename pattern | Meaning |
|-------------|-----------|-----------------|---------|
| `claimed` | `claim_by_move.claim()` | `CLAIMED_<id>.json` | File atomically claimed by agent |
| `handoff_ready` | `write_handoff_signal()` | `HANDOFF_<id>.json` | Handoff file synced; local action needed |
| `invoice_approval` | `_handle_cloud_invoice_draft()` | `HANDOFF_<id>.json` | Odoo draft ready for local approval |
| `released` | `release()` (implicit) | `CLAIMED_<id>.json` | File returned to Needs_Action/ |
| *(custom)* | `a2a_client.send_signal()` | `A2A_<ts>_<id>_<type>.json` | Any application-defined signal |

---

## HITL Gates for Delegation

| Handoff type | Trigger | Human action |
|---|---|---|
| Cloud draft | `zone: cloud` plan approved | Review `Pending_Approval/CLOUD_DRAFT_*.md`; move to `Approved/` to accept |
| Local handoff | `zone: local` plan approved | Review `Updates/LOCAL_HANDOFF_*.md`; move to `Approved/` to execute |
| Domain review | `cross` domain detected | Review `Pending_Approval/DOMAIN_REVIEW_*.md` |
| Signal alert | `Signals/HANDOFF_*.json` arrives on local | Console alert printed; no file action needed |

---

## Error Handling

| Scenario | Response |
|---|---|
| Claim fails (`FileNotFoundError`) | Skip — another agent owns it |
| Plan generation fails after claim | `release(claimed, agent)` → file returns to `Needs_Action/` |
| Stale `In_Progress/` entry | `resolve_conflict()` by timestamp |
| Handoff file missing after signal | Local agent logs warning; human re-triggers sync |
| Signal file malformed JSON | Warning logged; watchers continue |
| A2A server unreachable | Warning logged; Tier 1 file signal already delivered |
| A2A auth failure (401) | Error logged; health cache marked unavailable; file fallback used |

---

## Module Reference

| Module | Function | Purpose |
|---|---|---|
| `claim_by_move.py` | `claim(filepath, agent)` | Atomic rename claim |
| `claim_by_move.py` | `release(filepath, agent)` | Return file to Needs_Action/ |
| `claim_by_move.py` | `resolve_conflict(filepath, agent)` | Timestamp-based conflict resolution |
| `claim_by_move.py` | `write_handoff_signal(task_id, file, urgent)` | Two-tier signal: file + A2A HTTP |
| `claim_by_move.py` | `is_claimed(task_id)` | Check current claim owner |
| `a2a_server.py` | Flask app | Receives and stores A2A signals; exposes `/signal`, `/health`, `/pending`, `/ack` |
| `a2a_client.py` | `send_signal(...)` | Two-tier signal sender (HTTP + file fallback) |
| `a2a_client.py` | `send_handoff_signal(...)` | Convenience wrapper for handoff signals |
| `a2a_client.py` | `is_configured()` | Check if A2A env vars are set |
| `a2a_client.py` | `is_available(url)` | Health check with in-process cache |
| `orchestrator_cloud.py` | `NeedsActionHandler` | Calls claim before routing |
| `orchestrator_cloud.py` | `_write_local_handoff()` | Writes Updates/ + two-tier Signals/ |
| `orchestrator_local.py` | `LocalNeedsActionHandler` | Calls claim before routing |
| `orchestrator_local.py` | `SignalsHandler` | Watches Signals/ for HANDOFF events |
| `orchestrator_local.py` | `UpdatesHandler` | Watches Updates/ for handoff files |

---

## Company Handbook Cross-Reference
See **Work-Zone Specialization** and **Zone Security Policy** in
`Company_Handbook.md`.
See **SKILL_Domain_Router.md** for zone classification rules.
See **SKILL_Offline_Recovery.md** for boot-time pending-handoff recovery.
