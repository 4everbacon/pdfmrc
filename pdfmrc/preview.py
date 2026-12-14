"""Перегляд скану перед збереженням: порядок сторінок, поворот, видалення."""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

import pymupdf
from PIL import Image, ImageTk

from .i18n import _

THUMB = 170          # px, довша сторона мініатюри
GAP = 14
LABEL = 22


class Pages:
    """Що користувач зробив зі сторінками: порядок, поворот, видалення. Файл не чіпає до apply."""

    def __init__(self, count: int, rotations: list[int]):
        self.order = list(range(count))
        self.turn = {i: 0 for i in range(count)}          # додатковий поворот за годинниковою
        self.base = rotations

    def rotate(self, items: list[int], degrees: int) -> None:
        for i in items:
            self.turn[i] = (self.turn[i] + degrees) % 360

    def delete(self, items: list[int]) -> None:
        if len(set(items)) >= len(self.order):
            raise ValueError("cannot delete every page")
        self.order = [i for i in self.order if i not in items]

    def move(self, items: list[int], step: int) -> None:
        """Зсуває вибрані на одну позицію, зберігаючи їхній взаємний порядок."""
        chosen = set(items)
        order = self.order
        indices = [n for n, i in enumerate(order) if i in chosen]
        if not indices or (step < 0 and indices[0] == 0) or (step > 0 and indices[-1] == len(order) - 1):
            return
        for n in (indices if step < 0 else reversed(indices)):
            order[n], order[n + step] = order[n + step], order[n]

    def place(self, items: list[int], position: int) -> None:
        """Ставить вибрані сторінки перед сторінкою, що зараз на місці position."""
        chosen = [i for i in self.order if i in set(items)]
        before = len([i for i in self.order[:position] if i in set(items)])
        rest = [i for i in self.order if i not in set(items)]
        at = max(0, min(len(rest), position - before))
        self.order = rest[:at] + chosen + rest[at:]

    @property
    def changed(self) -> bool:
        return self.order != list(range(len(self.base))) or any(self.turn.values())

    def apply(self, doc: pymupdf.Document) -> None:
        for i in self.order:
            doc[i].set_rotation((self.base[i] + self.turn[i]) % 360)
        doc.select(self.order)


def save_pages(path: Path, pages: Pages) -> None:
    """Записує зміни поверх скану через тимчасовий файл, щоб не зіпсувати його при збої."""
    tmp = path.with_name(f".{path.stem}.preview.pdf")
    with pymupdf.open(path) as doc:
        pages.apply(doc)
        doc.save(tmp, garbage=3)
    os.replace(tmp, path)


class PreviewDialog:
    def __init__(self, parent, path: Path, on_close: Callable[[Path], None]):
        self.path, self.on_close = path, on_close
        self.doc = pymupdf.open(path)
        self.pages = Pages(len(self.doc), [p.rotation for p in self.doc])
        self.images: dict[int, Image.Image] = {}
        self.photos: dict[tuple[int, int], ImageTk.PhotoImage] = {}
        self.selected: list[int] = []
        self.anchor: int | None = None
        self.drag: tuple[int, int] | None = None

        win = self.win = tk.Toplevel(parent)
        win.title(_("Перегляд скану: {name}").format(name=path.name))
        win.geometry("900x640")
        win.minsize(560, 420)
        win.protocol("WM_DELETE_WINDOW", self.keep)
        box = ttk.Frame(win, padding=10)
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        tools = ttk.Frame(box)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.buttons = []
        for text, command in ((_("↺ Повернути ліворуч"), lambda: self.rotate(270)),
                              (_("↻ Повернути праворуч"), lambda: self.rotate(90)),
                              (_("← Раніше"), lambda: self.move(-1)), (_("Пізніше →"), lambda: self.move(1)),
                              (_("Видалити"), self.delete), (_("Збільшити"), self.zoom)):
            b = ttk.Button(tools, text=text, command=command)
            b.pack(side="left", padx=(0, 6))
            self.buttons.append(b)

        area = ttk.Frame(box)
        area.grid(row=1, column=0, sticky="nsew")
        area.columnconfigure(0, weight=1)
        area.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(area, background="#e8e8e8", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(area, command=self.canvas.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.bind("<Configure>", lambda e: self.draw())
        self.canvas.bind("<Button-1>", self.press)
        self.canvas.bind("<Control-Button-1>", lambda e: self.press(e, "toggle"))
        self.canvas.bind("<Shift-Button-1>", lambda e: self.press(e, "range"))
        self.canvas.bind("<B1-Motion>", self.motion)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<Double-Button-1>", lambda e: self.zoom())
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-e.delta // 120, "units"))
        for key, action in (("<Delete>", self.delete), ("<Control-Left>", lambda: self.move(-1)),
                            ("<Control-Right>", lambda: self.move(1)), ("<Control-r>", lambda: self.rotate(90)),
                            ("<Control-l>", lambda: self.rotate(270)), ("<Control-a>", self.select_all)):
            win.bind(key, lambda e, a=action: a())

        self.status = ttk.Label(box, text="", wraplength=860, justify="left")
        self.status.grid(row=2, column=0, sticky="ew", pady=(8, 4))
        foot = ttk.Frame(box)
        foot.grid(row=3, column=0, sticky="ew")
        foot.columnconfigure(0, weight=1)
        ttk.Label(foot, text=_("Перетягніть сторінку мишею, щоб змінити порядок. Ctrl і Shift виділяють кілька."),
                  foreground="#666").grid(row=0, column=0, sticky="w")
        ttk.Button(foot, text=_("Залишити як є"), command=self.keep).grid(row=0, column=1, padx=(0, 6))
        self.save_btn = ttk.Button(foot, text=_("Зберегти"), command=self.save)
        self.save_btn.grid(row=0, column=2)
        win.transient(parent)
        win.focus_set()
        self.update_status()

    # --- малювання

    def thumb(self, i: int) -> ImageTk.PhotoImage:
        if i not in self.images:
            page = self.doc[i]
            zoom = THUMB / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            self.images[i] = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        key = (i, self.pages.turn[i])
        if key not in self.photos:
            # PIL обертає проти годинникової, а поворот сторінки рахуємо за годинниковою.
            self.photos[key] = ImageTk.PhotoImage(self.images[i].rotate(-self.pages.turn[i], expand=True))
        return self.photos[key]

    def layout(self) -> tuple[int, int]:
        width = max(self.canvas.winfo_width(), THUMB + 2 * GAP)
        cols = max(1, (width - GAP) // (THUMB + GAP))
        return cols, THUMB + GAP + LABEL

    def cell(self, n: int) -> tuple[int, int]:
        cols, row_h = self.layout()
        return GAP + (n % cols) * (THUMB + GAP), GAP + (n // cols) * row_h

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        for n, i in enumerate(self.pages.order):
            x, y = self.cell(n)
            img = self.thumb(i)
            if i in self.selected:
                c.create_rectangle(x - 5, y - 5, x + THUMB + 5, y + THUMB + LABEL, fill="#cfe3ff", outline="#2f7de1",
                                   width=2)
            cx, cy = x + THUMB // 2, y + THUMB // 2
            c.create_rectangle(cx - img.width() // 2 - 1, cy - img.height() // 2 - 1, cx + img.width() // 2,
                               cy + img.height() // 2, outline="#999")
            c.create_image(cx, cy, image=img)
            c.create_text(cx, y + THUMB + 10, text=str(n + 1), font=("Segoe UI", 10))
        cols, row_h = self.layout()
        rows = (len(self.pages.order) + cols - 1) // cols
        c.configure(scrollregion=(0, 0, c.winfo_width(), GAP + rows * row_h))

    def position(self, event) -> int:
        """Номер місця в порядку під курсором; для перетягування може дорівнювати кількості сторінок."""
        cols, row_h = self.layout()
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        col = int(max(0, x - GAP / 2) // (THUMB + GAP))
        row = int(max(0, y - GAP / 2) // row_h)
        return min(len(self.pages.order), row * cols + min(col, cols - 1))

    def hit(self, event) -> int | None:
        n = self.position(event)
        return n if n < len(self.pages.order) else None

    # --- вибір і перетягування

    def press(self, event, mode: str = "one") -> None:
        n = self.hit(event)
        self.drag = None
        if n is None:
            if mode == "one":
                self.selected = []
            self.draw()
            self.update_status()
            return
        page = self.pages.order[n]
        if mode == "toggle":
            self.selected = [p for p in self.selected if p != page] if page in self.selected \
                else self.selected + [page]
            self.anchor = n
        elif mode == "range" and self.anchor is not None:
            a, b = sorted((self.anchor, n))
            self.selected = self.pages.order[a:b + 1]
        else:
            if page not in self.selected:
                self.selected = [page]
            self.anchor = n
            self.drag = (event.x, event.y)
        self.draw()
        self.update_status()

    def motion(self, event) -> None:
        if not self.drag or not self.selected:
            return
        if abs(event.x - self.drag[0]) + abs(event.y - self.drag[1]) < 8:
            return
        self.draw()
        n = self.position(event)
        cols, row_h = self.layout()
        x, y = self.cell(n) if n < len(self.pages.order) else self.cell(n - 1)
        if n >= len(self.pages.order):
            x += THUMB + GAP
        self.canvas.create_line(x - GAP // 2, y - 4, x - GAP // 2, y + THUMB + 4, fill="#2f7de1", width=4)

    def release(self, event) -> None:
        if self.drag and self.selected and abs(event.x - self.drag[0]) + abs(event.y - self.drag[1]) >= 8:
            self.pages.place(self.selected, self.position(event))
            self.after_change()
        self.drag = None

    def select_all(self) -> None:
        self.selected = list(self.pages.order)
        self.draw()
        self.update_status()

    # --- дії

    def after_change(self) -> None:
        self.draw()
        self.update_status()

    def need_selection(self) -> bool:
        if not self.selected:
            self.status.configure(text=_("Спершу виберіть сторінку: клацніть по ній."))
            return False
        return True

    def rotate(self, degrees: int) -> None:
        if self.need_selection():
            self.pages.rotate(self.selected, degrees)
            self.after_change()

    def move(self, step: int) -> None:
        if self.need_selection():
            self.pages.move(self.selected, step)
            self.after_change()

    def delete(self) -> None:
        if not self.need_selection():
            return
        if len(self.selected) >= len(self.pages.order):
            self.status.configure(text=_("Усі сторінки видалити не можна."))
            return
        self.pages.delete(self.selected)
        self.selected = []
        self.after_change()

    def zoom(self) -> None:
        if not self.need_selection():
            return
        i = self.selected[0]
        page = self.doc[i]
        top = tk.Toplevel(self.win)
        top.title(_("Сторінка {n}").format(n=self.pages.order.index(i) + 1))
        height = int(self.win.winfo_screenheight() * 0.85)
        side = max(page.rect.width, page.rect.height)
        zoom = height / side
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).rotate(-self.pages.turn[i], expand=True)
        photo = ImageTk.PhotoImage(img)
        label = ttk.Label(top, image=photo)
        label.image = photo
        label.pack()
        top.bind("<Escape>", lambda e: top.destroy())
        top.transient(self.win)

    def update_status(self) -> None:
        total = len(self.pages.order)
        text = _("Сторінок: {n}.").format(n=total)
        if self.selected:
            text += " " + _("Вибрано: {n}.").format(n=len(self.selected))
        removed = len(self.pages.base) - total
        if removed:
            text += " " + _("Буде видалено: {n}.").format(n=removed)
        self.status.configure(text=text)

    def keep(self) -> None:
        self.finish()

    def save(self) -> None:
        if self.pages.changed:
            try:
                self.doc.close()
                save_pages(self.path, self.pages)
            except (OSError, RuntimeError, ValueError) as e:
                messagebox.showerror(_("Помилка"), _("Не вдалося зберегти зміни: {e}").format(e=e), parent=self.win)
                self.doc = pymupdf.open(self.path)
                return
        self.finish()

    def finish(self) -> None:
        if not self.doc.is_closed:
            self.doc.close()
        self.win.destroy()
        self.on_close(self.path)
