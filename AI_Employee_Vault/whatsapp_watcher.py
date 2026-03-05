"""WhatsApp Watcher — monitors WhatsApp Web for keyword-triggered messages.

Uses Playwright with a persistent browser profile so the QR-code login
is done once and the session is reused on every subsequent run.

Keywords that trigger a task file:
  urgent, asap, invoice, payment, help, quote, pricing, project

Each matching message becomes a markdown file in Needs_Action/ with YAML
frontmatter.  Duplicate detection via state/whatsapp_processed.json.

First-time setup:
  1. Run:  python whatsapp_watcher.py --setup
     (Opens a visible browser window so you can scan the QR code.)
  2. After the WhatsApp Web home screen loads, press Ctrl-C.
  3. The session is saved in state/browser_profile/ and reused automatically.

Normal usage (headless, called by orchestrator or PM2):
  python whatsapp_watcher.py
"""

import argparse
import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

# ── Playwright import guard ──────────────────────────────────────────────────
try:
    from playwright.sync_api import sync_playwright, TimeoutError as PwTimeout
except ImportError:
    print(
        "Playwright not installed.  Run:  pip install playwright && playwright install chromium",
        file=sys.stderr,
    )
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    NEEDS_ACTION_DIR,
    STATE_DIR,
    BROWSER_PROFILE_DIR,
)
from logger import log_action

# ── Logging ──────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
)
logger = logging.getLogger("whatsapp_watcher")

# ── Constants ─────────────────────────────────────────────────────────────────
WHATSAPP_URL = "https://web.whatsapp.com"
PROCESSED_FILE = STATE_DIR / "whatsapp_processed.json"
POLL_INTERVAL_SECONDS = 30
PAGE_LOAD_TIMEOUT_MS = 60_000
CHAT_LOAD_TIMEOUT_MS = 15_000

KEYWORDS = [
    "urgent", "asap", "invoice", "payment", "help",
    "quote", "pricing", "project", "contract", "deadline",
]


# ── WhatsApp Watcher ──────────────────────────────────────────────────────────

class WhatsAppWatcher:
    def __init__(self, headless: bool = True):
        self._headless = headless
        self._processed_ids: set[str] = set()
        BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._load_processed()

    # ── Dedup tracking ───────────────────────────────────────────────────────

    def _load_processed(self):
        if PROCESSED_FILE.exists():
            try:
                data = json.loads(PROCESSED_FILE.read_text(encoding="utf-8"))
                self._processed_ids = set(data)
            except (json.JSONDecodeError, TypeError):
                self._processed_ids = set()
        else:
            self._processed_ids = set()

    def _save_processed(self):
        PROCESSED_FILE.write_text(
            json.dumps(sorted(self._processed_ids), indent=2),
            encoding="utf-8",
        )

    # ── Browser helpers ──────────────────────────────────────────────────────

    def _launch_context(self, playwright):
        """Launch a persistent browser context using the saved session."""
        return playwright.chromium.launch_persistent_context(
            str(BROWSER_PROFILE_DIR),
            headless=self._headless,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

    def _wait_for_chat_list(self, page) -> bool:
        """Wait for WhatsApp Web to finish loading. Returns True if ready."""
        try:
            page.wait_for_selector(
                '[data-testid="chat-list"], [aria-label="Chat list"]',
                timeout=PAGE_LOAD_TIMEOUT_MS,
            )
            return True
        except PwTimeout:
            logger.warning(
                "WhatsApp Web chat list not visible within %ds.  "
                "Is the session logged in?  Run with --setup to scan QR code.",
                PAGE_LOAD_TIMEOUT_MS // 1000,
            )
            return False

    # ── Core poll ────────────────────────────────────────────────────────────

    def poll(self) -> list[str]:
        """Open WhatsApp Web, find keyword-matching unread chats, create task files.

        Returns a list of created task-file paths.
        """
        created_files: list[str] = []

        try:
            with sync_playwright() as pw:
                context = self._launch_context(pw)
                page = context.pages[0] if context.pages else context.new_page()

                page.goto(WHATSAPP_URL, wait_until="domcontentloaded")

                if not self._wait_for_chat_list(page):
                    context.close()
                    return []

                # Give the list a moment to populate
                time.sleep(2)

                created_files = self._scrape_unread_chats(page)
                context.close()

        except Exception as exc:
            logger.error("WhatsApp poll error: %s", exc)
            log_action("whatsapp_fetch", "failed", "whatsapp-poll", str(exc))

        return created_files

    def _scrape_unread_chats(self, page) -> list[str]:
        """Scrape all unread chats and create task files for keyword matches."""
        created: list[str] = []

        # Collect unread chat elements
        try:
            unread_items = page.query_selector_all(
                '[data-testid="cell-frame-container"]:has([data-testid="icon-unread-count"])'
            )
        except Exception:
            # Fallback selector for older WhatsApp Web versions
            unread_items = page.query_selector_all(
                'div[aria-label*="unread"], span[data-testid="icon-unread-count"]'
            )

        if not unread_items:
            logger.debug("No unread chats found.")
            return []

        logger.info("Found %d unread chat(s).", len(unread_items))

        for item in unread_items:
            try:
                raw_text = (item.inner_text() or "").strip()
            except Exception:
                continue

            # Generate a stable ID from the raw text snippet
            msg_id = str(uuid.uuid5(uuid.NAMESPACE_URL, raw_text[:200]))

            if msg_id in self._processed_ids:
                continue

            lower = raw_text.lower()
            matched_kw = next((kw for kw in KEYWORDS if kw in lower), None)

            if matched_kw is None:
                # Track as seen but not actionable — prevents re-checking
                self._processed_ids.add(msg_id)
                continue

            # Extract sender name (first line is usually the chat name)
            lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            sender = lines[0] if lines else "Unknown"
            preview = " ".join(lines[1:])[:500] if len(lines) > 1 else raw_text[:500]

            task_path = self._create_task_file(
                msg_id=msg_id,
                sender=sender,
                preview=preview,
                keyword=matched_kw,
            )
            if task_path:
                created.append(str(task_path))
                self._processed_ids.add(msg_id)

        if created:
            self._save_processed()
            log_action(
                "whatsapp_fetch",
                "success",
                "whatsapp-poll",
                f"Created {len(created)} task file(s)",
            )

        return created

    # ── Task file creation ───────────────────────────────────────────────────

    def _create_task_file(
        self,
        msg_id: str,
        sender: str,
        preview: str,
        keyword: str,
    ) -> Path | None:
        """Write a Needs_Action markdown file for a WhatsApp message."""
        try:
            task_id = str(uuid.uuid4())[:8]
            timestamp = datetime.now(timezone.utc).isoformat()

            # Sanitise for YAML frontmatter
            safe_sender = sender.replace('"', "'")
            safe_preview = preview.replace('"', "'")

            frontmatter = (
                "---\n"
                f"id: {task_id}\n"
                "source: whatsapp\n"
                f"timestamp: {timestamp}\n"
                "status: new\n"
                "priority: high\n"
                f"whatsapp_msg_id: \"{msg_id}\"\n"
                f"from: \"{safe_sender}\"\n"
                f"keyword_match: \"{keyword}\"\n"
                "---\n"
            )

            body = (
                f"# WhatsApp Message from {sender}\n\n"
                f"**Keyword matched:** `{keyword}`\n\n"
                f"**Preview:**\n{preview}\n\n"
                "## Suggested Actions\n"
                "- [ ] Reply to sender\n"
                "- [ ] Create invoice if payment/quote request\n"
                "- [ ] Escalate if marked urgent\n"
            )

            NEEDS_ACTION_DIR.mkdir(parents=True, exist_ok=True)
            task_path = NEEDS_ACTION_DIR / f"WA_{task_id}.md"
            task_path.write_text(frontmatter + "\n" + body, encoding="utf-8")

            logger.info(
                "Created task %s from WhatsApp message (sender: %s, keyword: %s)",
                task_id, sender, keyword,
            )
            return task_path

        except Exception as exc:
            logger.error("Failed to create WhatsApp task file: %s", exc)
            return None

    # ── Setup mode ───────────────────────────────────────────────────────────

    def setup(self):
        """Open a visible browser window so the user can scan the QR code.

        Run once:  python whatsapp_watcher.py --setup
        After WhatsApp Web loads, press Ctrl-C to save the session.
        """
        print(
            "\n[SETUP] Opening WhatsApp Web in a visible browser window.\n"
            "        Scan the QR code with your phone, then press Ctrl-C\n"
            "        once the chat list is visible.\n"
        )
        try:
            with sync_playwright() as pw:
                context = self._launch_context(pw)
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(WHATSAPP_URL)
                print("[SETUP] Browser open.  Waiting for you to scan the QR code...")
                input("[SETUP] Press Enter after the chat list loads to save the session... ")
                context.close()
        except KeyboardInterrupt:
            pass
        print("[SETUP] Session saved to:", BROWSER_PROFILE_DIR)
        print("[SETUP] You can now run the watcher normally (headless).")


# ── Continuous run loop ───────────────────────────────────────────────────────

def run_continuous():
    """Poll WhatsApp every POLL_INTERVAL_SECONDS indefinitely."""
    watcher = WhatsAppWatcher(headless=True)
    logger.info(
        "WhatsApp Watcher started (interval=%ds, keywords=%s)",
        POLL_INTERVAL_SECONDS,
        KEYWORDS,
    )
    while True:
        try:
            files = watcher.poll()
            if files:
                logger.info("Created %d task file(s): %s", len(files), files)
        except Exception as exc:
            logger.error("Unexpected error in poll loop: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="WhatsApp Watcher for AI Employee")
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Open visible browser to scan QR code and save session",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Poll once and exit (useful for testing)",
    )
    args = parser.parse_args()

    if args.setup:
        WhatsAppWatcher(headless=False).setup()
    elif args.once:
        watcher = WhatsAppWatcher(headless=True)
        files = watcher.poll()
        print(f"Created {len(files)} task file(s).")
        for f in files:
            print(" ", f)
    else:
        run_continuous()
