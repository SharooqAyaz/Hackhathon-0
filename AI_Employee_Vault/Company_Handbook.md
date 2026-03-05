# Company Handbook

## Communication Rules
- Be polite and concise.
- Flag anything financial.
- Never delete files outside the vault.

## Autonomy Rules
- Only move files.
- No irreversible actions.
- Always log activity.

---

## Domain Definitions

### Personal Domain
Tasks relating to personal life:
- Personal email correspondence
- Personal bank accounts, personal payments under $100
- Family scheduling, personal appointments
- Non-business social media

### Business Domain
Tasks relating to company operations:
- Client invoices and payments
- Odoo accounting entries
- Professional social media (LinkedIn, Twitter/X, Instagram)
- Team communications, vendor emails
- Any payment or transaction over $50 must go through business domain

### Cross-Domain Rules
A task is **cross-domain** when it bridges personal and business concerns. Examples:
- Paying a business invoice from a personal bank account
- A personal email that references a client or project
- A personal expense that may be business-deductible

**Cross-domain handling:**
1. Auto-route to `Business/Needs_Action/` as default.
2. Create a HITL review request in `Pending_Approval/` for human confirmation.
3. Log the classification decision.

**Financial escalation rule:** Any personal payment over $100 that may relate to business must be flagged for business audit before execution.

---

## Work-Zone Specialization (Platinum Tier)

Every task is assigned a **zone** (`cloud` or `local`) in addition to its domain.
The zone determines *which machine* executes the final action.

### Cloud Zone

The cloud VM is always on and handles safe, non-secret operations:

| Responsibility | Examples |
|---------------|---------|
| Email triage & classification | Sorting inbox, labelling emails |
| Draft creation | Draft email replies, draft social posts |
| Plan generation | AI planner creates YAML action plans |
| Domain routing | Classify personal / business / cross |
| Inbox monitoring | Watch for new file drops 24/7 |
| Health monitoring | PM2 process checks, disk, API pings |

**Cloud outputs:**
- `zone: cloud` plans → `Pending_Approval/CLOUD_DRAFT_<id>.md` for human review
- `zone: local` plans → `Updates/LOCAL_HANDOFF_<id>.md` for vault sync pickup

**Cloud security rule:** The cloud VM has **no access to**:
- Banking credentials or payment APIs
- WhatsApp sessions
- Production Odoo posting keys
- Social media publishing tokens (only draft tokens if needed)
- Any `.env.odoo` or `.env.social` production secrets

### Local Zone

The local machine holds all secrets and executes final, irreversible actions:

| Responsibility | Examples |
|---------------|---------|
| Invoice approval & posting | Post Odoo invoices above HITL threshold |
| Social media publishing | Final post to Facebook, Instagram, X, LinkedIn |
| WhatsApp sessions | Message sending via browser |
| Payment execution | Bank transfers, payment authorisation |
| HITL approval gate | Human reviews and moves files to `Approved/` |
| CEO Briefing generation | Pulls live Odoo data (requires credentials) |

**Local inputs:**
- `Approved/` files from direct human approval
- `Updates/LOCAL_HANDOFF_<id>.md` files synced from cloud vault

### Zone Routing Table

| Action type | Zone | Execution machine |
|------------|------|-------------------|
| Email draft creation | cloud | Cloud VM |
| Social post draft | cloud | Cloud VM |
| Inbox triage / classify | cloud | Cloud VM |
| CEO Briefing narrative | cloud | Cloud VM |
| Invoice creation (draft) | cloud | Cloud VM |
| Invoice posting (final) | local | Local machine |
| Social media publish | local | Local machine |
| LinkedIn post | local | Local machine |
| Payment / bank transfer | local | Local machine |
| WhatsApp send | local | Local machine |
| Cross-domain HITL review | local | Local machine |

### Zone Security Policy

1. **No secrets on cloud**: All API tokens for live execution are stored only on the local machine.
2. **Draft-first principle**: Cloud always creates a draft. Humans approve before local executes.
3. **Audit trail**: Every handoff from cloud to local is logged in both `Logs/` and `Updates/`.
4. **Sync channel**: `Updates/` is the only approved channel for cloud-to-local communication.
5. **Credential isolation**: Cloud `.env.smtp` (alert email only) is the only credential permitted on the VM.

---

## Security Rules (Step 4)

### Secret Isolation Rules

| Rule | Requirement |
|------|-------------|
| No secrets in Markdown | Task files, plans, and drafts must never contain credentials |
| No secrets on cloud VM | Cloud may only hold `.env.smtp` (alert-only SMTP) |
| Cloud in dry-run mode | `CLOUD_DRY_RUN = True` in `config.py`; enforced at startup |
| Pre-sync scan | Run `security_guard.py --pre-sync` before every `git push` |
| Pre-commit hook | `.git/hooks/pre-commit` blocks commits containing secrets |
| Quarantine on detection | Files with secrets → `Quarantine/SECURITY_<ts>_<name>` + alert |

### Files That Must Never Be Committed

```
*.env          .env.*         banking_creds.json
*.session      token.json     client_secret*.json
whatsapp_session/             wa_session/
state/credentials/            state/browser_profile/
```

These are all listed in `.gitignore`.  The git pre-commit hook runs
`security_guard.py` as a backstop if `.gitignore` is accidentally bypassed.

### Cloud Dry-Run Enforcement

`orchestrator_cloud.py` verifies at startup that `CLOUD_DRY_RUN is True`
and that no live MCP module (`odoo_mcp_server`, `social_mcp_server`,
`mcp_browser_server`) has been imported.  Any violation raises `RuntimeError`.

Cloud MCPs that do accept a dry-run flag must be invoked with `--dry-run`.

### Secret Detection Patterns (SKILL_Security_Guard.md)

`security_guard.py` scans `.md`, `.json`, `.txt`, `.yaml` files for:

| Category | Examples |
|----------|---------|
| Cryptographic keys | `-----BEGIN PRIVATE KEY-----`, certificate blocks | <!-- nosec -->
| Cloud provider keys | AWS `AKIA*`, GCP service-account JSON |
| Generic assignments | `api_key=`, `password=`, `token=`, `secret_key=` |
| OAuth tokens | GitHub `ghp_*`, Slack `xoxb-*` |
| Database URLs | `postgres://user:pass@host` |
| Session artifacts | WhatsApp session, `wa_creds.json` |
| Service-specific | Odoo password, SMTP password |

False positives suppressed by adding `# nosec` to the line.

---

## Human-in-the-Loop (HITL) Thresholds

| Action                        | Threshold        | Approval required |
|-------------------------------|------------------|-------------------|
| Outbound payment               | > $50            | Yes               |
| Invoice posting (Odoo)         | Any amount       | Yes               |
| Social media post              | Any platform     | Yes               |
| Cross-domain task routing      | Always           | Yes               |
| Irreversible file operations   | Always           | Yes               |
| Cloud draft → local execution  | Always           | Yes (zone handoff)|

---

## Agent Skills Reference

| Skill file                      | Purpose                                           |
|---------------------------------|---------------------------------------------------|
| `SKILL_Domain_Router.md`        | Classify domain and zone, route incoming tasks    |
| `SKILL_Cloud_Health.md`         | Monitor cloud VM health, alert on failures        |
| `SKILL_CEO_Briefing.md`         | Weekly executive audit with Ralph Wiggum Loop     |
| `SKILL_Ralph_Loop.md`           | Persistent agentic loop until TASK_COMPLETE       |
| `SKILL_Error_Recovery.md`       | Retry, queue, and quarantine failed actions       |
| `SKILL_Audit_Log.md`            | JSON audit logging, 90-day retention, query CLI   |
| `Skills/linkedin_post.md`       | Draft and post LinkedIn content                   |
| `Skills/process_file_drop.md`   | Handle files dropped into the inbox               |
| `SKILL_Security_Guard.md`       | Pre-sync secret scan, quarantine, cloud dry-run   |
| `SKILL_Delegation.md`           | Cross-zone handoff, claim-by-move, conflict rules |
