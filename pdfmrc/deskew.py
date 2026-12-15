"""Вирівнювання сторінки, яка пройшла через сканер криво."""

from __future__ import annotations

import cv2
import numpy as np

MAX_ANGLE = 10.0       # градусів; більший нахил автоподавач не пропустить, а на склі його видно одразу
MIN_ANGLE = 0.3        # менший нахил непомітний, а поворот трохи розмиває літери
MIN_PEAK = 1.5         # у скільки разів рядки мають бути чіткіші під знайденим кутом, ніж під випадковим
WORK_DPI = 100


def _sharpness(ys: np.ndarray, xs: np.ndarray, weight: np.ndarray, angle: float) -> float:
    """Наскільки різко чергуються рядки й проміжки, якщо дивитися під цим кутом."""
    t = np.radians(angle)
    rows = ys * np.cos(t) - xs * np.sin(t)
    profile = np.bincount(np.round(rows - rows.min()).astype(np.int64), weights=weight)
    return float((np.diff(profile) ** 2).sum())


def _best(ys, xs, weight) -> tuple[float, float]:
    coarse = np.arange(-MAX_ANGLE, MAX_ANGLE + 0.01, 0.25)
    scores = np.array([_sharpness(ys, xs, weight, a) for a in coarse])
    top = coarse[scores.argmax()]
    fine = np.arange(top - 0.25, top + 0.251, 0.05)
    best = np.array([_sharpness(ys, xs, weight, a) for a in fine])
    return float(fine[best.argmax()]), float(best.max() / max(np.median(scores), 1e-6))


def find_angle(rgb: np.ndarray, dpi: float) -> float:
    """Нахил рядків і ліній у градусах (додатний: правий край нижче), 0.0 якщо сторінка рівна чи судити ні з чого."""
    k = WORK_DPI / dpi
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    small = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else gray
    # Темніше за окіл: так не заважають ані тінь на папері, ані заливки.
    relief = cv2.subtract(cv2.GaussianBlur(small, (0, 0), 8), small)
    margin = WORK_DPI // 8                          # тінь від краю аркуша має свій нахил
    relief[:margin], relief[-margin:], relief[:, :margin], relief[:, -margin:] = 0, 0, 0, 0
    ys, xs = np.nonzero(relief > 30)
    if len(ys) < 1500:
        return 0.0
    weight = np.ones(len(ys))
    # Сторінка може лежати боком: тоді рядки тексту йдуть уздовж вертикалі.
    (across, peak_a), (along, peak_b) = _best(ys, xs, weight), _best(xs, ys, weight)
    angle, peak = (across, peak_a) if peak_a >= peak_b else (-along, peak_b)
    if peak < MIN_PEAK or abs(angle) < MIN_ANGLE or abs(angle) > MAX_ANGLE - 0.3:
        return 0.0
    return round(angle, 2)


def _content(rgb: np.ndarray, dpi: float) -> np.ndarray | None:
    """Точки, між якими лежить усе надруковане й написане, без цяток шуму."""
    k = WORK_DPI / dpi
    small = cv2.resize(rgb, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    gray = small.min(axis=2)
    mask = (cv2.subtract(cv2.GaussianBlur(gray, (0, 0), 8), gray) > 30).astype(np.uint8)
    n, labels, stats, _centers = cv2.connectedComponentsWithStats(mask, connectivity=8)
    keep = stats[:, cv2.CC_STAT_AREA] >= 6
    keep[0] = False
    ys, xs = np.nonzero(keep[labels])
    if not len(ys):
        return None
    return cv2.convexHull(np.stack([xs, ys], 1).astype(np.float32))[:, 0] / k


def straighten(rgb: np.ndarray, dpi: float, angle: float) -> np.ndarray:
    """Повертає зображення того самого розміру, вирівняне на angle. Усе надруковане лишається на сторінці."""
    h, w = rgb.shape[:2]
    m = cv2.getRotationMatrix2D(((w - 1) / 2, (h - 1) / 2), angle, 1.0)
    points = _content(rgb, dpi)
    if points is not None:
        moved = points @ m[:, :2].T + m[:, 2]
        lo, hi = moved.min(axis=0), moved.max(axis=0)
        size = np.array([w - 1, h - 1], float)
        # Не вміщається: трохи зменшуємо. Вміщається, але вилазить за край: зсуваємо.
        scale = min(1.0, float((size / np.maximum(hi - lo, 1)).min()))
        lo, hi, m = lo * scale, hi * scale, m * scale
        m[:, 2] += np.maximum(0, -lo) - np.maximum(0, hi - size)
    light = rgb[::8, ::8].reshape(-1, 3)
    paper = np.median(light[light.min(axis=1) >= np.percentile(light.min(axis=1), 60)], axis=0)
    return cv2.warpAffine(rgb, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT,
                          borderValue=tuple(float(v) for v in paper))
