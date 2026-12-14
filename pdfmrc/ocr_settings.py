"""Розділ «Розпізнавання тексту» у вікні налаштувань: текстовий шар, вибір рушія, встановлення мов і моделей."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import i18n, ocr, updates
from .i18n import _

HINT = "#666"


def engine_titles() -> dict[str, str]:
    return {"auto": _("Автоматично"), "windows": "Windows", "rapid": "RapidOCR", "tesseract": "Tesseract"}


class OcrSettings:
    """Рамка з налаштуваннями розпізнавання; parent — вікно налаштувань."""

    def __init__(self, parent: tk.Misc):
        self.events: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.downloading = False
        frame = self.frame = ttk.Frame(parent)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text=_("Розпізнавання тексту"), font=("TkDefaultFont", 9, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w")
        self.layer = tk.BooleanVar(value=ocr.layer_enabled())
        ttk.Checkbutton(frame, text=_("Додавати до стиснутих PDF невидимий текст, щоб у них працював пошук і "
                                      "копіювання"), variable=self.layer,
                        command=lambda: self.remember(ocr.SETTING_LAYER, self.layer.get())).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        ttk.Label(frame, text=_("Засіб розпізнавання:")).grid(row=2, column=0, sticky="w", pady=(8, 0), padx=(0, 10))
        titles = engine_titles()
        self.engine = ttk.Combobox(frame, state="readonly", width=16, values=list(titles.values()))
        self.engine.current(list(titles).index(ocr.chosen_engine()))
        self.engine.bind("<<ComboboxSelected>>", lambda e: self.engine_chosen())
        self.engine.grid(row=2, column=1, sticky="w", pady=(8, 0))
        self.auto_note = ttk.Label(frame, text="", foreground=HINT)
        self.auto_note.grid(row=3, column=0, columnspan=3, sticky="w")

        rows = ttk.Frame(frame)
        rows.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        rows.columnconfigure(1, weight=1)
        self.rows = rows
        self.windows_row = self.engine_row(0, "Windows")
        self.rapid_row = self.engine_row(2, "RapidOCR")
        self.tesseract_row = self.engine_row(4, "Tesseract")
        self.refresh()

    def engine_row(self, row: int, title: str) -> tuple[ttk.Label, ttk.Frame]:
        ttk.Label(self.rows, text=title + ":").grid(row=row, column=0, sticky="nw", padx=(0, 10), pady=(4, 0))
        status = ttk.Label(self.rows, text="", wraplength=380, justify="left")
        status.grid(row=row, column=1, sticky="w", pady=(4, 0))
        actions = ttk.Frame(self.rows)
        actions.grid(row=row + 1, column=1, sticky="w")
        return status, actions

    @staticmethod
    def remember(key: str, value) -> None:
        try:
            i18n.save_app_setting(key, value)
        except OSError:
            pass

    def engine_chosen(self) -> None:
        self.remember(ocr.SETTING_ENGINE, list(engine_titles())[self.engine.current()])
        self.refresh()

    @staticmethod
    def clear(frame: ttk.Frame) -> None:
        for w in frame.winfo_children():
            w.destroy()

    def refresh(self) -> None:
        titles = engine_titles()
        try:
            picked = ocr.resolve("auto")
            self.auto_note.configure(text=_("Автоматично зараз: {name}.").format(name=titles[picked]))
        except ocr.OcrUnavailable:
            self.auto_note.configure(text=_("Зараз немає жодного готового засобу розпізнавання."))

        status, actions = self.windows_row
        self.clear(actions)
        langs = ocr.windows_languages()
        if ocr.windows_has_ukrainian():
            status.configure(text=_("готово, з українською мовою. Швидко: менше секунди на сторінку."))
        elif langs:
            status.configure(text=_("без української (є: {langs}), тож читає гірше. Українську можна додати "
                                    "один раз командою в PowerShell від імені адміністратора, потім "
                                    "перезапустіть pdfmrc:").format(langs=", ".join(langs)))
            ttk.Button(actions, text=_("Копіювати команду"), command=self.copy_command).pack(side="left")
        else:
            status.configure(text=_("недоступне на цьому комп'ютері."))

        status, actions = self.rapid_row
        self.clear(actions)
        if not ocr.rapid_installed():
            status.configure(text=_("є лише в повній збірці програми (архів із «-full» у назві). Читає "
                                    "українську краще, ніж Windows без мовного пакета, і не потребує прав "
                                    "адміністратора."))
            link = ttk.Label(actions, text=_("Сторінка завантаження"), foreground="#0a58ca", cursor="hand2",
                             font=("TkDefaultFont", 9, "underline"))
            link.bind("<Button-1>", lambda e: webbrowser.open(updates.RELEASES))
            link.pack(side="left")
        elif self.downloading:
            ttk.Button(actions, text=_("Скасувати"), command=self.stop.set).pack(side="left")
        elif ocr.model_ready():
            status.configure(text=_("готово. Точніший, але повільний: 5–20 секунд на сторінку."))
        else:
            status.configure(text=_("потрібна модель для української (≈8 МБ)."))
            ttk.Button(actions, text=_("Завантажити модель"), command=self.download).pack(side="left")
            ttk.Button(actions, text=_("Встановити з файлу…"), command=self.from_file).pack(side="left", padx=(6, 0))

        status, actions = self.tesseract_row
        self.clear(actions)
        status.configure(text=_("знайдено: {path}").format(path=ocr.find_tesseract()) if ocr.find_tesseract()
                         else _("не встановлено (необов'язково)."))

    def copy_command(self) -> None:
        self.frame.clipboard_clear()
        self.frame.clipboard_append(ocr.WINDOWS_LANGUAGE_COMMAND)
        messagebox.showinfo(
            _("Команду скопійовано"),
            _("Відкрийте меню «Пуск», знайдіть PowerShell, клацніть правою кнопкою → «Запуск від імені "
              "адміністратора», вставте команду (Ctrl+V) і натисніть Enter. Коли завершиться, перезапустіть "
              "pdfmrc.\n\n{command}").format(command=ocr.WINDOWS_LANGUAGE_COMMAND), parent=self.frame)

    def from_file(self) -> None:
        name = filedialog.askopenfilename(parent=self.frame, title=_("Файл моделі {name}").format(name=ocr.MODEL_NAME),
                                          filetypes=[(_("Модель ONNX"), "*.onnx"), (_("Усі файли"), "*.*")])
        if not name:
            return
        try:
            ocr.install_model(Path(name))
        except (ocr.OcrUnavailable, OSError) as e:
            messagebox.showerror(_("Модель"), str(e), parent=self.frame)
        self.refresh()

    def download(self) -> None:
        self.stop.clear()
        self.downloading = True
        self.rapid_row[0].configure(text=_("Завантажую…"))
        self.refresh()

        def work():
            try:
                ocr.download_model(lambda done, total: self.events.put(("progress", (done, total))), self.stop)
                self.events.put(("done", None))
            except ocr.Cancelled:
                self.events.put(("done", _("скасовано")))
            except (ocr.OcrUnavailable, OSError) as e:
                self.events.put(("done", str(e)))

        threading.Thread(target=work, daemon=True).start()
        self.poll()

    def poll(self) -> None:
        if not self.frame.winfo_exists():
            return
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "progress":
                    done, total = data
                    self.rapid_row[0].configure(text=_("Завантажую… {done} з {total} МБ").format(
                        done=f"{done / 1e6:.1f}", total=f"{total / 1e6:.1f}"))
                else:
                    self.downloading = False
                    self.refresh()
                    if data:
                        self.rapid_row[0].configure(text=_("Не вдалося: {e}. Можна завантажити файл {name} "
                                                           "на іншому комп'ютері й встановити з файлу.").format(
                            e=data, name=ocr.MODEL_NAME))
                    return
        except queue.Empty:
            pass
        self.frame.after(100, self.poll)

    def close(self) -> None:
        self.stop.set()
