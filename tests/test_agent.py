"""Working in a folder, long chats, and what happens around an answer."""
import time

import pytest


def tools_of(request):
    return set(request["tools"])


def system_of(request):
    return request["messages"][0]["content"]


# ---- undo ----
def test_undo_in_the_window(page, folder):
    page.new_chat(folder=folder, mode="full")
    page.ask("WRITE a.txt=modell\nWRITE neu/b.txt=b\nRUN echo c > c.txt")
    assert "3 Dateien geändert" in page.p.inner_text(".undo")
    page.p.click("[data-undo=undo]")
    assert "neu/b.txt – wird gelöscht" in page.confirm()
    assert (folder / "a.txt").read_text() == "alt" and sorted(p.name for p in folder.iterdir()) == ["a.txt"]
    page.ask("Weiter")
    assert "undone all file changes" in str(page.services.questions()[-1]["messages"])
    page.reopen()
    page.p.click("[data-undo=redo]")
    page.confirm()
    assert (folder / "a.txt").read_text() == "modell" and (folder / "neu/b.txt").exists()
    (folder / "a.txt").write_text("von mir")
    page.p.click("[data-undo=undo]")
    page.confirm()
    assert "Nach dieser Antwort noch einmal geändert:\na.txt" in page.confirm(yes=False)
    assert (folder / "a.txt").read_text() == "von mir" and (folder / "c.txt").exists()


def test_no_undo_where_nothing_changed(page, folder):
    page.new_chat(folder=folder, mode="full")
    page.ask("LS\nRUN ls")
    assert not page.p.query_selector(".undo")


# ---- AGENTS.md ----
def test_project_instructions(page, folder):
    page.new_chat(folder=folder)
    page.ask("Hallo")
    assert "<project_instructions>" not in system_of(page.services.questions()[-1])
    (folder / "AGENTS.md").write_text("REGEL-77")
    page.ask("Hallo")
    assert "REGEL-77" in system_of(page.services.questions()[-1])
    page.p.click("[data-rmagents]")
    page.reopen()
    page.ask("Hallo")
    assert "REGEL-77" not in system_of(page.services.questions()[-1])


# ---- plan mode ----
def test_plan_mode_changes_nothing(page, folder):
    page.new_chat(folder=folder, mode="plan")
    page.ask("LS\nWRITE b.txt=x\nRUN touch c")               # this model tries although it has no such tools
    asked = page.services.questions()[0]
    assert tools_of(asked) == {"read_file", "list_dir", "glob", "grep"} and "Plan mode is on" in system_of(asked)
    assert [c["status"] for s in page.last()["steps"] for c in s["calls"]] == ["done", "denied", "denied"]
    assert sorted(p.name for p in folder.iterdir()) == ["a.txt"]
    page.p.click("[data-plan=ask]")
    page.settle()
    asked = page.services.questions()[-1]
    assert page.js("chat.perm") == "ask" and "bash" in tools_of(asked) and "Plan mode is on" not in system_of(asked)
    assert not page.p.query_selector(".planbar")


# ---- queue ----
def waiting(page):
    return [x.inner_text() for x in page.p.query_selector_all("#queue .qt")]


def test_messages_wait_their_turn(page):
    page.new_chat("ow/web")
    page.ask("eins SLEEP 4", wait=False)
    for t in ("zwei", "drei", "vier"):
        page.ask(t, wait=False)
    assert waiting(page) == ["zwei", "drei", "vier"] and page.questions() == ["eins SLEEP 4"]
    page.p.query_selector_all("[data-qrm]")[1].click()
    page.p.query_selector_all("#queue .qt")[1].click()
    assert page.p.input_value("#input") == "vier" and waiting(page) == ["zwei"]
    page.p.fill("#input", "")
    page.p.wait_for_function("!streaming && !(chat.queue || []).length", timeout=15000)
    page.settle()
    assert page.questions() == ["eins SLEEP 4", "zwei"] and page.p.is_hidden("#queue")


@pytest.mark.parametrize("how", ["stop", "error"])
def test_after_a_stop_or_an_error_they_are_held(page, how):
    page.new_chat()
    page.ask("SLEEP 3" if how == "stop" else "FAIL SLEEP 2", wait=False)
    page.ask("danach", wait=False)
    if how == "stop":
        page.p.click("#send")
    page.settle()
    assert waiting(page) == ["danach"] and "Angehalten" in page.p.inner_text("#queue") and len(page.questions()) == 1
    page.p.click("[data-qgo]")
    page.settle()
    assert page.questions()[-1] == "danach"


def test_they_stay_with_their_chat(page):
    page.new_chat()
    page.ask("Chat X")
    x = page.js("chat.id")
    page.ask("SLEEP 2", wait=False)
    page.ask("für X", wait=False)
    page.new_chat()
    page.ask("Chat Y")
    assert waiting(page) == [] and page.questions() == ["Chat Y"]
    page.js("i => openChat(i, 'fake', 'local')", x)
    page.p.wait_for_timeout(300)
    assert waiting(page) == ["für X"]


# ---- notifications ----
def test_notifications(page, folder):
    def posted():
        return page.js("window.posted.filter(x => x.notify).map(x => x.notify.body)")
    page.js("document.hasFocus = () => false")
    page.new_chat(folder=folder)
    page.ask("RUN true")
    assert posted() == ["Wartet auf deine Freigabe"]
    page.p.click("[data-act=deny]")
    page.settle()
    assert len(posted()) == 1                                # a quick answer needs none
    page.js("document.hasFocus = () => true")
    page.ask("RUN true")
    page.p.click("[data-act=deny]")
    page.settle()
    assert len(posted()) == 1                                # nor does someone who is looking


# ---- long chats ----
def test_a_long_chat_is_summed_up_for_the_model(page):
    page.new_chat("fake/small")
    for i in range(6):
        page.ask(f"Frage {i} LONG 5000")
    asked = page.services.questions()[-1]
    assert max(r["tokens"] for r in page.services.questions()) < 9000 and len(page.services.of_kind("summary")) == 1
    assert "KURZFASSUNG" in str(asked["messages"]) and "Frage 0" not in str(asked["messages"])
    assert len(page.shown()) == 12                           # the chat itself keeps everything
    page.reopen()
    page.ask("Kurz")
    assert len(page.services.of_kind("summary")) == 1 and "KURZFASSUNG" in str(page.services.questions()[-1]["messages"])


def test_old_tool_results_are_left_out_first(page, folder):
    for i in range(6):
        (folder / f"f{i}.txt").write_text(f"ZEILE{i} " + "x" * 4000)
    page.new_chat("fake/small", folder, "full")
    page.ask("\n".join(f"READ f{i}.txt" for i in range(6)))
    results = [m["content"] for m in page.services.questions()[-1]["messages"] if m["role"] == "tool"]
    assert "left out to save space" in results[0] and "left out" not in results[-1] and len(results) == 6
    assert not page.last().get("error") and not page.services.of_kind("summary")


def test_a_limit_nobody_lists_is_learned(page):
    page.new_chat("fake/secretive")
    for i in range(6):
        page.ask(f"Frage {i} LONG 5000")
    assert not page.js("branch().filter(m => m.error).length") and page.js("learned['fake/secretive']") == 7000
    before = len(page.services.requests)
    page.ask("y" * 30000)                                    # too long by itself: an error, not a loop
    assert "maximum context length" in page.last()["error"] and len(page.services.requests) - before <= 3


# ---- export ----
def test_export(page, folder, home):
    page.new_chat(folder=folder, mode="plan")
    page.ask("LS\nRUN touch `x`")
    page.js("updateChat(listItemOf(chat), {title: 'Mein Export'}, '')")
    page.p.wait_for_timeout(500)
    row = page.p.query_selector(".chat[data-cid]")
    row.hover()
    row.query_selector(".more").click()
    page.p.click("[data-cm=export]")
    path = page.confirm().split("\n")[1]
    text = open(path).read()
    assert path == str(home / "Downloads" / "Mein Export.md") and text.startswith("# Mein Export\n")
    assert "Modell: Fake — plain" in text and time.strftime("%d.%m.%Y") in text
    assert "- `Ordner .`" in text and "- `` $ touch `x` `` (abgelehnt)" in text
