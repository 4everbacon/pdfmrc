"""Завантаження профілів із presets.toml."""

from __future__ import annotations

import sys
import tomllib
from dataclasses import fields
from pathlib import Path

from .i18n import _
from .layers import Params

LIMITS = {
    "text_dpi": (0, 1200), "bg_dpi": (10, 600), "bg_quality": (1, 100),
    "color_dpi": (20, 600), "color_quality": (1, 100), "threshold": (5, 95),
    "min_contrast": (1, 254), "sat_threshold": (1, 255), "despeckle": (0, 100000),
    "text_color": (0, 255),
}


class PresetError(ValueError):
    pass


def search_paths(extra: Path | None = None) -> list[Path]:
    paths = [Path(__file__).with_name("presets.toml")]
    if getattr(sys, "frozen", False):
        paths.append(Path(sys.executable).with_name("presets.toml"))
    paths += [Path.home() / ".pdfmrc" / "presets.toml", Path.cwd() / "presets.toml"]
    if extra:
        if not extra.is_file():
            raise PresetError(_("файл профілів не знайдено: {path}").format(path=extra))
        paths.append(extra)
    return paths


def load_presets(extra: Path | None = None) -> dict[str, dict[str, int]]:
    presets: dict[str, dict[str, int]] = {}
    for path in search_paths(extra):
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            raise PresetError(_("помилка у {path}: {e}. Кириличні назви профілів беріть у лапки: "
                                "[\"архів\"]").format(path=path, e=e)) from e
        for name, values in data.items():
            if not isinstance(values, dict):
                raise PresetError(_("{path}: «{name}» має бути секцією [{name}]").format(path=path, name=name))
            presets[name] = values
    return presets


def make_params(values: dict, overrides: dict | None = None) -> Params:
    merged = {**values, **{k: v for k, v in (overrides or {}).items() if v is not None}}
    unknown = merged.keys() - {f.name for f in fields(Params)}
    if unknown:
        raise PresetError(_("невідомі параметри: {names}").format(names=", ".join(sorted(unknown))))
    for key, value in merged.items():
        lo, hi = LIMITS[key]
        if type(value) is not int or not lo <= value <= hi:
            raise PresetError(_("{key} = {value}: потрібне ціле число від {lo} до {hi}").format(
                key=key, value=repr(value), lo=lo, hi=hi))
    if 0 < merged.get("text_dpi", 300) < 72:
        raise PresetError(_("text_dpi має бути 0 (як в оригіналі) або від 72"))
    return Params(**merged)
