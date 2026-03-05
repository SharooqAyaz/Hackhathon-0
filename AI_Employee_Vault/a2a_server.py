#!/usr/bin/env python3
"""
a2a_server.py — Agent-to-Agent (A2A) HTTP Signal Server

Phase 2 upgrade over the file-based Signals/ protocol. Provides real-time
HTTP signalling between cloud and local agents. The vault file system remains
the authoritative audit record; A2A accelerates delivery for urgent tasks.

Endpoints
---------
POST /signal          Send a signal (auth required)
GET  /health          Liveness check (no auth required)
GET  /pending         List unacknowledged signals (auth required)
POST /ack/<signal_id> Acknowledge a signal (auth required)

Authentication
--------------
All endpoints except /health require:
    Authorization: Bearer <A2A_API_KEY>

Configuration (from .env.a2a or environment)
--------------------------------------------
    A2A_API_KEY     Shared secret for Bearer auth (REQUIRED for live use)
    A2A_HOST        Bind address (default: 127.0.0.1)
    A2A_PORT        Listen port  (default: 5001)

Signal JSON schema (POST /signal body)
--------------------------------------
    {
      "task_id":      "abc12345",
      "type":         "handoff_ready",
      "source_agent": "cloud",
      "target_agent": "local",
      "priority":     "normal",   // "normal" | "urgent"
      "payload":      {}          // arbitrary extra data
    }

Usage
-----
    python a2a_server.py                   # start on 127.0.0.1:5001
    python a2a_server.py --host 0.0.0.0   # listen on all interfaces
    python a2a_server.py --port 5002       # custom port
    python a2a_server.py --debug           # Flask debug mode
    python a2a_server.py --test            # connectivity self-test

PM2 (cloud VM)
--------------
    pm2 start a2a_server.py --interpreter python3 --name a2a-server
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# ── Optional Flask import ─────────────────────────────────────────────────────
try:
    from flask import Flask, request, jsonify
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False

from config import SIGNALS_DIR, BASE_DIR
from logger import log_action

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("a2a_server")

ACTOR = "a2a_server"
VERSION = "1.0.0"

# ── Load .env.a2a ─────────────────────────────────────────────────────────────

_ENV_FILE = BASE_DIR / ".env.a2a"


def _load_env_file(path: Path = _ENV_FILE) -> None:
    """Read key=value pairs from .env.a2a into os.environ (no-op if absent)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()

A2A_API_KEY = os.environ.get("A2A_API_KEY", "")
A2A_HOST    = os.environ.get("A2A_HOST", "127.0.0.1")
A2A_PORT    = int(os.environ.get("A2A_PORT", "5001"))

if not A2A_API_KEY:
    logger.warning(
        "A2A_API_KEY is not set — server will reject all authenticated requests. "
        "Set A2A_API_KEY in .env.a2a or environment."
    )


# ── Signal helpers ────────────────────────────────────────────────────────────

def _signal_filename(signal_type: str, task_id: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"A2A_{ts}_{task_id}_{signal_type}.json"


def _write_signal_file(signal: dict) -> Path:
    """Persist a received signal to Signals/ as the audit record."""
    SIGNALS_DIR.mkdir(parents=True, exist_ok=True)
    fname = _signal_filename(signal.get("type", "signal"), signal.get("task_id", "unknown"))
    path  = SIGNALS_DIR / fname
    path.write_text(json.dumps(signal, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def _list_pending_signals() -> list[dict]:
    """Return all unacknowledged A2A signals from Signals/."""
    if not SIGNALS_DIR.exists():
        return []
    results = []
    for f in sorted(SIGNALS_DIR.glob("A2A_*.json")):
        if "_acked" in f.name:
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            data["_signal_file"] = f.name
            results.append(data)
        except Exception:
            pass
    return results


def _ack_signal(signal_id: str) -> bool:
    """Rename a signal file to mark it acknowledged. Returns True on success."""
    if not SIGNALS_DIR.exists():
        return False
    for f in SIGNALS_DIR.glob(f"A2A_*{signal_id}*.json"):
        if "_acked" in f.name:
            return True  # already acked
        acked_path = f.with_name(f.stem + "_acked.json")
        try:
            f.rename(acked_path)
            return True
        except OSError:
            pass
    return False


# ── Flask application ─────────────────────────────────────────────────────────

def create_app() -> "Flask":
    if not FLASK_AVAILABLE:
        raise RuntimeError(
            "Flask is not installed. Run: pip install flask\n"
            "Or add 'flask' to requirements.txt and reinstall."
        )

    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    # ── Auth decorator ────────────────────────────────────────────────────────

    def require_api_key(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            if not A2A_API_KEY:
                return jsonify({"error": "Server has no API key configured"}), 503
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or auth[7:] != A2A_API_KEY:
                logger.warning("[A2A] Unauthorized request from %s", request.remote_addr)
                return jsonify({"error": "Unauthorized — invalid or missing Bearer token"}), 401
            return f(*args, **kwargs)
        return decorated

    # ── GET /health ───────────────────────────────────────────────────────────

    @app.get("/health")
    def health():
        """Liveness check — no auth required."""
        return jsonify({
            "status":    "ok",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version":   VERSION,
            "vault":     str(BASE_DIR),
        })

    # ── POST /signal ──────────────────────────────────────────────────────────

    @app.post("/signal")
    @require_api_key
    def receive_signal():
        """Receive a signal from a remote agent, log it, return ACK."""
        body = request.get_json(silent=True)
        if not body or "task_id" not in body or "type" not in body:
            return jsonify({
                "error": "Missing required fields: task_id, type"
            }), 400

        task_id      = str(body["task_id"])
        signal_type  = str(body.get("type", "unknown"))
        source_agent = str(body.get("source_agent", "unknown"))
        target_agent = str(body.get("target_agent", "local"))
        priority     = str(body.get("priority", "normal"))
        payload      = body.get("payload", {})

        # Enrich the signal with server-side timestamp
        signal = {
            "task_id":      task_id,
            "type":         signal_type,
            "source_agent": source_agent,
            "target_agent": target_agent,
            "priority":     priority,
            "payload":      payload,
            "received_at":  datetime.now(timezone.utc).isoformat(),
        }

        # Persist to Signals/ — always, regardless of what the remote sent
        signal_path = _write_signal_file(signal)

        # Audit log
        log_action(
            f"a2a_{signal_type}",
            "success" if priority != "urgent" else "hitl_pending",
            task_id,
            f"[A2A] {signal_type} from {source_agent} → {target_agent}"
            + (f" [URGENT]" if priority == "urgent" else ""),
            actor=ACTOR,
        )
        logger.info(
            "[A2A] Signal received: type=%s task=%s from=%s priority=%s",
            signal_type, task_id, source_agent, priority,
        )

        return jsonify({
            "ack":       True,
            "signal_id": signal_path.stem,
            "logged":    True,
            "vault":     str(signal_path.relative_to(BASE_DIR)),
        }), 201

    # ── GET /pending ──────────────────────────────────────────────────────────

    @app.get("/pending")
    @require_api_key
    def list_pending():
        """List all unacknowledged A2A signals."""
        signals = _list_pending_signals()
        return jsonify({
            "count":   len(signals),
            "signals": signals,
        })

    # ── POST /ack/<signal_id> ─────────────────────────────────────────────────

    @app.post("/ack/<signal_id>")
    @require_api_key
    def acknowledge(signal_id: str):
        """Acknowledge a signal by its signal_id (stem of the file)."""
        if not signal_id or ".." in signal_id or "/" in signal_id:
            return jsonify({"error": "Invalid signal_id"}), 400

        ok = _ack_signal(signal_id)
        if ok:
            logger.info("[A2A] Signal acknowledged: %s", signal_id)
            log_action("a2a_ack", "success", signal_id,
                       f"Signal acknowledged: {signal_id}", actor=ACTOR)
            return jsonify({"acked": True, "signal_id": signal_id})
        else:
            return jsonify({"error": f"Signal not found: {signal_id}"}), 404

    # ── Error handlers ────────────────────────────────────────────────────────

    @app.errorhandler(404)
    def not_found(e):
        return jsonify({"error": "Not found"}), 404

    @app.errorhandler(405)
    def method_not_allowed(e):
        return jsonify({"error": "Method not allowed"}), 405

    @app.errorhandler(500)
    def internal_error(e):
        logger.error("[A2A] Internal server error: %s", e)
        return jsonify({"error": "Internal server error"}), 500

    return app


# ── Self-test ─────────────────────────────────────────────────────────────────

def run_self_test(host: str, port: int) -> int:
    """Send a test signal to the running server and verify the response."""
    import urllib.request
    import urllib.error

    base_url = f"http://{host}:{port}"
    print(f"A2A self-test against {base_url}")

    # Health check
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=5) as r:
            data = json.loads(r.read())
            print(f"  /health -> {data.get('status')} (version {data.get('version')})")
    except Exception as exc:
        print(f"  /health FAILED: {exc}")
        return 1

    # Send signal (requires API key)
    if not A2A_API_KEY:
        print("  /signal -> SKIPPED (A2A_API_KEY not set)")
        return 0

    payload = json.dumps({
        "task_id": "test_self_test",
        "type":    "health_check",
        "source_agent": "a2a_server_selftest",
        "target_agent": "local",
        "priority": "normal",
        "payload": {"note": "automated self-test"},
    }).encode("utf-8")

    req = urllib.request.Request(
        f"{base_url}/signal",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {A2A_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            data = json.loads(r.read())
            print(f"  /signal -> ack={data.get('ack')} id={data.get('signal_id', '')[:30]}...")
    except urllib.error.HTTPError as exc:
        print(f"  /signal FAILED: HTTP {exc.code} {exc.reason}")
        return 1
    except Exception as exc:
        print(f"  /signal FAILED: {exc}")
        return 1

    print("  Self-test PASSED")
    return 0


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="A2A HTTP Signal Server",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--host",  default=A2A_HOST, help=f"Bind address (default: {A2A_HOST})")
    parser.add_argument("--port",  default=A2A_PORT, type=int, help=f"Port (default: {A2A_PORT})")
    parser.add_argument("--debug", action="store_true", help="Flask debug mode")
    parser.add_argument("--test",  action="store_true", help="Run connectivity self-test and exit")
    args = parser.parse_args()

    if args.test:
        sys.exit(run_self_test(args.host, args.port))

    if not FLASK_AVAILABLE:
        print("ERROR: Flask is not installed. Run: pip install flask")
        sys.exit(1)

    app = create_app()

    logger.info("=" * 56)
    logger.info("A2A Signal Server v%s starting", VERSION)
    logger.info("Listening : http://%s:%d", args.host, args.port)
    logger.info("Vault     : %s", BASE_DIR)
    logger.info("Auth      : %s", "API key configured" if A2A_API_KEY else "WARNING: no API key")
    logger.info("=" * 56)

    log_action("a2a_server_start", "success", "startup",
               f"A2A server started on {args.host}:{args.port}", actor=ACTOR)

    app.run(
        host=args.host,
        port=args.port,
        debug=args.debug,
        use_reloader=False,   # PM2 handles restart
    )


if __name__ == "__main__":
    main()
