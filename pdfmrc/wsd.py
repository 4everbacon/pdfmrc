"""Сканування через WSD (Web Services on Devices, WS-Scan): ним користуються Windows і утиліти виробників.

Потрібен там, де eSCL (AirScan) вимкнено, а WSD увімкнено, як заводське налаштування деяких Xerox.
Апарат знаходиться пакетом WS-Discovery на UDP 3702, далі звичайні запити SOAP по HTTP, зазвичай на /ws/.
Сторінки приходять по одній у відповіді MIME multipart (MTOM).
"""

from __future__ import annotations

import email.parser
import email.policy
import http.client
import re
import select
import socket
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from xml.sax.saxutils import escape

from .i18n import _

DISCOVERY_PORT = 3702
MULTICAST = "239.255.255.250"
SCAN = "http://schemas.microsoft.com/windows/2006/08/wdp/scan"
UNIT = 1000 / 300               # WS-Scan міряє в 1/1000 дюйма, решта програми в 1/300
# Назви призначень документа eSCL, якими користується вікно сканування, і їхні відповідники у WS-Scan.
CONTENT = {"Document": "Text", "TextAndGraphic": "Mixed", "Photo": "Photo"}
# Причини стану апарата, що заважають сканувати з автоподавача, у назвах eSCL.
REASONS = {"MediaJam": "ScannerAdfJam", "MultipleFeedError": "ScannerAdfMultipickDetected",
           "CoverOpen": "ScannerAdfDoorOpen", "InterlockOpen": "ScannerAdfDoorOpen"}

_ENVELOPE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" \
xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" \
xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:sca="{scan}">
<soap:Header><wsa:To>{to}</wsa:To><wsa:Action>{action}</wsa:Action><wsa:MessageID>urn:uuid:{id}</wsa:MessageID>
<wsa:ReplyTo><wsa:Address>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</wsa:Address></wsa:ReplyTo>
</soap:Header><soap:Body>{body}</soap:Body></soap:Envelope>"""


class WsdError(Exception):
    """Збій WSD. code: підкод SOAP Fault, наприклад ClientErrorNoImagesAvailable."""

    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.code = code


def envelope(to: str, action: str, body: str = "") -> bytes:
    return _ENVELOPE.format(scan=SCAN, to=escape(to), action=action, id=uuid.uuid4(), body=body).encode()


def _name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(node: ET.Element, *path: str) -> ET.Element | None:
    """Перший вкладений елемент за ланцюжком локальних назв (без простору імен)."""
    for name in path:
        node = next((e for e in node.iter() if _name(e.tag) == name and e is not node), None)
        if node is None:
            return None
    return node


def _texts(node: ET.Element | None, name: str) -> list[str]:
    if node is None:
        return []
    return [e.text.strip() for e in node.iter() if _name(e.tag) == name and e.text and e.text.strip()]


def _text(node: ET.Element | None, *path: str, default: str = "") -> str:
    found = _find(node, *path) if node is not None else None
    return found.text.strip() if found is not None and found.text else default


# --- WS-Discovery

def probe_message() -> bytes:
    # Без ReplyTo і з префіксом sca в заголовку конверта: інакше Xerox VersaLink мовчить.
    return f"""<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" \
xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" \
xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:sca="{SCAN}">
<soap:Header><wsa:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</wsa:To>
<wsa:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</wsa:Action>
<wsa:MessageID>urn:uuid:{uuid.uuid4()}</wsa:MessageID></soap:Header>
<soap:Body><wsd:Probe><wsd:Types>sca:ScanDeviceType</wsd:Types></wsd:Probe></soap:Body></soap:Envelope>""".encode()


def parse_probe_match(data: bytes) -> tuple[str, list[str]] | None:
    """(адреса кінцевої точки urn:uuid:..., адреси HTTP) з відповіді ProbeMatch, якщо це сканер."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    match = _find(root, "ProbeMatch")
    if match is None or "ScanDeviceType" not in _text(match, "Types"):
        return None
    xaddrs = [a for a in _text(match, "XAddrs").split() if a.lower().startswith("http")]
    return _text(match, "EndpointReference", "Address"), xaddrs


def discover_one(host: str, timeout: float = 3.0, source: str | None = None) -> tuple[str, list[str]] | None:
    """Питає один апарат напряму, без групової розсилки: так працює й через маршрутизатор.
    source: адреса відправника для обходу VPN (див. netpath)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        try:
            if source:
                s.bind((source, 0))
            s.sendto(probe_message(), (host, DISCOVERY_PORT))
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                data, _addr = s.recvfrom(65535)
                found = parse_probe_match(data)
                if found:
                    return found
        except OSError:
            return None
    return None


def browse(timeout: float = 3.0, stop=None, local: list[str] | None = None) -> dict[str, tuple[str, list[str]]]:
    """Групова розсилка WS-Discovery з кожного адаптера: {IP: (кінцева точка, адреси HTTP)}.
    Окремо з кожної адреси, бо інакше розсилка піде лише в тунель VPN."""
    from .netpath import local_ipv4
    found = {}
    sockets = []
    for ip in (local_ipv4() if local is None else local) or [""]:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            if ip:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                s.bind((ip, 0))
            s.setblocking(False)
            s.sendto(probe_message(), (MULTICAST, DISCOVERY_PORT))
            sockets.append(s)
        except OSError:
            s.close()
    try:
        deadline = time.monotonic() + timeout
        while sockets and time.monotonic() < deadline and not (stop and stop.is_set()):
            ready, _w, _x = select.select(sockets, [], [], 0.3)
            for s in ready:
                try:
                    data, (ip, _port) = s.recvfrom(65535)
                except OSError:
                    continue
                match = parse_probe_match(data)
                if match:
                    found[ip] = match
    finally:
        for s in sockets:
            s.close()
    return found


# --- можливості

@dataclass
class Description:
    model: str
    service: str            # адреса служби сканування


def parse_metadata(data: bytes, fallback: str) -> Description:
    """Модель і адреса служби сканування з відповіді WS-Transfer Get."""
    root = ET.fromstring(data)
    maker, model = _text(root, "ThisModel", "Manufacturer"), _text(root, "ThisModel", "ModelName")
    service = fallback
    for hosted in (e for e in root.iter() if _name(e.tag) == "Hosted"):
        if "ScannerServiceType" in _text(hosted, "Types"):
            service = _text(hosted, "EndpointReference", "Address", default=fallback)
            break
    name = model if not maker or model.lower().startswith(maker.lower()) else f"{maker} {model}"
    return Description(name.strip(), service)


def fault(data: bytes) -> WsdError | None:
    """SOAP Fault у відповіді, якщо він є."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    node = _find(root, "Fault")
    if node is None:
        return None
    codes = [c.split(":")[-1] for c in _texts(node, "Value")]
    reason = _text(node, "Reason", "Text") or (codes[-1] if codes else "Fault")
    return WsdError(reason, codes[-1] if codes else "")


def multipart_parts(content_type: str, body: bytes) -> list[tuple[str, bytes]]:
    """Частини відповіді MTOM як (тип, дані). Звичайна відповідь SOAP повертається однією частиною."""
    if not content_type.lower().startswith("multipart/"):
        return [(content_type, body)]
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    message = email.parser.BytesParser(policy=email.policy.compat32).parsebytes(head + body)
    return [(p.get_content_type(), p.get_payload(decode=True) or b"") for p in message.walk()
            if not p.is_multipart()]


class Client:
    """Низькорівневі запити SOAP до однієї адреси HTTP."""

    def __init__(self, url: str, timeout: float, source: str | None = None):
        m = re.match(r"(https?)://([^/]+)(/.*)?$", url, re.I)
        if not m:
            raise WsdError(_("незрозуміла адреса служби WSD: {url}").format(url=url))
        self.url, self.https, self.netloc, self.path = url, m.group(1).lower() == "https", m.group(2), m.group(3) or "/"
        self.timeout = timeout
        self.source = (source, 0) if source else None

    def call(self, to: str, action: str, body: str = "", timeout: float | None = None) -> tuple[str, bytes]:
        """(тип вмісту, тіло) відповіді. Fault стає WsdError."""
        conn_type = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        conn = conn_type(self.netloc, timeout=timeout or self.timeout, source_address=self.source)
        try:
            conn.request("POST", self.path, envelope(to, action, body),
                         {"Content-Type": "application/soap+xml; charset=utf-8"})
            r = conn.getresponse()
            data, ctype = r.read(), r.getheader("Content-Type", "")
        finally:
            conn.close()
        parts = multipart_parts(ctype, data)
        problem = fault(parts[0][1]) if parts else None
        if problem:
            raise problem
        if r.status != 200:
            raise WsdError(_("апарат відповів кодом {code}").format(code=r.status))
        return ctype, data


# --- сканер WSD з тим самим інтерфейсом, що й eSCL

def _source(node: ET.Element | None, intents: list[str]):
    """SourceCaps з опису скла, переднього чи зворотного боку автоподавача."""
    from .scanner import SourceCaps
    if node is None:
        return None
    child = lambda suffix: next((e for e in node.iter() if _name(e.tag).endswith(suffix)), None)
    size = child("MaximumSize")
    width, height = int(_text(size, "Width", default="8500")), int(_text(size, "Height", default="11690"))
    dpi = sorted({int(v) for v in _texts(_find(child("Resolutions"), "Widths"), "Width") if v.isdigit()})
    return SourceCaps(int(width / UNIT), int(height / UNIT), list(dict.fromkeys(_texts(child("Color"), "ColorEntry"))),
                      dpi or [300], intents)


def parse_elements(data: bytes, model: str):
    """ScannerCaps з відповіді GetScannerElements (sca:ScannerConfiguration)."""
    from .scanner import ScannerCaps
    root = ET.fromstring(data)
    config = _find(root, "ScannerConfiguration")
    if config is None:
        raise WsdError(_("апарат не повідомив свої можливості"))
    supported = _texts(_find(config, "ContentTypesSupported"), "ContentTypeValue")
    intents = [k for k, v in CONTENT.items() if v in supported]
    adf = _find(config, "ADF")
    duplex = adf is not None and _text(adf, "ADFSupportsDuplex").lower() in ("true", "1")
    front = _source(_find(adf, "ADFFront") if adf is not None else None, intents)
    name = model or _text(root, "ScannerDescription", "ScannerName") or _("Сканер")
    caps = ScannerCaps(name, _source(_find(config, "Platen"), intents), front,
                       _source(_find(adf, "ADFBack"), intents) or front if duplex else None, 0, {})
    caps.formats = _texts(_find(config, "FormatsSupported"), "FormatValue")
    return caps


def scan_ticket(s, caps) -> str:
    """Тіло CreateScanJobRequest для параметрів вікна сканування."""
    from .scanner import region
    src = caps.source(s)
    w, h = (int(v * UNIT) for v in region(s, src))
    formats = getattr(caps, "formats", [])
    if s.mode == "BlackAndWhite1":
        fmt = next((f for f in ("tiff-single-g4", "tiff-single-uncompressed", "png") if f in formats), "tiff-single-g4")
    else:
        fmt = "jfif"
    side = (f"<sca:ScanRegion><sca:ScanRegionXOffset>0</sca:ScanRegionXOffset>"
            f"<sca:ScanRegionYOffset>0</sca:ScanRegionYOffset><sca:ScanRegionWidth>{w}</sca:ScanRegionWidth>"
            f"<sca:ScanRegionHeight>{h}</sca:ScanRegionHeight></sca:ScanRegion>"
            f"<sca:ColorProcessing>{s.mode}</sca:ColorProcessing>"
            f"<sca:Resolution><sca:Width>{s.dpi}</sca:Width><sca:Height>{s.dpi}</sca:Height></sca:Resolution>")
    glass = s.source == "glass"
    source = "Platen" if glass else "ADFDuplex" if s.duplex else "ADF"
    back = f"<sca:MediaBack>{side}</sca:MediaBack>" if not glass and s.duplex else ""
    content = f"<sca:ContentType>{CONTENT[s.intent]}</sca:ContentType>" if s.intent in src.intents else ""
    return ("<sca:CreateScanJobRequest><sca:ScanTicket><sca:JobDescription><sca:JobName>pdfmrc</sca:JobName>"
            "<sca:JobOriginatingUserName>pdfmrc</sca:JobOriginatingUserName></sca:JobDescription>"
            f"<sca:DocumentParameters><sca:Format>{fmt}</sca:Format>"
            "<sca:CompressionQualityFactor>85</sca:CompressionQualityFactor>"
            f"<sca:ImagesToTransfer>{1 if glass else 0}</sca:ImagesToTransfer>"
            f"<sca:InputSource>{source}</sca:InputSource>{content}"
            f"<sca:InputSize><sca:InputMediaSize><sca:Width>{w}</sca:Width><sca:Height>{h}</sca:Height>"
            "</sca:InputMediaSize></sca:InputSize>"
            "<sca:Scaling><sca:ScalingWidth>100</sca:ScalingWidth><sca:ScalingHeight>100</sca:ScalingHeight>"
            "</sca:Scaling><sca:Rotation>0</sca:Rotation>"
            f"<sca:MediaSides><sca:MediaFront>{side}</sca:MediaFront>{back}</sca:MediaSides>"
            "</sca:DocumentParameters></sca:ScanTicket></sca:CreateScanJobRequest>")


def parse_status(data: bytes) -> tuple[str, str]:
    """(стан у назвах eSCL, проблема автоподавача у назвах eSCL або порожньо)."""
    root = ET.fromstring(data)
    state = _text(root, "ScannerStatus", "ScannerState", default="Unknown")
    reasons = _texts(_find(root, "ScannerStatus"), "ScannerStateReason")
    adf = next((REASONS[r] for r in reasons if r in REASONS), "")
    return {"Idle": "Idle", "Processing": "Processing", "Stopped": "Stopped"}.get(state, "Unknown"), adf


def image_from(ctype: str, data: bytes) -> bytes | None:
    """Зображення сторінки з відповіді RetrieveImage: частина MTOM, що не є XML."""
    parts = multipart_parts(ctype, data)
    return next((d for t, d in parts[1:] if d and "xml" not in t), None)
