"""Розпізнавання тексту: текстовий шар, вибір рушія, встановлення моделі RapidOCR."""
import hashlib
import http.server
import io
import json
import threading

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from pdfmrc import ocr, updates
from pdfmrc.layers import Params
from pdfmrc.pipeline import Job, compress

from test_pdfmrc import make_pdf

DPI = 200


def layer_page(words, width=1654, height=2339, rotation=0):
    """Сторінка лише з текстовим шаром, повернена так, як її покаже переглядач."""
    pdf = pikepdf.open(io.BytesIO(ocr.layer_pdf(words, width, height, DPI, rotation)))
    pdf.pages[0].Rotate = rotation
    buf = io.BytesIO()
    pdf.save(buf)
    return pymupdf.open(stream=buf.getvalue())


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_layer_words_sit_on_their_boxes(rotation):
    box = (300, 400, 700, 460)                       # у зображенні, як його видно на екрані
    doc = layer_page([ocr.Word("Договір", box), ocr.Word("12345678", (760, 400, 1100, 460))],
                     rotation=rotation)
    page = doc[0]
    assert page.get_text().split() == ["Договір", "12345678"]
    hit = page.search_for("Договір")[0] * page.rotation_matrix
    k = DPI / 72
    assert [round(v * k) for v in hit] == pytest.approx(list(box), abs=3)


def test_layer_is_small_and_invisible():
    words = [ocr.Word(f"слово{i}", (100 + (i % 10) * 140, 100 + (i // 10) * 60, 220 + (i % 10) * 140,
                                    140 + (i // 10) * 60)) for i in range(300)]
    data = ocr.layer_pdf(words, 1654, 2339, DPI)
    assert len(data) < 12_000
    with pymupdf.open(stream=data) as doc:
        assert doc[0].get_pixmap(dpi=30).samples == pymupdf.open().new_page(
            width=doc[0].rect.width, height=doc[0].rect.height).get_pixmap(dpi=30).samples


def test_compress_adds_layer_from_engine(tmp_path, monkeypatch):
    src = make_pdf(tmp_path / "скан.pdf", pages=1)
    monkeypatch.setattr(ocr, "recognize", lambda rgb, engine, threads=-1: [ocr.Word("пошук", (50, 50, 250, 90))])
    res = compress(src, tmp_path / "o.pdf", Job(Params(), ocr="windows"))
    with pymupdf.open(res.output) as doc:
        assert len(doc[0].search_for("пошук")) == 1


def test_upright_turns_like_viewer():
    rgb = np.zeros((2, 3, 3), np.uint8)
    rgb[0, 0] = 255                                  # лівий верхній кут
    assert ocr.upright(rgb, 90).shape == (3, 2, 3) and ocr.upright(rgb, 90)[0, 1, 0] == 255
    assert ocr.upright(rgb, 180)[1, 2, 0] == 255
    assert ocr.upright(rgb, 270)[2, 0, 0] == 255


@pytest.mark.parametrize("text, expected", [("Угода N2 12", "Угода № 12"), ("NQ 7", "№ 7"), ("No.5", "No.5"),
                                            ("№ 3", "№ 3"), ("WN 5", "WN 5")])
def test_normalize(text, expected):
    assert ocr.normalize(text) == expected


def test_page_text_orders_lines_and_words(monkeypatch):
    words = [ocr.Word("код", (300, 205, 380, 240)), ocr.Word("ТОВ", (100, 200, 180, 240)),
             ocr.Word("Угода", (100, 100, 220, 140)), ocr.Word("12345678", (400, 198, 600, 238))]
    monkeypatch.setattr(ocr, "recognize", lambda rgb, engine, threads=-1: words)
    assert ocr.page_text(np.zeros((10, 10, 3), np.uint8), "rapid") == "Угода\nТОВ код 12345678"


def test_resolve_prefers_speed_for_layer_and_accuracy_for_reading(monkeypatch):
    ready = {"windows": None, "rapid": None, "tesseract": "немає"}
    monkeypatch.setattr(ocr, "status", lambda engine, lang="": ready[engine])
    monkeypatch.setattr(ocr, "windows_has_ukrainian", lambda: False)
    assert ocr.resolve("auto", purpose="layer") == "windows"
    assert ocr.resolve("auto", purpose="read") == "rapid"
    monkeypatch.setattr(ocr, "windows_has_ukrainian", lambda: True)
    assert ocr.resolve("auto", purpose="read") == "windows"
    with pytest.raises(ocr.OcrUnavailable, match="немає"):
        ocr.resolve("tesseract")
    monkeypatch.setattr(ocr, "windows_has_ukrainian", lambda: False)
    ready["tesseract"] = None                      # Tesseract з українською кращий за Windows без неї
    assert ocr.resolve("auto", purpose="layer") == "tesseract"
    assert ocr.resolve("auto", purpose="read") == "rapid"
    ready.update(windows="x", rapid="x", tesseract="x")
    with pytest.raises(ocr.OcrUnavailable):
        ocr.resolve("auto")


def test_engine_setting(monkeypatch, tmp_path):
    from pdfmrc import i18n
    settings = tmp_path / "app.json"
    monkeypatch.setattr(i18n, "SETTINGS", settings)
    monkeypatch.setattr(i18n.app_settings, "__defaults__", (settings,))
    assert ocr.chosen_engine() == "auto" and not ocr.layer_enabled()
    settings.write_text(json.dumps({ocr.SETTING_ENGINE: "rapid", ocr.SETTING_LAYER: True}), encoding="utf-8")
    assert ocr.chosen_engine() == "rapid" and ocr.layer_enabled()
    settings.write_text(json.dumps({ocr.SETTING_ENGINE: "щось"}), encoding="utf-8")
    assert ocr.chosen_engine() == "auto"


@pytest.fixture
def model(tmp_path, monkeypatch):
    """Підмінена «модель» і папка для неї."""
    data = b"onnx" * 1000
    monkeypatch.setattr(ocr, "MODEL_DIR", tmp_path / "models")
    monkeypatch.setattr(ocr, "MODEL_SHA256", hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(ocr, "MODEL_SIZE", len(data))
    return data


def test_install_model_checks_hash(tmp_path, model):
    wrong = tmp_path / "wrong.onnx"
    wrong.write_bytes(b"x" * 10)
    with pytest.raises(ocr.OcrUnavailable):
        ocr.install_model(wrong)
    assert not ocr.model_ready()
    right = tmp_path / "eslav.onnx"
    right.write_bytes(model)
    ocr.install_model(right)
    assert ocr.model_ready() and ocr.model_path().read_bytes() == model


@pytest.fixture
def server(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(*a, directory=str(www), **k)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.RequestHandlerClass.log_message = lambda *a: None
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield www, f"http://127.0.0.1:{httpd.server_address[1]}/"
    httpd.shutdown()


def test_download_model(server, model):
    www, url = server
    (www / "m.onnx").write_bytes(model)
    seen = []
    ocr.download_model(lambda done, total: seen.append((done, total)), threading.Event(), url + "m.onnx")
    assert ocr.model_ready() and seen[-1] == (len(model), len(model))


def test_download_model_rejects_wrong_file(server, model):
    www, url = server
    (www / "m.onnx").write_bytes(model + b"!")
    with pytest.raises(ocr.OcrUnavailable):
        ocr.download_model(lambda *a: None, threading.Event(), url + "m.onnx")
    assert not ocr.model_ready() and not list(ocr.MODEL_DIR.iterdir())


def test_download_model_cancel(server, model):
    www, url = server
    (www / "m.onnx").write_bytes(model)
    stop = threading.Event()
    stop.set()
    with pytest.raises(ocr.Cancelled):
        ocr.download_model(lambda *a: None, stop, url + "m.onnx")
    assert not list(ocr.MODEL_DIR.iterdir())


def test_rapid_needs_model(monkeypatch, model):
    monkeypatch.setattr(ocr, "rapid_installed", lambda: True)
    assert ocr.status("rapid") == "модель не встановлено"
    monkeypatch.setattr(ocr, "rapid_installed", lambda: False)
    assert "повній збірці" in ocr.status("rapid")


@pytest.mark.parametrize("full, name", [(False, "pdfmrc-1.2.3-windows-x64.zip"),
                                        (True, "pdfmrc-1.2.3-windows-x64-full.zip")])
def test_release_asset_matches_edition(full, name):
    assets = [{"name": n, "size": 1, "digest": "sha256:" + "ab" * 32, "browser_download_url": updates.DOWNLOADS + n}
              for n in ("pdfmrc-1.2.3-windows-x64.zip", "pdfmrc-1.2.3-windows-x64-full.zip")]
    data = json.dumps({"tag_name": "v1.2.3", "assets": assets}).encode()
    assert updates.asset_name("1.2.3", full) == name
    assert updates.parse_release(data, full).asset_url.endswith("/" + name)


def picture(text: str) -> np.ndarray:
    img = Image.new("RGB", (1400, 300), "white")
    ImageDraw.Draw(img).text((60, 100), text, font=ImageFont.truetype("arial.ttf", 64), fill="black")
    return np.asarray(img)


@pytest.mark.skipif(not ocr.windows_languages(), reason="у Windows немає мов розпізнавання")
def test_windows_engine_reads_digits():
    words = ocr.recognize(picture("Invoice 4815162342"), "windows")
    assert "4815162342" in " ".join(w.text for w in words)
    assert all(w.box[2] > w.box[0] and w.box[3] > w.box[1] for w in words)


@pytest.mark.skipif(ocr.status("rapid") is not None, reason="немає RapidOCR або його моделі")
def test_rapid_engine_reads_ukrainian():
    text = ocr.page_text(picture("Додаткова угода № 17"), "rapid")
    assert "угода" in text and "17" in text
