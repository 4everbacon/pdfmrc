"""Стискання скану у фоні, поки він сканується і поки його переглядають."""
import os
import sys
import threading
import time
from dataclasses import replace

import numpy as np
import pymupdf
import pytest
from conftest import new_root
from PIL import Image, ImageDraw, ImageFont

from pdfmrc import ahead as ahead_mod
from pdfmrc import gui, ocr, preview, result_dialog, scan_dialog
from pdfmrc.ahead import Ahead
from pdfmrc.pipeline import Job, compress, render
from pdfmrc.presets import load_presets, make_params
from pdfmrc.scan_dialog import ScanDialog
from pdfmrc.scanner import Config, Device, ScanSettings, _single
from test_scanner import FakeMfp


def job():
    return Job(make_params(load_presets()["balanced"]))


@pytest.fixture
def scan(tmp_path):
    """Чотири різні сторінки із зерном, як зі сканера."""
    path, doc = tmp_path / "скан.pdf", pymupdf.open()
    for n in range(4):
        img = Image.new("RGB", (1240, 1754), "white")
        d = ImageDraw.Draw(img)
        for row in range(12):
            d.text((120, 150 + 90 * row), f"PAGE {n + 1} ROW {row * (n + 3)}", fill=(20, 20, 20),
                   font=ImageFont.load_default(44))
        a = np.asarray(img).astype(np.float32) + np.random.default_rng(n).normal(0, 6, (1754, 1240, 3))
        jpg = tmp_path / f"{n}.jpg"
        Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).save(jpg, quality=90)
        doc.new_page(width=595, height=842).insert_image(pymupdf.Rect(0, 0, 595, 842), filename=jpg)
    doc.save(path)
    return path


def fed(path, how, scanned=True):
    """Сторінки надійшли зі сканера одна за одною."""
    work = Ahead(how)
    with pymupdf.open(path) as doc:
        for i in range(len(doc)):
            work.add(_single(doc, i))
        if scanned:
            work.scanned(path, len(doc))
    return work


def wait_gone(folder):
    end = time.time() + 30
    while folder.exists() and time.time() < end:
        time.sleep(0.1)
    return not folder.exists()


def test_reviewed_scan_is_the_same_as_compressed_afterwards(scan, tmp_path):
    work = fed(scan, job())
    try:
        assert not work.fits(work.path, job())          # перегляд ще триває
        work.futures[0].result()
        pages = preview.Pages(4, [0] * 4)
        pages.rotate([2], 90)
        pages.delete([1])
        pages.order = [3, 0, 2]
        preview.save_pages(scan, pages)
        work.reviewed([(i, pages.turn[i]) for i in pages.order])
        assert work.fits(work.path, job())
        assert not work.fits(work.path, replace(job(), deskew=True))
        ready = work.ready()
        assert sorted(ready) == [0, 1, 2]
        got = compress(scan, tmp_path / "а.pdf", job(), work.pool, None, ready)
    finally:
        work.close()
    plain = compress(scan, tmp_path / "б.pdf", job())
    assert got.pages == plain.pages == 3 and got.warnings == plain.warnings
    with pymupdf.open(got.output) as a, pymupdf.open(plain.output) as b:
        assert [p.rotation for p in a] == [p.rotation for p in b] == [0, 0, 90]
        for p, q in zip(a, b):
            assert np.array_equal(render(p, 100), render(q, 100))
    assert wait_gone(work.folder)


def test_turned_pages_are_recognized_again(scan):
    work = fed(scan, replace(job(), ocr="windows"))
    work.reviewed([(0, 0), (1, 180), (2, 0)])
    try:
        assert sorted(work.ready()) == [0, 2]
    finally:
        work.close()


def test_changed_file_is_not_taken_from_the_background(scan):
    work = fed(scan, job())
    try:
        work.reviewed(None)
        assert work.fits(work.path, job())
        scan.write_bytes(scan.read_bytes() + b"\n")
        assert not work.fits(work.path, job())
    finally:
        work.close()


def test_lost_page_means_no_shortcut(scan):
    """Не всі сторінки дійшли до фонової роботи: файл стискається звичайним шляхом."""
    work = fed(scan, job())
    try:
        work.scanned(scan, 5)
        work.reviewed(None)
        assert work.ready() == {}
        work.scanned(scan, 4)
        work.reviewed(None)
        work.pool.submit = None         # зламався: сканування від цього не страждає
        work.add(b"%PDF")
        assert work.failed and work.ready() == {}
    finally:
        work.close()


@pytest.fixture
def station(scan, tmp_path, monkeypatch):
    """Головне вікно, вікно сканування й апарат, що віддає сторінки скану."""
    monkeypatch.setattr(gui.App, "update_checked", True)
    monkeypatch.setattr(result_dialog, "enabled", lambda: False)
    monkeypatch.setattr(ocr, "layer_enabled", lambda: False)
    previews = []
    real = preview.PreviewDialog
    monkeypatch.setattr(scan_dialog, "PreviewDialog", lambda *a: previews.append(real(*a)))
    monkeypatch.setattr(scan_dialog, "save_config", lambda *a: None)
    root = new_root()
    root.withdraw()
    servers = []

    def until(done, seconds=90):
        end = time.time() + seconds
        while not done() and time.time() < end:
            root.update()
            time.sleep(0.02)
        assert done()

    def start(review=True, squeeze=True, **kwargs):
        images = [(tmp_path / f"{n}.jpg").read_bytes() for n in range(4)]
        servers.append(FakeMfp(**{"sheets": 4, "images": images, **kwargs}))
        host = servers[-1].address
        config = Config([Device(host=host)], host, {host: ScanSettings(dpi=150)},
                        {"folder": str(tmp_path), "preview": review, "squeeze": squeeze})
        monkeypatch.setattr(scan_dialog, "load_config", lambda: config)
        app = gui.App(root, [])
        app.open_scan()
        dialog = app.scan_dialog
        until(lambda: str(dialog.run_btn["state"]) == "normal")
        dialog.run_or_stop()
        return app, dialog, previews, until, servers[-1]

    yield start
    root.destroy()
    for s in servers:
        s.shutdown()
        s.server_close()


windows = pytest.mark.skipif(sys.platform != "win32", reason="лише Windows")


@windows
@pytest.mark.parametrize("broken", [False, True])
def test_pages_are_compressed_while_scanning_and_reviewing(station, monkeypatch, broken):
    app, dialog, previews, until, _server = station()
    work = app.ahead
    assert work and work.path is None                               # сканер ще працює, а стискання вже є
    until(lambda: previews)
    assert len(work.futures) == 4 and work.path
    until(lambda: all(f.done() for f in work.futures))
    assert not app.worker and not app.tree.get_children()           # людина ще переглядає
    fresh = []
    if broken:
        monkeypatch.setattr(ahead_mod.Ahead, "ready", lambda self: 1 / 0)
    else:
        monkeypatch.setattr(gui, "ProcessPoolExecutor", lambda *a, **k: fresh.append(1) or NoPool())
    previews[0].select([1])
    previews[0].delete()
    previews[0].save()
    assert app.ahead is None
    until(lambda: app.worker is None)
    (output,) = app.outputs.values()
    with pymupdf.open(output) as doc:
        assert len(doc) == 3
    assert wait_gone(work.folder)


class NoPool:
    """Другий раз обробляти сторінки не можна."""
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@windows
def test_without_review(station):
    app, dialog, previews, until, _server = station(review=False)
    work = app.ahead
    until(lambda: app.outputs)
    until(lambda: app.worker is None)
    assert not previews and app.ahead is None and wait_gone(work.folder)


@windows
@pytest.mark.parametrize("kwargs", [{"fail_at": 2}, {"fail_at": 0}, {"post": 503}])
def test_failed_scan_drops_the_work(station, kwargs):
    """Неповний скан не стискається сам, а копії його сторінок прибираються."""
    app, dialog, previews, until, _server = station(**kwargs)
    work = app.ahead
    until(lambda: not dialog.busy)
    assert app.ahead is None and dialog.ahead is None and not app.worker
    assert wait_gone(work.folder)
    assert dialog.win.winfo_exists()


@windows
def test_nothing_in_background_when_not_asked(station):
    app, dialog, previews, until, _server = station(squeeze=False)
    assert app.ahead is None
    until(lambda: previews)
    assert app.ahead is None


def reload_paper(server, sheets):
    server.left, server.sent, server.asked, server.posted = sheets, 0, 0, False


@windows
@pytest.mark.parametrize("quick", [True, False])
def test_pages_added_during_review(station, monkeypatch, quick):
    """Досканована сторінка потрапляє у файл на вибране місце й теж стискається у фоні."""
    app, dialog, previews, until, server = station()
    work = app.ahead
    until(lambda: previews)
    saved = []
    monkeypatch.setattr(scan_dialog, "save_config", saved.append)
    view = previews[0]
    view.select([1])
    view.delete()
    reload_paper(server, 2)
    view.scan_more(quick)
    adding = view.adding
    if not quick:
        until(lambda: str(adding.run_btn["state"]) == "normal")
        assert not adding.busy and not server.posted          # спершу параметри
        adding.choices["dpi"].box.current(adding.choices["dpi"].keys.index(600))
        adding.run_or_stop()
    view.save()                                               # сканер ще працює: перегляд не закривається
    assert view.win.winfo_exists()
    until(lambda: len(view.pages.base) == 6)
    assert not adding.win.winfo_exists() and not saved        # запам'ятовані параметри ті самі
    assert view.selected == [4, 5] and ("600 dpi" in view.more.describe()) is not quick
    assert len(work.futures) == work.count == 6
    view.pages.place([5], 1)
    monkeypatch.setattr(gui, "ProcessPoolExecutor", lambda *a, **k: NoPool())
    view.save()
    until(lambda: app.worker is None)
    assert work.plan == [(0, 0), (5, 0), (2, 0), (3, 0), (4, 0)]
    (output,) = app.outputs.values()
    with pymupdf.open(output) as doc:
        assert len(doc) == 5
    assert wait_gone(work.folder)


@windows
def test_failed_adding_leaves_the_review_alone(station):
    app, dialog, previews, until, server = station()
    work = app.ahead
    until(lambda: previews)
    view = previews[0]
    server.adf = server.after = "ScannerAdfEmpty"
    view.scan_more(True)
    adding = view.adding
    until(lambda: "паперу" in adding.status.cget("text"))
    assert not adding.busy and adding.win.winfo_exists()      # можна покласти папір або вибрати скло
    view.save()                                               # заразом закриває й це вікно
    assert not adding.win.winfo_exists()
    until(lambda: app.outputs)
    until(lambda: app.worker is None)
    with pymupdf.open(next(iter(app.outputs.values()))) as doc:
        assert len(doc) == 4
    assert wait_gone(work.folder)


@windows
@pytest.mark.parametrize("squeeze", [True, False])
def test_next_scan_from_the_done_window(station, monkeypatch, squeeze):
    monkeypatch.setattr(result_dialog, "enabled", lambda: True)
    app, dialog, previews, until, server = station(review=False, squeeze=squeeze)
    until(lambda: app.result)
    first = app.result
    reload_paper(server, 1)
    first.scan_again(False)
    until(lambda: str(app.scan_dialog.run_btn["state"]) == "normal")
    assert not first.win.winfo_exists() and not server.posted           # чекає на параметри
    app.open_scan(app.scans[next(iter(app.scans))], quick=True)         # «Ще один скан» поверх відкритого вікна
    until(lambda: app.result is not first)
    assert len(app.tree.get_children()) == 2
    assert not scan_dialog.ScanDialog.opened


def test_done_window_after_plain_files_does_not_offer_scanning(tmp_path):
    path = tmp_path / "а.pdf"
    path.write_bytes(b"%PDF")
    root = new_root()
    try:
        texts = []
        for scan_again in (None, lambda quick: None):
            win = result_dialog.ResultDialog(root, [path], "Готово", scan_again, "скло").win
            texts.append({w.cget("text") for w in win.winfo_children()[0].winfo_children() if "text" in w.keys()})
        assert "Ще один скан" not in texts[0] and "Ще один скан" in texts[1]
    finally:
        root.destroy()


def test_closing_the_program_cleans_up(scan):
    """Копію скану прибирає потік, якого програма дочекається, навіть коли close() викликав daemon-потік."""
    work = fed(scan, job(), scanned=False)
    before = set(threading.enumerate())
    closer = threading.Thread(target=lambda: (work.close(), work.close()), daemon=True)
    closer.start()
    closer.join()
    cleaners = [t for t in threading.enumerate() if t not in before and "_clean" in t.name]
    assert all(not t.daemon for t in cleaners) and (cleaners or not work.folder.exists())
    assert wait_gone(work.folder)


def test_copies_left_by_a_crash_are_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(ahead_mod.tempfile, "gettempdir", lambda: str(tmp_path))
    old, new, other = (tmp_path / n for n in (ahead_mod.PREFIX + "a", ahead_mod.PREFIX + "b", "pdfmrc_x"))
    for d in (old, new, other):
        d.mkdir()
        (d / "scan.pdf").write_bytes(b"%PDF")
    for d in (old, other):
        os.utime(d, (0, 0))
    ahead_mod.remove_stale()
    assert not old.exists() and new.exists() and other.exists()
