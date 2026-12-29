"""Messages: versions, forks, deleting; with chats kept by Open WebUI and by the app."""
import pytest

BOTH = pytest.mark.parametrize("model", ["ow/web", "fake/plain"])


def stored(page):
    """The chat as it is stored, not as the window has it."""
    h = page.js("async () => (await (await fetch(chatUrl(chat))).json()).chat.history")
    m = h["messages"]
    assert all(x.get("parentId") in m or not x.get("parentId") for x in m.values()), "a message without its parent"
    return sorted(x["content"][:9] for x in m.values()), (m.get(h["currentId"]) or {}).get("content")


@BOTH
def test_editing_and_regenerating_keep_the_versions(page, model):
    page.new_chat(model)
    page.ask("Frage A")
    page.ask("Frage B")
    page.act(2, "edit")
    page.p.fill("#editBox", "verworfen")
    page.p.keyboard.press("Escape")
    assert page.questions() == ["Frage A", "Frage B"]
    page.act(2, "edit")
    page.p.fill("#editBox", "Frage C")
    page.p.keyboard.press("Enter")
    page.settle()
    assert page.questions() == ["Frage A", "Frage C"]
    assert "Frage B" not in str(page.services.questions()[-1]["messages"])
    page.act(3, "regen")
    page.settle()
    page.reopen()
    assert page.questions() == ["Frage A", "Frage C"]
    assert page.js("siblings(branch()[2]).length") == 2 and page.js("siblings(branch()[3]).length") == 2
    page.act(2, "[data-sib='-1']")
    assert page.questions() == ["Frage A", "Frage B"]


@BOTH
def test_deleting_the_answer_and_getting_a_new_one(page, model):
    page.new_chat(model)
    page.ask("Frage A")
    page.ask("Frage B")
    assert [bool(m.query_selector("[data-ma=del]")) for m in page.p.query_selector_all("#log .msg")] == [False, False, True, True]
    page.act(3, "del")
    page.confirm(yes=False)
    assert len(page.shown()) == 4
    page.act(3, "del")
    page.confirm()
    page.reopen()                                    # Open WebUI brings back what it was not told to delete
    assert len(page.shown()) == 3 and len(stored(page)[0]) == 3
    page.p.click(".again button")
    page.settle()
    assert len(page.shown()) == 4 and not page.p.query_selector(".again") and len(stored(page)[0]) == 4


@BOTH
def test_deleting_the_question(page, model):
    page.new_chat(model)
    page.ask("Frage A")
    page.ask("Frage B")
    page.act(2, "edit")
    page.p.fill("#editBox", "Frage C")
    page.p.keyboard.press("Enter")
    page.settle()
    page.act(3, "regen")
    page.settle()
    page.act(2, "del")
    assert "eine weitere Nachricht" in page.confirm()        # the other answer
    assert page.questions() == ["Frage A", "Frage B"]        # the version that stays
    page.act(2, "del")
    page.confirm()
    assert page.questions() == ["Frage A"] and len(stored(page)[0]) == 2
    page.act(0, "del")
    page.confirm()
    assert page.shown() == [] and stored(page) == ([], None)
    page.ask("Neu")
    assert len(stored(page)[0]) == 2


def test_two_questions_in_a_row_go_as_one(page):
    page.new_chat()
    page.ask("Frage A")
    page.act(1, "del")
    page.confirm()
    page.ask("Frage B")
    asked = [m for m in page.services.questions()[-1]["messages"] if m["role"] != "system"]
    assert [m["role"] for m in asked] == ["user"] and "Frage A" in asked[0]["content"] and "Frage B" in asked[0]["content"]


@pytest.mark.parametrize("trouble", ["broken", "unknown call"])
def test_not_deleted_there_is_not_deleted_here(page, trouble):
    page.new_chat("ow/web")
    page.ask("Frage A")
    page.services.broken, page.services.knows_delete = trouble == "broken", trouble != "unknown call"
    page.act(1, "del")
    page.confirm()
    page.p.wait_for_timeout(500)
    assert "Nicht gelöscht" in page.confirm()
    page.services.broken = False
    page.js("chat.saving")
    page.reopen()
    assert len(page.shown()) == 2 and len(stored(page)[0]) == 2


@BOTH
def test_forks(page, model):
    page.new_chat(model)
    page.ask("Frage A")
    page.ask("Frage B")
    first = page.js("chat.id")
    page.act(1, "fork")
    page.js("chat.saving")
    page.ask("Im Abzweig")
    assert page.questions() == ["Frage A", "Im Abzweig"] and page.js("chat.id") != first
    page.js("([i, p, s]) => openChat(i, p, s)", [first, model.split("/")[0], page.js("chat.source")])
    assert page.questions() == ["Frage A", "Frage B"]
    page.act(2, "fork")
    assert page.questions() == ["Frage A"] and page.p.input_value("#input") == "Frage B"


def test_a_fork_still_being_saved(page):
    page.new_chat("ow/web")
    page.ask("Anderer Chat")
    other = page.js("chat.id")
    page.new_chat("ow/web")
    page.ask("Original")
    page.services.slow_new = 1.0
    before = len(page.services.chats)
    page.act(1, "fork")
    page.ask("Sofort")
    assert len(page.services.chats) == before + 1            # was created twice
    page.act(3, "fork")
    page.js("([i, p, s]) => openChat(i, p, s)", [other, "ow", "openwebui"])
    page.p.wait_for_timeout(1500)
    assert page.js("chat.id") == other                       # was given the id of the fork
    page.ask("Nachtrag")
    assert stored(page)[0].count("Nachtrag") == 1 and page.questions() == ["Anderer Chat", "Nachtrag"]
