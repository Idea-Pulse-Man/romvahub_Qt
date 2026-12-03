"""The ChatGPT sign-in bot: when ChatGPT signs out, it signs back in with the account's email.

It watches every Chrome on this computer that has a DevTools port (only 127.0.0.1):

* the app's own Chrome with Romva Apply (browser.py starts it with --remote-debugging-port=9335),
* the Resume agent's Chrome (9334) and the local backend's ChatGPT Chrome (9333),
* any other Chrome / Edge / ixBrowser profile started with --remote-debugging-port=N (an ixBrowser
  profile opened through ixBrowser's local API has one), found from the running processes.

In each one it follows Romva Apply's Resume-maker log (the extension's own log, read from its
service worker) and looks at the chatgpt.com tabs. When ChatGPT is signed out:

1. it clicks "Log in",
2. types the email (DEFAULT_EMAIL, or ROMVA_CHATGPT_EMAIL / --email) and presses Enter,
3. signed in again -> Romva Apply's maker is told to go on at once (not after its pause).

If the sign-in then asks for a password, a code (email / authenticator / 2-step), a "verify you
are human" check, or nothing happens, it stops there and does not try that browser again until
ChatGPT is seen signed in there (a person signed in): no time is lost on retries.

Telegram alerts (romva.space sends them to the Profile's Telegram person, Edit Profile → Telegram):
"signout chatgpt · Dec 1 15:42 EST" when it sees ChatGPT signed out, "need you chatgpt sign-in: it
asks for a code · …" when it stops, and the all-clear (nothing is sent) once signed in again. They
go through Romva Apply / betaR in that Chrome, with its own Profile token and its name for this
computer, so the Resume maker's alert for the same sign-out is the same one (sent once). In the
Resume agent's Chrome (no extension) the app sends them, as the Resume Maker's Profile.

Runs by itself with the app (app.py starts it), or alone:  python -m romvahub_app.chatgpt_login
Its log: %APPDATA%\\RomvaHub\\chatgpt-login.log (and the app's Resume Maker log).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

DEFAULT_EMAIL = "elaineclark6242+41216@gmail.com"
# The app's Chrome (browser.py), the Resume agent's (resume_agent), the local backend's (chatgpt-web.ts).
KNOWN_PORTS = (9335, 9334, 9333)
# The Resume agent's Chrome: no extension there, so the app sends its Telegram alerts.
AGENT_PORT = 9334
# A Telegram alert that could not be sent yet (the extension asleep, romva.space unreachable) is tried this long.
ALERT_KEEP_S = 30 * 60
CHECK_EVERY_S = 20
PROCESS_SCAN_EVERY_S = 60
# A second look before acting: ChatGPT says "signed out" for a moment while it renews its session.
CONFIRM_AFTER_S = 5
LOCK_PORT = 49335  # one bot per computer: the app's and a standalone one never both act

_log = logging.getLogger("romva.chatgpt_login")

# ---------------------------------------------------------------------------- in-page checks
# One look at a tab: where it is and what it asks for. Sent as source text, run in the page.
PROBE_JS = r"""
(async () => {
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const label = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
  const text = ((document.body && document.body.innerText) || '').slice(0, 6000);
  const login = [...document.querySelectorAll('[data-testid="login-button"], button, a')]
    .some((el) => visible(el) && (el.matches('[data-testid="login-button"]') || /^(log in|sign in)$/i.test(label(el))));
  let session = 'unknown';
  if (location.hostname === 'chatgpt.com' || location.hostname.endsWith('.chatgpt.com')) {
    try {
      const r = await fetch('/api/auth/session', { credentials: 'include', cache: 'no-store' });
      if (r.ok) {
        const s = await r.json();
        if (s && typeof s === 'object') session = (s.user || s.accessToken) ? 'in' : (Object.keys(s).length === 0 ? 'out' : 'unknown');
      }
    } catch (e) {}
  }
  const email = [...document.querySelectorAll('input[type="email"], input[name="email"], input[name="username"], input[autocomplete="email"], input[autocomplete="username"], input#email-input, input#email')].find(visible);
  const password = [...document.querySelectorAll('input[type="password"]')].some(visible);
  const code = [...document.querySelectorAll('input[autocomplete="one-time-code"], input[name="code"], input[name="otp"], input[inputmode="numeric"]')].some(visible);
  return {
    url: location.href,
    host: location.hostname,
    session,
    login,
    email: !!email,
    emailValue: email ? email.value : '',
    password,
    code,
    mfa: /authenticator|one-time (pass)?code|verification code|check your (inbox|email)|enter (the )?code|two-factor|2-step|multi-factor|passkey|security key/i.test(text),
    human: /verify you are human|are you human|captcha|unusual activity/i.test(text),
    ready: document.readyState,
  };
})()
"""

CLICK_LOGIN_JS = r"""
(() => {
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const label = (el) => (el.innerText || el.getAttribute('aria-label') || '').trim();
  const all = [...document.querySelectorAll('[data-testid="login-button"], button, a')].filter(visible);
  const button = all.find((el) => el.matches('[data-testid="login-button"]')) || all.find((el) => /^(log in|sign in)$/i.test(label(el)));
  if (!button) return false;
  button.click();
  return true;
})()
"""

FOCUS_EMAIL_JS = r"""
(() => {
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const box = [...document.querySelectorAll('input[type="email"], input[name="email"], input[name="username"], input[autocomplete="email"], input[autocomplete="username"], input#email-input, input#email')].find(visible);
  if (!box) return false;
  box.focus();
  box.select();
  return true;
})()
"""

CLICK_CONTINUE_JS = r"""
(() => {
  const visible = (el) => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const buttons = [...document.querySelectorAll('button')].filter(visible);
  const button = buttons.find((el) => /^continue$/i.test((el.innerText || '').trim())) || buttons.find((el) => el.type === 'submit');
  if (!button) return false;
  button.click();
  return true;
})()
"""

# In Romva Apply's service worker: its Resume-maker log, newest first, and whether ChatGPT was the problem.
EXTENSION_LOG_JS = r"""
(async () => {
  const name = chrome.runtime.getManifest().name || '';
  const local = await chrome.storage.local.get(['makerEvents', 'chatgptProblem']);
  const session = await chrome.storage.session.get('maker');
  return { name, events: local.makerEvents || [], problem: local.chatgptProblem || '', maker: session.maker || {} };
})()
"""

# Signed in again: the maker goes on now, not after its pause (30 s doubling up to 10 minutes).
RESUME_MAKER_JS = r"""
(async () => {
  const { maker = {} } = await chrome.storage.session.get('maker');
  if (!maker.taskId) await chrome.storage.session.set({ maker: { ...maker, pausedUntil: 0, pauses: 0, waiting: null } });
  await chrome.storage.local.remove('chatgptProblem');
  return true;
})()
"""

# In Romva Apply's / betaR's service worker: a Telegram alert through romva.space with the extension's own
# Profile token, under its Resume maker's name for this computer (romva-config.json, else its own). Called
# with (path, body); answers what happened, or 'again: …' when it is worth trying again later.
TELL_ROMVA_FN = r"""
async (path, body) => {
  let file = {};
  try {
    const response = await fetch(chrome.runtime.getURL('romva-config.json'), { cache: 'no-store' });
    if (response.ok) file = await response.json();
  } catch (e) {}
  const { settings = {}, makerWorker } = await chrome.storage.local.get(['settings', 'makerWorker']);
  if (!settings.token) return 'not sent: no Romva token in the extension';
  const apiUrl = String(file.apiUrl || settings.apiUrl || 'https://www.romva.space').replace(/\/+$/, '');
  try {
    const response = await fetch(apiUrl + path, {
      method: 'POST',
      credentials: 'omit',
      headers: { authorization: 'Bearer ' + settings.token, 'content-type': 'application/json' },
      body: JSON.stringify({ ...body, worker: String(file.worker || makerWorker || 'chrome') }),
    });
    if (response.status >= 500) return 'again: romva.space answered ' + response.status;
    if (!response.ok) return 'not sent: romva.space answered ' + response.status;
    const data = await response.json().catch(() => ({}));
    return data.sent ? 'sent to Telegram' : 'not sent (no Telegram on the Profile, switched off, or sent already)';
  } catch (e) {
    return 'again: could not reach romva.space (' + e.message + ')';
  }
}
"""

SIGNED_OUT_TEXT = re.compile(r"ChatGPT is not signed in|ChatGPT.*signed out", re.I)


# ---------------------------------------------------------------------------- DevTools
class CdpError(Exception):
    pass


class Cdp:
    """One DevTools connection (a tab, or an extension's service worker)."""

    def __init__(self, ws_url: str, timeout: float = 10):
        import websocket  # websocket-client

        try:
            # No Origin header: Chrome refuses DevTools websockets from other origins.
            self.ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        except Exception as error:  # noqa: BLE001 - any connect failure is "not reachable"
            raise CdpError(f"could not connect: {error}") from error
        self.next_id = 0

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> "Cdp":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def call(self, method: str, params: dict | None = None, timeout: float = 15) -> dict:
        self.next_id += 1
        mid = self.next_id
        try:
            self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise CdpError(f"{method}: no reply")
                self.ws.settimeout(left)
                message = json.loads(self.ws.recv())
                if message.get("id") == mid:
                    if "error" in message:
                        raise CdpError(f"{method}: {message['error'].get('message')}")
                    return message.get("result", {})
        except CdpError:
            raise
        except Exception as error:  # noqa: BLE001 - socket closed, timeout, navigation...
            raise CdpError(f"{method}: {error}") from error

    def eval(self, expression: str, timeout: float = 15):
        result = self.call("Runtime.evaluate", {"expression": expression, "awaitPromise": True,
                                                "returnByValue": True, "timeout": int(timeout * 1000)}, timeout + 3)
        if result.get("exceptionDetails"):
            details = result["exceptionDetails"]
            raise CdpError(details.get("exception", {}).get("description") or details.get("text") or "script failed")
        return result.get("result", {}).get("value")

    def insert_text(self, text: str) -> None:
        self.call("Input.insertText", {"text": text})

    def press_enter(self) -> None:
        key = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
        self.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **key})
        self.call("Input.dispatchKeyEvent", {"type": "keyUp", **key})


def _http_json(url: str, method: str = "GET", timeout: float = 2):
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 127.0.0.1 only
        return json.loads(response.read().decode("utf-8", errors="replace"))


def _targets(port: int) -> list[dict] | None:
    try:
        targets = _http_json(f"http://127.0.0.1:{port}/json/list")
    except (OSError, ValueError):
        return None
    return targets if isinstance(targets, list) else None


def _alert_words(item: dict) -> str:
    """A Telegram alert in the words it goes out with (for the logs)."""
    body = item.get("body") or {}
    site = body.get("site", "chatgpt")
    if str(item.get("path", "")).endswith("/sign-in"):
        return f"need you {site} sign-in: {body.get('stopped')}"
    return f"signout {site}" if body.get("problem") else f"{site} works again (nothing is sent)"


def _is_chatgpt(url: str) -> bool:
    return bool(re.match(r"^https://([a-z0-9-]+\.)?chatgpt\.com/", url or ""))


def _is_sign_in_page(url: str) -> bool:
    return bool(re.match(r"^https://(auth\.openai\.com|auth0\.openai\.com|accounts\.google\.com|login\.live\.com|"
                         r"login\.microsoftonline\.com|appleid\.apple\.com)/", url or ""))


def _process_ports() -> set[int]:
    """DevTools ports of the running Chrome / Edge / ixBrowser processes (their --remote-debugging-port)."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe'\" | "
              "Where-Object { $_.CommandLine -match 'remote-debugging-port=\\d+' -and $_.CommandLine -notmatch '--type=' } | "
              "ForEach-Object { $_.CommandLine }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                             timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {int(n) for n in re.findall(r"remote-debugging-port=(\d+)", out or "") if int(n) > 0}


# ---------------------------------------------------------------------------- the bot
class Browser:
    """What the bot knows about one Chrome (one DevTools port)."""

    def __init__(self, port: int):
        self.port = port
        self.gave_up = ""  # why the last sign-in stopped: no more tries until ChatGPT is seen signed in
        self.last_event_at = 0  # Romva Apply's log: the newest entry already written to ours
        self.signed_out_seen = False  # its log says ChatGPT is signed out
        # Telegram alerts not sent yet: {"path", "body", "at"}, tried again at each look.
        self.outbox: list[dict] = []


# The app's sender for the Resume agent's Chrome: (path, body) -> what happened, or None to try again later.
AlertSender = Callable[[str, dict], "str | None"]


class ChatGptLoginBot:
    def __init__(self, email: str = "", sink: Callable[[str, str], None] | None = None, ports: tuple[int, ...] = (),
                 on_alert: AlertSender | None = None):
        self.email = (email or os.environ.get("ROMVA_CHATGPT_EMAIL") or DEFAULT_EMAIL).strip()
        self.sink = sink
        self.on_alert = on_alert
        self.extra_ports = set(ports) | {int(p) for p in re.findall(r"\d+", os.environ.get("ROMVA_CDP_PORTS", ""))}
        self.browsers: dict[int, Browser] = {}
        self.stop_event = threading.Event()
        self._ports: set[int] = set()
        self._ports_at = 0.0
        self._lock: socket.socket | None = None

    # -------------------------------------------------------------- log
    def say(self, text: str, level: str = "INFO") -> None:
        _log.log({"WARN": logging.WARNING, "ERROR": logging.ERROR}.get(level, logging.INFO), "%s", text)
        if self.sink:
            try:
                self.sink(level, f"ChatGPT sign-in bot: {text}")
            except Exception:  # noqa: BLE001 - the app's log must never stop the bot
                pass

    # -------------------------------------------------------------- loop
    def claim(self) -> bool:
        """One bot per computer."""
        lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            lock.bind(("127.0.0.1", LOCK_PORT))
            lock.listen(1)
        except OSError:
            lock.close()
            return False
        self._lock = lock
        return True

    def run(self) -> None:
        if not self.claim():
            _log.info("another ChatGPT sign-in bot is already running on this computer")
            return
        self.say(f"watching ChatGPT (signs in as {self.email})")
        while not self.stop_event.is_set():
            try:
                self.check_all()
            except Exception as error:  # noqa: BLE001 - keep watching whatever happened
                _log.exception("check failed: %s", error)
            self.stop_event.wait(CHECK_EVERY_S)

    def start_in_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.run, name="chatgpt-login-bot", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self.stop_event.set()

    def ports(self) -> set[int]:
        if time.monotonic() - self._ports_at > PROCESS_SCAN_EVERY_S:
            self._ports = set(KNOWN_PORTS) | self.extra_ports | _process_ports()
            self._ports_at = time.monotonic()
        return self._ports

    def check_all(self) -> None:
        for port in sorted(self.ports()):
            if self.stop_event.is_set():
                return
            targets = _targets(port)
            if targets is None:
                continue
            browser = self.browsers.setdefault(port, Browser(port))
            self.check_browser(browser, targets)

    # -------------------------------------------------------------- one browser
    def check_browser(self, browser: Browser, targets: list[dict]) -> None:
        self.read_extension_log(browser, targets)
        self.flush_alerts(browser, targets)
        tabs = [t for t in targets if t.get("type") == "page" and _is_chatgpt(t.get("url", "")) and t.get("webSocketDebuggerUrl")]

        looks: list[tuple[dict, dict]] = []
        for tab in tabs:
            look = self.probe(tab)
            if look:
                looks.append((tab, look))

        if any(look["session"] == "in" for _tab, look in looks):
            if browser.gave_up:
                self.say(f"ChatGPT is signed in again on port {browser.port}: watching for sign-outs again")
                # Signed in by hand: romva.space's alerts for it are over (the next sign-out is sent again).
                self.alert(browser, "/api/telegram/ai", {"site": "chatgpt", "problem": None})
            browser.gave_up = ""
            browser.signed_out_seen = False
            return
        if browser.gave_up:
            return

        out = [(tab, look) for tab, look in looks if look["session"] == "out" or (look["session"] == "unknown" and look["login"])]
        if not out:
            if browser.signed_out_seen and not tabs:
                # Romva Apply says signed out and no ChatGPT tab is left: one to sign in on.
                self.open_tab(browser)
            return

        tab, _look = out[0]
        time.sleep(CONFIRM_AFTER_S)
        again = self.probe(tab)
        if not again or again["session"] == "in" or not (again["session"] == "out" or again["login"]):
            return
        # Telegram: "signout chatgpt", at once (the user's choice); the Resume maker's alert for it is the same one.
        self.alert(browser, "/api/telegram/ai",
                   {"site": "chatgpt", "problem": "ChatGPT is not signed in (seen by the romva hub sign-in bot)."})
        self.sign_in(browser, tab)

    def probe(self, tab: dict) -> dict | None:
        try:
            with Cdp(tab["webSocketDebuggerUrl"]) as page:
                look = page.eval(PROBE_JS, 15)
                return look if isinstance(look, dict) else None
        except CdpError:
            return None

    def open_tab(self, browser: Browser) -> None:
        try:
            _http_json(f"http://127.0.0.1:{browser.port}/json/new?https://chatgpt.com/", method="PUT", timeout=5)
            self.say(f"Romva Apply says ChatGPT is signed out on port {browser.port}: opened chatgpt.com to sign in")
        except (OSError, ValueError) as error:
            _log.warning("could not open a ChatGPT tab on port %s: %s", browser.port, error)
        browser.signed_out_seen = False

    # -------------------------------------------------------------- Romva Apply's log
    def read_extension_log(self, browser: Browser, targets: list[dict]) -> None:
        workers = [t for t in targets if t.get("type") == "service_worker" and str(t.get("url", "")).startswith("chrome-extension://")
                   and t.get("webSocketDebuggerUrl")]
        for worker in workers:
            try:
                with Cdp(worker["webSocketDebuggerUrl"]) as sw:
                    data = sw.eval(EXTENSION_LOG_JS, 10)
            except CdpError:
                continue
            if not isinstance(data, dict) or not re.search(r"romva|betar", str(data.get("name", "")), re.I):
                continue
            events = [e for e in data.get("events") or [] if isinstance(e, dict)]
            fresh = sorted((e for e in events if int(e.get("at") or 0) > browser.last_event_at), key=lambda e: int(e.get("at") or 0))
            first_look = browser.last_event_at == 0
            if fresh:
                browser.last_event_at = int(fresh[-1].get("at") or 0)
            recent = time.time() * 1000 - 15 * 60_000  # an old "signed out" line is not today's problem
            for event in fresh if not first_look else fresh[-3:]:
                text = str(event.get("text", ""))
                _log.info("%s [port %s]: %s", data.get("name"), browser.port, text)
                if SIGNED_OUT_TEXT.search(text) and int(event.get("at") or 0) > recent:
                    browser.signed_out_seen = True
            if SIGNED_OUT_TEXT.search(str(data.get("problem", ""))) or SIGNED_OUT_TEXT.search(str((data.get("maker") or {}).get("waiting") or "")):
                browser.signed_out_seen = True

    def resume_maker(self, browser: Browser) -> None:
        targets = _targets(browser.port) or []
        for worker in targets:
            if worker.get("type") != "service_worker" or not str(worker.get("url", "")).startswith("chrome-extension://"):
                continue
            try:
                with Cdp(worker["webSocketDebuggerUrl"]) as sw:
                    if re.search(r"romva|betar", str(sw.eval("chrome.runtime.getManifest().name", 5)), re.I):
                        sw.eval(RESUME_MAKER_JS, 10)
            except (CdpError, KeyError):
                continue

    # -------------------------------------------------------------- Telegram alerts
    def alert(self, browser: Browser, path: str, body: dict) -> None:
        """A Telegram alert through romva.space: now if it can be sent, else at the next looks (for 30 minutes)."""
        browser.outbox.append({"path": path, "body": body, "at": time.time()})
        del browser.outbox[:-10]
        self.flush_alerts(browser, _targets(browser.port) or [])

    def flush_alerts(self, browser: Browser, targets: list[dict]) -> None:
        while browser.outbox:
            item = browser.outbox[0]
            if time.time() - item["at"] > ALERT_KEEP_S:
                browser.outbox.pop(0)
                _log.info("Telegram alert on port %s dropped (could not be sent in time): %s", browser.port, _alert_words(item))
                continue
            outcome = self._send_alert(browser, targets, item["path"], item["body"])
            if outcome is None:
                return  # no way to send it now: the next look tries again
            browser.outbox.pop(0)
            _log.info("Telegram alert on port %s (%s): %s", browser.port, _alert_words(item), outcome)
            if outcome == "sent to Telegram":
                self.say(f"Telegram alert sent: {_alert_words(item)}")

    def _send_alert(self, browser: Browser, targets: list[dict], path: str, body: dict) -> str | None:
        """Through Romva Apply / betaR in that Chrome; the Resume agent's Chrome through the app. None: try again later."""
        expression = f"({TELL_ROMVA_FN})({json.dumps(path)}, {json.dumps(body)})"
        for worker in targets:
            if worker.get("type") != "service_worker" or not str(worker.get("url", "")).startswith("chrome-extension://") \
                    or not worker.get("webSocketDebuggerUrl"):
                continue
            try:
                with Cdp(worker["webSocketDebuggerUrl"]) as sw:
                    if not re.search(r"romva|betar", str(sw.eval("chrome.runtime.getManifest().name", 5)), re.I):
                        continue
                    outcome = str(sw.eval(expression, 25))
            except CdpError:
                continue
            return None if outcome.startswith("again:") else outcome
        if browser.port == AGENT_PORT and self.on_alert:
            try:
                return self.on_alert(path, body)
            except Exception as error:  # noqa: BLE001 - the app's sender must never stop the bot
                _log.warning("the app could not send a Telegram alert: %s", error)
        # No romva extension awake in that Chrome yet (its service worker sleeps between alarms): later.
        return None

    # -------------------------------------------------------------- signing in
    def give_up(self, browser: Browser, why: str) -> None:
        browser.gave_up = why
        self.say(f"stopped on port {browser.port}: {why}. Not trying again until ChatGPT is signed in there "
                 "(sign in by hand in that window).", "WARN")
        # Telegram: "need you chatgpt sign-in: it asks for a code · Dec 1 15:42 EST".
        self.alert(browser, "/api/telegram/sign-in", {"site": "chatgpt", "stopped": why})

    def sign_in(self, browser: Browser, tab: dict) -> None:
        self.say(f"ChatGPT is signed out on port {browser.port}: signing in as {self.email}")
        try:
            with Cdp(tab["webSocketDebuggerUrl"], timeout=15) as page:
                outcome = self._sign_in(page)
        except CdpError as error:
            outcome = f"the tab stopped answering ({error})"
        if outcome == "ok":
            browser.signed_out_seen = False
            self.say(f"signed in to ChatGPT on port {browser.port}")
            self.resume_maker(browser)
            # romva.space's alerts for this sign-out are over: the next one is sent again (no message for this).
            self.alert(browser, "/api/telegram/ai", {"site": "chatgpt", "problem": None})
        else:
            self.give_up(browser, outcome)

    def _look(self, page: Cdp) -> dict:
        for _ in range(3):  # a navigation in between destroys the page's script context: look again
            try:
                look = page.eval(PROBE_JS, 15)
                if isinstance(look, dict):
                    return look
            except CdpError:
                pass
            time.sleep(1)
        return {}

    @staticmethod
    def _blocked(look: dict) -> str:
        if look.get("password"):
            return "it asks for a password"
        if look.get("code") or look.get("mfa"):
            return "it asks for a code (email / authenticator / 2-step)"
        if look.get("human"):
            return 'it shows a "verify you are human" check'
        return ""

    def _sign_in(self, page: Cdp) -> str:
        look = self._look(page)
        if not look.get("email"):
            if not page.eval(CLICK_LOGIN_JS, 10):
                return "no Log in button was found"
            # The Log in button opens the sign-in page (or a box on chatgpt.com) with the email field.
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                time.sleep(1)
                look = self._look(page)
                if look.get("email"):
                    break
                if blocked := self._blocked(look):
                    return blocked
                if _is_chatgpt(look.get("url", "")) and look.get("session") == "in":
                    return "ok"
            else:
                return "the email field did not appear after Log in"

        if not page.eval(FOCUS_EMAIL_JS, 10):
            return "the email field could not be used"
        page.insert_text(self.email)
        time.sleep(0.5)
        page.press_enter()

        pressed_continue = False
        started = time.monotonic()
        while time.monotonic() - started < 45:
            time.sleep(1.5)
            look = self._look(page)
            if not look:
                continue
            if _is_chatgpt(look.get("url", "")) and look.get("session") == "in":
                return "ok"
            if blocked := self._blocked(look):
                return blocked
            # Still on the email page: Enter did nothing; Continue once.
            if look.get("email") and not pressed_continue and time.monotonic() - started > 6:
                pressed_continue = True
                page.eval(CLICK_CONTINUE_JS, 10)
        return "nothing happened after the email (still not signed in)"


# ---------------------------------------------------------------------------- start
def log_file() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    folder = Path(base) / "RomvaHub"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "chatgpt-login.log"


def setup_file_log() -> None:
    if any(getattr(h, "_romva_bot", False) for h in _log.handlers):
        return
    from logging.handlers import RotatingFileHandler

    handler = RotatingFileHandler(log_file(), maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handler._romva_bot = True  # type: ignore[attr-defined]
    _log.addHandler(handler)
    _log.setLevel(logging.INFO)


def start(sink: Callable[[str, str], None] | None = None, on_alert: AlertSender | None = None) -> ChatGptLoginBot | None:
    """The app's start: the bot in the background, unless websocket-client is missing.

    `on_alert`: the app's sender of Telegram alerts for the Resume agent's Chrome (which has no extension).
    """
    setup_file_log()
    try:
        import websocket  # noqa: F401
    except ImportError:
        _log.warning("websocket-client is not installed: the ChatGPT sign-in bot is off (pip install websocket-client)")
        return None
    bot = ChatGptLoginBot(sink=sink, on_alert=on_alert)
    bot.start_in_background()
    return bot


def main() -> None:
    parser = argparse.ArgumentParser(description="Signs ChatGPT back in (email only) when it signs out.")
    parser.add_argument("--email", default="", help=f"the ChatGPT account's email (default {DEFAULT_EMAIL})")
    parser.add_argument("--port", type=int, action="append", default=[], help="another DevTools port to watch")
    parser.add_argument("--once", action="store_true", help="look once and stop")
    args = parser.parse_args()
    setup_file_log()
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    _log.addHandler(console)
    bot = ChatGptLoginBot(email=args.email, ports=tuple(args.port))
    if args.once:
        bot.check_all()
        for port, browser in sorted(bot.browsers.items()):
            print(f"port {port}: {'gave up: ' + browser.gave_up if browser.gave_up else 'ok'}")
        if not bot.browsers:
            print("No Chrome with a DevTools port is open (ports " + ", ".join(map(str, sorted(bot.ports()))) + ").")
        return
    try:
        bot.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
