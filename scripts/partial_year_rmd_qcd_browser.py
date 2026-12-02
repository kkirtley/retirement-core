"""Replay the positive API request in a fresh, headless Chromium profile."""

import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from threading import Thread
from time import sleep

from partial_year_rmd_qcd_probe import RUN_PATH, positive_result

LINUX_BROWSERS = ("chromium", "chromium-browser", "google-chrome", "microsoft-edge", "msedge")
WINDOWS_BROWSERS = ("chrome.exe", "msedge.exe")


def find_browser(configured: str | None) -> Path | None:
    if configured:
        executable = shutil.which(configured)
        return Path(executable).absolute() if executable else None
    for command in (*LINUX_BROWSERS, *WINDOWS_BROWSERS):
        if executable := shutil.which(command):
            return Path(executable).absolute()
    for program_files in ("/mnt/c/Program Files", "/mnt/c/Program Files (x86)"):
        for vendor, product, executable in (
            ("Google", "Chrome", "chrome.exe"),
            ("Microsoft", "Edge", "msedge.exe"),
        ):
            path = Path(program_files, vendor, product, "Application", executable)
            if path.is_file() and os.access(path, os.X_OK):
                return path
    return None


def windows_profile_base() -> Path:
    wslpath = shutil.which("wslpath")
    cmd = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    if not wslpath:
        raise ValueError("Windows browser requires WSL interop and wslpath.")
    output = subprocess.check_output(
        [cmd, "/d", "/u", "/c", "set TEMP"], stderr=subprocess.DEVNULL, timeout=10
    )
    for row in output.decode("utf-16-le").splitlines():
        key, _, value = row.partition("=")
        if key.upper() == "TEMP":
            return Path(windows_path(wslpath, "-u", value))
    raise ValueError("Windows TEMP is unavailable to WSL.")


def windows_path(wslpath: str, direction: str, path: str) -> str:
    return subprocess.check_output(
        [wslpath, direction, path], text=True, stderr=subprocess.DEVNULL, timeout=10
    ).strip()


class BrowserResult(HTMLParser):
    def __init__(self):
        super().__init__()
        self.data = []
        self.reading = False
        self.found = False

    def handle_starttag(self, tag, attrs):
        if tag == "pre" and ("id", "api-result") in attrs:
            self.found = self.reading = True

    def handle_endtag(self, tag):
        if tag == "pre":
            self.reading = False

    def handle_data(self, data):
        if self.reading:
            self.data.append(data)


def harness(payload: dict, nonce: str) -> str:
    # Synchronous XHR makes the end of page load the browser's completion signal.
    body = json.dumps(payload).replace("<", r"\u003c")
    return f"""<!doctype html><meta charset="utf-8"><title>Projection verification</title>
<pre id="api-result">pending</pre><script nonce="{nonce}">
const output = document.getElementById("api-result");
try {{
  const response = new XMLHttpRequest();
  response.open("POST", {json.dumps(RUN_PATH)}, false);
  response.setRequestHeader("Content-Type", "application/json");
  response.send(JSON.stringify({body}));
  let projection = null;
  try {{ projection = JSON.parse(response.responseText); }} catch {{}}
  output.textContent = JSON.stringify({{
    page_url: window.location.href,
    response_url: response.responseURL,
    status: response.status,
    body: projection,
  }});
}} catch {{
  output.textContent = JSON.stringify({{status: 0}});
}}
</script>"""


def browser_app(payload: dict):
    from starlette.responses import HTMLResponse, Response

    from retirement_core.api.app import create_app

    app = create_app()
    nonce = secrets.token_urlsafe()
    csp = f"default-src 'none'; script-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'"

    async def serve(scope, receive, send):
        if scope["type"] != "http":
            return
        path, method = scope["path"], scope["method"]
        if path == RUN_PATH and method == "POST":
            await app(scope, receive, send)
            return
        if path == "/" and method == "GET":
            response = HTMLResponse(
                harness(payload, nonce), headers={"Content-Security-Policy": csp}
            )
        else:
            response = Response(status_code=404)
        await response(scope, receive, send)

    return serve


def visit(browser: Path, profile: str, url: str) -> dict:
    completed = subprocess.run(
        [
            str(browser),
            "--headless=new",
            "--dump-dom",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-extensions",
            "--disable-sync",
            "--disable-quic",
            "--disable-domain-reliability",
            "--safebrowsing-disable-auto-update",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--proxy-server=http://127.0.0.1:9",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            url,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    if completed.returncode:
        raise ValueError(f"Headless browser exited {completed.returncode}.")
    parser = BrowserResult()
    parser.feed(completed.stdout)
    if not parser.found:
        raise ValueError(
            "Headless browser could not load the local page. Check WSL localhost forwarding."
        )
    result = json.loads("".join(parser.data))
    if not isinstance(result, dict) or type(result.get("status")) is not int:
        raise ValueError("Headless browser returned no HTTP status.")
    if result["status"] == 0:
        raise ValueError("The browser could not read the loopback API response.")
    if result.get("page_url") != url or result.get("response_url") != url.rstrip("/") + RUN_PATH:
        raise ValueError("Chromium did not confirm the expected loopback exchange.")
    return result


def run_browser(case: dict, payload: dict, configured: str | None, work: Path) -> dict:
    import uvicorn

    browser = find_browser(configured)
    if browser is None:
        reason = (
            "The configured browser is unavailable."
            if configured
            else "No accessible Linux or Windows Chrome, Chromium, or Edge executable."
        )
        return {"status": "BLOCKED", "reason": reason}
    windows = browser.resolve().suffix.lower() == ".exe"
    method = "windows-chromium" if windows else "linux-chromium"
    try:
        profile_base = windows_profile_base() if windows else work
        with tempfile.TemporaryDirectory(prefix="retirement-browser-", dir=profile_base) as profile:
            profile_arg = windows_path("wslpath", "-w", profile) if windows else profile
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen()
                port = listener.getsockname()[1]
                server = uvicorn.Server(
                    uvicorn.Config(
                        browser_app(payload),
                        lifespan="off",
                        log_config=None,
                        access_log=False,
                        ws="none",
                        proxy_headers=False,
                    )
                )
                thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
                thread.start()
                try:
                    for _ in range(100):
                        if server.started or not thread.is_alive():
                            break
                        sleep(0.05)
                    if not server.started:
                        raise ValueError("The temporary loopback server could not start.")
                    result = visit(browser, profile_arg, f"http://127.0.0.1:{port}/")
                finally:
                    server.should_exit = True
                    thread.join(timeout=5)
                if thread.is_alive():
                    raise ValueError("The temporary loopback server could not shut down.")
    except PermissionError:
        return {
            "status": "BLOCKED",
            "method": method,
            "reason": "Permissions prevented browser startup, its profile, or loopback TCP.",
        }
    except subprocess.TimeoutExpired:
        return {
            "status": "BLOCKED",
            "method": method,
            "reason": "Headless browser or WSL interop timed out.",
        }
    except OSError, subprocess.CalledProcessError, json.JSONDecodeError:
        return {
            "status": "BLOCKED",
            "method": method,
            "reason": "The browser, local profile, WSL interop, or browser output was unavailable.",
        }
    except ValueError as error:
        return {"status": "BLOCKED", "method": method, "reason": str(error)}

    evidence = positive_result(result["status"], result.get("body", {}), case)
    return {
        "status": "PASS" if evidence["passed"] else "FAIL",
        "method": method,
        "loopback": {
            "page_url": result["page_url"],
            "response_url": result["response_url"],
            "request_method": "POST",
            "status": result["status"],
            "source": "Chromium-rendered DOM",
        },
        "api": evidence,
    }
