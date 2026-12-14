import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pymupdf
import pytest

from pdfmrc import wsd
from pdfmrc.discovery import Found
from pdfmrc.scanner import Device, ScanError, Scanner, ScanSettings, WsdScanner
from test_scanner import jpeg

ELEMENTS = (Path(__file__).parent / "data" / "wsd_b7035_elements.xml").read_bytes()
NS = ('xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
      'xmlns:sca="http://schemas.microsoft.com/windows/2006/08/wdp/scan"')


def soap(body: str) -> bytes:
    return f'<?xml version="1.0"?><soap:Envelope {NS}><soap:Body>{body}</soap:Body></soap:Envelope>'.encode()


def fault_xml(code: str) -> bytes:
    return soap(f"<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value><soap:Subcode>"
                f"<soap:Value>sca:{code}</soap:Value></soap:Subcode></soap:Code>"
                f"<soap:Reason><soap:Text>{code}</soap:Text></soap:Reason></soap:Fault>")


METADATA = soap(
    '<wsx:Metadata xmlns:wsx="http://schemas.xmlsoap.org/ws/2004/09/mex" '
    'xmlns:wsdp="http://schemas.xmlsoap.org/ws/2006/02/devprof" '
    'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing">'
    "<wsx:MetadataSection><wsdp:ThisModel><wsdp:Manufacturer>Xerox</wsdp:Manufacturer>"
    "<wsdp:ModelName>VersaLink B7035</wsdp:ModelName></wsdp:ThisModel></wsx:MetadataSection>"
    "<wsx:MetadataSection><wsdp:Relationship><wsdp:Hosted><wsa:EndpointReference>"
    "<wsa:Address>{scan}</wsa:Address></wsa:EndpointReference>"
    "<wsdp:Types>sca:ScannerServiceType</wsdp:Types></wsdp:Hosted></wsdp:Relationship></wsx:MetadataSection>"
    "</wsx:Metadata>")


class FakeWsd(ThreadingHTTPServer):
    """Апарат WSD: віддає аркуші по одному у відповідях MTOM, наприкінці ClientErrorNoImagesAvailable."""

    def __init__(self, sheets=3, busy_once=True):
        super().__init__(("127.0.0.1", 0), WsdHandler)
        self.left, self.busy_once = sheets, busy_once
        self.ticket, self.actions, self.cancelled = "", [], False
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/ws/"


class WsdHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body: bytes, ctype="application/soap+xml; charset=utf-8", code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        s = self.server
        request = self.rfile.read(int(self.headers["Content-Length"])).decode()
        action = re.search(r"<wsa:Action>([^<]+)<", request).group(1).rsplit("/", 1)[-1]
        s.actions.append(action)
        if action == "Get":
            self.reply(METADATA.replace(b"{scan}", s.url.encode()))
        elif action == "GetScannerElements":
            if "ScannerStatus" in request:
                self.reply(soap("<sca:GetScannerElementsResponse><sca:ScannerElements><sca:ElementData>"
                                "<sca:ScannerStatus><sca:ScannerState>Idle</sca:ScannerState>"
                                "<sca:ScannerStateReasons><sca:ScannerStateReason>None</sca:ScannerStateReason>"
                                "</sca:ScannerStateReasons></sca:ScannerStatus></sca:ElementData>"
                                "</sca:ScannerElements></sca:GetScannerElementsResponse>"))
            else:
                self.reply(ELEMENTS)
        elif action == "CreateScanJob":
            s.ticket = request
            self.reply(soap("<sca:CreateScanJobResponse><sca:JobId>12</sca:JobId>"
                            "<sca:JobToken>tok</sca:JobToken></sca:CreateScanJobResponse>"))
        elif action == "RetrieveImage":
            assert "<sca:JobId>12</sca:JobId>" in request and "<sca:JobToken>tok</sca:JobToken>" in request
            if s.busy_once:
                s.busy_once = False
                self.reply(fault_xml("ServerErrorTemporaryError"), code=500)
            elif s.left:
                s.left -= 1
                self.mtom(jpeg())
            else:
                self.reply(fault_xml("ClientErrorNoImagesAvailable"), code=500)
        elif action == "CancelJob":
            s.cancelled = True
            self.reply(soap("<sca:CancelJobResponse/>"))
        else:
            self.reply(fault_xml("ClientErrorInvalidArgs"), code=500)

    def mtom(self, image: bytes):
        b = "uuid:boundary-1"
        body = (f"--{b}\r\nContent-Type: application/xop+xml; type=\"application/soap+xml\"\r\n"
                f"Content-ID: <root>\r\n\r\n").encode() + soap(
            "<sca:RetrieveImageResponse><sca:ScanData><xop:Include xmlns:xop=\"http://www.w3.org/2004/08/xop/include\""
            " href=\"cid:image\"/></sca:ScanData></sca:RetrieveImageResponse>") + (
            f"\r\n--{b}\r\nContent-Type: application/binary\r\nContent-Transfer-Encoding: binary\r\n"
            f"Content-ID: <image>\r\n\r\n").encode() + image + f"\r\n--{b}--\r\n".encode()
        self.reply(body, f'multipart/related; type="application/xop+xml"; boundary="{b}"; '
                         'start="<root>"; start-info="application/soap+xml"')


@pytest.fixture
def device():
    server = FakeWsd()
    yield server
    server.shutdown()


def wsd_device(server):
    return Device(host="127.0.0.1", protocol="wsd", port=server.server_port, timeout=5)


def test_capabilities_of_real_device():
    caps = wsd.parse_elements(ELEMENTS, "Xerox VersaLink B7035")
    assert caps.model == "Xerox VersaLink B7035"
    for src in (caps.glass, caps.feeder, caps.duplex):
        assert src.resolutions == [200, 300, 400, 600]
        assert src.modes == ["BlackAndWhite1", "Grayscale8", "RGB24"]
        assert src.intents == ["Document", "TextAndGraphic", "Photo"]
        assert (src.max_width, src.max_height) == (3507, 5102)    # 11693 x 17008 тисячних дюйма
    assert "jfif" in caps.formats and "tiff-single-g4" in caps.formats
    assert caps.ranges == {}
    assert wsd.parse_elements(ELEMENTS, "").model == "Office B7035"


def test_scan_ticket():
    caps = wsd.parse_elements(ELEMENTS, "B7035")
    ticket = wsd.scan_ticket(ScanSettings(source="feeder", duplex=True, paper="A4", landscape=True, dpi=300), caps)
    assert "<sca:InputSource>ADFDuplex</sca:InputSource>" in ticket and "<sca:MediaBack>" in ticket
    assert "<sca:Format>jfif</sca:Format>" in ticket and "<sca:ImagesToTransfer>0</sca:ImagesToTransfer>" in ticket
    # A4 боком: 297 x 210 мм у тисячних дюйма
    assert "<sca:ScanRegionWidth>11690</sca:ScanRegionWidth>" in ticket
    assert "<sca:ScanRegionHeight>8266</sca:ScanRegionHeight>" in ticket
    glass = wsd.scan_ticket(ScanSettings(source="glass", mode="BlackAndWhite1", intent="Photo"), caps)
    assert "<sca:InputSource>Platen</sca:InputSource>" in glass and "MediaBack" not in glass
    assert "<sca:Format>tiff-single-g4</sca:Format>" in glass and "<sca:ContentType>Photo</sca:ContentType>" in glass
    assert "<sca:ImagesToTransfer>1</sca:ImagesToTransfer>" in glass


def test_probe_match_and_fault():
    match = (b'<?xml version="1.0"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope" '
             b'xmlns:wsa="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
             b'xmlns:wsd="http://schemas.xmlsoap.org/ws/2005/04/discovery"><soap:Body><wsd:ProbeMatches>'
             b'<wsd:ProbeMatch><wsa:EndpointReference><wsa:Address>urn:uuid:1</wsa:Address></wsa:EndpointReference>'
             b'<wsd:Types>wsdp:Device wprt:PrintDeviceType sca:ScanDeviceType</wsd:Types>'
             b'<wsd:XAddrs>http://192.168.77.5/ws/ http://[fe80::1]/ws/</wsd:XAddrs></wsd:ProbeMatch>'
             b'</wsd:ProbeMatches></soap:Body></soap:Envelope>')
    assert wsd.parse_probe_match(match) == ("urn:uuid:1", ["http://192.168.77.5/ws/", "http://[fe80::1]/ws/"])
    assert wsd.parse_probe_match(match.replace(b"sca:ScanDeviceType", b"")) is None
    assert wsd.parse_probe_match(b"not xml") is None
    problem = wsd.fault(fault_xml("ClientErrorNoImagesAvailable"))
    assert problem.code == "ClientErrorNoImagesAvailable"
    assert wsd.fault(soap("<ok/>")) is None


def test_wsd_device_scans_every_sheet(device, tmp_path):
    scanner = Scanner(wsd_device(device))
    assert isinstance(scanner, WsdScanner)
    caps = scanner.capabilities()
    assert caps.model == "Xerox VersaLink B7035"
    pages = []
    result = scanner.scan(ScanSettings(source="feeder", rotate=0), caps, tmp_path / "s.pdf", pages.append)
    assert (result.pages, result.warning, pages) == (3, None, [1, 2, 3])
    assert len(pymupdf.open(result.path)) == 3
    assert "<sca:InputSource>ADF</sca:InputSource>" in device.ticket
    assert not device.cancelled


def test_stop_cancels_wsd_job(device, tmp_path):
    scanner = Scanner(wsd_device(device))
    caps = scanner.capabilities()
    stop = threading.Event()
    result = scanner.scan(ScanSettings(source="feeder", rotate=0), caps, tmp_path / "s.pdf",
                          lambda n: stop.set(), stop)
    assert result.pages == 1 and "зупинено" in result.warning
    assert device.cancelled


def test_found_wsd_device():
    d = Found("192.168.77.5", "wsd", 80, "ws", "Xerox VersaLink B7035").device()
    assert (d.protocol, d.host, d.port, d.name) == ("wsd", "192.168.77.5", 0, "Xerox VersaLink B7035")


def test_unknown_host_says_so():
    with pytest.raises(ScanError, match="WSD"):
        Scanner(Device(host="127.0.0.1", protocol="wsd", port=9, timeout=3)).capabilities()
