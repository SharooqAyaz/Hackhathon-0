---
skill_name: mcp_dispatcher
version: 1.0
tier: gold
trigger: internal (called by orchestrator for every approved plan)
description: >
  Central routing layer that parses approved plan bodies, identifies all
  MCP action blocks, and returns an ordered execution manifest. Single
  source of truth for which keywords map to which MCP server.
---

# Skill: MCP Dispatcher

## Purpose
Decouple plan content from execution logic. Instead of each MCP server
having its own ad-hoc parsing scattered through the orchestrator, all
detection and routing lives in `mcp_dispatcher.py`. Adding a new MCP
integration requires changes in exactly one place.

## Module
`mcp_dispatcher.py` — `dispatch(plan_body) -> list[MCPAction]`

## Registered MCP Servers

| Server name  | Python module          | Purpose                          |
|--------------|------------------------|----------------------------------|
| `browser-mcp`| `mcp_browser_server.py`| LinkedIn posts, browser actions  |
| `odoo-mcp`   | `odoo_mcp_server.py`   | Invoices, payments, accounting   |
| `social-mcp` | `social_mcp_server.py` | FB / Instagram / X posts         |

Claude Code registration: `.mcp.json` at project root.

## Action Detection Rules (Priority Order)

The dispatcher scans the plan body top-to-bottom for these markers:

### 1. `ODOO_CREATE_INVOICE:` → odoo-mcp

```
ODOO_CREATE_INVOICE:
  partner: Client Corp
  amount: 1200.00
  description: Web development services
```

| Field       | Required | Notes                                  |
|-------------|----------|----------------------------------------|
| partner     | Yes      | Name; auto-created in Odoo if missing  |
| amount      | Yes      | Numeric; "$" and "," are stripped      |
| description | No       | Defaults to "Services for {partner}"   |

HITL: **amount > $500** — draft created but not posted until approved.

---

### 2. `SOCIAL_POST:` → social-mcp

```
SOCIAL_POST:
  platforms: facebook, instagram, x
  text: Our Q1 results show record growth! #AI #Business
  image_url: https://example.com/banner.jpg
```

| Field     | Required | Notes                                           |
|-----------|----------|-------------------------------------------------|
| platforms | Yes      | Comma-separated: facebook, instagram, x         |
| text      | Yes      | X auto-truncated at 280 chars                   |
| image_url | No       | Required for Instagram; optional for FB/X       |

HITL: **Always** — social posts are never auto-published.

---

### 3. LinkedIn post → browser-mcp

Detected by co-occurrence of `linkedin` + `post` (case-insensitive) in plan body.
Content extracted from:
- A code block (` ``` `) longer than 50 chars
- Or text after `Post Content:`, `Content:`, or `LinkedIn Post:` marker

HITL: **Always**.

---

## Dispatch Flow

```
orchestrator.ApprovedHandler._execute_plan(plan_path)
    |
    +-- HITL type? (invoice_approval / social_approval)
    |       -> execute directly via _execute_invoice_approval
    |          or _execute_social_post
    |
    +-- Normal plan body?
            |
            v
        mcp_dispatcher.dispatch(plan_body)
            |
            v
        list[MCPAction]  (ordered)
            |
            +-- requires_hitl=False  -> execute MCP immediately
            |
            +-- requires_hitl=True   -> create HITL file in Pending_Approval/
                                        halt; resume when human approves
```

## MCPAction Fields

```python
@dataclass
class MCPAction:
    mcp: MCPName           # e.g. MCPName.ODOO
    action: ActionType     # e.g. ActionType.ODOO_INVOICE
    params: dict           # parsed key-value pairs from the action block
    requires_hitl: bool    # True if human must approve before execution
    hitl_reason: str       # Human-readable explanation of why HITL is needed
```

## How to Add a New MCP Integration

1. **Write the MCP server** (`my_service_mcp_server.py`) following the
   Python stdio pattern from `mcp_browser_server.py`.

2. **Register in `.mcp.json`**:
   ```json
   "my-service-mcp": {
     "type": "stdio",
     "command": "C:\\...\\python.exe",
     "args": ["C:\\...\\my_service_mcp_server.py"]
   }
   ```

3. **Add to `mcp_dispatcher.py`**:
   - Add `MCPName.MY_SERVICE = "my-service-mcp"` to `MCPName`
   - Add `ActionType.MY_ACTION = "my_action"` to `ActionType`
   - Add `"my-service-mcp": "my_service_mcp_server.py"` to `MCP_REGISTRY`
   - Write `_extract_my_action(plan_body) -> dict | None`
   - Add detection in `dispatch()` with HITL decision logic

4. **Document the plan block format** in this Skill file.

5. **Write `Skills/SKILL_My_Service.md`** for the new integration.

6. **Test**: run `python mcp_dispatcher.py` with a sample plan containing
   the new action block.

## Verification: Mixed Task Test

Test file at `Needs_Action/test_mixed_task_<id>.md` triggers both
`ODOO_CREATE_INVOICE:` ($750 → HITL) and `SOCIAL_POST:` (HITL).

Expected dispatch output:
```
odoo-mcp/odoo_create_invoice [HITL] -> social-mcp/social_post [HITL]
```

Expected Pending_Approval/ files:
```
INVOICE_APPROVAL_<id>.md
SOCIAL_<id>.md
```

## Error Handling
- Unrecognised action block → silently skipped (no crash)
- Malformed block (missing required fields) → returns None, action skipped
- Dispatch never raises — orchestrator always gets a (possibly empty) list
