"""Shared configuration and path constants for the Gold/Platinum-tier AI Employee."""

from pathlib import Path

# ── Base Paths ──────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent

INBOX_DIR = BASE_DIR / "Inbox"
NEEDS_ACTION_DIR = BASE_DIR / "Needs_Action"
PLANS_DIR = BASE_DIR / "Plans"
PENDING_APPROVAL_DIR = BASE_DIR / "Pending_Approval"
APPROVED_DIR = BASE_DIR / "Approved"
DONE_DIR = BASE_DIR / "Done"
LOGS_DIR = BASE_DIR / "Logs"
QUEUED_DIR = BASE_DIR / "Queued"          # Deferred actions (API temporarily down)
QUARANTINE_DIR = BASE_DIR / "Quarantine"  # Failed plans needing human review
SKILLS_DIR = BASE_DIR / "Skills"
STATE_DIR = BASE_DIR / "state"

# ── Gold Tier: Domain-Specific Paths ────────────────────────────────────────
PERSONAL_DIR = BASE_DIR / "Personal"
BUSINESS_DIR = BASE_DIR / "Business"
PERSONAL_NEEDS_ACTION_DIR = PERSONAL_DIR / "Needs_Action"
BUSINESS_NEEDS_ACTION_DIR = BUSINESS_DIR / "Needs_Action"

# ── Gold Tier: Accounting ────────────────────────────────────────────────────
ACCOUNTING_DIR = BASE_DIR / "Accounting"
ACCOUNTING_CURRENT_MONTH = ACCOUNTING_DIR / "Current_Month.md"

# ── Gold Tier: Social Media ───────────────────────────────────────────────────
SOCIAL_DIR = BASE_DIR / "Social"
SOCIAL_SUMMARY_FILE = SOCIAL_DIR / "Social_Summary.md"

# ── Gold Tier: CEO Briefing & Audit ──────────────────────────────────────────
BRIEFINGS_DIR = BASE_DIR / "Briefings"
BRIEFINGS_TEMPLATE = BRIEFINGS_DIR / "Template.md"
BUSINESS_GOALS_FILE = BASE_DIR / "Business_Goals.md"

# ── State Sub-Paths ─────────────────────────────────────────────────────────
GMAIL_PROCESSED_FILE = STATE_DIR / "gmail_processed.json"
BROWSER_PROFILE_DIR = STATE_DIR / "browser_profile"
CREDENTIALS_DIR = STATE_DIR / "credentials"
GMAIL_CLIENT_SECRET = CREDENTIALS_DIR / "client_secret.json"
GMAIL_TOKEN_FILE = CREDENTIALS_DIR / "token.json"

# ── Dashboard ───────────────────────────────────────────────────────────────
DASHBOARD_FILE = BASE_DIR / "Dashboard.md"

# ── Platinum Tier: Cloud sync ────────────────────────────────────────────────
UPDATES_DIR = BASE_DIR / "Updates"          # Cloud-to-local sync staging area

# ── Security (Step 4) ────────────────────────────────────────────────────────
# Cloud MUST only run in dry-run / draft mode — set to True on cloud VM.
# Local sets this to False.  orchestrator_cloud.py enforces this at startup.
CLOUD_DRY_RUN: bool = True

# ── Platinum Tier: Delegation (Step 3) ───────────────────────────────────────
IN_PROGRESS_DIR       = BASE_DIR / "In_Progress"       # Claimed tasks (atomic lock)
IN_PROGRESS_CLOUD_DIR = IN_PROGRESS_DIR / "cloud"      # Claimed by cloud agent
IN_PROGRESS_LOCAL_DIR = IN_PROGRESS_DIR / "local"      # Claimed by local agent
SIGNALS_DIR           = BASE_DIR / "Signals"           # Lightweight inter-agent signals

# Domain-scoped subdirs for Plans and Pending_Approval
PLANS_PERSONAL_DIR            = PLANS_DIR / "personal"
PLANS_BUSINESS_DIR            = PLANS_DIR / "business"
PENDING_APPROVAL_PERSONAL_DIR = PENDING_APPROVAL_DIR / "personal"
PENDING_APPROVAL_BUSINESS_DIR = PENDING_APPROVAL_DIR / "business"

# ── Platinum Tier: Health monitoring ─────────────────────────────────────────
HEALTH_CHECK_INTERVAL_MINUTES = 5           # cron frequency (informational)
CLOUD_PROCESSES = ["orchestrator", "gmail_watcher"]  # PM2 names to monitor
DISK_ALERT_THRESHOLD_PCT = 80               # alert when disk usage exceeds this
ENV_SMTP_FILE = BASE_DIR / ".env.smtp"      # SMTP credentials for email alerts

# ── Gmail Settings ──────────────────────────────────────────────────────────
GMAIL_POLL_INTERVAL_SECONDS = 60
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
GMAIL_MAX_RESULTS = 10
GMAIL_LABEL = "INBOX"

# ── LinkedIn Settings ──────────────────────────────────────────────────────
LINKEDIN_MAX_POST_LENGTH = 3000

# ── Orchestrator Settings ──────────────────────────────────────────────────
ORCHESTRATOR_SCAN_INTERVAL_SECONDS = 2
MAX_MCP_RETRIES = 3

# ── Audit Logging ──────────────────────────────────────────────────────────
LOG_RETENTION_DAYS = 90   # delete log files older than this at startup

# ── All managed directories (for startup creation) ─────────────────────────
ALL_DIRS = [
    INBOX_DIR,
    NEEDS_ACTION_DIR,
    PLANS_DIR,
    PENDING_APPROVAL_DIR,
    APPROVED_DIR,
    DONE_DIR,
    LOGS_DIR,
    SKILLS_DIR,
    STATE_DIR,
    BROWSER_PROFILE_DIR,
    CREDENTIALS_DIR,
    PERSONAL_DIR,
    PERSONAL_NEEDS_ACTION_DIR,
    BUSINESS_DIR,
    BUSINESS_NEEDS_ACTION_DIR,
    ACCOUNTING_DIR,
    SOCIAL_DIR,
    BRIEFINGS_DIR,
    QUEUED_DIR,
    QUARANTINE_DIR,
    UPDATES_DIR,
    # Delegation (Step 3)
    IN_PROGRESS_DIR,
    IN_PROGRESS_CLOUD_DIR,
    IN_PROGRESS_LOCAL_DIR,
    SIGNALS_DIR,
    PLANS_PERSONAL_DIR,
    PLANS_BUSINESS_DIR,
    PENDING_APPROVAL_PERSONAL_DIR,
    PENDING_APPROVAL_BUSINESS_DIR,
]


def ensure_directories():
    """Create all required directories if they don't exist."""
    for d in ALL_DIRS:
        d.mkdir(parents=True, exist_ok=True)
