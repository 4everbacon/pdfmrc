import ast
import json
import re
from pathlib import Path

import pytest

from pdfmrc import i18n
from pdfmrc.i18n import _
from pdfmrc.scanner import ScanError, parse_address

PACKAGE = Path(i18n.__file__).parent
CYRILLIC = re.compile("[А-Яа-яІіЇїЄєҐґ]")


def texts_in_code() -> set[str]:
    """Кириличні рядки коду, крім docstring: їх показують користувачеві."""
    found = set()
    for path in PACKAGE.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        found |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                  and CYRILLIC.search(n.value) and id(n) not in docs}
    return found - set(i18n.LANGUAGES.values())


@pytest.fixture
def english():
    i18n.set_language("en")
    yield
    i18n.set_language("uk")


@pytest.mark.parametrize("code", [c for c in i18n.LANGUAGES if c != "uk"])
def test_every_text_is_translated(code):
    table = json.loads((PACKAGE / "locale" / f"{code}.json").read_text(encoding="utf-8"))
    assert sorted(texts_in_code() - table.keys()) == []
    for source, text in table.items():
        assert set(re.findall(r"\{[^}]*\}", source)) == set(re.findall(r"\{[^}]*\}", text)), source
        assert not CYRILLIC.search(text) or code == "uk", source


def test_no_f_strings_with_text():
    """Текст у f-рядку не перекласти: має бути _("… {x}").format(x=…)."""
    for path in PACKAGE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.JoinedStr):
                text = "".join(v.value for v in node.values if isinstance(v, ast.Constant))
                assert not CYRILLIC.search(text), f"{path.name}:{node.lineno}"


def test_switching_language(english):
    assert _("Сканувати") == "Scan"
    with pytest.raises(ScanError, match="enter the scanner"):
        parse_address("")
    i18n.set_language("uk")
    assert _("Сканувати") == "Сканувати"
    i18n.set_language("xx")
    assert i18n.current() == "uk"


def test_saved_language(tmp_path):
    path = tmp_path / "app.json"
    assert i18n.saved_language(path) is None
    i18n.save_language("en", path)
    assert i18n.saved_language(path) == "en"
    path.write_text("[1]", encoding="utf-8")
    assert i18n.saved_language(path) is None
