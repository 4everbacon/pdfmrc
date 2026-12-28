"""Перегляд скану перед збереженням: порядок сторінок, поворот, видалення.

Два режими: сітка мініатюр і стрічка (великі сторінки на весь екран, поруч колонка мініатюр).
У мініатюрах сторінки перетягуються мишею, а решта плавно розходиться, звільняючи місце.
"""

from __future__ import annotations

import os
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

import pymupdf
from PIL import Image, ImageTk

from .i18n import _

GRID_THUMB = 170      # px, довша сторона мініатюри в сітці
SIDE_THUMB = 120      # px, у колонці поруч зі стрічкою
GAP = 14
LABEL = 22
DRAG_START = 8        # px, з якого зсуву натискання стає перетягуванням
STEP_MS = 15          # крок анімації
EASE = 0.3            # яку частку відстані проходить мініатюра за крок
SELECTED_FILL, SELECTED_LINE, CURRENT_LINE = "#cfe3ff", "#2f7de1", "#f0a020"
# Віртуальні коди клавіш Windows: працюють за будь-якої розкладки, і українська Ctrl+Ф теж буде Ctrl+A.
KEY_A, KEY_L, KEY_R = 65, 76, 82


def work_area(widget: tk.Misc | None = None) -> tuple[int, int, int, int] | None:
    """Робоча область (без панелі завдань) монітора, де стоїть вікно: left, top, right, bottom. Не Windows — None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    user32 = ctypes.windll.user32
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetParent.restype = wintypes.HWND
    user32.GetParent.argtypes = [wintypes.HWND]
    try:
        hwnd = user32.GetParent(widget.winfo_id()) if widget is not None else None
        monitor = user32.MonitorFromWindow(hwnd, 2)    # MONITOR_DEFAULTTONEAREST
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
    except (OSError, AttributeError):
        return None
    rc = info.rcWork
    return rc.left, rc.top, rc.right, rc.bottom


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

    def extend(self, rotations: list[int]) -> list[int]:
        """Нові сторінки в кінці файлу стають останніми. Повертає їхні номери."""
        new = list(range(len(self.base), len(self.base) + len(rotations)))
        self.base = self.base + rotations
        self.order = self.order + new
        self.turn.update(dict.fromkeys(new, 0))
        return new

    def place(self, items: list[int], position: int) -> None:
        """Ставить вибрані сторінки перед сторінкою, що зараз на місці position."""
        self.order = insert_at(self.order, items, position)

    @property
    def changed(self) -> bool:
        return self.order != list(range(len(self.base))) or any(self.turn.values())

    def apply(self, doc: pymupdf.Document) -> None:
        for i in self.order:
            doc[i].set_rotation((self.base[i] + self.turn[i]) % 360)
        doc.select(self.order)


def insert_at(order: list[int], items: list[int], position: int) -> list[int]:
    """Порядок, у якому items (у своєму взаємному порядку) стоять перед місцем position поточного порядку."""
    chosen = set(items)
    moving = [i for i in order if i in chosen]
    before = len([i for i in order[:position] if i in chosen])
    rest = [i for i in order if i not in chosen]
    at = max(0, min(len(rest), position - before))
    return rest[:at] + moving + rest[at:]


def save_pages(path: Path, pages: Pages) -> None:
    """Записує зміни поверх скану через тимчасовий файл, щоб не зіпсувати його при збої."""
    tmp = path.with_name(f".{path.stem}.preview.pdf")
    with pymupdf.open(path) as doc:
        pages.apply(doc)
        doc.save(tmp, garbage=3)
    os.replace(tmp, path)


def append_pages(path: Path, data: bytes) -> list[int]:
    """Дописує сторінки PDF data в кінець скану через тимчасовий файл. Повертає їхні повороти."""
    tmp = path.with_name(f".{path.stem}.preview.pdf")
    with pymupdf.open(path) as doc, pymupdf.open(stream=data, filetype="pdf") as more:
        doc.insert_pdf(more)
        doc.save(tmp, garbage=3)
        rotations = [p.rotation for p in more]
    os.replace(tmp, path)
    return rotations


class ThumbGrid:
    """Мініатюри на Canvas: вибір і перетягування з анімацією. Стан сторінок тримає PreviewDialog."""

    def __init__(self, parent, owner: "PreviewDialog", size: int, columns: int | None = None):
        self.owner, self.size, self.columns = owner, size, columns
        self.frame = ttk.Frame(parent)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)
        width = (size + 2 * GAP + 4) if columns == 1 else 400
        c = self.canvas = tk.Canvas(self.frame, background="#e8e8e8", highlightthickness=0, width=width)
        c.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(self.frame, command=c.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        c.configure(yscrollcommand=scroll.set)
        self.pos: dict[int, list[float]] = {}         # сторінка: верхній лівий кут зараз
        self.target: dict[int, tuple[float, float]] = {}
        self.ticking = False
        self.width_seen = 0
        self.press_at: tuple[float, float] | None = None
        self.press_page: int | None = None
        self.collapse = False                        # клік по вже вибраній: лишити одну, якщо не тягнули
        self.drag: dict | None = None
        self.scroll_job = None
        c.bind("<Configure>", self.resized)
        c.bind("<Button-1>", lambda e: self.press(e, "one"))
        c.bind("<Control-Button-1>", lambda e: self.press(e, "toggle"))
        c.bind("<Shift-Button-1>", lambda e: self.press(e, "range"))
        c.bind("<B1-Motion>", self.motion)
        c.bind("<ButtonRelease-1>", self.release)
        c.bind("<Double-Button-1>", self.double)
        c.bind("<MouseWheel>", lambda e: c.yview_scroll(-e.delta // 120, "units"))

    # --- розкладка

    @property
    def cell_w(self) -> int:
        return self.size + GAP

    @property
    def row_h(self) -> int:
        return self.size + GAP + LABEL

    def cols(self) -> int:
        if self.columns:
            return self.columns
        return max(1, (max(self.canvas.winfo_width(), self.cell_w + GAP) - GAP) // self.cell_w)

    def cell(self, n: int) -> tuple[float, float]:
        cols = self.cols()
        return GAP + (n % cols) * self.cell_w, GAP + (n // cols) * self.row_h

    def point(self, event) -> tuple[float, float]:
        return self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

    def hit(self, x: float, y: float) -> int | None:
        cols = self.cols()
        col, row = int((x - GAP / 2) // self.cell_w), int((y - GAP / 2) // self.row_h)
        if x < 0 or y < 0 or col >= cols:
            return None
        n = row * cols + col
        return n if n < len(self.owner.pages.order) else None

    def slot(self, x: float, y: float, count: int) -> int:
        """Місце вставки під курсором: перед якою з count сторінок ляже перетягуване."""
        cols = self.cols()
        if cols == 1:
            n = int((y - GAP / 2) / self.row_h + 0.5)
        else:
            row = max(0, int((y - GAP / 2) // self.row_h))
            n = row * cols + max(0, min(cols, int((x - GAP / 2) / self.cell_w + 0.5)))
        return max(0, min(count, n))

    # --- малювання

    def rebuild(self) -> None:
        """Малює все наново: після видалення, зміни розміру чи режиму."""
        c = self.canvas
        c.delete("all")
        self.pos.clear()
        self.target.clear()
        for n, i in enumerate(self.owner.pages.order):
            x, y = self.cell(n)
            self.pos[i] = [x, y]
            tag = f"p{i}"
            c.create_rectangle(x - 5, y - 5, x + self.size + 5, y + self.size + LABEL, width=2,
                               fill="", outline="", tags=(tag, f"bg{i}"))
            c.create_rectangle(0, 0, 0, 0, outline="#999", tags=(tag, f"br{i}"))
            c.create_image(x + self.size / 2, y + self.size / 2, tags=(tag, f"im{i}"))
            c.create_text(x + self.size / 2, y + self.size + 10, text=str(n + 1), font=("Segoe UI", 10),
                          tags=(tag, f"nr{i}"))
            self.set_image(i)
        rows = (len(self.owner.pages.order) + self.cols() - 1) // self.cols()
        c.configure(scrollregion=(0, 0, self.cols() * self.cell_w + GAP, GAP + rows * self.row_h))
        self.refresh()

    def set_image(self, i: int) -> None:
        img = self.owner.thumb(i, self.size)
        x, y = self.pos[i]
        cx, cy = x + self.size / 2, y + self.size / 2
        self.canvas.itemconfigure(f"im{i}", image=img)
        self.canvas.coords(f"im{i}", cx, cy)
        w, h = img.width(), img.height()
        self.canvas.coords(f"br{i}", cx - w / 2 - 1, cy - h / 2 - 1, cx + w / 2, cy + h / 2)

    def refresh(self) -> None:
        """Підсвітка вибраних і поточної сторінки."""
        chosen, current = set(self.owner.selected), self.owner.current
        for i in self.owner.pages.order:
            if i in chosen:
                self.canvas.itemconfigure(f"bg{i}", fill=SELECTED_FILL, outline=SELECTED_LINE)
            elif i == current:
                self.canvas.itemconfigure(f"bg{i}", fill="", outline=CURRENT_LINE)
            else:
                self.canvas.itemconfigure(f"bg{i}", fill="", outline="")

    def number(self, order: list[int]) -> None:
        for n, i in enumerate(order):
            self.canvas.itemconfigure(f"nr{i}", text=str(n + 1))

    def resized(self, event) -> None:
        if event.width != self.width_seen:
            self.width_seen = event.width
            self.rebuild()

    def see(self, i: int) -> None:
        """Прокручує так, щоб сторінку i було видно."""
        if i not in self.pos:
            return
        top, total = self.pos[i][1] - GAP, float(self.canvas.cget("scrollregion").split()[3] or 1)
        view_top, view_bottom = (f * total for f in self.canvas.yview())
        if top < view_top or top + self.row_h > view_bottom:
            self.canvas.yview_moveto(max(0.0, top - (view_bottom - view_top - self.row_h) / 2) / total)

    # --- анімація

    def animate(self, order: list[int], skip: set[int] = frozenset()) -> None:
        """Плавно переставляє мініатюри на місця за order; skip рухаються самі (їх тягнуть)."""
        for n, i in enumerate(order):
            if i not in skip:
                self.target[i] = self.cell(n)
        if not self.ticking:
            self.ticking = True
            self.canvas.after(STEP_MS, self.tick)

    def tick(self) -> None:
        if not self.canvas.winfo_exists():
            return
        moving = False
        for i, (tx, ty) in list(self.target.items()):
            x, y = self.pos[i]
            dx, dy = tx - x, ty - y
            if abs(dx) < 0.6 and abs(dy) < 0.6:
                self.canvas.move(f"p{i}", dx, dy)
                self.pos[i] = [tx, ty]
                del self.target[i]
                continue
            dx, dy = dx * EASE, dy * EASE
            self.canvas.move(f"p{i}", dx, dy)
            self.pos[i] = [x + dx, y + dy]
            moving = True
        if moving:
            self.canvas.after(STEP_MS, self.tick)
        else:
            self.ticking = False

    def jump(self, i: int, x: float, y: float) -> None:
        self.canvas.move(f"p{i}", x - self.pos[i][0], y - self.pos[i][1])
        self.pos[i] = [x, y]
        self.target.pop(i, None)

    # --- миша

    def press(self, event, mode: str) -> None:
        self.canvas.focus_set()
        x, y = self.point(event)
        n = self.hit(x, y)
        self.press_at, self.drag, self.collapse = (x, y), None, False
        self.press_page = None if n is None else self.owner.pages.order[n]
        if n is None:
            if mode == "one":
                self.owner.select([])
            return
        page = self.press_page
        if mode == "one" and page in self.owner.selected:
            self.collapse = len(self.owner.selected) > 1
        self.owner.click(n, mode)

    def motion(self, event) -> None:
        if self.press_at is None or self.press_page is None or self.press_page not in self.owner.selected:
            return
        x, y = self.point(event)
        if self.drag is None:
            if abs(x - self.press_at[0]) + abs(y - self.press_at[1]) < DRAG_START:
                return
            self.begin_drag()
        self.follow(x, y)
        self.edge_scroll(event)

    def begin_drag(self) -> None:
        order = self.owner.pages.order
        moving = [i for i in order if i in set(self.owner.selected)]
        gx, gy = self.pos[self.press_page]
        self.drag = {"pages": moving, "rest": [i for i in order if i not in set(moving)],
                     "grab": (self.press_at[0] - gx, self.press_at[1] - gy), "slot": None}
        self.collapse = False
        # Перетягувані поверх решти, захоплена зверху стосу.
        for i in sorted(moving, key=lambda p: p == self.press_page):
            self.canvas.tag_raise(f"p{i}")

    def follow(self, x: float, y: float) -> None:
        d = self.drag
        gx, gy = d["grab"]
        others = [i for i in d["pages"] if i != self.press_page]
        self.jump(self.press_page, x - gx, y - gy)
        for k, i in enumerate(others[:5], start=1):        # решта вибраних стосом під захопленою
            self.jump(i, x - gx - 6 * k, y - gy - 6 * k)
        for i in others[5:]:
            self.jump(i, x - gx - 30, y - gy - 30)
        slot = self.slot(x, y, len(d["rest"]))
        if slot != d["slot"]:
            d["slot"] = slot
            preview = d["rest"][:slot] + d["pages"] + d["rest"][slot:]
            self.animate(preview, skip=set(d["pages"]))
            self.number(preview)

    def edge_scroll(self, event) -> None:
        """Біля верхнього чи нижнього краю список прокручується сам, поки тягнуть."""
        if self.scroll_job:
            self.canvas.after_cancel(self.scroll_job)
            self.scroll_job = None
        h = self.canvas.winfo_height()
        step = -1 if event.y < 30 else 1 if event.y > h - 30 else 0
        if step and self.drag:
            def again():
                self.canvas.yview_scroll(step, "units")
                pointer = self.canvas.winfo_pointerxy()
                fake = type("E", (), {"x": pointer[0] - self.canvas.winfo_rootx(),
                                      "y": pointer[1] - self.canvas.winfo_rooty()})
                if self.drag:
                    self.follow(*self.point(fake))
                    self.edge_scroll(fake)
            self.scroll_job = self.canvas.after(40, again)

    def release(self, event) -> None:
        if self.scroll_job:
            self.canvas.after_cancel(self.scroll_job)
            self.scroll_job = None
        d, self.drag = self.drag, None
        if d and d["slot"] is not None:
            order = d["rest"][:d["slot"]] + d["pages"] + d["rest"][d["slot"]:]
            self.animate(order)                   # перетягувані плавно лягають на свої місця
            self.owner.reorder(order)
        elif self.collapse and self.press_page is not None:
            self.owner.select([self.press_page])
        self.press_at, self.press_page, self.collapse = None, None, False

    def double(self, event) -> None:
        n = self.hit(*self.point(event))
        if n is not None:
            self.owner.open_strip(self.owner.pages.order[n])


class PageStrip:
    """Великі сторінки стрічкою одна під одною. Малюються лише видимі, щоб не тримати в пам'яті весь скан."""

    MARGIN = 16
    CACHE = 12            # скільки великих зображень тримати

    def __init__(self, parent, owner: "PreviewDialog"):
        self.owner = owner
        self.frame = ttk.Frame(parent)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)
        c = self.canvas = tk.Canvas(self.frame, background="#5f6368", highlightthickness=0)
        c.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(self.frame, command=self.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.scroll = scroll
        c.configure(yscrollcommand=self.scrolled)
        self.boxes: dict[int, tuple[float, float, float, float]] = {}
        self.cache: OrderedDict[tuple[int, int, int], ImageTk.PhotoImage] = OrderedDict()
        self.width_seen = 0
        self.job = None
        c.bind("<Configure>", self.resized)
        c.bind("<MouseWheel>", lambda e: self.yview("scroll", -e.delta // 40, "units"))
        c.bind("<Button-1>", self.clicked)

    def yview(self, *args) -> None:
        self.canvas.yview(*args)

    def scrolled(self, first, last) -> None:
        self.scroll.set(first, last)
        self.later()

    def resized(self, event) -> None:
        if event.width != self.width_seen:
            self.width_seen = event.width
            self.layout()

    def page_size(self, i: int) -> tuple[float, float]:
        rect = self.owner.doc[i].rect
        w, h = rect.width, rect.height
        return (h, w) if self.owner.pages.turn[i] in (90, 270) else (w, h)

    def layout(self) -> None:
        c = self.canvas
        c.delete("all")
        self.boxes.clear()
        width = max(200, c.winfo_width() - 2 * self.MARGIN)
        y = self.MARGIN
        for n, i in enumerate(self.owner.pages.order):
            w, h = self.page_size(i)
            # На всю ширину, але не ширше за 1600 px, щоб не тягнути гігантські зображення.
            dw = min(width, 1600)
            dh = dw * h / w
            x = (c.winfo_width() - dw) / 2
            self.boxes[i] = (x, y, dw, dh)
            c.create_rectangle(x, y, x + dw, y + dh, fill="white", outline="#333", tags=(f"box{i}",))
            c.create_text(x + dw / 2, y + dh / 2, text=_("Сторінка {n}").format(n=n + 1), fill="#999",
                          font=("Segoe UI", 14))
            y += dh + self.MARGIN
        c.configure(scrollregion=(0, 0, c.winfo_width(), y))
        self.later()

    def later(self) -> None:
        if self.job is None:
            self.job = self.canvas.after(30, self.render)

    def render(self) -> None:
        self.job = None
        if not self.canvas.winfo_exists() or not self.boxes:
            return
        c = self.canvas
        top, bottom = c.canvasy(0), c.canvasy(c.winfo_height())
        span = bottom - top
        best, best_seen = None, -1.0
        for i, (x, y, w, h) in self.boxes.items():
            seen = min(bottom, y + h) - max(top, y)
            if seen > best_seen:
                best, best_seen = i, seen
            if y + h < top - span or y > bottom + span:       # поза екраном і сусідніми
                continue
            key = (i, self.owner.pages.turn[i], int(w))
            photo = self.cache.get(key)
            if photo is None:
                photo = self.cache[key] = self.owner.big_image(i, int(w))
                while len(self.cache) > self.CACHE:
                    self.cache.popitem(last=False)
            else:
                self.cache.move_to_end(key)
            if not c.find_withtag(f"img{i}"):
                c.create_image(x, y, anchor="nw", tags=(f"img{i}",))
            c.itemconfigure(f"img{i}", image=photo)
        if best is not None:
            self.owner.set_current(best, from_strip=True)

    def show(self, i: int) -> None:
        if i in self.boxes:
            total = float(self.canvas.cget("scrollregion").split()[3] or 1)
            self.canvas.yview_moveto(max(0.0, self.boxes[i][1] - self.MARGIN) / total)
            self.later()

    def clicked(self, event) -> None:
        y = self.canvas.canvasy(event.y)
        for i, (_x, top, _w, h) in self.boxes.items():
            if top <= y <= top + h:
                self.owner.select([i])
                return


class PreviewDialog:
    def __init__(self, parent, path: Path, on_close: Callable[[Path, list | None], None], more=None):
        """on_close(файл, план): план — номер у скані й поворот кожної сторінки; None, якщо змін не збережено.

        more вміє досканувати сторінки (scan_dialog.MorePages); None — кнопок додавання немає."""
        self.more, self.adding = more, None
        self.plan: list[tuple[int, int]] | None = None
        self.path, self.on_close = path, on_close
        self.doc = pymupdf.open(path)
        self.pages = Pages(len(self.doc), [p.rotation for p in self.doc])
        self.images: dict[tuple[int, int], Image.Image] = {}
        self.photos: dict[tuple[int, int, int], ImageTk.PhotoImage] = {}
        self.selected: list[int] = []
        self.anchor: int | None = None
        self.current: int | None = None
        self.mode = "grid"
        self.grid: ThumbGrid | None = None
        self.strip: PageStrip | None = None

        win = self.win = tk.Toplevel(parent)
        win.title(_("Перегляд скану: {name}").format(name=path.name))
        win.geometry("940x660")
        win.minsize(600, 440)
        win.protocol("WM_DELETE_WINDOW", self.keep)
        box = ttk.Frame(win, padding=10)
        box.pack(fill="both", expand=True)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        tools = ttk.Frame(box)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.mode_btn = ttk.Button(tools, command=self.toggle_mode)
        self.mode_btn.pack(side="left", padx=(0, 14))
        for text, command in ((_("↺ Повернути ліворуч"), lambda: self.rotate(270)),
                              (_("↻ Повернути праворуч"), lambda: self.rotate(90)),
                              (_("← Раніше"), lambda: self.move(-1)), (_("Пізніше →"), lambda: self.move(1)),
                              (_("Видалити"), self.delete)):
            ttk.Button(tools, text=text, command=command).pack(side="left", padx=(0, 6))
        self.body = ttk.Frame(box)
        self.body.grid(row=1, column=0, sticky="nsew")

        self.status = ttk.Label(box, text="", justify="left")
        self.status.grid(row=2, column=0, sticky="ew", pady=(8, 4))
        if more:
            line = ttk.Frame(box)
            line.grid(row=3, column=0, sticky="ew", pady=(0, 8))
            self.more_btn = ttk.Button(line, text=_("＋ Додати сторінки"), command=lambda: self.scan_more(True))
            self.more_btn.pack(side="left", padx=(0, 6))
            ttk.Button(line, text=_("＋ Додати з іншими параметрами…"), command=lambda: self.scan_more(False)
                       ).pack(side="left", padx=(0, 10))
            self.more_hint = ttk.Label(line, foreground="#666")
            self.more_hint.pack(side="left")
            self.show_more_hint()
        foot = ttk.Frame(box)
        foot.grid(row=4, column=0, sticky="ew")
        foot.columnconfigure(0, weight=1)
        ttk.Label(foot, text=_("Перетягніть сторінку мишею, щоб змінити порядок. Ctrl і Shift виділяють кілька, "
                               "Ctrl+A усі."), foreground="#666").grid(row=0, column=0, sticky="w")
        self.save_btn = ttk.Button(foot, text=_("Зберегти"), command=self.save)
        self.save_btn.grid(row=0, column=1)
        self.normal_geometry: str | None = None

        win.bind("<Delete>", lambda e: self.delete())
        win.bind("<Control-KeyPress>", self.control_key)
        win.bind("<Left>", lambda e: self.step(-1, e))
        win.bind("<Right>", lambda e: self.step(1, e))
        win.bind("<Up>", lambda e: self.step(-self.row_step(), e))
        win.bind("<Down>", lambda e: self.step(self.row_step(), e))
        win.bind("<Shift-Left>", lambda e: self.step(-1, e, extend=True))
        win.bind("<Shift-Right>", lambda e: self.step(1, e, extend=True))
        # Окремо, бо прив'язка до конкретної клавіші сильніша за <Control-KeyPress> і забрала б Ctrl+стрілки.
        for key, delta in (("Left", -1), ("Right", 1), ("Up", -1), ("Down", 1)):
            win.bind(f"<Control-{key}>", lambda e, d=delta: (self.move(d), "break")[1])
        win.bind("<Escape>", lambda e: self.toggle_mode() if self.mode == "strip" else None)
        win.transient(parent)
        self.show_mode("grid")
        win.focus_set()
        self.update_status()

    # --- режими

    def show_mode(self, mode: str, page: int | None = None) -> None:
        self.mode = mode
        for w in self.body.winfo_children():
            w.destroy()
        self.grid = self.strip = None
        self.body.columnconfigure(0, weight=1 if mode == "grid" else 0)
        self.body.columnconfigure(1, weight=1 if mode == "strip" else 0)
        self.body.rowconfigure(0, weight=1)
        if mode == "grid":
            self.mode_btn.configure(text=_("▤ Стрічка на весь екран"))
            self.grid = ThumbGrid(self.body, self, GRID_THUMB)
            self.grid.frame.grid(row=0, column=0, sticky="nsew")
            self.restore_size()
        else:
            self.mode_btn.configure(text=_("▦ Сітка"))
            self.grid = ThumbGrid(self.body, self, SIDE_THUMB, columns=1)
            self.grid.frame.grid(row=0, column=0, sticky="nsw", padx=(0, 8))
            self.strip = PageStrip(self.body, self)
            self.strip.frame.grid(row=0, column=1, sticky="nsew")
            self.fill_screen()
        self.win.update_idletasks()
        target = page if page is not None else (self.selected[0] if self.selected else self.current)
        if self.strip and target is not None:
            self.win.after(50, lambda: self.strip and self.strip.show(target))
        if target is not None:
            self.win.after(60, lambda: self.grid and self.grid.see(target))

    def fill_screen(self) -> None:
        """Розгорнути вікно на робочу область екрана.

        state("zoomed") тут не годиться: дочірнє (transient) вікно Windows розгортає на весь монітор, і низ із
        кнопкою «Зберегти» ховається під панеллю завдань.
        """
        win = self.win
        if self.normal_geometry is None:
            self.normal_geometry = win.geometry()
        area = work_area(win)
        if area is None:
            win.state("zoomed")
            return
        left, top, right, bottom = area
        win.update_idletasks()
        side = max(0, win.winfo_rootx() - win.winfo_x())
        title = max(0, win.winfo_rooty() - win.winfo_y())
        win.geometry(f"{right - left - 2 * side}x{bottom - top - title - side}+{left}+{top}")

    def restore_size(self) -> None:
        if self.win.state() == "zoomed":
            self.win.state("normal")
        if self.normal_geometry:
            self.win.geometry(self.normal_geometry)
            self.normal_geometry = None

    def toggle_mode(self) -> None:
        self.show_mode("strip" if self.mode == "grid" else "grid")

    def open_strip(self, page: int) -> None:
        self.select([page])
        if self.mode == "strip":
            self.strip.show(page)
        else:
            self.show_mode("strip", page)

    # --- зображення

    def _base(self, i: int, size: int) -> Image.Image:
        key = (i, size)
        if key not in self.images:
            page = self.doc[i]
            zoom = size / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            self.images[key] = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        return self.images[key]

    def thumb(self, i: int, size: int) -> ImageTk.PhotoImage:
        key = (i, size, self.pages.turn[i])
        if key not in self.photos:
            # PIL обертає проти годинникової, а поворот сторінки рахуємо за годинниковою.
            self.photos[key] = ImageTk.PhotoImage(self._base(i, size).rotate(-self.pages.turn[i], expand=True))
        return self.photos[key]

    def big_image(self, i: int, width: int) -> ImageTk.PhotoImage:
        page, turn = self.doc[i], self.pages.turn[i]
        side = page.rect.height if turn in (90, 270) else page.rect.width
        zoom = width / side
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        return ImageTk.PhotoImage(Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                                  .rotate(-turn, expand=True))

    # --- вибір

    def click(self, n: int, mode: str) -> None:
        page = self.pages.order[n]
        if mode == "toggle":
            chosen = [p for p in self.selected if p != page] if page in self.selected else self.selected + [page]
            self.anchor = n
        elif mode == "range":
            if self.anchor is None or self.anchor >= len(self.pages.order):
                self.anchor = n
            a, b = sorted((self.anchor, n))
            chosen = self.pages.order[a:b + 1]
        else:
            chosen = self.selected if page in self.selected else [page]
            self.anchor = n
        self.select(chosen, show=page)

    def select(self, pages: list[int], show: int | None = None) -> None:
        self.selected = list(pages)
        if pages:
            self.current = show if show is not None else pages[-1]
        if self.grid:
            self.grid.refresh()
        if self.strip and self.current is not None and show is not None:
            self.strip.show(self.current)
        self.update_status()

    def set_current(self, page: int, from_strip: bool = False) -> None:
        if page == self.current:
            return
        self.current = page
        if self.grid:
            self.grid.refresh()
            if from_strip:
                self.grid.see(page)

    def select_all(self) -> None:
        self.anchor = 0
        self.select(list(self.pages.order))

    def row_step(self) -> int:
        return self.grid.cols() if self.grid else 1

    def step(self, delta: int, event=None, extend: bool = False) -> None:
        """Стрілки: перейти до сусідньої сторінки; з Shift розширити вибір."""
        if isinstance(event.widget, (ttk.Entry, tk.Entry)):
            return
        order = self.pages.order
        at = order.index(self.current) if self.current in order else -1
        n = max(0, min(len(order) - 1, at + delta)) if at >= 0 else 0
        if extend:
            self.click(n, "range")
        else:
            self.anchor = n
            self.select([order[n]], show=order[n])
        if self.grid:
            self.grid.see(order[n])

    def control_key(self, event) -> str | None:
        # keycode замість літери: на українській розкладці Ctrl+A приходить як Ctrl+Ф.
        actions = {KEY_A: self.select_all, KEY_R: lambda: self.rotate(90), KEY_L: lambda: self.rotate(270)}
        if event.keycode in actions:
            actions[event.keycode]()
            return "break"
        return None

    # --- дії

    def reorder(self, order: list[int]) -> None:
        """Новий порядок після перетягування: сітка вже на місці, стрічку перебудовуємо."""
        self.pages.order = order
        self.anchor = order.index(self.current) if self.current in order else None
        if self.strip:
            self.strip.layout()
        self.update_status()

    def need_selection(self) -> bool:
        if not self.selected:
            self.status.configure(text=_("Спершу виберіть сторінку: клацніть по ній."))
            return False
        return True

    def rotate(self, degrees: int) -> None:
        if not self.need_selection():
            return
        self.pages.rotate(self.selected, degrees)
        if self.grid:
            for i in self.selected:
                self.grid.set_image(i)
        if self.strip:
            self.strip.layout()
            self.strip.show(self.current)
        self.update_status()

    def move(self, step: int) -> None:
        if not self.need_selection():
            return
        self.pages.move(self.selected, step)
        if self.grid:
            self.grid.animate(self.pages.order)
            self.grid.number(self.pages.order)
            self.grid.see(self.current)
        if self.strip:
            self.strip.layout()
            self.strip.show(self.current)
        self.update_status()

    def delete(self) -> None:
        if not self.need_selection():
            return
        if len(self.selected) >= len(self.pages.order):
            self.status.configure(text=_("Усі сторінки видалити не можна."))
            return
        self.pages.delete(self.selected)
        self.selected, self.current, self.anchor = [], None, None
        if self.grid:
            self.grid.rebuild()
        if self.strip:
            self.strip.layout()
        self.update_status()

    # --- досканування

    def show_more_hint(self) -> None:
        self.more_hint.configure(text=_("Одразу зі сканера: {how}").format(how=self.more.describe()))

    def scan_more(self, quick: bool) -> None:
        """quick: сканувати одразу, як минулого разу; інакше спершу вибрати параметри."""
        if self.adding and self.adding.win.winfo_exists():
            self.adding.win.lift()
        else:
            self.adding = self.more.open(self, quick)

    def add_pages(self, data: bytes) -> bool:
        """Дописує сторінки в кінець скану й виділяє їх, щоб було зручно перетягнути куди треба.

        Файл змінюється одразу, а порядок і видалення, як і раніше, лише після «Зберегти»."""
        self.doc.close()
        try:
            while True:
                try:
                    rotations = append_pages(self.path, data)
                    break
                except (OSError, RuntimeError, ValueError) as e:
                    if not messagebox.askretrycancel(_("Помилка"), _("Не вдалося додати сторінки: {e}").format(e=e),
                                                     parent=self.win):
                        return False
        finally:
            self.doc = pymupdf.open(self.path)
        new = self.pages.extend(rotations)
        if self.grid:
            self.grid.rebuild()
        if self.strip:
            self.strip.layout()
        self.anchor = self.pages.order.index(new[0])
        self.select(new, show=new[0])
        self.grid.see(new[0])
        self.show_more_hint()
        self.status.configure(text=_("Додано сторінок: {n}. Вони в кінці й виділені: перетягніть їх, куди треба.")
                              .format(n=len(new)))
        self.win.focus_set()
        return True

    def scan_open(self) -> bool:
        """Поки сканер працює на цей перегляд, закривати його не можна; просто відкрите вікно закриваємо."""
        if not self.adding or not self.adding.win.winfo_exists():
            return False
        if self.adding.busy:
            self.adding.win.lift()
            self.status.configure(text=_("Триває сканування. Дочекайтеся його кінця або зупиніть його."))
            return True
        self.adding.close()
        return False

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
        """Закриття хрестиком: якщо щось змінено, спитати, чи зберегти."""
        if self.scan_open():
            return
        if self.pages.changed:
            answer = messagebox.askyesnocancel(_("Перегляд скану"), _("Зберегти зміни в порядку сторінок?"),
                                               parent=self.win)
            if answer is None:
                return
            if answer:
                self.save()
                return
        self.finish()

    def save(self) -> None:
        if self.scan_open():
            return
        if self.pages.changed:
            try:
                self.doc.close()
                save_pages(self.path, self.pages)
                self.plan = [(i, self.pages.turn[i]) for i in self.pages.order]
            except (OSError, RuntimeError, ValueError) as e:
                messagebox.showerror(_("Помилка"), _("Не вдалося зберегти зміни: {e}").format(e=e), parent=self.win)
                self.doc = pymupdf.open(self.path)
                return
        self.finish()

    def finish(self) -> None:
        if not self.doc.is_closed:
            self.doc.close()
        self.win.destroy()
        self.on_close(self.path, self.plan)
