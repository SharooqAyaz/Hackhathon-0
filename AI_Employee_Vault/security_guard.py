"""Security Guard — Platinum Tier.

Scans vault files for accidental secret leakage before Git commits or
Syncthing/cloud sync.  Quarantines offending files and writes audit alerts.

## What it detects

Regex patterns covering:
  - Private key blocks (RSA, EC, OpenSSH)
  - AWS, GCP service-account credential material
  - Generic API key / secret / token assignments
  - OAuth tokens (GitHub, Slack, social media)
  - Database connection strings with embedded passwords
  - WhatsApp session data, banking credentials
  - Service-specific: Odoo, SMTP passwords

## Integration points

1. **Git pre-commit hook** (hooks/pre-commit) — blocks commits containing
   secrets.  Install once with ``security_guard.py --install-hook``.
2. **Pre-sync scan** — call ``pre_sync_scan()`` before ``git push`` or
   Syncthing flushes to catch secrets in synced dirs.
3. **Inbox watcher** — orchestrators call ``scan_file()`` on every new
   Inbox drop to quarantine before routing.

## False-positive suppression

A line containing ``# nosec`` or ``<!-- nosec -->`` is skipped.
Files under ``Skills/``, ``Briefings/``, or named ``*.example`` are
documentation and receive a relaxed pass (only key-block patterns apply).

Public API
----------
    scan_file(filepath)              -> list[Finding]
    scan_directory(dirpath, ...)     -> dict[Path, list[Finding]]
    quarantine_file(filepath, ...)   -> Path
    pre_sync_scan(vault_dir)         -> ScanReport
    check_staged_files()             -> ScanReport   (for pre-commit hook)

CLI
---
    python security_guard.py --scan [path]
    python security_guard.py --pre-commit
    python security_guard.py --install-hook
    python security_guard.py --report [--days N]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

# ── Patterns ─────────────────────────────────────────────────────────────────
#
# Each entry: label -> (compiled_regex, severity, description)
# severity: "critical" | "high" | "medium"
#
# Rules:
#  - Patterns must NOT false-positive on example values that include obvious
#    placeholder text: "your_key_here", "change_me", "<placeholder>", etc.
#  - Assignment context (=, :) is required for most patterns to avoid
#    matching prose descriptions.

_PLACEHOLDER = r"(?!your_|change_|example|placeholder|<|xxx|\$\{|REPLACE|TODO)"

_RAW: dict[str, tuple[str, str, str]] = {
    # ── Cryptographic material ────────────────────────────────────────────
    "private_key_block": (
        r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----",
        "critical",
        "Private key block found",
    ),
    "certificate_with_key": (
        r"-----BEGIN CERTIFICATE-----",
        "medium",
        "Certificate block (review if private key is bundled)",
    ),

    # ── Cloud providers ───────────────────────────────────────────────────
    "aws_access_key_id": (
        r"\bAKIA[0-9A-Z]{16}\b",
        "critical",
        "AWS Access Key ID",
    ),
    "aws_secret_access_key": (
        r"(?i)aws[_\-]?secret[_\-]?access[_\-]?key\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[A-Za-z0-9/+]{30,}",
        "critical",
        "AWS Secret Access Key assignment",
    ),
    "gcp_service_account": (
        r'"type"\s*:\s*"service_account"',
        "critical",
        "GCP service-account JSON credential block",
    ),

    # ── Generic key / secret / token assignments ─────────────────────────
    "api_key_assignment": (
        r"(?i)(?:api[_\-]?key|apikey|api[_\-]?secret)\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[A-Za-z0-9_\-\.+/]{20,}",
        "high",
        "API key assignment",
    ),
    "password_assignment": (
        r"(?i)(?:password|passwd|pwd)\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[^\s'\"\\]{8,}",
        "high",
        "Password assignment",
    ),
    "token_assignment": (
        r"(?i)(?:access[_\-]?token|auth[_\-]?token|secret[_\-]?key|client[_\-]?secret|refresh[_\-]?token|bearer[_\-]?token)\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[A-Za-z0-9_\-\.+/]{20,}",
        "high",
        "Auth/access token assignment",
    ),

    # ── OAuth / platform-specific tokens ─────────────────────────────────
    "github_token": (
        r"\b(?:ghp|ghs|gho|ghu|github_pat)_[A-Za-z0-9]{30,}\b",
        "critical",
        "GitHub personal access token",
    ),
    "slack_token": (
        r"\bxox[bpars]-[0-9]{10,12}-[0-9]{10,12}-[A-Za-z0-9]{20,}\b",
        "critical",
        "Slack OAuth token",
    ),
    "social_app_secret": (
        r"(?i)(?:consumer[_\-]?secret|app[_\-]?secret)\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[A-Za-z0-9_\-\.+/]{20,}",
        "high",
        "Social media app secret",
    ),

    # ── Database connection strings with embedded credentials ─────────────
    "database_url_with_creds": (
        r"(?i)(?:mysql|postgres(?:ql)?|mongodb(?:\+srv)?|redis|amqp|mssql)://[^:\s@]{2,}:[^@\s'\"\\]{4,}@",
        "critical",
        "Database URL with embedded credentials",
    ),

    # ── Session / browser credential artifacts ────────────────────────────
    "whatsapp_session": (
        r"(?i)(?:whatsapp[_\-]?session|wwebjs[_\-]?auth|wa[_\-]?creds\.json|WABrowserId\s*=)",
        "high",
        "WhatsApp session credential artifact",
    ),

    # ── Banking / payment ─────────────────────────────────────────────────
    "banking_creds": (
        r"(?i)(?:banking[_\-]?cred|bank[_\-]?password|bank[_\-]?api[_\-]?key|banking_creds\.json)",
        "critical",
        "Banking credential reference",
    ),

    # ── Service-specific ──────────────────────────────────────────────────
    "odoo_password": (
        r"(?i)odoo[_\-]?(?:password|db[_\-]?pass|api[_\-]?key)\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[^\s'\"\\]{8,}",
        "high",
        "Odoo credential assignment",
    ),
    "smtp_password": (
        r"(?i)smtp[_\-]?password\s*[=:]\s*" + _PLACEHOLDER + r"['\"]?[^\s'\"\\]{8,}",
        "high",
        "SMTP password assignment",
    ),
}

# Compile all patterns once at module load
SECRET_PATTERNS: dict[str, tuple[re.Pattern, str, str]] = {
    label: (re.compile(pattern, re.IGNORECASE | re.MULTILINE), severity, description)
    for label, (pattern, severity, description) in _RAW.items()
}

# Patterns active only for documentation-mode files (only the most severe)
_DOC_ONLY_LABELS = {"private_key_block", "aws_access_key_id", "github_token", "slack_token"}

# File extensions to scan (others are skipped)
SCAN_EXTENSIONS = {".md", ".txt", ".json", ".yaml", ".yml"}

# Paths (relative to vault root) that receive documentation-mode scanning
_DOC_PATHS = {"Skills", "Briefings"}

# Root-level documentation filenames (vault root .md files are docs, not data)
_DOC_FILENAMES = {
    "Company_Handbook.md", "README.md", "SYNC_SETUP.md",
    "Business_Goals.md", "Dashboard.md", "Dashboard_Daily_2026-02-15.md",
}

# Maximum file size to scan (bytes) — skip very large files to avoid hangs
MAX_SCAN_BYTES = 512 * 1024  # 512 KB

# ── Data types ────────────────────────────────────────────────────────────────

class Finding(NamedTuple):
    """A single secret-pattern match in a file."""
    label:       str    # pattern name
    severity:    str    # critical | high | medium
    description: str    # human-readable
    line_number: int    # 1-based
    line_text:   str    # the offending line (truncated at 120 chars)


@dataclass
class ScanReport:
    """Aggregate result of a multi-file security scan."""
    scanned:     int                      = 0
    clean:       int                      = 0
    findings:    dict[str, list[Finding]] = field(default_factory=dict)
    quarantined: list[str]               = field(default_factory=list)
    errors:      list[str]               = field(default_factory=list)

    @property
    def has_secrets(self) -> bool:
        return bool(self.findings)

    @property
    def total_findings(self) -> int:
        return sum(len(v) for v in self.findings.values())


# ── Core scanning ─────────────────────────────────────────────────────────────

def scan_file(filepath: Path, doc_mode: bool = False) -> list[Finding]:
    """Scan *filepath* for secret patterns.

    Args:
        filepath: File to scan.
        doc_mode: If True, only critical patterns apply (used for Skills/ etc.)

    Returns:
        List of :class:`Finding` objects (empty = clean).
    """
    try:
        size = filepath.stat().st_size
        if size > MAX_SCAN_BYTES:
            return []
        text = filepath.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    findings: list[Finding] = []
    active_labels = _DOC_ONLY_LABELS if doc_mode else set(SECRET_PATTERNS.keys())

    for i, line in enumerate(text.splitlines(), start=1):
        # Honour nosec suppression
        if "# nosec" in line or "<!-- nosec -->" in line:
            continue

        for label in active_labels:
            pattern, severity, description = SECRET_PATTERNS[label]
            if pattern.search(line):
                findings.append(Finding(
                    label=label,
                    severity=severity,
                    description=description,
                    line_number=i,
                    line_text=line[:120],
                ))

    return findings


def scan_directory(
    dirpath: Path,
    extensions: set[str] | None = None,
    exclude_dirs: set[str] | None = None,
) -> dict[Path, list[Finding]]:
    """Recursively scan *dirpath* for secret patterns.

    Args:
        dirpath:      Root directory to walk.
        extensions:   File extensions to check (default: SCAN_EXTENSIONS).
        exclude_dirs: Directory names to skip entirely.

    Returns:
        Mapping of file path → list of findings (only files with findings included).
    """
    if extensions is None:
        extensions = SCAN_EXTENSIONS
    if exclude_dirs is None:
        exclude_dirs = {
            ".venv", "__pycache__", "node_modules", ".git",
            "Quarantine", "state",
        }

    results: dict[Path, list[Finding]] = {}

    for root, dirs, files in os.walk(dirpath):
        root_path = Path(root)
        # Prune excluded dirs in-place
        dirs[:] = [d for d in dirs if d not in exclude_dirs]

        doc_mode = root_path.name in _DOC_PATHS

        for filename in files:
            # Vault-root documentation files get relaxed scanning
            if root_path == dirpath and filename in _DOC_FILENAMES:
                findings = scan_file(root_path / filename, doc_mode=True)
                if findings:
                    results[root_path / filename] = findings
                continue
            fp = root_path / filename
            if fp.suffix.lower() not in extensions:
                continue
            # Skip example files
            if fp.name.endswith(".example"):
                continue

            findings = scan_file(fp, doc_mode=doc_mode)
            if findings:
                results[fp] = findings

    return results


# ── Quarantine ────────────────────────────────────────────────────────────────

def quarantine_file(filepath: Path, findings: list[Finding], vault_dir: Path | None = None) -> Path:
    """Move *filepath* to ``Quarantine/`` and write an alert metadata file.

    Args:
        filepath:  The file containing secrets.
        findings:  List of findings that triggered quarantine.
        vault_dir: Vault root (auto-detected from filepath if None).

    Returns:
        Path of the quarantined file inside ``Quarantine/``.
    """
    # Lazy imports to avoid circular deps when used as a standalone script
    from config import QUARANTINE_DIR
    from logger import log_action

    QUARANTINE_DIR.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    quarantine_name = f"SECURITY_{ts}_{filepath.name}"
    quarantine_path = QUARANTINE_DIR / quarantine_name

    shutil.move(str(filepath), str(quarantine_path))

    # Write alert metadata file
    alert_lines = [
        f"# Security Alert — {filepath.name}\n\n",
        f"**Original path:** `{filepath}`  \n",
        f"**Quarantined at:** {ts}  \n",
        f"**Finding count:** {len(findings)}  \n\n",
        "## Findings\n\n",
        "| Line | Severity | Pattern | Description | Text |\n",
        "|------|----------|---------|-------------|------|\n",
    ]
    for f in findings:
        safe_text = f.line_text.replace("|", "\\|")
        alert_lines.append(
            f"| {f.line_number} | {f.severity} | `{f.label}` | {f.description} | `{safe_text}` |\n"
        )
    alert_lines += [
        "\n## Action Required\n\n",
        "1. Review the quarantined file to confirm whether this is a real secret.\n",
        "2. If real: rotate the credential immediately.\n",
        "3. Remove the secret from the file, then move the file back to its original location.\n",
        "4. If false positive: add `# nosec` to the offending line, then re-run the scan.\n",
    ]

    alert_path = QUARANTINE_DIR / f"{quarantine_name}.alert.md"
    alert_path.write_text("".join(alert_lines), encoding="utf-8")

    # Audit log entry
    severities = {f.severity for f in findings}
    top_severity = "critical" if "critical" in severities else "high" if "high" in severities else "medium"
    log_action(
        "security_quarantine",
        top_severity,
        filepath.stem,
        f"Quarantined {filepath.name}: {len(findings)} finding(s) — {', '.join(f.label for f in findings[:3])}",
        actor="security_guard",
    )

    return quarantine_path


# ── Pre-sync scan ─────────────────────────────────────────────────────────────

def pre_sync_scan(vault_dir: Path | None = None, quarantine: bool = True) -> ScanReport:
    """Scan all vault files that would be synced; quarantine any secrets found.

    This is the main gate before ``git push`` or a Syncthing flush.

    Args:
        vault_dir:  Root of the vault (default: directory containing this file).
        quarantine: Move offending files to ``Quarantine/`` (default True).
                    Set False for a dry-run report with no file moves.

    Returns:
        :class:`ScanReport` with counts and per-file findings.
    """
    if vault_dir is None:
        vault_dir = Path(__file__).resolve().parent

    report = ScanReport()
    all_findings = scan_directory(vault_dir)

    for fp, findings in all_findings.items():
        report.scanned += 1
        report.findings[str(fp)] = findings
        if quarantine:
            try:
                qpath = quarantine_file(fp, findings, vault_dir)
                report.quarantined.append(str(qpath))
            except Exception as exc:
                report.errors.append(f"Could not quarantine {fp}: {exc}")

    # Count clean files (approximate: walk again for total)
    total = sum(
        1
        for root, dirs, files in os.walk(vault_dir)
        for f in files
        if Path(f).suffix.lower() in SCAN_EXTENSIONS
        and not any(skip in root for skip in {".venv", "__pycache__", "node_modules", ".git", "Quarantine", "state"})
        and not f.endswith(".example")
    )
    report.scanned = total
    report.clean = total - len(all_findings)

    return report


# ── Pre-commit (git staged files) ─────────────────────────────────────────────

def check_staged_files() -> ScanReport:
    """Scan only Git-staged files.  Used by the pre-commit hook.

    Returns:
        :class:`ScanReport`.  If ``report.has_secrets`` is True, the caller
        should exit with a non-zero code to block the commit.
    """
    report = ScanReport()

    try:
        result = subprocess.run(
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        staged = [Path(p.strip()) for p in result.stdout.splitlines() if p.strip()]
    except Exception as exc:
        report.errors.append(f"git diff failed: {exc}")
        return report

    vault_dir = Path(__file__).resolve().parent
    doc_path_parts = _DOC_PATHS

    for rel_path in staged:
        fp = vault_dir / rel_path
        if not fp.exists() or fp.suffix.lower() not in SCAN_EXTENSIONS:
            continue
        if fp.name.endswith(".example"):
            continue

        doc_mode = (
            any(part in doc_path_parts for part in rel_path.parts)
            or fp.name in _DOC_FILENAMES
        )
        findings = scan_file(fp, doc_mode=doc_mode)
        report.scanned += 1
        if findings:
            report.findings[str(rel_path)] = findings
        else:
            report.clean += 1

    return report


# ── Hook installer ────────────────────────────────────────────────────────────

def install_pre_commit_hook(vault_dir: Path | None = None) -> None:
    """Write the pre-commit hook script to ``.git/hooks/pre-commit``.

    Safe to call multiple times — only writes if the hook doesn't already
    include a security_guard invocation.
    """
    if vault_dir is None:
        vault_dir = Path(__file__).resolve().parent

    hook_dir = vault_dir / ".git" / "hooks"
    hook_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hook_dir / "pre-commit"

    guard_marker = "security_guard.py"  # present in the hook body regardless of quoting

    if hook_path.exists() and guard_marker in hook_path.read_text(encoding="utf-8"):
        print(f"[security_guard] Pre-commit hook already installed at: {hook_path}")
        return

    existing = hook_path.read_text(encoding="utf-8") if hook_path.exists() else "#!/bin/bash\nset -e\n"

    addition = (
        "\n# ── Security Guard (AI Employee) ─────────────────────────────\n"
        "VAULT_DIR=\"$(git rev-parse --show-toplevel)\"\n"
        "PYTHON=\"$VAULT_DIR/.venv/Scripts/python.exe\"\n"
        "[ -f \"$PYTHON\" ] || PYTHON=python\n"
        "\"$PYTHON\" \"$VAULT_DIR/security_guard.py\" --pre-commit\n"
        "if [ $? -ne 0 ]; then\n"
        "  echo ''\n"
        "  echo 'COMMIT BLOCKED: security_guard found potential secrets.'\n"
        "  echo 'Review the output above and fix before committing.'\n"
        "  echo 'To suppress a false positive, add  # nosec  to the line.'\n"
        "  exit 1\n"
        "fi\n"
    )

    hook_path.write_text(existing + addition, encoding="utf-8")
    # Make executable on Unix
    try:
        hook_path.chmod(hook_path.stat().st_mode | 0o111)
    except OSError:
        pass  # Windows does not use file permissions for hooks

    print(f"[security_guard] Pre-commit hook installed at: {hook_path}")


# ── CLI ───────────────────────────────────────────────────────────────────────

def _print_report(report: ScanReport, label: str = "Scan") -> None:
    print(f"\n{'='*60}")
    print(f"Security Guard — {label}")
    print(f"  Scanned : {report.scanned} file(s)")
    print(f"  Clean   : {report.clean}")
    print(f"  Issues  : {len(report.findings)} file(s) with {report.total_findings} finding(s)")
    if report.quarantined:
        print(f"  Quarantined: {len(report.quarantined)} file(s)")
    print("=" * 60)

    if not report.findings:
        print("  [OK] No secrets detected.")
        return

    for file_path, findings in report.findings.items():
        print(f"\n  FILE: {file_path}")
        for f in findings:
            print(f"    [{f.severity.upper():8s}] line {f.line_number:4d} | {f.label} | {f.description}")
            print(f"             -> {f.line_text[:100]}")

    if report.errors:
        print("\n  ERRORS:")
        for e in report.errors:
            print(f"    {e}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="AI Employee Security Guard — secret scanner",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--scan",
        nargs="?",
        const=".",
        metavar="PATH",
        help="Scan a directory or file (default: vault root). Does NOT quarantine.",
    )
    group.add_argument(
        "--pre-sync",
        action="store_true",
        help="Pre-sync scan: scan all vault files and quarantine secrets.",
    )
    group.add_argument(
        "--pre-commit",
        action="store_true",
        help="Scan only git-staged files (used by pre-commit hook).",
    )
    group.add_argument(
        "--install-hook",
        action="store_true",
        help="Install the git pre-commit hook.",
    )

    args = parser.parse_args()
    vault_dir = Path(__file__).resolve().parent

    if args.install_hook:
        install_pre_commit_hook(vault_dir)
        return 0

    if args.pre_commit:
        report = check_staged_files()
        _print_report(report, "Pre-Commit Check (staged files)")
        return 1 if report.has_secrets else 0

    if args.pre_sync:
        report = pre_sync_scan(vault_dir, quarantine=True)
        _print_report(report, "Pre-Sync Scan (vault)")
        return 1 if report.has_secrets else 0

    # --scan [path]
    scan_target = Path(args.scan) if args.scan else vault_dir
    if scan_target.is_file():
        findings = scan_file(scan_target)
        if findings:
            fake_report = ScanReport(scanned=1, clean=0,
                                     findings={str(scan_target): findings})
            _print_report(fake_report, f"File scan: {scan_target.name}")
            return 1
        else:
            print(f"[security_guard] Clean: {scan_target.name}")
            return 0
    else:
        all_findings = scan_directory(scan_target)
        total = sum(
            1
            for root, dirs, files in os.walk(scan_target)
            for f in files
            if Path(f).suffix.lower() in SCAN_EXTENSIONS
        )
        report = ScanReport(
            scanned=total,
            clean=total - len(all_findings),
            findings={str(k): v for k, v in all_findings.items()},
        )
        _print_report(report, f"Directory scan: {scan_target}")
        return 1 if report.has_secrets else 0


if __name__ == "__main__":
    sys.exit(main())
