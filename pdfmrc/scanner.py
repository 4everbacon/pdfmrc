"""Сканування з мережевого БФП без драйверів: eSCL (AirScan / Mopria) або WSD (WS-Scan)."""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
import pymupdf

from . import netpath, wsd
from .i18n import _

CONFIG = Path.home() / ".pdfmrc" / "scanner.json"
UNIT = 300 / 25.4            # eSCL міряє область у 1/300 дюйма
AUTO_TURN = -1               # поворот за напрямком рядків
PAGE_TIMEOUT = 180           # с без відповіді, поки апарат не каже, що працює. Довгу стопку C7020 спершу сканує
                             # цілком (близько 1 с на аркуш) і лише тоді віддає першу сторінку.

PAPERS = {                   # мм: коротка й довга сторони
    "A4": (210, 297),
    "A3": (297, 420),
    "A5": (148, 210),
    "Letter": (215.9, 279.4),
    "Legal": (215.9, 355.6),
}
MODES = {"RGB24": "Кольоровий", "Grayscale8": "Відтінки сірого", "BlackAndWhite1": "Чорно-білий (1 біт)"}
INTENTS = {"Document": "Текст", "TextAndGraphic": "Текст і графіка", "Photo": "Фото"}
ADF_PROBLEMS = {
    "ScannerAdfJam": "застряг папір",
    "ScannerAdfDoorOpen": "відкрито кришку автоподавача",
    "ScannerAdfMispick": "не вдалося захопити аркуш",
    "ScannerAdfMultipickDetected": "захоплено кілька аркушів одразу",
    "ScannerAdfHatchOpen": "відкрито кришку автоподавача",
    "ScannerAdfInputTrayFailed": "несправний лоток автоподавача",
}


class ScanError(RuntimeError):
    """Помилка, яку показуємо користувачеві без трасування."""


@dataclass
class SourceCaps:
    max_width: int
    max_height: int
    modes: list[str]
    resolutions: list[int]
    intents: list[str]


@dataclass
class ScannerCaps:
    model: str
    glass: SourceCaps | None
    feeder: SourceCaps | None
    duplex: SourceCaps | None
    capacity: int
    ranges: dict[str, tuple[int, int, int]]     # Brightness тощо: (min, max, типове)
    formats: list[str] = field(default_factory=list)    # формати файлів WSD

    def source(self, settings: "ScanSettings") -> SourceCaps | None:
        if settings.source == "glass":
            return self.glass
        return self.duplex if settings.duplex else self.feeder


@dataclass
class ScanSettings:
    source: str = "feeder"              # feeder | glass
    duplex: bool = False
    flip_back: bool = False             # зворот перевернуто, як у календаря
    mode: str = "RGB24"
    dpi: int = 300
    paper: str = "A4"
    landscape: bool = False             # аркуш подається довгим краєм уперед
    rotate: int = 0                     # поворот готових сторінок за годинниковою або AUTO_TURN
    intent: str = "Document"
    adjust: dict[str, int] = field(default_factory=dict)


def usual_feed(paper: str) -> tuple[bool, int]:
    """(довгим краєм уперед, поворот), як зазвичай кладуть цей папір: A4 боком, A3 інакше не вміщується."""
    return paper not in ("A3", "Legal"), AUTO_TURN


@dataclass
class Device:
    """Мережевий сканер і як із ним говорити."""
    name: str = ""
    host: str = ""                  # IP-адреса або ім'я в мережі
    protocol: str = "auto"          # auto (eSCL через HTTPS, HTTP, потім WSD) | https | http | wsd
    port: int = 0                   # 0: 443 для HTTPS, 80 для HTTP
    path: str = "eSCL"              # корінь eSCL на апараті
    verify_tls: bool = False        # у більшості БФП сертифікат самопідписаний, перевірити його нема чим
    legacy_tls: bool = True         # старі шифри: VersaLink погоджується лише на AES256-SHA256
    timeout: int = 15               # с на звичайний запит

    @property
    def label(self) -> str:
        return self.name or self.host


PROTOCOLS = ("auto", "https", "http", "wsd")


def parse_address(address: str) -> tuple[str, str | None, int]:
    """(вузол, протокол з адреси чи None, порт або 0) з того, що вставили в поле адреси."""
    text = address.strip()
    scheme = None
    for s in ("https", "http"):
        if text.lower().startswith(s + "://"):
            scheme, text = s, text[len(s) + 3:]
            break
    text = text.split("/")[0].strip()
    port = 0
    if text.count(":") == 1:
        text, _sep, tail = text.partition(":")
        # 9100 це порт друку. Адресу часто копіюють разом із ним.
        if tail.isdigit() and tail != "9100":
            port = int(tail)
    if not text or any(c in text for c in " ?#@"):
        raise ScanError(_("вкажіть IP-адресу сканера, наприклад 192.168.1.50"))
    return text, scheme, port


@dataclass
class ScanResult:
    path: Path
    pages: int
    warning: str | None = None


def _name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _all(node: ET.Element, name: str) -> list[ET.Element]:
    return [e for e in node.iter() if _name(e.tag) == name]


def _text(node: ET.Element, name: str, default: str = "") -> str:
    return next((e.text.strip() for e in _all(node, name) if e.text), default)


def parse_capabilities(xml: bytes) -> ScannerCaps:
    root = ET.fromstring(xml)

    def source(tag: str) -> SourceCaps | None:
        found = _all(root, tag)
        if not found:
            return None
        n = found[0]
        unique = lambda items: list(dict.fromkeys(items))
        return SourceCaps(
            int(_text(n, "MaxWidth", "2550")), int(_text(n, "MaxHeight", "3508")),
            unique(e.text.strip() for e in _all(n, "ColorMode") if e.text),
            sorted({int(e.text) for e in _all(n, "XResolution") if e.text}),
            unique(e.text.strip() for e in _all(n, "Intent") if e.text))

    ranges = {}
    for name in ("Brightness", "Contrast", "Sharpen", "CompressionFactor"):
        for n in _all(root, name + "Support"):
            ranges[name] = tuple(int(_text(n, k, "0")) for k in ("Min", "Max", "Normal"))
    return ScannerCaps(_text(root, "MakeAndModel", "Сканер"), source("PlatenInputCaps"),
                       source("AdfSimplexInputCaps"), source("AdfDuplexInputCaps"),
                       int(_text(root, "FeederCapacity", "0")), ranges)


def region(settings: ScanSettings, caps: SourceCaps) -> tuple[int, int]:
    """Розмір області сканування (ширина, висота) у 1/300 дюйма."""
    short, long = (round(mm * UNIT) for mm in PAPERS[settings.paper])
    w, h = (long, short) if settings.landscape else (short, long)
    # Апарат округлює свої межі вниз, тож кілька одиниць різниці не заважають.
    if w > caps.max_width + 10 or h > caps.max_height + 10:
        text = (_("{paper} довгим краєм уперед не вміщується в цей сканер. Змініть орієнтацію.") if settings.landscape
                else _("{paper} коротким краєм уперед не вміщується в цей сканер. Змініть орієнтацію."))
        raise ScanError(text.format(paper=settings.paper))
    return min(w, caps.max_width), min(h, caps.max_height)


def settings_xml(s: ScanSettings, caps: ScannerCaps) -> bytes:
    src = caps.source(s)
    w, h = region(s, src)
    # JPEG приходить по одній сторінці, тож видно поступ. 1-бітного JPEG не буває, для нього PDF.
    fmt = "application/pdf" if s.mode == "BlackAndWhite1" else "image/jpeg"
    adjust = "".join(f"<scan:{k}>{max(caps.ranges[k][0], min(caps.ranges[k][1], v))}</scan:{k}>"
                     for k, v in s.adjust.items() if k in caps.ranges and v != caps.ranges[k][2])
    intent = f"<scan:Intent>{s.intent}</scan:Intent>" if s.intent in src.intents else ""
    source = "Platen" if s.source == "glass" else "Feeder"
    duplex = "" if s.source == "glass" else f"<scan:Duplex>{str(s.duplex).lower()}</scan:Duplex>"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<scan:ScanSettings xmlns:scan="http://schemas.hp.com/imaging/escl/2011/05/03" \
xmlns:pwg="http://www.pwg.org/schemas/2010/12/sm">
<pwg:Version>2.62</pwg:Version>{intent}
<pwg:ScanRegions><pwg:ScanRegion>
<pwg:ContentRegionUnits>escl:ThreeHundredthsOfInches</pwg:ContentRegionUnits>
<pwg:Height>{h}</pwg:Height><pwg:Width>{w}</pwg:Width>
<pwg:XOffset>0</pwg:XOffset><pwg:YOffset>0</pwg:YOffset>
</pwg:ScanRegion></pwg:ScanRegions>
<pwg:InputSource>{source}</pwg:InputSource>{duplex}
<scan:ColorMode>{s.mode}</scan:ColorMode>
<scan:XResolution>{s.dpi}</scan:XResolution><scan:YResolution>{s.dpi}</scan:YResolution>
<pwg:DocumentFormat>{fmt}</pwg:DocumentFormat><scan:DocumentFormatExt>{fmt}</scan:DocumentFormatExt>
{adjust}</scan:ScanSettings>""".encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _HttpFrom(urllib.request.HTTPHandler):
    """HTTP з указаної адреси відправника (обхід VPN, див. netpath)."""

    def __init__(self, source: str | None):
        super().__init__()
        self.source = (source, 0) if source else None

    def http_open(self, req):
        return self.do_open(http.client.HTTPConnection, req, source_address=self.source)


class _HttpsFrom(urllib.request.HTTPSHandler):
    def __init__(self, source: str | None, context: ssl.SSLContext):
        super().__init__(context=context)
        self.source = (source, 0) if source else None

    def https_open(self, req):
        return self.do_open(http.client.HTTPSConnection, req, context=self._context, source_address=self.source)


class Scanner:
    """Сканер eSCL. Scanner(device) для протоколу wsd дає WsdScanner, а для auto стає ним сам,
    якщо eSCL не відповідає, а WSD так."""

    def __new__(cls, device: Device | str):
        if cls is Scanner and isinstance(device, Device) and device.protocol == "wsd":
            cls = WsdScanner
        return super().__new__(cls)

    def __init__(self, device: Device | str):
        if isinstance(device, str):
            device = Device(host=device)
        host, scheme, port = parse_address(device.host)
        self.device = device
        self.host = host
        self.port = device.port or port
        self.schemes = [scheme] if scheme and device.protocol == "auto" else \
            ["https", "http"] if device.protocol == "auto" else [device.protocol]
        self.root = "/" + device.path.strip("/") if device.path.strip("/") else ""
        self.timeout = max(3, device.timeout)
        self.base: str | None = None
        self.auto = device.protocol == "auto"
        context = self._context = ssl.create_default_context()
        if not device.verify_tls:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        if device.legacy_tls:
            context.set_ciphers("DEFAULT:@SECLEVEL=1")
        # Якщо VPN перехоплює маршрут до апарата, звертаємося з офісної адреси комп'ютера.
        self.bypass = netpath.bypass_source(host)
        self._use_source(self.bypass)

    def _use_source(self, source: str | None) -> None:
        self.source = source
        # Без проксі: апарат у локальній мережі.
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _HttpFrom(source), _HttpsFrom(source, self._context), _NoRedirect)

    def _sources(self) -> list[str | None]:
        """Спершу обхід VPN, якщо він потрібен, потім звичайний маршрут системи."""
        return [self.bypass, None] if self.bypass else [None]

    def _request(self, method: str, path: str, body: bytes | None = None, timeout: float | None = None):
        """Повертає (код, заголовки, тіло). Коди помилок HTTP не є винятком."""
        req = urllib.request.Request(self.base + path, data=body, method=method)
        if body is not None:
            req.add_header("Content-Type", "text/xml")
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read()

    def _connect(self) -> None:
        if self.base:
            return
        host = f"[{self.host}]" if ":" in self.host else self.host
        answered = False
        for source in self._sources():
            self._use_source(source)
            for scheme in self.schemes:
                self.base = f"{scheme}://{host}" + (f":{self.port}" if self.port else "")
                try:
                    code = self._request("GET", f"{self.root}/ScannerStatus", timeout=min(6, self.timeout))[0]
                    if code in (200, 401, 503):
                        return
                    answered = True
                except ssl.SSLCertVerificationError as e:
                    self.base = None
                    raise ScanError(_("сертифікат сканера {host} не пройшов перевірку. Вимкніть перевірку "
                                      "сертифіката в параметрах сканера").format(host=self.host)) from e
                except (OSError, urllib.error.URLError):
                    pass
            if answered:
                break
        self.base = None
        if self.auto and WsdScanner.adopt(self):
            return
        if answered:
            # Вебінтерфейс є, а служби сканування немає: найчастіше її вимкнено в налаштуваннях апарата.
            raise ScanError(_("апарат {host} відповідає, але сканування через мережу (eSCL чи WSD) у ньому "
                              "вимкнене. Увімкніть AirPrint, Mopria або WSD сканування у вебінтерфейсі апарата "
                              "(потрібні права адміністратора) або перевірте шлях eSCL у параметрах сканера."
                              ).format(host=self.host))
        raise ScanError(_("сканер {host} не відповідає. Перевірте адресу, мережу й чи ввімкнено в апараті "
                          "eSCL (AirScan) або WSD.").format(host=self.host))

    def capabilities(self) -> ScannerCaps:
        self._connect()
        if type(self) is not Scanner:       # _connect перейшов на WSD
            return self.capabilities()
        code, _hdr, body = self._call("GET", f"{self.root}/ScannerCapabilities")
        if code != 200:
            raise ScanError(_("сканер не повідомив свої можливості (код {code})").format(code=code))
        try:
            return parse_capabilities(body)
        except (ET.ParseError, ValueError) as e:
            raise ScanError(_("незрозуміла відповідь сканера: {e}").format(e=e)) from e

    def status(self) -> tuple[str, str]:
        """(стан апарата, стан автоподавача)."""
        self._connect()
        if type(self) is not Scanner:
            return self.status()
        code, _hdr, body = self._call("GET", f"{self.root}/ScannerStatus")
        if code != 200:
            return "Unknown", ""
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            return "Unknown", ""
        return _text(root, "State", "Unknown"), _text(root, "AdfState")

    def _call(self, *args, **kwargs):
        try:
            return self._request(*args, **kwargs)
        except (socket.timeout, TimeoutError) as e:
            raise ScanError(_("сканер перестав відповідати")) from e
        except (OSError, urllib.error.URLError) as e:
            raise ScanError(_("зв'язок зі сканером перервано: {e}").format(e=getattr(e, "reason", e))) from e

    def scan(self, s: ScanSettings, caps: ScannerCaps, output: Path,
             progress: Callable[[int], None] | None = None, stop: threading.Event | None = None,
             on_page: Callable[[bytes], None] | None = None) -> ScanResult:
        """Сканує всі аркуші з лотка (або один зі скла) в один PDF.

        on_page одразу отримує кожну сторінку окремим PDF, уже повернуту як слід."""
        stop = stop or threading.Event()
        if caps.source(s) is None:
            raise ScanError(_("сканер не підтримує це джерело паперу"))
        state, adf = self.status()
        if s.source == "feeder":
            if adf in ADF_PROBLEMS:
                raise ScanError(_("автоподавач: {problem}").format(problem=_(ADF_PROBLEMS[adf])))
            if adf == "ScannerAdfEmpty":
                raise ScanError(_("в автоподавачі немає паперу"))
        if state == "Processing":
            raise ScanError(_("сканер зайнятий іншим завданням, спробуйте трохи згодом"))
        job = self._start(s, caps)

        pdf, warning = pymupdf.open(), None
        finished = False
        try:
            while not stop.is_set():
                try:
                    data = self._next_page(job, stop)
                except ScanError as e:
                    if not len(pdf):
                        raise
                    warning = _("{error}; збережено сторінок: {n}").format(error=e, n=len(pdf))
                    break
                if data is None:
                    finished = True
                    break
                ready = len(pdf)
                _append(pdf, data, s)
                if on_page:
                    for i in range(ready, len(pdf)):
                        on_page(_single(pdf, i))
                if progress:
                    progress(len(pdf))
            if finished and s.source == "feeder":
                adf = self._quiet_adf_state()
                if adf in ADF_PROBLEMS:
                    warning = _("автоподавач: {problem}; перевірте, чи всі сторінки на місці").format(
                        problem=_(ADF_PROBLEMS[adf]))
        finally:
            if not finished:
                self._cancel(job)
        if len(pdf) and not warning and s.source == "feeder" and fed_other_way(pdf, s):
            warning = (_("схоже, аркуші лежали довгим краєм уперед, тому текст зрізано. "
                         "Змініть «Орієнтацію аркуша» й відскануйте ще раз") if not s.landscape else
                       _("схоже, аркуші лежали коротким краєм уперед, тому текст зрізано. "
                         "Змініть «Орієнтацію аркуша» й відскануйте ще раз"))
        if not len(pdf):
            raise ScanError(_("сканування зупинено") if stop.is_set() else
                            warning or _("сканер не віддав жодної сторінки"))
        if stop.is_set():
            warning = _("сканування зупинено; збережено сторінок: {n}").format(n=len(pdf))
        output.parent.mkdir(parents=True, exist_ok=True)
        pages = len(pdf)
        pdf.save(output, garbage=3)
        return ScanResult(output, pages, warning)

    def _start(self, s: ScanSettings, caps: ScannerCaps) -> str:
        """Створює завдання сканування й повертає його адресу."""
        body = settings_xml(s, caps)
        code, headers, _body = self._call("POST", f"{self.root}/ScanJobs", body, timeout=max(60, self.timeout))
        if code != 201 or not headers.get("Location"):
            raise ScanError(_({
                401: "сканер вимагає входу. Дозвольте сканування без входу в налаштуваннях апарата",
                403: "сканування заборонено в налаштуваннях апарата",
                409: "сканер не прийняв ці параметри",
                503: "сканер зайнятий, спробуйте трохи згодом",
            }.get(code, "сканер відхилив завдання (код {code})")).format(code=code))
        # Апарат може вказати в адресі своє ім'я або http, тому беремо лише шлях.
        return urllib.parse.urlsplit(headers["Location"]).path.rstrip("/")

    def _next_page(self, job: str, stop: threading.Event) -> bytes | None:
        """Чекає наступну сторінку. None означає, що аркуші скінчилися."""
        deadline = time.monotonic() + PAGE_TIMEOUT
        while True:
            code, headers, data = self._call("GET", f"{job}/NextDocument", timeout=PAGE_TIMEOUT)
            if code == 200 and data:
                return data
            if code in (404, 410):
                return None
            if code != 503:
                raise ScanError(_("сканер перервав завдання (код {code})").format(code=code))
            if time.monotonic() > deadline:
                if not self._still_working():
                    raise ScanError(_("сканер не віддав сторінку вчасно"))
                deadline = time.monotonic() + PAGE_TIMEOUT
            try:
                pause = float(headers.get("Retry-After") or 1)
            except ValueError:
                pause = 1
            if stop.wait(min(max(pause, 0.5), 5)):
                raise ScanError(_("сканування зупинено"))

    def _still_working(self) -> bool:
        """Чи апарат досі сканує: тоді на сторінку варто чекати далі."""
        try:
            return self.status()[0] == "Processing"
        except ScanError:
            return False

    def _quiet_adf_state(self) -> str:
        try:
            return self.status()[1]
        except ScanError:
            return ""

    def _cancel(self, job: str) -> None:
        try:
            self._request("DELETE", job, timeout=10)
        except (OSError, urllib.error.URLError):
            pass


class WsdScanner(Scanner):
    """Сканер WSD (WS-Scan). Той самий інтерфейс, що й у Scanner, інші лише запити."""

    def __init__(self, device: Device | str):
        super().__init__(device)
        self.endpoint = ""      # urn:uuid:... апарата, з WS-Discovery
        self.service = ""       # адреса служби сканування
        self.model = ""

    @classmethod
    def adopt(cls, scanner: Scanner) -> bool:
        """Перетворює сканер з протоколом auto на WSD, якщо апарат відповідає через WSD."""
        probe = object.__new__(cls)
        probe.__dict__.update(scanner.__dict__)
        probe.endpoint = probe.service = probe.model = ""
        try:
            probe._connect()
        except ScanError:
            return False
        scanner.__class__ = cls
        scanner.__dict__.update(probe.__dict__)
        return True

    def _connect(self) -> None:
        if self.service:
            return
        host = f"[{self.host}]" if ":" in self.host else self.host
        guess = f"http://{host}" + (f":{self.port}" if self.port and self.port != 80 else "") + "/ws/"
        last: Exception | None = None
        for source in self._sources():
            found = wsd.discover_one(self.host, min(3, self.timeout), source)
            endpoint, addresses = found if found else ("", [])
            for url in dict.fromkeys(addresses + [guess]):
                try:
                    _ctype, data = wsd.Client(url, min(6, self.timeout), source).call(
                        endpoint or url, "http://schemas.xmlsoap.org/ws/2004/09/transfer/Get")
                    info = wsd.parse_metadata(data, url)
                except (OSError, wsd.WsdError, ET.ParseError) as e:
                    last = e
                    continue
                self.endpoint, self.service, self.model, self.source = endpoint, info.service, info.model, source
                return
        raise ScanError(_("сканер {host} не відповідає через WSD: {e}").format(host=self.host, e=last))

    def _client(self, timeout: float) -> wsd.Client:
        return wsd.Client(self.service, timeout, self.source)

    def _soap(self, action: str, body: str = "", timeout: float | None = None) -> tuple[str, bytes]:
        self._connect()
        try:
            return self._client(self.timeout).call(self.service, f"{wsd.SCAN}/{action}", body, timeout)
        except (socket.timeout, TimeoutError) as e:
            raise ScanError(_("сканер перестав відповідати")) from e
        except OSError as e:
            raise ScanError(_("зв'язок зі сканером перервано: {e}").format(e=e)) from e
        except wsd.WsdError as e:
            raise ScanError(_("сканер відхилив запит: {e}").format(e=e)) from e

    def _elements(self, *names: str) -> bytes:
        body = "".join(f"<sca:Name>sca:{n}</sca:Name>" for n in names)
        return self._soap("GetScannerElements", "<sca:GetScannerElementsRequest><sca:RequestedElements>"
                          f"{body}</sca:RequestedElements></sca:GetScannerElementsRequest>")[1]

    def capabilities(self) -> ScannerCaps:
        data = self._elements("ScannerDescription", "ScannerConfiguration")
        try:
            return wsd.parse_elements(data, self.model)
        except (ET.ParseError, ValueError, wsd.WsdError) as e:
            raise ScanError(_("незрозуміла відповідь сканера: {e}").format(e=e)) from e

    def status(self) -> tuple[str, str]:
        try:
            return wsd.parse_status(self._elements("ScannerStatus"))
        except ET.ParseError:
            return "Unknown", ""

    def _start(self, s: ScanSettings, caps: ScannerCaps) -> tuple[str, str]:
        try:
            _ctype, data = self._client(max(60, self.timeout)).call(
                self.service, f"{wsd.SCAN}/CreateScanJob", wsd.scan_ticket(s, caps))
        except OSError as e:
            raise ScanError(_("зв'язок зі сканером перервано: {e}").format(e=e)) from e
        except wsd.WsdError as e:
            text = {"ServerErrorNotAcceptingJobs": _("сканер зайнятий, спробуйте трохи згодом"),
                    "ClientErrorNoImagesAvailable": _("в автоподавачі немає паперу")}.get(e.code)
            raise ScanError(text or _("сканер відхилив завдання: {e}").format(e=e)) from e
        root = ET.fromstring(wsd.multipart_parts("application/soap+xml", data)[0][1])
        job, token = wsd._text(root, "JobId"), wsd._text(root, "JobToken")
        if not job:
            raise ScanError(_("сканер не повідомив номер завдання"))
        return job, token

    def _next_page(self, job: tuple[str, str], stop: threading.Event) -> bytes | None:
        body = (f"<sca:RetrieveImageRequest><sca:JobId>{job[0]}</sca:JobId><sca:JobToken>{job[1]}</sca:JobToken>"
                "<sca:DocumentDescription><sca:DocumentName>page</sca:DocumentName></sca:DocumentDescription>"
                "</sca:RetrieveImageRequest>")
        deadline = time.monotonic() + PAGE_TIMEOUT
        while True:
            try:
                ctype, data = self._client(PAGE_TIMEOUT).call(
                    self.service, f"{wsd.SCAN}/RetrieveImage", body)
            except (socket.timeout, TimeoutError) as e:
                if stop.is_set() or not self._still_working():
                    raise ScanError(_("сканер не віддав сторінку вчасно")) from e
                deadline = time.monotonic() + PAGE_TIMEOUT
                continue
            except OSError as e:
                raise ScanError(_("зв'язок зі сканером перервано: {e}").format(e=e)) from e
            except wsd.WsdError as e:
                # Сторінки скінчилися; деякі апарати після останньої вже не знають завдання.
                if e.code in ("ClientErrorNoImagesAvailable", "ClientErrorJobIdNotFound"):
                    return None
                if e.code not in ("ServerErrorTemporaryError", "ServerErrorNotAcceptingJobs"):
                    raise ScanError(_("сканер перервав завдання: {e}").format(e=e)) from e
                if time.monotonic() > deadline:
                    if not self._still_working():
                        raise ScanError(_("сканер не віддав сторінку вчасно")) from e
                    deadline = time.monotonic() + PAGE_TIMEOUT
                if stop.wait(1):
                    raise ScanError(_("сканування зупинено")) from e
                continue
            image = wsd.image_from(ctype, data)
            if not image:
                raise ScanError(_("сканер не надіслав зображення сторінки"))
            return image

    def _cancel(self, job: tuple[str, str]) -> None:
        try:
            self._client(10).call(self.service, f"{wsd.SCAN}/CancelJob",
                                              f"<sca:CancelJobRequest><sca:JobId>{job[0]}</sca:JobId>"
                                              "</sca:CancelJobRequest>")
        except (OSError, wsd.WsdError):
            pass


def lines_run_down(page: pymupdf.Page) -> bool | None:
    """Чи йдуть рядки тексту згори вниз, тобто сторінка лежить боком. None, якщо тексту замало.

    Літери в слові стоять щільніше, ніж рядки. Тому розмазування вздовж рядка зливає літери у слова,
    а поперек майже нічого не змінює. Догори дригом від нормального цим не відрізнити, для цього upside_down.
    """
    dpi = 150
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    ink = (gray < 160).astype(np.uint8)
    _n, labels, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    w, h = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
    letter = (np.maximum(w, h) >= 5) & (np.maximum(w, h) <= 40) & (stats[:, cv2.CC_STAT_AREA] >= 8)
    letter[0] = False
    if letter.sum() < 40:
        return None
    letters = letter[labels].astype(np.uint8)
    along, down = (cv2.connectedComponents(cv2.morphologyEx(letters, cv2.MORPH_CLOSE, np.ones(k, np.uint8)))[0]
                   for k in ((1, 7), (7, 1)))
    if max(along, down) < 1.15 * min(along, down):
        return None
    return down < along


_direction_net = None


def _text_lines(gray: np.ndarray, dpi: int) -> list[tuple[int, int, int, int]]:
    """Рамки рядків тексту (x, y, ширина, висота), найдовші першими."""
    s = dpi / 150
    ink = (gray < 160).astype(np.uint8)
    _n, labels, stats, _c = cv2.connectedComponentsWithStats(ink, connectivity=8)
    w, h = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
    letter = ((np.maximum(w, h) >= 4 * s) & (np.maximum(w, h) <= 40 * s)
              & (stats[:, cv2.CC_STAT_AREA] >= 6 * s * s))
    letter[0] = False
    letters = cv2.morphologyEx(letter[labels].astype(np.uint8), cv2.MORPH_CLOSE,
                               np.ones((1, max(3, round(dpi * 0.04))), np.uint8))
    _n, _l, boxes, _c = cv2.connectedComponentsWithStats(letters, connectivity=8)
    found = [tuple(int(v) for v in b[:4]) for b in boxes[1:] if 8 * s <= b[3] <= 45 * s and b[2] >= 4 * b[3]]
    return sorted(found, key=lambda b: -b[2])


def upside_down(page: pymupdf.Page, lines: int = 40) -> bool | None:
    """Чи стоїть сторінка (з урахуванням її повороту) догори дригом. None, якщо тексту замало.

    Кожен рядок оцінює невелика нейромережа напрямку тексту з PaddleOCR (Apache 2.0, text_direction.onnx),
    рішення приймає середнє. На 51 сторінці сканів вона не помилилася ні разу в жодному положенні.
    """
    global _direction_net
    if _direction_net is None:
        # З пам'яті: OpenCV не відкриває файл, якщо в шляху є кирилиця.
        model = Path(__file__).with_name("text_direction.onnx").read_bytes()
        _direction_net = cv2.dnn.readNetFromONNX(np.frombuffer(model, np.uint8))
    dpi = 150
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width]
    boxes = _text_lines(gray, dpi)[:lines]
    if len(boxes) < 5:
        return None
    batch = np.zeros((len(boxes), 3, 48, 192), np.float32)
    for n, (x, y, w, h) in enumerate(boxes):
        pad = max(2, h // 4)
        crop = gray[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
        width = min(192, int(np.ceil(48 * crop.shape[1] / crop.shape[0])))
        batch[n, :, :, :width] = cv2.resize(crop, (width, 48)).astype(np.float32) / 127.5 - 1
    _direction_net.setInput(batch)
    return float(_direction_net.forward()[:, 1].mean()) > 0.5


def fed_other_way(pdf: pymupdf.Document, s: ScanSettings) -> bool:
    """Чи схоже, що аркуші подали не тим краєм, який вибрано, і частину тексту зрізано.

    Краю паперу на скані не видно: апарат вибілює фон. Тому шукаємо дві ознаки разом:
    на всіх сторінках порожньо далі короткого боку аркуша, а десь чорнило впирається в бічний край.
    """
    short, long = PAPERS[s.paper]
    dpi, cut = 50, False
    for page in pdf:
        # Поворот стосується лише показу, а тут потрібне зображення таким, як воно вийшло з апарата.
        turn = page.rotation
        page.set_rotation(0)
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
        page.set_rotation(turn)
        ink = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.stride)[:, :pix.width] < 190
        if s.landscape:
            ink = ink.T
        rows = np.flatnonzero(ink.sum(axis=1) >= 2)
        if not len(rows):
            continue
        if (rows[-1] - rows[0]) / dpi * 25.4 > short + 3:
            return False
        # Кілька міліметрів по краях апарат не сканує, тож зрізаний текст закінчується трохи раніше.
        edge = round(0.14 * dpi)
        cut |= bool((ink[:, :edge].sum() >= 4) or (ink[:, -edge:].sum() >= 4))
    return cut


def _append(pdf: pymupdf.Document, data: bytes, s: ScanSettings) -> None:
    first = len(pdf)
    try:
        if data[:5] == b"%PDF-":
            with pymupdf.open(stream=data, filetype="pdf") as part:
                pdf.insert_pdf(part)
        else:
            # JPEG вставляється без перекодування.
            pix = pymupdf.Pixmap(data)
            page = pdf.new_page(width=pix.width * 72 / s.dpi, height=pix.height * 72 / s.dpi)
            page.insert_image(page.rect, stream=data)
    except (RuntimeError, ValueError) as e:
        raise ScanError(_("пошкоджена сторінка від сканера: {e}").format(e=e)) from e
    for i in range(first, len(pdf)):
        back = s.source == "feeder" and s.duplex and s.flip_back and i % 2 == 1
        turn = s.rotate
        if turn == AUTO_TURN:
            sideways = lines_run_down(pdf[i])
            # Без тексту вважаємо, що аркуш книжковий, як більшість документів.
            turn = 0
            if s.landscape if sideways is None else sideways:
                # Альбомний A3 на склі коротким краєм (перевірено на C7020) стоїть навпаки, ніж A4 боком у лотку.
                turn = 90 if s.source == "glass" and not s.landscape else 270
        turn = (turn + (180 if back else 0)) % 360
        if turn:
            pdf[i].set_rotation((pdf[i].rotation + turn) % 360)
        if s.rotate == AUTO_TURN and upside_down(pdf[i]):
            pdf[i].set_rotation((pdf[i].rotation + 180) % 360)


def _single(pdf: pymupdf.Document, index: int) -> bytes:
    with pymupdf.open() as one:
        one.insert_pdf(pdf, from_page=index, to_page=index)
        return one.tobytes()


def split(data: bytes) -> list[bytes]:
    """Кожна сторінка PDF окремим PDF."""
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return [_single(pdf, i) for i in range(len(pdf))]


@dataclass
class Config:
    devices: list[Device] = field(default_factory=list)
    current: str = ""                                           # host вибраного апарата
    settings: dict[str, ScanSettings] = field(default_factory=dict)   # параметри сканування для кожного апарата
    window: dict = field(default_factory=dict)

    def device(self) -> Device | None:
        return next((d for d in self.devices if d.host == self.current), self.devices[0] if self.devices else None)

    def settings_for(self, host: str) -> ScanSettings:
        return self.settings.get(host) or ScanSettings()


def _build(kind, raw: dict):
    known = {f.name for f in fields(kind)}
    return kind(**{k: v for k, v in raw.items() if k in known})


def load_config(path: Path = CONFIG) -> Config:
    """Зіпсований файл не заважає працювати. Розуміє й старий формат з одним апаратом."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        window = dict(raw.get("window", {}))
        if "devices" not in raw:
            host = str(raw.get("host", ""))
            settings = _build(ScanSettings, raw.get("settings", {}))
            return Config([Device(host=host)] if host else [], host, {host: settings} if host else {}, window)
        devices = [_build(Device, d) for d in raw["devices"] if isinstance(d, dict) and d.get("host")]
        settings = {h: _build(ScanSettings, s) for h, s in raw.get("settings", {}).items() if isinstance(s, dict)}
        return Config(devices, str(raw.get("current", "")), settings, window)
    except (OSError, ValueError, TypeError, AttributeError):
        return Config()


def save_config(config: Config, path: Path = CONFIG) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"devices": [asdict(d) for d in config.devices], "current": config.current,
            "settings": {h: asdict(s) for h, s in config.settings.items()}, "window": config.window}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
