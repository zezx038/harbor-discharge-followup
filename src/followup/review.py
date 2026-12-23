"""Interactive local launch for a configured and seeded demo."""

import argparse
import asyncio
import secrets
import sys
from getpass import getpass
from pathlib import Path

import uvicorn

from . import auth
from .storage import connect, practice

WINDOWS_BROWSER = Path("/mnt/c/Windows/explorer.exe")


def ensure_reviewer():
    practice()
    with connect() as c:
        if not c.execute("SELECT 1 FROM episodes LIMIT 1").fetchone():
            raise SystemExit("Seed the synthetic demo first. See README.md.")
        if c.execute("SELECT 1 FROM staff WHERE username='reviewer'").fetchone():
            return
    if not sys.stdin.isatty():
        raise SystemExit("Use an interactive terminal to set the reviewer password.")
    print(
        "First use. Choose a new password just for this local synthetic demonstration."
    )
    while True:
        password = getpass("New password for reviewer (12 to 256 characters): ")
        if 12 <= len(password) <= 256 and password == getpass("Repeat password: "):
            break
        print("Check the length and enter matching passwords.")
    with connect() as c:
        auth.create(c, "reviewer", password)


class ReviewServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets)
        if self.started:
            url = f"http://127.0.0.1:{self.config.port}"
            print(
                f"Open {url} and sign in as reviewer. Press Ctrl+C here to stop.",
                flush=True,
            )
            if self.open_windows:
                try:
                    await asyncio.create_subprocess_exec(str(WINDOWS_BROWSER), url)
                except OSError:
                    print("Open the link above in your browser.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open-windows", action="store_true")
    parser.add_argument(
        "--browser-setup",
        action="store_true",
        help="Allow initial setup on this trusted single-user computer.",
    )
    args = parser.parse_args()
    from .app import app

    if args.browser_setup:
        practice()
        with connect() as c:
            if not c.execute("SELECT 1 FROM episodes LIMIT 1").fetchone():
                raise SystemExit("Seed the synthetic demo first. See README.md.")
            if not c.execute("SELECT 1 FROM staff LIMIT 1").fetchone():
                app.state.setup_token = secrets.token_urlsafe(32)
    else:
        ensure_reviewer()
    server = ReviewServer(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=58100,
            access_log=False,
            proxy_headers=False,
        )
    )
    server.open_windows = args.open_windows
    server.run()


if __name__ == "__main__":
    main()
