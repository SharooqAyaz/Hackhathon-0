---
skill_name: linkedin_post
version: 1.0
trigger: scheduled | manual
description: Generates and posts LinkedIn business content via Browser MCP.
---

# Skill: linkedin_post

## Purpose
Generate a LinkedIn business post using Claude, route it through the approval workflow, and publish via the Playwright Browser MCP after human approval.

## Trigger
- Scheduled: daily via `scheduled_daily.py`
- Manual: by placing a task file in `Needs_Action/` with `task_type: linkedin_post`

## Workflow

1. **Generate Content**
   - Claude drafts a LinkedIn post based on business context.
   - Post is concise, professional, and under 3000 characters.

2. **Create Plan**
   - A plan file is generated at `Plans/PLAN_<task_id>.md`.
   - The posting step is tagged `REQUIRES_APPROVAL`.

3. **Await Approval**
   - Plan is copied to `Pending_Approval/`.
   - Human reviews and moves to `Approved/` to grant permission.

4. **Execute Post**
   - Orchestrator detects the approved file.
   - Calls the Browser MCP `linkedin_post` tool.
   - Logs the result.

5. **Complete**
   - Task moved to `Done/`.
   - Dashboard updated.

## Constraints
- NEVER auto-post without human approval.
- Maximum post length: 3000 characters.
- If LinkedIn session is expired, log failure and do not retry silently.

## Outputs
- LinkedIn post published (after approval).
- Log entry in `Logs/YYYY-MM-DD.json`.
- Task file moved to `Done/`.
