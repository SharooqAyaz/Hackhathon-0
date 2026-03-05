# Vault Sync Setup — Step 3: Synced Delegation

This guide sets up bi-directional sync between the **cloud VM** and the
**local machine** so that `orchestrator_cloud.py` can hand tasks off to
`orchestrator_local.py` via the vault filesystem.

---

## Option A — Git (recommended: versioned, auditable)

### Prerequisites
- Git installed on both machines.
- A **private** GitHub (or GitLab / Gitea) repository.

### One-time setup (run on both machines)

```bash
# 1. Navigate to the vault
cd path/to/AI_Employee_Vault

# 2. Initialise (if not already done)
git init
git branch -M main

# 3. Add your private remote
git remote add origin https://github.com/YOUR_ORG/ai-vault-private.git

# 4. Push the initial vault
git add .
git commit -m "feat: initial vault — Platinum Tier delegation"
git push -u origin main
```

### Sync routine

**Cloud VM** — after writing a LOCAL_HANDOFF or draft:
```bash
git add Updates/ Signals/ Pending_Approval/
git commit -m "chore: cloud handoff $(date -u +%Y%m%dT%H%M%SZ)"
git push
```

**Local machine** — to receive cloud handoffs:
```bash
git pull --rebase
```

> The `orchestrator_local.py` `UpdatesHandler` and `SignalsHandler` fire
> automatically when Git pull writes new files — no manual notification needed.

### Automating the push (cloud PM2 job)

Add to `ecosystem.config.js`:
```js
{
  name: "vault-sync",
  script: "bash",
  args: ["-c", "while true; do git -C /path/to/vault add Updates/ Signals/ Pending_Approval/ && git -C /path/to/vault diff --cached --quiet || git -C /path/to/vault commit -m 'chore: auto-sync' && git -C /path/to/vault push; sleep 60; done"],
  cron_restart: "*/5 * * * *",
  autorestart: false,
}
```

### Single-writer rule
To prevent Git merge conflicts, follow the **single-writer rule**:

| Directory | Who writes | Who reads |
|-----------|-----------|-----------|
| `Dashboard.md` | Local only | Both |
| `Updates/` | Cloud writes | Local reads |
| `Signals/` | Cloud writes | Local reads |
| `Pending_Approval/CLOUD_DRAFT_*.md` | Cloud writes | Human reviews |
| `Approved/` | Human (local) | Local executes |
| `Logs/` | Each machine writes its own date | Both read |
| `In_Progress/cloud/` | Cloud writes | Both read |
| `In_Progress/local/` | Local writes | Both read |

---

## Option B — Syncthing (real-time, no Git required)

### Prerequisites
- Syncthing installed on both machines (<https://syncthing.net>).

### Setup

1. Install Syncthing on cloud VM and local machine.
2. Open Syncthing Web UI on each machine (default: `http://localhost:8384`).
3. Add the other machine as a **remote device** (exchange Device IDs).
4. Share the `AI_Employee_Vault/` folder with the remote device.
5. Set **Folder Type**:
   - Cloud VM → `Send & Receive` (it both produces and reads files).
   - Local machine → `Send & Receive`.

### Conflict policy
Syncthing resolves conflicts by keeping the most recently modified file and
renaming the older one to `<name>.sync-conflict-<date>-<id>.<ext>`.

The claim-by-move protocol handles conflicts at the application level
(see `claim_by_move.resolve_conflict()`), so Syncthing conflicts in
`In_Progress/` are automatically resolved by timestamp.

### Exclude secrets from sync

Create `.stignore` in the vault root:
```
.env.odoo
.env.social
.env.smtp
state/credentials/
state/browser_profile/
.venv/
node_modules/
__pycache__/
*.pyc
Logs/*.json.lock
```

---

## Folder Structure After Step 3

```
AI_Employee_Vault/
├── Needs_Action/          # shared: both agents watch (zone routing separates work)
├── In_Progress/
│   ├── cloud/             # cloud-claimed tasks (audit trail)
│   └── local/             # local-claimed tasks (audit trail)
├── Plans/
│   ├── personal/
│   └── business/
├── Pending_Approval/
│   ├── CLOUD_DRAFT_*.md   # cloud writes; human reviews locally
│   ├── personal/
│   └── business/
├── Updates/               # cloud writes LOCAL_HANDOFF_*.md → syncs to local
├── Signals/               # cloud writes HANDOFF_*.json  → local SignalsHandler fires
├── Approved/              # human drops approved files here on local machine
└── Done/                  # completed tasks archived here
```

---

## Verification Test

1. On cloud VM, drop a task file into `Inbox/`:
   ```bash
   echo "---
   id: synctest01
   source: manual
   status: new
   subject: Draft LinkedIn post about Q1 milestone
   ---
   Write a LinkedIn post announcing Q1 milestone." > AI_Employee_Vault/Inbox/synctest01.md
   ```

2. Cloud orchestrator processes it:
   - Claims → `In_Progress/cloud/synctest01.md`
   - Routes → `zone: local` (contains `LINKEDIN_POST:`)
   - Generates plan → `Plans/PLAN_synctest01.md`
   - Human approves plan → `Approved/PLAN_synctest01.md`
   - Cloud writes `Updates/LOCAL_HANDOFF_synctest01.md`
   - Cloud writes `Signals/HANDOFF_synctest01.json`

3. Sync runs (git push / Syncthing):
   - Both files appear on local machine.

4. Local orchestrator reacts:
   - `UpdatesHandler` logs the handoff.
   - `SignalsHandler` prints console alert.

5. Human moves `Updates/LOCAL_HANDOFF_synctest01.md` → `Approved/`.

6. Local `ApprovedHandler` executes: LinkedIn post published.

7. Check: `Logs/<today>.json` should show entries for
   `claim_by_move`, `local_handoff_created`, `handoff_signal_received`,
   `plan_approved`, `linkedin_post`.

---

## Conflict Test

1. Start both `orchestrator_cloud.py` and `orchestrator_local.py` on the
   **same machine** (simulates a race).

2. Drop a file into `Needs_Action/`.

3. Both `NeedsActionHandler` instances fire simultaneously.

4. Only one `os.rename()` call succeeds; the other logs:
   ```
   [claim] Already claimed elsewhere: <filename>
   ```

5. Verify `In_Progress/` contains the file under exactly **one** agent
   subdirectory.

6. Verify `Signals/CLAIMED_<id>.json` exists with the winning agent name.
