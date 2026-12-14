"""Невидимий текстовий шар через Tesseract (необов'язково)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from .i18n import _

INSTALL_HINT = (
    "Tesseract не знайдено, тому --ocr недоступний.\n"
    "Встановіть його з https://github.com/UB-Mannheim/tesseract/wiki і позначте мови "
    "Ukrainian та English,\nабо вкажіть шлях до tesseract.exe у змінній PDFMRC_TESSERACT. "
    "Без --ocr програма працює й так."
)


class OcrUnavailable(RuntimeError):
    pass


def find_tesseract() -> str | None:
    candidates = [os.environ.get("PDFMRC_TESSERACT"), shutil.which("tesseract")]
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if base := os.environ.get(var):
            candidates += [str(Path(base) / "Tesseract-OCR" / "tesseract.exe"),
                           str(Path(base) / "Programs" / "Tesseract-OCR" / "tesseract.exe")]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def check(lang: str) -> str:
    """Повертає шлях до tesseract або пояснює, чого бракує."""
    exe = find_tesseract()
    if not exe:
        raise OcrUnavailable(_(INSTALL_HINT))
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise OcrUnavailable(_("Tesseract не запускається ({exe}): {e}").format(exe=exe, e=e)) from e
    have = set((out.stdout + out.stderr).decode("utf-8", "replace").split())
    missing = [x for x in lang.split("+") if x not in have]
    if missing:
        raise OcrUnavailable(
            _("У Tesseract немає мовних даних: {langs}. Додайте файли {files} у папку tessdata або змініть "
              "--ocr-lang.").format(langs=", ".join(missing), files=", ".join(m + ".traineddata" for m in missing)))
    return exe


def text_layer(rgb: np.ndarray, dpi: float, exe: str, lang: str) -> bytes:
    """Повертає односторінковий PDF лише з невидимим текстом."""
    with tempfile.TemporaryDirectory(prefix="pdfmrc_") as tmp:
        src, base = Path(tmp) / "page.png", Path(tmp) / "out"
        Image.fromarray(rgb).save(src, dpi=(dpi, dpi))
        # Сторінки вже обробляються паралельно, тож потоки самого Tesseract лише заважають.
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        r = subprocess.run([exe, str(src), str(base), "-l", lang, "--dpi", str(round(dpi)),
                            "-c", "textonly_pdf=1", "pdf"], capture_output=True, env=env, timeout=600)
        if r.returncode:
            raise RuntimeError("Tesseract: " + r.stderr.decode("utf-8", "replace").strip()[-300:])
        return base.with_suffix(".pdf").read_bytes()
