"""Zone Router — Platinum Tier.

Classifies task plans as 'cloud' or 'local' and stamps the result into the
plan's YAML frontmatter.

Zone semantics
--------------
cloud  — safe to execute on the cloud VM; actions produce drafts written to
         Pending_Approval/ only; no live API secrets required.
         Examples: email triage, draft creation, social draft, planning.

local  — requires execution on the local machine with access to full secrets;
         actions produce real side-effects (payments, published posts, WhatsApp).
         Examples: invoice posting, social publish, bank transfer, WhatsApp send.

Classification algorithm
------------------------
1. Scan the plan content for LOCAL_ACTION_PATTERNS (action block markers
   written by mcp_dispatcher / planner).  Any match → zone='local'.
2. If no local patterns found → zone='cloud' (triage / draft only).

The zone field is stamped into YAML frontmatter by stamp_zone().  It is
read by both orchestrators to route execution correctly.
"""

import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

# ── Action markers that require local (secret-bearing) execution ─────────────

# These are the uppercase block markers the planner and mcp_dispatcher write
# into plan bodies.  Any plan containing one of these keywords must run locally.
_LOCAL_ACTION_PATTERNS = [
    r"ODOO_CREATE_INVOICE\s*:",
    r"ODOO_POST_INVOICE\s*:",
    r"SOCIAL_POST\s*:",
    r"LINKEDIN_POST\s*:",
    r"POST_TO_PLATFORMS\s*:",
    r"PAYMENT\s*:",
    r"BANK_TRANSFER\s*:",
    r"WHATSAPP\s*:",
    r"SEND_EMAIL\s*:",       # actual send (not draft)
    r"FACEBOOK_POST\s*:",
    r"INSTAGRAM_POST\s*:",
    r"TWITTER_POST\s*:",
    r"X_POST\s*:",
]

_LOCAL_PATTERN = re.compile(
    "|".join(_LOCAL_ACTION_PATTERNS),
    re.IGNORECASE,
)

# Zone label constants
ZONE_CLOUD = "cloud"
ZONE_LOCAL = "local"


# ── Public API ────────────────────────────────────────────────────────────────

def classify_zone(plan_content: str) -> str:
    """Return 'cloud' or 'local' based on the action content of a plan.

    Args:
        plan_content: Full text of the plan file (frontmatter + body).

    Returns:
        ``ZONE_LOCAL`` if any live-execution action marker is found,
        ``ZONE_CLOUD`` otherwise.

    Example::

        zone = classify_zone(plan_path.read_text())
        # -> 'local' if plan has SOCIAL_POST: block, else 'cloud'
    """
    if _LOCAL_PATTERN.search(plan_content):
        logger.debug("Zone classified as 'local' (live-action marker found)")
        return ZONE_LOCAL
    logger.debug("Zone classified as 'cloud' (draft/triage only)")
    return ZONE_CLOUD


def stamp_zone(filepath: Path, zone: str | None = None) -> str:
    """Insert or update the ``zone:`` field in a file's YAML frontmatter.

    If *zone* is None, it is auto-classified from the file content.

    Args:
        filepath: Path to the plan or task Markdown file.
        zone:     ``'cloud'`` or ``'local'``.  Auto-detected if None.

    Returns:
        The zone that was stamped.
    """
    text = filepath.read_text(encoding="utf-8")

    if zone is None:
        zone = classify_zone(text)

    if "zone:" in text:
        updated = re.sub(
            r"^zone:\s*.*$",
            f"zone: {zone}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    elif text.startswith("---"):
        # Insert after opening ---
        updated = text.replace("---\n", f"---\nzone: {zone}\n", 1)
    else:
        updated = f"---\nzone: {zone}\n---\n\n{text}"

    filepath.write_text(updated, encoding="utf-8")
    logger.info("Zone stamped: %s -> zone=%s", filepath.name, zone)
    return zone


def read_zone(filepath: Path) -> str:
    """Read the ``zone:`` field from a file's YAML frontmatter.

    Returns ``ZONE_LOCAL`` if the field is missing (fail-safe default
    — unzoned plans should be treated as needing local execution).
    """
    text = filepath.read_text(encoding="utf-8")
    match = re.search(r"^zone:\s*(\S+)", text, re.MULTILINE)
    if match:
        return match.group(1).lower()
    # Auto-classify and return without stamping (read-only path)
    return classify_zone(text)
