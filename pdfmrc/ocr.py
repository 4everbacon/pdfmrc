"""Розпізнавання тексту: невидимий текстовий шар у PDF і текст сторінки для інших частин програми.

Три рушії:
- windows — вбудований у Windows 10/11, швидкий (менше секунди на сторінку). Українську треба доставити
  мовним пакетом розпізнавання; без нього беремо російську, яка читає цифри й більшість кирилиці.
- rapid — RapidOCR (PaddleOCR через onnxruntime) зі східнослов'янською моделлю. Читає українську краще, ніж
  Windows без мовного пакета, хоч і плутає часом і/и, ї/й; прав адміністратора не потребує, але повільний (десятки секунд на сторінку з таблицею). Є лише в повній
  збірці; модель (~8 МБ) завантажується окремо або встановлюється з файлу.
- tesseract — зовнішній tesseract.exe, якщо його встановлено.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import logging
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from . import __version__, i18n
from .i18n import _

ENGINES = ("auto", "windows", "rapid", "tesseract")
SETTING_ENGINE = "ocr_engine"
SETTING_LAYER = "ocr_text_layer"

MODEL_DIR = Path.home() / ".pdfmrc" / "ocr"
MODEL_NAME = "eslav_PP-OCRv5_rec_mobile.onnx"
MODEL_URL = ("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/"
             + MODEL_NAME)
MODEL_SHA256 = "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"
MODEL_SIZE = 7_911_802
DICT = Path(__file__).with_name("ocr_eslav_dict.txt")
CHUNK = 1 << 16

WINDOWS_LANGUAGE_COMMAND = 'Add-WindowsCapability -Online -Name "Language.OCR~~~uk-UA~0.0.1.0"'

INSTALL_HINT = (
    "Tesseract не знайдено, тому --ocr недоступний.\n"
    "Встановіть його з https://github.com/UB-Mannheim/tesseract/wiki і позначте мови "
    "Ukrainian та English,\nабо вкажіть шлях до tesseract.exe у змінній PDFMRC_TESSERACT. "
    "Без --ocr програма працює й так."
)


class OcrUnavailable(RuntimeError):
    pass


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Word:
    """Слово або рядок і його рамка в пікселях зображення."""
    text: str
    box: tuple[float, float, float, float]


# --- налаштування


def chosen_engine() -> str:
    name = i18n.app_settings().get(SETTING_ENGINE)
    return name if name in ENGINES else "auto"


def layer_enabled() -> bool:
    return bool(i18n.app_settings().get(SETTING_LAYER, False))


# --- Windows


def _windows_api():
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter
    return OcrEngine, Language, SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode, DataWriter


@lru_cache(maxsize=1)
def windows_languages() -> tuple[str, ...]:
    """Мови розпізнавання, встановлені у Windows (наприклад «uk», «ru», «en-US»)."""
    if os.name != "nt":
        return ()
    try:
        OcrEngine = _windows_api()[0]
        return tuple(lang.language_tag for lang in OcrEngine.available_recognizer_languages)
    except Exception:       # немає пакетів winrt або служби WinRT
        return ()


def _pick_windows_language(tags: tuple[str, ...]) -> str | None:
    for want in ("uk", "ru"):
        for tag in tags:
            if tag.lower().split("-")[0] == want:
                return tag
    return tags[0] if tags else None


def windows_has_ukrainian() -> bool:
    return any(t.lower().split("-")[0] == "uk" for t in windows_languages())


_windows_engine = None
_windows_lock = threading.Lock()


def _windows_words(rgb: np.ndarray) -> list[Word]:
    global _windows_engine
    OcrEngine, Language, SoftwareBitmap, PixelFormat, AlphaMode, DataWriter = _windows_api()
    with _windows_lock:
        if _windows_engine is None:
            tag = _pick_windows_language(windows_languages())
            if tag is None:
                raise OcrUnavailable(_("у Windows не встановлено жодної мови розпізнавання тексту"))
            _windows_engine = OcrEngine.try_create_from_language(Language(tag))
        engine = _windows_engine
    h, w = rgb.shape[:2]
    scale = min(1.0, OcrEngine.max_image_dimension / max(h, w))
    img = Image.fromarray(rgb).convert("RGBA")
    if scale < 1:
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    writer = DataWriter()
    writer.write_bytes(img.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), PixelFormat.RGBA8, img.width,
                                                    img.height, AlphaMode.PREMULTIPLIED)

    async def run():
        return await engine.recognize_async(bitmap)

    result = asyncio.run(run())
    words = []
    for line in result.lines:
        for word in line.words:
            r = word.bounding_rect
            words.append(Word(word.text, (r.x / scale, r.y / scale, (r.x + r.width) / scale,
                                          (r.y + r.height) / scale)))
    return words


# --- RapidOCR


def rapid_installed() -> bool:
    """Чи є в цій збірці RapidOCR і onnxruntime (лише в повній)."""
    return all(importlib.util.find_spec(m) is not None for m in ("rapidocr", "onnxruntime"))


def model_path() -> Path:
    return MODEL_DIR / MODEL_NAME


def model_ready() -> bool:
    path = model_path()
    return path.is_file() and path.stat().st_size == MODEL_SIZE


def _det_model() -> Path:
    import rapidocr
    return Path(rapidocr.__file__).parent / "models" / "PP-OCRv6_det_small.onnx"


_rapid_engines: dict[int, object] = {}
_rapid_lock = threading.Lock()


def _rapid(threads: int):
    with _rapid_lock:
        if threads not in _rapid_engines:
            if not rapid_installed():
                raise OcrUnavailable(_("RapidOCR є лише в повній збірці програми"))
            if not model_ready():
                raise OcrUnavailable(_("модель розпізнавання для RapidOCR не встановлено"))
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
            from rapidocr import RapidOCR
            # Явні шляхи до всіх моделей: інакше RapidOCR сам полізе в інтернет по відсутню.
            _rapid_engines[threads] = RapidOCR(params={
                "Global.use_cls": False, "Global.log_level": "warning",
                "Det.model_path": str(_det_model()),
                "Rec.model_path": str(model_path()), "Rec.rec_keys_path": str(DICT),
                "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            })
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        return _rapid_engines[threads]


def _rapid_words(rgb: np.ndarray, threads: int = -1) -> list[Word]:
    result = _rapid(threads)(rgb)
    if result.boxes is None or result.txts is None:
        return []
    words = []
    for box, text in zip(result.boxes, result.txts):
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        if text.strip():
            words.append(Word(text, (min(xs), min(ys), max(xs), max(ys))))
    return words


def install_model(source: Path) -> None:
    """Встановлює модель з файлу (наприклад, завантаженого на іншому комп'ютері)."""
    digest = hashlib.sha256()
    with open(source, "rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    if digest.hexdigest() != MODEL_SHA256:
        raise OcrUnavailable(_("це не той файл моделі: потрібен {name}").format(name=MODEL_NAME))
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = model_path().with_suffix(".part")
    shutil.copyfile(source, tmp)
    os.replace(tmp, model_path())


def _ssl_context() -> ssl.SSLContext:
    """Сертифікати Windows: у корпоративній мережі трафік перевіряє проксі зі своїм кореневим сертифікатом,
    якого Python сам не приймає. Справжність файлу все одно гарантує контрольна сума."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


def download_model(progress: Callable[[int, int], None], stop: threading.Event, url: str = MODEL_URL) -> None:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = model_path().with_suffix(".part")
    digest = hashlib.sha256()
    done = 0
    request = urllib.request.Request(url, headers={"User-Agent": f"pdfmrc/{__version__}"})
    try:
        context = _ssl_context() if url.startswith("https:") else None
        with urllib.request.urlopen(request, timeout=30, context=context) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("Content-Length") or MODEL_SIZE)
            while chunk := r.read(CHUNK):
                if stop.is_set():
                    raise Cancelled
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, total)
        if digest.hexdigest() != MODEL_SHA256:
            raise OcrUnavailable(_("завантажений файл пошкоджено (не збігається контрольна сума)"))
        os.replace(tmp, model_path())
    except OSError as e:
        raise OcrUnavailable(_("не вдалося завантажити модель: {e}").format(e=getattr(e, "reason", e))) from e
    finally:
        if tmp.exists():
            tmp.unlink()


# --- Tesseract


def find_tesseract() -> str | None:
    candidates = [os.environ.get("PDFMRC_TESSERACT"), shutil.which("tesseract")]
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if base := os.environ.get(var):
            candidates += [str(Path(base) / "Tesseract-OCR" / "tesseract.exe"),
                           str(Path(base) / "Programs" / "Tesseract-OCR" / "tesseract.exe")]
    return next((c for c in candidates if c and Path(c).is_file()), None)


def check_tesseract(lang: str) -> str:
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


def _tesseract_layer(rgb: np.ndarray, dpi: float, lang: str) -> bytes:
    exe = find_tesseract()
    if not exe:
        raise OcrUnavailable(_(INSTALL_HINT))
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


# --- вибір рушія


def status(engine: str, lang: str = "ukr+eng") -> str | None:
    """None, якщо рушій готовий; інакше — чого бракує."""
    if engine == "windows":
        if not windows_languages():
            return _("розпізнавання Windows недоступне на цьому комп'ютері")
        return None
    if engine == "rapid":
        if not rapid_installed():
            return _("є лише в повній збірці програми")
        if not model_ready():
            return _("модель не встановлено")
        if not _det_model().is_file():
            return _("у збірці бракує моделі пошуку тексту")
        return None
    if engine == "tesseract":
        try:
            check_tesseract(lang)
        except OcrUnavailable as e:
            return str(e)
        return None
    return _("невідомий рушій {name}").format(name=engine)


def resolve(engine: str = "auto", lang: str = "ukr+eng", purpose: str = "layer") -> str:
    """Конкретний рушій для «auto» або перевірка вибраного; OcrUnavailable, якщо нічого не підходить.

    purpose="layer" — текстовий шар для всіх сторінок, тож важить швидкість: Windows, навіть без української,
    поступається лише встановленому Tesseract з українською.
    purpose="read" — одна-дві сторінки, щоб щось із них дізнатися, тож важить точність: RapidOCR раніше
    за Windows без української."""
    if engine != "auto":
        if why := status(engine, lang):
            raise OcrUnavailable(why)
        return engine
    if windows_has_ukrainian():
        return "windows"
    order = ("tesseract", "windows", "rapid") if purpose == "layer" else ("rapid", "tesseract", "windows")
    for name in order:
        if status(name, lang) is None:
            return name
    raise OcrUnavailable(_("немає жодного засобу розпізнавання тексту. Відкрийте «Налаштування», щоб "
                           "встановити українську мову для Windows або модель RapidOCR."))


# --- результат


def normalize(text: str) -> str:
    """Типові помилки розпізнавання без української мови: «N2 12» або «No 12» замість «№ 12»."""
    return re.sub(r"(?<![\w])N[oO2Qº°]?\s*(?=\d)", "№ ", text)


def recognize(rgb: np.ndarray, engine: str, threads: int = -1) -> list[Word]:
    if engine == "windows":
        return _windows_words(rgb)
    if engine == "rapid":
        return _rapid_words(rgb, threads)
    raise OcrUnavailable(_("рушій {name} не повертає окремих слів").format(name=engine))


def page_text(rgb: np.ndarray, engine: str) -> str:
    """Текст сторінки рядками зверху вниз."""
    lines: list[tuple[float, float, list[Word]]] = []          # центр, висота, слова
    for w in sorted(recognize(rgb, engine), key=lambda w: (w.box[1] + w.box[3]) / 2):
        middle, height = (w.box[1] + w.box[3]) / 2, w.box[3] - w.box[1]
        if lines and abs(lines[-1][0] - middle) < max(lines[-1][1], height) * 0.5:
            lines[-1][2].append(w)
        else:
            lines.append((middle, height, [w]))
    text = "\n".join(" ".join(w.text for w in sorted(ws, key=lambda w: w.box[0])) for _m, _h, ws in lines)
    return normalize(text) if engine == "windows" and not windows_has_ukrainian() else text


GLYPHLESS = Path(__file__).with_name("glyphless.ttf")
CHAR_WIDTH = 500        # ширина кожного символу шрифту, тисячні кегля


def _layer_font(pdf):
    """Type0-шрифт, у якому код символу — його Unicode, а гліф завжди один і той самий порожній."""
    import pikepdf
    to_unicode = pdf.make_stream(b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
                                 b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
                                 b"/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n"
                                 b"1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
                                 b"1 beginbfrange <0000> <FFFF> <0000> endbfrange\n"
                                 b"endcmap CMapName currentdict /CMap defineresource pop end end\n")
    gid_map = pdf.make_stream(b"\x00\x01" * 65536)        # кожен код — на порожній гліф 1
    font_file = pdf.make_stream(GLYPHLESS.read_bytes())
    descriptor = pikepdf.Dictionary(Type=pikepdf.Name.FontDescriptor, FontName=pikepdf.Name.GlyphLessFont,
                                    Flags=5, FontBBox=[0, 0, CHAR_WIDTH, 1000], ItalicAngle=0, Ascent=1000,
                                    Descent=0, CapHeight=1000, StemV=80, FontFile2=font_file)
    cid = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.CIDFontType2,
                             BaseFont=pikepdf.Name.GlyphLessFont,
                             CIDSystemInfo=pikepdf.Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
                             FontDescriptor=descriptor, DW=CHAR_WIDTH, CIDToGIDMap=gid_map)
    return pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type0,
                              BaseFont=pikepdf.Name.GlyphLessFont, Encoding=pikepdf.Name("/Identity-H"),
                              DescendantFonts=[cid], ToUnicode=to_unicode)


def layer_pdf(words: list[Word], width: int, height: int, dpi: float, rotation: int = 0) -> bytes:
    """Односторінковий PDF лише з невидимим текстом, кожне слово розтягнуте на свою рамку.

    width і height — розміри скана, як він лежить у PDF; rotation — /Rotate сторінки. Рамки слів — у
    зображенні, поверненому так, як сторінку видно на екрані."""
    import io

    import pikepdf
    k = 72 / dpi
    w_pt, h_pt = width * k, height * k
    rotation %= 360
    page_h = w_pt if rotation in (90, 270) else h_pt         # висота сторінки, як її видно
    # Повертає координати видимої сторінки назад у координати сторінки без /Rotate.
    turn = {0: "", 90: f"0 1 -1 0 {w_pt:.2f} 0 cm", 180: f"-1 0 0 -1 {w_pt:.2f} {h_pt:.2f} cm",
            270: f"0 -1 1 0 0 {h_pt:.2f} cm"}[rotation]
    ops = [turn, "BT", "3 Tr"]
    for w in words:
        text = "".join(c if ord(c) <= 0xFFFF else "?" for c in w.text.strip())
        x0, y0, x1, y1 = (v * k for v in w.box)
        size = y1 - y0
        if not text or size < 1 or x1 <= x0:
            continue
        scale = 100 * (x1 - x0) / (len(text) * size * CHAR_WIDTH / 1000)
        ops.append(f"/F 1 Tf {size:.2f} 0 0 {size:.2f} {x0:.2f} {page_h - y1:.2f} Tm {scale:.1f} Tz "
                   f"<{text.encode('utf-16-be').hex()}> Tj")
    ops.append("ET")
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(w_pt, h_pt))
    page = pdf.pages[0]
    page.obj.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F=_layer_font(pdf)))
    page.obj.Contents = pdf.make_stream("\n".join(ops).encode())
    buf = io.BytesIO()
    pdf.save(buf, compress_streams=True)
    return buf.getvalue()


def upright(rgb: np.ndarray, rotation: int) -> np.ndarray:
    """Зображення скана, повернене так, як сторінку з цим /Rotate видно на екрані."""
    return np.ascontiguousarray(np.rot90(rgb, k=-(rotation % 360) // 90)) if rotation % 360 else rgb


def text_layer(rgb: np.ndarray, dpi: float, engine: str, lang: str = "ukr+eng", rotation: int = 0) -> bytes:
    """Повертає односторінковий PDF лише з невидимим текстом. rotation — /Rotate сторінки."""
    if engine == "tesseract":
        return _tesseract_layer(rgb, dpi, lang)
    # Сторінки обробляються в кількох процесах одночасно, тож RapidOCR — в один потік.
    words = recognize(upright(rgb, rotation), engine, threads=1)
    return layer_pdf(words, rgb.shape[1], rgb.shape[0], dpi, rotation)

