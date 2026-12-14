import json
import struct
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from pdfmrc.scan_dialog import free_path
from pdfmrc.discovery import Found, _services, parse_mdns, parse_ranges, suggested_ranges
from pdfmrc.scanner import (_append, AUTO_TURN, PAPERS, Config, Device, ScanError, Scanner, ScanSettings, parse_address, fed_other_way, lines_run_down, load_config, upside_down, parse_capabilities, region,
                            save_config, settings_xml, usual_feed)

CAPS = (Path(__file__).parent / "data" / "versalink_c7020.xml").read_bytes()


def jpeg(w=248, h=351):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, "JPEG")
    return buf.getvalue()


class FakeMfp(ThreadingHTTPServer):
    """Поводиться як справжній апарат: віддає аркуші по одному, між ними 503, наприкінці 404."""

    def __init__(self, sheets=3, adf="ScannerAdfLoaded", post=201, fail_at=None, endless=False, images=None,
                 warmup=0, busy="Processing"):
        super().__init__(("127.0.0.1", 0), Handler)
        # warmup: скільки разів відповісти 503, поки апарат сканує стопку; busy: стан, який він тоді повідомляє.
        self.warmup, self.busy, self.posted = warmup, busy, False
        self.left, self.adf, self.post, self.fail_at, self.endless = sheets, adf, post, fail_at, endless
        self.images = images
        self.sent, self.asked, self.request_xml, self.deleted, self.after = 0, 0, b"", False, adf
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def address(self):
        return f"127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", **headers):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = self.server
        if self.path == "/eSCL/ScannerCapabilities":
            self.reply(200, CAPS)
        elif self.path == "/eSCL/ScannerStatus":
            state = s.busy if s.posted and (s.left > 0 or s.endless) else "Idle"
            self.reply(200, f"<s><State>{state}</State><AdfState>{s.after if s.sent else s.adf}</AdfState></s>"
                       .encode())
        elif self.path == "/eSCL/ScanJobs/7/NextDocument":
            s.asked += 1
            if s.warmup:
                s.warmup -= 1
                self.reply(503, Retry_After="0")
            elif s.asked % 2:
                self.reply(503, Retry_After="0")
            elif s.fail_at is not None and s.sent == s.fail_at:
                self.reply(500)
            elif s.left or s.endless:
                s.left -= 1
                s.sent += 1
                self.reply(200, s.images[s.sent - 1] if s.images else jpeg(), Content_Type="image/jpeg")
            else:
                self.reply(404)
        else:
            self.reply(404)

    def do_POST(self):
        self.server.request_xml = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posted = True
        # Справжні апарати вказують тут власне ім'я, якого комп'ютер може не знати.
        self.reply(self.server.post, Location="http://XC000000.local/eSCL/ScanJobs/7")

    def do_DELETE(self):
        self.server.deleted = True
        self.reply(200)


@pytest.fixture
def mfp():
    servers = []

    def start(**kwargs):
        servers.append(FakeMfp(**kwargs))
        scanner = Scanner(servers[-1].address)
        return servers[-1], scanner, scanner.capabilities()

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def test_capabilities_of_real_device():
    caps = parse_capabilities(CAPS)
    assert caps.model == "VersaLink C7020" and caps.capacity == 110
    assert caps.glass and caps.feeder and caps.duplex
    assert caps.feeder.resolutions == [200, 300, 400, 600]
    assert caps.feeder.modes == ["BlackAndWhite1", "Grayscale8", "RGB24"]
    assert caps.ranges["Brightness"] == (-3, 3, 0)


def test_region_and_orientation():
    feeder = parse_capabilities(CAPS).feeder
    assert region(ScanSettings(paper="A4"), feeder) == (2480, 3508)
    assert region(ScanSettings(paper="A4", landscape=True), feeder) == (3507, 2480)
    assert region(ScanSettings(paper="A3"), feeder) == (3507, 4961)
    with pytest.raises(ScanError, match="орієнтацію"):
        region(ScanSettings(paper="A3", landscape=True), feeder)


def test_settings_xml():
    caps = parse_capabilities(CAPS)
    xml = settings_xml(ScanSettings(duplex=True, dpi=400, adjust={"Brightness": 9, "Contrast": 0}), caps).decode()
    for part in ("<pwg:InputSource>Feeder<", "<scan:Duplex>true<", "<scan:XResolution>400<", "RGB24", "image/jpeg",
                 "<scan:Brightness>3<"):
        assert part in xml
    assert "Contrast" not in xml
    glass = settings_xml(ScanSettings(source="glass", mode="BlackAndWhite1"), caps).decode()
    assert "<pwg:InputSource>Platen<" in glass and "Duplex" not in glass and "application/pdf" in glass


def test_scans_every_sheet_into_one_pdf(mfp, tmp_path):
    server, scanner, caps = mfp(sheets=5)
    seen = []
    result = scanner.scan(ScanSettings(dpi=300, rotate=90), caps, tmp_path / "нова" / "скан.pdf", seen.append)
    assert (result.pages, result.warning, seen) == (5, None, [1, 2, 3, 4, 5])
    with pymupdf.open(result.path) as doc:
        assert len(doc) == 5 and doc[0].rotation == 90
        assert doc[0].mediabox.width == pytest.approx(248 * 72 / 300, abs=0.01)
    assert b"<scan:XResolution>300<" in server.request_xml and not server.deleted


def test_flipped_backs_are_turned(mfp, tmp_path):
    _, scanner, caps = mfp(sheets=4)
    result = scanner.scan(ScanSettings(duplex=True, flip_back=True), caps, tmp_path / "a.pdf")
    with pymupdf.open(result.path) as doc:
        assert [p.rotation for p in doc] == [0, 180, 0, 180]


def test_problems_before_start(mfp, tmp_path):
    for kwargs, text in (({"adf": "ScannerAdfEmpty"}, "немає паперу"), ({"adf": "ScannerAdfJam"}, "застряг"),
                         ({"post": 503}, "зайнятий"), ({"post": 401}, "входу"), ({"sheets": 0}, "жодної")):
        _, scanner, caps = mfp(**kwargs)
        with pytest.raises(ScanError, match=text):
            scanner.scan(ScanSettings(), caps, tmp_path / "a.pdf")
        assert not (tmp_path / "a.pdf").exists()


def test_failure_midway_keeps_scanned_pages(mfp, tmp_path):
    server, scanner, caps = mfp(sheets=5, fail_at=2)
    result = scanner.scan(ScanSettings(), caps, tmp_path / "a.pdf")
    assert result.pages == 2 and "збережено сторінок: 2" in result.warning and server.deleted


def test_jam_after_last_page_is_reported(mfp, tmp_path):
    server, scanner, caps = mfp(sheets=2)
    server.after = "ScannerAdfJam"
    assert "застряг" in scanner.scan(ScanSettings(), caps, tmp_path / "a.pdf").warning


def test_stop_cancels_job(mfp, tmp_path):
    server, scanner, caps = mfp(endless=True)
    stop = threading.Event()
    result = scanner.scan(ScanSettings(), caps, tmp_path / "a.pdf", lambda n: n == 2 and stop.set(), stop)
    assert result.pages == 2 and "зупинено" in result.warning and server.deleted


def test_long_stack_is_awaited_while_device_works(mfp, tmp_path, monkeypatch):
    """C7020 спершу сканує всю стопку; поки він каже Processing, чекаємо далі за PAGE_TIMEOUT."""
    from pdfmrc import scanner as scanner_mod
    monkeypatch.setattr(scanner_mod, "PAGE_TIMEOUT", 0)
    _, scanner, caps = mfp(sheets=2, warmup=3)
    assert scanner.scan(ScanSettings(), caps, tmp_path / "a.pdf").pages == 2
    server, scanner, caps = mfp(sheets=2, warmup=3, busy="Idle")
    with pytest.raises(ScanError, match="вчасно"):
        scanner.scan(ScanSettings(), caps, tmp_path / "b.pdf")
    assert server.deleted


def test_address():
    assert Scanner(" http://10.0.0.5:9100/ ").host == "10.0.0.5"
    assert parse_address("https://scan.local:8443/eSCL") == ("scan.local", "https", 8443)
    with pytest.raises(ScanError):
        Scanner("")
    s = Scanner(Device(host="10.0.0.5", protocol="http", port=8080, path="/escl/"))
    assert (s.schemes, s.port, s.root) == (["http"], 8080, "/escl")


def test_device_with_own_path_and_port():
    server = FakeMfp(sheets=1)
    try:
        host, port = server.address.split(":")
        caps = Scanner(Device(host=host, port=int(port), protocol="http")).capabilities()
        assert caps.model == "VersaLink C7020"
        with pytest.raises(ScanError):
            Scanner(Device(host=host, port=int(port), protocol="http", path="other", timeout=3)).capabilities()
    finally:
        server.shutdown()
        server.server_close()


def test_config_and_names(tmp_path):
    path = tmp_path / "x" / "scanner.json"
    assert load_config(path) == Config()
    s = ScanSettings(dpi=400, paper="A3", adjust={"Contrast": 1})
    devices = [Device("Кольоровий", "10.0.0.5"), Device("", "10.0.0.6", protocol="http", port=8080)]
    config = Config(devices, "10.0.0.6", {"10.0.0.5": s}, {"squeeze": False})
    save_config(config, path)
    loaded = load_config(path)
    assert loaded == config and loaded.device() == devices[1]
    assert loaded.settings_for("10.0.0.5") == s and loaded.settings_for("10.0.0.6") == ScanSettings()
    path.write_text("{зіпсовано", encoding="utf-8")
    assert load_config(path) == Config()
    (tmp_path / "Скан.pdf").touch()
    assert free_path(tmp_path, "Скан").name == "Скан (2).pdf"


def test_old_config_becomes_one_device(tmp_path):
    path = tmp_path / "scanner.json"
    path.write_text(json.dumps({"host": "10.0.0.5", "settings": {"dpi": 400, "unknown": 1},
                                "window": {"squeeze": False}}), encoding="utf-8")
    config = load_config(path)
    assert config.devices == [Device(host="10.0.0.5")] and config.device().host == "10.0.0.5"
    assert config.settings_for("10.0.0.5").dpi == 400 and config.window == {"squeeze": False}


def test_address_ranges():
    assert [str(a) for a in parse_ranges("10.0.0.5-7, 10.0.1.9")] == ["10.0.0.5", "10.0.0.6", "10.0.0.7", "10.0.1.9"]
    assert len(parse_ranges("192.168.1.0/24")) == 254
    for bad in ("10.0.0.300", "10.0.0.0/8", "10.0.0.9-3"):
        with pytest.raises(ScanError):
            parse_ranges(bad)
    assert suggested_ranges(["192.168.77.201"])[-1] == "192.168.77.0/24"


def test_mdns_answer_is_understood():
    def name(n):
        return b"".join(bytes([len(p)]) + p.encode() for p in n.split(".")) + b"\0"

    def rec(n, kind, data):
        return name(n) + struct.pack(">HHIH", kind, 1, 120, len(data)) + data
    inst = "XC Office._uscans._tcp.local"
    txt = b"".join(bytes([len(x)]) + x for x in (b"ty=VersaLink C7020", b"rs=eSCL"))
    answer = (struct.pack(">HHHHHH", 0, 0x8400, 0, 4, 0, 0)
              + rec("_uscans._tcp.local", 12, name(inst))
              + rec(inst, 33, struct.pack(">HHH", 0, 0, 443) + name("xc.local"))
              + rec(inst, 16, txt)
              + rec("xc.local", 1, bytes([10, 0, 0, 7])))
    found = _services([("10.0.0.7", *r) for r in parse_mdns(answer)])
    assert found == [Found("10.0.0.7", "https", 443, "eSCL", "VersaLink C7020")]
    assert found[0].device() == Device("VersaLink C7020", "10.0.0.7", "https")


@pytest.mark.parametrize("landscape", [False, True])
@pytest.mark.parametrize("box, wrong", [
    ((100, 100, 2459, 2300), True),      # далі 210 мм порожньо, а текст зрізано біля краю
    ((200, 100, 2250, 2300), False),     # просто коротка сторінка з полями
    ((100, 100, 2459, 3200), False),     # текст на всю довжину аркуша
])
def test_wrong_feed_is_noticed(landscape, box, wrong):
    img = Image.new("L", (2478, 3506), 255)
    d = ImageDraw.Draw(img)
    for y in range(box[1], box[3] + 1, 50):
        d.rectangle((box[0], y, box[2], y + 12), fill=20)
    buf = io.BytesIO()
    (img.transpose(Image.Transpose.TRANSPOSE) if landscape else img).save(buf, "PNG")
    doc = pymupdf.open()
    page = doc.new_page(width=842 if landscape else 595, height=595 if landscape else 842)
    page.insert_image(page.rect, stream=buf.getvalue())
    page.set_rotation(270)
    assert fed_other_way(doc, ScanSettings(landscape=landscape)) is wrong
    assert page.rotation == 270


def test_usual_feed_fits_the_device():
    feeder = parse_capabilities(CAPS).feeder
    assert usual_feed("A4") == (True, AUTO_TURN) and usual_feed("A3") == (False, AUTO_TURN)
    for paper in PAPERS:
        region(ScanSettings(paper=paper, landscape=usual_feed(paper)[0]), feeder)


def test_sideways_pages_are_found():
    img = Image.new("L", (1240, 1754), 255)
    d = ImageDraw.Draw(img)
    for y in range(150, 900, 60):
        d.text((120, y), "Total 1 145 526,18 and some words here", fill=0, font=ImageFont.load_default(26))
    doc = pymupdf.open()
    for turn in (None, Image.Transpose.ROTATE_90, Image.Transpose.ROTATE_270):
        buf = io.BytesIO()
        (img if turn is None else img.transpose(turn)).save(buf, "PNG")
        page = doc.new_page(width=595 if turn is None else 842, height=842 if turn is None else 595)
        page.insert_image(page.rect, stream=buf.getvalue())
    doc.new_page()
    assert [lines_run_down(p) for p in doc] == [False, True, True, None]


def test_mixed_stack_is_turned_page_by_page(mfp, tmp_path):
    """Аркуші A4 подано боком: книжкові треба повернути, альбомні вже стоять прямо, порожні вважаємо книжковими.
    Аркуші, покладені догори дригом, перевертаються."""
    try:
        font = ImageFont.truetype("arial.ttf", 30)
    except OSError:
        font = ImageFont.load_default(30)

    def sheet(size, transpose=None):
        img = Image.new("L", size, 255)
        d = ImageDraw.Draw(img)
        for y in range(150, 900, 60):
            d.text((120, y), "Разом за договором 1 145 526,18 грн, у тому числі ПДВ", fill=0, font=font)
        buf = io.BytesIO()
        (img.transpose(transpose) if transpose is not None else img).save(buf, "JPEG", quality=85)
        return buf.getvalue()

    portrait, landscape = (1654, 2339), (2339, 1654)
    images = [sheet(portrait, Image.Transpose.ROTATE_270), sheet(landscape), jpeg(2339, 1654),
              sheet(portrait, Image.Transpose.ROTATE_90), sheet(landscape, Image.Transpose.ROTATE_180)]
    _, scanner, caps = mfp(sheets=5, images=images)
    settings = ScanSettings(dpi=200, landscape=True, rotate=AUTO_TURN)
    result = scanner.scan(settings, caps, tmp_path / "a.pdf")
    with pymupdf.open(result.path) as doc:
        assert [p.rotation for p in doc] == [270, 0, 270, 90, 180]
        assert [p.rect.width > p.rect.height for p in doc] == [False, True, False, False, True]


def test_upside_down_page_is_found():
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=842)
        for n in range(12):
            page.insert_text((60, 80 + n * 30), "Construction agreement, supplementary documentation", fontsize=10)
        assert upside_down(page) is False
        page.set_rotation(180)
        assert upside_down(page) is True
        assert upside_down(doc.new_page()) is None


def test_a3_from_glass_is_upright():
    img = Image.new("L", (1754, 1240), 255)
    d = ImageDraw.Draw(img)
    for y in range(150, 900, 60):
        d.text((120, y), "Total 1 145 526,18 and some words here", fill=0, font=ImageFont.load_default(26))
    buf = io.BytesIO()
    img.transpose(Image.Transpose.ROTATE_90).save(buf, "JPEG", quality=85)
    with pymupdf.open() as doc:
        _append(doc, buf.getvalue(), ScanSettings(source="glass", paper="A3", dpi=150, rotate=AUTO_TURN))
        assert doc[0].rotation == 90
