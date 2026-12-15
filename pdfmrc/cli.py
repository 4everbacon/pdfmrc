"""Командний рядок pdfmrc."""

from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tqdm import tqdm

from . import i18n, ocr, version_label
from .i18n import _
from .pdfbuild import find_jbig2
from .pipeline import SSIM_WARN, FileResult, Job, PdfMrcError, compress, default_jobs, init_worker, straightened_text
from .presets import PresetError, load_presets, make_params
from .report import write_report

OVERRIDES = ("text_dpi", "bg_dpi", "bg_quality", "color_dpi", "color_quality", "threshold", "sat_threshold")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pdfmrc", description=_("Стискає скановані PDF: чіткий 1-бітний текст, "
                                                             "кольорові печатки, легкий фон (MRC)."))
    p.add_argument("input", nargs="?", type=Path, help=_("вхідний PDF"))
    p.add_argument("-o", "--output", type=Path, help=_("вихідний PDF (типово: назва_mrc.pdf поруч)"))
    p.add_argument("--dir", type=Path, help=_("обробити всі PDF у папці"))
    p.add_argument("--out", type=Path, help=_("папка для результатів --dir (типово: підпапка mrc)"))
    p.add_argument("--overwrite", action="store_true", help=_("перезаписувати наявні результати"))
    g = p.add_argument_group(_("якість"))
    g.add_argument("--preset", default="balanced", help=_("профіль: balanced, small, quality або свій"))
    g.add_argument("--presets-file", type=Path, help=_("додатковий файл профілів TOML"))
    g.add_argument("--text-dpi", type=int, help=_("роздільність маски тексту, 0 = як в оригіналі"))
    g.add_argument("--bg-dpi", type=int, help=_("роздільність фону"))
    g.add_argument("--bg-quality", type=int, help=_("якість JPEG фону, 1-100"))
    g.add_argument("--color-dpi", type=int, help=_("роздільність кольору печаток"))
    g.add_argument("--color-quality", type=int, help=_("якість JPEG кольору печаток, 1-100"))
    g.add_argument("--threshold", type=int, help=_("жирність тексту, 5-95 (типово 65)"))
    g.add_argument("--sat-threshold", type=int, help=_("насиченість кольорового чорнила, 1-255 (типово 45)"))
    g.add_argument("--jbig2", action="store_true", help=_("JBIG2 без втрат через jbig2enc, інакше CCITT G4"))
    g = p.add_argument_group(_("додатково"))
    g.add_argument("--ocr", action="store_true", help=_("невидимий текстовий шар (пошук і копіювання тексту)"))
    g.add_argument("--ocr-engine", choices=ocr.ENGINES, default=None,
                   help=_("засіб розпізнавання; типово той, що вибрано в налаштуваннях програми, або auto"))
    g.add_argument("--ocr-lang", default="ukr+eng", help=_("мови Tesseract (типово ukr+eng)"))
    g.add_argument("--deskew", action="store_true", help=_("вирівняти сторінки, відскановані криво"))
    g.add_argument("--report", action="store_true", help=_("HTML-порівняння 3 випадкових сторінок"))
    g.add_argument("--jobs", type=int, default=None, help=_("кількість процесів"))
    g.add_argument("--lang", choices=list(i18n.LANGUAGES), help=_("мова повідомлень і звіту (типово мова системи)"))
    p.add_argument("--version", action="version", version=f"pdfmrc {version_label()}")
    return p


def format_size(n: int) -> str:
    return f"{n / 1e6:.2f} " + _("МБ") if n >= 1e6 else f"{n / 1e3:.0f} " + _("КБ")


def format_percent(before: int, after: int) -> str:
    return f"{100 * (after - before) / before:+.1f}%"


def _summary(r: FileResult) -> None:
    print(_("{name}: {before} → {after} ({percent}), {pages} с., {seconds:.1f} с").format(
        name=r.source.name, before=format_size(r.size_before), after=format_size(r.size_after),
        percent=format_percent(r.size_before, r.size_after), pages=r.pages, seconds=r.seconds))
    if r.straightened:
        print("  " + straightened_text(r))
    if r.worst_page:
        print("  " + _("найнижчий SSIM: {ssim:.4f} (сторінка {page})").format(ssim=r.worst_ssim, page=r.worst_page))
        if r.worst_ssim < SSIM_WARN:
            print("  " + _("УВАГА: SSIM < {limit} на {low} з {pages} сторінок. Для щільного тексту це очікувано "
                           "(згладжені краї літер стали чіткими), але перегляньте результат.").format(
                limit=SSIM_WARN, low=r.low_ssim_pages, pages=r.pages))
    for w in r.warnings:
        print("  " + _("УВАГА: {warning}").format(warning=w))


def _targets(args, parser) -> list[tuple[Path, Path]]:
    if args.dir:
        if args.input or args.output:
            parser.error(_("--dir не поєднується з окремим файлом чи -o"))
        if not args.dir.is_dir():
            parser.error(_("папку не знайдено: {path}").format(path=args.dir))
        out = args.out or args.dir / "mrc"
        if out.resolve() == args.dir.resolve():
            parser.error(_("--out має відрізнятися від --dir, щоб не зачепити оригінали"))
        return [(f, out / f.name) for f in sorted(args.dir.iterdir())
                if f.is_file() and f.suffix.lower() == ".pdf"]
    if not args.input:
        parser.error(_("вкажіть PDF або --dir"))
    if args.out:
        parser.error(_("--out працює лише з --dir; для одного файлу є -o"))
    return [(args.input, args.output or args.input.with_name(args.input.stem + "_mrc.pdf"))]


def _run(targets, args, job: Job, pool) -> tuple[list[FileResult], int]:
    done, failed = [], 0
    for n, (src, dst) in enumerate(targets, 1):
        if dst.exists() and not args.overwrite:
            print(_("{name}: пропущено, бо {path} вже існує (додайте --overwrite)").format(name=src.name, path=dst),
                  file=sys.stderr)
            failed += not args.dir
            continue
        label = src.name if len(targets) == 1 else f"[{n}/{len(targets)}] {src.name}"
        try:
            with tqdm(desc=label[:60], unit=_("с."), leave=False, disable=None) as bar:
                def tick(_done: int, total: int) -> None:
                    bar.total = total
                    bar.update(1)
                result = compress(src, dst, job, pool, tick)
            _summary(result)
            done.append(result)
            if args.report:
                print("  " + _("звіт: {path}").format(path=write_report(result, dst.with_suffix(".report.html"))))
        except (PdfMrcError, OSError, RuntimeError, ValueError) as e:
            failed += 1
            print(_("{name}: ПОМИЛКА: {error}").format(name=src.name, error=e), file=sys.stderr)
    return done, failed


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Мову треба знати ще до того, як argparse складе довідку.
    args_list = sys.argv[1:] if argv is None else argv
    lang = next((a.split("=", 1)[1] for a in args_list if a.startswith("--lang=")), None)
    if "--lang" in args_list and args_list.index("--lang") + 1 < len(args_list):
        lang = args_list[args_list.index("--lang") + 1]
    i18n.init(lang if lang in i18n.LANGUAGES else None)
    parser = build_parser()
    args = parser.parse_args(argv)
    targets = _targets(args, parser)
    try:
        presets = load_presets(args.presets_file)
        if args.preset not in presets:
            parser.error(_("немає профілю «{name}»; доступні: {names}").format(name=args.preset,
                                                                               names=", ".join(presets)))
        params = make_params(presets[args.preset], {n: getattr(args, n) for n in OVERRIDES})
        engine = ocr.resolve(args.ocr_engine or ocr.chosen_engine(), args.ocr_lang) if args.ocr else None
    except PresetError as e:
        parser.error(str(e))
    except ocr.OcrUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    jbig2 = find_jbig2() if args.jbig2 else None
    if args.jbig2 and not jbig2:
        print(_("jbig2enc не знайдено, використовую CCITT G4."), file=sys.stderr)
    if not targets:
        print(_("У папці {path} немає PDF.").format(path=args.dir))
        return 0

    jobs = max(1, min(args.jobs, 61)) if args.jobs else default_jobs()  # 61: межа Windows
    pool = ProcessPoolExecutor(jobs, initializer=init_worker) if jobs > 1 else None
    try:
        done, failed = _run(targets, args, Job(params, jbig2, engine, args.ocr_lang, args.deskew), pool)
    except KeyboardInterrupt:
        print(_("Перервано."), file=sys.stderr)
        return 130
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
    if len(done) > 1:
        before, after = sum(r.size_before for r in done), sum(r.size_after for r in done)
        print(_("Разом: {n} файлів, {before} → {after} ({percent}), {seconds:.1f} с").format(
            n=len(done), before=format_size(before), after=format_size(after),
            percent=format_percent(before, after), seconds=sum(r.seconds for r in done)))
    if failed:
        print(_("Не оброблено: {n}").format(n=failed), file=sys.stderr)
    return 1 if failed else 0
