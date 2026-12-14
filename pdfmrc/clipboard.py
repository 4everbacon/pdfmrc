"""Копіювання файлів у буфер обміну Windows так, як це робить Провідник.

Після цього Ctrl+V у листі Outlook додає файл вкладенням, у папці Провідника вставляє копію.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import time
from pathlib import Path

CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
DROPEFFECT_COPY = 1


def drop_files(paths: list[Path]) -> bytes:
    """Структура DROPFILES і список повних шляхів у UTF-16, кожен із нулем у кінці, ще один нуль наприкінці."""
    names = "".join(str(Path(p).resolve()) + "\0" for p in paths) + "\0"
    # pFiles = 20 (розмір заголовка), pt = (0, 0), fNC = 0, fWide = 1
    return struct.pack("<IiiII", 20, 0, 0, 0, 1) + names.encode("utf-16-le")


def _api():
    from ctypes import wintypes as w
    user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [w.UINT, ctypes.c_size_t], w.HGLOBAL
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [w.HGLOBAL], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [w.HGLOBAL]
    kernel32.GlobalFree.argtypes = [w.HGLOBAL]
    user32.OpenClipboard.argtypes, user32.OpenClipboard.restype = [w.HWND], w.BOOL
    user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [w.UINT, w.HANDLE], w.HANDLE
    user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [w.UINT], w.HANDLE
    user32.RegisterClipboardFormatW.argtypes, user32.RegisterClipboardFormatW.restype = [w.LPCWSTR], w.UINT
    return user32, kernel32


def _global(kernel32, data: bytes):
    handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not handle:
        raise OSError(ctypes.get_last_error(), "GlobalAlloc")
    ctypes.memmove(kernel32.GlobalLock(handle), data, len(data))
    kernel32.GlobalUnlock(handle)
    return handle


def _open(user32, owner: int | None = None) -> None:
    # Буфер може бути на мить зайнятий іншою програмою (менеджер буфера, віддалений стіл).
    for _attempt in range(20):
        if user32.OpenClipboard(owner):
            return
        time.sleep(0.05)
    raise OSError(ctypes.get_last_error(), "OpenClipboard")


def copy_files(paths: list[Path], owner: int | None = None) -> None:
    """owner: вікно-власник буфера (HWND); без нього EmptyClipboard лишає буфер без власника."""
    if sys.platform != "win32":
        raise OSError("clipboard copy of files works only on Windows")
    user32, kernel32 = _api()
    _open(user32, owner)
    try:
        user32.EmptyClipboard()
        for fmt, data in ((CF_HDROP, drop_files(paths)),
                          (user32.RegisterClipboardFormatW("Preferred DropEffect"),
                           struct.pack("<I", DROPEFFECT_COPY))):
            handle = _global(kernel32, data)
            if not user32.SetClipboardData(fmt, handle):
                kernel32.GlobalFree(handle)
                raise OSError(ctypes.get_last_error(), "SetClipboardData")
            # Після успішного SetClipboardData пам'ять належить системі, звільняти її не можна.
    finally:
        user32.CloseClipboard()


def copied_files() -> list[Path]:
    """Які файли зараз у буфері (для перевірки)."""
    user32, kernel32 = _api()
    shell32 = ctypes.WinDLL("shell32")
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    _open(user32)
    try:
        handle = user32.GetClipboardData(CF_HDROP)
        if not handle:
            return []
        count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
        found = []
        for n in range(count):
            buf = ctypes.create_unicode_buffer(32768)
            shell32.DragQueryFileW(handle, n, buf, len(buf))
            found.append(Path(buf.value))
        return found
    finally:
        user32.CloseClipboard()
