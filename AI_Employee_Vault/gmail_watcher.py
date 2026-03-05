"""Gmail Watcher — polls Gmail for unread messages and creates task files.

Each unread email becomes a markdown file in Needs_Action/ with YAML
frontmatter. Duplicate detection via state/gmail_processed.json.
"""

import json
import logging
import uuid
import base64
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from config import (
    GMAIL_TOKEN_FILE,
    GMAIL_CLIENT_SECRET,
    GMAIL_SCOPES,
    GMAIL_PROCESSED_FILE,
    GMAIL_MAX_RESULTS,
    GMAIL_LABEL,
    NEEDS_ACTION_DIR,
    STATE_DIR,
)
from logger import log_action

logger = logging.getLogger(__name__)


class GmailWatcher:
    def __init__(self):
        self._service = None
        self._processed_ids: set[str] = set()
        self._load_processed()

    # ── Authentication ──────────────────────────────────────────────────

    def _get_credentials(self) -> Credentials | None:
        """Load or refresh Gmail OAuth credentials."""
        if not GMAIL_TOKEN_FILE.exists():
            logger.warning(
                "Gmail token not found at %s. Run setup_gmail.py first.",
                GMAIL_TOKEN_FILE,
            )
            return None

        creds = Credentials.from_authorized_user_file(
            str(GMAIL_TOKEN_FILE), GMAIL_SCOPES
        )

        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            GMAIL_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

        return creds

    def _get_service(self):
        """Build or return cached Gmail API service."""
        if self._service is not None:
            return self._service

        creds = self._get_credentials()
        if creds is None:
            return None

        self._service = build("gmail", "v1", credentials=creds)
        return self._service

    # ── Dedup Tracking ──────────────────────────────────────────────────

    def _load_processed(self):
        """Load the set of already-processed Gmail message IDs."""
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        if GMAIL_PROCESSED_FILE.exists():
            try:
                data = json.loads(
                    GMAIL_PROCESSED_FILE.read_text(encoding="utf-8")
                )
                self._processed_ids = set(data)
            except (json.JSONDecodeError, TypeError):
                self._processed_ids = set()
        else:
            self._processed_ids = set()

    def _save_processed(self):
        """Persist the processed IDs set."""
        GMAIL_PROCESSED_FILE.write_text(
            json.dumps(list(self._processed_ids), indent=2),
            encoding="utf-8",
        )

    # ── Polling ─────────────────────────────────────────────────────────

    def poll(self) -> list[str]:
        """Poll Gmail for unread messages. Returns list of created task file paths."""
        service = self._get_service()
        if service is None:
            return []

        created_files = []

        try:
            results = (
                service.users()
                .messages()
                .list(
                    userId="me",
                    labelIds=[GMAIL_LABEL],
                    q="is:unread",
                    maxResults=GMAIL_MAX_RESULTS,
                )
                .execute()
            )

            messages = results.get("messages", [])
            if not messages:
                return []

            new_count = 0
            for msg_stub in messages:
                msg_id = msg_stub["id"]

                if msg_id in self._processed_ids:
                    continue

                task_path = self._process_message(service, msg_id)
                if task_path:
                    created_files.append(str(task_path))
                    new_count += 1

            if new_count > 0:
                log_action(
                    "gmail_fetch",
                    "success",
                    "gmail-poll",
                    f"Fetched {new_count} new emails",
                )

        except Exception as e:
            logger.error("Gmail poll failed: %s", e)
            log_action("gmail_fetch", "failed", "gmail-poll", str(e))

        return created_files

    def _process_message(self, service, msg_id: str) -> Path | None:
        """Fetch a single message, create a task file, mark as read."""
        try:
            msg = (
                service.users()
                .messages()
                .get(userId="me", id=msg_id, format="full")
                .execute()
            )

            headers = {
                h["name"].lower(): h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }
            sender = headers.get("from", "unknown")
            subject = headers.get("subject", "(no subject)")
            body = self._extract_body(msg)

            task_id = str(uuid.uuid4())[:8]
            timestamp = datetime.now(timezone.utc).isoformat()

            # Build markdown content
            frontmatter = (
                "---\n"
                f"id: {task_id}\n"
                "source: gmail\n"
                f"timestamp: {timestamp}\n"
                "status: new\n"
                f"gmail_message_id: {msg_id}\n"
                f"from: \"{sender}\"\n"
                f"subject: \"{subject}\"\n"
                "---\n"
            )
            content = f"{frontmatter}\n# Email: {subject}\n\n**From:** {sender}\n\n{body[:5000]}\n"

            # Write to Needs_Action
            task_path = NEEDS_ACTION_DIR / f"{task_id}.md"
            task_path.write_text(content, encoding="utf-8")

            # Mark as read in Gmail
            service.users().messages().modify(
                userId="me",
                id=msg_id,
                body={"removeLabelIds": ["UNREAD"]},
            ).execute()

            # Track as processed
            self._processed_ids.add(msg_id)
            self._save_processed()

            logger.info("Created task %s from email: %s", task_id, subject)
            return task_path

        except Exception as e:
            logger.error("Failed to process Gmail message %s: %s", msg_id, e)
            return None

    @staticmethod
    def _extract_body(msg: dict) -> str:
        """Extract plain-text body from a Gmail message."""
        payload = msg.get("payload", {})

        # Simple single-part message
        if payload.get("mimeType") == "text/plain" and "data" in payload.get("body", {}):
            return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")

        # Multipart — find text/plain part
        for part in payload.get("parts", []):
            if part.get("mimeType") == "text/plain" and "data" in part.get("body", {}):
                return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")

            # Nested multipart
            for subpart in part.get("parts", []):
                if subpart.get("mimeType") == "text/plain" and "data" in subpart.get("body", {}):
                    return base64.urlsafe_b64decode(subpart["body"]["data"]).decode("utf-8", errors="replace")

        return "(no text body found)"
