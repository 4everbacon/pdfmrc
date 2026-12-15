"""Перетягування файлів із Провідника у вікно Tk (повідомлення Windows WM_DROPFILES).

Обробник вікна лише дістає шляхи й кладе їх у чергу: викликати Tk зсередини нього не можна, бо він спрацьовує,
поки Tk сам розбирає повідомлення. Чергу вікно читає у своєму звичайному циклі.
"""
from __future__ import annotations

import ctypes
import sys
from pathlib import Path

WM_DROPFILES = 0x0233
WM_NCDESTROY = 0x0082
SUBCLASS_ID = 1

_kept: dict[int, object] = {}      # обробники мають жити, доки живе вікно


def query_files(shell32, hdrop) -> list[Path]:
    """Шляхи з HDROP: так їх передають і перетягування, і буфер обміну."""
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
    shell32.DragQueryFileW.restype = ctypes.c_uint
    found = []
    for n in range(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)):
        size = shell32.DragQueryFileW(hdrop, n, None, 0) + 1
        buf = ctypes.create_unicode_buffer(size)
        shell32.DragQueryFileW(hdrop, n, buf, size)
        found.append(Path(buf.value))
    return found


def accept(hwnd: int | None, dropped) -> bool:
    """Приймати файли у вікно hwnd; dropped(list[Path]) не має звертатися до Tk. False, якщо не вийшло."""
    if sys.platform != "win32" or not hwnd:
        return False
    from ctypes import wintypes as w
    shell32, comctl32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("comctl32")
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
                                   ctypes.c_size_t, ctypes.c_size_t)
    shell32.DragAcceptFiles.argtypes = [w.HWND, w.BOOL]
    shell32.DragFinish.argtypes = [ctypes.c_void_p]
    comctl32.DefSubclassProc.argtypes = [w.HWND, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    comctl32.DefSubclassProc.restype = ctypes.c_ssize_t
    comctl32.SetWindowSubclass.argtypes = [w.HWND, proc_type, ctypes.c_size_t, ctypes.c_size_t]
    comctl32.RemoveWindowSubclass.argtypes = [w.HWND, proc_type, ctypes.c_size_t]

    def handle(window, message, wparam, lparam, _id, _data):
        if message == WM_DROPFILES:
            try:
                dropped(query_files(shell32, wparam))
            finally:
                shell32.DragFinish(wparam)
            return 0
        if message == WM_NCDESTROY:
            comctl32.RemoveWindowSubclass(window, proc, SUBCLASS_ID)
        return comctl32.DefSubclassProc(window, message, wparam, lparam)

    proc = proc_type(handle)
    if not comctl32.SetWindowSubclass(hwnd, proc, SUBCLASS_ID, 0):
        return False
    _kept[hwnd] = proc
    shell32.DragAcceptFiles(hwnd, True)
    return True
