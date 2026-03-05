---
skill_name: cloud_health
version: 1.0
tier: platinum
trigger: health check | cloud monitor | process down | disk alert | api unreachable | /cloud-health
description: >
  Monitors the 24/7 cloud deployment: process liveness via PM2, disk usage,
  and API connectivity (Odoo, Gmail). Alerts by email, attempts auto-restart,
  and writes a sync-ready summary to Updates/health.md.
---

# Skill: Cloud Health Monitor

## Purpose

Ensure the Platinum-tier AI Employee stays running around the clock.
Runs every 5 minutes via cron on the cloud VM and:

- Checks that PM2-managed processes (`orchestrator`, `gmail_watcher`) are **online**
- Verifies disk usage is below the alert threshold (default 80 %)
- Pings the Odoo API and Google OAuth endpoint for connectivity
- Sends an email alert if any check fails
- Attempts a PM2 restart for dead processes
- Writes `Updates/health.md` for local-vault sync pickup

---

## Check Categories

| Check | What It Tests | Failure Severity |
|-------|--------------|-----------------|
| `process:orchestrator` | PM2 status == 'online' | CRITICAL |
| `process:gmail_watcher` | PM2 status == 'online' | CRITICAL |
| `disk` | `shutil.disk_usage(BASE_DIR).used/total < 80%` | CRITICAL (>80%) / WARNING (>72%) |
| `odoo_api` | HTTP GET to `ODOO_URL` — any non-5xx response | CRITICAL |
| `gmail_api` | TCP socket to `oauth2.googleapis.com:443` | CRITICAL |

---

## Outcome Actions

| Overall Status | Action |
|----------------|--------|
| `ok` | Log to `Logs/health_YYYY-MM-DD.json`, update `Updates/health.md` |
| `warning` | As above + log warning message |
| `critical` | As above + attempt PM2 restart of dead process + send email alert |

---

## SMTP Configuration

Create `.env.smtp` in the vault root (never commit this file):

```ini
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=alerts@yourdomain.com
SMTP_PASSWORD=your_app_password
ALERT_EMAIL=ceo@yourdomain.com
```

Use a Gmail App Password (not your main account password).
Enable 2FA and generate an App Password at https://myaccount.google.com/apppasswords

---

## Cron Setup (Cloud VM)

Add to crontab (`crontab -e`):

```cron
# Run health check every 5 minutes
*/5 * * * *  /home/ubuntu/AI_Employee_Vault/.venv/bin/python \
             /home/ubuntu/AI_Employee_Vault/health_monitor.py \
             >> /home/ubuntu/AI_Employee_Vault/Logs/health_cron.log 2>&1
```

The health log captures cron output (stdout + stderr).  The structured JSON
results are written to `Logs/health_YYYY-MM-DD.json` by the script itself.

---

## Log Schema

Each health check run appends one entry to `Logs/health_YYYY-MM-DD.json`:

```json
{
  "timestamp": "2026-02-19T08:05:02.123456+00:00",
  "overall": "critical",
  "checks": [
    {
      "name":         "process:orchestrator",
      "status":       "critical",
      "message":      "PM2 process 'orchestrator' is NOT online",
      "action_taken": "Attempted PM2 restart of 'orchestrator'"
    },
    {
      "name":    "disk",
      "status":  "ok",
      "message": "Disk usage 42.3% (18.2 GB free)",
      "action_taken": ""
    }
  ]
}
```

---

## Updates/health.md (Sync Summary)

After every run, `Updates/health.md` is overwritten with a Markdown table.
This file is picked up by the local-vault sync (Step 2 of the Platinum Tier)
so the CEO can see cloud health on their local machine.

Example:

```markdown
# Health Status — 2026-02-19 08:05 UTC

**Overall: CRIT (CRITICAL)**

| Check | Status | Message | Action |
|-------|--------|---------|--------|
| process:orchestrator | CRIT | PM2 process 'orchestrator' is NOT online | Attempted PM2 restart of 'orchestrator' |
| disk | OK | Disk usage 42.3% (18.2 GB free) | — |
| odoo_api | OK | Odoo responded HTTP 200 | — |
| gmail_api | OK | Reached oauth2.googleapis.com:443 | — |
```

---

## CLI Usage

```bash
# Run all checks (sends email on failure)
python health_monitor.py

# Run all checks without email
python health_monitor.py --no-email

# Run all checks with verbose output (shows passing checks too)
python health_monitor.py --verbose

# Run a single check category
python health_monitor.py --check disk
python health_monitor.py --check process
python health_monitor.py --check odoo
python health_monitor.py --check gmail

# Query today's health log
python logger.py --days 1 | python -c "
import json, sys
data = json.load(sys.stdin)
health = [e for e in data if e.get('action_type','').startswith('health')]
print(json.dumps(health, indent=2))
"

# Inspect structured health log directly
cat Logs/health_$(date +%Y-%m-%d).json | python -m json.tool
```

---

## Integration: Ralph Wiggum Loop

Query health inside a Ralph Loop task to block on recovery:

```python
from ralph_loop import run_loop, COMPLETE_TOKEN
from health_monitor import run_health_checks, STATUS_OK

def wait_for_recovery() -> str:
    report = run_health_checks(send_email=False)
    if report.overall == STATUS_OK:
        return COMPLETE_TOKEN
    return f"Still unhealthy: {[c.name for c in report.failures]}"

result = run_loop(
    "health-recovery",
    wait_for_recovery,
    label="Health Recovery Wait",
    max_iterations=12,    # up to 12 × 30s = 6 minutes
    poll_interval=30.0,
)
```

---

## PM2 Commands Reference

```bash
# Start all processes defined in ecosystem.config.js
pm2 start ecosystem.config.js

# Check status of all processes
pm2 status

# Tail logs for a specific process
pm2 logs orchestrator --lines 50

# Restart a specific process
pm2 restart orchestrator

# Real-time CPU/memory dashboard
pm2 monit

# Save current process list (survives reboot)
pm2 save

# Generate systemd unit for auto-start on reboot
pm2 startup
# (Run the command it prints as sudo)

# Hot-reload after config changes (zero downtime)
pm2 reload ecosystem.config.js --update-env
```

---

## Verification Checklist

1. [ ] `python health_monitor.py --verbose` — all 4 check categories pass
2. [ ] Kill orchestrator in PM2 (`pm2 stop orchestrator`) — health check detects
       CRITICAL and restarts it automatically
3. [ ] Check `Logs/health_YYYY-MM-DD.json` contains the failure + restart entry
4. [ ] Check `Updates/health.md` shows the CRIT status
5. [ ] Set up `.env.smtp` — run `python health_monitor.py` — receive email alert
6. [ ] Add cron entry — confirm `Logs/health_cron.log` grows every 5 minutes
7. [ ] `pm2 start ecosystem.config.js` — verify `pm2 status` shows all processes online
8. [ ] `pm2 startup` + `pm2 save` — reboot VM, verify processes auto-start

---

## Related Files

- `health_monitor.py` — full health check engine
- `ecosystem.config.js` — PM2 process configuration
- `config.py` — `CLOUD_PROCESSES`, `DISK_ALERT_THRESHOLD_PCT`, `ENV_SMTP_FILE`
- `Updates/health.md` — live sync summary (auto-generated)
- `Logs/health_YYYY-MM-DD.json` — structured health history
