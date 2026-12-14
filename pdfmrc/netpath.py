"""Обхід повнотунельного VPN для апаратів у локальній мережі.

VPN на кшталт OpenConnect часто забирає собі маршрут «увесь інтернет» (0.0.0.0/0). Тоді запит до сканера
з сусідньої офісної підмережі (наприклад 10.11.203.x, коли комп'ютер у 10.11.192.0/22) іде в тунель і
губиться. Windows відправляє пакет через той адаптер, якому належить адреса відправника, тому досить
відкривати з'єднання з офісної адреси комп'ютера: тоді діє маршрут офісного адаптера, а не VPN.
Права адміністратора й зміни в системі для цього не потрібні.
"""

from __future__ import annotations

import ipaddress
import socket

# Скільки старших бітів адреси має збігатися, щоб апарат вважався в тій самій локальній мережі:
# /16 охоплює звичайні офісні мережі з кількома підмережами.
SAME_NETWORK_BITS = 16


def _private(a: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(a)
    except ValueError:
        return False
    return ip.is_private and not ip.is_loopback and not ip.is_link_local


def local_ipv4() -> list[str]:
    """Приватні IPv4-адреси цього комп'ютера на всіх адаптерах, зокрема VPN."""
    found: set[str] = set()
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in found if _private(a))


def default_source(host: str) -> str | None:
    """З якої адреси система сама відправила б пакет до host. Нічого не надсилає."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return None


def common_bits(a: str, b: str) -> int:
    x = int(ipaddress.IPv4Address(a)) ^ int(ipaddress.IPv4Address(b))
    return 32 - x.bit_length()


def choose_source(host: str, default: str | None, local: list[str]) -> str | None:
    """Офісна адреса, з якої слід звертатися до host, або None, якщо система й так обере правильну.

    Обираємо адресу з найдовшим спільним початком з адресою апарата. Якщо система збирається
    відправити пакет з іншої адреси (з тунелю VPN), а наша адреса з тієї самої мережі /16, то
    маршрут системи веде повз локальну мережу, і його треба обійти.
    """
    if not _private(host) or not local:
        return None
    best = max(local, key=lambda a: common_bits(a, host))
    if best == default or common_bits(best, host) < SAME_NETWORK_BITS:
        return None
    if default and common_bits(default, host) >= common_bits(best, host):
        return None
    return best


def resolve(host: str) -> str | None:
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


def bypass_source(host: str, local: list[str] | None = None) -> str | None:
    """Адреса відправника для з'єднань з апаратом host, якщо VPN перехоплює маршрут до нього."""
    ip = resolve(host)
    if not ip:
        return None
    return choose_source(ip, default_source(ip), local_ipv4() if local is None else local)
