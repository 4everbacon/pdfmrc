"""Вікно «Готово» після сканування чи стискання: скопіювати файл для листа або зберегти куди треба."""

from __future__ import annotations

import os
import shutil
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from . import clipboard, i18n, plugins
from .i18n import _
from .cli import format_size

SETTING = "offer_result"


def enabled() -> bool:
    return bool(i18n.app_settings().get(SETTING, True))


def center(win, parent) -> None:
    """Ставить вікно над серединою батьківського."""
    win.update_idletasks()
    x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")
    win.lift()


def owner_of(widget) -> int | None:
    """HWND верхнього вікна Tk: власник буфера обміну."""
    try:
        import ctypes
        return ctypes.windll.user32.GetParent(widget.winfo_id()) or widget.winfo_id()
    except (AttributeError, OSError):
        return None


class ResultDialog:
    def __init__(self, parent, paths: list[Path], title: str, scan: Callable[[bool], None] | None = None,
                 how: str = ""):
        """scan(чи одразу) починає наступний скан; how — параметри, з якими він піде одразу. Без scan кнопок немає."""
        self.scan = scan
        self.paths = [Path(p) for p in paths]
        win = self.win = tk.Toplevel(parent)
        win.title(title)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)
        box = ttk.Frame(win, padding=14)
        box.pack(fill="both", expand=True)

        many = len(self.paths) > 1
        head = _("Готово, файлів: {n}").format(n=len(self.paths)) if many else self.paths[0].name
        ttk.Label(box, text=head, font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        size = sum(p.stat().st_size for p in self.paths if p.exists())
        where = _("Розмір: {size}. Папка: {folder}").format(size=format_size(size), folder=self.paths[0].parent)
        ttk.Label(box, text=where, foreground="#555", wraplength=460, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(2, 12))

        copy = ttk.Button(box, text=_("Копіювати файл для листа"), command=self.copy, default="active")
        copy.grid(row=2, column=0, sticky="ew", padx=(0, 6), pady=2)
        ttk.Label(box, text=_("Потім Ctrl+V у листі Outlook додасть його вкладенням."), foreground="#555").grid(
            row=2, column=1, sticky="w")
        ttk.Button(box, text=_("Зберегти в папку…") if many else _("Зберегти як…"), command=self.save_as).grid(
            row=3, column=0, sticky="ew", padx=(0, 6), pady=2)
        ttk.Label(box, text=_("Покласти копію в іншу папку чи під іншою назвою."), foreground="#555").grid(
            row=3, column=1, sticky="w")
        if not many:
            ttk.Button(box, text=_("Відкрити"), command=self.open).grid(row=4, column=0, sticky="ew",
                                                                        padx=(0, 6), pady=2)
        ttk.Button(box, text=_("Показати в папці"), command=self.reveal).grid(row=5, column=0, sticky="ew",
                                                                              padx=(0, 6), pady=2)
        row = 6
        for label, hint, action in plugins.result_actions(self.paths):
            ttk.Button(box, text=label, command=lambda a=action: self.run_plugin(a)).grid(
                row=row, column=0, sticky="ew", padx=(0, 6), pady=2)
            ttk.Label(box, text=hint, foreground="#555", wraplength=300, justify="left").grid(
                row=row, column=1, sticky="w")
            row += 1

        if scan:
            ttk.Separator(box).grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
            for text, hint, quick in ((_("Ще один скан"), _("Одразу зі сканера: {how}").format(how=how), True),
                                      (_("Скан з іншими параметрами…"), _("Спершу вибрати параметри й назву."),
                                       False)):
                row += 1
                ttk.Button(box, text=text, command=lambda q=quick: self.scan_again(q)).grid(
                    row=row, column=0, sticky="ew", padx=(0, 6), pady=2)
                ttk.Label(box, text=hint, foreground="#555", wraplength=300, justify="left").grid(
                    row=row, column=1, sticky="w")
            row += 1

        self.status = ttk.Label(box, text="", foreground="#1a7f37", wraplength=460)
        self.status.grid(row=row, column=0, columnspan=2, sticky="w", pady=(10, 0))
        if plugins.errors:
            failed = ", ".join(dict.fromkeys(e.split(": ", 1)[0] for e in plugins.errors))
            self.say(_("Розширення не працює: {names}").format(names=failed), error=True)
        foot = ttk.Frame(box)
        foot.grid(row=row + 1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        foot.columnconfigure(0, weight=1)
        self.offer = tk.BooleanVar(value=True)
        ttk.Checkbutton(foot, text=_("Показувати це вікно після сканування й стискання"), variable=self.offer,
                        command=self.offer_changed).grid(row=0, column=0, sticky="w")
        ttk.Button(foot, text=_("Закрити"), command=self.close).grid(row=0, column=1)

        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Return>", lambda e: self.copy())
        win.transient(parent)
        center(win, parent)
        copy.focus_set()

    def scan_again(self, quick: bool) -> None:
        self.close()
        self.scan(quick)

    def run_plugin(self, action) -> None:
        try:
            message = action(list(self.paths), self.win)
        except Exception as e:      # чуже розширення не має валити вікно
            self.say(_("Помилка розширення: {e}").format(e=e), error=True)
            return
        if message and self.win.winfo_exists():
            self.say(str(message))

    def say(self, text: str, error: bool = False) -> None:
        self.status.configure(text=text, foreground="#b42318" if error else "#1a7f37")

    def copy(self) -> None:
        try:
            clipboard.copy_files(self.paths, owner=owner_of(self.win))
        except OSError as e:
            self.say(_("Не вдалося скопіювати: {e}").format(e=e), error=True)
            return
        self.say(_("Скопійовано. Відкрийте лист і натисніть Ctrl+V."))

    def save_as(self) -> None:
        try:
            if len(self.paths) == 1:
                src = self.paths[0]
                target = filedialog.asksaveasfilename(parent=self.win, title=_("Зберегти як"),
                                                      initialfile=src.name, initialdir=str(src.parent),
                                                      defaultextension=".pdf", filetypes=[("PDF", "*.pdf")])
                if not target:
                    return
                if Path(target).resolve() != src.resolve():
                    shutil.copy2(src, target)
                self.say(_("Збережено: {path}").format(path=target))
            else:
                folder = filedialog.askdirectory(parent=self.win, title=_("Зберегти в папку"))
                if not folder:
                    return
                for src in self.paths:
                    dst = Path(folder) / src.name
                    if dst.resolve() != src.resolve():
                        if dst.exists() and not messagebox.askyesno(
                                _("Файл уже існує"), _("Замінити {name}?").format(name=dst.name), parent=self.win):
                            continue
                        shutil.copy2(src, dst)
                self.say(_("Збережено в {folder}").format(folder=folder))
        except OSError as e:
            self.say(_("Не вдалося зберегти: {e}").format(e=e), error=True)

    def open(self) -> None:
        os.startfile(self.paths[0])

    def reveal(self) -> None:
        import subprocess
        subprocess.Popen(["explorer", "/select,", str(self.paths[0])])

    def offer_changed(self) -> None:
        try:
            i18n.save_app_setting(SETTING, self.offer.get())
        except OSError:
            pass

    def close(self) -> None:
        self.win.destroy()
