"""Run from Windows with Edge and Playwright. Supply the Ubuntu repository path."""

import argparse
import secrets
import subprocess
import time
import urllib.request

from playwright.sync_api import sync_playwright

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("ubuntu_repo")
args = parser.parse_args()
wsl = [
    "wsl.exe",
    "-d",
    "Ubuntu",
    "--cd",
    args.ubuntu_repo,
    "--exec",
    ".venv/bin/python",
    "scripts/browser_server.py",
]
schema = "browser_" + secrets.token_hex(10)
url = "http://127.0.0.1:58101"
password = secrets.token_urlsafe(28)
proc = subprocess.Popen(wsl + [schema], stdin=subprocess.PIPE)
try:
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(60):
        if proc.poll() is not None:
            raise RuntimeError("Server startup failed.")
        try:
            if (
                op.open(url + "/browser-instance", timeout=1).read()
                == ('{"schema":"' + schema + '"}').encode()
            ):
                break
        except OSError:
            time.sleep(0.3)
    else:
        raise RuntimeError("Unreachable WSL app.")
    with sync_playwright() as pw:
        with pw.chromium.launch(channel="msedge", headless=True) as browser:
            page = browser.new_page(viewport=dict(width=1440, height=1100))
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            assert page.locator("[name=name]").input_value() == "reviewer"
            page.locator("[name=repeat]").fill(password)
            page.locator("[name=password]").fill(password)
            page.locator("button").click()
            page.wait_for_selector("a.name")
            assert page.locator("tbody tr").count() == 7
            page.mouse.move(30, 700)
            page.screenshot(path="harbor.png")
            page.set_viewport_size(dict(width=390, height=844))
            page.screenshot(path="phone.png", full_page=True)
            assert page.locator(".scroll").evaluate(
                "(el)=>el.scrollWidth<=el.clientWidth"
            )
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            page.locator("a.overdue").click()
            assert page.locator("tbody tr").count() == 1
            page.locator("a.name").first.click()
            page.get_by_text("Policy used for this visit").click()
            assert page.evaluate("document.documentElement.scrollWidth") <= 390
            page.set_viewport_size(dict(width=1366, height=900))
            page.screenshot(path="detail.png", full_page=True)
            page.locator("select[name=action]").select_option("no_answer")
            page.get_by_text("Log attempt").click()
            page.get_by_text("Unreachable", exact=False).first.wait_for()
            page.get_by_text("Close with a reason").click()
            page.get_by_label("Reason", exact=True).fill("Synthetic workflow check")
            page.get_by_text("Close visit").click()
            page.get_by_text("Synthetic workflow check", exact=True).wait_for()
            page.get_by_text("Worklist", exact=True).first.click()
            page.locator("select[name=patient]").select_option(index=1)
            page.locator("[name=visit]").fill("BROWSER-04")
            page.locator("[name=date]").fill("2026-01-12")
            page.locator("[name=disposition]").select_option("01")
            page.get_by_text("Record notice").click()
            page.get_by_text("2026-01-19", exact=True).wait_for()
            page.get_by_text("Worklist", exact=True).first.click()
            page.locator("input[name=q]").fill("BROWSER-04")
            page.locator("button.pale").click()
            assert page.locator("tbody tr").count() == 1
            page.locator("select[name=patient]").select_option(index=1)
            page.locator("select[name=event]").select_option("A08")
            page.locator("[name=visit]").fill("MISTYPED-ID")
            page.locator("[name=disposition]").select_option("01")
            page.get_by_text("Record notice").click()
            page.get_by_text("Resolve with a reason").click()
            page.get_by_label("Resolution reason").fill("Typo in test")
            page.get_by_text("Resolve notice", exact=True).click()
            page.wait_for_selector("text=Resolve with a reason", state="detached")
            page.get_by_text("Activity", exact=True).click()
            page.get_by_text("Typo in test", exact=True).wait_for()
            page.get_by_text("Synthetic workflow check", exact=True).wait_for()
            page.locator("button", has_text="Sign out").click()
            page.wait_for_url("**/login")
            page.goto(url)
            assert page.url.endswith("/login") and not errors, errors
            print(
                "Edge desktop + phone width, login, dashboard, filter, log attempt, close, intake, search, history and logout PASS"
            )
finally:
    if proc.poll() is None:
        proc.stdin.close()
        proc.wait(timeout=10)
    if proc.returncode:
        raise RuntimeError("Disposable server exited with a failure.")
