"""Run from the repository root with python tests/browser.py."""
import argparse
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

URL = "http://127.0.0.1:8277"


@contextmanager
def server(container, temp):
    process = None
    if not container:
        import os
        process = subprocess.Popen([
            sys.executable, "-m", "uvicorn", "browser_app:app", "--app-dir", "tests",
            "--port", "8277", "--no-proxy-headers", "--no-access-log", "--log-level", "warning",
        ], env={**os.environ, "TEMP": temp, "TMP": temp, "TMPDIR": temp})
    try:
        for _ in range(60):
            if process and process.poll() is not None:
                raise RuntimeError("Test server stopped during startup")
            try:
                with urlopen(URL + "/test/fixture", timeout=2) as response:
                    if b"docshare-browser" not in response.read():
                        raise RuntimeError("Expected the isolated test server")
                    break
            # Docker can reset connections before Uvicorn binds its port.
            except (URLError, ConnectionError, TimeoutError):
                time.sleep(0.5)
        else:
            raise RuntimeError("Browser fixture unavailable on port 8277")
        yield
    finally:
        if process:
            process.terminate()
            process.wait(timeout=10)


def register(browser, email, width, errors):
    page = browser.new_page(viewport={"width": width, "height": 850})
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(URL)
    page.click("#switchMode")
    page.fill("#email", email)
    page.fill("#pw", "browser-fixture-only")
    page.click("#authForm button.primary")
    expect(page.locator("#list")).to_contain_text("Add your first document")
    return page


def check_sharing(browser):
    errors = []
    owner = register(browser, "owner@example.test", 1440, errors)
    reader = register(browser, "reader@example.test", 390, errors)
    owner.click("#upload")
    owner.get_by_label("Choose documents").set_input_files({
        "name": "Library.txt", "mimeType": "text/plain",
        "buffer": b"Library books are due after 14 days.",
    })
    owner.click("#content form .primary")
    expect(owner.locator(".ready")).to_be_visible(timeout=15000)
    owner.get_by_label("Manage access for Library.txt").click()
    owner.get_by_role("button", name="Share", exact=True).click()
    owner.fill("#content input[type=email]", "reader@example.test")
    owner.get_by_label("Download", exact=True).uncheck()
    owner.click("#content form .primary")
    expect(owner.get_by_text("Edit access")).to_be_visible()

    reader.click("#refresh")
    reader.get_by_label("Ask about Library.txt").check()
    expect(reader.get_by_label("Download Library.txt")).to_have_count(0)
    reader.fill("#question", "When are library books due?")
    reader.get_by_label("Send question").click()
    reader.get_by_label("Open citation 1").click()
    expect(reader.locator("#viewer")).to_contain_text("14 days")
    reader.click("#closePreview")
    assert reader.evaluate("document.documentElement.scrollWidth <= innerWidth")

    owner.get_by_text("Revoke all access", exact=True).click()
    owner.click("#content form .danger")
    expect(owner.locator("#content .person")).to_have_count(1)
    expect(owner.get_by_text("reader@example.test", exact=True)).to_have_count(0)
    reader.click("#refresh")
    expect(reader.locator("#list")).to_contain_text("Add your first document")
    expect(reader.locator("#thread")).not_to_contain_text("14 days")
    reader.click("#saved")
    expect(reader.locator("#content")).to_contain_text("No saved chats yet")
    reader.click("#close")
    reader.click("#logout")
    expect(reader.locator("#authForm")).to_be_visible()
    assert not errors, errors
    print("Passed desktop sharing, mobile chat, citation, revocation and logout")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", action="store_true", help="Use the CI fixture on port 8277")
    parser.add_argument("--channel", help="Use an installed browser such as msedge")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp, server(args.container, temp), sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        try:
            check_sharing(browser)
        finally:
            browser.close()
