"""Векторні елементи таблиць: лінії сталої товщини й клітинки рівного кольору.

Скан таблиці завжди трохи нахилений і вигнутий, причому по-різному в різних місцях аркуша,
тож поворотом його не випрямити. У 1-бітній масці така лінія стає драбинкою, а вектор
малюється зі згладжуванням у будь-якому масштабі.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

RIDGE = 18           # контраст лінії, з якого починаємо її вести
TRACE = 6            # слід блідої лінії після усереднення вздовж неї: шум паперу дає 1-2
RULE_CHROMA = 45     # кольоровіші лінії належать печаткам і підписам
FILL_SPREAD = 40     # найбільший розкид кольору однотонної клітинки
COLOR_JUMP = 50
OVERPRINT = 60       # відмінність друку від заливки під ним
PALE_STEP = 4        # на скільки бліда клітинка темніша за сусідній папір
SAME_FILL = 30       # клітинки з меншою різницею кольору отримують спільний колір
REACH_TONE = 10      # слабша барва між заливкою й лінією таблиці це вже папір
REACH_HUE = 0.45
MOSTLY = 0.55         # частка клітинки, від якої нерівно надрукована заливка вважається суцільною
SAME_HUE = 0.25      # ...якщо й відтінок той самий: блідо-зелена й блідо-блакитна різняться саме ним


@dataclass
class Rule:
    points: np.ndarray   # ламана (N, 2): x, y центра лінії; ціле число = центр пікселя маски
    width: float
    horizontal: bool
    faint: bool = False

    def across(self, along):
        """Поперечна координата лінії для поздовжньої along, з продовженням за кінці."""
        a, c = (self.points[:, 0], self.points[:, 1]) if self.horizontal else (self.points[:, 1], self.points[:, 0])
        k0, k1 = (c[1] - c[0]) / (a[1] - a[0]), (c[-1] - c[-2]) / (a[-1] - a[-2])
        along = np.asarray(along, float)
        return np.where(along < a[0], c[0] + k0 * (along - a[0]),
                        np.where(along > a[-1], c[-1] + k1 * (along - a[-1]), np.interp(along, a, c)))

    @property
    def span(self) -> tuple[float, float]:
        a = self.points[:, 0 if self.horizontal else 1]
        return float(a[0]), float(a[-1])


@dataclass
class Cell:
    corners: np.ndarray  # (4, 2) у тих самих координатах
    color: tuple[int, int, int]


def _odd(x: float) -> int:
    return max(3, int(round(x)) | 1)


# --- лінії. Усі внутрішні функції працюють із горизонтальними; вертикальні це те саме на транспонованому.

@dataclass
class _Trace:
    x: np.ndarray
    y: np.ndarray

    def predict(self, at: float, reach: int, slope: float) -> float:
        """Продовжує лінію від ближчого кінця за нахилом її крайнього відрізка."""
        left = at < self.x[0]
        x, y = (self.x[:reach], self.y[:reach]) if left else (self.x[-reach:], self.y[-reach:])
        if x[-1] - x[0] > reach * 0.6:
            slope = np.polyfit(x, y, 1)[0]
        return float(y.mean() + slope * (at - x.mean()))


def _segments(gray: np.ndarray, ridge: np.ndarray, relative: np.ndarray, dpi: float) -> list[_Trace]:
    length, gap = _odd(dpi * 0.25), max(3, round(dpi * 0.015))
    crest = cv2.dilate(ridge, np.ones((3, 1), np.uint8))
    # На перетині з вертикаллю гребеня немає, але є суцільна темрява.
    on = ((crest >= RIDGE) | (gray < 130)).astype(np.uint8)
    steady = cv2.morphologyEx(on, cv2.MORPH_OPEN, np.ones((1, length), np.uint8)) > 0
    # Обабіч лінії має бути папір або заливка, а в рядку тексту там продовжуються літери.
    busy = cv2.boxFilter((relative < 215).astype(np.float32), -1, (length, 1))
    h, w = gray.shape
    shifted = [cv2.warpAffine(busy, np.float32([[1, 0, 0], [0, 1, s]]), (w, h)) for s in (gap, -gap)]
    alone = np.maximum(*shifted) < 0.3
    seed = (steady & alone & (ridge >= RIDGE * 0.6)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(seed, connectivity=8)
    out = []
    for i in range(1, n):
        x, y, cw, ch, _ = stats[i]
        if cw < length * 0.6 or ch > max(8, cw * 0.06):
            continue
        part = np.where(labels[y:y + ch, x:x + cw] == i, ridge[y:y + ch, x:x + cw], 0).astype(np.float64)
        mass = part.sum(axis=0)
        ok = mass > 0
        ys = y + (part * np.arange(ch)[:, None]).sum(axis=0)[ok] / mass[ok]
        out.append(_Trace(x + np.flatnonzero(ok).astype(float), ys))
    return out


def _evidence(smooth: np.ndarray, gray: np.ndarray, busy: np.ndarray, xs: np.ndarray, ys: np.ndarray, dpi: float) -> np.ndarray:
    """Чи є слід лінії в кожному стовпчику вздовж очікуваного шляху.

    smooth: gray, усереднене вздовж лінії. Без усереднення слідом здавався б звичайний шум паперу.
    busy: частка чорнила вздовж лінії. Якщо воно є й обабіч шляху, це літери, а не лінія.
    """
    h, w = gray.shape
    far = max(4, round(dpi * 0.018))
    xi = np.clip(np.round(xs).astype(int), 0, w - 1)
    at = lambda offsets: np.clip(np.round(ys).astype(int)[None, :] + np.array(offsets)[:, None], 0, h - 1)
    center = smooth[at([-1, 0, 1]), xi].min(axis=0)
    side = np.minimum(smooth[at([-far]), xi], smooth[at([far]), xi])[0]
    # Цифри часто стоять впритул до лінії з одного боку, тому текстом вважаємо лише чорнило з обох.
    letters = np.minimum(busy[at([-far]), xi], busy[at([far]), xi])[0] > 0.4
    return ((side - center >= TRACE) | (gray[at([-1, 0, 1]), xi].min(axis=0) < 130)) & ~letters


def _join(traces: list[_Trace], gray: np.ndarray, relative: np.ndarray, dpi: float) -> list[_Trace]:
    """З'єднує уривки однієї лінії, якщо між ними є хоча б слабкий її слід."""
    if not traces:
        return []
    long = [t for t in traces if t.x[-1] - t.x[0] > dpi]
    slope = float(np.median([np.polyfit(t.x, t.y, 1)[0] for t in long])) if long else 0.0
    smooth = cv2.blur(gray.astype(np.float32), (_odd(dpi * 0.05), 1))
    busy = cv2.boxFilter((relative < 190).astype(np.float32), -1, (_odd(dpi * 0.07), 1))
    sharp = cv2.blur(gray.astype(np.float32), (3, 1))
    reach, near, tolerance = int(dpi), dpi * 0.04, max(2.0, dpi * 0.009)
    chains: list[_Trace] = []
    for t in sorted(traces, key=lambda t: t.x[0]):
        best = None
        for c in chains:
            x0, x1 = c.x[-1], t.x[0]
            if x1 <= x0 - near or x1 - x0 > dpi * 1.5:
                continue
            mid = (x0 + x1) / 2
            error = abs(c.predict(mid, reach, slope) - t.predict(mid, reach, slope))
            if error > tolerance:
                continue
            if x1 - x0 > near:
                xs = np.arange(x0 + 1, x1)
                ys = np.interp(xs, [x0, x1], [c.predict(x0, reach, slope), t.predict(x1, reach, slope)])
                seen = _evidence(smooth, gray, busy, xs, ys, dpi)
                # Суцільний пропуск означає об'єднану клітинку: лінії там справді немає.
                hole = np.diff(np.flatnonzero(np.concatenate([[True], seen, [True]]))).max() - 1
                if seen.mean() < 0.85 or hole > dpi * 0.06:
                    continue
            if best is None or error < best[0]:
                best = (error, c)
        if best:
            c = best[1]
            keep = t.x > c.x[-1]
            c.x, c.y = np.concatenate([c.x, t.x[keep]]), np.concatenate([c.y, t.y[keep]])
        else:
            chains.append(_Trace(t.x, t.y))
    for c in chains:
        # Доводимо кінці туди, де лінія справді закінчується.
        for step in (-1, 1):
            end = c.x[0] if step < 0 else c.x[-1]
            xs = end + step * np.arange(1, int(dpi * 1.5))
            xs = xs[(xs >= 0) & (xs < gray.shape[1])]
            if not len(xs):
                continue
            ys = np.array([c.predict(xs[0], reach, slope), c.predict(xs[-1], reach, slope)])
            ys = np.interp(xs, *((xs[[0, -1]], ys) if step > 0 else (xs[[-1, 0]], ys[::-1])))
            miss = np.convolve(~_evidence(smooth, gray, busy, xs, ys, dpi), np.ones(4), "full")[:len(xs)] >= 3
            stop = max(0, int(np.argmax(miss)) - 3) if miss.any() else len(xs)
            if stop:
                new_x, new_y = xs[:stop], ys[:stop]
                order = slice(None, None, -1) if step < 0 else slice(None)
                pair = (new_x[order], c.x) if step < 0 else (c.x, new_x)
                pair_y = (new_y[order], c.y) if step < 0 else (c.y, new_y)
                c.x, c.y = np.concatenate(pair), np.concatenate(pair_y)
        # Усереднення трохи розтягує лінію, тож кінці звіряємо ще раз коротшим вікном.
        seen = np.flatnonzero(_evidence(sharp, gray, busy, c.x, c.y, dpi))
        if len(seen) > 2:
            c.x, c.y = c.x[seen[0]:seen[-1] + 1], c.y[seen[0]:seen[-1] + 1]
    return chains


def _simplify(t: _Trace, dpi: float) -> np.ndarray:
    """Ламана з кількох точок: повторює вигин аркуша, але не тремтіння сканера."""
    n = max(1, round((t.x[-1] - t.x[0]) / (dpi * 0.8)))
    knots = np.linspace(t.x[0], t.x[-1], n + 1)
    # Найменші квадрати для ламаної з фіксованими вузлами.
    pos = np.clip((t.x - knots[0]) / (knots[1] - knots[0]), 0, n)
    i = np.minimum(pos.astype(int), n - 1)
    f = pos - i
    rows = np.arange(len(t.x))
    a = np.zeros((len(t.x), n + 1))
    a[rows, i], a[rows, i + 1] = 1 - f, f
    # Штраф за злам, щоб вузол без даних поруч не відхилявся.
    bend = np.zeros((max(0, n - 1), n + 1))
    for k in range(n - 1):
        bend[k, k:k + 3] = np.array([1, -2, 1]) * dpi * 0.03
    weight = np.ones(len(t.x))
    for _ in range(3):
        y, *_ = np.linalg.lstsq(np.vstack([a * weight[:, None], bend]),
                                np.concatenate([t.y * weight, np.zeros(len(bend))]), rcond=None)
        weight = 1 / np.maximum(1, np.abs(t.y - a @ y) / 0.5)
    return np.stack([knots, y], axis=1)


def _thickness(gray: np.ndarray, rule: Rule, dpi: float) -> float:
    """Товщина чорної лінії з такою самою кількістю фарби."""
    r = _odd(dpi * 0.02)
    xs = np.arange(*np.round(rule.span), 2).astype(int)
    xs = xs[(xs >= 0) & (xs < gray.shape[1])]
    rows = np.clip(np.round(rule.across(xs)).astype(int)[None, :] + np.arange(-r, r + 1)[:, None], 0, gray.shape[0] - 1)
    profile = gray[rows, xs].astype(np.float32)
    side = np.minimum(profile[0], profile[-1])
    clear = side > 150
    if clear.sum() < 10:
        return 0.0
    p, s = profile[:, clear], side[clear]
    return float(np.median(np.maximum(s - p, 0).sum(axis=0) / np.maximum(s - 17, 1)))


def find_rules(rgb: np.ndarray, gray: np.ndarray, relative: np.ndarray, dpi: float) -> list[Rule]:
    rules: list[Rule] = []
    chroma = rgb.max(axis=2) - rgb.min(axis=2)
    maps = {}
    for horizontal in (True, False):
        g, rel, chr_ = (gray, relative, chroma) if horizontal else (gray.T, relative.T, chroma.T)
        g, rel, chr_ = (np.ascontiguousarray(a) for a in (g, rel, chr_))
        ridge = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, np.ones((_odd(dpi * 0.03), 1), np.uint8))
        maps[horizontal] = (g, cv2.blur(g.astype(np.float32), (3, 1)),
                            cv2.boxFilter((rel < 190).astype(np.float32), -1, (_odd(dpi * 0.07), 1)))
        for t in _join(_segments(g, ridge, rel, dpi), g, rel, dpi):
            if t.x[-1] - t.x[0] < dpi * 0.5:
                continue
            rule = Rule(_simplify(t, dpi), 0.0, True)
            xi = t.x.astype(int)
            yi = np.clip(np.round(rule.across(t.x)).astype(int), 0, g.shape[0] - 1)
            if np.median(chr_[yi, xi]) > RULE_CHROMA:
                continue
            rule.width = _thickness(g, rule, dpi)
            rule.faint = float(np.median(g[yi, xi])) > 190
            rule.horizontal = horizontal
            if not horizontal:
                rule.points = rule.points[:, ::-1]
            rules.append(rule)
    rules = [part for r in rules for part in _proven(r, rules, *maps[r.horizontal], dpi)]
    # Бліда смуга, що не торкається жодної іншої лінії, це тінь краю аркуша, а не таблиця.
    rules = [r for r in rules if not r.faint or any(_crossing(r, o, dpi * 0.04) is not None for o in rules)]
    _snap_ends(rules, dpi)
    _even_widths(rules, dpi)
    return rules


def _crossing(a: Rule, b: Rule, reach: float) -> float | None:
    """Поздовжня координата на a, де її перетинає перпендикулярна b."""
    if a.horizontal == b.horizontal:
        return None
    along = np.mean(a.span)
    for _ in range(3):
        across = float(a.across(along))
        along = float(b.across(across))
    inside = a.span[0] - reach <= along <= a.span[1] + reach and b.span[0] - reach <= across <= b.span[1] + reach
    return along if inside else None


def _proven(r: Rule, rules: list[Rule], gray: np.ndarray, sharp: np.ndarray, busy: np.ndarray, dpi: float) -> list[Rule]:
    """Лишає лише ті відрізки між перетинами, де лінія справді суцільна.

    Без цього вертикаль продовжувалася б крізь об'єднану шапку, чіпляючись за штрихи літер.
    """
    crossings = [c for o in rules if (c := _crossing(r, o, 0)) is not None]
    start, end = r.span
    cuts = [start, *sorted(c for c in crossings if start < c < end), end]
    margin = r.width / 2 + dpi * 0.01
    spans: list[list[float]] = []
    for a, b in zip(cuts, cuts[1:]):
        xs = np.arange(a + margin, b - margin)
        # Короткий хвіст за останнім перетином може бути штрихом літери, що стоїть просто на лінії.
        loose = len(cuts) > 2 and any(v in (start, end) and min((abs(v - c) for c in crossings), default=0) > 2
                                      for v in (a, b))
        if loose and 2 < len(xs) < dpi * 0.25:
            continue
        # Між двома сусідніми перетинами нема чого доводити.
        if len(xs) > 2 and _evidence(sharp, gray, busy, xs, r.across(xs), dpi).mean() < 0.7:
            continue
        if spans and spans[-1][1] == a:
            spans[-1][1] = b
        elif len(xs) > 2:
            spans.append([a, b])
    if spans == [[start, end]]:
        return [r]
    out = []
    along = r.points[:, 0 if r.horizontal else 1]
    for a, b in spans:
        x = np.concatenate([[a], along[(along > a + 1) & (along < b - 1)], [b]])
        points = np.stack([x, r.across(x)], axis=1)
        out.append(Rule(points if r.horizontal else points[:, ::-1], r.width, r.horizontal, r.faint))
    return out


def _snap_ends(rules: list[Rule], dpi: float) -> None:
    """Кінець лінії, що майже торкається перпендикулярної, стає точно на неї."""
    reach = dpi * 0.04
    for r in rules:
        axis = 0 if r.horizontal else 1
        for end in (0, -1):
            along, across = r.points[end, axis], r.points[end, 1 - axis]
            near = [float(o.across(across)) for o in rules
                    if o.horizontal != r.horizontal and o.span[0] - reach <= across <= o.span[1] + reach]
            near = [c for c in near if abs(c - along) <= reach]
            if near:
                target = min(near, key=lambda c: abs(c - along))
                r.points[end] = (target, r.across(target)) if r.horizontal else (r.across(target), target)


def _even_widths(rules: list[Rule], dpi: float) -> None:
    """Зводить товщини сторінки до двох: звичайна лінія і товста рамка."""
    if not rules:
        return
    width = np.array([r.width for r in rules])
    length = np.array([r.span[1] - r.span[0] for r in rules])
    order = np.argsort(width)
    half = np.searchsorted(np.cumsum(length[order]), length.sum() / 2)
    typical = float(width[order][min(half, len(width) - 1)])
    common = max(typical, dpi * 0.4 / 72)
    thick = width > typical * 1.45
    frame = max(float(np.median(width[thick])), common * 1.5) if thick.any() else common
    for r, is_thick in zip(rules, thick):
        # Ще товстіші смуги рідкісні, їм лишаємо власну товщину.
        r.width = common if not is_thick else r.width if r.width > frame * 1.6 else frame


def draw_rules(rules: list[Rule], shape: tuple[int, int], extra: float, horizontal: bool | None = None) -> np.ndarray:
    """Маска смуг завширшки width + 2 * extra навколо ліній."""
    mask = np.zeros(shape, np.uint8)
    for r in rules:
        if horizontal is None or r.horizontal == horizontal:
            half = r.width / 2 + extra
            shift = np.array([0, half]) if r.horizontal else np.array([half, 0])
            poly = np.concatenate([r.points - shift, (r.points + shift)[::-1]])
            cv2.fillPoly(mask, [np.round(poly * 16).astype(np.int32)], 1, shift=4)
    return mask.astype(bool)


def erase_rules(text: np.ndarray, rules: list[Rule], dpi: float) -> np.ndarray:
    """Прибирає з маски пікселі ліній, не чіпаючи літер, які лінію перетинають або торкаються."""
    if not rules:
        return text
    extra = max(1.5, dpi * 0.007)
    bands = {h: draw_rules(rules, text.shape, extra, h) for h in (True, False)}
    both = bands[True] | bands[False]
    rest = text & ~both
    out = text & ~both
    r = int(np.ceil(extra * 2 + max(x.width for x in rules))) + 1
    for h, band in bands.items():
        # Літера виходить за смугу, тож у її стовпчику чорнило є і поруч зі смугою.
        kernel = np.ones((2 * r + 1, 1) if h else (1, 2 * r + 1), np.uint8)
        crossing = cv2.dilate(rest.astype(np.uint8), kernel) > 0
        out |= text & band & ~bands[not h] & crossing
    # Крихти, що лишилися від країв самої лінії. Крапка чи кома поруч від лінії відокремлена, тож лишається.
    n, labels, stats, _ = cv2.connectedComponentsWithStats(out.astype(np.uint8), connectivity=8)
    near = cv2.dilate(both.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    outside = np.bincount(labels[out & ~near], minlength=n)
    erased = cv2.dilate((text & both).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    touching = np.bincount(labels[out & erased], minlength=n) > 0
    keep = (outside > 0) | ~touching
    keep[0] = False
    return keep[labels]


def drop_inside(mask: np.ndarray, rules: list[Rule], dpi: float) -> np.ndarray:
    """Прибирає з маски кольору уривки самих ліній: вони вже намальовані вектором."""
    if not rules or not mask.any():
        return mask
    zone = draw_rules(rules, mask.shape, dpi * 0.012)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    inside = np.bincount(labels[zone], minlength=n)
    keep = inside < 0.8 * stats[:, cv2.CC_STAT_AREA]
    keep[0] = False
    return keep[labels]


# --- клітинки

def _side(rules: list[Rule], horizontal: bool, along: tuple[float, float], across: float, reach: float):
    """Лінія таблиці, що збігається з краєм клітинки."""
    mid = sum(along) / 2
    near = [r for r in rules if r.horizontal == horizontal and r.span[0] - reach <= mid <= r.span[1] + reach
            and abs(float(r.across(mid)) - across) <= reach]
    return min(near, key=lambda r: abs(float(r.across(mid)) - across)) if near else None


def _edge(mask: np.ndarray, first: bool) -> tuple[float, float]:
    """Пряма краю фігури: зсув і нахил крайнього пікселя по рядках."""
    rows = np.flatnonzero(mask.any(axis=1))
    cut = len(rows) // 6
    rows = rows[cut:len(rows) - cut]
    part = mask[rows]
    pos = part.argmax(axis=1) if first else part.shape[1] - part[:, ::-1].argmax(axis=1)
    # Нахил надійний лише на довгому краї.
    slope = np.polyfit(rows, pos, 1)[0] if len(rows) > 150 else 0.0
    return float(np.median(pos - slope * rows)) - 0.5, float(slope)


def _same_fill(a: np.ndarray, b: np.ndarray) -> bool:
    """Той самий колір заливки: густота фарби на скані гуляє, а її відтінок ні."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    if np.abs(a - b).max() > SAME_FILL:
        return False
    # У майже білих клітинок відтінок випадковий, тож для них суворіша сама різниця.
    if min(np.linalg.norm(255 - a), np.linalg.norm(255 - b)) < 20:
        return bool(np.abs(a - b).max() <= SAME_FILL / 2)
    return _hue_gap(a, b) <= SAME_HUE


def _hue_gap(a: np.ndarray, b: np.ndarray) -> float:
    """Різниця відтінків двох заливок. Відтінок це напрямок від білого до кольору."""
    da, db = 255 - np.asarray(a, float), 255 - np.asarray(b, float)
    return float(np.linalg.norm(da / max(np.linalg.norm(da), 1e-3) - db / max(np.linalg.norm(db), 1e-3)))


def _reach_rule(rules: list[Rule], soft: np.ndarray, skip: np.ndarray, box: tuple[int, int, int, int],
                outward: int, color: np.ndarray, dpi: float) -> Rule | None:
    """Лінія таблиці збоку від заливки, якщо аж до неї тягнеться той самий відтінок, хоч і блідіший.

    Сканер передає бліду фарбу нерівно, і знайдена заливка може обірватися посеред клітинки.
    """
    x, y, w, h = box
    mid, edge = y + h / 2, x if outward < 0 else x + w
    ahead = [(outward * (float(v.across(mid)) - edge), v) for v in rules
             if not v.horizontal and v.span[0] <= mid <= v.span[1]]
    gap, rule = min((a for a in ahead if a[0] > 0), key=lambda a: a[0], default=(0, None))
    if rule is None:
        return None
    inset = round(h * 0.2)
    step = max(4, round(dpi * 0.08))
    stop = int(gap - dpi * 0.02)
    for start in range(0, max(stop, 1), step):
        a, b = sorted((edge + outward * start, edge + outward * min(start + step, max(stop, 1))))
        part = np.s_[y + inset:y + h - inset, max(a, 0):b]
        pixels = soft[part][~skip[part]]
        if len(pixels) < 20:                         # суцільна літера: судити ні з чого
            continue
        tone = np.median(pixels, axis=0)
        if np.linalg.norm(255 - tone) < REACH_TONE or _hue_gap(tone, color) > REACH_HUE:
            return None
    return rule


def _stepped(found: list, level: np.ndarray, dpi: float) -> list:
    """Лишає клітинки з різким перепадом яскравості на краю: тінь на папері темнішає поступово.

    Клітинка всередині групи блідих рядків перепаду не має, її визнаємо за вже прийнятою сусідкою.
    """
    near, deep = round(dpi * 0.04), round(dpi * 0.1)
    h, w = level.shape
    accepted = np.zeros(level.shape, bool)
    pending, done = [], []

    def strips(corners):
        x0, y0 = corners.min(axis=0).round().astype(int)
        x1, y1 = corners.max(axis=0).round().astype(int)
        rows, cols = slice(max(0, y0 + near), y1 - near), slice(max(0, x0 + near), x1 - near)
        band = lambda a, b, size: slice(max(0, min(a, size)), max(0, min(b, size)))
        for out, ins in (((y0 - deep, y0 - near), (y0 + near, y0 + deep)), ((y1 + near, y1 + deep), (y1 - deep, y1 - near))):
            yield np.s_[band(*out, h), cols], np.s_[band(*ins, h), cols]
        for out, ins in (((x0 - deep, x0 - near), (x0 + near, x0 + deep)), ((x1 + near, x1 + deep), (x1 - deep, x1 - near))):
            yield np.s_[rows, band(*out, w)], np.s_[rows, band(*ins, w)]

    def accept(cell):
        done.append(cell)
        mask = np.zeros(level.shape, np.uint8)
        cv2.fillPoly(mask, [np.round(cell[0]).astype(np.int32)], 1)
        accepted[mask > 0] = True

    for cell in found:
        pairs = [(o, i) for o, i in strips(cell[0]) if level[o].size and level[i].size]
        if any(np.median(level[o]) - np.median(level[i]) >= PALE_STEP for o, i in pairs):
            accept(cell)
        else:
            pending.append((cell, pairs))
    grown = True
    while grown and pending:
        grown, waiting = False, []
        for cell, pairs in pending:
            if any(accepted[o].mean() > 0.5 and abs(np.median(level[o]) - np.median(level[i])) < PALE_STEP
                   for o, i in pairs):
                accept(cell)
                grown = True
            else:
                waiting.append((cell, pairs))       # не pending.remove(): масиви numpy не можна порівнювати через ==
        pending = waiting
    return done


def complete_cells(pale: np.ndarray, rules: list[Rule], dpi: float) -> np.ndarray:
    """Доповнює бліду заливку до країв клітинки таблиці, якщо її знайдено на більшій частині клітинки.

    Тонер на сірому растрі лягає нерівно, а жирний напис закриває заливку, тож маска виходить щербатою.
    """
    if not pale.any() or len(rules) < 4:
        return pale
    n, labels, stats, _ = cv2.connectedComponentsWithStats(
        (~draw_rules(rules, pale.shape, 1.0)).astype(np.uint8), connectivity=4)
    w, h, area = (stats[:, k] for k in (cv2.CC_STAT_WIDTH, cv2.CC_STAT_HEIGHT, cv2.CC_STAT_AREA))
    # Відкрита з якогось боку ділянка зливається з полями сторінки й на прямокутник не схожа.
    closed = (np.minimum(w, h) >= dpi * 0.06) & (area >= 0.85 * w * h)
    closed &= (stats[:, 0] > 0) & (stats[:, 1] > 0) & (stats[:, 0] + w < pale.shape[1]) & (stats[:, 1] + h < pale.shape[0])
    closed[0] = False
    whole = closed & (np.bincount(labels[pale], minlength=n) >= MOSTLY * area)
    return pale | whole[labels]


def recolor(cells: list[Cell], rgb: np.ndarray, skip: np.ndarray, dpi: float) -> list[Cell]:
    """Ті самі клітинки з кольором, узятим з іншого (вирівняного за папером) зображення."""
    soft = cv2.GaussianBlur(rgb, (0, 0), dpi * 0.006)
    halo = cv2.dilate(skip.astype(np.uint8), np.ones((_odd(dpi * 0.025),) * 2, np.uint8)) > 0
    groups: dict[tuple, list[np.ndarray]] = {}
    for cell in cells:
        area = np.zeros(skip.shape, np.uint8)
        cv2.fillPoly(area, [np.round(cell.corners).astype(np.int32)], 1)
        area = cv2.erode(area, np.ones((_odd(dpi * 0.03),) * 2, np.uint8)) > 0
        groups.setdefault(cell.color, []).append(soft[area & ~halo])
    colors = {}
    for old, pixels in groups.items():
        found = np.concatenate(pixels)
        colors[old] = tuple(int(v) for v in np.round(np.median(found, axis=0))) if len(found) else old
    return [Cell(c.corners, colors[c.color]) for c in cells]


def find_cells(rgb: np.ndarray, fills: np.ndarray, text: np.ndarray, rules: list[Rule],
               dpi: float, min_rules: int = 0, level: np.ndarray | None = None) -> tuple[list[Cell], np.ndarray]:
    """Однотонні прямокутні заливки. Повертає клітинки й маску місць, які вони замінюють.

    min_rules: скільки сторін клітинки мають збігатися з лініями таблиці.
    level: яскравість без літер; якщо задано, на краю клітинки має бути різкий перепад.
    """
    covered = np.zeros(fills.shape, bool)
    if not fills.any():
        return [], covered
    walls = draw_rules(rules, fills.shape, 1.0)
    if level is None:
        # Сусідні заливки різного кольору може розділяти кольорова смуга, а не лінія таблиці.
        # Між блідими такого перепаду не буває: там його дає лише жирний напис, і він розрізав би клітинку.
        wide = cv2.GaussianBlur(rgb, (0, 0), dpi * 0.008)
        jump = cv2.morphologyEx(wide, cv2.MORPH_GRADIENT, np.ones((_odd(dpi * 0.01),) * 2, np.uint8)).max(axis=2)
        walls |= (jump > COLOR_JUMP) & fills
    shape = cv2.morphologyEx((fills & ~walls).astype(np.uint8), cv2.MORPH_OPEN,
                             np.ones((_odd(dpi * 0.05),) * 2, np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(shape, connectivity=4)
    soft = cv2.GaussianBlur(rgb, (0, 0), dpi * 0.006)
    halo = cv2.dilate(text.astype(np.uint8), np.ones((_odd(dpi * 0.025),) * 2, np.uint8)) > 0
    reach = dpi * 0.035
    found = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        m = labels[y:y + h, x:x + w] == i
        if min(w, h) < dpi * 0.06:
            continue
        # Нахил таблиці малий, тому справжня клітинка майже заповнює свій прямокутник.
        box = cv2.minAreaRect(cv2.findNonZero(m.astype(np.uint8)))[1]
        solid = area
        if level is not None and area > 0.5 * box[0] * box[1]:
            # Жирний напис вирізає з короткої блідої клітинки помітну частину, але заливка під ним є.
            solid += (halo[y:y + h, x:x + w] & ~m).sum()
        if solid < 0.85 * box[0] * box[1]:
            continue
        padded = cv2.copyMakeBorder(m.astype(np.uint8), 1, 1, 1, 1, cv2.BORDER_CONSTANT)
        inner = cv2.erode(padded, np.ones((_odd(dpi * 0.02),) * 2, np.uint8))[1:-1, 1:-1] > 0
        inner &= ~halo[y:y + h, x:x + w]
        if inner.sum() < (dpi * 0.04) ** 2:
            continue
        pixels = soft[y:y + h, x:x + w][inner].astype(np.int16)
        color = np.median(pixels, axis=0)
        # Печатка чи підпис на клітинці: лишаємо її растровою, щоб нічого не зафарбувати.
        # Чіткий кольоровий текст не заважає: його знайдено окремо й намальовано поверх.
        off = np.abs(pixels - color).max(axis=1)
        odd, crisp = (off > FILL_SPREAD).mean(), (off > OVERPRINT).mean()
        if odd > 0.02 and (level is not None or odd > 0.2 or crisp < 0.6 * odd):
            continue
        left, right = _edge(m, True), _edge(m, False)
        top, bottom = _edge(m.T, True), _edge(m.T, False)
        sides, ruled = [], 0
        for (offset, slope), horizontal in ((left, False), (right, False), (top, True), (bottom, True)):
            o, a, size = (y, x, w) if horizontal else (x, y, h)
            mid = size / 2
            rule = _side(rules, horizontal, (a, a + size), o + offset + slope * mid, reach)
            if rule is None and not horizontal and level is None:
                rule = _reach_rule(rules, soft, halo, (x, y, w, h), 1 if sides else -1, color, dpi)
            ruled += rule is not None
            if rule is None:
                # Між двома заливками край розмитий: заходимо під сусідню, інакше між ними буде білий просвіт.
                outward = -1 if len(sides) in (0, 2) else 1
                at = int(round(o + offset + slope * mid + outward * dpi * 0.03))
                band = fills[at, x:x + w] if horizontal and 0 <= at < fills.shape[0] else \
                    fills[y:y + h, at] if not horizontal and 0 <= at < fills.shape[1] else np.zeros(1, bool)
                if band.mean() > 0.7:
                    offset += outward * dpi * 0.016
            sides.append(rule.across if rule else lambda t, k=slope, b=o + offset, s=a: b + k * (np.asarray(t, float) - s))
        if ruled < min_rules:
            continue
        corners = []
        for v, hz in ((0, 2), (1, 2), (1, 3), (0, 3)):
            cx, cy = x + w * (v == 1), y + h * (hz == 3)
            for _ in range(3):
                cx, cy = float(sides[v](cy)), float(sides[hz](cx))
            corners.append((cx, cy))
        found.append((np.array(corners), color, area))
    if level is not None:
        found = _stepped(found, level, dpi)

    cells, palette = [], []
    for corners, color, area in sorted(found, key=lambda f: -f[2]):
        for group in palette:
            if _same_fill(group[0][0], color):
                group[0].append(color)
                group[1].append(area)
                group[2].append(corners)
                break
        else:
            palette.append(([color], [area], [corners]))
    mask = np.zeros(fills.shape, np.uint8)
    for colors, areas, shapes in palette:
        shared = tuple(int(v) for v in np.round(np.average(colors, axis=0, weights=areas)))
        for corners in shapes:
            cells.append(Cell(corners, shared))
            cv2.fillPoly(mask, [np.round(corners * 16).astype(np.int32)], 1, shift=4)
    if cells:
        # Разом із розмитим краєм, який сканер лишає за межами клітинки.
        covered = cv2.dilate(mask, np.ones((_odd(dpi * 0.04),) * 2, np.uint8)) > 0
    return cells, covered
