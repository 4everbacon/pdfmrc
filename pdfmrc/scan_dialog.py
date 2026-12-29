"""Вікно сканування з БФП."""

from __future__ import annotations

import queue
import tempfile
import threading
import tkinter as tk
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from .ahead import PREFIX, Ahead
from .devices import DeviceEditor, FindDialog
from .i18n import _
from .preview import PreviewDialog
from .scanner import (AUTO_TURN, INTENTS, MODES, PAPERS, Config, Device, ScanError, Scanner, ScannerCaps, ScanResult,
                      ScanSettings, load_config, region, save_config, split, usual_feed)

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


@dataclass
class Last:
    """Чим і як щойно сканували: щоб повторити, не під'єднуючись і не вибираючи параметри знову."""
    device: Device
    settings: ScanSettings
    scanner: Scanner
    caps: ScannerCaps

    def describe(self) -> str:
        s = self.settings
        parts = [_("скло") if s.source == "glass" else _("автоподавач")]
        if s.source != "glass":
            parts.append(_("обидві сторони") if s.duplex else _("одна сторона"))
        return ", ".join(parts + [_(MODES.get(s.mode, s.mode)).lower(), f"{s.dpi} dpi", s.paper])


class Choice:
    """Список із перекладеними підписами, що віддає внутрішнє значення."""

    def __init__(self, parent, row: int, label: str, on_change: Callable[[], None]):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
        self.box = ttk.Combobox(parent, state="disabled", width=42)
        self.box.grid(row=row, column=1, sticky="ew", pady=3)
        self.box.bind("<<ComboboxSelected>>", lambda _: on_change())
        self.keys: list = []

    def fill(self, options: dict, value) -> None:
        self.keys = list(options)
        self.box.configure(values=[_(v) for v in options.values()])
        self.box.current(self.keys.index(value) if value in options else 0)

    @property
    def value(self):
        return self.keys[self.box.current()] if self.keys else None

    def enable(self, on: bool) -> None:
        self.box.configure(state="readonly" if on and self.keys else "disabled")


class MorePages:
    """Досканування сторінок у скан, який саме переглядають."""

    def __init__(self, last: Last, ahead: Ahead | None):
        self.last, self.ahead = last, ahead

    def describe(self) -> str:
        return self.last.describe()

    def open(self, preview: PreviewDialog, quick: bool) -> "ScanDialog":
        def done(data: bytes, last: Last) -> None:
            self.last = last            # наступне швидке додавання повторить саме ці параметри
            if preview.win.winfo_exists() and preview.add_pages(data) and self.ahead:
                for page in split(data):
                    self.ahead.add(page)
                self.ahead.scanned(preview.path, len(preview.pages.base))

        return ScanDialog(preview.win, last=self.last, quick=quick, on_pages=done)


class ScanDialog:
    opened: list["ScanDialog"] = []         # зокрема вікна досканування, про які головне вікно інакше не знає

    def __init__(self, parent, on_done: Callable[[Path, bool, list | None, Last], None] | None = None,
                 start_ahead: Callable[[], Ahead | None] = lambda: None, drop_ahead: Callable[[], None] = lambda: None,
                 last: Last | None = None, quick: bool = False,
                 on_pages: Callable[[bytes, Last], None] | None = None):
        """on_done(файл, чи стискати, план перегляду, чим сканували). start_ahead дає, чим стискати сторінки під час
        сканування (None — потім, разом), drop_ahead відмовляється від зробленого.

        last — апарат і параметри попереднього скану, quick — одразу почати з ними. З on_pages вікно досканує
        сторінки до наявного скану: віддає їх як PDF, а назви, папки й запам'ятованих параметрів не чіпає."""
        self.on_done, self.start_ahead, self.drop_ahead = on_done, start_ahead, drop_ahead
        self.ahead: Ahead | None = None
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.caps: ScannerCaps | None = None
        self.scanner: Scanner | None = None
        self.busy = False
        self.on_pages = on_pages
        self.config: Config = load_config()
        self.main_device = self.config.current
        if last and any(d.host == last.device.host for d in self.config.devices):
            self.config.current = last.device.host
        else:
            last, quick = None, False       # апарат відтоді прибрали зі списку
        self.known, self.quick, self.used = last, quick, last
        window = self.config.window
        device = self.config.device()
        self.saved = (replace(last.settings) if last else
                      self.config.settings_for(device.host) if device else ScanSettings())
        # Подача й поворот, вибрані востаннє для кожного розміру паперу.
        self.feeds = {k: tuple(v) for k, v in window.get("feeds", {}).items() if k in PAPERS and len(v) == 2}
        if not last and (not device or device.host not in self.config.settings):
            self.saved.landscape, self.saved.rotate = usual_feed(self.saved.paper)
        folder = Path(window.get("folder", ""))
        self.folder = folder if window.get("folder") and folder.is_dir() else Path.home() / "Documents"

        win = self.win = tk.Toplevel(parent)
        win.title(_("Додати сторінки до скану") if on_pages else _("Сканувати"))
        win.resizable(False, False)
        win.transient(parent)
        win.protocol("WM_DELETE_WINDOW", self.close)
        box = ttk.Frame(win, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(1, weight=1)

        ttk.Label(box, text=_("Сканер")).grid(row=0, column=0, sticky="w", padx=(0, 10), pady=3)
        line = ttk.Frame(box)
        line.grid(row=0, column=1, sticky="ew", pady=3)
        line.columnconfigure(0, weight=1)
        self.device_box = ttk.Combobox(line, state="readonly", width=34)
        self.device_box.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.device_box.bind("<<ComboboxSelected>>", lambda e: self.device_chosen())
        self.connect_btn = ttk.Button(line, text=_("Під'єднати"), command=self.connect)
        self.connect_btn.grid(row=0, column=1)
        tools = ttk.Frame(box)
        tools.grid(row=1, column=1, sticky="w", pady=(0, 6))
        self.device_btns = [
            ttk.Button(tools, text=_("Знайти в мережі…"), command=self.find_devices),
            ttk.Button(tools, text=_("Додати…"), command=self.add_device),
            ttk.Button(tools, text=_("Змінити…"), command=self.edit_device),
            ttk.Button(tools, text=_("Видалити"), command=self.remove_device),
        ]
        for i, b in enumerate(self.device_btns):
            b.grid(row=0, column=i, padx=(0, 4))

        labels = (("source", "Звідки"), ("sides", "Сторони"), ("mode", "Колір"), ("dpi", "Роздільність"),
                  ("paper", "Розмір паперу"), ("orient", "Орієнтація аркуша"), ("rotate", "Поворот сторінок"),
                  ("intent", "Тип документа"))
        self.choices = {k: Choice(box, i, _(text), self.paper_changed if k == "paper" else self.refresh)
                        for i, (k, text) in enumerate(labels, 2)}
        self.scales: dict[str, tk.IntVar] = {}
        self.adjust = ttk.Frame(box)
        self.adjust.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.adjust.columnconfigure(1, weight=1)

        ttk.Separator(box).grid(row=11, column=0, columnspan=2, sticky="ew", pady=10)
        ttk.Label(box, text=_("Назва файлу")).grid(row=12, column=0, sticky="w", padx=(0, 10), pady=3)
        self.name = ttk.Entry(box)
        # Слово окремо від шаблону: до Python 3.13 strftime не приймає кирилиці, якщо мова Windows не кирилична.
        self.name.insert(0, _("Скан") + datetime.now().strftime(" %Y-%m-%d %H-%M"))
        self.name.grid(row=12, column=1, sticky="ew", pady=3)
        ttk.Label(box, text=_("Папка")).grid(row=13, column=0, sticky="w", padx=(0, 10), pady=3)
        line = ttk.Frame(box)
        line.grid(row=13, column=1, sticky="ew", pady=3)
        line.columnconfigure(0, weight=1)
        self.where = ttk.Label(line, text=self._short(self.folder))
        self.where.grid(row=0, column=0, sticky="w")
        self.folder_btn = ttk.Button(line, text=_("Інша папка…"), command=self.pick_folder)
        self.folder_btn.grid(row=0, column=1)
        self.squeeze = tk.BooleanVar(value=window.get("squeeze", True))
        self.squeeze_box = ttk.Checkbutton(box, text=_("Одразу стиснути після сканування"), variable=self.squeeze)
        self.squeeze_box.grid(row=14, column=0, columnspan=2, sticky="w", pady=3)
        self.preview = tk.BooleanVar(value=window.get("preview", True))
        self.preview_box = ttk.Checkbutton(box, text=_("Переглянути сторінки перед збереженням (порядок, поворот)"),
                                           variable=self.preview)
        self.preview_box.grid(row=15, column=0, columnspan=2, sticky="w", pady=3)

        if on_pages:
            for w in box.grid_slaves():
                if 12 <= int(w.grid_info()["row"]) <= 15:
                    w.grid_remove()

        self.status = ttk.Label(box, text="", wraplength=430, justify="left")
        self.status.grid(row=16, column=0, columnspan=2, sticky="ew", pady=(8, 4))
        foot = ttk.Frame(box)
        foot.grid(row=17, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        foot.columnconfigure(0, weight=1)
        self.bar = ttk.Progressbar(foot)
        self.bar.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.run_btn = ttk.Button(foot, text=_("Сканувати"), command=self.run_or_stop, state="disabled")
        self.run_btn.grid(row=0, column=1)

        ScanDialog.opened.append(self)
        win.bind("<Destroy>", self.forget)
        self.poll()
        self.fill_devices()
        if device:
            self.connect()
        else:
            self.say(_("Додайте сканер: знайдіть його в мережі або введіть адресу вручну."))

    def forget(self, event) -> None:
        if event.widget is self.win and self in ScanDialog.opened:
            ScanDialog.opened.remove(self)

    # --- апарати

    def fill_devices(self) -> None:
        devices = self.config.devices
        self.device_box.configure(values=[f"{d.label} ({d.host})" if d.name and d.name != d.host else d.host
                                          for d in devices])
        current = self.config.device()
        if current:
            self.device_box.current(devices.index(current))
            self.config.current = current.host
        else:
            self.device_box.set("")
        self.lock(self.busy)

    def device(self) -> Device | None:
        i = self.device_box.current()
        return self.config.devices[i] if 0 <= i < len(self.config.devices) else None

    def remember(self) -> None:
        try:
            # Досканування іншим апаратом не змінює того, яким сканують зазвичай.
            save_config(replace(self.config, current=self.main_device) if self.on_pages else self.config)
        except OSError:
            pass

    def device_chosen(self) -> None:
        device = self.device()
        if not device or device.host == self.config.current and self.caps:
            return
        self.config.current = device.host
        self.saved = self.config.settings_for(device.host)
        if device.host not in self.config.settings:
            self.saved.landscape, self.saved.rotate = usual_feed(self.saved.paper)
        self.remember()
        self.connect()

    def put_device(self, device: Device, old: Device | None = None) -> None:
        devices = self.config.devices
        if old is not None and old in devices:
            i = devices.index(old)
            devices[i] = device
            if old.host != device.host and old.host in self.config.settings:
                self.config.settings[device.host] = self.config.settings.pop(old.host)
        else:
            same = next((d for d in devices if d.host == device.host), None)
            if same:
                devices[devices.index(same)] = device
            else:
                devices.append(device)
        self.config.current = device.host
        self.saved = self.config.settings_for(device.host)
        self.remember()
        self.fill_devices()
        self.connect()

    def add_device(self) -> None:
        DeviceEditor(self.win, None, lambda d: self.put_device(d), [d.host for d in self.config.devices])

    def edit_device(self) -> None:
        device = self.device()
        if device:
            DeviceEditor(self.win, device, lambda d: self.put_device(d, device),
                         [d.host for d in self.config.devices if d is not device])

    def remove_device(self) -> None:
        device = self.device()
        if not device or not messagebox.askyesno(
                _("Видалити сканер"), _("Прибрати «{name}» зі списку?").format(name=device.label), parent=self.win):
            return
        self.config.devices.remove(device)
        self.config.settings.pop(device.host, None)
        self.config.current = self.config.devices[0].host if self.config.devices else ""
        self.remember()
        self.caps = self.scanner = None
        self.fill_devices()
        self.run_btn.configure(state="disabled")
        if self.config.devices:
            self.device_chosen()
        else:
            self.say(_("Додайте сканер: знайдіть його в мережі або введіть адресу вручну."))

    def find_devices(self) -> None:
        def add(found: list[Device]) -> None:
            # Уже відомі апарати лишаються зі своєю назвою й параметрами.
            self.config.devices += [d for d in found if not any(x.host == d.host for x in self.config.devices)]
            self.config.current = found[-1].host
            self.caps = None
            self.fill_devices()
            self.device_chosen()
        FindDialog(self.win, [d.host for d in self.config.devices], add)

    @staticmethod
    def _short(path: Path) -> str:
        text = str(path)
        return text if len(text) <= 44 else "…" + text[-43:]

    def say(self, text: str) -> None:
        self.status.configure(text=text)

    def pick_folder(self) -> None:
        if d := filedialog.askdirectory(parent=self.win, title=_("Куди зберігати скани"), initialdir=self.folder):
            self.folder = Path(d)
            self.where.configure(text=self._short(self.folder))

    # --- під'єднання

    def connect(self) -> None:
        device = self.device()
        if self.busy or not device:
            return
        self.lock(True)
        self.caps = None
        self.run_btn.configure(state="disabled")
        self.say(_("Під'єднуюся до {name}…").format(name=device.label))
        known, self.known = self.known, None

        def work():
            if known and known.device == device:
                try:
                    self.events.put(("ready", device, known.scanner, known.caps, known.scanner.status()[1]))
                    return
                except Exception:       # noqa: BLE001 — зв'язок застарів: під'єднаємося наново
                    pass
            try:
                scanner = Scanner(device)
                self.events.put(("ready", device, scanner, scanner.capabilities(), scanner.status()[1]))
            except ScanError as e:
                self.events.put(("offline", str(e)))
            except Exception as e:
                self.events.put(("offline", _("несподівана помилка: {e}").format(e=e)))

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
            ttk.Label(self.adjust, text=_(label), width=20).grid(row=row, column=0, sticky="w")
            shown = ttk.Label(self.adjust, width=4, anchor="e", text=f"{var.get():+d}")
            scale = ttk.Scale(self.adjust, from_=low, to=high, value=var.get(),
                              command=lambda v, var=var, shown=shown: (var.set(round(float(v))),
                                                                       shown.configure(text=f"{var.get():+d}")))
            scale.grid(row=row, column=1, sticky="ew")
            self.sliders[key] = (scale, shown)
            shown.grid(row=row, column=2)
        if self.scales:
            ttk.Button(self.adjust, text=_("Типові значення"), command=self.reset_adjust
                       ).grid(row=len(self.scales), column=1, sticky="e", pady=(4, 0))
        self.refresh(initial=True)

    def reset_adjust(self) -> None:
        """Повертає повзунки до типових значень апарата: на VersaLink C7020 вони дали найкращий результат."""
        if not self.caps:
            return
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
            {k: f"{k} ({a:g} × {b:g} " + _("мм") + ")" for k, (a, b) in PAPERS.items()}, s.paper)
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
        for w in (self.connect_btn, self.name, self.folder_btn, self.squeeze_box, self.preview_box, *self.device_btns):
            w.configure(state=state)
        self.device_box.configure(state="disabled" if busy else "readonly")
        if not self.config.devices:
            self.connect_btn.configure(state="disabled")
            for b in self.device_btns[2:]:
                b.configure(state="disabled")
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
            self.run_btn.configure(state="disabled", text=_("Зупиняю…"))
            return
        stem = self.name.get().strip().removesuffix(".pdf").rstrip(". ")
        if not stem or any(c in stem for c in '<>:"/\\|?*'):
            self.say(_('Назва файлу порожня або містить заборонені символи') + ' < > : " / \\ | ? *')
            return
        settings, output = self.settings(), free_path(self.folder, stem)
        self.feeds[settings.paper] = (settings.landscape, settings.rotate)
        if not self.on_pages:
            self.config.settings[self.config.current] = settings
            self.config.window.update({"folder": str(self.folder), "squeeze": self.squeeze.get(), "feeds": self.feeds,
                                       "preview": self.preview.get()})
            self.remember()     # незбережені налаштування не привід не сканувати
        self.saved = settings
        self.used = Last(self.device(), replace(settings), self.scanner, self.caps)
        self.stop.clear()
        self.lock(True)
        self.run_btn.configure(text=_("Зупинити"), state="normal")
        self.say(_("Запускаю сканування…"))
        ahead = self.ahead = self.start_ahead() if self.squeeze.get() and not self.on_pages else None

        def scan(path: Path) -> ScanResult:
            return self.scanner.scan(settings, self.caps, path, lambda n: self.events.put(("page", n)), self.stop,
                                     ahead.add if ahead else None)

        def work():
            try:
                if self.on_pages:
                    with tempfile.TemporaryDirectory(prefix=PREFIX, ignore_cleanup_errors=True) as folder:
                        result = scan(Path(folder) / "more.pdf")
                        self.events.put(("more", result, result.path.read_bytes()))
                else:
                    self.events.put(("done", scan(output)))
            except ScanError as e:
                self.events.put(("failed", str(e)))
            except Exception as e:
                self.events.put(("failed", _("несподівана помилка: {e}").format(e=e)))

        threading.Thread(target=work, daemon=True).start()

    def poll(self) -> None:
        while True:
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "ready":
                device, scanner, caps, adf = data
                self.lock(False)
                if device is not self.device():
                    continue        # поки під'єднувалися, вибрали інший апарат
                self.scanner = scanner
                self.show_caps(caps)
                if not device.name:
                    device.name = caps.model
                    self.remember()
                    self.fill_devices()
                paper = {"ScannerAdfLoaded": _("У лотку автоподавача є папір."),
                         "ScannerAdfEmpty": _("Лоток автоподавача порожній.")}.get(adf, "")
                quick, self.quick = self.quick, False
                if str(self.run_btn["state"]) == "normal":
                    if quick:
                        self.run_or_stop()
                        continue
                    self.say(_("{model} готовий.").format(model=caps.model) + (" " + paper if paper else ""))
            elif kind == "offline":
                self.quick = False
                self.lock(False)
                self.run_btn.configure(state="disabled")
                self.say(data[0][0].upper() + data[0][1:])
            elif kind == "page":
                self.say(_("Отримано сторінок: {n}").format(n=data[0]))
            elif kind == "failed":
                self.give_up_ahead()
                self.lock(False)
                self.run_btn.configure(text=_("Сканувати"), state="normal")
                self.say(data[0][0].upper() + data[0][1:])
            elif kind == "more" and self.finish_more(*data):
                return
            elif kind == "done" and self.finish(data[0]):
                return
        self.win.after(100, self.poll)

    def finish(self, result: ScanResult) -> bool:
        """Передає скан головному вікну, за бажанням спершу показавши сторінки.

        Після попередження вікно лишається відкритим, а стискати не поспішаємо.
        """
        self.lock(False)
        self.run_btn.configure(text=_("Сканувати"), state="normal")
        squeeze, on_done, used = self.squeeze.get() and not result.warning, self.on_done, self.used
        ahead = self.ahead if squeeze else None
        if not squeeze:
            self.give_up_ahead()
        elif self.ahead:
            self.ahead.scanned(result.path, result.pages)
            self.ahead = None               # далі ним розпоряджається головне вікно
        if self.preview.get():
            PreviewDialog(self.win.master, result.path, lambda path, plan: on_done(path, squeeze, plan, used),
                          MorePages(used, ahead))
        else:
            on_done(result.path, squeeze, None, used)
        if result.warning:
            self.say(f"{result.path.name}: {result.warning}")
            return False
        self.win.destroy()
        return True

    def finish_more(self, result: ScanResult, data: bytes) -> bool:
        """Віддає дозаскановані сторінки перегляду. Після попередження вікно лишається, щоб його прочитали."""
        self.lock(False)
        self.run_btn.configure(text=_("Сканувати"), state="normal")
        if not result.warning:
            self.win.destroy()
        self.on_pages(data, self.used)
        if result.warning:
            self.say(result.warning[0].upper() + result.warning[1:])
        return not result.warning

    def give_up_ahead(self) -> None:
        if self.ahead:
            self.ahead = None
            self.drop_ahead()

    def close(self) -> None:
        if self.busy and str(self.run_btn["state"]) != "disabled":
            if not messagebox.askyesno(_("Триває сканування"), _("Зупинити сканування?"), parent=self.win):
                return
            self.stop.set()
            self.say(_("Зупиняю…"))
            return
        self.give_up_ahead()
        self.win.destroy()
