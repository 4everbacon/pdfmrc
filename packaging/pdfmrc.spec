# Збирання PyInstaller: dist\pdfmrc\ з pdfmrc-gui.exe (вікно) і pdfmrc.exe (командний рядок),
# що ділять спільну папку _internal. Запуск: pyinstaller --noconfirm packaging\pdfmrc.spec
# Зі змінною PDFMRC_FULL=1 — повна збірка з RapidOCR (pip install -e .[ocr]).
import os

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
DATAS = [(os.path.join(ROOT, "pdfmrc", "presets.toml"), "pdfmrc"),
         (os.path.join(ROOT, "pdfmrc", "text_direction.onnx"), "pdfmrc"),
         (os.path.join(ROOT, "pdfmrc", "ocr_eslav_dict.txt"), "pdfmrc"),
         (os.path.join(ROOT, "pdfmrc", "glyphless.ttf"), "pdfmrc"),
         (os.path.join(ROOT, "pdfmrc", "locale"), os.path.join("pdfmrc", "locale"))]
# Те, чим програма не користується: відео OpenCV, моделі розмітки PyMuPDF, AVIF у Pillow.
DROP = ("opencv_videoio_ffmpeg", "pymupdf/layout/resources", "_avif")
EXCLUDES = ["scipy", "skimage", "matplotlib", "pytest", "IPython", "pandas"]
HIDDEN = []
FULL = os.environ.get("PDFMRC_FULL") == "1"
if FULL:
    # З моделей RapidOCR беремо лише пошук тексту; модель читання української встановлює користувач.
    DATAS += [d for d in collect_data_files("rapidocr")
              if not d[0].endswith(".onnx") or d[0].endswith("PP-OCRv6_det_small.onnx")]
    HIDDEN += collect_submodules("rapidocr")
    if not any(d[0].endswith("PP-OCRv6_det_small.onnx") for d in DATAS):
        raise SystemExit("rapidocr без моделі PP-OCRv6_det_small.onnx: повна збірка не зможе шукати текст")
else:
    EXCLUDES += ["rapidocr", "onnxruntime"]


def analysis(script):
    a = Analysis([script], pathex=[ROOT], datas=DATAS, excludes=EXCLUDES, hiddenimports=HIDDEN)
    keep = lambda toc: [e for e in toc if not any(d in e[0].replace("\\", "/") for d in DROP)]
    a.binaries, a.datas = keep(a.binaries), keep(a.datas)
    return a


gui = analysis(os.path.join(SPECPATH, "gui_entry.py"))
cli = analysis(os.path.join(ROOT, "pdfmrc", "__main__.py"))
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="pdfmrc-gui", console=False)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="pdfmrc", console=True)
COLLECT(gui_exe, cli_exe, gui.binaries + cli.binaries, gui.datas + cli.datas, name="pdfmrc")
