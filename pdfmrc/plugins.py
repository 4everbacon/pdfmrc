"""Розширення: власні дії над готовими файлами, які не входять у саму програму.

Розширення — це файл *_plugin.py у папці ~/.pdfmrc/plugins або в одній з папок, перелічених у налаштуванні
"plugin_dirs" (~/.pdfmrc/app.json). Програма імпортує кожен такий файл, а саму папку додає до sys.path, тож
розширення може мати поруч власні модулі: їх імпортує саме розширення.

Що розширення може оголосити:

    def result_actions(paths: list[pathlib.Path]) -> list[tuple[str, str, Callable]]:
        '''Кнопки для вікна «Готово»: (напис, пояснення, дія). Дія отримує (paths, вікно) і може
        повернути текст, який вікно покаже під кнопками.'''

    def settings() -> list[tuple[str, str, bool]]:
        '''Прапорці для вікна ⚙: (ключ у ~/.pdfmrc/app.json, напис, типове значення).
        Значення розширення читає саме: pdfmrc.i18n.app_settings().get(ключ, типове).'''

Розширення працює з тими самими правами, що й програма, тож кладіть туди лише свій код.
У зібраній програмі розширенню доступні лише модулі, які в неї вшито.
"""

from __future__ import annotations

import importlib.util
import sys
import traceback
from pathlib import Path
from types import ModuleType
from typing import Callable

from . import i18n

PLUGIN_DIR = Path.home() / ".pdfmrc" / "plugins"
SETTING = "plugin_dirs"

Action = tuple[str, str, Callable]

_loaded: list[ModuleType] | None = None
errors: list[str] = []      # «назва: подробиці»; назву показує вікно «Готово»


def plugin_dirs() -> list[Path]:
    extra = i18n.app_settings().get(SETTING) or []
    dirs = [PLUGIN_DIR] + [Path(d) for d in extra if isinstance(d, str) and d.strip()]
    return [d for d in dirs if d.is_dir()]


def load(force: bool = False) -> list[ModuleType]:
    """Імпортує розширення один раз; помилки збирає в errors, а не зупиняє програму."""
    global _loaded
    if _loaded is not None and not force:
        return _loaded
    _loaded, errors[:] = [], []
    for folder in plugin_dirs():
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        for path in sorted(folder.glob("*_plugin.py")):
            name = f"pdfmrc_plugin_{path.stem}"
            try:
                spec = importlib.util.spec_from_file_location(name, path)
                module = importlib.util.module_from_spec(spec)
                sys.modules[name] = module
                spec.loader.exec_module(module)
                _loaded.append(module)
            except Exception:
                sys.modules.pop(name, None)
                errors.append(f"{path.name}: {path}\n{traceback.format_exc(limit=3)}")
    return _loaded


def settings() -> list[tuple[str, str, bool]]:
    found = []
    for module in load():
        hook = getattr(module, "settings", None)
        if not callable(hook):
            continue
        try:
            found += [(str(key), str(label), bool(default)) for key, label, default in hook() or []]
        except Exception:
            errors.append(f"{module.__name__}: {traceback.format_exc(limit=3)}")
    return found


def result_actions(paths: list[Path]) -> list[Action]:
    actions: list[Action] = []
    for module in load():
        hook = getattr(module, "result_actions", None)
        if not callable(hook):
            continue
        try:
            actions += [a for a in hook(list(paths)) or [] if len(a) == 3 and callable(a[2])]
        except Exception:
            errors.append(f"{module.__name__}: {traceback.format_exc(limit=3)}")
    return actions
