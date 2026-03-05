"""Health monitor for the Platinum-tier AI Employee cloud deployment.

Checks (in order):
  1. Process health  — PM2-managed processes must report 'online'
  2. Disk usage      — alert if > DISK_ALERT_THRESHOLD_PCT (default 80 %)
  3. Odoo API        — HTTP GET to the configured Odoo URL
  4. Gmail API       — TCP socket to oauth2.googleapis.com:443

On any failure:
  - Appends structured result to Logs/health_YYYY-MM-DD.json
  - Attempts a PM2 restart for any dead process
  - Sends a plain-text email alert via SMTP (credentials in .env.smtp)
  - Writes a Markdown summary to Updates/health.md for local-sync pickup

Designed to run every 5 minutes via cron:
  */5 * * * *  /path/to/.venv/bin/python /path/to/health_monitor.py \\
               >> /path/to/Logs/health_cron.log 2>&1

Manual usage:
  python health_monitor.py
  python health_monitor.py --no-email     # skip email even on failures
  python health_monitor.py --verbose      # show all checks, not just failures
  python health_monitor.py --check disk   # run a single check category
"""

import argparse
import json
import logging
import shutil
import smtplib
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.mime.text import MIMEText
from pathlib import Path
from typing import Optional

from config import (
    BASE_DIR,
    CLOUD_PROCESSES,
    DISK_ALERT_THRESHOLD_PCT,
    ENV_SMTP_FILE,
    LOGS_DIR,
    UPDATES_DIR,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("health_monitor")

# ── Data model ────────────────────────────────────────────────────────────────

STATUS_OK       = "ok"
STATUS_WARNING  = "warning"
STATUS_CRITICAL = "critical"


@dataclass
class CheckResult:
    name: str
    status: str          # ok | warning | critical
    message: str
    action_taken: str = ""


@dataclass
class HealthReport:
    timestamp: str
    checks: list[CheckResult] = field(default_factory=list)
    overall: str = STATUS_OK   # worst status across all checks

    def add(self, result: CheckResult) -> None:
        self.checks.append(result)
        if result.status == STATUS_CRITICAL:
            self.overall = STATUS_CRITICAL
        elif result.status == STATUS_WARNING and self.overall != STATUS_CRITICAL:
            self.overall = STATUS_WARNING

    @property
    def failures(self) -> list[CheckResult]:
        return [c for c in self.checks if c.status != STATUS_OK]

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp,
            "overall":   self.overall,
            "checks": [
                {
                    "name":         c.name,
                    "status":       c.status,
                    "message":      c.message,
                    "action_taken": c.action_taken,
                }
                for c in self.checks
            ],
        }


# ── SMTP config loader ────────────────────────────────────────────────────────

def _load_smtp_config() -> dict:
    """Load SMTP settings from .env.smtp (key=value format).

    Expected keys:
        SMTP_HOST      (default: smtp.gmail.com)
        SMTP_PORT      (default: 587)
        SMTP_USER
        SMTP_PASSWORD
        ALERT_EMAIL    (recipient)
    """
    config = {
        "SMTP_HOST":     "smtp.gmail.com",
        "SMTP_PORT":     "587",
        "SMTP_USER":     "",
        "SMTP_PASSWORD": "",
        "ALERT_EMAIL":   "",
    }
    if ENV_SMTP_FILE.exists():
        for line in ENV_SMTP_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            config[key.strip()] = val.strip()
    return config


# ── Individual checks ─────────────────────────────────────────────────────────

def check_processes() -> list[CheckResult]:
    """Verify PM2-managed processes are 'online'.  Attempt restart if not."""
    results: list[CheckResult] = []

    try:
        proc = subprocess.run(
            ["pm2", "jlist"],
            capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            return [CheckResult(
                name="pm2",
                status=STATUS_CRITICAL,
                message=f"pm2 jlist exited {proc.returncode}: {proc.stderr.strip()[:200]}",
            )]

        pm2_list: list[dict] = json.loads(proc.stdout)
        online_names = {
            p.get("name")
            for p in pm2_list
            if p.get("pm2_env", {}).get("status") == "online"
        }

        for process_name in CLOUD_PROCESSES:
            if process_name in online_names:
                results.append(CheckResult(
                    name=f"process:{process_name}",
                    status=STATUS_OK,
                    message=f"PM2 process '{process_name}' is online",
                ))
            else:
                # Attempt restart
                action = ""
                try:
                    subprocess.run(
                        ["pm2", "restart", process_name],
                        capture_output=True, timeout=15,
                    )
                    action = f"Attempted PM2 restart of '{process_name}'"
                    logger.warning("Restarted dead PM2 process: %s", process_name)
                except Exception as exc:
                    action = f"PM2 restart failed: {exc}"

                results.append(CheckResult(
                    name=f"process:{process_name}",
                    status=STATUS_CRITICAL,
                    message=f"PM2 process '{process_name}' is NOT online",
                    action_taken=action,
                ))

    except FileNotFoundError:
        # PM2 not installed (e.g., local dev machine) — skip silently
        results.append(CheckResult(
            name="pm2",
            status=STATUS_WARNING,
            message="pm2 binary not found — process check skipped (local dev?)",
        ))
    except (subprocess.TimeoutExpired, json.JSONDecodeError, Exception) as exc:
        results.append(CheckResult(
            name="pm2",
            status=STATUS_CRITICAL,
            message=f"PM2 check error: {exc}",
        ))

    return results


def check_disk() -> CheckResult:
    """Alert if disk usage of the vault base directory exceeds the threshold."""
    try:
        usage = shutil.disk_usage(BASE_DIR)
        pct = usage.used / usage.total * 100
        free_gb = usage.free / (1024 ** 3)

        if pct >= DISK_ALERT_THRESHOLD_PCT:
            return CheckResult(
                name="disk",
                status=STATUS_CRITICAL,
                message=(
                    f"Disk usage {pct:.1f}% >= threshold {DISK_ALERT_THRESHOLD_PCT}% "
                    f"({free_gb:.1f} GB free)"
                ),
            )
        elif pct >= DISK_ALERT_THRESHOLD_PCT * 0.9:   # warn at 90% of threshold
            return CheckResult(
                name="disk",
                status=STATUS_WARNING,
                message=f"Disk usage {pct:.1f}% approaching threshold ({free_gb:.1f} GB free)",
            )
        return CheckResult(
            name="disk",
            status=STATUS_OK,
            message=f"Disk usage {pct:.1f}% ({free_gb:.1f} GB free)",
        )
    except Exception as exc:
        return CheckResult(name="disk", status=STATUS_WARNING, message=f"Disk check error: {exc}")


def check_odoo() -> CheckResult:
    """HTTP GET to the Odoo base URL — any 2xx/3xx response is healthy."""
    env_file = BASE_DIR / ".env.odoo"
    odoo_url = ""

    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("ODOO_URL="):
                odoo_url = line.split("=", 1)[1].strip().rstrip("/")
                break

    if not odoo_url:
        return CheckResult(
            name="odoo_api",
            status=STATUS_WARNING,
            message="ODOO_URL not set in .env.odoo — Odoo check skipped",
        )

    try:
        req = urllib.request.Request(odoo_url, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            code = resp.getcode()
            return CheckResult(
                name="odoo_api",
                status=STATUS_OK,
                message=f"Odoo responded HTTP {code}",
            )
    except urllib.error.HTTPError as exc:
        # 4xx is still reachable; treat as ok for connectivity purposes
        if exc.code < 500:
            return CheckResult(
                name="odoo_api",
                status=STATUS_OK,
                message=f"Odoo reachable (HTTP {exc.code})",
            )
        return CheckResult(
            name="odoo_api",
            status=STATUS_CRITICAL,
            message=f"Odoo returned HTTP {exc.code}: {exc.reason}",
        )
    except Exception as exc:
        return CheckResult(
            name="odoo_api",
            status=STATUS_CRITICAL,
            message=f"Odoo unreachable: {exc}",
        )


def check_gmail() -> CheckResult:
    """TCP socket connection to Google OAuth endpoint (port 443)."""
    host = "oauth2.googleapis.com"
    port = 443
    try:
        with socket.create_connection((host, port), timeout=10):
            return CheckResult(
                name="gmail_api",
                status=STATUS_OK,
                message=f"Reached {host}:{port}",
            )
    except Exception as exc:
        return CheckResult(
            name="gmail_api",
            status=STATUS_CRITICAL,
            message=f"Cannot reach {host}:{port}: {exc}",
        )


# ── Logging ───────────────────────────────────────────────────────────────────

def _health_log_path() -> Path:
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return LOGS_DIR / f"health_{date_str}.json"


def write_health_log(report: HealthReport) -> None:
    """Append the health report to today's health log file."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    path = _health_log_path()

    existing: list[dict] = []
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    existing.append(report.to_dict())
    path.write_text(json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8")


def write_health_md(report: HealthReport) -> None:
    """Write a Markdown health summary to Updates/health.md for local sync."""
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    icon = {"ok": "OK", "warning": "WARN", "critical": "CRIT"}.get(report.overall, "?")

    lines = [
        f"# Health Status — {report.timestamp[:16].replace('T', ' ')} UTC",
        f"",
        f"**Overall: {icon} ({report.overall.upper()})**",
        f"",
        f"| Check | Status | Message | Action |",
        f"|-------|--------|---------|--------|",
    ]
    for c in report.checks:
        s_icon = {"ok": "OK", "warning": "WARN", "critical": "CRIT"}.get(c.status, c.status)
        lines.append(
            f"| {c.name} | {s_icon} | {c.message} | {c.action_taken or '—'} |"
        )

    lines += ["", f"_Generated by health_monitor.py at {report.timestamp}_"]
    (UPDATES_DIR / "health.md").write_text("\n".join(lines), encoding="utf-8")


# ── Email alerting ────────────────────────────────────────────────────────────

def send_alert_email(report: HealthReport, smtp_cfg: dict) -> bool:
    """Send a plain-text email alert for any failing checks.

    Returns True if email was sent successfully.
    """
    if not smtp_cfg.get("SMTP_USER") or not smtp_cfg.get("ALERT_EMAIL"):
        logger.warning("SMTP not configured — email alert suppressed")
        return False

    subject = f"[AI Employee] Health ALERT — {report.overall.upper()} ({report.timestamp[:10]})"

    body_lines = [
        f"AI Employee Health Alert",
        f"========================",
        f"Time:    {report.timestamp}",
        f"Overall: {report.overall.upper()}",
        f"",
        f"Failing checks:",
    ]
    for c in report.failures:
        body_lines.append(f"  [{c.status.upper()}] {c.name}: {c.message}")
        if c.action_taken:
            body_lines.append(f"         Action: {c.action_taken}")

    body_lines += [
        "",
        f"All checks ({len(report.checks)} total):",
    ]
    for c in report.checks:
        body_lines.append(f"  [{c.status.upper():8s}] {c.name}: {c.message}")

    body_lines += ["", "-- AI Employee Health Monitor"]

    msg = MIMEText("\n".join(body_lines))
    msg["Subject"] = subject
    msg["From"]    = smtp_cfg["SMTP_USER"]
    msg["To"]      = smtp_cfg["ALERT_EMAIL"]

    try:
        with smtplib.SMTP(smtp_cfg["SMTP_HOST"], int(smtp_cfg["SMTP_PORT"]), timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.login(smtp_cfg["SMTP_USER"], smtp_cfg["SMTP_PASSWORD"])
            server.sendmail(smtp_cfg["SMTP_USER"], [smtp_cfg["ALERT_EMAIL"]], msg.as_string())
        logger.info("Alert email sent to %s", smtp_cfg["ALERT_EMAIL"])
        return True
    except Exception as exc:
        logger.error("Failed to send alert email: %s", exc)
        return False


# ── Main entry point ──────────────────────────────────────────────────────────

def run_health_checks(
    checks: Optional[list[str]] = None,
    send_email: bool = True,
    verbose: bool = False,
) -> HealthReport:
    """Run all (or selected) health checks and produce a HealthReport.

    Args:
        checks:     Subset of check categories to run ('process','disk','odoo','gmail').
                    None means run all.
        send_email: Whether to send an email alert on failure.
        verbose:    Log every check result, not just failures.

    Returns:
        HealthReport with all results.
    """
    run_all = checks is None
    timestamp = datetime.now(timezone.utc).isoformat()
    report = HealthReport(timestamp=timestamp)

    # 1. Process checks
    if run_all or "process" in checks:
        for result in check_processes():
            report.add(result)
            _log_check(result, verbose)

    # 2. Disk check
    if run_all or "disk" in checks:
        result = check_disk()
        report.add(result)
        _log_check(result, verbose)

    # 3. Odoo check
    if run_all or "odoo" in checks:
        result = check_odoo()
        report.add(result)
        _log_check(result, verbose)

    # 4. Gmail check
    if run_all or "gmail" in checks:
        result = check_gmail()
        report.add(result)
        _log_check(result, verbose)

    # Always write the health log and summary
    write_health_log(report)
    write_health_md(report)

    # Send alert only if something is wrong
    if report.failures and send_email:
        smtp_cfg = _load_smtp_config()
        send_alert_email(report, smtp_cfg)

    logger.info(
        "[Health Monitor] Overall: %s — %d/%d checks passed",
        report.overall.upper(),
        len([c for c in report.checks if c.status == STATUS_OK]),
        len(report.checks),
    )
    return report


def _log_check(result: CheckResult, verbose: bool) -> None:
    if result.status == STATUS_OK:
        if verbose:
            logger.info("[OK]   %s — %s", result.name, result.message)
    elif result.status == STATUS_WARNING:
        logger.warning("[WARN] %s — %s", result.name, result.message)
    else:
        logger.error("[CRIT] %s — %s", result.name, result.message)
        if result.action_taken:
            logger.info("       Action: %s", result.action_taken)


# ── CLI ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="AI Employee Health Monitor — Platinum Tier"
    )
    parser.add_argument(
        "--check",
        choices=["process", "disk", "odoo", "gmail"],
        action="append",
        dest="checks",
        help="Run only this check category (repeatable; default: all)",
    )
    parser.add_argument(
        "--no-email", action="store_true",
        help="Skip email alert even if checks fail",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Log passing checks too (not just failures)",
    )
    args = parser.parse_args()

    report = run_health_checks(
        checks=args.checks,
        send_email=not args.no_email,
        verbose=args.verbose,
    )

    # Exit with non-zero code on any failure (useful for cron alerting)
    sys.exit(0 if report.overall == STATUS_OK else 1)
