"""Мова інтерфейсу й звіту.

Тексти в коді написано українською, вони ж є ключами. Переклад на іншу мову лежить у
locale/<код>.json як пари «український текст: переклад». Відсутній переклад показується українською.
Щоб додати мову, скопіюйте en.json, перекладіть значення й допишіть мову в LANGUAGES.
"""

from __future__ import annotations

import ctypes
import json
import locale
import os
import sys
from pathlib import Path

LANGUAGES = {"uk": "Українська", "en": "English"}
SETTINGS = Path.home() / ".pdfmrc" / "app.json"

_current = "uk"
_table: dict[str, str] = {}


def _(text: str) -> str:
    return _table.get(text, text)


def current() -> str:
    return _current


def _locale_dir() -> Path:
    # У зібраному exe дані лежать поруч із розпакованим пакетом.
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent)) / "pdfmrc"
    return base / "locale" if (base / "locale").is_dir() else Path(__file__).with_name("locale")


def set_language(code: str) -> None:
    global _current, _table
    code = code if code in LANGUAGES else "uk"
    table = {}
    if code != "uk":
        try:
            table = json.loads((_locale_dir() / f"{code}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            code = "uk"
    _current, _table = code, table


def system_language() -> str:
    """Мова Windows, якщо ми її знаємо. Українську й російську системи вважаємо українськими."""
    names = []
    if os.name == "nt":
        try:
            names.append(locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), ""))
        except (AttributeError, OSError):
            pass
    names += [locale.getlocale()[0] or "", os.environ.get("LANG", "")]
    for name in names:
        code = name.lower()[:2]
        if code in ("uk", "ru"):
            return "uk"
        if code in LANGUAGES:
            return code
    return "en" if any(names) else "uk"


def saved_language(path: Path = SETTINGS) -> str | None:
    try:
        code = json.loads(path.read_text(encoding="utf-8-sig")).get("language")
    except (OSError, ValueError, AttributeError):
        return None
    return code if code in LANGUAGES else None


def app_settings(path: Path = SETTINGS) -> dict:
    """Загальні налаштування програми (мова, оновлення) з ~/.pdfmrc/app.json."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_app_setting(key: str, value, path: Path = SETTINGS) -> None:
    data = app_settings(path)
    data[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def save_language(code: str, path: Path = SETTINGS) -> None:
    save_app_setting("language", code, path)


def init(code: str | None = None) -> str:
    """Вмикає мову: явно задану, збережену або мову системи."""
    set_language(code or saved_language() or system_language())
    return _current
