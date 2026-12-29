"""emulate.py: tool calls out of the text of models that get no tools."""
import json

import pytest

from edu_ki_proxy.backends import emulate
from edu_ki_proxy.backends.base import context_of

NAMES = ["list_dir", "read_file", "bash"]
TOOLS = [{"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object"}}} for n in NAMES]


def calls(text, inline=False, piece=None):
    s, shown = emulate.ToolStream(True, NAMES, inline), ""
    parts = [text] if not piece else [text[i:i + piece] for i in range(0, len(text), piece)]
    for ev in [e for p in parts for e in s.feed(p)] + s.finish():
        shown += ev[1] if ev[0] == "content" else ""
    return [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in s.calls], shown


@pytest.mark.parametrize("piece", [None, 1, 7])
@pytest.mark.parametrize("text, expected", [
    ('```tool\n{"name": "read_file", "arguments": {"path": "a"}}\n```', [("read_file", {"path": "a"})]),
    ('```json\n{"name": "list_dir", "arguments": {"path": "."}}\n```', [("list_dir", {"path": "."})]),
    # a fence inside an argument does not end the block
    ('```json\n{"name": "bash", "arguments": {"command": "echo \'```\'"}}\n```', [("bash", {"command": "echo '```'"})]),
    # the model guesses the result right behind the call: only the call counts
    ('```json\n{"name": "list_dir", "arguments": {"path": "."}}{"files": ["a"]}\n```', [("list_dir", {"path": "."})]),
])
def test_blocks(text, expected, piece):
    assert calls(text, piece=piece)[0] == expected


def test_a_call_behind_a_sentence():
    text = 'We need to list the folder.{"name": "list_dir", "arguments": {"path": "."}}'
    assert calls(text, inline=True)[0] == [("list_dir", {"path": "."})]
    assert calls(text)[0] == []                  # only for models known to do that


def test_other_json_stays_text():
    text = '```json\n{"name": "mein-paket", "version": "1.0"}\n```\n'
    found, shown = calls(text)
    assert found == [] and "mein-paket" in shown


def test_edu_ki_models_that_need_it():
    p = {"base_url": "https://chat-test.edu-ki-rlp.de"}
    assert emulate.wanted(p, "claude-sonnet-5-rptu") and emulate.wanted(p, "gpt-oss-120b")
    assert not emulate.wanted(p, "deepseek-v4.1-flash")
    assert not emulate.wanted({"base_url": "https://chat.example.org"}, "gpt-oss-120b")
    assert emulate.wanted({"base_url": "", "emulate_tools": ["Meins"]}, "meins")


def test_gpt_oss_is_not_told_about_tools():
    """Told of tools it uses its own channel for them, and EDU-KI's server loses such a call."""
    msgs = [{"role": "user", "content": "Hallo"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "1", "content": "a.txt"}]
    out = emulate.messages(msgs, TOOLS, protocol=emulate.as_protocol("gpt-oss-120b"))
    assert "```json" in out[0]["content"] and "tool" not in out[0]["content"].lower()
    assert [m["role"] for m in out] == ["system", "user", "assistant", "user"]
    assert "```tool" in emulate.messages(msgs, TOOLS)[0]["content"]


@pytest.mark.parametrize("entry, limit", [
    ({"max_input_tokens": 65536}, 65536), ({"max_model_len": 32768}, 32768), ({"openai": {"max_model_len": 9000}}, 9000),
    ({"info": {"params": {"num_ctx": 8192}}}, 8192), ({"id": "x"}, 0), ({"context_length": None}, 0), ({"info": None}, 0),
])
def test_model_limits(entry, limit):
    assert context_of(entry) == limit
