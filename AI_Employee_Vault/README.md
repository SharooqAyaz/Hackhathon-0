# Platinum-Tier AI Employee Vault

A fully autonomous AI employee built on Claude, Python, and MCP.
It watches your inbox 24/7 from a cloud VM, classifies tasks, plans actions,
enforces human-in-the-loop approval gates, delegates execution to your local
machine, backs up Odoo nightly, and recovers every pending handoff the moment
your laptop wakes up.

---

## Table of Contents

1. [Overview](#overview)
2. [Tier Progression](#tier-progression)
3. [Platinum Architecture](#platinum-architecture)
4. [Work-Zone Split — Cloud vs Local](#work-zone-split--cloud-vs-local)
5. [Cloud VM Setup (Step 5)](#cloud-vm-setup-step-5)
6. [Vault Sync & Delegation](#vault-sync--delegation)
7. [Security Model](#security-model)
8. [Offline Recovery](#offline-recovery)
9. [Module Reference](#module-reference)
10. [Directory Structure](#directory-structure)
11. [Prerequisites](#prerequisites)
12. [Setup — Local Machine](#setup--local-machine)
13. [Setup — Cloud VM](#setup--cloud-vm)
14. [Configuration](#configuration)
15. [Running the System](#running-the-system)
16. [Platinum Demo Walkthrough](#platinum-demo-walkthrough)
17. [Gold Demo Walkthroughs](#gold-demo-walkthroughs)
18. [HITL Approval Gates](#hitl-approval-gates)
19. [Error Recovery](#error-recovery)
20. [Audit Logging](#audit-logging)
21. [Ralph Wiggum Loop](#ralph-wiggum-loop)
22. [CEO Briefing](#ceo-briefing)
23. [Skills Reference](#skills-reference)
24. [Lessons Learned](#lessons-learned)

---

## Overview

The **Platinum-Tier AI Employee** extends the Gold Tier with a persistent
cloud VM that keeps working even when your laptop is off:

| Capability | Gold | Platinum |
|-----------|------|----------|
| Inbox monitoring | local only | 24/7 cloud VM + local |
| Domain routing | local | cloud (triage) → local (execute) |
| Invoice creation | local Odoo | cloud VM Odoo, draft only |
| Invoice posting | local, HITL >$500 | local only, always HITL |
| Social publishing | local, HITL always | local only, HITL always |
| Vault sync | none | Git / Syncthing |
| Secret isolation | .gitignore | zone enforcement + pre-commit scan |
| Offline recovery | manual | automatic on local boot |
| PostgreSQL backup | none | daily pg_dump + rotation |
| HTTPS endpoint | none | Nginx + Let's Encrypt |
| Process manager | none | PM2 on cloud VM |

---

## Tier Progression

```
Bronze  →  Silver  →  Gold  →  Platinum
  │           │          │          │
File       + Gmail    + Domain   + Cloud VM (24/7 triage)
watcher    polling    routing   + Zone split (cloud/local)
+ basic    + planner  + MCP     + Vault sync (Git/Syncthing)
  planner             servers   + Claim-by-move (no duplicates)
                      + HITL    + Security guard (pre-commit scan)
                      + Retry   + Odoo on cloud (ODOO_MODE=cloud)
                      + Audit   + Nginx + HTTPS + pg_dump backup
                      + Ralph   + Offline recovery on local boot
                      + CEO     + Platinum demo (10-phase script)
                        Briefing
```

| Tier | Key Addition |
|------|-------------|
| Bronze | File watcher, plan execution |
| Silver | Gmail, Claude planner, Skills |
| Gold | MCP (Odoo/Social/Browser), HITL, retry/queue/quarantine, audit, Ralph Loop, CEO Briefing |
| Platinum | Cloud VM, zone routing, vault sync, claim-by-move, security guard, Odoo on cloud, offline recovery |

---

## Platinum Architecture

```
          CLOUD VM (always on)
  ┌──────────────────────────────────────────────────────────┐
  │  Inbox/ ──► orchestrator_cloud.py                        │
  │                │                                          │
  │         domain_router.py   zone_router.py                │
  │         (Claude API)       zone: cloud | zone: local      │
  │                │                                          │
  │          planner.py  ──►  Plans/PLAN_<id>.md             │
  │                │                                          │
  │        CloudApprovedHandler                               │
  │         ├─ zone:cloud  ──► Pending_Approval/CLOUD_DRAFT_ │
  │         │                  (email reply, social draft)    │
  │         │                                                  │
  │         ├─ zone:local  ──► Updates/LOCAL_HANDOFF_<id>.md │
  │         │                  (live MCP needed)              │
  │         │                                                  │
  │         └─ ODOO_CREATE_INVOICE + ODOO_MODE=cloud         │
  │                ├─ create_invoice() ──► Odoo draft         │
  │                └─ Updates/LOCAL_HANDOFF_ (invoice_approval│
  │                                                            │
  │  Odoo 17 ◄──► Nginx (HTTPS) ◄── public internet          │
  │  PostgreSQL 15  pg_dump  02:00 UTC  /var/backups/odoo/   │
  │  PM2: orchestrator_cloud  gmail_watcher                  │
  └────────────────────│─────────────────────────────────────┘
                        │
               Git / Syncthing sync
               (Updates/ → local)
                        │
          LOCAL MACHINE (secrets + execution)
  ┌──────────────────────────────────────────────────────────┐
  │  orchestrator_local.py starts                            │
  │         │                                                 │
  │  offline_recovery.recover_on_startup()                   │
  │    Scan Updates/  + Pending_Approval/                    │
  │    ──► Dashboard.md  + console banner                    │
  │         │                                                 │
  │  UpdatesHandler ──► notify human ──► human moves         │
  │  SignalsHandler ──► console alert    LOCAL_HANDOFF →     │
  │                                      Approved/           │
  │         │                                 │              │
  │  ApprovedHandler                          │              │
  │    _execute_invoice_approval() ◄──────────┘              │
  │      post_invoice(invoice_id)                            │
  │      log_transaction()                                   │
  │    _execute_social() ──► social_mcp_server               │
  │    _execute_plan()   ──► odoo / browser MCP              │
  │         │                                                 │
  │       Done/                                              │
  │                                                          │
  │  Logs/  Accounting/  Briefings/  Quarantine/             │
  └──────────────────────────────────────────────────────────┘
```

---

## Work-Zone Split — Cloud vs Local

Every task is stamped with a **domain** (`personal` / `business` / `cross`)
and a **zone** (`cloud` / `local`).

### Cloud Zone — what runs on the VM

| Responsibility | Output |
|---------------|--------|
| Email triage and classification | `Needs_Action/` files |
| Draft creation (email replies, social posts) | `Pending_Approval/CLOUD_DRAFT_<id>.md` |
| Plan generation | `Plans/PLAN_<id>.md` |
| Invoice draft creation (ODOO_MODE=cloud) | Draft in Odoo + `Updates/LOCAL_HANDOFF_` |
| Inbox monitoring (24/7) | Continuous |
| Health monitoring (PM2) | Alerts via `.env.smtp` |

**Cloud security contract:** The cloud VM holds **no** social tokens, no
banking credentials, no WhatsApp session, and no Odoo posting keys.
`CLOUD_DRY_RUN = True` enforced at startup. `post_invoice()` blocked by
`ODOO_MODE=cloud`.

### Local Zone — what runs on your machine

| Responsibility | Trigger |
|---------------|---------|
| Invoice posting (`post_invoice`) | Approved `invoice_approval` handoff |
| Social media publishing | Approved `local_handoff` |
| WhatsApp sessions | Approved handoff |
| Payment execution | Approved handoff |
| HITL approval gate | Human moves file to `Approved/` |
| CEO Briefing generation | `--run-audit` flag |

### Zone Routing Table

| Action type | Zone | Machine |
|------------|------|---------|
| Email draft creation | cloud | Cloud VM |
| Social post draft | cloud | Cloud VM |
| Invoice creation (draft) | cloud | Cloud VM |
| Invoice posting (final) | local | Local machine |
| Social media publish | local | Local machine |
| LinkedIn post | local | Local machine |
| Payment / bank transfer | local | Local machine |
| CEO Briefing narrative | cloud | Cloud VM |
| Cross-domain HITL | local | Local machine |

---

## Cloud VM Setup (Step 5)

The `deploy/` directory contains everything to bootstrap a fresh Ubuntu 22.04/24.04 VM:

```bash
# On your VM (as root or sudo):
chmod +x deploy/cloud_setup.sh
sudo ./deploy/cloud_setup.sh \
    --domain yourdomain.com \
    --email admin@yourdomain.com
```

The script performs 9 steps unattended:

| Step | What it does |
|------|-------------|
| 1 | `apt-get update && upgrade` |
| 2 | Install deps: Python 3, Nginx, Certbot, PostgreSQL, Node.js, PM2 |
| 3 | Create `odoo` PostgreSQL role and `odoo_ai` database |
| 4 | Install Odoo 17 from nightly APT repo; write `/etc/odoo/odoo.conf` |
| 5 | Configure Nginx reverse proxy; obtain Let's Encrypt certificate |
| 6 | Install `backup_odoo.sh`; add daily 02:00 UTC cron (`pg_dump` + rotation) |
| 7 | Bootstrap the AI vault (Python venv + `requirements.txt`) |
| 8 | Write cloud `.env.odoo` template (`ODOO_MODE=cloud`) |
| 9 | Install `security_guard.py` pre-commit hook |

**After `cloud_setup.sh` completes:**

1. Edit `/etc/odoo/odoo.conf` — change `admin_passwd` to a strong password
2. Edit `/opt/ai-vault/.env.odoo` — set `ODOO_PASSWORD`
3. Browse to `https://yourdomain.com` and complete Odoo first-time setup
4. Start the vault: `pm2 start ecosystem.config.js && pm2 save`

### PostgreSQL Backup

`deploy/backup_odoo.sh` runs daily at 02:00 UTC:

```
pg_dump odoo_ai | gzip → /var/backups/odoo/odoo_ai_20260219T020000Z.sql.gz
  → gzip -t integrity check
  → delete backups older than 30 days
```

To restore:

```bash
gunzip -c /var/backups/odoo/odoo_ai_<timestamp>.sql.gz | psql -U odoo odoo_ai
```

### Nginx Configuration

`deploy/nginx_odoo.conf` provides:

- HTTP → HTTPS redirect (301)
- TLS via Let's Encrypt (`certbot --nginx`)
- HSTS, `X-Frame-Options`, `X-Content-Type-Options`, Referrer-Policy headers
- WebSocket proxy for Odoo longpolling (`/websocket`)
- Gzip compression for API and static responses
- Static file caching (`expires 864000`)
- `/web/database/` restricted to private IP ranges (127.0.0.1, 10.x, 172.16.x, 192.168.x)

---

## Vault Sync & Delegation

The cloud and local vaults stay in sync via Git (or Syncthing):

### Git sync (recommended)

```bash
# Cloud VM pushes Updates/ at 01:00 UTC (add to crontab)
cd /opt/ai-vault
git add Updates/ Signals/ Done/ Logs/
git commit -m "chore: daily vault sync $(date -u +%Y-%m-%dT%H:%M:%SZ)"
git push origin main

# Local machine pulls on wake
git pull origin main
```

See `SYNC_SETUP.md` for single-writer rules per directory.

### Claim-by-move (duplicate prevention)

`claim_by_move.py` uses `os.rename()` atomicity (single-filesystem) to
ensure each task is processed by exactly one agent:

```python
from claim_by_move import claim, release, AGENT_CLOUD

claimed = claim(filepath, AGENT_CLOUD)   # atomic rename to In_Progress/cloud/
if claimed is None:
    return   # already claimed by another agent

try:
    process(claimed)
except Exception as exc:
    release(claimed, AGENT_CLOUD, reason=str(exc))  # rename back to Needs_Action/
```

### Signal protocol

When the cloud creates a LOCAL_HANDOFF, it also writes
`Signals/HANDOFF_<id>.json`. The local `SignalsHandler` watches `Signals/`
and prints an immediate console alert without waiting for the next
directory poll.

---

## Security Model

### Secret isolation

| Rule | Enforcement |
|------|-------------|
| No live API tokens on cloud VM | `CLOUD_DRY_RUN = True` in `config.py` |
| `post_invoice` blocked on cloud | `ODOO_MODE=cloud` in `.env.odoo` |
| social / browser MCPs forbidden | `_assert_cloud_dry_run()` at startup |
| No secrets in Markdown | `security_guard.py` pre-commit hook |
| Credentials excluded from git | `.gitignore` (`.env.*`, `*.session`, etc.) |
| Files with secrets quarantined | Auto-moved to `Quarantine/SECURITY_<ts>_<name>` |

### Cloud dry-run enforcement

`orchestrator_cloud.py` calls `_assert_cloud_dry_run()` at module load:

```python
# Raises RuntimeError if CLOUD_DRY_RUN is False
# Raises RuntimeError if social_mcp_server or mcp_browser_server in sys.modules
# Allows odoo_mcp_server when ODOO_MODE=cloud (draft-only)
```

### Security guard — pre-commit scan

`security_guard.py` scans `.md`, `.json`, `.yaml`, `.txt` files for 17
secret patterns before every `git commit`:

| Category | Examples |
|---------|---------|
| Cryptographic keys | `-----BEGIN PRIVATE KEY-----` | <!-- nosec -->
| AWS keys | `AKIA*` access key IDs |
| Generic assignments | `api_key=`, `password=`, `token=`, `secret_key=` |
| OAuth tokens | GitHub `ghp_*`, Slack `xoxb-*` |
| Database URLs | `postgres://user:pass@host` | <!-- nosec -->
| Session artifacts | WhatsApp `.session`, `wa_creds.json` | <!-- nosec -->
| Odoo / SMTP credentials | `ODOO_PASSWORD=`, `SMTP_PASSWORD=` |

Findings quarantine the file automatically. Add `# nosec` to suppress a
known false positive per line.

```bash
# Manual scan of a directory
python security_guard.py --scan Skills/

# Pre-sync scan (run before git push)
python security_guard.py --pre-sync

# Install / reinstall the pre-commit hook
python security_guard.py --install-hook
```

---

## Offline Recovery

`offline_recovery.py` runs at every local orchestrator boot:

```
local boot
    │
    ▼
recover_on_startup()
    │
    ├── Scan Updates/        → handoffs + invoice approvals
    ├── Scan Pending_Approval/ → cloud drafts + invoice approvals
    │
    ├── Print grouped console banner
    ├── Append "Pending Actions on Boot" to Dashboard.md
    └── log_action("offline_recovery", "hitl_pending", ...)
```

**Console output example:**

```
==============================================================
  OFFLINE RECOVERY — 2 pending item(s) detected
  Scanned at: 2026-02-19T09:15:00+00:00
==============================================================

  Invoice Approvals (1) — verify Odoo draft, then move to Approved/:
    [a1b2c3d4] LOCAL_HANDOFF_a1b2c3d4.md
           Subject : Draft invoice #42 created on cloud VM...
           Amount  : $1200.00

  Cloud Handoffs (1) — move to Approved/ to execute:
    [e5f6g7h8] LOCAL_HANDOFF_e5f6g7h8.md
           Subject : LinkedIn post: Q1 milestone announcement
==============================================================
```

Standalone:

```bash
python offline_recovery.py          # scan + print
python offline_recovery.py --quiet  # scan + Dashboard only (no console)
```

Exit code `0` = nothing pending. `1` = items need attention.

---

## Module Reference

### Core orchestration

| File | Purpose |
|------|---------|
| `orchestrator.py` | Base local orchestrator — InboxHandler, NeedsActionHandler, ApprovedHandler |
| `orchestrator_cloud.py` | Cloud orchestrator — draft-only, claim-by-move, CloudApprovedHandler |
| `orchestrator_local.py` | Platinum local orchestrator — adds UpdatesHandler, SignalsHandler, offline recovery |
| `offline_recovery.py` | Startup scanner — surfaces Updates/ + Pending_Approval/ items at boot |
| `claim_by_move.py` | Atomic task claiming via `os.rename()`, release, conflict resolution |
| `zone_router.py` | Stamps `zone: cloud` or `zone: local` on every plan |
| `domain_router.py` | Stamps `domain: personal/business/cross` via Claude API |

### AI + planning

| File | Purpose |
|------|---------|
| `planner.py` | Calls Claude API to generate structured YAML plans |
| `ralph_loop.py` | Persistent agentic loop — iterates until `TASK_COMPLETE` or max iterations |
| `audit_logic.py` | CEO Briefing engine — gather Odoo data, generate narrative, write Markdown |

### MCP servers

| File | Zone | Purpose |
|------|------|---------|
| `odoo_mcp_server.py` | cloud (draft) + local (post) | Odoo invoice and balance tools; `post_invoice` blocked in `ODOO_MODE=cloud` |
| `social_mcp_server.py` | local only | Facebook, Instagram, X (Twitter) |
| `mcp_browser_server.py` | local only | LinkedIn poster via Playwright/Node.js |

### Infrastructure

| File | Purpose |
|------|---------|
| `logger.py` | Thread-safe JSON audit log writer, 90-day purge, query CLI |
| `retry_handler.py` | Exponential-backoff retry; AllRetriesExhausted → queue or quarantine |
| `gmail_watcher.py` | Polls Gmail API, converts emails to Inbox task files |
| `security_guard.py` | 17-pattern secret scanner; pre-commit hook; quarantine on detection |
| `config.py` | All path constants, tunables, `CLOUD_DRY_RUN` flag |
| `scheduled_daily.py` | Windows Task Scheduler entry point (08:00 daily) |

### Demo + deployment

| File | Purpose |
|------|---------|
| `demo_platinum.py` | 10-phase end-to-end demo — offline resilience (dry-run or live) |
| `deploy/cloud_setup.sh` | Full Ubuntu VM bootstrap (9 steps) |
| `deploy/nginx_odoo.conf` | Nginx HTTPS reverse proxy for Odoo 17 |
| `deploy/backup_odoo.sh` | Daily pg_dump + rotation + gzip integrity check |
| `deploy/crontab.example` | Reference crontab (backup 02:00, certbot 03:00) |

---

## Directory Structure

```
AI_Employee_Vault/
│
├── orchestrator.py           Base local event loop (Gold + Platinum local)
├── orchestrator_cloud.py     Cloud orchestrator (draft-only)
├── orchestrator_local.py     Platinum local orchestrator
├── offline_recovery.py       Startup recovery scanner
├── claim_by_move.py          Atomic task claiming
├── zone_router.py            Cloud/local zone classification
├── domain_router.py          Personal/business/cross classification
├── planner.py                Claude-powered plan generation
├── mcp_dispatcher.py         Plan → MCP tool call router
├── odoo_mcp_server.py        Odoo MCP server (ODOO_MODE aware)
├── social_mcp_server.py      Social media MCP server
├── mcp_browser_server.py     LinkedIn/browser MCP server
├── audit_logic.py            CEO Briefing generator
├── ralph_loop.py             Persistent agentic loop
├── retry_handler.py          Exponential-backoff retry
├── logger.py                 JSON audit logger
├── gmail_watcher.py          Gmail poller
├── security_guard.py         Secret scanner + pre-commit hook
├── config.py                 All settings and path constants
├── scheduled_daily.py        Windows Task Scheduler entry
├── demo_platinum.py          10-phase Platinum offline demo
├── requirements.txt
├── README.md                 This file
├── Company_Handbook.md       HITL thresholds, domain/zone rules, security
├── Business_Goals.md         CEO Briefing targets
├── Dashboard.md              Alert surface (auto-updated)
├── SYNC_SETUP.md             Git / Syncthing sync guide
├── .env.odoo                 Odoo credentials (NEVER commit)
├── .env.social               Social media tokens (NEVER commit)
│
├── Inbox/                    Drop .md task files here
├── Needs_Action/             Router staging area
├── In_Progress/
│   ├── cloud/                Files claimed by cloud agent (atomic lock)
│   └── local/                Files claimed by local agent
├── Plans/                    AI-generated plans (PLAN_<id>.md)
├── Pending_Approval/         Awaiting human sign-off
│   ├── CLOUD_DRAFT_*.md      Cloud-generated drafts for review
│   └── INVOICE_APPROVAL_*    Gold-tier invoice HITL files
├── Approved/                 Human-approved → execute
├── Done/                     Completed tasks
├── Updates/                  Cloud-to-local sync staging
│   └── LOCAL_HANDOFF_*.md    Plans requiring local execution
├── Signals/                  Lightweight JSON inter-agent notifications
│   └── HANDOFF_*.json        Handoff-ready alerts
├── Queued/                   API-down deferrals (auto-retried at startup)
├── Quarantine/               Logic failures + security detections
│
├── Logs/                     YYYY-MM-DD.json audit logs (90-day retention)
├── Briefings/                Weekly CEO briefing Markdown files
├── Accounting/               Current_Month.md transaction log
├── Social/                   Social_Summary.md weekly post log
├── Skills/                   Agent skill specifications (*.md)
├── state/                    Gmail token, browser profile, processed IDs
│   └── credentials/
│       ├── client_secret.json  (Gmail OAuth — never commit)
│       └── token.json          (auto-generated — never commit)
│
└── deploy/                   Cloud VM setup scripts
    ├── cloud_setup.sh
    ├── nginx_odoo.conf
    ├── backup_odoo.sh
    └── crontab.example
```

---

## Prerequisites

### Local machine

| Requirement | Version | Notes |
|-------------|---------|-------|
| Python | 3.10+ | 3.14 recommended |
| Node.js | 18+ | For browser-mcp LinkedIn helper |
| Claude Code CLI | latest | `npm install -g @anthropic/claude-code` |
| Playwright | 1.40+ | `playwright install chromium` |
| filelock, watchdog | latest | `pip install -r requirements.txt` |

### Cloud VM

| Requirement | Notes |
|-------------|-------|
| Ubuntu 22.04 or 24.04 | VPS or cloud instance (2 vCPU, 4 GB RAM minimum) |
| Public IP + domain name | For Nginx + Let's Encrypt HTTPS |
| Outbound SMTP (optional) | For health alert emails |

---

## Setup — Local Machine

### 1. Clone and install

```bash
cd AI_Employee_Vault
python -m venv .venv
.venv/Scripts/activate          # Windows
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure credentials

Create `.env.odoo`:

```ini
# Local mode — full access
ODOO_URL=https://your-odoo-domain.com
ODOO_DB=odoo_ai
ODOO_USER=admin
ODOO_PASSWORD=your_password_here
ODOO_MODE=local
ODOO_HITL_THRESHOLD=500
```

Create `.env.social`:

```ini
FB_PAGE_ACCESS_TOKEN=...
FB_PAGE_ID=...
IG_ACCESS_TOKEN=...
IG_USER_ID=...
X_API_KEY=...
X_API_SECRET=...
X_ACCESS_TOKEN=...
X_ACCESS_SECRET=...
```

### 3. Gmail OAuth

1. Create a Google Cloud project and enable the Gmail API
2. Download OAuth credentials → `state/credentials/client_secret.json`
3. On first run a browser window opens for consent; token saved automatically

### 4. Configure MCP servers in Claude Code

Add to `.claude/settings.json`:

```json
{
  "mcpServers": {
    "odoo-mcp": {
      "command": "python",
      "args": ["AI_Employee_Vault/odoo_mcp_server.py"]
    },
    "social-mcp": {
      "command": "python",
      "args": ["AI_Employee_Vault/social_mcp_server.py"]
    },
    "browser-mcp": {
      "command": "python",
      "args": ["AI_Employee_Vault/mcp_browser_server.py"]
    }
  }
}
```

### 5. Configure Windows Task Scheduler (optional)

```bat
REM Daily 08:00 run
schtasks /Create /TN "AIEmployee_Daily" /TR "python AI_Employee_Vault\scheduled_daily.py" /SC DAILY /ST 08:00

REM Monday CEO Briefing at 07:00
schtasks /Create /TN "AIEmployee_WeeklyAudit" /TR "python AI_Employee_Vault\orchestrator_local.py --run-audit" /SC WEEKLY /D MON /ST 07:00
```

---

## Setup — Cloud VM

```bash
# 1. Transfer the vault (or clone from git)
scp -r AI_Employee_Vault user@your-vm:/opt/ai-vault

# 2. Run the setup script
ssh user@your-vm
cd /opt/ai-vault
chmod +x deploy/cloud_setup.sh
sudo ./deploy/cloud_setup.sh --domain yourdomain.com --email admin@yourdomain.com

# 3. Edit secrets (script creates templates)
nano /etc/odoo/odoo.conf          # set admin_passwd
nano /opt/ai-vault/.env.odoo      # set ODOO_PASSWORD

# 4. Start with PM2
pm2 start ecosystem.config.js
pm2 save
pm2 startup    # auto-start on VM reboot

# 5. Verify
pm2 status
curl https://yourdomain.com       # should load Odoo login
```

---

## Configuration

All settings are in `config.py`. Key tunables:

| Constant | Default | Description |
|----------|---------|-------------|
| `CLOUD_DRY_RUN` | `True` | Must be `True` on cloud VM; enforced at startup |
| `ORCHESTRATOR_SCAN_INTERVAL_SECONDS` | `2` | File watcher poll frequency |
| `GMAIL_POLL_INTERVAL_SECONDS` | `60` | Gmail check frequency |
| `MAX_MCP_RETRIES` | `3` | Retry attempts before queue/quarantine |
| `LOG_RETENTION_DAYS` | `90` | Auto-purge logs older than this |
| `DISK_ALERT_THRESHOLD_PCT` | `80` | VM disk usage alert threshold |
| `HEALTH_CHECK_INTERVAL_MINUTES` | `5` | PM2 health check frequency |
| `LINKEDIN_MAX_POST_LENGTH` | `3000` | Character cap for LinkedIn posts |

Cloud `.env.odoo` tunables:

| Variable | Cloud value | Local value |
|----------|------------|-------------|
| `ODOO_MODE` | `cloud` | `local` |
| `ODOO_HITL_THRESHOLD` | `500` | `500` |

---

## Running the System

### Cloud VM

```bash
# Start cloud orchestrator (PM2 recommended)
pm2 start ecosystem.config.js
pm2 logs orchestrator_cloud

# Or manually (foreground)
python orchestrator_cloud.py
python orchestrator_cloud.py --no-gmail   # skip Gmail if not configured
```

### Local machine

```bash
# Start local orchestrator (watches Updates/ + Approved/ + Inbox/)
python orchestrator_local.py

# Run CEO Briefing
python orchestrator_local.py --run-audit
python orchestrator_local.py --run-audit --dry-run --days 14

# Offline recovery only (useful for scripting)
python offline_recovery.py

# Security scan
python security_guard.py --scan .
python security_guard.py --pre-sync

# Audit log queries
python logger.py --days 1 --status failed
python logger.py --days 7 --actor orchestrator_cloud
python logger.py --days 1 --count
```

---

## Platinum Demo Walkthrough

The `demo_platinum.py` script runs the complete offline resilience scenario
end-to-end in about 3 seconds:

```bash
# Dry-run demo (default) — no real Odoo or social API calls
python demo_platinum.py

# Invoice flow (default)
python demo_platinum.py --task invoice

# Social post flow
python demo_platinum.py --task social

# Keep demo files for inspection
python demo_platinum.py --no-cleanup

# Live mode — requires configured .env.odoo with real Odoo instance
python demo_platinum.py --live
```

### What the 10 phases demonstrate

| Phase | Zone | Event |
|-------|------|-------|
| 1 | CLOUD | Email task dropped into `Inbox/` |
| 2 | CLOUD | Route → `domain=business zone=local`, plan generated |
| 3 | CLOUD | Draft Odoo invoice created (`ODOO_MODE=cloud`, mock id) |
| 4 | CLOUD | `LOCAL_HANDOFF_<id>.md` + `HANDOFF_<id>.json` written |
| 5 | LOCAL OFFLINE | Local machine simulated offline |
| 6 | SYNC | Vault sync delivers `Updates/` handoff |
| 7 | LOCAL BOOT | `offline_recovery` surfaces invoice approval to human |
| 8 | HUMAN | Auto-approve: handoff moved to `Approved/` |
| 9 | LOCAL EXEC | `post_invoice()` [dry-run] + archived to `Done/` |
| 10 | RESULTS | Audit log tail (all 7 action entries visible) |

**Expected output (Phase 7 recovery banner):**

```
==============================================================
  OFFLINE RECOVERY — 1 pending item(s) detected
  Scanned at: 2026-02-19T09:01:00+00:00

  Invoice Approvals (1) — verify Odoo draft, then move to Approved/:
    [a1b2c3d4] LOCAL_HANDOFF_a1b2c3d4.md
           Subject : Draft invoice #9999 created on cloud VM...
           Amount  : $1200.00
==============================================================
```

---

## Gold Demo Walkthroughs

### Demo 1: Small invoice (auto-approved, ≤ $500)

```bash
cat > Inbox/task_001.md << 'EOF'
---
id: task_001
source: demo
status: new
---
Create an invoice for Demo Corp for $250 consulting services.
EOF
```

Flow: `Inbox/` → `Needs_Action/` → `domain_router` (business) →
`planner` → plan auto-executed (≤$500) → `odoo_mcp_server.create_invoice`
→ `post_invoice` → `Accounting/Current_Month.md` → `Done/`

### Demo 2: Large invoice (HITL gate, > $500)

Same as Demo 1 but with `$1200`. Flow pauses at
`Pending_Approval/INVOICE_APPROVAL_task_001.md`. Move to `Approved/` to continue.

### Demo 3: LinkedIn post

```bash
cat > Inbox/linkedin_001.md << 'EOF'
---
id: linkedin_001
source: demo
status: new
---
Post on LinkedIn: "Excited to announce our Q1 growth milestone! #startup"
EOF
```

Pauses at `Pending_Approval/LINKEDIN_APPROVAL_linkedin_001.md`. Move to `Approved/`.

### Demo 4: Ralph Loop slash command

```
/ralph-loop "Create invoice for Acme Corp $1200 and post announcement on LinkedIn"
```

### Demo 5: Error recovery

```bash
# Set wrong Odoo credentials, drop a task
# Task appears in Queued/ after 3 retries
# Restore credentials, restart orchestrator_local.py
# Queued/ is drained automatically at startup
```

---

## HITL Approval Gates

Human-in-the-Loop approval is required for:

| Action | Threshold | Zone | Approval file |
|--------|-----------|------|--------------|
| Odoo invoice posting | always (Platinum) | local | `LOCAL_HANDOFF_<id>.md` (type: invoice_approval) |
| Odoo invoice posting | amount > $500 (Gold) | local | `INVOICE_APPROVAL_<id>.md` |
| Facebook / Instagram / X post | always | local | `SOCIAL_APPROVAL_<id>.md` |
| LinkedIn post | always | local | `LINKEDIN_APPROVAL_<id>.md` |
| Cloud draft (email reply etc.) | always | cloud | `CLOUD_DRAFT_<id>.md` |
| Cross-domain task routing | always | local | `HITL_CROSS_<id>.md` |

**Approval workflow:**

1. File appears in `Pending_Approval/` or `Updates/`
2. Human reads the plan body
3. Human moves the file to `Approved/`
4. `ApprovedHandler` watchdog fires and executes

---

## Error Recovery

```
MCP call fails
      │
   attempt 1 → wait 2s → attempt 2 → wait 4s → attempt 3
                                                     │
                                           AllRetriesExhausted
                                          /                    \
                            "connection" in error?          other error
                                    │                              │
                                Queued/                      Quarantine/
                          (auto-retry at startup)       (needs human review)
```

Queued tasks are replayed automatically at next startup.
Quarantined tasks stay in `Quarantine/` — fix the root cause, then
manually move back to `Approved/` or `Inbox/`.

---

## Audit Logging

Every action is appended to `Logs/YYYY-MM-DD.json`:

```json
{
  "timestamp":    "2026-02-19T09:03:12+00:00",
  "action_type":  "odoo_post_invoice",
  "status":       "success",
  "actor":        "orchestrator_local",
  "reference_id": "a1b2c3d4",
  "details":      "Invoice #42 posted/confirmed"
}
```

Log retention: files older than 90 days are purged automatically.

Query commands:

```bash
python logger.py --days 1 --status failed
python logger.py --days 7 --actor orchestrator_cloud
python logger.py --days 1 --action-type offline_recovery
python logger.py --days 1 --count
python logger.py --purge
```

---

## Ralph Wiggum Loop

`ralph_loop.py` provides persistent autonomy for multi-step tasks.
It iterates a `step_fn` until one of:

| Condition | Result |
|-----------|--------|
| `<promise>TASK_COMPLETE</promise>` in output | `success=True, reason='token'` |
| File in `Done/` matching task_id | `success=True, reason='done_dir'` |
| File in `Quarantine/` matching task_id | `success=False, reason='quarantined'` |
| `max_iterations` reached (default 10) | `success=False, reason='max_iterations'` |

```python
from ralph_loop import run_loop, COMPLETE_TOKEN

result = run_loop("task-id", my_step_fn, label="My Task", max_iterations=10)
```

---

## CEO Briefing

Generated by `audit_logic.py`, saved to `Briefings/YYYY-MM-DD.md`.

Sections:

1. Executive Summary (AI-generated, 3 sentences)
2. Financial Performance (Odoo invoice table + balances)
3. Operations (task counts, error rate, action breakdown)
4. Social Media (weekly post log)
5. Goals Progress (vs `Business_Goals.md`)
6. Bottlenecks & Risk Flags (AI-identified with data)
7. Proactive Suggestions (3 CEO action items)
8. Next Steps (3 AI Employee automation priorities)

Sections 1, 6, 7, 8 use a Ralph Loop that retries only timed-out sections.

```bash
python orchestrator_local.py --run-audit
python orchestrator_local.py --run-audit --dry-run
python audit_logic.py --days 14
```

---

## Skills Reference

| Skill file | Tier | Purpose |
|------------|------|---------|
| `SKILL_Domain_Router.md` | Gold+ | Personal/business/cross classification + zone stamping |
| `SKILL_CEO_Briefing.md` | Gold+ | Weekly audit pipeline and Ralph Loop integration |
| `SKILL_Ralph_Loop.md` | Gold+ | Loop spec, COMPLETE_TOKEN, LoopResult |
| `SKILL_Error_Recovery.md` | Gold+ | Retry, queue/quarantine routing, recovery steps |
| `SKILL_Audit_Log.md` | Gold+ | Log schema, actor catalogue, CLI query reference |
| `SKILL_Delegation.md` | Platinum | Claim-by-move, cross-zone handoff, signal protocol |
| `SKILL_Security_Guard.md` | Platinum | Pre-commit hook, pattern table, quarantine flow |
| `SKILL_Odoo_Accounting.md` | Platinum | Cloud draft → local post invoice flow (v2.0) |
| `SKILL_Offline_Recovery.md` | Platinum | Boot-time scanner, Dashboard integration, flow diagram |
| `Skills/linkedin_post.md` | Gold+ | Draft and publish LinkedIn content |
| `Skills/process_file_drop.md` | Gold+ | Handle files dropped into Inbox/ |

---

## Lessons Learned

### Architecture

1. **Sync latency requires A2A signalling for urgency.**
   Git-based vault sync introduces minutes to hours of latency — fine for
   invoices but unacceptable for time-sensitive tasks (payment deadline,
   urgent client reply). A real-time agent-to-agent channel (WebSocket,
   MQTT, or Anthropic Agent SDK) is needed for urgency routing. The
   `Signals/HANDOFF_*.json` mechanism is a lightweight substitute that
   works within the sync model.

2. **Zone classification is the hardest single problem.**
   Deciding `zone: cloud` vs `zone: local` per task type required a full
   routing table and skill specification before a single line of code.
   Pre-defining the table in `Company_Handbook.md` and `SKILL_Domain_Router.md`
   saved significant refactoring later.

3. **Claim-by-move only works on a single filesystem.**
   `os.rename()` atomicity is guaranteed within one filesystem. Across two
   machines (cloud VM + laptop), the zone routing itself is the primary
   exclusion mechanism — cloud handles cloud-zone tasks, local handles
   local-zone tasks. Claim-by-move provides a second safety layer for the
   rare case where both machines have the same file via sync.

4. **Cloud dry-run enforcement must be in code, not just policy.**
   A module-load time `RuntimeError` in `_assert_cloud_dry_run()` means
   the cloud orchestrator literally cannot start if misconfigured. Policy
   documents are not enforced; startup guards are.

5. **ODOO_MODE=cloud is a minimal viable isolation pattern.**
   Rather than a separate cloud Odoo instance or a proxy layer, a single
   environment variable checked by `post_invoice()` provides the
   cloud-local split at zero infrastructure cost. The cloud can create
   draft invoices against the production Odoo without any risk of
   accidentally posting them.

6. **Draft-first principle eliminates most irreversibility risks.**
   Every cloud action that could be harmful (publish, post, pay) produces
   a draft that requires human approval before local execution. The cost
   is one more file move per action; the benefit is that the cloud VM
   can have read/write Odoo access without write-to-ledger risk.

### Implementation

7. **`os.rename()` on Windows raises `FileExistsError` if destination exists.**
   The Unix contract for `os.rename()` (atomic replace) does not apply on
   Windows. Added an `OSError` catch in `claim_by_move.claim()` that returns
   `None` so callers treat it as "already claimed" rather than crashing.

8. **Pre-commit hooks run in the git directory, not the project root.**
   `__file__` in the hook script resolves to the `.git/hooks/pre-commit`
   path, not the vault root. The hook must explicitly set `VAULT_DIR` by
   walking up from `__file__` two levels, or the security guard cannot find
   the files to scan.

9. **Security scanner false positives block legitimate commits.**
   Documentation files (Company_Handbook.md) contain example credentials
   in pattern tables. Two mitigations: (a) `_DOC_FILENAMES` set for
   vault-root docs that get relaxed scanning, (b) `<!-- nosec -->` per-line
   suppression. Without both, the pre-commit hook rejects handbook updates.

10. **Windows cp1252 console rejects Unicode symbols.**
    `print("✓ No secrets detected.")` raises `UnicodeEncodeError` on Windows.
    All print statements in security_guard.py and demo_platinum.py use
    ASCII-safe strings (`[OK]`, `[DRY-RUN]`, etc.).

### Operations

11. **PM2 is the right process manager for the cloud orchestrator.**
    `systemd` unit files work but require root and `ExecReload`. PM2 runs
    as the vault user, auto-restarts on crash, provides `pm2 logs` with
    rotation, and integrates with `pm2 monit` for live dashboards.

12. **pg_dump integrity check prevents silent backup corruption.**
    A gzip file can be written but corrupt (disk full mid-write, SIGKILL).
    Running `gzip -t` after every backup catches this immediately rather
    than at restore time. The backup script exits non-zero on failure so
    the cron job sends an alert email.

13. **Let's Encrypt renewal must reload Nginx, not restart it.**
    `certbot renew` replaces the cert files on disk. Nginx only picks up
    new certs on `systemctl reload nginx` (graceful reload, no downtime).
    `systemctl restart nginx` would cause a brief outage. The crontab
    uses `certbot renew --quiet && systemctl reload nginx`.

14. **MCP functions return `{"success": False}` instead of raising.**
    Standard exception handling is not enough — `retry_handler.py` checks
    `result.get("success", True)` and raises internally so the retry loop
    fires correctly.

15. **Task ID must be assigned before the try/except block.**
    If `parse_frontmatter()` raises before `task_id` is set, the except
    block cannot reference it to quarantine the file. Always extract the ID
    from the filename as a fallback before entering the try block.

16. **Watchdog observer threads die silently on unhandled exceptions.**
    All `on_created` handlers must catch exceptions internally and log
    them — never let exceptions propagate out of a watchdog handler or the
    observer thread stops without any indication.

17. **`cross`-domain tasks need HITL, not just routing.**
    A task spanning personal and business concerns has ambiguous intent
    and authorization. The domain router flags these for human review
    rather than making an autonomous decision.

18. **90-day log retention balances compliance and disk space.**
    30 days loses audit trail needed for monthly reconciliation. 1 year
    accumulates gigabytes on a small VPS. 90 days covers one quarter —
    enough for accounting review and most audit requirements.

---

*Platinum-Tier AI Employee — Claude + Python + MCP + Odoo*
*Steps 2–8 implemented: Zone split, Vault sync, Security, Cloud deploy, Demo, Documentation*
