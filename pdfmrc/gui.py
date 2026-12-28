"""Вікно pdfmrc для роботи без командного рядка."""

from __future__ import annotations

import multiprocessing
import os
import queue
import sys
import threading
import tkinter as tk
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import clipboard, filedrop, i18n, ocr, result_dialog, selfupdate, update_dialog, updates
from .ahead import Ahead, Plan
from .cli import format_percent, format_size
from .i18n import _
from .pipeline import SSIM_WARN, FileResult, Job, PdfMrcError, compress, default_jobs, init_worker, straightened_text
from .presets import PresetError, load_presets, make_params
from .report import write_report
from .scan_dialog import Last, ScanDialog
from .settings_dialog import SettingsDialog, link
from .update_dialog import UpdateDialog

HINTS = {
    "balanced": "рекомендовано: чіткий текст, 300 dpi",
    "small": "найменший файл, літери трохи зубчасті",
    "quality": "найбільший файл, 400 dpi",
}


KEY_V = 86          # код клавіші: з українською розкладкою <Control-v> не спрацьовує, бо літера інша


class Cancelled(Exception):
    pass


def collect(paths: list[str | Path]) -> list[Path]:
    """Розгортає папки у списки PDF і прибирає повтори та вже стиснуті файли з папок."""
    found: dict[Path, None] = {}
    for p in map(Path, paths):
        if p.is_dir():
            files = [f for f in sorted(p.iterdir())
                     if f.suffix.lower() == ".pdf" and not f.stem.endswith("_mrc")]
        else:
            files = [p] if p.suffix.lower() == ".pdf" else []
        for f in files:
            found[f.resolve()] = None
    return list(found)


def target_for(source: Path, folder: Path | None) -> Path:
    return (folder or source.parent) / f"{source.stem}_mrc.pdf"


DESKEW = "deskew"                              # ключ налаштування в app.json


def describe(result: FileResult) -> str:
    lines = [_("{name}: {pages} с., {seconds:.0f} с").format(name=result.source.name, pages=result.pages,
                                                             seconds=result.seconds)]
    if result.straightened:
        text = straightened_text(result)
        lines.append(text[0].upper() + text[1:])
    if result.worst_page:
        lines.append(_("Найнижчий SSIM: {ssim:.4f} (сторінка {page})").format(ssim=result.worst_ssim,
                                                                             page=result.worst_page))
        if result.worst_ssim < SSIM_WARN:
            lines.append(_("SSIM нижче {limit} на {n} с.; для щільного тексту це очікувано.").format(
                limit=SSIM_WARN, n=result.low_ssim_pages))
    return "\n".join(lines + [_("Увага: {warning}").format(warning=w) for w in result.warnings])


class App:
    update: updates.Release | None = None      # знайдена новіша версія, спільна для перебудованих вікон
    update_checked = False

    def __init__(self, root: tk.Tk, paths: list[str]):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.finished: list[Path] = []          # що стиснуто за останній запуск, для вікна «Готово»
        self.worker: threading.Thread | None = None
        self.ahead: Ahead | None = None         # скан, який стискається, поки його сканують і переглядають
        self.details: dict[str, str] = {}
        self.outputs: dict[str, Path] = {}
        self.folder: Path | None = None
        self.presets = load_presets()

        root.title(_("Стиснути PDF"))
        root.minsize(760, 480)
        root.protocol("WM_DELETE_WINDOW", self.close)
        box = self.box = ttk.Frame(root, padding=12)
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        bar = ttk.Frame(box)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.add_files_btn = ttk.Button(bar, text=_("Додати файли…"), command=self.pick_files)
        self.add_dir_btn = ttk.Button(bar, text=_("Додати папку…"), command=self.pick_dir)
        self.clear_btn = ttk.Button(bar, text=_("Очистити"), command=self.clear)
        for b in (self.add_files_btn, self.add_dir_btn, self.clear_btn):
            b.pack(side="left", padx=(0, 6))
        self.scan_btn = ttk.Button(bar, text=_("Сканувати…"), command=self.open_scan)
        self.scan_btn.pack(side="right")
        self.settings_btn = ttk.Button(bar, text="⚙", width=3, command=self.open_settings)
        self.settings_btn.pack(side="right", padx=(0, 6))
        self.update_bar = ttk.Frame(bar)
        self.update_bar.pack(side="right", padx=(0, 10))
        self.scan_dialog: ScanDialog | None = None
        self.scans: dict[str, Last] = {}        # файли зі сканера в списку: чим і як їх відскановано
        self.last_scan: Last | None = None      # скан серед стиснутого за останній запуск
        self.result: result_dialog.ResultDialog | None = None
        self.settings_dialog: SettingsDialog | None = None
        self.update_dialog: UpdateDialog | None = None

        table = ttk.Frame(box)
        table.grid(row=1, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("before", "after", "state"), height=8)
        for col, text, width, anchor in (("#0", "Файл", 330, "w"), ("before", "Було", 80, "e"),
                                         ("after", "Стало", 80, "e"), ("state", "Стан", 210, "w")):
            self.tree.heading(col, text=_(text), anchor=anchor)
            self.tree.column(col, width=width, anchor=anchor, stretch=col in ("#0", "state"))
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<<TreeviewSelect>>", self.show_details)
        self.tree.bind("<Double-1>", self.open_result)

        self.info = tk.Text(box, height=5, wrap="word", relief="flat", font="TkDefaultFont",
                            background=ttk.Style().lookup("TFrame", "background"), state="disabled")
        self.info.grid(row=2, column=0, sticky="ew", pady=8)

        opts = ttk.Frame(box)
        opts.grid(row=3, column=0, sticky="ew")
        opts.columnconfigure(1, weight=1)
        ttk.Label(opts, text=_("Профіль:")).grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.preset = ttk.Combobox(opts, state="readonly", width=50, values=[
            f"{n} ({_(HINTS[n])})" if n in HINTS else n for n in self.presets])
        names = list(self.presets)
        self.preset.current(names.index("balanced") if "balanced" in names else 0)
        self.preset.grid(row=0, column=1, sticky="w", columnspan=2)
        ttk.Label(opts, text=_("Зберегти:")).grid(row=1, column=0, sticky="w", padx=(0, 8), pady=6)
        self.where = ttk.Label(opts, text=_("поруч з оригіналом, з додатком _mrc у назві"))
        self.where.grid(row=1, column=1, sticky="w")
        self.where_btn = ttk.Button(opts, text=_("Інша папка…"), command=self.pick_out)
        self.where_btn.grid(row=1, column=2, sticky="e")
        self.report = tk.BooleanVar(value=False)
        self.report_box = ttk.Checkbutton(opts, text=_("Створити звіт-порівняння з оригіналом (HTML)"),
                                          variable=self.report)
        self.report_box.grid(row=3, column=0, columnspan=3, sticky="w")
        self.deskew = tk.BooleanVar(value=bool(i18n.app_settings().get(DESKEW, True)))
        self.deskew_box = ttk.Checkbutton(opts, text=_("Вирівнювати криво відскановані сторінки"),
                                          variable=self.deskew, command=lambda: SettingsDialog.remember(
                                              DESKEW, self.deskew.get()))
        self.deskew_box.grid(row=2, column=0, columnspan=3, sticky="w")

        foot = ttk.Frame(box)
        foot.grid(row=4, column=0, sticky="ew", pady=(10, 0))
        foot.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(foot)
        self.progress.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.open_btn = ttk.Button(foot, text=_("Відкрити папку"), command=self.open_folder, state="disabled")
        self.open_btn.grid(row=0, column=1, padx=(0, 6))
        self.copy_btn = ttk.Button(foot, text=_("Копіювати для листа"), command=self.copy_files)
        self.copy_btn.grid(row=0, column=2, padx=(0, 6))
        self.run_btn = ttk.Button(foot, text=_("Стиснути"), command=self.run_or_stop)
        self.run_btn.grid(row=0, column=3)

        self.add(paths)
        root.bind("<Control-KeyPress>", self.on_ctrl_key)
        if not hasattr(root, "dropped_files"):         # вікно те саме й після зміни мови
            root.dropped_files = queue.Queue()
            root.update_idletasks()
            filedrop.accept(result_dialog.owner_of(root), root.dropped_files.put)
        if App.update:
            self.show_update(App.update)
        elif not App.update_checked and updates.due():
            App.update_checked = True
            threading.Thread(target=self.check_update, daemon=True).start()
        self.root.after(100, self.poll)

    # --- налаштування й оновлення

    def open_settings(self) -> None:
        if self.settings_dialog and self.settings_dialog.win.winfo_exists():
            self.settings_dialog.win.lift()
        else:
            self.settings_dialog = SettingsDialog(self.root, self.change_language, self.open_update)

    def check_update(self) -> None:
        try:
            release = updates.check()
        except updates.UpdateError:
            return          # без мережі чи GitHub просто мовчимо: перевіримо наступного разу
        if release:
            self.events.put(("update", release))

    def show_update(self, release: updates.Release) -> None:
        App.update = release
        for w in self.update_bar.winfo_children():
            w.destroy()
        label = link(self.update_bar, _("Доступна версія {version}").format(version=release.version), release.url)
        label.unbind("<Button-1>")
        label.bind("<Button-1>", lambda e: self.open_update(release))
        label.pack(side="left")

    def open_update(self, release: updates.Release) -> None:
        if self.update_dialog and self.update_dialog.win.winfo_exists():
            self.update_dialog.win.lift()
        else:
            self.update_dialog = UpdateDialog(self.root, release, self.can_restart, self.restart_for_update)

    def can_restart(self) -> bool:
        if self.worker or self.ahead or any(d.busy for d in ScanDialog.opened):
            messagebox.showinfo(_("Оновлення pdfmrc"), _("Дочекайтеся кінця стискання чи сканування, тоді "
                                                         "оновіть програму."))
            return False
        return True

    def restart_for_update(self) -> None:
        """Нова версія чекає, поки ця закриється, і лише тоді замінює папку."""
        self.closed = True
        self.root.destroy()

    # --- список файлів

    def add(self, paths) -> None:
        for f in collect(paths):
            if not self.tree.exists(str(f)) and f.is_file():
                self.tree.insert("", "end", iid=str(f), text=f.name,
                                 values=(format_size(f.stat().st_size), "", _("очікує")))
        if not self.details:
            self.say(_("Оберіть файли й натисніть «Стиснути». Оригінали не змінюються.")
                     if self.tree.get_children() else _("Перетягніть сюди PDF-файли або папку, вставте їх через Ctrl+V чи натисніть «Додати файли…»."))

    def on_ctrl_key(self, event) -> str | None:
        if event.keycode != KEY_V:
            return None
        self.paste()
        return "break"

    def paste(self) -> None:
        """Ctrl+V: файли чи папки, скопійовані в Провіднику."""
        try:
            self.receive(clipboard.copied_files())
        except OSError as e:
            messagebox.showerror(_("Помилка"), _("Не вдалося вставити: {e}").format(e=e))

    def receive(self, paths: list[Path]) -> None:
        """Файли, які перетягнули у вікно або вставили з буфера."""
        if self.worker:
            self.say(_("Триває стискання. Додайте файли, коли воно завершиться."))
            return
        files = collect(paths)
        if not files:
            self.say(_("Тут немає PDF-файлів. Скопіюйте файл у Провіднику (Ctrl+C) або перетягніть його сюди."))
            return
        self.add(files)
        items = [str(f) for f in files if self.tree.exists(str(f))]
        if items:
            self.tree.see(items[-1])
        self.say(_("Додано файлів: {n}. Натисніть «Стиснути».").format(n=len(items)))

    def change_language(self, code: str) -> bool:
        if code == i18n.current():
            return True
        if self.worker or self.ahead or ScanDialog.opened:
            messagebox.showinfo(_("Мова"), _("Мову можна змінити, коли нічого не стискається й вікно сканування "
                                             "закрите."))
            return False
        try:
            i18n.save_language(code)
        except OSError:
            pass
        i18n.set_language(code)
        # Перебудовуємо вікно новою мовою, список файлів лишається.
        files = [i for i in self.tree.get_children() if i not in self.outputs]
        folder = self.folder
        self.closed = True
        if self.result:
            self.result.close()         # його кнопки ведуть до старого вікна
        self.box.destroy()
        app = App(self.root, files)
        if folder:
            app.folder = folder
            app.where.configure(text=str(folder))
        return True

    def pick_files(self) -> None:
        self.add(filedialog.askopenfilenames(title=_("Оберіть PDF"), filetypes=[("PDF", "*.pdf")]))

    def pick_dir(self) -> None:
        if d := filedialog.askdirectory(title=_("Папка зі сканами")):
            self.add([d])

    def open_scan(self, last: Last | None = None, quick: bool = False) -> None:
        """last — почати з параметрів цього скану, quick — одразу й сканувати."""
        if self.scan_dialog and self.scan_dialog.win.winfo_exists():
            if self.scan_dialog.busy or not quick:
                self.scan_dialog.win.lift()
                return
            self.scan_dialog.close()
        self.scan_dialog = ScanDialog(self.root, self.scanned, self.start_ahead, self.drop_ahead, last, quick)

    def offer(self, paths: list[Path], title: str, last: Last | None) -> None:
        """Вікно «Готово»; після скану воно пропонує й наступний."""
        again = (lambda quick: self.open_scan(last, quick)) if last else None
        self.result = result_dialog.ResultDialog(self.root, paths, title, again, last.describe() if last else "")

    def start_ahead(self) -> Ahead | None:
        """Сканування починається: сторінки стискатимуться у фоні, щойно надходитимуть."""
        if self.worker or self.ahead:
            return None                     # ядра й пам'ять зайняті; цей файл стиснеться після перегляду
        try:
            try:
                engine = ocr.resolve(ocr.chosen_engine()) if ocr.layer_enabled() else None
            except ocr.OcrUnavailable:
                engine = None               # про це запитаємо перед самим стисканням
            self.ahead = Ahead(self.make_job(engine))
        except Exception:       # noqa: BLE001 — виграш у часі не вартий помилки: стиснемо після перегляду
            self.ahead = None
        return self.ahead

    def drop_ahead(self) -> None:
        if self.ahead:
            self.ahead.close()
            self.ahead = None

    def make_job(self, engine: str | None) -> Job:
        params = make_params(self.presets[list(self.presets)[self.preset.current()]])
        return Job(params, ocr=engine, deskew=self.deskew.get())

    def scanned(self, path: Path, squeeze: bool, plan: Plan | None = None, last: Last | None = None) -> None:
        if self.ahead and self.ahead.path == path.resolve():
            self.ahead.reviewed(plan)
        self.add([path])
        if last:
            self.scans[str(path.resolve())] = last
        if squeeze and not self.worker:
            self.run_or_stop()
        elif result_dialog.enabled():
            # Без стискання файл уже готовий: одразу пропонуємо скопіювати його в лист чи зберегти.
            self.offer([path], _("Скан готовий"), last)

    def pick_out(self) -> None:
        if d := filedialog.askdirectory(title=_("Куди зберігати результати")):
            self.folder = Path(d)
            self.where.configure(text=str(self.folder))

    def clear(self) -> None:
        if self.ahead and self.ahead.plan is not None:      # ще не переглянутий скан до списку не потрапив
            self.drop_ahead()
        self.tree.delete(*self.tree.get_children())
        self.details.clear()
        self.outputs.clear()
        self.open_btn.configure(state="disabled")
        self.progress.configure(value=0)
        self.add([])

    def say(self, text: str) -> None:
        self.info.configure(state="normal")
        self.info.delete("1.0", "end")
        self.info.insert("1.0", text)
        self.info.configure(state="disabled")

    def show_details(self, _event=None) -> None:
        if (sel := self.tree.selection()) and sel[0] in self.details:
            self.say(self.details[sel[0]])

    def open_result(self, event) -> None:
        if (out := self.outputs.get(self.tree.identify_row(event.y))) and out.exists():
            os.startfile(out)

    def chosen_files(self) -> list[Path]:
        """Вибрані в списку файли (стиснуті, якщо вже готові); без вибору — усі результати."""
        items = self.tree.selection() or tuple(self.outputs)
        return [p for p in (self.outputs.get(i, Path(i)) for i in items) if p.exists()]

    def copy_files(self) -> None:
        files = self.chosen_files()
        if not files:
            self.say(_("Виберіть у списку файл, який треба вкласти в лист."))
            return
        try:
            clipboard.copy_files(files, owner=result_dialog.owner_of(self.root))
        except OSError as e:
            messagebox.showerror(_("Помилка"), _("Не вдалося скопіювати: {e}").format(e=e))
            return
        self.say(_("Скопійовано файлів: {n}. Відкрийте лист і натисніть Ctrl+V.").format(n=len(files)))

    def open_folder(self) -> None:
        if self.outputs:
            os.startfile(list(self.outputs.values())[-1].parent)

    # --- обробка

    def run_or_stop(self) -> None:
        if self.worker:
            self.stop.set()
            self.run_btn.configure(state="disabled", text=_("Зупиняю…"))
            return
        items = [(i, Path(i), target_for(Path(i), self.folder))
                 for i in self.tree.get_children() if i not in self.outputs]
        if not items:
            self.say(_("Немає файлів для стискання. Додайте PDF або натисніть «Очистити», щоб почати спочатку."))
            return
        targets = [t for _i, _s, t in items]
        if len(set(targets)) < len(targets):
            messagebox.showerror(_("Однакові назви"), _("У списку є файли з однаковою назвою з різних папок. "
                                                        "Збережіть поруч з оригіналами або стискайте їх окремо."))
            return
        if existing := [t.name for t in targets if t.exists()]:
            names = "\n".join(existing[:8]) + ("\n…" if len(existing) > 8 else "")
            if not messagebox.askyesno(_("Файли вже існують"), _("Перезаписати попередні результати?") + f"\n\n{names}"):
                return
        engine = None
        if ocr.layer_enabled():
            try:
                engine = ocr.resolve(ocr.chosen_engine())
            except ocr.OcrUnavailable as e:
                if not messagebox.askyesno(_("Текстовий шар"), _("Не вийде додати текстовий шар: {e}\n\n"
                                                                 "Стиснути без нього?").format(e=e)):
                    return
        try:
            job = self.make_job(engine)
        except PresetError as e:
            messagebox.showerror(_("Профіль"), str(e))
            return
        ahead = None
        if self.ahead and self.ahead.plan is not None:
            ahead, self.ahead = self.ahead, None
        self.stop.clear()
        self.finished, self.last_scan = [], None
        self.lock(True)
        self.progress.configure(maximum=len(items), value=0)
        self.worker = threading.Thread(target=self.work, args=(items, job, self.report.get(), ahead), daemon=True)
        self.worker.start()

    def lock(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for b in (self.add_files_btn, self.add_dir_btn, self.clear_btn, self.where_btn, self.report_box,
                  self.deskew_box):
            b.configure(state=state)
        self.preset.configure(state="disabled" if busy else "readonly")
        self.run_btn.configure(state="normal", text=_("Зупинити") if busy else _("Стиснути"))

    def work(self, items, job: Job, report: bool, ahead: Ahead | None = None) -> None:
        """Працює в окремому потоці, тому з вікном спілкується лише через чергу."""
        put = self.events.put
        try:
            with ProcessPoolExecutor(default_jobs(), initializer=init_worker) as pool:
                for n, (item, src, dst) in enumerate(items):
                    if self.stop.is_set():
                        break

                    def tick(done: int, total: int) -> None:
                        if self.stop.is_set():
                            raise Cancelled
                        put(("page", item, n, done, total))

                    put(("page", item, n, 0, 1))
                    try:
                        result = None
                        if ahead and ahead.fits(src, job):
                            try:
                                result = compress(src, dst, job, ahead.pool, tick, ahead.ready())
                            except (Cancelled, PdfMrcError):
                                raise
                            except Exception:       # noqa: BLE001 — фонова робота зламалася: рахуємо заново
                                pass
                        result = result or compress(src, dst, job, pool, tick)
                        put(("done", item, result))
                        if report:
                            write_report(result, dst.with_suffix(".report.html"))
                    except Cancelled:
                        put(("state", item, _("зупинено"), ""))
                    except Exception as e:
                        put(("state", item, _("помилка"), f"{src.name}: {e}"))
        except Exception as e:
            put(("fatal", str(e)))
        finally:
            if ahead:
                ahead.close()
            put(("end",))

    def poll(self) -> None:
        if getattr(self, "closed", False):
            return
        while not self.root.dropped_files.empty():
            self.receive(self.root.dropped_files.get_nowait())
        while True:
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "page":
                item, n, done, total = data
                self.progress.configure(value=n + done / max(total, 1))
                self.tree.set(item, "state", _("сторінка {done} з {total}").format(done=done, total=total)
                              if done else _("починаю…"))
                self.tree.see(item)
            elif kind == "done":
                item, r = data
                self.outputs[item] = r.output
                self.finished.append(r.output)
                self.last_scan = self.scans.get(item, self.last_scan)
                self.details[item] = describe(r)
                self.tree.set(item, "after", format_size(r.size_after))
                change = format_percent(r.size_before, r.size_after)
                self.tree.set(item, "state", _("готово, {change}").format(change=change)
                              + (_(", є зауваження") if r.warnings else ""))
                self.say(self.details[item])
                self.open_btn.configure(state="normal")
            elif kind == "state":
                item, state, text = data
                self.tree.set(item, "state", state)
                if text:
                    self.details[item] = text
                    self.say(text)
            elif kind == "update":
                self.show_update(data[0])
            elif kind == "fatal":
                messagebox.showerror(_("Помилка"), data[0])
            elif kind == "end":
                self.worker = None
                self.lock(False)
                if not self.stop.is_set():
                    self.progress.configure(value=self.progress.cget("maximum"))
                    if self.finished and result_dialog.enabled():
                        self.offer(self.finished, _("Стискання завершено"), self.last_scan)
        self.root.after(100, self.poll)

    def close(self) -> None:
        if busy := next((d for d in ScanDialog.opened if d.busy), None):
            busy.win.lift()
            busy.close()
            return
        if self.worker:
            if not messagebox.askyesno(_("Стискання триває"), _("Зупинити й закрити програму?")):
                return
            self.stop.set()
            self.root.withdraw()
            if self.worker:
                self.worker.join(timeout=30)
        self.drop_ahead()
        self.root.destroy()


def main() -> None:
    multiprocessing.freeze_support()
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    i18n.init()
    args = sys.argv[1:]
    if update_dialog.handle_argv(args):
        return
    if selfupdate.UPDATED in args:
        args.remove(selfupdate.UPDATED)
        selfupdate.cleanup()
    root = tk.Tk()
    try:
        App(root, args)
    except PresetError as e:
        root.withdraw()
        messagebox.showerror(_("Помилка у presets.toml"), str(e))
        return
    root.mainloop()


if __name__ == "__main__":
    main()
