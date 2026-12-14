"""HTML-порівняння оригіналу з результатом."""

from __future__ import annotations

import base64
import html
import random
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from .i18n import _, current
from .layers import darkness_image
from .pipeline import FileResult, render

CROP_MM = (80, 40)
CROP_DPI = 300
PAGE_DPI = 100

STYLE = """
:root { color-scheme: light dark; }
body { font: 16px/1.5 system-ui, sans-serif; max-width: 1500px; margin: 0 auto; padding: 24px; }
h1 { font-size: 1.4rem; overflow-wrap: anywhere; } h2 { font-size: 1.15rem; margin-top: 2.5rem; }
.pair { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin: 12px 0; }
figure { margin: 0; } img { width: 100%; border: 1px solid #8888; background: #fff; }
td { padding: 2px 16px 2px 0; }
@media (max-width: 700px) { .pair { grid-template-columns: 1fr; } }
"""


def _img(rgb: np.ndarray, alt: str, lossless: bool) -> str:
    # Фрагмент зберігаємо без втрат, щоб артефакти звіту не сплутати з артефактами файлу.
    ext, opts = (".png", []) if lossless else (".jpg", [cv2.IMWRITE_JPEG_QUALITY, 80])
    _ok, buf = cv2.imencode(ext, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), opts)
    mime = "png" if lossless else "jpeg"
    return (f'<figure><img alt="{alt}" src="data:image/{mime};base64,{base64.b64encode(buf).decode()}">'
            f"<figcaption>{alt}</figcaption></figure>")


def _pair(a: np.ndarray, b: np.ndarray, suffix: str, lossless: bool) -> str:
    return ('<div class="pair">' + _img(a, _("Оригінал") + suffix, lossless)
            + _img(b, _("Результат") + suffix, lossless) + "</div>")


def _interesting(rgb: np.ndarray, dpi: int) -> pymupdf.Rect:
    """Фрагмент із найбільшою кількістю чорнила; колір важить більше, бо він найризикованіший."""
    chroma = rgb.max(axis=2).astype(np.float32) - rgb.min(axis=2)
    ink = 255 - darkness_image(rgb).astype(np.float32) + 3 * chroma
    h, w = (min(round(mm / 25.4 * dpi), size) for mm, size in zip(CROP_MM[::-1], rgb.shape))
    total = cv2.integral(ink)
    score = total[h:, w:] - total[:-h, w:] - total[h:, :-w] + total[:-h, :-w]
    y, x = np.unravel_index(int(score.argmax()), score.shape)
    k = 72 / dpi
    return pymupdf.Rect(x * k, y * k, (x + w) * k, (y + h) * k)


def write_report(result: FileResult, path: Path, pages: int = 3) -> Path:
    parts = []
    with pymupdf.open(result.source) as a, pymupdf.open(result.output) as b:
        for i in sorted(random.sample(range(len(a)), min(pages, len(a)))):
            full_a, full_b = render(a[i], PAGE_DPI), render(b[i], PAGE_DPI)
            clip = _interesting(full_a, PAGE_DPI)
            parts.append("<h2>" + _("Сторінка {n}").format(n=i + 1) + "</h2>")
            parts.append(_pair(render(a[i], CROP_DPI, clip), render(b[i], CROP_DPI, clip),
                               ", " + _("фрагмент"), True))
            parts.append(_pair(full_a, full_b, "", False))
    size = lambda n: _("{n} байт").format(n=f"{n:,}".replace(",", " "))
    rows = [(_("До"), size(result.size_before)), (_("Після"), size(result.size_after)),
            (_("Сторінок"), result.pages)]
    if result.worst_page:
        rows.append((_("Найнижчий SSIM"), _("{ssim:.4f} (с. {page})").format(ssim=result.worst_ssim,
                                                                             page=result.worst_page)))
    table = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows)
    notes = "".join(f"<li>{html.escape(w)}</li>" for w in result.warnings)
    name = html.escape(result.source.name)
    path.write_text(
        f'<!DOCTYPE html><html lang="{current()}"><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width"><title>{name}</title><style>{STYLE}</style>'
        f"<h1>{name}</h1><table>{table}</table><ul>{notes}</ul>{''.join(parts)}</html>", encoding="utf-8")
    return path
