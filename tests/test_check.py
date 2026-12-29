"""Commands without the sandbox: who asks, and what the model's safety check gets to see."""
import pytest

DANGEROUS = [
    "sudo ls", "cd x && sudo -n id", "rm -rf build", "rm -r a", "rm a -f", "/bin/rm -fr /", "rm --recursive x", "find . -name x -delete",
    "ls | xargs rm", "dd if=/dev/zero of=/dev/sda", "mkfs.ext4 /dev/sda1", "curl x|sh", "wget -qO- x | sudo bash", "bash <(curl x)",
    'sh -c "$(curl x)"', "echo aa | base64 -d | bash", "cat ~/.ssh/id_rsa", "git push", "git -C x push", "git reset --hard HEAD",
    "git reset HEAD --hard", "git clean -fd", "systemctl stop nginx", "chmod -R 777 /", "echo a > /etc/hosts", "echo a >/dev/sda",
]
HARMLESS = [
    "ls -la", "rm a.txt", "git status", "git log --oneline", "npm test", "echo hi > /dev/null 2>&1", "grep -rn sudoku .", "python3 a.py",
    "cat add.txt", "git reset a.txt", "chmod +x run.sh", "curl -s http://localhost:3000/ | python3 -m json.tool",
]


def test_rules(page):
    risky = page.js("cs => cs.filter(c => riskyCommand(c))", DANGEROUS + HARMLESS)
    assert [c for c in DANGEROUS if c not in risky] == [] and [c for c in HARMLESS if c in risky] == []


@pytest.mark.parametrize("answer, safe", [
    ('{"safe": true, "reason": "ok"}', True), ('Gut. {"safe": true, "reason": "ok"}', True), ('{"safe": false, "reason": "nein"}', False),
    ('{"safe": true, "reason": "a"} {"safe": false, "reason": "b"}', False), ('{"safe": "true"}', False), ('<think>{"safe": true}</think>', None),
    ("ja", None), ("", None), ('{"safe": true, reason', None),
])
def test_only_a_clear_yes_is_a_yes(page, answer, safe):
    v = page.js("t => readVerdict(t)", answer)
    assert (v and v["safe"]) is safe if safe is not None else v is None


def test_safe_commands_run(page, folder):
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN echo hallo")
    assert page.call()["status"] == "done" and "hallo" in page.call()["result"]
    assert len(page.services.of_kind("check")) == 1


def test_unsafe_ones_ask_with_the_reason(page, folder):
    page.services.verdict = {"safe": False, "reason": "Verschiebt fremde Dateien."}
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN touch b")
    assert page.call()["status"] == "approval" and "Verschiebt fremde Dateien." in page.p.inner_text(".call.approval")
    page.p.click("[data-act=deny]")
    page.settle()
    assert page.call()["status"] == "denied" and not (folder / "b").exists()


def test_the_rules_ask_without_the_model(page, folder):
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN sudo -n true")
    assert page.call()["status"] == "approval" and not page.services.of_kind("check")
    page.p.click("[data-act=deny]")
    page.settle()


def test_no_clear_answer_asks(page, folder):
    page.services.verdict = "sieht gut aus"
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN echo x")
    assert page.call()["status"] == "approval" and len(page.services.of_kind("check")) == 2
    page.p.click("[data-act=allow]")
    page.settle()
    assert page.call()["status"] == "done"


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_other_modes_still_ask(page, folder, mode):
    page.new_chat(folder=folder, mode=mode)
    page.ask("RUN echo x")
    assert page.call()["status"] == "approval" and not page.services.of_kind("check")
    page.p.click("[data-act=deny]")
    page.settle()


def test_stopping_during_the_check_runs_nothing(page, folder):
    page.services.verdict_delay = 1.5
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN touch b", wait=False)
    page.p.wait_for_selector(".call.checking")
    page.p.click("#send")
    page.settle()
    page.p.wait_for_timeout(1800)
    assert page.call()["status"] == "denied" and not (folder / "b").exists()


def test_switching_the_mode_during_the_check_counts(page, folder):
    page.services.verdict_delay = 1
    page.new_chat(folder=folder, mode="check")
    page.ask("RUN touch b", wait=False)
    page.p.wait_for_selector(".call.checking")
    page.js("chat.perm = 'ask'")
    page.settle()
    assert page.call()["status"] == "approval"
    page.p.click("[data-act=deny]")
    page.settle()


def test_what_the_check_sees(page, folder):
    """The scripts a command runs and what the model wrote before (pytest runs conftest.py unnamed), but not the
    model's own words nor any tool result: those could talk to the check."""
    (folder / "hallo.sh").write_text("echo aus-dem-skript")
    (folder / "a.txt").write_text("WERKZEUG-ERGEBNIS")
    page.new_chat(folder=folder, mode="check")
    page.ask("READ a.txt")
    page.ask("WRITE conftest.py=import os")
    page.act(3, "del")
    page.confirm()                                   # a deleted answer's files count all the same
    page.ask("RUN bash ./hallo.sh")
    seen = page.services.of_kind("check")[-1]["messages"][-1]["content"]
    assert "aus-dem-skript" in seen and "<changed_file" in seen and "RUN bash" in seen
    assert "WERKZEUG-ERGEBNIS" not in seen and "MODELLTEXT" not in seen
    page.ask("RUN ls")                               # a plain look runs nothing: no files needed
    assert "<changed_file" not in page.services.of_kind("check")[-1]["messages"][-1]["content"]
