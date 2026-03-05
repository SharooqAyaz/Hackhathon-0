---
skill_name: security_guard
version: 1.0
tier: platinum
trigger: pre_sync | pre_commit | inbox_drop | manual
description: >
  Scans vault files for accidental secret leakage before Git commits or
  cloud sync.  Quarantines offending files, writes audit alerts, and
  enforces cloud dry-run mode.
---

# Skill: Security Guard

## Purpose
Prevent credentials, API keys, session tokens, and other secrets from
ever leaving the local machine via Git sync or Syncthing.

Two enforcement layers:

1. **Pre-commit hook** — blocks `git commit` if staged files contain secrets.
2. **Pre-sync scan** — call `security_guard.py --pre-sync` before `git push`
   to scan the entire vault and quarantine any offending files.

---

## Trigger Points

| Event | Action |
|-------|--------|
| `git commit` | Pre-commit hook runs `security_guard.py --pre-commit` |
| Before `git push` / Syncthing flush | Run `security_guard.py --pre-sync` |
| File dropped into `Inbox/` | Orchestrator calls `scan_file()` |
| Manual audit | `python security_guard.py --scan [path]` |
| Cloud VM startup | `orchestrator_cloud.py` asserts `CLOUD_DRY_RUN is True` |

---

## Secret Detection Patterns

Patterns scan `.md`, `.txt`, `.json`, `.yaml`, `.yml` files only.
Python source (`.py`) is not scanned (would produce false positives on
pattern definitions themselves).

| Label | Severity | Detected Pattern |
|-------|----------|-----------------|
| `private_key_block` | critical | `-----BEGIN … PRIVATE KEY-----` |
| `aws_access_key_id` | critical | `AKIA[0-9A-Z]{16}` |
| `aws_secret_access_key` | critical | `aws_secret_access_key = …` |
| `gcp_service_account` | critical | `"type": "service_account"` JSON block |
| `github_token` | critical | `ghp_`, `ghs_`, `github_pat_` prefixes |
| `slack_token` | critical | `xoxb-`, `xoxp-` prefixes |
| `database_url_with_creds` | critical | `postgres://user:pass@host` |
| `banking_creds` | critical | `banking_creds.json`, `bank_password=` |
| `api_key_assignment` | high | `api_key = <value>`, `apikey: <value>` |
| `password_assignment` | high | `password = <value>` |
| `token_assignment` | high | `access_token = <value>`, `client_secret = <value>` |
| `social_app_secret` | high | `consumer_secret = <value>`, `app_secret = <value>` |
| `whatsapp_session` | high | `whatsapp_session`, `wa_creds.json` |
| `odoo_password` | high | `odoo_password = <value>` |
| `smtp_password` | high | `smtp_password = <value>` |
| `certificate_with_key` | medium | `-----BEGIN CERTIFICATE-----` |

**Placeholder suppression:** Values matching `your_`, `change_me`, `<…>`,
`example`, `${}` are skipped to avoid false positives in documentation.

**Line suppression:** Add `# nosec` or `<!-- nosec -->` to suppress a
specific line after manual review confirms it is not a real secret.

---

## Quarantine Flow

```
Inbox/ or Needs_Action/ or staged file
        │
        ▼
  security_guard.scan_file(filepath)
        │
        ├── No findings → continue normal processing
        │
        └── Findings detected
                │
                ▼
          quarantine_file(filepath, findings)
                │
                ├── moves to: Quarantine/SECURITY_<ts>_<filename>
                ├── writes:   Quarantine/SECURITY_<ts>_<filename>.alert.md
                ├── logs:     Logs/<today>.json  action_type=security_quarantine
                └── returns:  quarantine path
```

The `.alert.md` file contains:
- Original path
- Line number, severity, pattern name, and matched text for each finding
- Instructions: rotate credential → clean file → re-scan → restore

---

## Cloud Dry-Run Enforcement

`orchestrator_cloud.py` calls `_assert_cloud_dry_run()` at startup:

```python
# Raises RuntimeError if:
# 1. CLOUD_DRY_RUN is False in config.py
# 2. Any live MCP module is already imported in the process
_assert_cloud_dry_run()
```

Cloud MCPs permitted on the VM:
- `.env.smtp` only (SMTP for alert emails)

Cloud MCPs **never** present on the VM:
- `.env.odoo`, `.env.social` (all payment/publish tokens)
- `whatsapp_session/`, `banking_creds.json`

---

## Pre-Commit Hook

The hook is installed by running:

```bash
python security_guard.py --install-hook
```

This writes `.git/hooks/pre-commit` to run `security_guard.py --pre-commit`
before every `git commit`.

Behaviour:
- Only scans files staged in `git add` (not the entire working tree).
- Exits 0 if no secrets detected → commit proceeds.
- Exits 1 if secrets found → commit blocked, findings printed to console.

Example blocked commit output:
```
[security_guard] Pre-Commit Check (staged files)
============================================================
  Scanned : 3 file(s)
  Clean   : 2
  Issues  : 1 file(s) with 1 finding(s)
============================================================

  FILE: Needs_Action/client_update.md
    [HIGH    ] line   12 | password_assignment | Password assignment
             -> ODOO_PASSWORD=MyRealPassword123!

COMMIT BLOCKED: security_guard found potential secrets.
Review the output above and fix before committing.
To suppress a false positive, add  # nosec  to the line.
```

---

## Pre-Sync Scan (Manual / Cron)

Run before pushing to the remote:

```bash
# Dry-run: report only, no quarantine
python security_guard.py --scan

# Live: quarantine offending files before push
python security_guard.py --pre-sync

# Then push (only if pre-sync exits 0)
git push
```

Cron job on cloud VM (runs 10 min before scheduled push):
```cron
50 * * * * cd /path/to/vault && .venv/bin/python security_guard.py --pre-sync
```

---

## Verification Test

1. Add a fake secret to a markdown file:
   ```bash
   echo "ODOO_PASSWORD=FakeTestSecret99" >> Needs_Action/test_secret.md
   ```

2. Run the scan:
   ```bash
   python security_guard.py --scan Needs_Action/test_secret.md
   ```
   Expected output: `[HIGH] line 1 | password_assignment | Password assignment`

3. Run pre-sync (quarantines the file):
   ```bash
   python security_guard.py --pre-sync
   ```
   Expected: file moved to `Quarantine/SECURITY_<ts>_test_secret.md`

4. Confirm `Quarantine/SECURITY_<ts>_test_secret.md.alert.md` exists.

5. Confirm `Logs/<today>.json` has a `security_quarantine` entry.

6. Attempt a commit with the secret staged:
   ```bash
   git add Needs_Action/test_secret.md
   git commit -m "test"
   ```
   Expected: commit blocked with `COMMIT BLOCKED` message.

---

## Error Handling

| Scenario | Response |
|----------|---------|
| File too large (>512 KB) | Skipped with debug log |
| File unreadable | Skipped with error log |
| Git not available (`--pre-commit`) | Warning logged; scan skipped (does not block) |
| Quarantine move fails | Error logged; original file left in place; alert still written |
| Pattern false positive | Add `# nosec` to the line; re-run scan |

---

## Module Reference

| Module | Function | Purpose |
|--------|----------|---------|
| `security_guard.py` | `scan_file(fp)` | Single-file pattern scan |
| `security_guard.py` | `scan_directory(dir)` | Recursive vault scan |
| `security_guard.py` | `quarantine_file(fp, findings)` | Move + alert + log |
| `security_guard.py` | `pre_sync_scan(vault_dir)` | Full pre-push gate |
| `security_guard.py` | `check_staged_files()` | Git pre-commit hook backend |
| `security_guard.py` | `install_pre_commit_hook()` | One-time hook installer |
| `orchestrator_cloud.py` | `_assert_cloud_dry_run()` | Cloud dry-run startup guard |

---

## Company Handbook Cross-Reference
See **Security Rules** section in `Company_Handbook.md`.
See **Zone Security Policy** and **Cloud Zone** in the Work-Zone Specialization section.
