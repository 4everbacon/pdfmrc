"""Перевірка нових версій на GitHub Releases.

Сама перевірка нічого не завантажує. Завантажує й встановлює нову версію лише selfupdate,
коли користувач натисне «Оновити».
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import __version__, i18n
from .i18n import _

REPO = "4everbacon/pdfmrc"
PAGE = f"https://github.com/{REPO}"
ISSUES = f"{PAGE}/issues"
RELEASES = f"{PAGE}/releases"
# Змінна оточення лише для перевірки самооновлення на локальному сервері.
API = os.environ.get("PDFMRC_UPDATE_API") or f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"{PAGE}/releases/download/"
EVERY = 24 * 3600           # с між автоматичними перевірками


class UpdateError(RuntimeError):
    pass


@dataclass
class Release:
    version: str
    url: str
    notes: str
    asset_url: str = ""         # архів для Windows; порожньо, якщо його в релізі немає
    asset_size: int = 0
    digest: str = ""            # sha256 архіву за даними GitHub


def full_edition() -> bool:
    """Повна збірка — та, що містить RapidOCR. Оновлюється вона теж повною."""
    return importlib.util.find_spec("rapidocr") is not None


def asset_name(version: str, full: bool | None = None) -> str:
    """Назва архіву релізу. Від неї залежить самооновлення попередніх версій, тож не змінювати."""
    if full is None:
        full = full_edition()
    return f"pdfmrc-{version}-windows-x64{'-full' if full else ''}.zip"


def version_key(text: str) -> tuple[int, ...]:
    """0.10.1 > 0.9.3; «v» на початку й суфікси на кшталт -beta відкидаються."""
    return tuple(int(n) for n in re.findall(r"\d+", text.lstrip("vV").split("-")[0])[:4])


def is_newer(candidate: str, current: str = __version__) -> bool:
    return version_key(candidate) > version_key(current)


def parse_release(data: bytes, full: bool | None = None) -> Release:
    try:
        info = json.loads(data)
        release = Release(info["tag_name"].lstrip("vV"), info.get("html_url") or RELEASES, info.get("body") or "")
        for asset in info.get("assets") or []:
            if asset.get("name") == asset_name(release.version, full):
                digest = asset.get("digest") or ""
                release.asset_url = asset.get("browser_download_url") or ""
                release.asset_size = int(asset.get("size") or 0)
                release.digest = digest[7:].lower() if digest.startswith("sha256:") else ""
        return release
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise UpdateError(_("незрозуміла відповідь GitHub")) from e


def latest(timeout: float = 8) -> Release:
    request = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": f"pdfmrc/{__version__}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as r:
            return parse_release(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise UpdateError(_("на GitHub ще немає жодного випуску")) from e
        raise UpdateError(_("GitHub відповів кодом {code}").format(code=e.code)) from e
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(_("немає зв'язку з GitHub: {e}").format(e=getattr(e, "reason", e))) from e


def auto_enabled() -> bool:
    return bool(i18n.app_settings().get("check_updates", True))


def due(now: float | None = None) -> bool:
    """Чи пора перевіряти автоматично: увімкнено й минула доба з минулої вдалої перевірки."""
    last = i18n.app_settings().get("last_update_check", 0)
    return auto_enabled() and (now or time.time()) - (last if isinstance(last, (int, float)) else 0) >= EVERY


def check(record: bool = True) -> Release | None:
    """Новіший випуск або None. Час вдалої перевірки запам'ятовується."""
    release = latest()
    if record:
        try:
            i18n.save_app_setting("last_update_check", int(time.time()))
        except OSError:
            pass
    return release if is_newer(release.version) else None
