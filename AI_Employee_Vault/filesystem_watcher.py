import shutil
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

BASE_DIR = Path(__file__).resolve().parent
INBOX_DIR = BASE_DIR / "Inbox"
NEEDS_ACTION_DIR = BASE_DIR / "Needs_Action"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


class InboxHandler(FileSystemEventHandler):
    def on_created(self, event):
        if event.is_directory:
            return

        source = Path(event.src_path)

        # Skip temporary files (editors/tools write .tmp then rename)
        if source.name.startswith(".") or ".tmp" in source.name:
            return

        # Brief delay to let file writes finish
        time.sleep(0.5)

        if not source.exists():
            return

        self.process_file(source)

    def process_file(self, source: Path):
        try:
            dest = NEEDS_ACTION_DIR / source.name
            shutil.copy2(source, dest)
            logger.info("Copied '%s' to Needs_Action/", source.name)

            timestamp = datetime.now(timezone.utc).isoformat()
            metadata_name = f"{source.stem}_metadata.md"
            metadata_path = NEEDS_ACTION_DIR / metadata_name
            metadata_content = (
                "---\n"
                "type: file_drop\n"
                f"original_name: {source.name}\n"
                f"timestamp: {timestamp}\n"
                "status: pending\n"
                "---\n"
            )
            metadata_path.write_text(metadata_content, encoding="utf-8")
            logger.info("Created metadata file '%s'", metadata_name)

        except Exception as e:
            logger.error("Failed to process '%s': %s", source.name, e)


def main():
    INBOX_DIR.mkdir(exist_ok=True)
    NEEDS_ACTION_DIR.mkdir(exist_ok=True)

    handler = InboxHandler()
    observer = Observer()
    observer.schedule(handler, str(INBOX_DIR), recursive=False)
    observer.start()
    logger.info("Watching %s for new files...", INBOX_DIR)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Shutting down watcher...")
        observer.stop()

    observer.join()
    logger.info("Watcher stopped.")


if __name__ == "__main__":
    main()
