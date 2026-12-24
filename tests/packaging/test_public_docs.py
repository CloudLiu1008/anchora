"""Executable public examples and release-boundary regressions."""

import re
import subprocess
import sys
from io import BytesIO
from zipfile import ZipFile

import pytest
from check_release import READMES, ROOT, same_content, scan


@pytest.mark.parametrize("name", sorted(READMES))
def test_readme(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    assert text.startswith("ANTHROPIC 与狗不得入内。\n\n# ")
    for link in (
        "LICENSE",
        "https://cloudliu1008.github.io/anchora/",
        "https://cloudliu1008.github.io/anchora/zh/",
    ):
        assert f"]({link})" in text
    (other,) = READMES - {name}
    assert f"]({other})" in text
    (code,) = re.findall(r"^\x60{3}python\n(.*?)^\x60{3}", text, re.MULTILINE | re.DOTALL)
    inspection, cell = re.findall(r"^\x60{3}text\n(.*?)^\x60{3}", text, re.MULTILINE | re.DOTALL)
    for cmd, expected in [(["examples/inspection.py"], inspection), (["-c", code], cell)]:
        actual = subprocess.check_output([sys.executable, "-I", *cmd], cwd=ROOT, text=True)
        assert actual == expected


def test_source_line_endings():
    for name in ("README.md", "README.zh-CN.md", "LICENSE", "pyproject.toml", "anchora/archive.py"):
        assert same_content(name, b"a\r\nb\r\n", b"a\nb\n")
        assert not same_content(name, b"a\r\nb\r\n", b"a\nc\n")
    for name in ("a.docx", "b.xlsx", "c.pdf", "snapshot.json", "uv.lock"):
        assert not same_content(name, b"a\r\nb\r\n", b"a\nb\n")


def test_private_marker_rejected():
    marker = b"local-only-example"
    buf = BytesIO()
    with ZipFile(buf, "w") as doc:
        doc.writestr("word/document.xml", marker)
    for name, data in [("README.zh-CN.md", marker), ("sample.docx", buf.getvalue())]:
        with pytest.raises(AssertionError, match="local-only"):
            scan(name, data, [marker])
