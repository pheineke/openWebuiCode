"""The app's server over HTTP."""
import pytest


@pytest.mark.parametrize("window", [
    {"Origin": "{app}", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Referer": "{app}/"},     # Chromium
    {"Origin": "{app}"},                                                                                    # WebKit
    {},
])
def test_open_webui_sees_one_origin_its_own(client, app, services, window):
    """The window's headers must not travel on beside those for Open WebUI: joined by its front proxy they read
    "same-origin, same-origin", and it answers 403 "Invalid request origin." to every save."""
    headers = {k: v.format(app=app) for k, v in window.items()}
    r = client.post("/ow/v1/chats/new?provider=ow", headers=headers, json={"chat": {"title": "x", "history": {"messages": {}, "currentId": None}}})
    assert r.status_code == 200, r.text
    assert services.saves[-1]["origin"] == services.url and services.saves[-1]["site"] == "same-origin"


def test_other_sites_are_refused(client):
    assert client.get("/app/status", headers={"Origin": "https://example.org"}).status_code == 403
    assert client.get("/app/status", headers={"Host": "example.org"}).status_code == 403


def test_models_with_their_limits(client):
    models = {m["id"]: m["context"] for p in client.get("/app/models").json()["providers"] for m in p["models"]}
    assert models == {"fake/plain": 0, "fake/small": 9000, "fake/secretive": 0, "ow/web": 0, "ow/web-small": 9000}


def test_export_never_replaces_a_file(client, home):
    paths = [client.post("/app/export", json={"name": "../a/b: Übung?", "text": t}).json()["path"] for t in ("eins", "zwei")]
    assert paths == [str(home / "Downloads" / n) for n in ("a b Übung.md", "a b Übung (2).md")]
    assert [open(p).read() for p in paths] == ["eins", "zwei"]
    assert client.post("/app/export", json={"name": "///", "text": ""}).json()["path"].endswith("/Chat.md")


def test_tools_stay_in_the_folder(client, folder):
    def tool(name, **args):
        return client.post("/app/tool", json={"workdir": str(folder), "name": name, "args": args}).json()
    assert tool("read_file", path="a.txt")["output"].endswith("alt")
    for path in ("../x", "/etc/hostname", ".git/hooks/pre-commit"):
        assert tool("write_file", path=path, content="x")["is_error"], path
