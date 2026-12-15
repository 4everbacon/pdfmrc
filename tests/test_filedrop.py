"""Файли у вікно: перетягування (справжнє повідомлення WM_DROPFILES) і Ctrl+V."""
import ctypes
import sys
import time
from types import SimpleNamespace

import pytest
from conftest import new_root

from pdfmrc import clipboard, filedrop, gui, result_dialog

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="лише Windows")


@pytest.fixture(scope="module")
def app():
    root = new_root()
    root.withdraw()
    gui.App.update_checked = True       # без звернення до GitHub
    yield gui.App(root, [])
    root.destroy()


@pytest.fixture
def files(tmp_path):
    folder = tmp_path / "папка зі сканами"
    folder.mkdir()
    out = [tmp_path / "Акт №1 їґє.pdf", folder / "b.pdf", tmp_path / "лист.txt"]
    for f in out:
        f.write_bytes(b"%PDF-1.4")
    return [out[0], folder, out[2]], [out[0].resolve(), out[1].resolve()]


def listed(app):
    return [str(i) for i in app.tree.get_children()]


def test_dropped_files_reach_the_list(app, files):
    app.clear()
    given, expected = files
    _user32, kernel32 = clipboard._api()
    handle = clipboard._global(kernel32, clipboard.drop_files(given))
    post = ctypes.WinDLL("user32").PostMessageW
    post.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    assert post(result_dialog.owner_of(app.root), filedrop.WM_DROPFILES, handle, None)
    until = time.time() + 5
    while time.time() < until and not listed(app):
        app.root.update()
        time.sleep(0.02)
    assert listed(app) == [str(f) for f in expected]


def test_ctrl_v_by_key_code_and_only_v(app, files, monkeypatch):
    app.clear()
    given, expected = files
    monkeypatch.setattr(clipboard, "copied_files", lambda: given)
    assert app.on_ctrl_key(SimpleNamespace(keycode=67, keysym="c")) is None and not listed(app)
    assert app.on_ctrl_key(SimpleNamespace(keycode=86, keysym="Cyrillic_em")) == "break"
    assert listed(app) == [str(f) for f in expected]


def test_nothing_is_added_without_pdf_or_while_busy(app, files, monkeypatch):
    app.clear()
    app.receive([files[0][2]])
    assert not listed(app)
    monkeypatch.setattr(app, "worker", object())
    app.receive(files[0])
    assert not listed(app)
