---
skill_name: domain_router
version: 2.0
tier: platinum
trigger: auto | file_drop | gmail
description: >
  Classifies incoming tasks by domain (personal/business/cross) AND
  by execution zone (cloud/local), stamps both fields into the task
  frontmatter, and routes the file to the correct Needs_Action subfolder.
  Zone routing ensures cloud-only tasks never reach live MCP APIs.
---

# Skill: Domain Router (with Zone Routing)

## Purpose
Prevent misrouted tasks and credential leakage by classifying every new item
before the planner runs.  Two classifications are made:

1. **Domain** — personal / business / cross (which queue it belongs to)
2. **Zone**   — cloud / local (which machine executes the final action)

## Trigger
Automatically invoked by `NeedsActionHandler` (both `orchestrator.py` and
`orchestrator_cloud.py`) when any new `.md` task file appears in `Needs_Action/`.

---

## Classification 1: Domain

| Domain     | Criteria                                                                 |
|------------|--------------------------------------------------------------------------|
| `personal` | Personal email, personal finances, personal scheduling, family matters   |
| `business` | Invoices, client comms, Odoo, professional social media, team tasks      |
| `cross`    | Involves both (e.g. personal bank account used for business payment)     |

When in doubt, classify as `cross`.

---

## Classification 2: Zone

Zone is determined by scanning the **plan content** for live-action markers.
No Claude CLI call needed — it is a deterministic keyword scan.

| Zone    | Criteria | Machine |
|---------|----------|---------|
| `cloud` | Plan has no live-execution MCP blocks; only drafts/planning | Cloud VM |
| `local` | Plan contains any of the action markers below | Local machine |

**Local-zone action markers** (any of these in plan body → `zone: local`):

```
ODOO_CREATE_INVOICE:   ODOO_POST_INVOICE:   SOCIAL_POST:
LINKEDIN_POST:         POST_TO_PLATFORMS:   PAYMENT:
BANK_TRANSFER:         WHATSAPP:            SEND_EMAIL:
FACEBOOK_POST:         INSTAGRAM_POST:      X_POST:
```

If none of these markers are present → `zone: cloud` (triage / draft only).

---

## Workflow

```
Needs_Action/<task_id>.md
        |
        v
1. Read task file (YAML frontmatter + body)
        |
        v
2. Claude CLI classification
   -> domain: personal | business | cross
        |
        v
3. Stamp domain: <value> in frontmatter
        |
        v
4. zone_router.stamp_zone()
   -> Scan for LOCAL_ACTION_PATTERNS
   -> Stamp zone: cloud | local in frontmatter
        |
        v
5. Route file
   personal  -> Personal/Needs_Action/
   business  -> Business/Needs_Action/
   cross     -> Business/Needs_Action/ + HITL review in Pending_Approval/
        |
        v
6. Planner generates Plans/PLAN_<id>.md
   (domain and zone are available in frontmatter for planner context)
        |
        v
7. Orchestrator reads zone from plan:
   zone: cloud -> CloudApprovedHandler writes CLOUD_DRAFT to Pending_Approval/
   zone: local -> CloudApprovedHandler writes LOCAL_HANDOFF to Updates/
                  (local machine picks up via vault sync, moves to Approved/)
```

---

## HITL: Cross-Domain Review

When a task is classified as `cross`, a review file is written to `Pending_Approval/DOMAIN_REVIEW_<task_id>.md`.

```yaml
---
type: domain_review
task_id: <id>
domain_detected: cross
suggested_routing: business
status: pending
reason: Cross-domain task requires human confirmation of routing
---
```

Human action:
- **Approve default routing**: move the review file to `Approved/`
- **Override to personal**: edit `suggested_routing: personal`, then move to `Approved/`

---

## Frontmatter After Routing

After `route_file()` runs, the task file frontmatter contains both fields:

```yaml
---
id: abc12345
source: gmail
status: new
domain: business
zone: local
---
```

---

## Zone Handoff Flow (Cloud -> Local)

When `orchestrator_cloud.py` encounters a `zone: local` plan:

```
Cloud VM
  Approved/PLAN_abc12345.md  (zone: local)
        |
        v
  CloudApprovedHandler._write_local_handoff()
        |
        v
  Updates/LOCAL_HANDOFF_abc12345.md
        |
        v  (vault sync — Step 3 of Platinum Tier)
        |
Local Machine
  Updates/LOCAL_HANDOFF_abc12345.md
        |
        v  (human reviews)
        |
  Approved/LOCAL_HANDOFF_abc12345.md
        |
        v
  orchestrator.ApprovedHandler._execute_plan()
        |
        v
  MCP calls (Odoo / Social / LinkedIn) with full credentials
```

---

## Error Handling
- Claude CLI unavailable → default domain to `cross`, log warning, continue
- Classification timeout (45 s) → default domain to `cross`, log warning, continue
- Unexpected output → regex-extract first valid word; if none found → `cross`
- Zone classification is purely local (no Claude) → never times out
- Never blocks the pipeline — always produces a routed path with both fields

---

## Outputs
- Task file moved to `Personal/Needs_Action/` or `Business/Needs_Action/`
- `domain:` field stamped in frontmatter
- `zone:` field stamped in frontmatter
- (Cross only) HITL review file in `Pending_Approval/`
- Log entry in `Logs/YYYY-MM-DD.json`

---

## Module Reference

| Module | Function | Purpose |
|--------|----------|---------|
| `domain_router.py` | `route_file(filepath)` | Domain classify + stamp + route |
| `zone_router.py` | `classify_zone(content)` | Keyword-scan plan for local markers |
| `zone_router.py` | `stamp_zone(filepath)` | Write zone: into frontmatter |
| `zone_router.py` | `read_zone(filepath)` | Read zone: from frontmatter |

---

## Company Handbook Cross-Reference
See **Work-Zone Specialization** and **Cross-Domain Rules** sections in
`Company_Handbook.md`.
