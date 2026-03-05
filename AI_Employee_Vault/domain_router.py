"""Domain Router — Gold Tier Agent Skill.

Classifies task files in Needs_Action/ as 'personal', 'business', or 'cross'
using Claude CLI, then routes them to the appropriate domain subfolder:

  - personal  → Personal/Needs_Action/
  - business  → Business/Needs_Action/
  - cross     → Business/Needs_Action/ + HITL review file in Pending_Approval/

Called by orchestrator.NeedsActionHandler before plan generation.
"""

import logging
import re
import subprocess
from pathlib import Path

from config import (
    PENDING_APPROVAL_DIR,
    PERSONAL_NEEDS_ACTION_DIR,
    BUSINESS_NEEDS_ACTION_DIR,
)
from logger import log_action
from zone_router import stamp_zone

logger = logging.getLogger(__name__)

# ── Prompt ───────────────────────────────────────────────────────────────────

_CLASSIFY_PROMPT = """\
You are a task classifier for an AI Employee system.

Classify the following task as exactly one of:
  personal  — personal life, personal finances, personal emails, personal scheduling
  business  — business operations, invoices, professional social media, client interactions, Odoo
  cross     — involves both personal and business (e.g. personal bank paying a business invoice)

Rules:
- Output ONLY one word: personal, business, or cross
- If in doubt, output: cross

## Task Content:
{content}"""


# ── Public API ───────────────────────────────────────────────────────────────

def route_file(filepath: Path) -> Path:
    """Classify and route a task file to the correct domain subfolder.

    Adds a ``domain:`` field to the file's YAML frontmatter, moves the file,
    and returns the new path.  Cross-domain files also get a HITL review
    request written to Pending_Approval/.
    """
    task_id = filepath.stem
    domain = _classify(filepath)
    logger.info("Task %s classified as: %s", task_id, domain)

    # Determine destination directory
    if domain == "personal":
        dest_dir = PERSONAL_NEEDS_ACTION_DIR
    else:
        dest_dir = BUSINESS_NEEDS_ACTION_DIR
        if domain == "cross":
            _create_hitl_review(filepath, task_id)

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filepath.name

    # Stamp domain and zone into frontmatter before moving
    _stamp_domain(filepath, domain)
    zone = stamp_zone(filepath)  # auto-classifies from content

    filepath.rename(dest)
    logger.info("Routed %s -> %s/ (domain=%s zone=%s)", filepath.name, dest_dir.name, domain, zone)
    log_action("domain_router", "success", task_id,
               f"domain={domain} zone={zone} -> {dest_dir.name}/")
    return dest


# ── Internals ────────────────────────────────────────────────────────────────

def _classify(filepath: Path) -> str:
    """Call Claude CLI to determine the task domain."""
    from planner import parse_frontmatter  # local import to avoid circular deps

    fm, body = parse_frontmatter(filepath)
    content = (
        f"Source: {fm.get('source', 'unknown')}\n"
        f"Subject: {fm.get('subject', '')}\n\n"
        f"{body[:1500]}"
    )
    prompt = _CLASSIFY_PROMPT.format(content=content)

    try:
        result = subprocess.run(
            ["claude", "--print", "--model", "sonnet", prompt],
            capture_output=True,
            text=True,
            timeout=45,
            cwd=str(filepath.parent),
        )
        if result.returncode != 0:
            logger.warning("Domain classification failed, defaulting to 'cross': %s", result.stderr[:200])
            return "cross"

        raw = result.stdout.strip().lower()
        # Extract first word in case Claude adds extra text
        match = re.search(r"\b(personal|business|cross)\b", raw)
        if not match:
            logger.warning("Unexpected classification output '%s', defaulting to 'cross'", raw[:80])
            return "cross"
        return match.group(1)

    except FileNotFoundError:
        logger.error("Claude CLI not found — defaulting to 'cross'")
        return "cross"
    except subprocess.TimeoutExpired:
        logger.warning("Domain classification timed out — defaulting to 'cross'")
        return "cross"
    except Exception as exc:
        logger.error("Domain classification error: %s", exc)
        return "cross"


def _stamp_domain(filepath: Path, domain: str) -> None:
    """Insert ``domain: <value>`` into the file's YAML frontmatter."""
    text = filepath.read_text(encoding="utf-8")
    if "domain:" in text:
        # Overwrite existing domain field
        text = re.sub(r"^domain:\s*.*$", f"domain: {domain}", text, count=1, flags=re.MULTILINE)
    elif text.startswith("---"):
        # Insert after the opening ---
        text = text.replace("---\n", f"---\ndomain: {domain}\n", 1)
    else:
        # No frontmatter — prepend one
        text = f"---\ndomain: {domain}\n---\n\n{text}"
    filepath.write_text(text, encoding="utf-8")


def _create_hitl_review(filepath: Path, task_id: str) -> None:
    """Write a HITL domain-review request to Pending_Approval/."""
    PENDING_APPROVAL_DIR.mkdir(parents=True, exist_ok=True)
    review_content = (
        "---\n"
        "type: domain_review\n"
        f"task_id: {task_id}\n"
        "domain_detected: cross\n"
        "suggested_routing: business\n"
        "status: pending\n"
        "reason: Cross-domain task requires human confirmation of routing\n"
        "---\n\n"
        f"# Domain Review Required — Task `{task_id}`\n\n"
        f"This task touches **both personal and business** concerns.\n\n"
        f"**Auto-routed to:** `Business/Needs_Action/` (default)\n\n"
        "## Action\n"
        "- Approve default routing: move this file to `Approved/`\n"
        "- Override to personal: edit `suggested_routing: personal` then move to `Approved/`\n"
    )
    review_path = PENDING_APPROVAL_DIR / f"DOMAIN_REVIEW_{task_id}.md"
    review_path.write_text(review_content, encoding="utf-8")
    logger.info("Cross-domain HITL review created: %s", review_path.name)
    log_action("domain_router", "hitl_flagged", task_id, "Cross-domain task flagged for review")
