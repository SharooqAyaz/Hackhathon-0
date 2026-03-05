"""One-time interactive OAuth setup for Gmail API.

Usage:
    1. Place your client_secret.json in state/credentials/
    2. Run: python setup_gmail.py
    3. A browser window will open — authorize your Google account
    4. Token is saved to state/credentials/token.json for future use
"""

import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

# Ensure imports resolve from project root
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import GMAIL_CLIENT_SECRET, GMAIL_TOKEN_FILE, GMAIL_SCOPES, CREDENTIALS_DIR


def main():
    CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)

    if not GMAIL_CLIENT_SECRET.exists():
        print(f"ERROR: client_secret.json not found at {GMAIL_CLIENT_SECRET}")
        print()
        print("To set up Gmail API credentials:")
        print("  1. Go to https://console.cloud.google.com/")
        print("  2. Create a project (or select an existing one)")
        print("  3. Enable the Gmail API")
        print("  4. Create OAuth 2.0 credentials (Desktop application)")
        print(f"  5. Download the JSON and save it to:\n     {GMAIL_CLIENT_SECRET}")
        print("  6. Re-run this script")
        sys.exit(1)

    print("Starting Gmail OAuth authorization flow...")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(GMAIL_CLIENT_SECRET), GMAIL_SCOPES
    )
    creds = flow.run_local_server(port=0)

    GMAIL_TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
    print(f"Authorization successful! Token saved to {GMAIL_TOKEN_FILE}")


if __name__ == "__main__":
    main()
