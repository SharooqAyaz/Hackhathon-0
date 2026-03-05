"""Plan Generator — reads tasks from Needs_Action and produces plan files.

Plans are written to Plans/PLAN_<task_id>.md.
If any step requires approval, the plan is also copied to Pending_Approval/.
"""

import logging
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from config import (
    NEEDS_ACTION_DIR,
    PLANS_DIR,
    PENDING_APPROVAL_DIR,
    DONE_DIR,
)
from logger import log_action

logger = logging.getLogger(__name__)


def parse_frontmatter(filepath: Path) -> tuple[dict, str]:
    """Parse YAML frontmatter and body from a markdown file.

    Returns (frontmatter_dict, body_text). Returns ({}, full_text) if
    no valid frontmatter is found.
    """
    text = filepath.read_text(encoding="utf-8")

    if not text.startswith("---"):
        return {}, text

    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text

    fm_block = parts[1].strip()
    body = parts[2].strip()

    fm = {}
    for line in fm_block.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            fm[key.strip()] = value.strip().strip('"').strip("'")

    return fm, body


def generate_plan(task_path: Path) -> Path | None:
    """Read a task file and generate a plan via Claude CLI.

    Returns the plan file path, or None on failure.
    """
    fm, body = parse_frontmatter(task_path)

    task_id = fm.get("id", str(uuid.uuid4())[:8])
    source = fm.get("source", "unknown")
    status = fm.get("status", "")

    # Skip if already planned or done
    if status in ("planned", "done", "rejected"):
        logger.info("Skipping %s — status is '%s'", task_id, status)
        return None

    # Check if plan already exists
    plan_path = PLANS_DIR / f"PLAN_{task_id}.md"
    if plan_path.exists():
        logger.info("Plan already exists for %s, skipping", task_id)
        return plan_path

    # Build the prompt for Claude
    prompt = _build_plan_prompt(fm, body, source)

    # Invoke Claude CLI
    try:
        result = subprocess.run(
            ["claude", "--print", "--model", "sonnet", prompt],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(NEEDS_ACTION_DIR),
        )

        if result.returncode != 0:
            logger.error("Claude CLI failed: %s", result.stderr)
            log_action("plan_generated", "failed", task_id, result.stderr[:500])
            return None

        plan_body = result.stdout.strip()

    except FileNotFoundError:
        logger.error("Claude CLI not found. Is 'claude' in PATH?")
        log_action("plan_generated", "failed", task_id, "Claude CLI not found in PATH")
        return None
    except subprocess.TimeoutExpired:
        logger.error("Claude CLI timed out for task %s", task_id)
        log_action("plan_generated", "failed", task_id, "Claude CLI timed out")
        return None

    # Build the plan file
    timestamp = datetime.now(timezone.utc).isoformat()
    plan_content = (
        "---\n"
        f"task_id: {task_id}\n"
        f"source: {source}\n"
        f"created: {timestamp}\n"
        "status: planned\n"
        "---\n\n"
        f"{plan_body}\n"
    )

    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    plan_path.write_text(plan_content, encoding="utf-8")
    logger.info("Plan created: %s", plan_path.name)

    # Update the original task status to 'planned'
    _update_task_status(task_path, "planned")

    # Route: if plan contains REQUIRES_APPROVAL, copy to Pending_Approval
    requires_approval = "REQUIRES_APPROVAL" in plan_body
    if requires_approval:
        PENDING_APPROVAL_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plan_path, PENDING_APPROVAL_DIR / plan_path.name)
        logger.info("Plan requires approval — copied to Pending_Approval/")

    log_action(
        "plan_generated",
        "success",
        task_id,
        f"Plan created. Approval required: {requires_approval}",
    )

    return plan_path


def _build_plan_prompt(fm: dict, body: str, source: str) -> str:
    """Build the prompt sent to Claude CLI for plan generation."""
    subject = fm.get("subject", "")
    sender = fm.get("from", "")

    task_summary = ""
    if source == "gmail":
        task_summary = f"Email from {sender}: {subject}\n\n{body[:2000]}"
    elif source == "file_drop":
        original = fm.get("original_name", "unknown file")
        task_summary = f"File dropped: {original}\n\n{body[:2000]}"
    else:
        task_summary = body[:2000]

    return (
        "You are an AI planning assistant. Given the following task, "
        "generate an execution plan in markdown format.\n\n"
        "Rules:\n"
        "- List clear, numbered steps\n"
        "- Any step that involves sending an email, posting on social media, "
        "or any external/irreversible action MUST be tagged with: REQUIRES_APPROVAL\n"
        "- Include a Risk Notes section if there are potential issues\n"
        "- Start with a one-line Task Summary\n"
        "- Be concise but thorough\n\n"
        f"## Task\n\n{task_summary}"
    )


def _update_task_status(task_path: Path, new_status: str):
    """Update the status field in a task file's frontmatter."""
    text = task_path.read_text(encoding="utf-8")
    updated = re.sub(
        r"^status:\s*.*$",
        f"status: {new_status}",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    task_path.write_text(updated, encoding="utf-8")


def process_needs_action_file(filepath: Path) -> Path | None:
    """Entry point: given a file in Needs_Action/, generate its plan.

    Skips metadata files (*_metadata.md) — those are handled alongside
    their parent files.
    """
    if filepath.name.endswith("_metadata.md"):
        return None

    if not filepath.exists():
        return None

    return generate_plan(filepath)
