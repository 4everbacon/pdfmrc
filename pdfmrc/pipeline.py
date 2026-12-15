"""Обробка файлу: сторінки паралельно, збирання, перевірки."""

from __future__ import annotations

import io
import os
import shutil
import tempfile
import time
from concurrent.futures import Executor, Future
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterator

import cv2
import numpy as np
import pikepdf
import pymupdf

from . import deskew, ocr as ocr_mod
from .i18n import _
from .layers import Params, darkness_image, flatten, split
from .shapes import draw_rules
from .pdfbuild import EncodedPage, add_text_layer, encode_layers, replace_page

SSIM_DPI = 150


def structural_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """SSIM двох 8-бітних зображень, як skimage.metrics.structural_similarity з типовими параметрами:
    рівномірне вікно 7x7, вибіркова коваріація, без 3 пікселів по краях. Власна, щоб не тягнути scipy."""
    x, y = a.astype(np.float64), b.astype(np.float64)
    mean = lambda z: cv2.blur(z, (7, 7), borderType=cv2.BORDER_REFLECT)
    norm = 49 / 48
    ux, uy = mean(x), mean(y)
    vx = norm * (mean(x * x) - ux * ux)
    vy = norm * (mean(y * y) - uy * uy)
    vxy = norm * (mean(x * y) - ux * uy)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    s = ((2 * ux * uy + c1) * (2 * vxy + c2)) / ((ux * ux + uy * uy + c1) * (vx + vy + c2))
    return float(s[3:-3, 3:-3].mean())
SSIM_WARN = 0.95
MARK_MASS = 300  # темнота найменшої крапки в тексті, сума по пікселях на 200 dpi


class PdfMrcError(RuntimeError):
    """Помилка, яку показуємо користувачеві без трасування."""


@dataclass(frozen=True)
class Job:
    params: Params
    jbig2: str | None = None
    ocr: str | None = None          # рушій розпізнавання для текстового шару (ocr.ENGINES без auto)
    ocr_lang: str = "ukr+eng"
    deskew: bool = False            # вирівнювати сторінки, що пройшли через сканер криво


@dataclass
class PageResult:
    index: int
    encoded: EncodedPage | None = None
    rect: tuple[float, float, float, float] | None = None
    ocr_pdf: bytes | None = None
    ssim: float = 1.0
    lost: int = 0
    added: int = 0
    angle: float = 0.0           # на скільки градусів сторінку вирівняно
    note: str | None = None      # чому сторінку лишили без змін


@dataclass
class FileResult:
    source: Path
    output: Path
    size_before: int
    size_after: int
    pages: int
    seconds: float
    kept_original: bool = False
    worst_ssim: float = 1.0
    worst_page: int = 0
    low_ssim_pages: int = 0
    straightened: dict[int, float] = field(default_factory=dict)    # номер сторінки: кут, градусів
    warnings: list[str] = field(default_factory=list)


WORKER_MEMORY = 800 * 2**20     # байт: стільки бере процес на сторінці A4 300 dpi (заміряно до 750 МБ)


def free_memory() -> int | None:
    """Вільна фізична пам'ять у байтах (лише Windows; деінде None)."""
    if os.name != "nt":
        return None
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("available", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                    ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                    ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
    s = Status()
    s.length = ctypes.sizeof(s)
    return s.available if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)) else None


def default_jobs(free: int | None = -1) -> int:
    """Скільки процесів запускати: за ядрами, але не більше, ніж уміщається у вільну пам'ять.
    Windows дозволяє ProcessPoolExecutor щонайбільше 61 процес."""
    free = free_memory() if free == -1 else free
    jobs = min(os.cpu_count() or 1, 61)
    if free is not None:
        jobs = min(jobs, int(free * 0.8) // WORKER_MEMORY)
    return max(1, jobs)


def init_worker() -> None:
    # Паралельність дають процеси; потоки OpenCV у кожному з них лише конкурували б.
    cv2.setNumThreads(1)


@lru_cache(maxsize=1)
def _open(path: str, mtime: float) -> pymupdf.Document:
    return pymupdf.open(path)


def _to_rgb(pix: pymupdf.Pixmap) -> np.ndarray:
    if pix.colorspace is None or pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)
    return a[:, :pix.width * pix.n].reshape(pix.height, pix.width, pix.n)[..., :3].copy()


def render(page: pymupdf.Page, dpi: int, clip=None) -> np.ndarray:
    return _to_rgb(page.get_pixmap(dpi=dpi, clip=clip, alpha=False))


def read_scan(doc: pymupdf.Document, page: pymupdf.Page):
    """Повертає (rgb, dpi, прямокутник у координатах PDF, розмір потоку) або рядок із причиною відмови."""
    if page.get_text().strip() or page.get_drawings():
        return "містить справжній текст або векторну графіку"
    infos = page.get_image_info(xrefs=True)
    if not infos:
        return "порожня"
    if any(i["bpc"] == 1 for i in infos):
        return "уже чорно-біла (1 біт)"
    stored = sum(len(doc.xref_stream_raw(x)) for x in {i["xref"] for i in infos} if x)
    page.set_rotation(0)
    info = page.get_image_info(xrefs=True)[0]
    to_pdf = ~page.transformation_matrix
    a, b, c, d, _, _ = info["transform"]
    box = pymupdf.Rect(info["bbox"])
    upright = a > 0 and d > 0 and abs(b) < 0.01 * a and abs(c) < 0.01 * d
    covers = abs(box & page.rect) >= 0.9 * abs(page.rect)
    has_mask = any(m[1] for m in page.get_images(full=True))
    if len(infos) == 1 and upright and covers and info["xref"] and not has_mask:
        rgb = _to_rgb(pymupdf.Pixmap(doc, info["xref"]))
        dpi = rgb.shape[1] / (box.width / 72)
        # Розтягнуті чи обрізані зображення надійніше відрендерити.
        if 72 <= dpi <= 1200 and abs(rgb.shape[0] / (box.height / 72) / dpi - 1) < 0.03:
            return rgb, dpi, tuple((box * to_pdf).normalize()), stored
    dpi = max(i["width"] / max(pymupdf.Rect(i["bbox"]).width / 72, 0.01) for i in infos)
    dpi = int(min(max(round(dpi), 100), 400))
    return render(page, dpi), float(dpi), tuple((page.rect * to_pdf).normalize()), stored


def _count_marks(where: np.ndarray, ink: np.ndarray, dpi: float) -> int:
    n, labels = cv2.connectedComponents(where.astype(np.uint8), connectivity=8)
    mass = np.bincount(labels[where], weights=ink[where], minlength=n)
    return int((mass >= MARK_MASS * (dpi / 200) ** 2).sum())


def count_changes(before: np.ndarray, after: np.ndarray, dpi: float,
                  known: np.ndarray | None = None) -> tuple[int, int]:
    """Повертає, скільки помітних елементів зникло і скільки з'явилося на папері чи заливці.

    known: місця перемальованих ліній. Майже невидимі відтинки там домальовано навмисно.
    """
    old = 255.0 - darkness_image(flatten(before, dpi))
    new = 255.0 - darkness_image(after)
    # Порівнюємо з околом 3x3, бо рендер може зсунути край на піксель.
    near_old, near_new = (cv2.dilate(x, np.ones((3, 3), np.uint8)) for x in (old, new))
    lost = (old > 30) & (near_new < 0.35 * old)
    # Бліда лінія, що стала чорною, не зайва: зайве лише те, під чим був папір.
    added = (new > 90) & (near_old < 18)
    # На кольоровій заливці порівнюємо яскравість: там найтемніший канал і так темний.
    was, now = (cv2.cvtColor(a, cv2.COLOR_RGB2GRAY) for a in (before, after))
    tint = cv2.GaussianBlur(np.ptp(before, axis=2).astype(np.uint8), (0, 0), dpi * 0.01) > 60
    blot = tint & (cv2.subtract(cv2.erode(was, np.ones((3, 3), np.uint8)), now) > 110)
    # Чіткіші краї літер дають смужки в піксель, а пляма товща.
    added |= cv2.morphologyEx(blot.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    if known is not None:
        added &= ~known
    return _count_marks(lost, old, dpi), _count_marks(added, new, dpi)


def _with_image(img: np.ndarray, rect, page: pymupdf.Page) -> pymupdf.Document:
    """Документ із такою самою сторінкою, але з іншим зображенням на місці скана."""
    single = pymupdf.open()
    copy = single.new_page(width=page.mediabox.width, height=page.mediabox.height)
    x0, y0, x1, y1 = rect
    ox, oy, top = page.mediabox.x0, page.mediabox.y0, page.mediabox.height
    png = cv2.imencode(".png", img if img.ndim == 2 else img[..., ::-1], [cv2.IMWRITE_PNG_COMPRESSION, 1])[1].tobytes()
    copy.insert_image(pymupdf.Rect(x0 - ox, top - (y1 - oy), x1 - ox, top - (y0 - oy)), stream=png, keep_proportion=False)
    if page.cropbox != page.mediabox:
        copy.set_cropbox(page.cropbox)
    copy.set_rotation(page.rotation)
    return single


def _rule_zone(layers, rect, page: pymupdf.Page) -> np.ndarray:
    """Маска перемальованих ліній у тому вигляді, у якому сторінку рендерить перегляд на 200 dpi."""
    h, w = layers.text.shape
    zone = draw_rules(layers.rules, (h, w), 3 * w / ((rect[2] - rect[0]) / 72 * 200))
    return render(_with_image(zone.astype(np.uint8) * 255, rect, page)[0], 200)[..., 0] > 60


def _one_page_pdf(doc: pymupdf.Document, index: int, encoded: EncodedPage, rect) -> bytes:
    """Копія сторінки з новим вмістом: перевіряємо те саме, що потрапить у файл."""
    single = pymupdf.open()
    single.insert_pdf(doc, from_page=index, to_page=index, annots=False, links=False)
    with pikepdf.open(io.BytesIO(single.tobytes())) as pdf:
        replace_page(pdf, pdf.pages[0], encoded, rect)
        buf = io.BytesIO()
        pdf.save(buf)
    return buf.getvalue()


def process_page(path: str, mtime: float, index: int, job: Job) -> PageResult:
    doc = _open(path, mtime)
    page = doc[index]
    rotation = page.rotation
    scan = read_scan(doc, page)
    page.set_rotation(rotation)
    if isinstance(scan, str):
        return PageResult(index, note=scan)
    rgb, dpi, rect, stored = scan
    # Посилання, поля й підписи прив'язані до місця на сторінці й разом зі сканом не повернуться.
    fixed = page.first_annot or page.first_widget or page.first_link
    angle = deskew.find_angle(rgb, dpi) if job.deskew and not fixed else 0.0
    original, straight = page, None
    if angle:
        rgb = deskew.straighten(rgb, dpi, angle)
        # Порівнюємо з вирівняним оригіналом, інакше кожна літера здавалася б зниклою.
        straight = _with_image(rgb, rect, page)      # сторінка живе, поки живе її документ
        original = straight[0]
    layers = split(rgb, dpi, job.params)
    encoded = encode_layers(layers, job.params, job.jbig2)
    if encoded.size >= stored:
        return PageResult(index, note="після стискання не стала меншою")
    with pymupdf.open(stream=_one_page_pdf(doc, index, encoded, rect)) as new:
        ssim = structural_similarity(cv2.cvtColor(render(original, SSIM_DPI), cv2.COLOR_RGB2GRAY),
                                     cv2.cvtColor(render(new[0], SSIM_DPI), cv2.COLOR_RGB2GRAY))
        lost, added = count_changes(render(original, 200), render(new[0], 200), 200,
                                    _rule_zone(layers, rect, page))
    text = ocr_mod.text_layer(rgb, dpi, job.ocr, job.ocr_lang, rotation) if job.ocr else None
    return PageResult(index, encoded, rect, text, float(ssim), lost, added, angle)


def verify(source: Path, result: Path) -> None:
    with pikepdf.open(source) as a, pikepdf.open(result) as b:
        if len(a.pages) != len(b.pages):
            raise PdfMrcError(_("перевірка: було {a} сторінок, стало {b}").format(a=len(a.pages), b=len(b.pages)))
        for i, (p, q) in enumerate(zip(a.pages, b.pages), 1):
            same = all(abs(float(x) - float(y)) < 0.01 for x, y in zip(p.mediabox, q.mediabox))
            if not same or p.get("/Rotate", 0) != q.get("/Rotate", 0):
                raise PdfMrcError(_("перевірка: змінився розмір сторінки {i}").format(i=i))
    with pymupdf.open(result) as doc:
        for page in doc:
            page.get_pixmap(dpi=20)


def ranges(pages: list[int]) -> str:
    out: list[list[int]] = []
    for p in sorted(pages):
        if out and p == out[-1][1] + 1:
            out[-1][1] = p
        else:
            out.append([p, p])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)


def straightened_text(result: FileResult) -> str:
    """Рядок для людини: які сторінки вирівняно й на скільки."""
    angles = result.straightened
    return _("вирівняно сторінки {pages} (найбільший нахил {angle:.1f}°)").format(
        pages=ranges(list(angles)), angle=max(map(abs, angles.values())))


def _pages(args: list[tuple], pool: Executor | None, ready: dict[int, Future]) -> Iterator[PageResult]:
    """Результати сторінок по порядку; ready — те, що вже обробляється чи оброблено наперед."""
    if not pool:
        yield from (process_page(*a) for a in args)
        return
    futures = [ready.get(i) or pool.submit(process_page, *a) for i, a in enumerate(args)]
    try:
        for i, f in enumerate(futures):
            yield replace(f.result(), index=i)
    finally:
        for f in futures:
            f.cancel()


def compress(source: Path, output: Path, job: Job, pool: Executor | None = None,
             progress: Callable[[int, int], None] | None = None, ready: dict[int, Future] | None = None) -> FileResult:
    """ready — результати process_page, отримані наперед (номер сторінки → Future з того самого pool)."""
    started = time.perf_counter()
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve():
        raise PdfMrcError(_("вихідний файл збігається з вхідним"))
    try:
        with pymupdf.open(source) as doc:
            if not doc.is_pdf:
                raise PdfMrcError(_("це не PDF"))
            if doc.needs_pass:
                raise PdfMrcError(_("файл захищений паролем"))
            count, signed = len(doc), doc.get_sigflags() > 0
    except (pymupdf.FileDataError, pymupdf.EmptyFileError, pymupdf.FileNotFoundError) as e:
        raise PdfMrcError(_("не вдалося відкрити: {e}").format(e=e)) from e

    args = [(str(source), source.stat().st_mtime, i, job) for i in range(count)]
    results: list[PageResult] = []
    pages = _pages(args, pool, ready or {})
    try:
        for r in pages:
            results.append(r)
            if progress:
                progress(len(results), count)
    finally:
        pages.close()
        _open.cache_clear()

    warnings = []
    if signed:
        warnings.append(_("файл має електронний підпис; після стискання він стане недійсним"))
    notes: dict[str, list[int]] = {}
    for r in results:
        if r.note:
            notes.setdefault(r.note, []).append(r.index + 1)
    # Причини приходять із робочих процесів українською, перекладаємо тут.
    warnings += [_("без змін лишено сторінки {pages}: {note}").format(pages=ranges(p), note=_(note))
                 for note, p in notes.items()]
    for attr, text in (("lost", "можливо, зникли дрібні елементи ({n}) на сторінках {pages}; перегляньте їх"),
                       ("added", "можливо, з'явилися зайві дрібні елементи ({n}) на сторінках {pages}; "
                                 "перегляньте їх")):
        hit = [r for r in results if getattr(r, attr)]
        if hit:
            warnings.append(_(text).format(n=sum(getattr(r, attr) for r in hit),
                                           pages=ranges([r.index + 1 for r in hit])))

    output.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix=".pdfmrc_", dir=output.parent)
    os.close(fd)
    before = source.stat().st_size
    try:
        with pikepdf.open(source) as pdf:
            for r in results:
                if r.encoded:
                    replace_page(pdf, pdf.pages[r.index], r.encoded, r.rect)
                    if r.ocr_pdf:
                        add_text_layer(pdf, pdf.pages[r.index], r.ocr_pdf, r.rect)
            pdf.save(tmp, object_stream_mode=pikepdf.ObjectStreamMode.generate, compress_streams=True)
        verify(source, Path(tmp))
        kept = os.path.getsize(tmp) >= before
        if kept:
            shutil.copyfile(source, tmp)
            warnings.append(_("стиснутий файл не менший за оригінал, тому збережено копію оригіналу"))
        try:
            os.replace(tmp, output)
        except PermissionError as e:
            raise PdfMrcError(_("не вдалося записати {name}: закрийте його в переглядачі та спробуйте ще раз").format(
                name=output.name)) from e
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    done = [r for r in results if r.encoded]
    worst = min(done, key=lambda r: r.ssim, default=None)
    res = FileResult(source, output, before, output.stat().st_size, count,
                     time.perf_counter() - started, kept, warnings=warnings)
    if worst and not kept:
        res.worst_ssim, res.worst_page = worst.ssim, worst.index + 1
        res.low_ssim_pages = sum(r.ssim < SSIM_WARN for r in done)
        res.straightened = {r.index + 1: r.angle for r in done if r.angle}
    return res
