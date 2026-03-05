"""Create a LinkedIn post task for the orchestrator to process.

This places a task in Needs_Action/ that triggers plan generation.
The plan will include a REQUIRES_APPROVAL step, routing it to
Pending_Approval/ for human review.

Usage:
    python create_linkedin_task.py "topic or prompt for the post"
    python create_linkedin_task.py  # uses a default business growth topic
"""

import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import NEEDS_ACTION_DIR, ensure_directories
from logger import log_action


def create_linkedin_task(topic: str = "") -> Path:
    """Create a LinkedIn post task file in Needs_Action/."""
    ensure_directories()

    if not topic:
        topic = "Share a professional insight about leveraging AI tools for business productivity and growth."

    task_id = str(uuid4())[:8]
    timestamp = datetime.now(timezone.utc).isoformat()

    content = (
        "---\n"
        f"id: {task_id}\n"
        "source: manual\n"
        f"timestamp: {timestamp}\n"
        "status: new\n"
        "task_type: linkedin_post\n"
        "---\n"
        "\n"
        "# LinkedIn Post Request\n\n"
        f"Generate a LinkedIn business post about the following topic:\n\n"
        f"{topic}\n\n"
        "Requirements:\n"
        "- Professional tone\n"
        "- Under 3000 characters\n"
        "- Include a call to action\n"
        "- Optimized for engagement\n"
    )

    task_path = NEEDS_ACTION_DIR / f"{task_id}.md"
    task_path.write_text(content, encoding="utf-8")

    log_action("linkedin_post", "success", task_id, f"LinkedIn post task created: {topic[:80]}")
    print(f"LinkedIn post task created: {task_path}")
    print(f"Task ID: {task_id}")
    print(f"Topic: {topic}")
    print()
    print("Next steps:")
    print("  1. Orchestrator will generate a plan with the post content")
    print("  2. Plan will appear in Pending_Approval/")
    print("  3. Review and move to Approved/ to publish")

    return task_path


if __name__ == "__main__":
    topic = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else ""
    create_linkedin_task(topic)
