"""Стискання скану у фоні, поки його переглядають."""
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
from pdfmrc import gui, ocr, preview, result_dialog
from pdfmrc.ahead import Ahead
from pdfmrc.pipeline import Job, compress, render
from pdfmrc.presets import load_presets, make_params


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


def wait_gone(folder):
    end = time.time() + 30
    while folder.exists() and time.time() < end:
        time.sleep(0.1)
    return not folder.exists()


def test_reviewed_scan_is_the_same_as_compressed_afterwards(scan, tmp_path):
    work = Ahead(scan, job())
    try:
        assert not work.fits(work.path, job())          # перегляд ще триває
        work.started.wait()
        work.futures[0].result()                        # робочі процеси вже тримають файл відкритим
        pages = preview.Pages(4, [0] * 4)
        pages.rotate([2], 90)
        pages.delete([1])
        pages.order = [3, 0, 2]
        preview.save_pages(scan, pages)                 # а перезаписати скан однаково можна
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
    work = Ahead(scan, replace(job(), ocr="windows"))
    work.reviewed([(0, 0), (1, 180), (2, 0)])
    try:
        assert sorted(work.ready()) == [0, 2]
    finally:
        work.close()


def test_changed_file_is_not_taken_from_the_background(scan):
    work = Ahead(scan, job())
    try:
        work.reviewed(None)
        assert work.fits(work.path, job())
        scan.write_bytes(scan.read_bytes() + b"\n")
        assert not work.fits(work.path, job())
    finally:
        work.close()


@pytest.mark.skipif(sys.platform != "win32", reason="лише Windows")
@pytest.mark.parametrize("broken", [False, True])
def test_window_starts_before_review_ends(scan, monkeypatch, broken):
    monkeypatch.setattr(gui.App, "update_checked", True)
    monkeypatch.setattr(result_dialog, "enabled", lambda: False)
    monkeypatch.setattr(ocr, "layer_enabled", lambda: False)
    root = new_root()
    root.withdraw()
    app = gui.App(root, [])

    def until(done):
        end = time.time() + 90
        while not done() and time.time() < end:
            root.update()
            time.sleep(0.02)
        assert done()
    try:
        app.start_ahead(scan)
        work = app.ahead
        dialog = preview.PreviewDialog(root, scan, lambda path, plan: app.scanned(path, True, plan))
        until(lambda: work.started.is_set() and all(f.done() for f in work.futures))
        assert not app.worker and not app.tree.get_children()       # людина ще переглядає
        if broken:
            monkeypatch.setattr(ahead_mod.Ahead, "ready", lambda self: 1 / 0)
        dialog.select([1])
        dialog.delete()
        dialog.save()
        assert app.ahead is None
        until(lambda: app.worker is None)
        (output,) = app.outputs.values()
        with pymupdf.open(output) as doc:
            assert len(doc) == 3
        assert wait_gone(work.folder)
    finally:
        root.destroy()


def test_closing_the_program_cleans_up(scan):
    """Копію скану прибирає потік, якого програма дочекається, навіть коли close() викликав daemon-потік."""
    work = Ahead(scan, job())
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
