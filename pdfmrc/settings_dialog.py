"""Вікно «Налаштування»: мова, розпізнавання тексту, версія, оновлення й посилання на сторінку проєкту."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import ttk
from typing import Callable

from . import i18n, plugins, result_dialog, updates, version_label
from .i18n import _
from .ocr_settings import OcrSettings


def link(parent, text: str, url: str) -> ttk.Label:
    label = ttk.Label(parent, text=text, foreground="#0a58ca", cursor="hand2",
                      font=("TkDefaultFont", 9, "underline"))
    label.bind("<Button-1>", lambda e: webbrowser.open(url))
    return label


class SettingsDialog:
    def __init__(self, parent, on_language: Callable[[str], bool],
                 on_update: Callable[[updates.Release], None] | None = None):
        """on_language(код) змінює мову програми; False означає, що зараз не можна.
        on_update(випуск) відкриває вікно оновлення."""
        self.on_language, self.on_update = on_language, on_update
        self.events: queue.Queue = queue.Queue()
        win = self.win = tk.Toplevel(parent)
        win.title(_("Налаштування"))
        win.transient(parent)
        win.resizable(False, False)
        box = ttk.Frame(win, padding=14)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)

        general = ttk.Frame(box)
        general.grid(row=0, column=0, columnspan=2, sticky="ew")
        general.columnconfigure(1, weight=1)
        ttk.Label(general, text=_("Мова програми й звіту:")).grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.language = ttk.Combobox(general, state="readonly", width=16, values=list(i18n.LANGUAGES.values()))
        self.language.current(list(i18n.LANGUAGES).index(i18n.current()))
        self.language.bind("<<ComboboxSelected>>", lambda e: self.language_chosen())
        self.language.grid(row=0, column=1, sticky="w")
        self.offer = tk.BooleanVar(value=result_dialog.enabled())
        ttk.Checkbutton(general, text=_("Після сканування й стискання пропонувати скопіювати файл для листа "
                                        "або зберегти"), variable=self.offer,
                        command=lambda: self.remember(result_dialog.SETTING, self.offer.get())).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(10, 0))
        extra = ttk.Frame(general)
        extra.grid(row=2, column=0, columnspan=2, sticky="w")
        self.extra: dict[str, tk.BooleanVar] = {}
        for key, label, default in plugins.settings():
            var = self.extra[key] = tk.BooleanVar(value=bool(i18n.app_settings().get(key, default)))
            ttk.Checkbutton(extra, text=label, variable=var,
                            command=lambda k=key, v=var: self.remember(k, v.get())).pack(anchor="w", pady=(6, 0))
        ttk.Separator(general).grid(row=3, column=0, columnspan=2, sticky="ew", pady=12)
        self.ocr = OcrSettings(general)
        self.ocr.frame.grid(row=4, column=0, columnspan=2, sticky="ew")

        ttk.Separator(box).grid(row=1, column=0, columnspan=2, sticky="ew", pady=12)
        ttk.Label(box, text=_("Версія:")).grid(row=2, column=0, sticky="w")
        ttk.Label(box, text=f"pdfmrc {version_label()}").grid(row=2, column=1, sticky="w")
        self.check_btn = ttk.Button(box, text=_("Перевірити оновлення"), command=self.check)
        self.check_btn.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.result = ttk.Frame(box)
        self.result.grid(row=3, column=1, sticky="w", pady=(8, 0))
        self.status = ttk.Label(self.result, text="", wraplength=300)
        self.status.pack(side="left")
        self.auto = tk.BooleanVar(value=updates.auto_enabled())
        ttk.Checkbutton(box, text=_("Перевіряти оновлення раз на добу під час запуску"), variable=self.auto,
                        command=self.auto_changed).grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        ttk.Separator(box).grid(row=5, column=0, columnspan=2, sticky="ew", pady=12)
        links = ttk.Frame(box)
        links.grid(row=6, column=0, columnspan=2, sticky="w")
        link(links, _("Сторінка проєкту на GitHub"), updates.PAGE).pack(anchor="w")
        link(links, _("Усі версії й що в них змінилося"), updates.RELEASES).pack(anchor="w", pady=2)
        link(links, _("Повідомити про помилку або запропонувати ідею"), updates.ISSUES).pack(anchor="w")
        ttk.Label(box, text=_("Безкоштовна програма з відкритим кодом, ліцензія MIT."),
                  foreground="#666").grid(row=7, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(box, text=_("Закрити"), command=self.close).grid(row=8, column=1, sticky="e", pady=(12, 0))
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda e: self.close())
        win.after(100, self.poll)

    def language_chosen(self) -> None:
        code = list(i18n.LANGUAGES)[self.language.current()]
        if code == i18n.current():
            return
        self.close()
        # Програма перебудовує вікна новою мовою; якщо зараз не можна, вона сама пояснить.
        self.on_language(code)

    def auto_changed(self) -> None:
        self.remember("check_updates", self.auto.get())

    @staticmethod
    def remember(key: str, value) -> None:
        try:
            i18n.save_app_setting(key, value)
        except OSError:
            pass

    def check(self) -> None:
        self.check_btn.configure(state="disabled")
        self.show(_("Перевіряю…"))
        threading.Thread(target=self.work, daemon=True).start()

    def work(self) -> None:
        try:
            self.events.put(("found", updates.check()))
        except updates.UpdateError as e:
            self.events.put(("error", str(e)))

    def show(self, text: str, release: updates.Release | None = None) -> None:
        for w in self.result.winfo_children():
            if w is not self.status:
                w.destroy()
        self.status.configure(text=text)
        if release and self.on_update:
            ttk.Button(self.result, text=_("Оновити…"),
                       command=lambda: (self.close(), self.on_update(release))).pack(side="left", padx=(8, 0))
        elif release:
            link(self.result, _("Завантажити"), release.url).pack(side="left", padx=(8, 0))

    def poll(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            kind, data = self.events.get_nowait()
        except queue.Empty:
            self.win.after(100, self.poll)
            return
        self.check_btn.configure(state="normal")
        if kind == "error":
            self.show(_("Не вдалося перевірити: {e}").format(e=data))
        elif data:
            self.show(_("Доступна версія {version}.").format(version=data.version), data)
        else:
            self.show(_("У вас найновіша версія."))
        self.win.after(100, self.poll)

    def close(self) -> None:
        self.ocr.close()
        self.win.destroy()
