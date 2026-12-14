"""Командний рядок pdfmrc."""

from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tqdm import tqdm

from . import __version__, ocr
from .pdfbuild import find_jbig2
from .pipeline import SSIM_WARN, FileResult, Job, PdfMrcError, compress, init_worker
from .presets import PresetError, load_presets, make_params
from .report import write_report

OVERRIDES = ("text_dpi", "bg_dpi", "bg_quality", "color_dpi", "color_quality", "threshold", "sat_threshold")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pdfmrc", description="Стискає скановані PDF: чіткий 1-бітний текст, "
                                "кольорові печатки, легкий фон (MRC).")
    p.add_argument("input", nargs="?", type=Path, help="вхідний PDF")
    p.add_argument("-o", "--output", type=Path, help="вихідний PDF (типово: назва_mrc.pdf поруч)")
    p.add_argument("--dir", type=Path, help="обробити всі PDF у папці")
    p.add_argument("--out", type=Path, help="папка для результатів --dir (типово: підпапка mrc)")
    p.add_argument("--overwrite", action="store_true", help="перезаписувати наявні результати")
    g = p.add_argument_group("якість")
    g.add_argument("--preset", default="balanced", help="профіль: balanced, small, quality або свій")
    g.add_argument("--presets-file", type=Path, help="додатковий файл профілів TOML")
    g.add_argument("--text-dpi", type=int, help="роздільність маски тексту, 0 = як в оригіналі")
    g.add_argument("--bg-dpi", type=int, help="роздільність фону")
    g.add_argument("--bg-quality", type=int, help="якість JPEG фону, 1-100")
    g.add_argument("--color-dpi", type=int, help="роздільність кольору печаток")
    g.add_argument("--color-quality", type=int, help="якість JPEG кольору печаток, 1-100")
    g.add_argument("--threshold", type=int, help="жирність тексту, 5-95 (типово 65)")
    g.add_argument("--sat-threshold", type=int, help="насиченість кольорового чорнила, 1-255 (типово 45)")
    g.add_argument("--jbig2", action="store_true", help="JBIG2 без втрат через jbig2enc, інакше CCITT G4")
    g = p.add_argument_group("додатково")
    g.add_argument("--ocr", action="store_true", help="невидимий текстовий шар через Tesseract")
    g.add_argument("--ocr-lang", default="ukr+eng", help="мови OCR (типово ukr+eng)")
    g.add_argument("--report", action="store_true", help="HTML-порівняння 3 випадкових сторінок")
    g.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="кількість процесів")
    p.add_argument("--version", action="version", version=f"pdfmrc {__version__}")
    return p


def format_size(n: int) -> str:
    return f"{n / 1e6:.2f} МБ" if n >= 1e6 else f"{n / 1e3:.0f} КБ"


def format_percent(before: int, after: int) -> str:
    return f"{100 * (after - before) / before:+.1f}%"


def _summary(r: FileResult) -> None:
    print(f"{r.source.name}: {format_size(r.size_before)} → {format_size(r.size_after)} "
          f"({format_percent(r.size_before, r.size_after)}), {r.pages} с., {r.seconds:.1f} с")
    if r.worst_page:
        print(f"  найнижчий SSIM: {r.worst_ssim:.4f} (сторінка {r.worst_page})")
        if r.worst_ssim < SSIM_WARN:
            print(f"  УВАГА: SSIM < {SSIM_WARN} на {r.low_ssim_pages} з {r.pages} сторінок. Для щільного тексту "
                  "це очікувано (згладжені краї літер стали чіткими), але перегляньте результат.")
    for w in r.warnings:
        print(f"  УВАГА: {w}")


def _targets(args, parser) -> list[tuple[Path, Path]]:
    if args.dir:
        if args.input or args.output:
            parser.error("--dir не поєднується з окремим файлом чи -o")
        if not args.dir.is_dir():
            parser.error(f"папку не знайдено: {args.dir}")
        out = args.out or args.dir / "mrc"
        if out.resolve() == args.dir.resolve():
            parser.error("--out має відрізнятися від --dir, щоб не зачепити оригінали")
        return [(f, out / f.name) for f in sorted(args.dir.iterdir())
                if f.is_file() and f.suffix.lower() == ".pdf"]
    if not args.input:
        parser.error("вкажіть PDF або --dir")
    if args.out:
        parser.error("--out працює лише з --dir; для одного файлу є -o")
    return [(args.input, args.output or args.input.with_name(args.input.stem + "_mrc.pdf"))]


def _run(targets, args, job: Job, pool) -> tuple[list[FileResult], int]:
    done, failed = [], 0
    for n, (src, dst) in enumerate(targets, 1):
        if dst.exists() and not args.overwrite:
            print(f"{src.name}: пропущено, бо {dst} вже існує (додайте --overwrite)", file=sys.stderr)
            failed += not args.dir
            continue
        label = src.name if len(targets) == 1 else f"[{n}/{len(targets)}] {src.name}"
        try:
            with tqdm(desc=label[:60], unit="с.", leave=False, disable=None) as bar:
                def tick(_done: int, total: int) -> None:
                    bar.total = total
                    bar.update(1)
                result = compress(src, dst, job, pool, tick)
            _summary(result)
            done.append(result)
            if args.report:
                print(f"  звіт: {write_report(result, dst.with_suffix('.report.html'))}")
        except (PdfMrcError, OSError, RuntimeError, ValueError) as e:
            failed += 1
            print(f"{src.name}: ПОМИЛКА: {e}", file=sys.stderr)
    return done, failed


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    targets = _targets(args, parser)
    try:
        presets = load_presets(args.presets_file)
        if args.preset not in presets:
            parser.error(f"немає профілю «{args.preset}»; доступні: {', '.join(presets)}")
        params = make_params(presets[args.preset], {n: getattr(args, n) for n in OVERRIDES})
        tesseract = ocr.check(args.ocr_lang) if args.ocr else None
    except PresetError as e:
        parser.error(str(e))
    except ocr.OcrUnavailable as e:
        print(e, file=sys.stderr)
        return 2
    jbig2 = find_jbig2() if args.jbig2 else None
    if args.jbig2 and not jbig2:
        print("jbig2enc не знайдено, використовую CCITT G4.", file=sys.stderr)
    if not targets:
        print(f"У папці {args.dir} немає PDF.")
        return 0

    jobs = max(1, min(args.jobs, 61))  # 61 процес: межа Windows для ProcessPoolExecutor
    pool = ProcessPoolExecutor(jobs, initializer=init_worker) if jobs > 1 else None
    try:
        done, failed = _run(targets, args, Job(params, jbig2, tesseract, args.ocr_lang), pool)
    except KeyboardInterrupt:
        print("Перервано.", file=sys.stderr)
        return 130
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
    if len(done) > 1:
        before, after = sum(r.size_before for r in done), sum(r.size_after for r in done)
        print(f"Разом: {len(done)} файлів, {format_size(before)} → {format_size(after)} ({format_percent(before, after)}), "
              f"{sum(r.seconds for r in done):.1f} с")
    if failed:
        print(f"Не оброблено: {failed}", file=sys.stderr)
    return 1 if failed else 0
