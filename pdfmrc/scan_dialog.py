"""Вікно сканування з БФП."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from .scanner import (AUTO_TURN, INTENTS, MODES, PAPERS, ScanError, Scanner, ScannerCaps, ScanResult, ScanSettings,
                      load_config, region, save_config, usual_feed)

SOURCES = {"feeder": "Автоподавач (усі аркуші з лотка)", "glass": "Скло (один аркуш)"}
SIDES = {"1": "Одна сторона", "2": "Обидві сторони", "2flip": "Обидві сторони, зворот перевернутий"}
ORIENTATIONS = {False: "Книжкова (коротким краєм уперед)", True: "Альбомна (довгим краєм уперед)"}
ROTATIONS = {AUTO_TURN: "Автоматично, за рядками тексту", 0: "Не повертати", 90: "На 90° праворуч", 270: "На 90° ліворуч", 180: "На 180°"}
ADJUST = {"Brightness": "Яскравість", "Contrast": "Контраст", "Sharpen": "Різкість",
          "CompressionFactor": "Стиснення в апараті"}


def free_path(folder: Path, stem: str) -> Path:
    """Не перезаписує попередні скани."""
    path, n = folder / f"{stem}.pdf", 2
    while path.exists():
        path, n = folder / f"{stem} ({n}).pdf", n + 1
    return path


class Choice:
    """Список із підписами українською, що віддає внутрішнє значення."""

    def __init__(self, parent, row: int, label: str, on_change: Callable[[], None]):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
        self.box = ttk.Combobox(parent, state="disabled", width=42)
        self.box.grid(row=row, column=1, sticky="ew", pady=3)
        self.box.bind("<<ComboboxSelected>>", lambda _: on_change())
        self.keys: list = []

    def fill(self, options: dict, value) -> None:
        self.keys = list(options)
        self.box.configure(values=list(options.values()))
        self.box.current(self.keys.index(value) if value in options else 0)

    @property
    def value(self):
        return self.keys[self.box.current()] if self.keys else None

    def enable(self, on: bool) -> None:
        self.box.configure(state="readonly" if on and self.keys else "disabled")


class ScanDialog:
    def __init__(self, parent: tk.Tk, on_done: Callable[[Path, bool], None]):
        self.on_done = on_done
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.caps: ScannerCaps | None = None
        self.scanner: Scanner | None = None
        self.busy = False
        host, self.saved, window = load_config()
        # Подача й поворот, вибрані востаннє для кожного розміру паперу.
        self.feeds = {k: tuple(v) for k, v in window.get("feeds", {}).items() if k in PAPERS and len(v) == 2}
        if not host:
            self.saved.landscape, self.saved.rotate = usual_feed(self.saved.paper)
        folder = Path(window.get("folder", ""))
        self.folder = folder if window.get("folder") and folder.is_dir() else Path.home() / "Documents"

        win = self.win = tk.Toplevel(parent)
        win.title("Сканувати")
        win.resizable(False, False)
        win.transient(parent)
        win.protocol("WM_DELETE_WINDOW", self.close)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)

        ttk.Label(box, text="Адреса сканера").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        line = ttk.Frame(box)
        line.grid(row=0, column=1, sticky="ew", pady=3)
        line.columnconfigure(0, weight=1)
        self.host = ttk.Entry(line)
        self.host.insert(0, host)
        self.host.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.host.bind("<Return>", lambda _: self.connect())
        self.connect_btn = ttk.Button(line, text="Під'єднати", command=self.connect)
        self.connect_btn.grid(row=0, column=1)

        labels = (("source", "Звідки"), ("sides", "Сторони"), ("mode", "Колір"), ("dpi", "Роздільність"),
                  ("paper", "Розмір паперу"), ("orient", "Орієнтація аркуша"), ("rotate", "Поворот сторінок"),
                  ("intent", "Тип документа"))
        self.choices = {k: Choice(box, i, text, self.paper_changed if k == "paper" else self.refresh)
                        for i, (k, text) in enumerate(labels, 1)}
        self.scales: dict[str, tk.IntVar] = {}
        self.adjust = ttk.Frame(box)
        self.adjust.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.adjust.columnconfigure(1, weight=1)

        ttk.Separator(box).grid(row=10, column=0, columnspan=2, sticky="ew", pady=10)
        ttk.Label(box, text="Назва файлу").grid(row=11, column=0, sticky="w", padx=(0, 10), pady=3)
        self.name = ttk.Entry(box)
        self.name.insert(0, datetime.now().strftime("Скан %Y-%m-%d %H-%M"))
        self.name.grid(row=11, column=1, sticky="ew", pady=3)
        ttk.Label(box, text="Папка").grid(row=12, column=0, sticky="w", padx=(0, 10), pady=3)
        line = ttk.Frame(box)
        line.grid(row=12, column=1, sticky="ew", pady=3)
        line.columnconfigure(0, weight=1)
        self.where = ttk.Label(line, text=self._short(self.folder))
        self.where.grid(row=0, column=0, sticky="w")
        self.folder_btn = ttk.Button(line, text="Інша папка…", command=self.pick_folder)
        self.folder_btn.grid(row=0, column=1)
        self.squeeze = tk.BooleanVar(value=window.get("squeeze", True))
        self.squeeze_box = ttk.Checkbutton(box, text="Одразу стиснути після сканування", variable=self.squeeze)
        self.squeeze_box.grid(row=13, column=0, columnspan=2, sticky="w", pady=3)

        self.status = ttk.Label(box, text="", wraplength=430, justify="left")
        self.status.grid(row=14, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        foot = ttk.Frame(box)
        foot.grid(row=15, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        foot.columnconfigure(0, weight=1)
        self.bar = ttk.Progressbar(foot)
        self.bar.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.run_btn = ttk.Button(foot, text="Сканувати", command=self.run_or_stop, state="disabled")
        self.run_btn.grid(row=0, column=1)

        self.poll()
        if host:
            self.connect()
        else:
            self.say("Введіть IP-адресу сканера й натисніть «Під'єднати».")
            self.host.focus_set()

    @staticmethod
    def _short(path: Path) -> str:
        text = str(path)
        return text if len(text) <= 44 else "…" + text[-43:]

    def say(self, text: str) -> None:
        self.status.configure(text=text)

    def pick_folder(self) -> None:
        if d := filedialog.askdirectory(parent=self.win, title="Куди зберігати скани", initialdir=self.folder):
            self.folder = Path(d)
            self.where.configure(text=self._short(self.folder))

    # --- під'єднання

    def connect(self) -> None:
        if self.busy:
            return
        address = self.host.get()
        self.lock(True)
        self.run_btn.configure(state="disabled")
        self.say("Під'єднуюся…")

        def work():
            try:
                scanner = Scanner(address)
                self.events.put(("ready", scanner, scanner.capabilities(), scanner.status()[1]))
            except ScanError as e:
                self.events.put(("offline", str(e)))
            except Exception as e:
                self.events.put(("offline", f"несподівана помилка: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def show_caps(self, caps: ScannerCaps) -> None:
        s = self.saved
        self.caps = caps
        have = {"feeder": caps.feeder, "glass": caps.glass}
        self.choices["source"].fill({k: v for k, v in SOURCES.items() if have[k]}, s.source)
        self.choices["sides"].fill(SIDES if caps.duplex else {"1": SIDES["1"]},
                                   "1" if not s.duplex else "2flip" if s.flip_back else "2")
        self.choices["orient"].fill(ORIENTATIONS, s.landscape)
        self.choices["rotate"].fill(ROTATIONS, s.rotate)
        for child in self.adjust.winfo_children():
            child.destroy()
        self.scales = {}
        self.sliders: dict[str, tuple[ttk.Scale, ttk.Label]] = {}
        for row, (key, label) in enumerate((k, v) for k, v in ADJUST.items() if k in caps.ranges):
            low, high, normal = caps.ranges[key]
            var = self.scales[key] = tk.IntVar(value=max(low, min(high, s.adjust.get(key, normal))))
            ttk.Label(self.adjust, text=label, width=20).grid(row=row, column=0, sticky="w")
            shown = ttk.Label(self.adjust, width=4, anchor="e", text=f"{var.get():+d}")
            scale = ttk.Scale(self.adjust, from_=low, to=high, value=var.get(),
                              command=lambda v, var=var, shown=shown: (var.set(round(float(v))),
                                                                       shown.configure(text=f"{var.get():+d}")))
            scale.grid(row=row, column=1, sticky="ew")
            self.sliders[key] = (scale, shown)
            shown.grid(row=row, column=2)
        if self.scales:
            ttk.Button(self.adjust, text="Типові значення", command=self.reset_adjust
                       ).grid(row=len(self.scales), column=1, sticky="e", pady=(4, 0))
        self.refresh(initial=True)

    def reset_adjust(self) -> None:
        """Повертає повзунки до типових значень апарата: на VersaLink C7020 вони дали найкращий результат."""
        for key, (scale, shown) in self.sliders.items():
            normal = self.caps.ranges[key][2]
            scale.set(normal)
            self.scales[key].set(normal)
            shown.configure(text=f"{normal:+d}")

    def paper_changed(self) -> None:
        paper = self.choices["paper"].value
        landscape, rotate = self.feeds.get(paper, usual_feed(paper))
        self.choices["orient"].fill(ORIENTATIONS, landscape)
        self.choices["rotate"].fill(ROTATIONS, rotate)
        self.refresh()

    def refresh(self, initial: bool = False) -> None:
        """Лишає в списках те, що апарат підтримує для вибраного джерела."""
        s = self.saved if initial else self.settings()
        glass = self.choices["source"].value == "glass"
        src = self.caps.glass if glass else self.caps.duplex if s.duplex and self.caps.duplex else self.caps.feeder
        self.choices["mode"].fill({m: MODES.get(m, m) for m in src.modes}, s.mode)
        self.choices["dpi"].fill({r: f"{r} dpi" for r in src.resolutions}, s.dpi)
        self.choices["intent"].fill({i: INTENTS[i] for i in src.intents if i in INTENTS} or {"": "Типовий"}, s.intent)
        self.choices["paper"].fill(
            {k: f"{k} ({a:g} × {b:g} мм)" for k, (a, b) in PAPERS.items()}, s.paper)
        for choice in self.choices.values():
            choice.enable(not self.busy)
        self.choices["sides"].enable(not self.busy and not glass)
        try:
            region(self.settings(), src)
            if not self.busy:
                self.run_btn.configure(state="normal")
                if not initial:
                    self.say("")
        except ScanError as e:
            self.run_btn.configure(state="disabled")
            self.say(str(e))

    def settings(self) -> ScanSettings:
        get = lambda k: self.choices[k].value
        glass = get("source") == "glass"
        return ScanSettings(
            source=get("source"), duplex=not glass and get("sides") != "1", flip_back=get("sides") == "2flip",
            mode=get("mode") or self.saved.mode, dpi=get("dpi") or self.saved.dpi,
            paper=get("paper") or self.saved.paper, landscape=bool(get("orient")), rotate=get("rotate") or 0,
            intent=get("intent") if get("intent") is not None else self.saved.intent,
            adjust={k: v.get() for k, v in self.scales.items()})

    # --- сканування

    def lock(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for w in (self.host, self.connect_btn, self.name, self.folder_btn, self.squeeze_box):
            w.configure(state=state)
        for key, choice in self.choices.items():
            choice.enable(not busy and not (key == "sides" and self.choices["source"].value == "glass"))
        if busy:
            self.bar.configure(mode="indeterminate")
            self.bar.start(15)
        else:
            self.bar.stop()
            self.bar.configure(mode="determinate", value=0)

    def run_or_stop(self) -> None:
        if self.busy:
            self.stop.set()
            self.run_btn.configure(state="disabled", text="Зупиняю…")
            return
        stem = self.name.get().strip().removesuffix(".pdf").rstrip(". ")
        if not stem or any(c in stem for c in '<>:"/\\|?*'):
            self.say('Назва файлу порожня або містить заборонені символи < > : " / \\ | ? *')
            return
        settings, output = self.settings(), free_path(self.folder, stem)
        self.feeds[settings.paper] = (settings.landscape, settings.rotate)
        try:
            save_config(self.host.get().strip(), settings, {"folder": str(self.folder), "squeeze": self.squeeze.get(),
                                                            "feeds": self.feeds})
        except OSError:
            pass    # незбережені налаштування не привід не сканувати
        self.saved = settings
        self.stop.clear()
        self.lock(True)
        self.run_btn.configure(text="Зупинити", state="normal")
        self.say("Запускаю сканування…")

        def work():
            try:
                result = self.scanner.scan(settings, self.caps, output,
                                           lambda n: self.events.put(("page", n)), self.stop)
                self.events.put(("done", result))
            except ScanError as e:
                self.events.put(("failed", str(e)))
            except Exception as e:
                self.events.put(("failed", f"несподівана помилка: {e}"))

        threading.Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        while True:
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "ready":
                self.scanner, caps, adf = data
                self.lock(False)
                self.show_caps(caps)
                paper = {"ScannerAdfLoaded": " У лотку автоподавача є папір.",
                         "ScannerAdfEmpty": " Лоток автоподавача порожній."}.get(adf, "")
                if str(self.run_btn["state"]) == "normal":
                    self.say(f"{caps.model} готовий.{paper}")
            elif kind == "offline":
                self.lock(False)
                self.run_btn.configure(state="disabled")
                self.say(data[0][0].upper() + data[0][1:])
            elif kind == "page":
                self.say(f"Отримано сторінок: {data[0]}")
            elif kind == "failed":
                self.lock(False)
                self.run_btn.configure(text="Сканувати", state="normal")
                self.say(data[0][0].upper() + data[0][1:])
            elif kind == "done" and self.finish(data[0]):
                return
        self.win.after(100, self.poll)

    def finish(self, result: ScanResult) -> bool:
        """Передає скан головному вікну. Після попередження лишається відкритим, стискати не поспішає."""
        self.lock(False)
        self.run_btn.configure(text="Сканувати", state="normal")
        self.on_done(result.path, self.squeeze.get() and not result.warning)
        if result.warning:
            self.say(f"{result.path.name}: {result.warning}")
            return False
        self.win.destroy()
        return True

    def close(self) -> None:
        if self.busy and str(self.run_btn["state"]) != "disabled":
            if not messagebox.askyesno("Триває сканування", "Зупинити сканування?", parent=self.win):
                return
            self.stop.set()
            self.say("Зупиняю…")
            return
        self.win.destroy()
