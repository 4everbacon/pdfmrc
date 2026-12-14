"""Кодування шарів і збирання сторінок PDF."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

import cv2
import numpy as np
import pikepdf
from PIL import Image
from pikepdf import Array, Dictionary, Name

from .layers import Layers, Params


@dataclass
class Bitmap:
    """1-бітне зображення, де 1 = малювати."""
    data: bytes
    width: int
    height: int
    codec: str  # "g4" | "jbig2"


@dataclass
class EncodedPage:
    text: Bitmap
    background: bytes
    color: bytes | None
    color_mask: Bitmap | None
    text_color: int
    rules: list[tuple[float, list[tuple[float, float]]]] = field(default_factory=list)
    cells: list[tuple[tuple[int, int, int], list[tuple[float, float]]]] = field(default_factory=list)

    @property
    def size(self) -> int:
        mask = len(self.color_mask.data) if self.color_mask else 0
        return len(self.text.data) + len(self.background) + len(self.color or b"") + mask


def find_jbig2() -> str | None:
    return os.environ.get("PDFMRC_JBIG2") or shutil.which("jbig2")


def encode_g4(mask: np.ndarray) -> bytes:
    buf = io.BytesIO()
    h = mask.shape[0]
    # Одна смуга на все зображення: PDF не знає про смуги TIFF.
    # Біти 1 стають чорними серіями, які PDF-фільтр віддає як 0, тобто «малювати».
    Image.fromarray(mask).save(buf, "TIFF", compression="group4", tiffinfo={278: h})
    with Image.open(buf) as im:
        offsets, counts = im.tag_v2[273], im.tag_v2[279]
        if len(offsets) != 1 or im.tag_v2.get(266, 1) != 1:
            raise RuntimeError("несподівана структура TIFF Group 4")
    raw = buf.getvalue()
    return raw[offsets[0]:offsets[0] + counts[0]]


def encode_jbig2(mask: np.ndarray, exe: str) -> bytes:
    """Лише generic-кодування без втрат.

    Символьний режим (jbig2 -s) підміняє схожі символи, і в акті цифра 6 може стати 8.
    """
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        Image.fromarray(~mask).save(path)
        return subprocess.run([exe, "-p", path], check=True, capture_output=True).stdout
    finally:
        os.unlink(path)


def encode_mask(mask: np.ndarray, jbig2: str | None) -> Bitmap:
    h, w = mask.shape
    if jbig2:
        return Bitmap(encode_jbig2(mask, jbig2), w, h, "jbig2")
    return Bitmap(encode_g4(mask), w, h, "g4")


def encode_jpeg(rgb: np.ndarray, quality: int, full_chroma: bool = False) -> bytes:
    if (rgb.max(axis=2) - rgb.min(axis=2)).max() <= 12:
        img = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    else:
        img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    opts = [cv2.IMWRITE_JPEG_QUALITY, quality, cv2.IMWRITE_JPEG_OPTIMIZE, 1]
    if full_chroma:
        opts += [cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_444]
    ok, buf = cv2.imencode(".jpg", img, opts)
    if not ok:
        raise RuntimeError("не вдалося закодувати JPEG")
    return buf.tobytes()


def encode_layers(layers: Layers, p: Params, jbig2: str | None = None) -> EncodedPage:
    color = mask = None
    if layers.color is not None:
        color = encode_jpeg(layers.color, p.color_quality, full_chroma=True)
        mask = encode_mask(layers.color_mask, jbig2)
    # Координати й товщини вектора зберігаємо в частках сторінки; центр пікселя має координату +0.5.
    h, w = layers.text.shape
    share = lambda points: [((x + 0.5) / w, 1 - (y + 0.5) / h) for x, y in points.tolist()]
    return EncodedPage(encode_mask(layers.text, jbig2), encode_jpeg(layers.background, p.bg_quality),
                       color, mask, p.text_color,
                       [(r.width / w, share(r.points)) for r in layers.rules],
                       [(c.color, share(c.corners)) for c in layers.cells])


def _mask_stream(pdf: pikepdf.Pdf, bm: Bitmap) -> pikepdf.Stream:
    s = pikepdf.Stream(pdf, bm.data)
    s.Type, s.Subtype = Name.XObject, Name.Image
    s.Width, s.Height = bm.width, bm.height
    s.ImageMask, s.BitsPerComponent = True, 1
    if bm.codec == "g4":
        s.Filter = Name.CCITTFaxDecode
        s.DecodeParms = Dictionary(K=-1, Columns=bm.width, Rows=bm.height)
        s.Decode = Array([0, 1])
    else:
        s.Filter = Name.JBIG2Decode
        s.Decode = Array([0, 1])
    return pdf.make_indirect(s)


def _jpeg_stream(pdf: pikepdf.Pdf, data: bytes) -> pikepdf.Stream:
    with Image.open(io.BytesIO(data)) as im:
        (w, h), mode = im.size, im.mode
    s = pikepdf.Stream(pdf, data)
    s.Type, s.Subtype = Name.XObject, Name.Image
    s.Width, s.Height, s.BitsPerComponent = w, h, 8
    s.ColorSpace = Name.DeviceGray if mode == "L" else Name.DeviceRGB
    s.Filter = Name.DCTDecode
    s.Interpolate = True
    return pdf.make_indirect(s)


def replace_page(pdf: pikepdf.Pdf, page: pikepdf.Page, enc: EncodedPage,
                 rect: tuple[float, float, float, float]) -> None:
    """Замінює вміст сторінки шарами. MediaBox, Rotate й анотації не змінюються."""
    x0, y0, x1, y1 = rect
    cm = f"{x1 - x0:.4f} 0 0 {y1 - y0:.4f} {x0:.4f} {y0:.4f} cm"
    xobj = Dictionary(Bg=_jpeg_stream(pdf, enc.background), Tx=_mask_stream(pdf, enc.text))
    place = lambda points: " l ".join(
        f"{x0 + u * (x1 - x0):.2f} {y0 + v * (y1 - y0):.2f}" + (" m" if i == 0 else "")
        for i, (u, v) in enumerate(points)).replace(" m l ", " m ") + " l"
    ops = ["q", cm, "/Bg Do", "Q"]
    for color, corners in enc.cells:
        ops.append(" ".join(f"{c / 255:.3f}" for c in color) + f" rg {place(corners)} f")
    ops += ["q", cm]
    if enc.color is not None:
        fg = _jpeg_stream(pdf, enc.color)
        fg.Mask = _mask_stream(pdf, enc.color_mask)
        xobj.Fg = fg
        ops.append("/Fg Do")
    ops += [f"{enc.text_color / 255:.3f} g", "/Tx Do", "Q"]
    if enc.rules:
        ops.append(f"q {enc.text_color / 255:.3f} G 2 J 1 j")
        ops += [f"{width * (x1 - x0):.2f} w {place(points)} S" for width, points in enc.rules]
        ops.append("Q")
    page.obj.Resources = Dictionary(XObject=xobj)
    page.obj.Contents = pdf.make_stream("\n".join(ops).encode())


def add_text_layer(pdf: pikepdf.Pdf, page: pikepdf.Page, text_pdf: bytes,
                   rect: tuple[float, float, float, float]) -> None:
    """Додає невидимий текст OCR, розтягуючи його точно на прямокутник скана."""
    with pikepdf.open(io.BytesIO(text_pdf)) as src:
        form = pdf.copy_foreign(src.pages[0].as_form_xobject())
        bx0, by0, bx1, by1 = (float(v) for v in src.pages[0].mediabox)
    x0, y0, x1, y1 = rect
    sx, sy = (x1 - x0) / (bx1 - bx0), (y1 - y0) / (by1 - by0)
    page.obj.Resources.XObject.Ocr = form
    ops = f"\nq {sx:.6f} 0 0 {sy:.6f} {x0 - bx0 * sx:.4f} {y0 - by0 * sy:.4f} cm /Ocr Do Q"
    page.obj.Contents = pdf.make_stream(page.obj.Contents.read_bytes() + ops.encode())
