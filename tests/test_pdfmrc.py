import io
import struct

import cv2
import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from pdfmrc import cli, gui, ocr, pdfbuild
from pdfmrc.layers import Params, split
from pdfmrc.pipeline import Job, PdfMrcError, compress, count_changes, ranges, render
from pdfmrc.shapes import draw_rules
from pdfmrc.presets import PresetError, load_presets, make_params

DPI = 200
W, H = 1654, 2340
TEXT_BOX = (200, 290, 900, 360)
STAMP = (300, 1500, 700, 1900)
FILL = (1100, 900, 1300, 1000)


def drawn(layers):
    """Усе чорне на сторінці: маска тексту разом із векторними лініями."""
    return layers.text | draw_rules(layers.rules, layers.text.shape, 0)


def scan(seed=0, noise=6.0) -> Image.Image:
    """Синтетичний скан: чорний текст, таблиця, кольорова печатка, заливка, шум."""
    img = Image.new("RGB", (W, H), (250, 249, 247))
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(34)
    for row in range(20):
        d.text((210, 300 + row * 50), f"{row + 1}. 1 145 526,18   0,75   x{row}", fill=(25, 25, 25), font=font)
    for y in range(280, 1300, 50):
        d.line((190, y, 1050, y), fill=(20, 20, 20), width=2)
    d.ellipse(STAMP, outline=(120, 60, 190), width=12)
    d.text((400, 1680), "STAMP 4321", fill=(120, 60, 190), font=font)
    d.line((800, 1800, 1000, 1650, 1100, 1820, 1300, 1600), fill=(50, 40, 150), width=5)
    d.rectangle(FILL, fill=(120, 195, 180))
    d.text((1170, 930), "H", fill=(30, 30, 30), font=font)
    a = np.asarray(img).astype(np.float32)
    a += np.random.default_rng(seed).normal(0, noise, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def make_pdf(path, pages=1, rotate=0, crop=False, quality=90):
    doc = pymupdf.open()
    for i in range(pages):
        buf = io.BytesIO()
        scan(i).save(buf, "JPEG", quality=quality)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, stream=buf.getvalue(), keep_proportion=False)
        if rotate:
            page.set_rotation(rotate)
        if crop:
            page.set_cropbox(pymupdf.Rect(20, 30, 575, 812))
    doc.save(path)
    return path


def px(path, page=0, dpi=DPI):
    with pymupdf.open(path) as doc:
        return render(doc[page], dpi)


def region(a, box):
    x0, y0, x1, y1 = box
    return a[y0:y1, x0:x1].reshape(-1, 3).astype(int)


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("скан")
    src = make_pdf(d / "акт.pdf", pages=2)
    return compress(src, d / "акт_mrc.pdf", Job(Params()))


def test_smaller_and_same_geometry(result):
    assert result.size_after < result.size_before / 5
    with pikepdf.open(result.source) as a, pikepdf.open(result.output) as b:
        assert len(a.pages) == len(b.pages) == 2
        assert [list(p.mediabox) for p in a.pages] == [list(p.mediabox) for p in b.pages]
    assert not result.kept_original
    assert result.worst_ssim > 0.8


def test_text_is_neutral_black(result):
    p = region(px(result.output), TEXT_BOX)
    dark = p[p.max(axis=1) < 90]
    assert len(dark) > 300
    assert (dark.max(axis=1) - dark.min(axis=1)).max() <= 2
    assert p.min() in range(0x0F, 0x14)


def test_stamp_and_signature_keep_colour(result):
    page = px(result.output)
    ink = region(page, STAMP)
    ink = ink[ink.min(axis=1) < 150]
    assert len(ink) > 3000
    assert (ink.max(axis=1) - ink.min(axis=1) > 60).mean() > 0.95
    r, g, b = np.median(ink, axis=0)
    assert abs(r - 120) < 25 and abs(g - 60) < 35 and abs(b - 190) < 25
    sign = region(page, (790, 1590, 1310, 1830))
    sign = sign[sign.min(axis=1) < 120]
    assert (sign[:, 2] - sign[:, 0] > 50).mean() > 0.95


def test_paper_is_clean_white(result):
    assert region(px(result.output), (200, 2000, 1400, 2300)).min() >= 250


def test_text_on_coloured_cell(result):
    page = px(result.output)
    fill = np.median(region(page, (1110, 910, 1150, 990)), axis=0)
    assert np.abs(fill - (122, 199, 185)).max() < 15
    letter = region(page, (1165, 925, 1205, 975))
    assert letter.max(axis=1).min() < 0x20
    # Навколо літери не має бути білого ореолу.
    assert letter.min(axis=1).max() < 200


def test_small_marks_survive():
    a = np.full((800, 800, 3), 255, np.uint8)
    a[100:103, 100:103] = 60     # крапка
    a[100:105, 200:202] = 110    # тонка кома
    a[400:402, 100:700] = 90     # лінія
    layers = split(a, DPI, Params(text_dpi=0))
    assert layers.text[100:103, 100:103].any()
    assert layers.text[100:105, 200:202].all(axis=0).any()
    assert drawn(layers)[400:402, 100:700].any(axis=0).all()


def test_single_pixel_noise_is_removed():
    a = np.full((400, 400, 3), 255, np.uint8)
    a[50:350:40, 50:350:40] = 200
    assert not split(a, DPI, Params(text_dpi=0)).text.any()


def test_count_changes_sees_lost_and_added_dot():
    a = np.full((400, 400, 3), 255, np.uint8)
    a[100:140, 100:104] = 0
    b = a.copy()
    a[137:140, 110:113] = 40
    assert count_changes(a, a, DPI) == (0, 0)
    assert count_changes(a, b, DPI) == (1, 0)
    assert count_changes(b, a, DPI) == (0, 1)


def test_faint_line_is_solid_but_text_is_not_struck_through():
    img = Image.new("RGB", (1400, 400), "white")
    d = ImageDraw.Draw(img)
    font = ImageFont.load_default(36)
    d.text((50, 60), "118 175 754,00 HEHEHEHEHEHEHEHEHEHE 8888888888", fill=(0, 0, 0), font=font)
    d.line((20, 200, 1380, 200), fill=(205, 205, 205), width=2)
    for x in (20, 1380):
        d.line((x, 130, x, 390), fill=(20, 20, 20), width=2)
    a = np.asarray(img).copy()
    layers = split(a, 300, Params())
    text = drawn(layers)
    assert text[198:204, 30:1370].any(axis=0).all()
    white = (a.min(axis=2) == 255)
    white = np.asarray(Image.fromarray(white).convert("L").resize((1400, 400))) > 0
    gaps = np.lib.stride_tricks.sliding_window_view(np.pad(white, 1), (3, 3)).all(axis=(2, 3))
    assert not (text & gaps).any()


def test_faded_dot_next_to_dark_digit_survives():
    a = np.full((300, 300, 3), 255, np.uint8)
    a[100:130, 100:104] = 10      # темна цифра
    a[126:130, 107:111] = 200     # вицвіла крапка поруч
    text = split(a, DPI, Params(text_dpi=0)).text
    assert text[126:130, 107:111].mean() > 0.5
    assert not text[:, 105].any()


def test_gaps_in_jpeg_stamp_stay_open():
    img = Image.new("RGB", (400, 400), "white")
    d = ImageDraw.Draw(img)
    for x in range(100, 300, 10):
        d.rectangle((x, 100, x + 5, 300), fill=(120, 60, 190))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=75, subsampling=2)
    layers = split(np.asarray(Image.open(buf)), DPI, Params(text_dpi=0))
    share = layers.color_mask[110:290, 110:290].mean()
    assert 0.5 < share < 0.75      # насправді зафарбовано 60 %


def test_pale_coloured_stamp_survives():
    img = Image.new("RGB", (600, 600), "white")
    d = ImageDraw.Draw(img)
    d.ellipse((100, 100, 500, 500), outline=(200, 232, 250), width=8)
    layers = split(np.asarray(img), DPI, Params(text_dpi=0))
    drawn = np.asarray(img).min(axis=2) < 210
    assert layers.color_mask[drawn].mean() > 0.95
    assert not layers.text.any()


@pytest.mark.parametrize("kw", [{"rotate": 90}, {"rotate": 270}, {"crop": True}])
def test_rotation_and_cropbox(tmp_path, kw):
    src = make_pdf(tmp_path / "a.pdf", **kw)
    res = compress(src, tmp_path / "b.pdf", Job(Params()))
    a, b = px(src), px(res.output)
    assert a.shape == b.shape
    assert not res.kept_original and res.worst_ssim > 0.8
    assert np.abs(a.astype(int) - b).mean() < 12


def test_page_with_real_text_is_untouched(tmp_path):
    src = make_pdf(tmp_path / "a.pdf", pages=2)
    with pymupdf.open(src) as doc:
        doc[1].insert_text((72, 72), "real text")
        doc.save(tmp_path / "mixed.pdf")
    res = compress(tmp_path / "mixed.pdf", tmp_path / "b.pdf", Job(Params()))
    with pymupdf.open(res.output) as doc:
        assert "real text" in doc[1].get_text()
    assert any("сторінки 2" in w for w in res.warnings)
    assert np.array_equal(px(tmp_path / "mixed.pdf", 1), px(res.output, 1))


def test_keeps_original_when_not_smaller(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "a.pdf", garbage=4, deflate=True)
    res = compress(tmp_path / "a.pdf", tmp_path / "b.pdf", Job(Params()))
    assert res.size_after <= res.size_before
    if res.kept_original:
        assert res.output.read_bytes() == res.source.read_bytes()


def test_bad_inputs(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    with pytest.raises(PdfMrcError):
        compress(tmp_path / "bad.pdf", tmp_path / "o.pdf", Job(Params()))
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "enc.pdf", encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    with pytest.raises(PdfMrcError, match="парол"):
        compress(tmp_path / "enc.pdf", tmp_path / "o.pdf", Job(Params()))
    with pytest.raises(PdfMrcError, match="збігається"):
        compress(tmp_path / "enc.pdf", tmp_path / "enc.pdf", Job(Params()))
    assert not (tmp_path / "o.pdf").exists()
    assert not list(tmp_path.glob(".pdfmrc_*"))


def fake_jbig2(mask, exe):
    """Коректний JBIG2 із generic-області в режимі MMR: перевіряє полярність без jbig2enc."""
    h, w = mask.shape
    region_data = struct.pack(">IIIIBB", w, h, 0, 0, 0, 1) + pdfbuild.encode_g4(mask)
    page = struct.pack(">IIIIBH", w, h, 0, 0, 0, 0)
    return (struct.pack(">IBBBI", 0, 48, 0, 1, len(page)) + page
            + struct.pack(">IBBBI", 1, 38, 0, 1, len(region_data)) + region_data)


def test_jbig2_renders_same_as_g4(tmp_path, monkeypatch, result):
    monkeypatch.setattr(pdfbuild, "encode_jbig2", fake_jbig2)
    res = compress(result.source, tmp_path / "j.pdf", Job(Params(), jbig2="jbig2"))
    with pikepdf.open(res.output) as pdf:
        assert pdf.pages[0].Resources.XObject.Tx.Filter == "/JBIG2Decode"
    assert np.array_equal(px(res.output), px(result.output))


def test_ocr_layer_is_searchable_and_invisible(tmp_path, monkeypatch, result):
    def fake_text(rgb, dpi, engine, lang, rotation=0):
        doc = pymupdf.open()
        page = doc.new_page(width=rgb.shape[1] * 72 / dpi, height=rgb.shape[0] * 72 / dpi)
        page.insert_text((100, 200), "searchable", render_mode=3)
        return doc.tobytes()

    monkeypatch.setattr(ocr, "text_layer", fake_text)
    res = compress(result.source, tmp_path / "o.pdf", Job(Params(), ocr="tesseract"))
    with pymupdf.open(res.output) as doc:
        hit = doc[0].search_for("searchable")
    assert len(hit) == 1 and abs(hit[0].x0 - 100) < 2 and abs(hit[0].y1 - 200) < 8
    assert np.array_equal(px(res.output), px(result.output))


def test_ocr_layer_with_embedded_cyrillic_font():
    """Tesseract вбудовує шрифт, і його потік має пережити закриття джерела."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_font(fontname="emb", fontbuffer=pymupdf.Font(ordering=0).buffer)
    page.insert_text((100, 200), "Договір", fontname="emb", render_mode=3)
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(595, 842))
    target = pdf.pages[0]
    target.obj.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary())
    target.obj.Contents = pdf.make_stream(b"")
    pdfbuild.add_text_layer(pdf, target, doc.tobytes(), (0, 0, 595, 842))
    buf = io.BytesIO()
    pdf.save(buf)
    with pymupdf.open(stream=buf.getvalue()) as out:
        assert len(out[0].search_for("Договір")) == 1


def test_cli_missing_tools(tmp_path, monkeypatch, capsys, result):
    monkeypatch.setattr(ocr, "find_tesseract", lambda: None)
    assert cli.main([str(result.source), "-o", str(tmp_path / "x.pdf"), "--ocr", "--ocr-engine", "tesseract"]) == 2
    assert "Tesseract не знайдено" in capsys.readouterr().err
    monkeypatch.setattr(cli, "find_jbig2", lambda: None)
    assert cli.main([str(result.source), "-o", str(tmp_path / "x.pdf"), "--jbig2", "--jobs", "1"]) == 0
    assert "CCITT G4" in capsys.readouterr().err


def test_cli_batch_with_pool_and_report(tmp_path, capsys):
    make_pdf(tmp_path / "один.pdf", pages=2)
    make_pdf(tmp_path / "два.PDF")
    (tmp_path / "bad.pdf").write_bytes(b"junk")
    out = tmp_path / "готово"
    argv = ["--dir", str(tmp_path), "--out", str(out), "--jobs", "2", "--report"]
    assert cli.main(argv) == 1
    text = capsys.readouterr()
    assert "Разом: 2 файлів" in text.out and "bad.pdf: ПОМИЛКА" in text.err
    assert sorted(p.name for p in out.iterdir()) == ["два.PDF", "два.report.html", "один.pdf", "один.report.html"]
    assert "data:image/png;base64" in (out / "один.report.html").read_text(encoding="utf-8")
    before = (out / "один.pdf").stat().st_mtime_ns
    cli.main(argv)
    assert (out / "один.pdf").stat().st_mtime_ns == before


def test_presets(tmp_path):
    assert {"balanced", "small", "quality"} <= load_presets().keys()
    mine = tmp_path / "my.toml"
    mine.write_text('["архів"]\ntext_dpi = 240\n', encoding="utf-8")
    assert make_params(load_presets(mine)["архів"], {"bg_dpi": 60, "threshold": None}).text_dpi == 240
    for bad in ({"nope": 1}, {"bg_quality": 101}, {"text_dpi": 10}, {"bg_dpi": "50"}):
        with pytest.raises(PresetError):
            make_params(bad)


def test_ranges():
    assert ranges([1, 2, 3, 7, 9, 10]) == "1-3, 7, 9-10"


def test_gui_collects_pdfs(tmp_path):
    for name in ("б.pdf", "а.PDF", "а_mrc.pdf", "нотатки.txt"):
        (tmp_path / name).write_bytes(b"")
    found = gui.collect([tmp_path, tmp_path / "б.pdf", tmp_path / "нотатки.txt"])
    assert [f.name for f in found] == ["а.PDF", "б.pdf"]
    assert gui.target_for(found[0], None) == tmp_path.resolve() / "а_mrc.pdf"
    assert gui.target_for(found[0], tmp_path / "x") == tmp_path / "x" / "а_mrc.pdf"


def test_gui_worker_reports_success_and_error(tmp_path):
    """Зіпсований файл не зупиняє чергу, а оригінал не змінюється."""
    import queue
    import threading
    from types import SimpleNamespace

    good, bad = make_pdf(tmp_path / "скан.pdf"), tmp_path / "зіпсований.pdf"
    bad.write_bytes(b"junk")
    original = good.read_bytes()
    app = SimpleNamespace(events=queue.Queue(), stop=threading.Event())
    items = [(str(f), f, gui.target_for(f, None)) for f in (bad, good)]
    gui.App.work(app, items, Job(make_params(load_presets()["balanced"])), False)
    events = list(app.events.queue)
    assert ("state", str(bad), "помилка") in [e[:3] for e in events]
    assert [e[1] for e in events if e[0] == "done"] == [str(good)]
    assert events[-1] == ("end",)
    assert good.read_bytes() == original and gui.target_for(good, None).exists()


def tilted_table(merged=True):
    """Нахилена таблиця: рамка товста, рядок 3 об'єднаний, кольорова клітинка із зерном."""
    k = 4
    img = Image.new("RGB", (1500 * k, 1000 * k), "white")
    d = ImageDraw.Draw(img)
    at = lambda x, y: ((x + 0.004 * y) * k, (y - 0.007 * x) * k)
    xs, ys = (100, 500, 560, 1300), (100, 250, 400, 550, 700)
    d.polygon([at(500, 250), at(560, 250), at(560, 400), at(500, 400)], fill=(135, 197, 188))
    for y in ys:
        d.line((at(100, y), at(1300, y)), fill=(20, 20, 20), width=(5 if y in (100, 700) else 2) * k)
    for x in xs:
        for y0, y1 in zip(ys, ys[1:]):
            if x in (500, 560) and y0 == 400 and merged:
                continue
            d.line((at(x, y0), at(x, y1)), fill=(20, 20, 20), width=(5 if x in (100, 1300) else 2) * k)
    d.text((620 * k, 290 * k), "1 485,40", fill=(20, 20, 20), font=ImageFont.load_default(36 * k))
    a = np.asarray(img.resize((1500, 1000), Image.Resampling.BOX)).astype(np.float32)
    a += np.random.default_rng(1).normal(0, 7, a.shape)
    return np.clip(a, 0, 255).astype(np.uint8)


def test_tilted_rules_become_vectors():
    layers = split(tilted_table(), 300, Params())
    horizontal = [r for r in layers.rules if r.horizontal]
    vertical = [r for r in layers.rules if not r.horizontal]
    assert len(horizontal) == 5
    # Дві внутрішні вертикалі розірвані об'єднаним рядком: продовжувати їх крізь нього не можна.
    assert len(vertical) == 6
    assert len({round(r.width, 3) for r in layers.rules}) == 2
    for r, y in zip(sorted(horizontal, key=lambda r: r.points[0, 1]), (100, 250, 400, 550, 700)):
        for x in (200, 700, 1200):
            assert abs(float(r.across(x)) - (y - 0.007 * x)) < 1
        assert (r.width > 4) == (y in (100, 700))
    # У масці лишилися тільки літери.
    rest = layers.text.copy()
    rest[270:345, 600:780] = False
    assert rest.sum() < 20
    assert layers.text[270:345, 600:780].sum() > 500


def test_cell_is_one_flat_colour():
    layers = split(tilted_table(), 300, Params())
    (cell,) = layers.cells
    assert np.abs(np.array(cell.color) - (135, 197, 188)).max() <= 6
    want = [(x + 0.004 * y, y - 0.007 * x) for x, y in ((500, 250), (560, 250), (560, 400), (500, 400))]
    assert np.abs(cell.corners - want).max() < 2
    assert layers.color is None


def test_signature_over_cell_survives():
    a = tilted_table()
    img = Image.fromarray(a)
    ImageDraw.Draw(img).line((440, 380, 530, 260, 545, 390, 620, 250), fill=(50, 40, 170), width=5)
    layers = split(np.asarray(img).copy(), 300, Params())
    assert layers.color_mask[300:330, 490:570].any()


@pytest.mark.parametrize("dpi", [200, 300])
def test_rule_does_not_run_through_text(dpi):
    """Вертикаль закінчується під об'єднаною шапкою, хоча просто над нею стоять літери."""
    k = dpi / 200
    img = Image.new("RGB", (round(900 * k), round(500 * k)), "white")
    d = ImageDraw.Draw(img)
    line = lambda *p: d.line([v * k for v in p], fill=(20, 20, 20), width=round(2 * k))
    for y in (100, 130, 300, 450):
        line(100, y, 800, y)
    for x in (100, 800):
        line(x, 100, x, 450)
    for x in range(160, 800, 47):
        line(x, 130, x, 450)
    d.text((110 * k, 106 * k), "HBEBHEBHBEHBEBHEBH" * 3, fill=(30, 30, 30), font=ImageFont.load_default(round(17 * k)))
    d.rectangle([797 * k, 124 * k, 900 * k, 126 * k], fill="white")
    a = np.asarray(img).copy()
    layers = split(a, dpi, Params(text_dpi=dpi))
    inner = [r for r in layers.rules if not r.horizontal and 120 * k < r.points[0, 0] < 790 * k]
    assert len(inner) == 14
    assert min(r.span[0] for r in inner) > 126 * k
    area = np.s_[round(104 * k):round(126 * k), round(106 * k):round(790 * k)]
    ink = a.min(axis=2)[area] < 90
    assert (ink & ~layers.text[area]).sum() < 0.01 * ink.sum()


def test_dot_beside_rule_survives():
    a = np.full((600, 900, 3), 255, np.uint8)
    a[100:102, 50:850] = a[500:502, 50:850] = 20
    a[100:502, 400:402] = 20
    a[300:304, 406:410] = 30
    assert split(a, 300, Params()).text[300:304, 406:410].any()


def test_digits_touching_rule_do_not_break_it():
    a = tilted_table()
    img = Image.fromarray(a)
    d = ImageDraw.Draw(img)
    for y in (268, 320):    # впритул ліворуч від вертикалі x = 500
        d.text((416, y), "888,00", fill=(20, 20, 20), font=ImageFont.load_default(26))
    rules = [r for r in split(np.asarray(img).copy(), 300, Params()).rules if not r.horizontal]
    assert any(abs(float(r.across(320)) - 501.3) < 2 and r.span[0] < 260 and r.span[1] > 385 for r in rules)


def pale_table(height):
    """Таблиця з майже білим зернистим рядком заданої висоти, 300 dpi."""
    rng = np.random.default_rng(3)
    a = np.full((900, 1300, 3), 254.0, np.float32)
    grain = cv2.GaussianBlur(rng.normal(0, 1, a.shape[:2]).astype(np.float32), (0, 0), 1.2)
    a[300:300 + height, 100:1200] = np.array([236, 243, 241]) - 45 * np.maximum(grain[300:300 + height, 100:1200], 0)[..., None]
    for y in (100, 200, 300, 300 + height, 400 + height):
        a[y:y + 2, 100:1200] = 20
    for x in (100, 500, 1198):
        a[100:402 + height, x:x + 2] = 20
    return np.clip(a, 0, 255).astype(np.uint8)


@pytest.mark.parametrize("height", [75, 120, 200])
def test_pale_row_is_flat_and_has_no_specks(height):
    """Майже біла зерниста заливка не повинна ні побіліти, ні перетворитися на чорні цятки."""
    layers = split(pale_table(height), 300, Params())
    assert len(layers.cells) == 2
    assert all(222 <= min(c.color) <= 242 for c in layers.cells)
    assert not layers.text[305:295 + height].any()


def test_uneven_paper_is_not_a_pale_cell():
    """Тінь на аркуші темнішає поступово, і клітинки під нею лишаються білими."""
    a = pale_table(200)
    a[304:496, 104:498] = a[304:496, 504:1196] = 254
    shade = np.linspace(1, 0.86, a.shape[1])[None, :, None]
    assert not split((a * shade).astype(np.uint8), 300, Params()).cells


def test_group_of_pale_rows():
    a = pale_table(225)
    a[375:377, 100:1200] = a[450:452, 100:1200] = 20    # три бліді рядки поспіль
    layers = split(a, 300, Params())
    assert len(layers.cells) == 6 and len({c.color for c in layers.cells}) == 1


@pytest.mark.parametrize("color", [(200, 200, 200), (170, 170, 170), (245, 190, 200), (150, 180, 235), (70, 80, 190)])
def test_faint_stroke_on_pale_row_survives(color):
    """Олівець чи край печатки на блідому рядку не можна зафарбувати рівною клітинкою."""
    a = pale_table(120)
    cv2.line(a, (600, 320), (900, 400), color, 4)
    line = np.zeros(a.shape[:2], np.uint8)
    cv2.line(line, (600, 320), (900, 400), 1, 2)
    layers = split(a, 300, Params())
    assert (layers.text | layers.color_mask)[line > 0].mean() > 0.9


def bright_table():
    """Жовтий і блакитний стовпці з синьою смугою між ними, чорними й червоними цифрами."""
    rng = np.random.default_rng(5)
    a = np.full((700, 1300, 3), 254.0, np.float32)
    a[100:600, 100:600] = (255, 221, 77)
    a[100:600, 608:1100] = (91, 229, 251)
    a[100:600, 600:608] = (20, 115, 205)
    a += cv2.GaussianBlur(rng.normal(0, 1, a.shape).astype(np.float32), (0, 0), 1.2) * 30
    for y in (100, 350, 598):
        a[y:y + 2, 100:1100] = 20
    for x in (100, 1098):
        a[100:600, x:x + 2] = 20
    img = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
    d = ImageDraw.Draw(img)
    d.text((200, 180), "4 782 762,62", fill=(20, 20, 20), font=ImageFont.load_default(48))
    d.text((700, 180), "90 336,00", fill=(225, 65, 80), font=ImageFont.load_default(48))
    return np.array(img)


def test_bright_fills_do_not_turn_black():
    """У жовтого найтемніший канал майже чорний, але заливка від того не чорна."""
    a = bright_table()
    layers = split(a, 300, Params())
    empty = np.s_[370:590, 120:580]
    assert not layers.text[empty].any() and not layers.text[370:590, 630:1080].any()
    assert len(layers.cells) >= 4
    black = (a.max(axis=2) < 90)[170:250, 190:560]
    assert layers.text[170:250, 190:560][black].mean() > 0.95


def test_red_digits_on_bright_cell_stay_whole():
    a = bright_table()
    layers = split(a, 300, Params())
    box = np.s_[170:250, 690:1000]
    red = ((a[..., 0] > 180) & (a[..., 1] < 110))[box]
    assert red.sum() > 500
    assert layers.color_mask[box][red].mean() > 0.97
    assert not layers.text[box].any()


def test_black_blots_on_a_fill_are_reported():
    before = np.full((400, 400, 3), (255, 221, 77), np.uint8)
    after = before.copy()
    after[100:120, 100:120] = 17
    assert count_changes(before, after, 200)[1] >= 1
    assert count_changes(before, before, 200) == (0, 0)


def test_own_ssim_matches_scikit_image():
    skimage = pytest.importorskip("skimage.metrics")
    from pdfmrc.pipeline import structural_similarity
    rng = np.random.default_rng(3)
    for shape in ((40, 57), (120, 90)):
        a = rng.integers(0, 256, shape, dtype=np.uint8)
        b = np.clip(a + rng.normal(0, 25, shape), 0, 255).astype(np.uint8)
        assert structural_similarity(a, b) == pytest.approx(skimage.structural_similarity(a, b), abs=1e-9)
