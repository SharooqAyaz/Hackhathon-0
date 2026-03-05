---
type: local_handoff
task_id: verify02
zone: local
domain: business
subject: Post approved Q1 update to LinkedIn
origin: cloud
created_at: 2026-02-19T00:02:00+00:00
status: pending_local_execution
reason: Plan requires local execution (live API / secrets needed)
---

# Local Execution Handoff — Task `verify02`

**Subject:** Post approved Q1 update to LinkedIn
**Domain:** business
**Origin:** Cloud Orchestrator

## Plan Body

Post a LinkedIn update announcing Q1 project milestone:

LINKEDIN_POST:
  content: |
    Excited to share that our Q1 Website Redesign project for Acme Corp
    is 80% complete and on track for March 15! Our team has been
    delivering outstanding work. Stay tuned for the final reveal. 🚀

    #WebDesign #Q1Goals #ClientSuccess

## Instructions for Local Machine
1. This file was generated on the cloud VM and synced to your local vault.
2. Review the plan body above.
3. If approved, move this file to `Approved/` on your local machine.
4. The local orchestrator will execute the MCP actions.
