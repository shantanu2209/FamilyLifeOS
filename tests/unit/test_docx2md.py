import importlib.util
import zipfile
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "tools" / "docx2md.py"


def _load_docx2md():
    spec = importlib.util.spec_from_file_location("docx2md", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


docx2md = _load_docx2md()

DOC_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _write_docx(path: Path, body_xml: str, styles_xml: str | None = None) -> Path:
    document = f'<?xml version="1.0" encoding="UTF-8"?><w:document {DOC_NS}><w:body>{body_xml}</w:body></w:document>'
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", document)
        if styles_xml is not None:
            zf.writestr(
                "word/styles.xml",
                f'<?xml version="1.0" encoding="UTF-8"?><w:styles {DOC_NS}>{styles_xml}</w:styles>',
            )
    return path


def _p(text: str, style: str | None = None, font: str | None = None, bold: bool = False) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    rpr_parts = []
    if font:
        rpr_parts.append(f'<w:rFonts w:ascii="{font}"/>')
    if bold:
        rpr_parts.append("<w:b/>")
    rpr = f"<w:rPr>{''.join(rpr_parts)}</w:rPr>" if rpr_parts else ""
    return f"<w:p>{ppr}<w:r>{rpr}<w:t>{text}</w:t></w:r></w:p>"


def test_guess_lang_detects_supported_languages() -> None:
    assert docx2md.guess_lang("CREATE TABLE items (id INT);") == "sql"
    assert docx2md.guess_lang("def hello():\n    return 1") == "python"
    assert docx2md.guess_lang('{"key": "value"}') == "json"
    assert docx2md.guess_lang("local x = 1\nif x then return x end") == "lua"
    assert docx2md.guess_lang("host: localhost\nport: 5432") == "yaml"
    assert docx2md.guess_lang("plain text output") == "text"


def test_flush_code_strips_common_indent_and_uses_quad_fence_for_backticks() -> None:
    buf = ["    line1", "      line2", "    ```nested```"]
    out: list[str] = []
    docx2md.flush_code(buf, out)
    assert buf == []
    assert out == ["````text", "line1\n  line2\n```nested```", "````", ""]


def test_convert_preserves_headings_with_shift_code_tables_and_callouts(tmp_path: Path) -> None:
    body = "".join(
        [
            _p("Doc Title", style="Title"),
            _p("Section", style="Heading1"),
            _p("def run(): pass", font="Consolas"),
            "<w:tbl><w:tr><w:tc>" + _p("Note text") + "</w:tc></w:tr></w:tbl>",
            "<w:tbl>"
            "<w:tr><w:tc>" + _p("A") + "</w:tc><w:tc>" + _p("B") + "</w:tc></w:tr>"
            "<w:tr><w:tc>" + _p("1|2") + "</w:tc><w:tc>" + _p("3") + "</w:tc></w:tr>"
            "</w:tbl>",
        ]
    )
    src = _write_docx(tmp_path / "sample.docx", body)
    md = docx2md.convert(str(src), shift=1)
    lines = md.splitlines()

    assert "# Doc Title" in lines
    assert "## Section" in lines
    assert "```python\ndef run(): pass\n```" in md
    assert "> Note text" in md
    assert "| A | B |\n|---|---|\n| 1\\|2 | 3 |" in md


def test_fix_toc_formats_numbered_entries_with_summary() -> None:
    raw = "# Table of Contents\n**1. Overview**\nFirst summary line\n# Next Section\nBody"
    fixed = docx2md.fix_toc(raw)
    assert "- **1. Overview** — First summary line" in fixed
    assert "# Next Section\nBody" in fixed


def test_convert_applies_fix_toc(tmp_path: Path) -> None:
    body = "".join(
        [
            _p("Table of Contents", style="Heading1"),
            _p("1. Overview", bold=True),
            _p("First summary line"),
            _p("Next Section", style="Heading1"),
            _p("Body"),
        ]
    )
    src = _write_docx(tmp_path / "toc.docx", body)
    md = docx2md.convert(str(src))
    lines = md.splitlines()
    assert "# Table of Contents" in lines
    assert "- **1. Overview** — First summary line" in lines
    assert "# Next Section" in lines
    assert "Body" in lines


def test_cli_requires_two_arguments_and_converts_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert docx2md.main([]) == 1
    assert "Usage:" in capsys.readouterr().out

    src = _write_docx(tmp_path / "in.docx", _p("Hello", style="Title"))
    dst = tmp_path / "out.md"
    assert docx2md.main([str(src), str(dst)]) == 0
    assert dst.read_text(encoding="utf-8") == "# Hello\n"
    assert "H1=1" in capsys.readouterr().out


def test_convert_rejects_invalid_zip_input(tmp_path: Path) -> None:
    bad = tmp_path / "not_a_docx.docx"
    bad.write_text("not a zip archive", encoding="utf-8")
    with pytest.raises(zipfile.BadZipFile):
        docx2md.convert(str(bad))


def test_guess_lang_labels_lua_redis_call_as_lua() -> None:
    code = (
        "local key = KEYS[1]\n"
        "local value = redis.call('GET', key)\n"
        "if value then return redis.call('SET', key, 'new') end\n"
    )
    assert docx2md.guess_lang(code) == "lua"


def test_guess_lang_keeps_python_redis_client_as_python() -> None:
    code = (
        "import redis\n"
        "client = redis.Redis(host='localhost')\n"
        "client.set('demo', 'value')\n"
    )
    assert docx2md.guess_lang(code) == "python"
