---
type: invoice_approval
task_id: a426fb9a
zone: local
domain: business
invoice_id: 9999
partner: Acme Corp
amount: 1200.00
origin: cloud
created_at: 2026-02-20T00:54:44.493338+00:00
status: pending
reason: Draft invoice #9999 created on cloud VM — move to Approved/ to post
---

# Invoice Approval — Task `a426fb9a`

**Partner:** Acme Corp  
**Amount:** $1,200.00  
**Description:** Web development services — February 2026  
**Odoo Invoice ID:** `9999`  
**Created on cloud VM:** 2026-02-20T00:54:44.493338+00:00  

## Action Required

1. Open Odoo and verify draft invoice looks correct.
2. Move this file to `Approved/` to trigger `post_invoice(9999)`.
3. The local orchestrator will post the invoice and log the transaction.

**To reject:** delete this file.
