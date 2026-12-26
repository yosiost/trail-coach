"""Markdown in coach replies (#54): the parser in frontend/js/markdown.js."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

MARKDOWN_JS = Path(__file__).parents[1] / "frontend/js/markdown.js"


def _call(function, text):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = f"{MARKDOWN_JS.read_text()}\nconsole.log(JSON.stringify({function}({json.dumps(text)})))"
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=10, check=True)
    return json.loads(out.stdout)


def test_table_list_heading_and_paragraph():
    blocks = _call("parseMarkdown", "## Week\nTwo lines\nof text\n\n| Day | km |\n|---|---:|\n| Mon | 8 |\n\n"
                                    "1. one\n2. two\n   - nested")
    assert [b["type"] for b in blocks] == ["heading", "para", "table", "list"]
    assert blocks[1]["text"] == "Two lines\nof text"
    assert blocks[2]["head"] == ["Day", "km"] and blocks[2]["rows"] == [["Mon", "8"]]
    assert blocks[3]["ordered"] and [i["depth"] for i in blocks[3]["items"]] == [0, 0, 1]


def test_code_block_keeps_markdown_characters():
    assert _call("parseMarkdown", "```\n- **x**\n```") == [{"type": "code", "text": "- **x**"}]


def test_half_streamed_reply_stays_text():
    assert _call("parseMarkdown", "| Day | km |") == [{"type": "para", "text": "| Day | km |"}]
    assert _call("parseInline", "run **ea") == [["text", "run **ea"]]


def test_inline_bold_and_code_only():
    assert _call("parseInline", "**Easy** `Z2` sleep_score 5*3*2") == [
        ["strong", "Easy"], ["text", " "], ["code", "Z2"], ["text", " sleep_score 5*3*2"]]


def test_renderer_never_uses_inner_html():
    assert "innerHTML" not in MARKDOWN_JS.read_text()


def test_divider_lines():
    blocks = _call("parseMarkdown", "a\n---\n* * *\n- item")
    assert [b["type"] for b in blocks] == ["para", "rule", "rule", "list"]
