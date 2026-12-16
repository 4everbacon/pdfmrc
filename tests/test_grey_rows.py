"""Сірий рядок таблиці, надрукований нерівним растром, із жирним написом."""

import cv2
import numpy as np
import pytest

from pdfmrc.layers import split
from pdfmrc.presets import load_presets, make_params

ROW = (slice(746, 814), slice(206, 1794))


def page(tone):
    """Таблиця 300 dpi, у якій рядок між y=740 і y=820 залито сірим растром: ліворуч густішим, праворуч блідішим."""
    rng = np.random.default_rng(1)
    paper = np.full((1500, 2000), 255.0)
    grain = cv2.GaussianBlur(rng.normal(0, 1, paper.shape), (0, 0), 1.2)
    grain *= 22 / grain.std()
    if tone is None:
        grain *= 0
    shade = np.linspace(tone - 8, tone + 8, 1588) if tone else 255
    paper[740:820, 206:1794] = shade + grain[740:820, 206:1794]
    paper = np.clip(paper, 0, 255)
    letters = np.zeros(paper.shape, np.uint8)
    for y in range(500, 1101, 80):
        cv2.line(letters, (200, y), (1800, y), 255, 4)
        if y < 1100:
            cv2.putText(letters, "2.1.4", (240, y + 56), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 7, cv2.LINE_AA)
            cv2.putText(letters, "Sample bold heading", (530, y + 56), cv2.FONT_HERSHEY_SIMPLEX, 1.5, 255, 7, cv2.LINE_AA)
    for x in (200, 500, 1500, 1800):
        cv2.line(letters, (x, 500), (x, 1060), 255, 4)
    gray = paper * (1 - letters / 255) + 40 * (letters / 255)
    gray = cv2.GaussianBlur(gray, (0, 0), 0.8).astype(np.uint8)
    return np.dstack([gray] * 3), letters


@pytest.mark.parametrize("tone", [222, 232, 240])
def test_uneven_grey_row_is_one_fill_without_black_specks(tone):
    rgb, letters = page(tone)
    layers = split(rgb, 300, make_params(load_presets()["balanced"]))

    filled = np.zeros(letters.shape, np.uint8)
    for cell in layers.cells:
        cv2.fillPoly(filled, [np.round(cell.corners).astype(np.int32)], 1)
    assert filled[ROW].mean() > 0.98, "заливка має бути суцільною, зокрема під написом"
    assert filled[508:732].mean() < 0.02 and filled[830:1050].mean() < 0.02, "сусідні рядки лишаються білими"

    near = cv2.dilate(letters, np.ones((9, 9), np.uint8)) > 0
    assert not (layers.text & ~near)[ROW].any(), "зерно заливки не має ставати чорними цятками"
    core = cv2.erode(letters, np.ones((3, 3), np.uint8)) > 0
    inside = (slice(752, 808), slice(520, 1480))
    assert layers.text[inside][core[inside]].mean() > 0.97, "літери мають лишитися цілими"


def test_smooth_shadow_is_not_a_fill():
    """Тінь від згину темнішає поступово й накриває кілька рядків, тож клітинками не стає."""
    rgb, _ = page(None)
    shadow = 1 - 0.1 * np.exp(-((np.arange(1500) - 800) / 250.0) ** 2)
    layers = split((rgb * shadow[:, None, None]).astype(np.uint8), 300, make_params(load_presets()["balanced"]))
    assert not layers.cells
