"""Стискання наперед: сторінки скану обробляються у фоні, поки людина їх переглядає.

Порядок, видалення й поворот сторінок не змінюють самого зображення, тож після перегляду готові сторінки лише
складаються у файл. Працюємо з тимчасовою копією: відкритий робочими процесами скан Windows не дала б
перезаписати, коли перегляд зберігає зміни.
"""

from __future__ import annotations

import shutil
import tempfile
import threading
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path

import pymupdf

from .pipeline import Job, default_jobs, init_worker, process_page

Plan = list[tuple[int, int]]        # для кожної сторінки файлу: її номер у скані й доданий поворот


PREFIX = "pdfmrc_ahead_"


def remove_stale(hours: float = 24) -> None:
    """Прибирає копії сканів, що лишилися після аварійного завершення програми."""
    for folder in Path(tempfile.gettempdir()).glob(PREFIX + "*"):
        try:
            if time.time() - folder.stat().st_mtime > hours * 3600:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass


def _signature(path: Path) -> tuple[int, int]:
    s = path.stat()
    return s.st_mtime_ns, s.st_size


class Ahead:
    def __init__(self, path: Path, job: Job):
        """Копіює скан одразу, а процеси запускає в окремому потоці, щоб вікно не завмирало."""
        self.path, self.job = path.resolve(), job
        self.pool: ProcessPoolExecutor | None = None
        self.futures: list[Future] = []
        self.plan: Plan | None = None
        self.seen: tuple[int, int] | None = None
        self.started = threading.Event()
        self.closed = False
        remove_stale()
        self.folder = Path(tempfile.mkdtemp(prefix=PREFIX))
        try:
            self.copy = Path(shutil.copy2(path, self.folder / "scan.pdf"))
            with pymupdf.open(self.copy) as doc:
                self.count = len(doc)
        except Exception:
            shutil.rmtree(self.folder, ignore_errors=True)
            raise
        threading.Thread(target=self._start, daemon=True).start()

    def _start(self) -> None:
        try:
            self.pool = ProcessPoolExecutor(default_jobs(), initializer=init_worker)
            mtime = self.copy.stat().st_mtime
            for i in range(self.count):
                if self.closed:
                    break
                self.futures.append(self.pool.submit(process_page, str(self.copy), mtime, i, self.job))
        except Exception:       # noqa: BLE001 — тоді файл стиснеться звичайним шляхом
            self.futures = []
        finally:
            self.started.set()

    def reviewed(self, plan: Plan | None) -> None:
        """Перегляд закінчено: plan каже, які сторінки скану тепер у файлі (None — усе без змін)."""
        self.plan = [(i, 0) for i in range(self.count)] if plan is None else plan
        self.seen = _signature(self.path)

    def fits(self, path: Path, job: Job) -> bool:
        """Чи годиться зроблене для цього файлу: той самий файл, ті самі налаштування."""
        return self.plan is not None and path == self.path and job == self.job and _signature(path) == self.seen

    def ready(self) -> dict[int, Future]:
        """Номер сторінки файлу → її готовий (чи майже готовий) результат."""
        self.started.wait()
        if len(self.futures) != self.count:
            return {}
        # Розпізнаному тексту потрібна сторінка, повернута як слід: такі рахуємо заново.
        found = {n: self.futures[old] for n, (old, turn) in enumerate(self.plan) if not (turn and self.job.ocr)}
        needed = set(map(id, found.values()))
        for f in self.futures:
            if id(f) not in needed:
                f.cancel()
        return found

    def close(self) -> None:
        """Зупиняє фонову роботу й прибирає копію; не чекає."""
        if self.closed:
            return
        self.closed = True
        # daemon=False явно: потік, який нас викликав, сам daemon, а копію треба прибрати й при закритті програми.
        threading.Thread(target=self._clean, daemon=False).start()

    def _clean(self) -> None:
        self.started.wait()
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)
        shutil.rmtree(self.folder, ignore_errors=True)
