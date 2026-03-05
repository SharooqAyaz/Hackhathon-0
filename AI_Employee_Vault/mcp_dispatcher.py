"""MCP Dispatcher — Gold Tier central routing layer.

Single source of truth for mapping plan action blocks to MCP servers.

Usage (called by orchestrator._execute_mcp_steps):
    from mcp_dispatcher import dispatch, MCPAction, MCPName, ActionType

    actions = dispatch(plan_body)
    for action in actions:
        if action.requires_hitl:
            create_hitl_request(action)
        else:
            execute_action(action)

Adding a new MCP integration:
  1. Add entry to MCP_REGISTRY below
  2. Add a parser function _extract_<name>()
  3. Add detection logic to dispatch()
  4. Register server in .mcp.json
  5. Document in SKILL_MCP_Dispatcher.md
"""

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


# ── Registry ─────────────────────────────────────────────────────────────────

class MCPName(str, Enum):
    ODOO    = "odoo-mcp"
    SOCIAL  = "social-mcp"
    BROWSER = "browser-mcp"


class ActionType(str, Enum):
    ODOO_INVOICE  = "odoo_create_invoice"
    SOCIAL_POST   = "social_post"
    LINKEDIN_POST = "linkedin_post"


# Maps each server to its Python module path (relative to vault root)
MCP_REGISTRY: dict[MCPName, str] = {
    MCPName.ODOO:    "odoo_mcp_server.py",
    MCPName.SOCIAL:  "social_mcp_server.py",
    MCPName.BROWSER: "mcp_browser_server.py",
}

# HITL thresholds (read at import time; can be overridden via .env.odoo)
import os as _os
_ODOO_HITL_THRESHOLD = float(_os.environ.get("ODOO_HITL_THRESHOLD", "500"))


# ── Action dataclass ──────────────────────────────────────────────────────────

@dataclass
class MCPAction:
    """A single executable MCP action parsed from a plan body."""
    mcp: MCPName
    action: ActionType
    params: dict = field(default_factory=dict)
    requires_hitl: bool = False
    hitl_reason: str = ""

    def __str__(self) -> str:
        hitl = f" [HITL: {self.hitl_reason}]" if self.requires_hitl else ""
        return f"{self.mcp.value}/{self.action.value}{hitl} params={self.params}"


# ── Main entry point ──────────────────────────────────────────────────────────

def dispatch(plan_body: str) -> list[MCPAction]:
    """Parse a plan body and return an ordered list of MCP actions.

    Detection order determines execution priority:
      1. Odoo invoices (accounting — may auto-execute if ≤ $500)
      2. Social posts  (always HITL)
      3. LinkedIn post (always HITL)

    Actions that require HITL are included in the list with
    ``requires_hitl=True``; the orchestrator is responsible for creating
    the approval request and NOT calling the MCP until approved.
    """
    actions: list[MCPAction] = []

    # ── 1. Odoo invoice ───────────────────────────────────────────────────
    invoice = _extract_invoice(plan_body)
    if invoice:
        amount = float(invoice.get("amount", 0))
        requires = amount > _ODOO_HITL_THRESHOLD
        actions.append(MCPAction(
            mcp=MCPName.ODOO,
            action=ActionType.ODOO_INVOICE,
            params=invoice,
            requires_hitl=requires,
            hitl_reason=(
                f"Invoice amount ${amount:.2f} exceeds ${_ODOO_HITL_THRESHOLD:.0f} threshold"
                if requires else ""
            ),
        ))

    # ── 2. Social post ────────────────────────────────────────────────────
    social = _extract_social(plan_body)
    if social:
        actions.append(MCPAction(
            mcp=MCPName.SOCIAL,
            action=ActionType.SOCIAL_POST,
            params=social,
            requires_hitl=True,
            hitl_reason="Social media posts always require human approval",
        ))

    # ── 3. LinkedIn post ──────────────────────────────────────────────────
    linkedin = _extract_linkedin(plan_body)
    if linkedin:
        actions.append(MCPAction(
            mcp=MCPName.BROWSER,
            action=ActionType.LINKEDIN_POST,
            params={"content": linkedin},
            requires_hitl=True,
            hitl_reason="LinkedIn posts require human approval",
        ))

    return actions


def summary(actions: list[MCPAction]) -> str:
    """Return a one-line human-readable summary of a dispatch result."""
    if not actions:
        return "No MCP actions detected"
    parts = []
    for a in actions:
        tag = " [HITL]" if a.requires_hitl else ""
        parts.append(f"{a.mcp.value}/{a.action.value}{tag}")
    return " -> ".join(parts)


# ── Parsers ───────────────────────────────────────────────────────────────────

def _extract_invoice(plan_body: str) -> dict | None:
    """Parse ODOO_CREATE_INVOICE: block.

    Format:
        ODOO_CREATE_INVOICE:
          partner: Client Corp
          amount: 1200.00
          description: Web development services
    """
    match = re.search(r"ODOO_CREATE_INVOICE:\s*\n((?:[ \t]+\S.*\n?)+)", plan_body)
    if not match:
        return None

    data: dict = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if ":" in line:
            k, _, v = line.partition(":")
            data[k.strip().lower()] = v.strip()

    if not data.get("partner") or not data.get("amount"):
        return None

    try:
        data["amount"] = float(
            data["amount"].replace(",", "").replace("$", "").strip()
        )
    except ValueError:
        return None

    return data


def _extract_social(plan_body: str) -> dict | None:
    """Parse SOCIAL_POST: block.

    Format:
        SOCIAL_POST:
          platforms: facebook, instagram, x
          text: Post content here
          image_url: https://example.com/image.jpg   (optional)
    """
    match = re.search(r"SOCIAL_POST:\s*\n((?:[ \t]+\S.*\n?)+)", plan_body)
    if not match:
        return None

    data: dict = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if ":" in line:
            k, _, v = line.partition(":")
            data[k.strip().lower()] = v.strip()

    if not data.get("platforms") or not data.get("text"):
        return None

    return data


def _extract_linkedin(plan_body: str) -> str | None:
    """Extract LinkedIn post content (code block or 'Post Content:' marker).

    Only triggers if both 'linkedin' and 'post' appear in the plan body.
    """
    if not ("linkedin" in plan_body.lower() and "post" in plan_body.lower()):
        return None

    # Try code blocks first
    code_blocks = re.findall(r"```(?:\w*\n)?(.*?)```", plan_body, re.DOTALL)
    for block in code_blocks:
        block = block.strip()
        if len(block) > 50:
            return block

    # Fall back to labelled markers
    for marker in ("Post Content:", "Content:", "LinkedIn Post:"):
        idx = plan_body.find(marker)
        if idx != -1:
            content = plan_body[idx + len(marker):].strip()
            end = content.find("\n#")
            if end != -1:
                content = content[:end].strip()
            if content:
                return content

    return None


# ── CLI smoke-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    sample_plan = """
## Task Summary
Send invoice and announce on social media.

ODOO_CREATE_INVOICE:
  partner: Acme Corp
  amount: 750.00
  description: Q1 consulting services

SOCIAL_POST:
  platforms: facebook, x
  text: Proud to announce our Q1 consulting work with Acme Corp!
  image_url: https://example.com/acme.jpg

## Risk Notes
- Invoice > $500 requires HITL
- Social post requires HITL
"""
    actions = dispatch(sample_plan)
    print(f"Detected {len(actions)} action(s):\n")
    for a in actions:
        print(f"  {a}")
    print(f"\nSummary: {summary(actions)}")
