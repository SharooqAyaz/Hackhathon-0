---
id: verify01
source: manual_test
timestamp: 2026-02-18T00:00:00Z
status: new
domain: business
original_name: test_mixed_task_verify01.md
---

# Test: Mixed MCP Task (Invoice + Social Post)

This task verifies that `mcp_dispatcher` correctly routes a plan body
containing BOTH an Odoo invoice AND a social post to the right MCPs,
and that HITL requests are created for both.

## Task Details

We need to:
1. Invoice Acme Corp $750 for Q1 consulting work (exceeds $500 → HITL)
2. Announce the engagement on social media (always HITL)

ODOO_CREATE_INVOICE:
  partner: Acme Corp
  amount: 750.00
  description: Q1 consulting services — AI Employee project

SOCIAL_POST:
  platforms: facebook, x
  text: Excited to announce our Q1 consulting engagement with Acme Corp! Our AI Employee system is delivering real results. #AI #Automation #Business

## Expected Behavior

After plan generation and approval:

1. `mcp_dispatcher.dispatch()` detects 2 actions:
   - `odoo-mcp/odoo_create_invoice` [HITL — $750 > $500]
   - `social-mcp/social_post` [HITL — always]

2. Two files appear in `Pending_Approval/`:
   - `INVOICE_APPROVAL_verify01.md`
   - `SOCIAL_verify01.md`

3. Moving `INVOICE_APPROVAL_verify01.md` to `Approved/`:
   - Posts the draft invoice in Odoo
   - Logs to `Accounting/Current_Month.md`

4. Moving `SOCIAL_verify01.md` to `Approved/`:
   - Posts to Facebook and X
   - Appends post IDs to `Social/Social_Summary.md`

## REQUIRES_APPROVAL
