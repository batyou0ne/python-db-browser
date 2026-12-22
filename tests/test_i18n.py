import ast
import re
from pathlib import Path

from dbbrowser.core.query import DISPLAY_FORMATS
from dbbrowser.ui.tr import TURKISH

UI = Path(__file__).parent.parent / "dbbrowser" / "ui"


def source_strings():
    out = {"System language", *DISPLAY_FORMATS}
    for file in UI.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "T" \
                    and isinstance(node.args[0], ast.Constant):
                out.add(node.args[0].value)
    return out


def test_turkish_is_complete():
    strings = source_strings()
    assert strings - TURKISH.keys() == set()
    assert TURKISH.keys() - strings == set(), "unused entries"


def test_placeholders_match():
    for en, tr in TURKISH.items():
        assert sorted(re.findall(r"%\d", en)) == sorted(re.findall(r"%\d", tr)), en
