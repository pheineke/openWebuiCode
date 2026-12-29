import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from fakes import TOKEN, Services  # noqa: E402


@pytest.fixture(scope="session")
def _services():
    s = Services()
    yield s
    s.shutdown()


@pytest.fixture
def services(_services):
    _services.reset()
    return _services


@pytest.fixture(scope="session")
def home(tmp_path_factory):
    """The home folder the app sees: nothing of the person running the tests is read or written."""
    h = tmp_path_factory.mktemp("home")
    (h / "Downloads").mkdir()
    return h


@pytest.fixture(scope="session")
def app(_services, home):
    """The app's server with two providers: "fake" (OpenAI-compatible, chats stored by the app) and "ow" (Open WebUI)."""
    state = home / ".config" / "edu-ki-proxy"
    state.mkdir(parents=True)
    (state / "providers.json").write_text(json.dumps([
        {"id": "fake", "type": "openai", "name": "Fake", "base_url": _services.url + "/v1", "created_at": 1, "models": []},
        {"id": "ow", "type": "openwebui", "name": "Web", "base_url": _services.url, "created_at": 2, "session": {
            "browser": True, "token": TOKEN, "captured_at": int(time.time()), "user_agent": "test", "user": {"name": "Test Person"},
            "cookies": [{"name": "token", "value": TOKEN, "domain": "127.0.0.1", "path": "/"}]}}]))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy") and not k.startswith("XDG_")}
    env.update(HOME=str(home), EDU_KI_HOME=str(state), NO_PROXY="*", PYTHONDONTWRITEBYTECODE="1")
    log = open(home / "server.log", "w+")
    proc = subprocess.Popen([sys.executable, "-m", "edu_ki_proxy", "serve", "--port", str(port)], cwd=ROOT, env=env, stdout=log, stderr=log)
    url = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            if httpx.get(url + "/health", trust_env=False).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    else:
        proc.kill()
    if proc.poll() is not None:
        log.seek(0)
        pytest.fail("the app's server does not start:\n" + log.read()[-3000:])
    yield url
    proc.terminate()
    proc.wait(10)


@pytest.fixture
def client(app):
    with httpx.Client(base_url=app, trust_env=False, timeout=30) as c:
        yield c


@pytest.fixture(scope="session")
def browser():
    """Chromium: EDU_KI_BROWSER, an installed one, or Playwright's."""
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        if os.environ.get("CI"):
            raise
        pytest.skip("playwright is not installed")
    path = os.environ.get("EDU_KI_BROWSER") or next((p for n in ("chromium", "chromium-browser", "google-chrome") if (p := shutil.which(n))), None)
    with sync_playwright() as pw:
        try:
            b = pw.chromium.launch(executable_path=None if os.environ.get("CI") else path, args=["--no-proxy-server"])
        except Error:
            if os.environ.get("CI"):
                raise                                   # there, tests that do not run are a failure
            pytest.skip("no Chromium (playwright install chromium)")
        yield b
        b.close()


class Page:
    """The app's window, driven as a person would."""

    def __init__(self, page, services):
        self.p, self.services = page, services

    def js(self, code, arg=None):
        return self.p.evaluate(code, arg)

    def new_chat(self, model="fake/plain", folder=None, mode="ask"):
        self.js("newChat()")
        # sandboxOff: the tests must behave the same with and without bubblewrap
        self.js("([m, f, p]) => { chat.model = m; $('model').value = m; chat.workdir = f; chat.perm = p; chat.sandboxOff = true; render(); }",
                [model, str(folder) if folder else None, mode])
        self.p.wait_for_timeout(100)

    def settle(self):
        """Until the answer is there, or a question is open."""
        self.p.wait_for_timeout(120)
        self.p.wait_for_function("(!streaming && !titling.size) || Object.keys(pending).length", timeout=30000)
        self.p.wait_for_function("!streaming || Object.keys(pending).length", timeout=30000)
        self.js("chat.saving")                          # and it is saved
        self.p.wait_for_timeout(120)

    def ask(self, text, wait=True):
        self.p.fill("#input", text)
        self.p.keyboard.press("Enter")
        if wait:
            self.settle()

    def shown(self):
        return [m.query_selector(".body").inner_text() if m.query_selector(".body") else "" for m in self.p.query_selector_all("#log .msg")]

    def questions(self):
        return self.js("branch().filter(m => m.role === 'user').map(m => m.content)")

    def act(self, index, action):
        m = self.p.query_selector_all("#log .msg")[index]
        m.hover()
        m.query_selector(action if action.startswith("[") else f"[data-ma={action}]").click()
        self.p.wait_for_timeout(120)

    def confirm(self, yes=True):
        """Answers the dialog; returns its text."""
        self.p.wait_for_selector("#dialog.on")
        text = self.p.inner_text("#dTitle") + "\n" + self.p.inner_text("#dText")
        self.p.click("#dOk" if yes else "#dCancel")
        self.p.wait_for_timeout(350)
        return text

    def last(self):
        return self.js("chat.history.messages[chat.history.currentId]")

    def call(self):
        return self.js("(() => { const c = branch().pop().steps.flatMap(s => s.calls).pop(); return {status: c.status, check: c.check, result: c.result}; })()")

    def reopen(self):
        self.js("chat.saving")
        cid, provider, source = self.js("[chat.id, chat.provider, chat.source]")
        self.p.reload()
        self.ready()
        self.js("([i, p, s]) => openChat(i, p, s)", [cid, provider, source])
        self.p.wait_for_timeout(200)

    def ready(self):
        self.p.wait_for_function("typeof chat !== 'undefined' && chat && MODEL_META['fake/plain'] && MODEL_META['ow/web']", timeout=20000)
        self.p.wait_for_timeout(300)


@pytest.fixture
def page(browser, app, services):
    ctx = browser.new_context(viewport={"width": 1100, "height": 800})
    p, errors = ctx.new_page(), []
    p.on("pageerror", lambda e: errors.append(str(e)))
    # the app's own window, as far as the page can tell: what it is sent is kept in window.posted
    p.add_init_script("window.posted = []; window.webkit = {messageHandlers: {shell: {postMessage: m => window.posted.push(JSON.parse(m))}}}")
    p.goto(app)
    w = Page(p, services)
    w.ready()
    yield w
    ctx.close()
    assert not errors, "JavaScript errors: " + "; ".join(errors)


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "projekt"
    f.mkdir()
    (f / "a.txt").write_text("alt")
    return f
