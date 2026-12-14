"""Пошук сканерів у локальній мережі: оголошення mDNS (Bonjour), WS-Discovery і перебір діапазону адрес.

mDNS і групова розсилка WS-Discovery не виходять за межі своєї підмережі, а в офісах сканери часто стоять
в іншій. Тому поруч є перебір: вузли з відкритим портом 443 чи 80 опитуються, чи відповідають вони як
сканер eSCL, а якщо ні, то як сканер WSD.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable

from . import netpath, wsd
from .i18n import _
from .scanner import Device, ScanError, Scanner

MAX_HOSTS = 4096
SERVICES = ("_uscans._tcp.local", "_uscan._tcp.local")
PORTS = (443, 80)


@dataclass
class Found:
    host: str
    scheme: str
    port: int
    path: str
    model: str

    def device(self) -> Device:
        if self.scheme == "wsd":
            return Device(name=self.model or self.host, host=self.host, protocol="wsd")
        default = 443 if self.scheme == "https" else 80
        return Device(name=self.model or self.host, host=self.host, protocol=self.scheme,
                      port=0 if self.port == default else self.port, path=self.path)


# --- діапазони адрес

def local_addresses() -> list[ipaddress.IPv4Address]:
    found = set()
    try:
        # Без надсилання даних: лише дізнаємося, з якої адреси пішов би пакет.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.254.254.254", 1))
            found.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    out = []
    for a in found:
        ip = ipaddress.IPv4Address(a)
        if ip.is_private and not ip.is_loopback and not ip.is_link_local:
            out.append(ip)
    return sorted(out)


def suggested_ranges(known_hosts: Iterable[str] = ()) -> list[str]:
    """Підмережі /24 цього комп'ютера й уже відомих сканерів: інші апарати часто стоять поруч."""
    nets = []
    for a in [*map(str, local_addresses()), *known_hosts]:
        try:
            net = ipaddress.ip_network(f"{a}/24", strict=False)
        except ValueError:
            continue
        if not net.is_private or net.is_loopback or net.is_link_local:
            continue
        if str(net) not in nets:
            nets.append(str(net))
    return nets


def parse_ranges(text: str) -> list[ipaddress.IPv4Address]:
    """«10.0.0.0/24, 10.0.1.5-40, 10.0.2.7» у список адрес."""
    hosts: list[ipaddress.IPv4Address] = []
    for part in re.split(r"[,;\s]+", text.strip()):
        if not part:
            continue
        try:
            if "/" in part:
                net = ipaddress.ip_network(part, strict=False)
                if net.num_addresses > MAX_HOSTS * 2:
                    raise ValueError
                hosts += list(net.hosts()) or [net.network_address]
            elif "-" in part:
                first, last = part.split("-", 1)
                start = ipaddress.IPv4Address(first)
                end = ipaddress.IPv4Address(last) if "." in last else \
                    ipaddress.IPv4Address(f"{first.rsplit('.', 1)[0]}.{last}")
                if end < start or int(end) - int(start) > MAX_HOSTS:
                    raise ValueError
                hosts += [ipaddress.IPv4Address(i) for i in range(int(start), int(end) + 1)]
            else:
                hosts.append(ipaddress.IPv4Address(part))
        except ValueError as e:
            raise ScanError(_("незрозумілий діапазон адрес: {part}").format(part=part)) from e
    unique = list(dict.fromkeys(hosts))
    if len(unique) > MAX_HOSTS:
        raise ScanError(_("забагато адрес для перебору (більше {n}). Звузьте діапазон").format(n=MAX_HOSTS))
    return unique


# --- mDNS

def _qname(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0"


def _read_name(data: bytes, pos: int) -> tuple[str, int]:
    labels, end, jumps = [], None, 0
    while True:
        n = data[pos]
        if n & 0xC0 == 0xC0:
            if end is None:
                end = pos + 2
            pos = ((n & 0x3F) << 8) | data[pos + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("loop")
            continue
        pos += 1
        if n == 0:
            break
        labels.append(data[pos:pos + n].decode("utf-8", "replace"))
        pos += n
    return ".".join(labels), end if end is not None else pos


def parse_mdns(data: bytes) -> list[tuple[str, int, str, bytes]]:
    """Усі записи відповіді: (ім'я, тип, ім'я з даних або "", сирі дані)."""
    _, _, qd, an, ns, ar = struct.unpack(">HHHHHH", data[:12])
    pos = 12
    for _ in range(qd):
        _, pos = _read_name(data, pos)
        pos += 4
    records = []
    for _ in range(an + ns + ar):
        name, pos = _read_name(data, pos)
        kind, _, _, size = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        raw = data[pos:pos + size]
        target = ""
        if kind == 12:                        # PTR
            target = _read_name(data, pos)[0]
        elif kind == 33:                      # SRV: пріоритет, вага, порт, вузол
            target = _read_name(data, pos + 6)[0]
        records.append((name.lower(), kind, target, raw))
        pos += size
    return records


def browse_mdns(timeout: float = 3.0, stop: threading.Event | None = None) -> list[Found]:
    query = struct.pack(">HHHHHH", 0, 0, len(SERVICES), 0, 0, 0) + b"".join(
        _qname(s) + struct.pack(">HH", 12, 0x8001) for s in SERVICES)   # PTR, відповідь напряму
    sockets = []
    for ip in local_addresses() or [ipaddress.IPv4Address("0.0.0.0")]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            if int(ip):
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, ip.packed)
            s.bind((str(ip), 0))
            s.setblocking(False)
            sockets.append(s)
        except OSError:
            pass
    records = []
    try:
        end, next_send = time.monotonic() + timeout, 0.0
        while time.monotonic() < end and not (stop and stop.is_set()):
            now = time.monotonic()
            if now >= next_send:
                for s in sockets:
                    try:
                        s.sendto(query, ("224.0.0.251", 5353))
                    except OSError:
                        pass
                next_send = now + 1.0
            for s in sockets:
                try:
                    while True:
                        data, sender = s.recvfrom(9000)
                        try:
                            records += [(sender[0], *r) for r in parse_mdns(data)]
                        except (ValueError, IndexError, struct.error):
                            pass
                except (BlockingIOError, OSError):
                    pass
            time.sleep(0.05)
    finally:
        for s in sockets:
            s.close()
    return _services(records)


def _services(records) -> list[Found]:
    """Збирає з записів mDNS екземпляри служб eSCL."""
    instances = {(t.lower(), name) for _, name, kind, t, _ in records if kind == 12 and name in SERVICES}
    srv = {name: (struct.unpack(">H", raw[4:6])[0], target.lower()) for _, name, kind, target, raw in records
           if kind == 33}
    txt = {}
    for _, name, kind, _, raw in records:
        if kind == 16:
            items, i = {}, 0
            while i < len(raw):
                n = raw[i]
                key, _, value = raw[i + 1:i + 1 + n].decode("utf-8", "replace").partition("=")
                items[key.lower()] = value
                i += 1 + n
            txt[name] = items
    addresses = {name: socket.inet_ntoa(raw) for _, name, kind, _, raw in records if kind == 1 and len(raw) == 4}
    senders = {name: sender for sender, name, *_ in records}
    found = {}
    for instance, service in sorted(instances):
        port, target = srv.get(instance, (0, ""))
        host = addresses.get(target) or senders.get(instance)
        if not host:
            continue
        info = txt.get(instance, {})
        scheme = "https" if service.startswith("_uscans") else "http"
        model = info.get("ty") or instance.split("._")[0]
        item = Found(host, scheme, port or (443 if scheme == "https" else 80), info.get("rs", "eSCL"), model)
        # Той самий апарат часто оголошує і HTTP, і HTTPS: лишаємо HTTPS.
        if host not in found or scheme == "https":
            found[host] = item
    return list(found.values())


# --- перебір адрес

def _open_port(host: str, stop: threading.Event | None, source: str | None = None) -> int | None:
    for port in PORTS:
        if stop and stop.is_set():
            return None
        try:
            with socket.create_connection((host, port), 0.6, source_address=(source, 0) if source else None):
                return port
        except OSError:
            pass
    return None


def probe(host: str, port: int | None = None) -> Found | None:
    """Чи є за цією адресою сканер eSCL, а якщо ні, то WSD."""
    schemes = ["https", "http"] if port is None else ["https" if port == 443 else "http", "https", "http"]
    for scheme in dict.fromkeys(schemes):
        device = Device(host=host, protocol=scheme, port=0 if port in (None, 443, 80) else port, timeout=5)
        try:
            caps = Scanner(device).capabilities()
        except ScanError:
            continue
        return Found(host, scheme, device.port or (443 if scheme == "https" else 80), "eSCL", caps.model)
    return probe_wsd(host)


def probe_wsd(host: str) -> Found | None:
    try:
        caps = Scanner(Device(host=host, protocol="wsd", timeout=5)).capabilities()
    except ScanError:
        return None
    return Found(host, "wsd", 80, "ws", caps.model)


def sweep(hosts: list, progress: Callable[[int, int], None] | None = None,
          stop: threading.Event | None = None) -> list[Found]:
    hosts = [str(h) for h in hosts]
    done, lock, open_ = 0, threading.Lock(), []
    local = netpath.local_ipv4()

    def knock(h):
        nonlocal done
        # Обхід VPN, як і в Scanner: див. netpath.
        port = _open_port(h, stop, netpath.choose_source(h, netpath.default_source(h), local))
        with lock:
            done += 1
            if port:
                open_.append((h, port))
            if progress:
                progress(done, len(hosts))

    with ThreadPoolExecutor(128) as ex:
        list(ex.map(knock, hosts))
    if stop and stop.is_set():
        return []
    with ThreadPoolExecutor(32) as ex:
        found = [f for f in ex.map(lambda hp: probe(*hp), open_) if f]
    return sorted(found, key=lambda f: ipaddress.IPv4Address(f.host))


def discover(ranges: str, progress: Callable[[int, int], None] | None = None,
             stop: threading.Event | None = None) -> list[Found]:
    """mDNS і перебір разом. Апарат, знайдений обома способами, показується раз."""
    hosts = parse_ranges(ranges) if ranges.strip() else []
    result: dict[str, Found] = {}
    box: list[Found] = []
    answered: dict = {}
    threads = [threading.Thread(target=lambda: box.extend(browse_mdns(3.0, stop)), daemon=True),
               threading.Thread(target=lambda: answered.update(wsd.browse(3.0, stop)), daemon=True)]
    for t in threads:
        t.start()
    for f in sweep(hosts, progress, stop) if hosts else []:
        result[f.host] = f
    for t in threads:
        t.join()
    for f in box:
        result.setdefault(f.host, f)
    # Апарати, що відгукнулися на групову розсилку WSD і не знайдені інакше, питаємо окремо.
    with ThreadPoolExecutor(16) as ex:
        for f in ex.map(probe_wsd, [h for h in answered if h not in result]):
            if f:
                result[f.host] = f
    return sorted(result.values(), key=lambda f: ipaddress.IPv4Address(f.host))
