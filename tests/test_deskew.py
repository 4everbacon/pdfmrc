"""Вирівнювання криво відсканованих сторінок."""
import cv2
import numpy as np
import pikepdf
import pymupdf
import pytest

from pdfmrc import deskew
from pdfmrc.layers import Params
from pdfmrc.pipeline import Job, compress, render
from test_pdfmrc import DPI, scan

PAPER = (250, 249, 247)


def tilted(angle, sideways=False):
    """Синтетичний скан, повернутий на angle за годинниковою стрілкою."""
    a = np.asarray(scan())
    if sideways:
        a = np.rot90(a).copy()
    h, w = a.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1)
    return cv2.warpAffine(a, m, (w, h), flags=cv2.INTER_CUBIC, borderValue=PAPER)


def pdf(path, rgb, rotate=0, link=False):
    doc = pymupdf.open()
    h, w = rgb.shape[:2]
    page = doc.new_page(width=w * 72 / DPI, height=h * 72 / DPI)
    page.insert_image(page.rect, stream=cv2.imencode(".jpg", rgb[..., ::-1])[1].tobytes(), keep_proportion=False)
    if link:
        page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(50, 50, 90, 90), "uri": "https://example.com"})
    page.set_rotation(rotate)
    doc.save(path)
    return path


@pytest.mark.parametrize("angle", [-7.3, -1.0, 0.6, 4.2])
@pytest.mark.parametrize("sideways", [False, True])
def test_angle_is_found(angle, sideways):
    assert deskew.find_angle(tilted(angle, sideways), DPI) == pytest.approx(angle, abs=0.12)


def test_straight_blank_and_noisy_pages_are_left_alone():
    assert deskew.find_angle(np.asarray(scan()), DPI) == 0
    assert deskew.find_angle(np.full((2340, 1654, 3), 250, np.uint8), DPI) == 0
    dust = np.full((2340, 1654, 3), 250, np.uint8)
    ys, xs = np.random.default_rng(2).integers(150, 1500, (2, 4000))
    for y, x in zip(ys, xs):
        dust[y:y + 4, x:x + 4] = 40
    assert deskew.find_angle(dust, DPI) == 0


def test_nothing_is_cut_off_at_the_edges():
    """Друк майже впритул до країв: після повороту він зсувається чи трохи зменшується, але не зникає."""
    a = np.full((2340, 1654, 3), 250, np.uint8)
    marks = [(12, 12), (1612, 12), (12, 2298), (1612, 2298)]
    for x, y in marks:
        a[y:y + 30, x:x + 30] = 20
    out = deskew.straighten(a, DPI, 5.0)
    assert out.shape == a.shape
    n, _labels, stats, _centers = cv2.connectedComponentsWithStats((out[..., 0] < 120).astype(np.uint8))
    assert n - 1 == 4 and stats[1:, cv2.CC_STAT_AREA].min() > 600


@pytest.mark.parametrize("rotate", [0, 90])
def test_compressed_page_is_straight(tmp_path, rotate):
    src = pdf(tmp_path / "кривий.pdf", tilted(3.0), rotate)
    res = compress(src, tmp_path / "рівний.pdf", Job(Params(), deskew=True))
    assert res.straightened == {1: pytest.approx(3.0, abs=0.12)}
    assert res.worst_ssim > 0.8 and not [w for w in res.warnings if "зникли" in w]
    with pikepdf.open(src) as a, pikepdf.open(res.output) as b:
        assert list(a.pages[0].mediabox) == list(b.pages[0].mediabox)
        assert a.pages[0].get("/Rotate", 0) == b.pages[0].get("/Rotate", 0)
    with pymupdf.open(res.output) as doc:
        assert deskew.find_angle(render(doc[0], DPI), DPI) == 0


def test_off_by_default_and_skipped_with_links(tmp_path):
    crooked = tilted(3.0)
    assert not compress(pdf(tmp_path / "а.pdf", crooked), tmp_path / "а1.pdf", Job(Params())).straightened
    src = pdf(tmp_path / "б.pdf", crooked, link=True)
    assert not compress(src, tmp_path / "б1.pdf", Job(Params(), deskew=True)).straightened
