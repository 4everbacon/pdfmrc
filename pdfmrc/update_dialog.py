"""Вікна самооновлення: завантаження нової версії і заміна програми після перезапуску."""

from __future__ import annotations

import queue
import shutil
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from . import selfupdate, updates
from .i18n import _


class UpdateDialog:
    """Завантажує й готує нову версію; on_restart закриває програму, щоб нова її замінила."""

    def __init__(self, parent, release: updates.Release, can_close: Callable[[], bool],
                 on_restart: Callable[[], None]):
        self.release, self.can_close, self.on_restart = release, can_close, on_restart
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.new: Path | None = None
        win = self.win = tk.Toplevel(parent)
        win.title(_("Оновлення pdfmrc"))
        win.transient(parent)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        box = ttk.Frame(win, padding=14)
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        ttk.Label(box, text=_("Доступна версія {version}").format(version=release.version),
                  font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        notes = release.notes.strip() or _("Опис змін на сторінці випуску.")
        text = tk.Text(box, width=64, height=10, wrap="word", relief="flat", background="#f6f6f6",
                       font=("Segoe UI", 9))
        text.insert("1.0", notes)
        text.configure(state="disabled")
        text.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 8))
        self.progress = ttk.Progressbar(box, maximum=1)
        self.progress.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.status = ttk.Label(box, text=_("Програма завантажить нову версію з GitHub "
                                            "({mb} МБ), закриється й відкриється вже оновленою.")
                                .format(mb=round(release.asset_size / 2**20)), wraplength=440, justify="left")
        self.status.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 10))
        foot = ttk.Frame(box)
        foot.grid(row=4, column=0, columnspan=2, sticky="ew")
        foot.columnconfigure(0, weight=1)
        from .settings_dialog import link
        link(foot, _("Що нового"), release.url).grid(row=0, column=0, sticky="w")
        self.cancel_btn = ttk.Button(foot, text=_("Скасувати"), command=self.cancel)
        self.cancel_btn.grid(row=0, column=1, padx=(0, 6))
        self.go_btn = ttk.Button(foot, text=_("Оновити"), command=self.go, default="active")
        self.go_btn.grid(row=0, column=2)
        self.go_btn.focus_set()

        if reason := selfupdate.why_not(release):
            self.status.configure(text=_("Оновити самостійно не вийде: {reason}. Завантажте архів зі сторінки "
                                         "випуску й розпакуйте замість старої папки.").format(reason=reason))
            self.go_btn.configure(text=_("Відкрити сторінку випуску"),
                                  command=lambda: (webbrowser.open(release.url), self.win.destroy()))
        win.bind("<Escape>", lambda e: self.cancel())
        from .result_dialog import center
        center(win, parent)

    def go(self) -> None:
        if not self.can_close():
            return
        self.go_btn.configure(state="disabled")
        self.status.configure(text=_("Завантажую…"))
        self.thread = threading.Thread(target=self.work, daemon=True)
        self.thread.start()
        self.win.after(100, self.poll)

    def work(self) -> None:
        try:
            new = selfupdate.stage(self.release, lambda *a: self.events.put(("progress", *a)), self.stop)
            self.events.put(("ready", new))
        except selfupdate.Cancelled:
            self.events.put(("cancelled",))
        except (selfupdate.UpdateFailed, OSError) as e:
            self.events.put(("failed", str(e)))

    def poll(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            while True:
                kind, *data = self.events.get_nowait()
                if kind == "progress":
                    step, done, total = data
                    if step == "download":
                        self.progress.configure(maximum=max(total, 1), value=done)
                        self.status.configure(text=_("Завантажено {done} з {total} МБ").format(
                            done=done >> 20, total=total >> 20))
                    else:
                        self.progress.configure(mode="indeterminate")
                        self.progress.start(15)
                        self.status.configure(text=_("Розпаковую…"))
                elif kind == "ready":
                    self.progress.stop()
                    self.progress.configure(mode="determinate", maximum=1, value=1)
                    self.new = data[0]
                    self.restart()
                    return
                elif kind == "cancelled":
                    self.cleanup()
                    self.win.destroy()
                    return
                elif kind == "failed":
                    self.fail(data[0])
                    return
        except queue.Empty:
            pass
        self.win.after(100, self.poll)

    def restart(self) -> None:
        """Перезапуск у нову версію; якщо поки завантажувалося почали сканувати чи стискати, чекаємо на кнопку."""
        if not self.can_close():
            self.status.configure(text=_("Нову версію готово. Коли закінчите, натисніть «Перезапустити»."))
            self.go_btn.configure(state="normal", text=_("Перезапустити"), command=self.restart)
            return
        self.status.configure(text=_("Перезапускаю…"))
        self.go_btn.configure(state="disabled")
        self.win.update()
        try:
            selfupdate.launch_apply(self.new)
        except OSError as e:
            self.fail(str(e))
            return
        self.on_restart()

    def fail(self, text: str) -> None:
        self.progress.stop()
        self.progress.configure(mode="determinate", value=0)
        self.status.configure(text=_("Не вдалося оновити: {e}").format(e=text), foreground="#b42318")
        self.go_btn.configure(state="normal", text=_("Спробувати ще раз"), command=self.go)
        self.cleanup()

    def cleanup(self) -> None:
        if install := selfupdate.install_dir():
            shutil.rmtree(selfupdate.staging_dir(install), ignore_errors=True)

    def cancel(self) -> None:
        if self.thread and self.thread.is_alive():
            self.stop.set()
            self.cancel_btn.configure(state="disabled")
            return
        if self.new is not None:          # завантажили, але передумали перезапускати
            self.cleanup()
        self.win.destroy()


def run_apply(install: Path, pid: int) -> None:
    """Режим --apply-update: невеличке вікно, поки нова версія замінює стару."""
    root = tk.Tk()
    root.title(_("Оновлення pdfmrc"))
    root.resizable(False, False)
    ttk.Label(root, text=_("Встановлюю нову версію…"), padding=20).pack()
    bar = ttk.Progressbar(root, mode="indeterminate", length=280)
    bar.pack(padx=20, pady=(0, 20))
    bar.start(15)
    result: list = []

    def work():
        try:
            result.append(selfupdate.apply(install, pid))
        except (selfupdate.UpdateFailed, OSError) as e:
            result.append(e)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()

    def check():
        if thread.is_alive():
            root.after(100, check)
            return
        outcome = result[0]
        root.withdraw()
        if isinstance(outcome, Exception):
            messagebox.showerror(_("Оновлення pdfmrc"), _("Не вдалося оновити: {e}\n\nСтара версія лишилася "
                                                          "без змін.").format(e=outcome))
        try:
            selfupdate.start(install)
        except OSError as e:
            messagebox.showerror(_("Оновлення pdfmrc"), str(e))
        root.destroy()

    root.after(100, check)
    root.mainloop()


def handle_argv(argv: list[str]) -> bool:
    """Чи це запуск для заміни програми; якщо так, виконує її."""
    if len(argv) >= 3 and argv[0] == selfupdate.APPLY:
        try:
            pid = int(argv[2])
        except ValueError:
            pid = 0
        run_apply(Path(argv[1]), pid)
        return True
    return False


if __name__ == "__main__":
    handle_argv(sys.argv[1:])
