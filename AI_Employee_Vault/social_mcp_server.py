"""Social Media MCP Server — Gold Tier.

Unified Python MCP stdio server for Facebook, Instagram, and X (Twitter/X).
Uses direct REST calls (stdlib urllib) with manual OAuth 1.0a signing for X.

Tools exposed via MCP:
    facebook_post(message, image_url?)         → {success, post_id}
    instagram_post(caption, image_url)          → {success, media_id}
    x_post(text)                               → {success, tweet_id}
    post_to_platforms(platforms, text, image_url?) → {success, results}
    get_post_summary(platform, post_id)         → {success, metrics}

Credentials loaded from .env.social (or environment):
    FB_PAGE_ID, FB_ACCESS_TOKEN
    IG_USER_ID, IG_ACCESS_TOKEN
    X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET

ALL social posts REQUIRE human approval (HITL) before this server is called.
The orchestrator enforces HITL — this server only executes when explicitly invoked.

Usage:
    python social_mcp_server.py                # MCP stdio mode
    python social_mcp_server.py --test         # connectivity smoke-test
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import argparse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import SOCIAL_DIR, SOCIAL_SUMMARY_FILE
from logger import log_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger(__name__)

# ── Load .env.social ─────────────────────────────────────────────────────────

_ENV_FILE = Path(__file__).resolve().parent / ".env.social"


def _load_env_file():
    if not _ENV_FILE.exists():
        return
    for line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()

# Facebook / Instagram (Meta Graph API)
FB_PAGE_ID       = os.environ.get("FB_PAGE_ID", "")
FB_ACCESS_TOKEN  = os.environ.get("FB_ACCESS_TOKEN", "")
IG_USER_ID       = os.environ.get("IG_USER_ID", "")
IG_ACCESS_TOKEN  = os.environ.get("IG_ACCESS_TOKEN", "")
FB_GRAPH_VERSION = os.environ.get("FB_GRAPH_VERSION", "v19.0")
FB_GRAPH_BASE    = f"https://graph.facebook.com/{FB_GRAPH_VERSION}"

# X (Twitter)
X_API_KEY             = os.environ.get("X_API_KEY", "")
X_API_SECRET          = os.environ.get("X_API_SECRET", "")
X_ACCESS_TOKEN        = os.environ.get("X_ACCESS_TOKEN", "")
X_ACCESS_TOKEN_SECRET = os.environ.get("X_ACCESS_TOKEN_SECRET", "")
X_API_BASE            = "https://api.twitter.com"

X_MAX_CHARS = 280


# ── HTTP helpers ─────────────────────────────────────────────────────────────

def _http_get(url: str, params: dict | None = None, headers: dict | None = None) -> dict:
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} GET {url}: {body[:400]}") from exc


def _http_post(
    url: str,
    data: dict | None = None,
    json_body: bool = False,
    headers: dict | None = None,
) -> dict:
    if json_body:
        encoded = json.dumps(data or {}).encode("utf-8")
        content_type = "application/json"
    else:
        encoded = urllib.parse.urlencode(data or {}).encode("utf-8")
        content_type = "application/x-www-form-urlencoded"

    req_headers = {"Content-Type": content_type, **(headers or {})}
    req = urllib.request.Request(url, data=encoded, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code} POST {url}: {body[:400]}") from exc


# ── X OAuth 1.0a signing (stdlib only) ───────────────────────────────────────

def _x_oauth1_header(method: str, url: str, query_params: dict | None = None) -> str:
    """Build an OAuth 1.0a Authorization header for the X API.

    For JSON body requests (POST /2/tweets) the JSON body is NOT part of the
    OAuth signature (only form-encoded bodies are).  Pass any URL query
    parameters via ``query_params`` so they are included in the signature.
    """
    oauth_params = {
        "oauth_consumer_key":     X_API_KEY,
        "oauth_nonce":             uuid.uuid4().hex,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp":         str(int(time.time())),
        "oauth_token":             X_ACCESS_TOKEN,
        "oauth_version":           "1.0",
    }

    # Parameter string includes OAuth params + URL query params (NOT JSON body)
    all_params = {**oauth_params, **(query_params or {})}
    param_string = "&".join(
        f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(v), safe='')}"
        for k, v in sorted(all_params.items())
    )

    base_string = "&".join([
        urllib.parse.quote(method.upper(), safe=""),
        urllib.parse.quote(url, safe=""),
        urllib.parse.quote(param_string, safe=""),
    ])

    signing_key = (
        f"{urllib.parse.quote(X_API_SECRET, safe='')}"
        f"&{urllib.parse.quote(X_ACCESS_TOKEN_SECRET, safe='')}"
    )

    signature = base64.b64encode(
        hmac.new(
            signing_key.encode("ascii"),
            base_string.encode("ascii"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")

    oauth_params["oauth_signature"] = signature

    return "OAuth " + ", ".join(
        f'{urllib.parse.quote(k, safe="")}="{urllib.parse.quote(v, safe="")}"'
        for k, v in sorted(oauth_params.items())
    )


# ── Facebook ─────────────────────────────────────────────────────────────────

def facebook_post(message: str, image_url: str = "") -> dict:
    """Post text (optionally with image) to the configured Facebook Page."""
    if not FB_PAGE_ID or not FB_ACCESS_TOKEN:
        return {"success": False, "error": "FB_PAGE_ID or FB_ACCESS_TOKEN not configured",
                "platform": "facebook"}
    try:
        if image_url:
            endpoint = f"{FB_GRAPH_BASE}/{FB_PAGE_ID}/photos"
            data = {"url": image_url, "message": message, "access_token": FB_ACCESS_TOKEN}
        else:
            endpoint = f"{FB_GRAPH_BASE}/{FB_PAGE_ID}/feed"
            data = {"message": message, "access_token": FB_ACCESS_TOKEN}

        result = _http_post(endpoint, data=data)
        post_id = result.get("id", result.get("post_id", ""))
        log_action("social_facebook_post", "success", post_id, f"FB post: {message[:100]}")
        return {"success": True, "post_id": post_id, "platform": "facebook"}

    except Exception as exc:
        log_action("social_facebook_post", "failed", "unknown", str(exc))
        logger.error("facebook_post failed: %s", exc)
        return {"success": False, "error": str(exc), "platform": "facebook"}


def facebook_summary(post_id: str) -> dict:
    """Get engagement metrics for a Facebook post."""
    if not FB_ACCESS_TOKEN:
        return {"success": False, "error": "FB_ACCESS_TOKEN not configured", "platform": "facebook"}
    try:
        result = _http_get(
            f"{FB_GRAPH_BASE}/{post_id}",
            params={
                "fields": "id,message,likes.summary(true),comments.summary(true),shares",
                "access_token": FB_ACCESS_TOKEN,
            },
        )
        return {
            "success": True,
            "platform": "facebook",
            "post_id": post_id,
            "likes":    result.get("likes", {}).get("summary", {}).get("total_count", 0),
            "comments": result.get("comments", {}).get("summary", {}).get("total_count", 0),
            "shares":   result.get("shares", {}).get("count", 0),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc), "platform": "facebook"}


# ── Instagram ─────────────────────────────────────────────────────────────────

def instagram_post(caption: str, image_url: str) -> dict:
    """Two-step Instagram feed post: create media container, then publish."""
    if not IG_USER_ID or not IG_ACCESS_TOKEN:
        return {"success": False, "error": "IG_USER_ID or IG_ACCESS_TOKEN not configured",
                "platform": "instagram"}
    if not image_url:
        return {"success": False,
                "error": "Instagram feed posts require image_url (use FB for text-only)",
                "platform": "instagram"}
    try:
        # Step 1 — create container
        container = _http_post(
            f"{FB_GRAPH_BASE}/{IG_USER_ID}/media",
            data={"image_url": image_url, "caption": caption, "access_token": IG_ACCESS_TOKEN},
        )
        container_id = container["id"]

        # Step 2 — publish
        result = _http_post(
            f"{FB_GRAPH_BASE}/{IG_USER_ID}/media_publish",
            data={"creation_id": container_id, "access_token": IG_ACCESS_TOKEN},
        )
        media_id = result["id"]
        log_action("social_instagram_post", "success", media_id, f"IG post: {caption[:100]}")
        return {"success": True, "media_id": media_id, "platform": "instagram"}

    except Exception as exc:
        log_action("social_instagram_post", "failed", "unknown", str(exc))
        logger.error("instagram_post failed: %s", exc)
        return {"success": False, "error": str(exc), "platform": "instagram"}


def instagram_summary(media_id: str) -> dict:
    """Get engagement metrics for an Instagram media object."""
    if not IG_ACCESS_TOKEN:
        return {"success": False, "error": "IG_ACCESS_TOKEN not configured", "platform": "instagram"}
    try:
        result = _http_get(
            f"{FB_GRAPH_BASE}/{media_id}",
            params={
                "fields": "id,like_count,comments_count,media_type",
                "access_token": IG_ACCESS_TOKEN,
            },
        )
        return {
            "success":  True,
            "platform": "instagram",
            "media_id": media_id,
            "likes":    result.get("like_count", 0),
            "comments": result.get("comments_count", 0),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc), "platform": "instagram"}


# ── X (Twitter) ──────────────────────────────────────────────────────────────

def x_post(text: str) -> dict:
    """Post a tweet via X API v2 with OAuth 1.0a."""
    if not all([X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET]):
        return {"success": False, "error": "X API credentials not configured", "platform": "x"}

    if len(text) > X_MAX_CHARS:
        text = text[:X_MAX_CHARS - 1] + "…"

    url = f"{X_API_BASE}/2/tweets"
    auth_header = _x_oauth1_header("POST", url)   # JSON body NOT in signature

    try:
        result = _http_post(
            url,
            data={"text": text},
            json_body=True,
            headers={"Authorization": auth_header},
        )
        tweet_id = result.get("data", {}).get("id", "")
        log_action("social_x_post", "success", tweet_id, f"X post: {text[:100]}")
        return {
            "success": True,
            "tweet_id": tweet_id,
            "url": f"https://x.com/i/web/status/{tweet_id}",
            "platform": "x",
        }
    except Exception as exc:
        log_action("social_x_post", "failed", "unknown", str(exc))
        logger.error("x_post failed: %s", exc)
        return {"success": False, "error": str(exc), "platform": "x"}


def x_summary(tweet_id: str) -> dict:
    """Get public metrics for a tweet via X API v2."""
    if not all([X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET]):
        return {"success": False, "error": "X credentials not configured", "platform": "x"}

    url = f"{X_API_BASE}/2/tweets/{tweet_id}"
    query_params = {"tweet.fields": "public_metrics"}
    auth_header  = _x_oauth1_header("GET", url, query_params)

    try:
        result = _http_get(url, params=query_params, headers={"Authorization": auth_header})
        metrics = result.get("data", {}).get("public_metrics", {})
        return {
            "success":     True,
            "platform":    "x",
            "tweet_id":    tweet_id,
            "likes":       metrics.get("like_count", 0),
            "retweets":    metrics.get("retweet_count", 0),
            "replies":     metrics.get("reply_count", 0),
            "impressions": metrics.get("impression_count", 0),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc), "platform": "x"}


# ── Multi-platform convenience ────────────────────────────────────────────────

def post_to_platforms(platforms: list[str], text: str, image_url: str = "") -> dict:
    """Post to one or more platforms in sequence.

    platforms: list of 'facebook', 'instagram', 'x'
    """
    results = {}
    for platform in platforms:
        platform = platform.strip().lower()
        if platform == "facebook":
            results["facebook"] = facebook_post(text, image_url)
        elif platform == "instagram":
            results["instagram"] = instagram_post(text, image_url)
        elif platform in ("x", "twitter"):
            results["x"] = x_post(text)
        else:
            results[platform] = {"success": False, "error": f"Unknown platform: {platform}"}

    all_ok = all(r.get("success") for r in results.values())
    log_action(
        "social_post_multi", "success" if all_ok else "partial",
        "multi", f"Platforms: {list(results.keys())}",
    )
    return {"success": all_ok, "results": results}


def get_post_summary(platform: str, post_id: str) -> dict:
    """Fetch engagement metrics for a post on the given platform."""
    platform = platform.strip().lower()
    if platform == "facebook":
        return facebook_summary(post_id)
    elif platform == "instagram":
        return instagram_summary(post_id)
    elif platform in ("x", "twitter"):
        return x_summary(post_id)
    return {"success": False, "error": f"Unknown platform: {platform}"}


# ── Weekly summary writer ─────────────────────────────────────────────────────

def generate_weekly_summary(post_ids: dict | None = None) -> Path:
    """Build / refresh Social/Social_Summary.md with latest metrics.

    post_ids: {platform: [list of post ids]} to fetch metrics for.
    If omitted, just writes a header-only refresh.
    """
    SOCIAL_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat()
    week      = datetime.now(timezone.utc).strftime("Week of %B %d, %Y")

    lines = [
        f"# Social Media Weekly Summary — {week}",
        f"\n_Generated: {timestamp}_\n",
        "## Engagement Metrics\n",
    ]

    if post_ids:
        for platform, ids in post_ids.items():
            lines.append(f"### {platform.capitalize()}\n")
            lines.append("| Post ID | Likes | Comments | Shares / RT / Impressions |")
            lines.append("|---------|-------|----------|---------------------------|")
            for pid in ids:
                metrics = get_post_summary(platform, pid)
                if metrics.get("success"):
                    extra = (
                        metrics.get("shares", "")
                        or metrics.get("retweets", "")
                        or metrics.get("impressions", "")
                        or "—"
                    )
                    lines.append(
                        f"| {pid} | {metrics.get('likes', 0)} "
                        f"| {metrics.get('comments', 0)} | {extra} |"
                    )
                else:
                    lines.append(f"| {pid} | error | — | {metrics.get('error', '')} |")
            lines.append("")
    else:
        lines.append("_No post IDs provided — run with post_ids to fetch metrics._\n")

    content = "\n".join(lines)
    SOCIAL_SUMMARY_FILE.write_text(content, encoding="utf-8")
    log_action("social_weekly_summary", "success", "weekly", f"Written to {SOCIAL_SUMMARY_FILE.name}")
    return SOCIAL_SUMMARY_FILE


# ── MCP JSON-RPC server ───────────────────────────────────────────────────────

TOOLS = {
    "facebook_post": {
        "description": "Post text (optionally with image) to the configured Facebook Page. Requires prior HITL approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message":   {"type": "string", "description": "Post text"},
                "image_url": {"type": "string", "description": "Public image URL (optional)"},
            },
            "required": ["message"],
        },
    },
    "instagram_post": {
        "description": "Post to Instagram feed (image required). Requires prior HITL approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "caption":   {"type": "string"},
                "image_url": {"type": "string", "description": "Publicly accessible image URL"},
            },
            "required": ["caption", "image_url"],
        },
    },
    "x_post": {
        "description": f"Post a tweet (max {X_MAX_CHARS} chars). Requires prior HITL approval.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    "post_to_platforms": {
        "description": "Post to multiple platforms in one call. Requires prior HITL approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platforms": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["facebook", "instagram", "x"]},
                    "description": "Target platforms",
                },
                "text":      {"type": "string"},
                "image_url": {"type": "string"},
            },
            "required": ["platforms", "text"],
        },
    },
    "get_post_summary": {
        "description": "Fetch engagement metrics for a post (likes, comments, shares/impressions).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["facebook", "instagram", "x"]},
                "post_id":  {"type": "string"},
            },
            "required": ["platform", "post_id"],
        },
    },
}


def handle_request(request: dict) -> dict | None:
    method = request.get("method", "")
    req_id = request.get("id")
    params = request.get("params", {})

    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "social-mcp", "version": "1.0.0"},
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
        args = params.get("arguments", {})

        if tool_name == "facebook_post":
            result = facebook_post(args.get("message", ""), args.get("image_url", ""))
        elif tool_name == "instagram_post":
            result = instagram_post(args.get("caption", ""), args.get("image_url", ""))
        elif tool_name == "x_post":
            result = x_post(args.get("text", ""))
        elif tool_name == "post_to_platforms":
            result = post_to_platforms(
                args.get("platforms", []), args.get("text", ""), args.get("image_url", "")
            )
        elif tool_name == "get_post_summary":
            result = get_post_summary(args.get("platform", ""), args.get("post_id", ""))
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
    logger.info("Social MCP server started (stdio mode)")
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


# ── CLI entry-point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Social Media MCP Server")
    parser.add_argument("--test", action="store_true",
                        help="Verify credentials are configured and exit")
    args = parser.parse_args()

    if args.test:
        def _ok(v): return "OK" if v else "MISSING"
        print("Social MCP credential check:")
        print(f"  Facebook  - PAGE_ID: {_ok(FB_PAGE_ID)} | TOKEN: {_ok(FB_ACCESS_TOKEN)}")
        print(f"  Instagram - USER_ID: {_ok(IG_USER_ID)} | TOKEN: {_ok(IG_ACCESS_TOKEN)}")
        print(f"  X         - API_KEY: {_ok(X_API_KEY)} | ACCESS_TOKEN: {_ok(X_ACCESS_TOKEN)}")
        credentials = {
            "FB_PAGE_ID": FB_PAGE_ID, "FB_ACCESS_TOKEN": FB_ACCESS_TOKEN,
            "IG_USER_ID": IG_USER_ID, "IG_ACCESS_TOKEN": IG_ACCESS_TOKEN,
            "X_API_KEY": X_API_KEY, "X_API_SECRET": X_API_SECRET,
            "X_ACCESS_TOKEN": X_ACCESS_TOKEN,
            "X_ACCESS_TOKEN_SECRET": X_ACCESS_TOKEN_SECRET,
        }
        placeholder_prefix = "YOUR_"
        missing = [
            k for k, v in credentials.items()
            if not v or v.startswith(placeholder_prefix)
        ]
        if missing:
            print(f"\n  Not yet configured: {missing}")
            print("  Edit .env.social and replace placeholder values.")
        else:
            print("\n  All credentials filled in.")
    else:
        run_stdio_server()
