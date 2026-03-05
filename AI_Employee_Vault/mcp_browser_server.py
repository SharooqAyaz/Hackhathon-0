"""Playwright Browser MCP Server — JSON-RPC over stdio.

Provides two tools:
  - linkedin_post(content): Post text content to LinkedIn
  - browser_screenshot(url): Take a screenshot of a URL

Browser automation is delegated to browser_helper.js (Node.js) to avoid
Python 3.14 greenlet compatibility issues with Playwright's Python bindings.

Usage:
    python mcp_browser_server.py                  # Normal MCP stdio mode
    python mcp_browser_server.py --login          # Open browser for LinkedIn login
    python mcp_browser_server.py --dry-run        # Navigate but don't click Post
"""

import json
import sys
import logging
import argparse
import subprocess
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import LINKEDIN_MAX_POST_LENGTH
from logger import log_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)

HELPER_SCRIPT = Path(__file__).resolve().parent / "browser_helper.js"
DRY_RUN = False


# ── Browser Helpers (via Node.js subprocess) ────────────────────────────────

def _run_helper(command: str, *args) -> dict:
    """Run browser_helper.js with the given command and arguments."""
    cmd = ["node", str(HELPER_SCRIPT), command, *args]
    if DRY_RUN and command == "linkedin_post":
        cmd.append("--dry-run")

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        stdout = result.stdout.strip()
        if stdout:
            return json.loads(stdout)
        return {
            "success": False,
            "error": result.stderr.strip() or "No output from browser helper",
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Browser helper timed out"}
    except json.JSONDecodeError:
        return {"success": False, "error": f"Invalid JSON from helper: {result.stdout[:200]}"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def linkedin_post(content: str) -> dict:
    """Post content to LinkedIn via Node.js helper."""
    if len(content) > LINKEDIN_MAX_POST_LENGTH:
        return {
            "success": False,
            "error": f"Content exceeds {LINKEDIN_MAX_POST_LENGTH} chars",
        }
    return _run_helper("linkedin_post", content)


def browser_screenshot(url: str) -> dict:
    """Take a screenshot of a URL via Node.js helper."""
    return _run_helper("screenshot", url)


# ── MCP JSON-RPC Server (stdio) ────────────────────────────────────────────

TOOLS = {
    "linkedin_post": {
        "description": "Post text content to LinkedIn",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "The text content to post on LinkedIn",
                }
            },
            "required": ["content"],
        },
    },
    "browser_screenshot": {
        "description": "Take a screenshot of a URL",
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "The URL to screenshot",
                }
            },
            "required": ["url"],
        },
    },
}


def handle_request(request: dict) -> dict:
    """Handle a single JSON-RPC request."""
    method = request.get("method", "")
    req_id = request.get("id")
    params = request.get("params", {})

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "browser-mcp", "version": "1.0.0"},
            },
        }

    if method == "notifications/initialized":
        return None  # No response needed for notifications

    if method == "tools/list":
        tools_list = [
            {"name": name, **spec} for name, spec in TOOLS.items()
        ]
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tools_list},
        }

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments", {})

        if tool_name == "linkedin_post":
            result = linkedin_post(arguments.get("content", ""))
            ref_id = "linkedin-" + datetime.now(timezone.utc).strftime("%H%M%S")
            log_action(
                "mcp_execute",
                "success" if result.get("success") else "failed",
                ref_id,
                f"linkedin_post: {result.get('message', result.get('error', ''))}",
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}]
                },
            }

        if tool_name == "browser_screenshot":
            result = browser_screenshot(arguments.get("url", ""))
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result)}]
                },
            }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Unknown method: {method}"},
    }


def run_stdio_server():
    """Run the MCP server reading JSON-RPC from stdin, writing to stdout."""
    logger.info("Browser MCP server started (stdio mode)")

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


# ── CLI Entry Point ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Browser MCP Server")
    parser.add_argument(
        "--login", action="store_true",
        help="Open browser for manual LinkedIn login",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Draft posts without submitting",
    )
    args = parser.parse_args()

    DRY_RUN = args.dry_run

    if args.login:
        result = _run_helper("login")
        print(json.dumps(result, indent=2))
    else:
        run_stdio_server()
