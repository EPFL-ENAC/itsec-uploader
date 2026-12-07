"""One-time headed login to itsec-codeauditor.epfl.ch (EPFL SSO).

Opens a real Chromium window, lets you complete the EPFL Microsoft
login (including MFA), then saves the session to storage_state.json
for all subsequent automated runs.

Robustness:
- checks authentication at the *context* level (any tab counts)
- uses a persistent profile, so the session survives interruptions

Usage: uv run python login.py
"""

import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE_URL = "https://itsec-codeauditor.epfl.ch"
HERE = Path(__file__).parent
STATE_FILE = HERE / "storage_state.json"
PROFILE_DIR = HERE / "browser_profile"  # persistent, gitignored


def is_authenticated(context) -> bool:
    """GET / without following redirects: 200 = in, 302 = still anonymous."""
    try:
        r = context.request.get(BASE_URL + "/", max_redirects=0, timeout=15_000)
    except Exception:
        return False
    return r.status == 200


def main() -> int:
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        page.goto(BASE_URL)

        print("Log in with your EPFL credentials in the opened window...", flush=True)
        deadline = time.time() + 900  # 15 minutes for SSO + MFA
        seen: dict[int, str] = {}
        while time.time() < deadline:
            # Report every open page (log in may happen in any of them)
            for pg in context.pages:
                key = id(pg)
                url = pg.url
                if seen.get(key) != url:
                    seen[key] = url
                    print(f"  page: {url}", flush=True)

            if is_authenticated(context):
                break
            time.sleep(2)
        else:
            print("Timed out waiting for login.", file=sys.stderr)
            context.close()
            return 1

        # Persist cookies + storage for all future automated runs.
        context.storage_state(path=str(STATE_FILE))
        print(f"Session saved to {STATE_FILE}", flush=True)
        time.sleep(1)
        context.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
