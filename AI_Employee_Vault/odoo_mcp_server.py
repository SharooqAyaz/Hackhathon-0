"""Odoo MCP Server — Platinum Tier, JSON-RPC over stdio.

Provides four tools to the orchestrator:
  - create_invoice(partner_name, amount, description) → draft invoice in Odoo
  - post_invoice(invoice_id)                          → confirm/post draft invoice
  - get_balance()                                     → cash/bank account balances
  - log_transaction(description, amount, reference)   → append to Accounting vault

Authentication reads from .env.odoo (or environment variables):
  ODOO_URL, ODOO_DB, ODOO_USER, ODOO_PASSWORD, ODOO_MODE

ODOO_MODE controls execution privileges:
  local (default) — full access; post_invoice() is enabled.
  cloud           — restricted; post_invoice() is BLOCKED.
                    Only create_invoice() and get_balance() are permitted.
                    This enforces the cloud-local split: the cloud VM may
                    create draft invoices but may never post (confirm) them.
                    The local machine posts after human HITL approval.

Usage (stdio MCP):
    python odoo_mcp_server.py

Direct test (non-MCP):
    python odoo_mcp_server.py --test
"""

import json
import logging
import sys
import os
import argparse
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import ACCOUNTING_CURRENT_MONTH, ACCOUNTING_DIR
from logger import log_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)

# ── Load .env.odoo if present ────────────────────────────────────────────────

_ENV_FILE = Path(__file__).resolve().parent / ".env.odoo"

def _load_env_file():
    """Read key=value pairs from .env.odoo into os.environ (no-op if absent)."""
    if not _ENV_FILE.exists():
        return
    for line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())

_load_env_file()

ODOO_URL       = os.environ.get("ODOO_URL", "http://localhost:8069")
ODOO_DB        = os.environ.get("ODOO_DB", "odoo_ai")
ODOO_USER      = os.environ.get("ODOO_USER", "admin")
ODOO_PASSWORD  = os.environ.get("ODOO_PASSWORD", "admin")
HITL_THRESHOLD = float(os.environ.get("ODOO_HITL_THRESHOLD", "500"))

# ODOO_MODE: "local" (default, full access) or "cloud" (draft-only, post blocked)
ODOO_MODE = os.environ.get("ODOO_MODE", "local").lower()

if ODOO_MODE not in ("local", "cloud"):
    logger.warning("Unknown ODOO_MODE=%r — defaulting to 'local'", ODOO_MODE)
    ODOO_MODE = "local"

logger.info("Odoo MCP server mode: %s", ODOO_MODE)


# ── Odoo JSON-RPC client (pure stdlib) ──────────────────────────────────────

def _jsonrpc(endpoint: str, service: str, method: str, *args) -> object:
    """Execute a JSON-RPC call against Odoo's /jsonrpc endpoint."""
    payload = json.dumps({
        "jsonrpc": "2.0",
        "method": "call",
        "id": 1,
        "params": {
            "service": service,
            "method": method,
            "args": list(args),
        },
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{ODOO_URL}/jsonrpc",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise ConnectionError(f"Cannot reach Odoo at {ODOO_URL}: {exc}") from exc

    if "error" in result:
        raise RuntimeError(f"Odoo error: {result['error'].get('message', result['error'])}")
    return result["result"]


def _authenticate() -> int:
    """Authenticate and return the Odoo user id (uid)."""
    uid = _jsonrpc("/jsonrpc", "common", "authenticate",
                   ODOO_DB, ODOO_USER, ODOO_PASSWORD, {})
    if not uid:
        raise RuntimeError("Odoo authentication failed — check ODOO_USER / ODOO_PASSWORD")
    return uid


def _execute_kw(model: str, method: str, args: list, kwargs: dict | None = None) -> object:
    """Shorthand: authenticate then call execute_kw on a model."""
    uid = _authenticate()
    return _jsonrpc(
        "/jsonrpc", "object", "execute_kw",
        ODOO_DB, uid, ODOO_PASSWORD,
        model, method, args, kwargs or {},
    )


# ── Odoo Tool Functions ──────────────────────────────────────────────────────

def create_invoice(partner_name: str, amount: float, description: str) -> dict:
    """Create a customer invoice (draft) in Odoo.

    Returns dict with keys: success, invoice_id, partner_id, amount, requires_approval.
    Amounts > HITL_THRESHOLD are flagged; invoice is created as a draft for review.
    """
    try:
        # Find or create partner
        partner_ids = _execute_kw(
            "res.partner", "search",
            [[["name", "ilike", partner_name]]],
        )
        if partner_ids:
            partner_id = partner_ids[0]
        else:
            partner_id = _execute_kw(
                "res.partner", "create",
                [{"name": partner_name, "customer_rank": 1}],
            )
            logger.info("Created new partner: %s (id=%s)", partner_name, partner_id)

        # Create the draft invoice
        invoice_id = _execute_kw(
            "account.move", "create",
            [{
                "move_type": "out_invoice",
                "partner_id": partner_id,
                "invoice_date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                "invoice_line_ids": [(0, 0, {
                    "name": description or f"Services — {partner_name}",
                    "quantity": 1.0,
                    "price_unit": amount,
                })],
            }],
        )

        requires_approval = amount > HITL_THRESHOLD
        log_action(
            "odoo_create_invoice", "success", str(invoice_id),
            f"Draft invoice #{invoice_id} for {partner_name} ${amount:.2f}"
            + (" [HITL required]" if requires_approval else ""),
        )
        logger.info("Draft invoice created: id=%s, amount=%.2f, hitl=%s",
                    invoice_id, amount, requires_approval)

        return {
            "success": True,
            "invoice_id": invoice_id,
            "partner_id": partner_id,
            "amount": amount,
            "requires_approval": requires_approval,
            "message": f"Draft invoice #{invoice_id} created for {partner_name}",
        }

    except Exception as exc:
        log_action("odoo_create_invoice", "failed", "unknown", str(exc))
        logger.error("create_invoice failed: %s", exc)
        return {"success": False, "error": str(exc)}


def post_invoice(invoice_id: int) -> dict:
    """Confirm (post) a draft invoice — makes it legally binding.

    This is the step that requires HITL approval for large amounts.

    Blocked in cloud mode (ODOO_MODE=cloud).  Invoice posting must
    happen on the local machine after human review via the HITL flow.
    """
    if ODOO_MODE == "cloud":
        msg = (
            f"post_invoice blocked in cloud mode (ODOO_MODE=cloud). "
            f"Invoice #{invoice_id} must be posted by the local machine "
            f"after HITL approval."
        )
        log_action("odoo_post_invoice", "blocked", str(invoice_id), msg)
        logger.warning(msg)
        return {"success": False, "error": msg, "blocked_by_cloud_mode": True}

    try:
        _execute_kw(
            "account.move", "action_post",
            [[invoice_id]],
        )
        log_action("odoo_post_invoice", "success", str(invoice_id),
                   f"Invoice #{invoice_id} posted/confirmed")
        logger.info("Invoice %s posted successfully", invoice_id)

        # Append to accounting vault log
        _append_to_monthly_log(
            f"Invoice #{invoice_id} posted",
            reference=str(invoice_id),
        )

        return {"success": True, "message": f"Invoice #{invoice_id} posted"}

    except Exception as exc:
        log_action("odoo_post_invoice", "failed", str(invoice_id), str(exc))
        logger.error("post_invoice failed: %s", exc)
        return {"success": False, "error": str(exc)}


def get_balance() -> dict:
    """Return cash and bank account balances from Odoo."""
    try:
        accounts = _execute_kw(
            "account.account", "search_read",
            [[["account_type", "in", ["asset_cash", "liability_payable", "asset_receivable"]]]],
            {"fields": ["name", "code", "account_type", "current_balance"], "limit": 20},
        )
        log_action("odoo_get_balance", "success", "balance_query",
                   f"{len(accounts)} accounts returned")
        return {"success": True, "accounts": accounts}

    except Exception as exc:
        log_action("odoo_get_balance", "failed", "balance_query", str(exc))
        logger.error("get_balance failed: %s", exc)
        return {"success": False, "error": str(exc)}


def log_transaction(description: str, amount: float, reference: str = "") -> dict:
    """Append a transaction record to Accounting/Current_Month.md."""
    try:
        _append_to_monthly_log(description, amount=amount, reference=reference)
        log_action("odoo_log_transaction", "success", reference or "manual",
                   f"{description} ${amount:.2f}")
        return {"success": True, "message": f"Logged: {description} ${amount:.2f}"}
    except Exception as exc:
        log_action("odoo_log_transaction", "failed", reference, str(exc))
        return {"success": False, "error": str(exc)}


# ── Accounting Vault Helpers ─────────────────────────────────────────────────

def _append_to_monthly_log(description: str, amount: float = 0.0, reference: str = ""):
    """Append a timestamped row to Accounting/Current_Month.md."""
    ACCOUNTING_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    row = (
        f"| {timestamp} | {description} "
        f"| {'${:.2f}'.format(amount) if amount else '—'} "
        f"| {reference or '—'} |\n"
    )

    if not ACCOUNTING_CURRENT_MONTH.exists():
        header = (
            f"# Accounting Log — {datetime.now(timezone.utc).strftime('%B %Y')}\n\n"
            "| Timestamp | Description | Amount | Reference |\n"
            "|-----------|-------------|--------|----------|\n"
        )
        ACCOUNTING_CURRENT_MONTH.write_text(header, encoding="utf-8")

    with open(ACCOUNTING_CURRENT_MONTH, "a", encoding="utf-8") as fh:
        fh.write(row)


# ── MCP JSON-RPC Server (stdio) ──────────────────────────────────────────────

TOOLS = {
    "create_invoice": {
        "description": (
            "Create a customer invoice (draft) in Odoo. "
            f"Amounts > ${HITL_THRESHOLD:.0f} require human approval before posting."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "partner_name": {"type": "string", "description": "Customer / partner name"},
                "amount": {"type": "number", "description": "Invoice total in USD"},
                "description": {"type": "string", "description": "Line item description"},
            },
            "required": ["partner_name", "amount"],
        },
    },
    "post_invoice": {
        "description": "Confirm (post) a draft invoice — use only after HITL approval for large amounts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "invoice_id": {"type": "integer", "description": "Odoo account.move ID"},
            },
            "required": ["invoice_id"],
        },
    },
    "get_balance": {
        "description": "Return cash, receivable, and payable account balances from Odoo.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    "log_transaction": {
        "description": "Append a transaction entry to Accounting/Current_Month.md.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "description": {"type": "string"},
                "amount": {"type": "number"},
                "reference": {"type": "string"},
            },
            "required": ["description", "amount"],
        },
    },
}


def handle_request(request: dict) -> dict | None:
    """Route a single MCP JSON-RPC request to the appropriate handler."""
    method  = request.get("method", "")
    req_id  = request.get("id")
    params  = request.get("params", {})

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "odoo-mcp", "version": "1.0.0"},
            },
        }

    if method == "notifications/initialized":
        return None

    if method == "tools/list":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {"tools": [{"name": n, **s} for n, s in TOOLS.items()]},
        }

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})

        if tool_name == "create_invoice":
            result = create_invoice(
                arguments.get("partner_name", "Unknown"),
                float(arguments.get("amount", 0)),
                arguments.get("description", ""),
            )
        elif tool_name == "post_invoice":
            result = post_invoice(int(arguments.get("invoice_id", 0)))
        elif tool_name == "get_balance":
            result = get_balance()
        elif tool_name == "log_transaction":
            result = log_transaction(
                arguments.get("description", ""),
                float(arguments.get("amount", 0)),
                arguments.get("reference", ""),
            )
        else:
            return {
                "jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
            }

        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {"content": [{"type": "text", "text": json.dumps(result)}]},
        }

    return {
        "jsonrpc": "2.0", "id": req_id,
        "error": {"code": -32601, "message": f"Unknown method: {method}"},
    }


def run_stdio_server():
    """Run the MCP server reading JSON-RPC from stdin, writing to stdout."""
    logger.info("Odoo MCP server started (stdio mode) — connecting to %s", ODOO_URL)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            continue
        response = handle_request(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


# ── CLI entry-point / smoke test ─────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Odoo MCP Server")
    parser.add_argument(
        "--test", action="store_true",
        help="Run a connectivity smoke-test against Odoo and exit",
    )
    args = parser.parse_args()

    if args.test:
        print(f"Testing Odoo connection: {ODOO_URL} / db={ODOO_DB} / user={ODOO_USER}")
        try:
            uid = _authenticate()
            print(f"  Authentication OK — uid={uid}")
            bal = get_balance()
            if bal["success"]:
                print(f"  Accounts found: {len(bal['accounts'])}")
                for acc in bal["accounts"][:5]:
                    print(f"    [{acc['code']}] {acc['name']}: {acc.get('current_balance', '?')}")
            else:
                print(f"  get_balance error: {bal['error']}")
        except Exception as e:
            print(f"  FAILED: {e}")
            sys.exit(1)
    else:
        run_stdio_server()
