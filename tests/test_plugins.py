"""Розширення: завантаження з папки й кнопки у вікні «Готово»."""
import json
import tkinter as tk

import pytest

from pdfmrc import i18n, plugins, result_dialog

PLUGIN = '''
import helper_mod

def result_actions(paths):
    return [("Позначити", "пояснення", lambda paths, win: helper_mod.mark(paths))]
'''


@pytest.fixture(scope="module")
def root():
    """Одне вікно Tk на модуль: повторне створення Tk у тому самому процесі на Windows інколи не знаходить tk.tcl."""
    win = tk.Tk()
    win.withdraw()
    yield win
    win.destroy()


@pytest.fixture
def plugin_dir(tmp_path, monkeypatch):
    folder = tmp_path / "ext"
    folder.mkdir()
    (folder / "my_plugin.py").write_text(PLUGIN, encoding="utf-8")
    (folder / "helper_mod.py").write_text("def mark(paths):\n    return 'позначено ' + str(len(paths))\n",
                                          encoding="utf-8")
    (folder / "other.py").write_text("raise RuntimeError('не розширення, не мав завантажитися')\n",
                                     encoding="utf-8")
    settings = tmp_path / "app.json"
    settings.write_text(json.dumps({plugins.SETTING: [str(folder)]}), encoding="utf-8")
    monkeypatch.setattr(i18n.app_settings, "__defaults__", (settings,))
    monkeypatch.setattr(plugins, "PLUGIN_DIR", tmp_path / "немає")
    yield folder
    plugins.load(force=True)


def test_loads_plugins_and_their_helpers(plugin_dir, tmp_path):
    modules = plugins.load(force=True)
    assert [m.__name__ for m in modules] == ["pdfmrc_plugin_my_plugin"]
    actions = plugins.result_actions([tmp_path / "a.pdf"])
    assert [a[:2] for a in actions] == [("Позначити", "пояснення")]
    assert actions[0][2]([tmp_path / "a.pdf"], None) == "позначено 1"
    assert plugins.errors == []


def test_broken_plugin_is_reported_not_raised(plugin_dir):
    (plugin_dir / "broken_plugin.py").write_text("import модуль_якого_немає\n", encoding="utf-8")
    (plugin_dir / "bad_hook_plugin.py").write_text("def result_actions(paths):\n    raise ValueError('ой')\n",
                                            encoding="utf-8")
    plugins.load(force=True)
    actions = plugins.result_actions([])
    assert len(actions) == 1
    assert any(e.startswith("broken_plugin.py: ") for e in plugins.errors) and any("ой" in e for e in plugins.errors)


def test_result_dialog_names_broken_plugin(plugin_dir, tmp_path, root):
    (plugin_dir / "broken_plugin.py").write_text("import модуль_якого_немає\n", encoding="utf-8")
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    plugins.load(force=True)
    dialog = result_dialog.ResultDialog(root, [pdf], "Готово")
    assert "broken_plugin.py" in dialog.status.cget("text")
    dialog.close()


def test_result_dialog_shows_plugin_button(plugin_dir, tmp_path, root):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    plugins.load(force=True)
    dialog = result_dialog.ResultDialog(root, [pdf], "Готово")
    buttons = [w for w in dialog.win.winfo_children()[0].winfo_children() if w.winfo_class() == "TButton"]
    button = next(b for b in buttons if b.cget("text") == "Позначити")
    button.invoke()
    assert dialog.status.cget("text") == "позначено 1"
    dialog.close()


def test_plugin_checkbox_in_settings(plugin_dir, tmp_path, root, monkeypatch):
    from pdfmrc.settings_dialog import SettingsDialog
    with open(plugin_dir / "my_plugin.py", "a", encoding="utf-8") as f:
        f.write("\ndef settings():\n    return [('my_key', 'Мій прапорець', True)]\n")
    (plugin_dir / "bad_plugin.py").write_text("def settings():\n    return [1]\n", encoding="utf-8")
    plugins.load(force=True)
    stored = {}
    monkeypatch.setattr(i18n, "save_app_setting", stored.__setitem__)
    dialog = SettingsDialog(root, lambda code: True)
    try:
        assert list(dialog.extra) == ["my_key"] and dialog.extra["my_key"].get()
        box = next(w for w in dialog.win.winfo_children()[0].winfo_children()[0].winfo_children()
                   if w.winfo_children() and w.winfo_children()[0].winfo_class() == "TCheckbutton")
        box.winfo_children()[0].invoke()
        assert stored == {"my_key": False}
    finally:
        dialog.close()
    assert any("bad_plugin" in e for e in plugins.errors)
