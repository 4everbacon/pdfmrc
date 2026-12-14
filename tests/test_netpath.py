from pdfmrc import netpath
from pdfmrc.scanner import Device, Scanner

LOCAL = ["10.11.192.184", "172.16.5.3"]


def test_vpn_route_is_bypassed_for_office_devices():
    # VPN забрав маршрут: система відправила б пакет із тунельної адреси.
    assert netpath.choose_source("10.11.203.201", "172.16.5.3", LOCAL) == "10.11.192.184"


def test_normal_route_is_left_alone():
    assert netpath.choose_source("10.11.203.201", "10.11.192.184", LOCAL) is None     # без VPN
    assert netpath.choose_source("172.16.5.20", "172.16.5.3", LOCAL) is None          # пристрій за VPN
    assert netpath.choose_source("8.8.8.8", "172.16.5.3", LOCAL) is None              # не локальна мережа
    assert netpath.choose_source("192.168.1.10", "172.16.5.3", LOCAL) is None         # чужа мережа
    assert netpath.choose_source("10.11.203.201", None, []) is None


def test_common_bits():
    assert netpath.common_bits("10.11.192.184", "10.11.203.201") == 20
    assert netpath.common_bits("10.0.0.1", "10.0.0.1") == 32


def test_scanner_falls_back_to_system_route(monkeypatch):
    monkeypatch.setattr(netpath, "bypass_source", lambda host: "127.0.0.1")
    scanner = Scanner(Device(host="127.0.0.1"))
    assert scanner._sources() == ["127.0.0.1", None] and scanner.source == "127.0.0.1"
    monkeypatch.setattr(netpath, "bypass_source", lambda host: None)
    assert Scanner(Device(host="127.0.0.1"))._sources() == [None]
