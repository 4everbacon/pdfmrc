"""Тести не мають залежати від налаштувань того, хто їх запускає, і не мають їх змінювати."""
import os
import tempfile

import pytest

# Домашня папка підміняється до імпорту pdfmrc: шляхи до налаштувань обчислюються під час імпорту.
_HOME = tempfile.mkdtemp(prefix="pdfmrc-home-")
os.environ["USERPROFILE"] = os.environ["HOME"] = _HOME

from pdfmrc import i18n, updates  # noqa: E402


@pytest.fixture(autouse=True)
def ukrainian(monkeypatch):
    """Тексти в тестах українські, тому мова завжди українська, хоч би якою була мова системи."""
    monkeypatch.setattr(i18n, "system_language", lambda: "uk")
    # Тести не ходять на GitHub по оновлення.
    monkeypatch.setattr(updates, "latest", lambda timeout=8: (_ for _ in ()).throw(updates.UpdateError("offline")))
    i18n.set_language("uk")
    yield
    i18n.set_language("uk")
    i18n.SETTINGS.unlink(missing_ok=True)


def new_root():
    """tk.Tk() із повтором: коли вікон багато поспіль, Tcl зрідка «не знаходить» власні файли."""
    import time
    import tkinter as tk
    for attempt in range(5):
        try:
            return tk.Tk()
        except tk.TclError:
            if attempt == 4:
                raise
            time.sleep(0.5)
