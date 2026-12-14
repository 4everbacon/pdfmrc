"""Самооновлення зібраної програми (папка з pdfmrc-gui.exe).

Поки програма працює, її exe й _internal зайняті, тож замінює папку вже нова версія:
1. Стара завантажує архів релізу поруч із папкою програми, звіряє sha256 із GitHub і розпаковує.
2. Запускає розпаковану нову pdfmrc-gui.exe з --apply-update <папка> <pid> і закривається.
3. Нова чекає, поки стара закриється, переносить папку програми в .pdfmrc-update/old, копіює себе
   на її місце, переносить файли користувача (свій presets.toml тощо) і запускає встановлену з --updated.
4. Запущена з --updated прибирає .pdfmrc-update (і завантаження, і стару версію).
Якщо перейменувати не вдалося (працює ще одне вікно чи pdfmrc.exe), стара папка лишається як була.

Отже --apply-update мають розуміти всі майбутні версії, а архів — зберігати назву й папку pdfmrc/.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable

from . import __version__, updates
from .i18n import _

APPLY = "--apply-update"
UPDATED = "--updated"           # з ним запускає встановлену програму та, що її оновила
STAGING = ".pdfmrc-update"
GUI_EXE = "pdfmrc-gui.exe"
TOP = "pdfmrc"
CHUNK = 1 << 20
MAX_UNPACKED = 2 << 30          # байт, більше архів релізу не розпаковується


class UpdateFailed(RuntimeError):
    pass


class Cancelled(Exception):
    pass


def install_dir() -> Path | None:
    """Папка зібраної програми або None, якщо працюємо з вихідного коду."""
    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve().parent


def staging_dir(install: Path) -> Path:
    return install.parent / STAGING


def old_dir(install: Path) -> Path:
    """Куди відкладається стара версія; лежить усередині папки завантаження, щоб прибирати одним махом."""
    return staging_dir(install) / "old"


def _writable(folder: Path) -> bool:
    probe = folder / f".pdfmrc-write-test-{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def why_not(release: updates.Release, install: Path | None = None) -> str | None:
    """Чому оновитися самостійно не вийде, або None, якщо можна."""
    install = install or install_dir()
    if install is None:
        return _("програма запущена з вихідного коду, оновіть її через git або pip")
    if not release.asset_url or not release.digest:
        return _("у випуску {version} немає архіву для Windows").format(version=release.version)
    if not (install / GUI_EXE).is_file():
        return _("не знайдено {name} у папці програми").format(name=GUI_EXE)
    if not (_writable(install) and _writable(install.parent)):
        return _("немає права запису в папку {folder}").format(folder=install.parent)
    need = 4 * max(release.asset_size, 100 << 20)
    if shutil.disk_usage(install.parent).free < need:
        return _("замало місця на диску: потрібно приблизно {mb} МБ").format(mb=need >> 20)
    return None


# --- завантаження й розпакування

def check_source(url: str) -> None:
    if url.startswith(updates.DOWNLOADS):
        return
    if os.environ.get("PDFMRC_UPDATE_API") and url.startswith(("http://127.0.0.1:", "http://localhost:")):
        return              # лише для перевірки на локальному сервері
    raise UpdateFailed(_("архів має завантажуватися з GitHub, а не з {url}").format(url=url))


def download(release: updates.Release, target: Path, progress: Callable[[int, int], None],
             stop: threading.Event) -> Path:
    check_source(release.asset_url)
    target.mkdir(parents=True, exist_ok=True)
    path = target / updates.asset_name(release.version)
    request = urllib.request.Request(release.asset_url, headers={"User-Agent": f"pdfmrc/{__version__}"})
    digest = hashlib.sha256()
    done = 0
    try:
        with urllib.request.urlopen(request, timeout=30) as r, open(path, "wb") as f:
            total = int(r.headers.get("Content-Length") or release.asset_size or 0)
            while chunk := r.read(CHUNK):
                if stop.is_set():
                    raise Cancelled
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                progress(done, total)
    except OSError as e:
        raise UpdateFailed(_("не вдалося завантажити: {e}").format(e=getattr(e, "reason", e))) from e
    if digest.hexdigest() != release.digest:
        path.unlink(missing_ok=True)
        raise UpdateFailed(_("контрольна сума архіву не збігається, файл пошкоджено під час завантаження"))
    return path


def safe_members(archive: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, PurePosixPath]]:
    """Члени архіву з перевіреними шляхами: усе всередині pdfmrc/, без «..» і дисків."""
    members, size = [], 0
    for info in archive.infolist():
        name = PurePosixPath(info.filename.replace("\\", "/"))
        if name.is_absolute() or ":" in info.filename or ".." in name.parts or not name.parts \
                or name.parts[0] != TOP:
            raise UpdateFailed(_("в архіві недопустимий шлях: {name}").format(name=info.filename))
        size += info.file_size
        members.append((info, name))
    if size > MAX_UNPACKED:
        raise UpdateFailed(_("архів завеликий"))
    names = {str(n) for _info, n in members}
    if f"{TOP}/{GUI_EXE}" not in names or not any(n.startswith(f"{TOP}/_internal/") for n in names):
        raise UpdateFailed(_("в архіві немає програми"))
    return members


def extract(zip_path: Path, target: Path, stop: threading.Event | None = None) -> Path:
    """Розпаковує в target і повертає шлях до pdfmrc/ всередині."""
    if target.exists():
        shutil.rmtree(target)
    with zipfile.ZipFile(zip_path) as archive:
        for info, name in safe_members(archive):
            if stop is not None and stop.is_set():
                raise Cancelled
            dest = target.joinpath(*name.parts)
            if info.is_dir() or info.filename.endswith(("/", "\\")):
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
    return target / TOP


def stage(release: updates.Release, progress: Callable[[str, int, int], None], stop: threading.Event,
          install: Path | None = None) -> Path:
    """Завантажує й розпаковує нову версію поруч із програмою. Повертає папку нової версії."""
    install = install or install_dir()
    folder = staging_dir(install)
    zip_path = download(release, folder, lambda d, t: progress("download", d, t), stop)
    progress("extract", 0, 1)
    try:
        new = extract(zip_path, folder / "new", stop)
    except (OSError, zipfile.BadZipFile) as e:
        raise UpdateFailed(_("не вдалося розпакувати: {e}").format(e=e)) from e
    zip_path.unlink(missing_ok=True)
    return new


def launch_apply(new: Path, install: Path | None = None) -> None:
    """Запускає нову версію, щоб вона замінила цю після її закриття."""
    install = install or install_dir()
    subprocess.Popen([str(new / GUI_EXE), APPLY, str(install), str(os.getpid())], cwd=str(new.parent),
                     close_fds=True)


# --- заміна (виконує нова версія)

def wait_for_exit(pid: int, timeout: float) -> bool:
    if sys.platform != "win32":
        return True
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return True             # процесу вже немає
    try:
        return kernel32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
    finally:
        kernel32.CloseHandle(handle)


def _rename(src: Path, dst: Path, attempts: int = 20) -> None:
    for n in range(attempts):
        try:
            src.rename(dst)
            return
        except OSError:
            if n == attempts - 1:
                raise
            time.sleep(0.5)     # антивірус чи індексатор ще тримають файл


def keep_user_files(old: Path, install: Path) -> None:
    """Переносить у нову папку те, чого в архіві немає, і змінений користувачем presets.toml."""
    for entry in old.iterdir():
        if not (install / entry.name).exists():
            shutil.move(str(entry), str(install / entry.name))
    mine, shipped = old / "presets.toml", old / "_internal" / "pdfmrc" / "presets.toml"
    if mine.is_file() and shipped.is_file() and mine.read_bytes() != shipped.read_bytes():
        new_default = install / "presets.toml"
        if new_default.is_file():
            shutil.copy2(new_default, install / "presets.default.toml")
        shutil.copy2(mine, new_default)


def apply(install: Path, pid: int, new: Path | None = None) -> Path:
    """Замінює install вмістом new (за замовчуванням — папкою, звідки запущено цю програму)."""
    new = new or Path(sys.executable).resolve().parent
    if new.resolve() == install.resolve():
        raise UpdateFailed("update source and target are the same folder")
    if not wait_for_exit(pid, 60):
        raise UpdateFailed(_("стара версія не закрилася"))
    old = old_dir(install)
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)
    old.parent.mkdir(parents=True, exist_ok=True)
    try:
        _rename(install, old)
    except OSError as e:
        raise UpdateFailed(_("не вдалося замінити папку програми: її файли ще зайняті. Закрийте всі вікна "
                             "pdfmrc і командний рядок pdfmrc.exe, тоді спробуйте ще раз.")) from e
    try:
        shutil.copytree(new, install)
        keep_user_files(old, install)
    except OSError as e:
        shutil.rmtree(install, ignore_errors=True)
        _rename(old, install)
        raise UpdateFailed(_("не вдалося скопіювати нову версію: {e}").format(e=e)) from e
    return install


def start(install: Path, updated: bool = True) -> None:
    """Запускає встановлену програму; з updated вона прибере після себе завантаження й стару версію."""
    subprocess.Popen([str(install / GUI_EXE)] + ([UPDATED] if updated else []), cwd=str(install), close_fds=True)


def cleanup(install: Path | None = None) -> threading.Thread | None:
    """Прибирає завантаження й стару версію (у фоні: файли можуть ще звільнятися).

    Викликається лише після оновлення: інше вікно програми могло саме завантажувати нову версію.
    """
    install = install or install_dir()
    if install is None:
        return None
    folder = staging_dir(install)
    if not folder.exists():
        return None

    def work():
        for _attempt in range(30):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                return
            time.sleep(1)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread
