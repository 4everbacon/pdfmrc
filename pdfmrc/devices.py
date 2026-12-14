"""Вікна для списку сканерів: параметри зв'язку з апаратом і пошук у мережі."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from dataclasses import replace
from tkinter import ttk
from typing import Callable

from .discovery import Found, discover, suggested_ranges
from .i18n import _
from .scanner import PROTOCOLS, Device, ScanError, Scanner, parse_address

PROTOCOL_NAMES = {"auto": "Автоматично (eSCL через HTTPS, HTTP, потім WSD)", "wsd": "WSD (Web Services on Devices)",
                  "https": "eSCL через HTTPS",
                  "http": "eSCL через HTTP"}


def _modal(win: tk.Toplevel, parent) -> None:
    win.transient(parent)
    win.resizable(False, False)
    win.grab_set()


class DeviceEditor:
    """Додавання сканера вручну або зміна параметрів наявного."""

    def __init__(self, parent, device: Device | None, on_save: Callable[[Device], None], taken: list[str]):
        self.on_save, self.taken = on_save, taken
        self.events: queue.Queue = queue.Queue()
        d = device or Device()
        win = self.win = tk.Toplevel(parent)
        win.title(_("Параметри сканера") if device else _("Додати сканер"))
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)

        def row(n, label, widget):
            ttk.Label(box, text=label).grid(row=n, column=0, sticky="w", padx=(0, 10), pady=3)
            widget.grid(row=n, column=1, sticky="ew", pady=3)
            return widget

        self.name = row(0, _("Назва"), ttk.Entry(box, width=40))
        self.name.insert(0, d.name)
        self.host = row(1, _("Адреса (IP або ім'я)"), ttk.Entry(box, width=40))
        self.host.insert(0, d.host)
        self.protocol = row(2, _("Протокол"), ttk.Combobox(box, state="readonly", width=46,
                                                            values=[_(PROTOCOL_NAMES[p]) for p in PROTOCOLS]))
        self.protocol.current(PROTOCOLS.index(d.protocol) if d.protocol in PROTOCOLS else 0)
        self.port = row(3, _("Порт"), ttk.Spinbox(box, from_=0, to=65535, width=8))
        self.port.set(d.port)
        ttk.Label(box, text=_("0 означає типовий: 443 для HTTPS, 80 для HTTP"), foreground="#666").grid(
            row=4, column=1, sticky="w")
        self.path = row(5, _("Шлях eSCL"), ttk.Entry(box, width=20))
        self.path.insert(0, d.path)
        self.timeout = row(6, _("Тайм-аут запиту, с"), ttk.Spinbox(box, from_=3, to=300, width=8))
        self.timeout.set(d.timeout)
        self.verify = tk.BooleanVar(value=d.verify_tls)
        ttk.Checkbutton(box, text=_("Перевіряти сертифікат HTTPS (лише якщо в апараті справжній сертифікат)"),
                        variable=self.verify).grid(row=7, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.legacy = tk.BooleanVar(value=d.legacy_tls)
        ttk.Checkbutton(box, text=_("Дозволити старі шифри TLS (потрібно для багатьох БФП Xerox)"),
                        variable=self.legacy).grid(row=8, column=0, columnspan=2, sticky="w")

        self.status = ttk.Label(box, text="", wraplength=420, justify="left")
        self.status.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        foot = ttk.Frame(box)
        foot.grid(row=10, column=0, columnspan=2, sticky="ew")
        foot.columnconfigure(0, weight=1)
        self.test_btn = ttk.Button(foot, text=_("Перевірити зв'язок"), command=self.test)
        self.test_btn.grid(row=0, column=0, sticky="w")
        ttk.Button(foot, text=_("Зберегти"), command=self.save).grid(row=0, column=1, padx=(0, 6))
        ttk.Button(foot, text=_("Скасувати"), command=win.destroy).grid(row=0, column=2)
        win.bind("<Return>", lambda e: self.save())
        win.bind("<Escape>", lambda e: win.destroy())
        _modal(win, parent)
        (self.host if not d.host else self.name).focus_set()
        self.poll()

    def read(self) -> Device | None:
        try:
            host, scheme, port = parse_address(self.host.get())
            given_port = int(self.port.get() or 0)
            timeout = int(self.timeout.get() or 15)
        except ScanError as e:
            self.status.configure(text=str(e)[0].upper() + str(e)[1:])
            return None
        except ValueError:
            self.status.configure(text=_("Порт і тайм-аут мають бути числами."))
            return None
        protocol = PROTOCOLS[self.protocol.current()]
        if scheme and protocol == "auto":
            protocol = scheme
        return Device(name=self.name.get().strip(), host=host, protocol=protocol, port=given_port or port,
                      path=self.path.get().strip().strip("/") or "eSCL", verify_tls=self.verify.get(),
                      legacy_tls=self.legacy.get(), timeout=min(300, max(3, timeout)))

    def test(self) -> None:
        device = self.read()
        if not device:
            return
        self.test_btn.configure(state="disabled")
        self.status.configure(text=_("Під'єднуюся…"))

        def work():
            try:
                self.events.put(("ok", Scanner(device).capabilities().model))
            except ScanError as e:
                self.events.put(("fail", str(e)))
            except Exception as e:
                self.events.put(("fail", _("несподівана помилка: {e}").format(e=e)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        if not self.win.winfo_exists():
            return
        try:
            kind, text = self.events.get_nowait()
        except queue.Empty:
            self.win.after(100, self.poll)
            return
        self.test_btn.configure(state="normal")
        if kind == "ok":
            self.status.configure(text=_("Зв'язок є: {model}.").format(model=text))
            if not self.name.get().strip():
                self.name.insert(0, text)
        else:
            self.status.configure(text=text[0].upper() + text[1:])
        self.win.after(100, self.poll)

    def save(self) -> None:
        device = self.read()
        if not device:
            return
        if device.host in self.taken:
            self.status.configure(text=_("Сканер з адресою {host} уже є в списку.").format(host=device.host))
            return
        self.win.destroy()
        self.on_save(device)


class FindDialog:
    """Пошук сканерів: mDNS і перебір адрес. Знайдені можна додати до списку."""

    def __init__(self, parent, known: list[str], on_add: Callable[[list[Device]], None]):
        self.known, self.on_add = known, on_add
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.found: list[Found] = []
        self.busy = False
        win = self.win = tk.Toplevel(parent)
        win.title(_("Пошук сканерів у мережі"))
        win.protocol("WM_DELETE_WINDOW", self.close)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)

        ttk.Label(box, text=_("Діапазон адрес для перебору (через кому: 192.168.1.0/24, 10.0.0.10-60)"),
                  wraplength=460, justify="left").grid(row=0, column=0, columnspan=2, sticky="w")
        self.ranges = ttk.Entry(box, width=50)
        self.ranges.insert(0, ", ".join(suggested_ranges(known)))
        self.ranges.grid(row=1, column=0, sticky="ew", pady=4, padx=(0, 6))
        self.ranges.bind("<Return>", lambda e: self.search())
        self.search_btn = ttk.Button(box, text=_("Шукати"), command=self.search)
        self.search_btn.grid(row=1, column=1)
        ttk.Label(box, text=_("Апарати в цій самій підмережі програма знаходить і без перебору, через mDNS."),
                  foreground="#666", wraplength=460, justify="left").grid(row=2, column=0, columnspan=2, sticky="w")

        cols = ("model", "host", "protocol")
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=8, selectmode="extended")
        for c, title, width in zip(cols, (_("Модель"), _("Адреса"), _("Протокол")), (220, 140, 110)):
            self.tree.heading(c, text=title)
            self.tree.column(c, width=width, stretch=c == "model")
        self.tree.grid(row=3, column=0, columnspan=2, sticky="nsew", pady=(8, 4))
        self.tree.bind("<Double-1>", lambda e: self.add())
        self.bar = ttk.Progressbar(box)
        self.bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=4)
        self.status = ttk.Label(box, text="", wraplength=460, justify="left")
        self.status.grid(row=5, column=0, columnspan=2, sticky="ew")
        foot = ttk.Frame(box)
        foot.grid(row=6, column=0, columnspan=2, sticky="e", pady=(8, 0))
        self.add_btn = ttk.Button(foot, text=_("Додати вибрані"), command=self.add, state="disabled")
        self.add_btn.grid(row=0, column=0, padx=(0, 6))
        ttk.Button(foot, text=_("Закрити"), command=self.close).grid(row=0, column=1)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.add_btn.configure(
            state="normal" if self.tree.selection() else "disabled"))
        _modal(win, parent)
        self.poll()
        self.search()

    def search(self) -> None:
        if self.busy:
            self.stop.set()
            self.search_btn.configure(state="disabled")
            return
        text = self.ranges.get()
        self.busy = True
        self.stop.clear()
        self.search_btn.configure(text=_("Зупинити"))
        self.status.configure(text=_("Шукаю…"))
        self.bar.configure(value=0, maximum=1)

        def work():
            try:
                found = discover(text, lambda n, total: self.events.put(("progress", n, total)), self.stop)
                self.events.put(("done", found))
            except ScanError as e:
                self.events.put(("fail", str(e)))
            except Exception as e:
                self.events.put(("fail", _("несподівана помилка: {e}").format(e=e)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        if not self.win.winfo_exists():
            return
        last = None
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if event[0] == "progress":
                last = event
                continue
            self.busy = False
            self.search_btn.configure(text=_("Шукати"), state="normal")
            if event[0] == "fail":
                self.status.configure(text=event[1][0].upper() + event[1][1:])
            else:
                self.show(event[1])
        if last and self.busy:
            self.bar.configure(maximum=last[2], value=last[1])
            self.status.configure(text=_("Перевірено адрес: {n} з {total}").format(n=last[1], total=last[2]))
        self.win.after(100, self.poll)

    def show(self, found: list[Found]) -> None:
        self.found = found
        self.tree.delete(*self.tree.get_children())
        for i, f in enumerate(found):
            added = f.host in self.known
            proto = f.scheme.upper() + ("" if f.port in (80, 443) else f":{f.port}")
            self.tree.insert("", "end", iid=str(i), values=(f.model + (" ✓" if added else ""), f.host, proto))
        if self.stop.is_set():
            self.status.configure(text=_("Пошук зупинено."))
        elif not found:
            self.status.configure(text=_("Сканерів не знайдено. Перевірте діапазон адрес і чи ввімкнено в апаратах "
                                         "eSCL (AirScan)."))
        else:
            self.status.configure(text=_("Знайдено сканерів: {n}. Позначкою ✓ відмічено ті, що вже є в списку. "
                                         "Виберіть потрібні й натисніть «Додати вибрані».").format(n=len(found)))
        self.bar.configure(value=0)

    def add(self) -> None:
        chosen = [replace(self.found[int(i)].device()) for i in self.tree.selection()]
        if not chosen:
            return
        self.win.destroy()
        self.on_add(chosen)

    def close(self) -> None:
        self.stop.set()
        self.win.destroy()
