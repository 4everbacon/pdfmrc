"""Розкладання сторінки на шари MRC: текст, кольорове чорнило, фон."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .shapes import OVERPRINT, Cell, Rule, complete_cells, draw_rules, drop_inside, erase_rules, \
    find_cells, find_rules, recolor

NEAR_STAMP_SAT = 10
FILL_CONTRAST = 110
DARK_FILL = 90
WEAK_FILL = 247        # світліша частина заливки, яка торкається впевнено знайденої
WEAK_CHROMA = 14       # ...якщо вона кольорова, а не просто пожовклий папір
PALE_CONTRAST = 90
PALE_INK = 190
PALE_CORE = 130        # літера на блідій заливці має хоч одне таке темне місце, а зерно растру ні
PALE_MARK = 20         # слабкий штрих на блідій клітинці темніший за неї щонайменше на стільки
PALE_LEVEL = 5         # на скільки бліда заливка темніша за папір
LINE_CONTRAST = 18
FAINT_RELIEF = 8
FAINT_LEVEL = 228
TINT_CHROMA = 22


@dataclass(frozen=True)
class Params:
    text_dpi: int = 300        # 0 = роздільність оригіналу
    bg_dpi: int = 50
    bg_quality: int = 30
    color_dpi: int = 100
    color_quality: int = 45
    threshold: int = 65        # межа між чорнилом (0) і папером (100); більше = жирніші літери
    min_contrast: int = 40     # слабші за це відхилення від паперу вважаються шумом (0-255)
    sat_threshold: int = 45    # насиченість (0-255), від якої чорнило вважається кольоровим
    despeckle: int = 80       # мінімальна «маса» цятки: сума темноти пікселів на 200 dpi
    text_color: int = 0x11


@dataclass
class Layers:
    text: np.ndarray           # bool, роздільність маски
    color_mask: np.ndarray     # bool, роздільність маски
    color: np.ndarray | None   # RGB, None якщо кольору на сторінці немає
    background: np.ndarray     # RGB
    rules: list[Rule] = field(default_factory=list)
    cells: list[Cell] = field(default_factory=list)


def _odd(x: float) -> int:
    return max(3, int(round(x)) | 1)


def flatten(rgb: np.ndarray, dpi: float, tinted: np.ndarray | None = None) -> np.ndarray:
    """Ділить зображення на розмитий фон, щоб папір став рівномірно білим.

    tinted: відомі бліді заливки, які не можна прийняти за пожовклий папір.
    """
    small_dpi = 50
    k = min(1.0, small_dpi / dpi)
    small = cv2.resize(rgb, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    # Замикання прибирає літери й лінії, лишаючи рівень паперу.
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(small_dpi * 0.3),) * 2)
    paper = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel)
    # Заливки таблиць не є папером: поділивши на них, ми б їх вибілили.
    lo, hi = paper.min(axis=2).astype(np.int16), paper.max(axis=2).astype(np.int16)
    white = np.percentile(lo, 95)
    is_paper = (hi - lo < 14) & (lo > white * 0.88)
    if tinted is not None:
        size = is_paper.shape[::-1]
        is_paper &= cv2.resize(tinted.astype(np.float32), size, interpolation=cv2.INTER_AREA) < 0.01
    # Край заливки змішаний із папером і тягнув би її тон усередину сторінки.
    inner = cv2.erode(is_paper.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)
    is_paper = inner if inner.any() else is_paper
    if not is_paper.any():
        return rgb
    h, w = is_paper.shape
    paper = cv2.GaussianBlur(_fill_outside(paper, is_paper, (w, h)), (0, 0), 5)
    paper = cv2.resize(paper, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)
    return cv2.divide(rgb, np.maximum(paper, 120), scale=255)


def darkness_image(rgb: np.ndarray) -> np.ndarray:
    """Сіре зображення, у якому бліде кольорове чорнило так само темне, як у своєму найтемнішому каналі."""
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    return np.minimum(gray, cv2.add(rgb.min(axis=2), 12))


def find_fills(rgb: np.ndarray, dpi: float) -> tuple[np.ndarray, np.ndarray]:
    """Шукає суцільні заливки, ширші за будь-який штрих.

    Повертає (маска заливок, підкладка): підкладка це зображення без тонких темних деталей.
    """
    k = _odd(dpi * 0.06)
    soft = cv2.GaussianBlur(rgb, (0, 0), dpi * 0.004)
    under = cv2.morphologyEx(soft, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    mask = (darkness_image(under) < 235).astype(np.uint8)
    # Обідок печатки буває до 2 мм завширшки; заливкою вважаємо лише ширше.
    kernel = np.ones((_odd(dpi * 0.1),) * 2, np.uint8)
    wide = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    if wide.any():
        # Блідий рядок таблиці лежить на самій межі порогу й розпадався б на шматки з темними краями.
        # Тому, де заливку знайдено впевнено, беремо її всю, разом зі світлішими місцями того самого рядка.
        # Колір міряємо після розмиття: поодиноке зерно сканера теж кольорове.
        tone = cv2.GaussianBlur(under, (0, 0), dpi * 0.02)
        weak = (darkness_image(tone) < WEAK_FILL) & (np.ptp(tone, axis=2) >= WEAK_CHROMA)
        # Але розмиття яскравої клітинки витікає на папір, тож там, де він білий, заливки немає.
        toned = (darkness_image(under) < WEAK_FILL + 4).astype(np.uint8)
        weak &= cv2.morphologyEx(toned, cv2.MORPH_CLOSE, np.ones((_odd(dpi * 0.02),) * 2, np.uint8)) > 0
        weak = cv2.morphologyEx(weak.astype(np.uint8), cv2.MORPH_OPEN, kernel)
        n, labels, area = _components(weak)
        seeds = np.bincount(labels[wide > 0], minlength=n)
        keep = seeds >= 0.05 * area
        keep[0] = False
        wide |= keep[labels].astype(np.uint8)
    return wide.astype(bool), under


def find_pale(gray: np.ndarray, fills: np.ndarray, dpi: float) -> tuple[np.ndarray, np.ndarray]:
    """Можливі майже білі заливки та яскравість паперу без літер.

    Сама лише блідість ненадійна, тому далі перевіряємо, чи це клітинка таблиці.
    """
    # Середнє без літер і ліній: найсвітліші чи найтемніші точки залежали б від зерна.
    ink = cv2.dilate((gray < 170).astype(np.uint8), np.ones((_odd(dpi * 0.015),) * 2, np.uint8))
    plain = (1 - ink).astype(np.float32)
    sigma = dpi * 0.02
    weight = cv2.GaussianBlur(plain, (0, 0), sigma)
    level = np.where(weight > 0.02, cv2.GaussianBlur(gray * plain, (0, 0), sigma) / np.maximum(weight, 0.02), 255)
    pale = ((level < np.percentile(level, 90) - PALE_LEVEL) & ~fills).astype(np.uint8)
    pale = cv2.morphologyEx(pale, cv2.MORPH_OPEN, np.ones((_odd(dpi * 0.1),) * 2, np.uint8))
    return pale.astype(bool), level.astype(np.float32)


def find_marks(rgb: np.ndarray, cells: list, skip: np.ndarray, dpi: float, level: np.ndarray) -> np.ndarray:
    """Слабкі штрихи (олівець, край печатки) на блідих клітинках, які інакше зникли б під заливкою.

    Після легкого розмиття зерно сканера зникає, а суцільний штрих лишається.
    level: яскравість заливки без літер. Тонер лягає нерівно, тож густіша пляма заливки ще не позначка.
    """
    marks = np.zeros(skip.shape, bool)
    if not cells:
        return marks
    smooth = cv2.GaussianBlur(rgb, (0, 0), dpi * 0.0083).astype(np.int16)
    inset = np.ones((_odd(dpi * 0.04),) * 2, np.uint8)
    for cell in cells:
        area = np.zeros(skip.shape, np.uint8)
        cv2.fillPoly(area, [np.round(cell.corners).astype(np.int32)], 1)
        x, y, w, h = cv2.boundingRect(area)
        box = np.s_[y:y + h, x:x + w]
        inside = cv2.erode(cv2.copyMakeBorder(area[box], 1, 1, 1, 1, cv2.BORDER_CONSTANT), inset)[1:-1, 1:-1] > 0
        # Медіана в межах клітинки: ні білий папір поруч, ні сам штрих не зсувають тон заливки.
        tone = cv2.resize(level[box], None, fx=min(1, 50 / dpi), fy=min(1, 50 / dpi), interpolation=cv2.INTER_AREA)
        tone = cv2.resize(cv2.medianBlur(np.clip(tone, 0, 255).astype(np.uint8), 15), (w, h), interpolation=cv2.INTER_LINEAR)
        uneven = np.maximum(int(np.median(tone)) - tone.astype(np.int16), 0)
        dark = (np.array(cell.color) - smooth[box]).max(axis=2) > PALE_MARK + uneven
        marks[box] |= dark & inside & ~skip[box]
    n, labels, stats, _ = cv2.connectedComponentsWithStats(marks.astype(np.uint8), connectivity=8)
    keep = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) >= dpi * 0.04
    keep[0] = False
    return keep[labels]


def find_overprint(rgb: np.ndarray, cells: list, skip: np.ndarray, dpi: float) -> np.ndarray:
    """Кольоровий друк і позначки поверх яскравих клітинок: усе, що виразно відрізняється від кольору заливки."""
    over = np.zeros(skip.shape, bool)
    soft, smooth = (cv2.GaussianBlur(rgb, (0, 0), dpi * s).astype(np.int16) for s in (0.003, 0.0083))
    for cell in cells:
        area = np.zeros(skip.shape, np.uint8)
        cv2.fillPoly(area, [np.round(cell.corners).astype(np.int32)], 1)
        x, y, w, h = cv2.boundingRect(area)
        box = np.s_[y:y + h, x:x + w]
        inside = cv2.erode(cv2.copyMakeBorder(area[box], 1, 1, 1, 1, cv2.BORDER_CONSTANT),
                           np.ones((_odd(dpi * 0.02),) * 2, np.uint8))[1:-1, 1:-1] > 0
        luma = lambda c: c @ np.array([0.299, 0.587, 0.114])
        level = luma(np.array(cell.color, float))

        def far(img):
            off = np.abs(img[box] - np.array(cell.color)).max(axis=2) > OVERPRINT
            # На світлій заливці світліше за неї тільки білий обідок, який лишає зсув кольорів друку.
            return off & (luma(img[box].astype(float)) < level - 15) if level > 150 else off
        # Зерно після розмиття зникає, тож лишаємо тільки те, що тримається на справжньому штриху.
        seed = (far(smooth) & inside & ~skip[box]).astype(np.uint8)
        near = cv2.dilate(seed, np.ones((_odd(dpi * 0.02),) * 2, np.uint8)) > 0
        over[box] |= near & far(soft) & inside & ~skip[box]
    n, labels, area = _components(over)
    keep = area >= (dpi * 0.01) ** 2
    keep[0] = False
    return keep[labels]


def _components(mask: np.ndarray) -> tuple[int, np.ndarray, np.ndarray]:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    return n, labels, stats[:, cv2.CC_STAT_AREA]


def find_ink(gray: np.ndarray, dpi: float, p: Params, fills: np.ndarray,
             pale: np.ndarray, level: np.ndarray | None = None,
             spill: np.ndarray | None = None) -> np.ndarray:
    """Адаптивна бінаризація: поріг посередині між найтемнішим сусідом і папером.

    level: яскравість самої блідої заливки; літеру на ній порівнюємо з нею, а не з білим папером.
    spill: місця поруч із блідими клітинками, куди заходить растр друку. Штрихи там лишаються, зникає саме зерно.
    """
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(dpi * 0.035),) * 2)
    darkest = cv2.erode(gray, kernel)
    darkest = cv2.GaussianBlur(darkest, (0, 0), dpi * 0.006).astype(np.float32)
    halftone = pale if spill is None else pale | spill
    paper = 255 if level is None else np.where(halftone, np.maximum(level, darkest), 255)
    limit = darkest + (paper - darkest) * (p.threshold / 100)
    # Зерно на заливці контрастніше за шум паперу, тому вимога до тексту там суворіша.
    contrast = np.where(fills, FILL_CONTRAST, np.where(pale, max(PALE_CONTRAST, p.min_contrast), p.min_contrast))
    ink = (gray < limit) & (darkest < 255 - contrast)
    # Поруч із літерою чи лінією поріг м'якший, і зерно блідої заливки проходило б його.
    ink &= ~pale | (gray < PALE_INK)
    # Вицвілий штрих поруч із темним не проходить локальний поріг, але він темніший за середнє околу.
    # Розмитий край темної літери, навпаки, світліший за це середнє, тому літери не товщають.
    mean = cv2.GaussianBlur(gray, (0, 0), dpi * 0.01)
    ink |= (cv2.subtract(mean, gray) >= FAINT_RELIEF) & (gray < FAINT_LEVEL) & ~fills & ~pale
    # Крапку в сумі від цятки шуму відрізняє не площа, а площа разом із темнотою.
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink.astype(np.uint8), connectivity=8)
    mass = np.bincount(labels.ravel(), weights=255.0 - gray.ravel(), minlength=n)
    ok = mass >= p.despeckle * (dpi / 200) ** 2
    # Довгий блідий штрих (олівець, підпис) зерном бути не може.
    grain = np.maximum(stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]) < dpi * 0.04
    grain[np.unique(labels[(~halftone & ink) | (ink & (gray < PALE_CORE))])] = False
    ok &= ~grain
    ok[0] = False
    return ok[labels]


def find_lines(gray: np.ndarray, dpi: float) -> np.ndarray:
    """Шукає бліді тонкі лінії таблиць, які попіксельний поріг рве на пунктир.

    Умови навмисно суворі: хибна лінія перекреслила б текст, а це гірше за пунктир.
    """
    length, width, gap = _odd(dpi * 0.25), _odd(dpi * 0.03), max(3, round(dpi * 0.015))
    found = np.zeros(gray.shape, bool)
    for horizontal in (True, False):
        g = gray if horizontal else cv2.transpose(gray)
        ridge = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, np.ones((width, 1), np.uint8))
        crest = cv2.dilate(ridge, np.ones((3, 1), np.uint8))
        # Без розривів на всій довжині вікна: проміжки між літерами цього не проходять.
        steady = cv2.morphologyEx(crest, cv2.MORPH_OPEN, np.ones((1, length), np.uint8)) >= LINE_CONTRAST
        # Обабіч лінії має бути папір, а в рядку тексту там продовжуються літери.
        busy = cv2.boxFilter((g < 225).astype(np.float32), -1, (length, 1))
        alone = np.maximum(cv2.warpAffine(busy, np.float32([[1, 0, 0], [0, 1, gap]]), g.shape[::-1]),
                           cv2.warpAffine(busy, np.float32([[1, 0, 0], [0, 1, -gap]]), g.shape[::-1])) < 0.15
        line = steady & alone & (ridge == crest) & (ridge >= LINE_CONTRAST)
        found |= line if horizontal else line.T
    return found


def find_tint(rgb: np.ndarray, dpi: float) -> np.ndarray:
    """Бліде кольорове чорнило, яке майже не темніше за папір, але має помітний відтінок."""
    chroma = cv2.GaussianBlur(rgb.max(axis=2) - rgb.min(axis=2), (0, 0), dpi * 0.003)
    size = _odd(dpi * 0.035)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    peak = cv2.dilate(chroma, kernel)
    # JPEG розмазує колір темного штриха навколо нього, і без цієї умови заливало б просвіти печатки.
    pale = cv2.erode(darkness_image(rgb), kernel) > 130
    return (chroma >= TINT_CHROMA) & (chroma > peak * 0.45) & pale


def find_colored(rgb: np.ndarray, ink: np.ndarray, dpi: float, p: Params, fills: np.ndarray) -> np.ndarray:
    """Вибирає з чорнила кольорове (печатки, підписи)."""
    hi, lo = rgb.max(axis=2).astype(np.float32), rgb.min(axis=2).astype(np.float32)
    # Знаменник обмежено знизу, бо в майже чорних пікселів HSV-насиченість випадкова.
    raw = (hi - lo) * 255 / np.maximum(hi, 90)
    # Усереднюємо лише по чорнилу: білий папір поруч занижує колір тонких штрихів.
    w = ink.astype(np.float32)
    sigma = dpi * 0.008
    sat = cv2.GaussianBlur(raw * w, (0, 0), sigma) / np.maximum(cv2.GaussianBlur(w, (0, 0), sigma), 1e-3)
    weak = ink & (sat >= p.sat_threshold * 0.5)
    strong = weak & (sat >= p.sat_threshold)
    # Літера на кольоровій клітинці набирається кольору від неї, тож темне на заливці вважаємо текстом.
    dark_on_fill = fills & (hi < 130)
    weak &= ~dark_on_fill
    strong &= ~dark_on_fill
    # Гістерезис: бліді ділянки штриха кольорові, якщо торкаються впевнено кольорових.
    n, labels, area = _components(weak)
    seeds = np.bincount(labels[strong], minlength=n)
    ok = (area >= 4 * (dpi / 200) ** 2) & (seeds > 0)
    ok[0] = False
    colored = ok[labels]
    # Печатки й підписи великі, а кольорові облямівки літер від сканера поодинокі.
    k = _odd(dpi * 0.15)
    zone = cv2.dilate(colored.astype(np.uint8), np.ones((k, k), np.uint8))
    n, labels, _ = _components(zone)
    total = np.bincount(labels[colored], minlength=n)
    near = (total >= 250 * (dpi / 200) ** 2)[labels] & (zone > 0)
    # Поруч із печаткою досить слабкого відтінку: інакше бліді уламки штрихів стали б чорними.
    n, labels, area = _components(ink & near)
    own = np.bincount(labels.ravel(), weights=raw.ravel(), minlength=n) / np.maximum(area, 1)
    touches = np.bincount(labels[colored & near], minlength=n) > 0
    # Окремий елемент судимо за власним кольором, бо згладжений він переймає від сусідньої печатки.
    tinted = np.where(touches[labels], sat >= NEAR_STAMP_SAT, own[labels] >= NEAR_STAMP_SAT * 1.4)
    return near & ink & tinted & ~dark_on_fill


def _fill_outside(img: np.ndarray, weight: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Зменшує img до size із вагами weight, а місця з нульовою вагою заповнює сусідніми."""
    w = weight.astype(np.float32)
    num = cv2.resize(img.astype(np.float32) * w[..., None], size, interpolation=cv2.INTER_AREA)
    den = cv2.resize(w, size, interpolation=cv2.INTER_AREA)
    out = np.zeros_like(num)
    done = den > 1e-4
    out[done] = num[done] / den[done][:, None]
    sigma = 1.0
    while not done.all() and done.any() and sigma <= 16:
        d = done.astype(np.float32)
        a = cv2.GaussianBlur(out * d[..., None], (0, 0), sigma)
        b = cv2.GaussianBlur(d, (0, 0), sigma)
        new = ~done & (b > 1e-3)
        out[new] = a[new] / b[new][:, None]
        done |= new
        sigma *= 2
    # Далекі від чорнила місця не видно, для них досить середнього кольору.
    out[~done] = out[done].mean(axis=0) if done.any() else 255
    return np.clip(out, 0, 255).astype(np.uint8)


def split(rgb: np.ndarray, dpi: float, p: Params) -> Layers:
    h, w = rgb.shape[:2]
    mdpi = p.text_dpi or dpi
    k = mdpi / dpi
    mw, mh = (w, h) if abs(k - 1) < 0.01 else (round(w * k), round(h * k))
    interp = cv2.INTER_LANCZOS4 if k > 1 else cv2.INTER_AREA
    scale = lambda a: a if (mw, mh) == (w, h) else cv2.resize(a, (mw, mh), interpolation=interp)

    def prepare(tinted=None):
        big = scale(flatten(rgb, dpi, tinted))
        gray = darkness_image(big)
        fills, under = find_fills(big, mdpi)
        # Текст на заливці порівнюємо із заливкою, а не з папером.
        # Беремо яскравість, а не найтемніший канал: у яскраво-жовтого він майже чорний і зернистий.
        luma, base = (cv2.cvtColor(a, cv2.COLOR_RGB2GRAY) for a in (big, under))
        relative = np.where(fills, cv2.divide(luma, np.maximum(base, 1), scale=255), gray)
        solid = fills & (under.max(axis=2) < DARK_FILL)
        # На темно-синьому чи бордовому відношення яскравостей випадкове, тому текст там лишаємо в кольорі.
        relative[fills & ~solid & (base < DARK_FILL)] = 255
        return big, gray, fills, solid, relative

    big, gray, fills, solid, relative = prepare()
    # Таблицю малюємо вектором: у масці похила лінія стає драбинкою, а заливка в JPEG плямистою.
    rules = find_rules(big, gray, relative, mdpi)
    # Бліді заливки шукаємо до вибілювання, бо воно сприймає їх як пожовклий папір.
    raw = scale(rgb)
    candidates, level = find_pale(darkness_image(raw), fills, mdpi)
    candidates = complete_cells(candidates, rules, mdpi) & ~fills
    pale_cells, pale = find_cells(raw, candidates, gray < 150, rules, mdpi, min_rules=3, level=level)
    spill = None
    if pale_cells:
        strong = fills
        big, gray, fills, solid, relative = prepare(pale)
        # Без вибілювання тон клітинки часто лягає на сам поріг заливки, і вона розпалася б на шматки.
        # Вона вже визнана цілою, тож заливкою в ній лишається тільки те, що було нею й до того.
        again = pale & fills & ~strong
        fills &= ~again
        solid &= ~again
        relative[again] = gray[again]
        pale_cells = recolor(pale_cells, big, (gray < 150) | fills, mdpi)
        n, labels, _ = _components(candidates)
        touched = np.bincount(labels[pale], minlength=n) > 0
        touched[0] = False
        spill = touched[labels] & ~pale & ~fills
    pale &= ~fills

    ink = find_ink(relative, mdpi, p, fills, pale, level, spill) | (find_lines(relative, mdpi) & ~fills)
    tint = find_tint(big, mdpi) & ~fills & ~pale
    colored = find_colored(big, ink | tint, mdpi, p, fills)
    near_ink = cv2.dilate((ink | (gray < 150)).astype(np.uint8), np.ones((_odd(mdpi * 0.037),) * 2, np.uint8)) > 0
    colored |= find_marks(big, pale_cells, near_ink, mdpi, level)
    text = (ink & ~colored) | solid
    fills &= ~solid
    on_fill = fills & text
    colored = (colored & ~solid) | fills
    ink |= fills | solid | colored | pale

    text = erase_rules(text & ~solid, rules, mdpi) | solid
    cells, covered = find_cells(big, fills, text, rules, mdpi)
    # Запас навколо клітинки прибирає її розмитий край, але не сусідню кольорову смугу.
    paint, core = big, np.zeros(text.shape, np.uint8)
    if cells:
        paint, body = np.zeros(big.shape, np.uint8), np.zeros(text.shape, np.uint8)
        for cell in cells:
            corners, one = np.round(cell.corners).astype(np.int32), np.zeros(text.shape, np.uint8)
            cv2.fillPoly(one, [corners], 1)
            body |= one
            if darkness_image(np.uint8([[cell.color]]))[0, 0] > PALE_INK:
                # Маска заливки не завжди доходить до ліній, і зерно в цій смужці стало б чорними рисками.
                text &= (one == 0) | fills | (gray < PALE_INK)
            core |= cv2.erode(one, np.ones((_odd(mdpi * 0.045),) * 2, np.uint8))
            cv2.polylines(paint, [corners], True, cell.color, _odd(mdpi * 0.06))
            cv2.fillPoly(paint, [corners], cell.color)
        other = np.abs(big.astype(np.int16) - paint).max(axis=2) > 50
        covered &= ~((core == 0) & other & (np.ptp(big, axis=2) > 60))
        # Якщо за межею клітинки заливка триває, сусідня лишилася растровою, і її край прибирати не можна.
        deep = cv2.erode(fills.astype(np.uint8), np.ones((_odd(mdpi * 0.06),) * 2, np.uint8)) > 0
        covered &= ~((body == 0) & deep)
    over = find_overprint(big, cells, draw_rules(rules, text.shape, mdpi * 0.02), mdpi)
    if over.any():
        # Кожен штрих на клітинці цілком або чорний (тоді він уже в тексті), або кольоровий.
        # Попіксельний вибір лишав би в кольорових цифрах щербини, і 6 ставала б схожою на 5.
        n, labels, area = _components(over | (text & (core > 0)))
        printed = np.bincount(labels[text], minlength=n) >= 0.3 * area
        printed[0] = True
        whole = ~printed[labels]
        text &= ~whole
        over &= whole
        on_fill &= text
    cells = pale_cells + cells
    colored = drop_inside(colored & ~(covered & fills) & (core == 0), rules, mdpi) | over

    size = lambda d: (max(1, round(w * d / dpi)), max(1, round(h * d / dpi)))
    color = None
    if colored.any():
        # Темніші пікселі важать більше: світлі краї штрихів розбавили б колір папером.
        depth = (255 - gray.astype(np.float32)) / 255
        if over.any():
            # На заливці край літери має її колір, тож там важить відмінність від заливки.
            depth[over] = (np.abs(big.astype(np.int16) - paint).max(axis=2)[over] / 255.0) ** 3
        halo = cv2.dilate(on_fill.astype(np.uint8), np.ones((_odd(mdpi * 0.01),) * 2, np.uint8))
        color = _fill_outside(big, (colored & (halo == 0)) * depth, size(p.color_dpi))

    grow = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (_odd(mdpi * 0.025),) * 2)
    paper = ~cv2.dilate(ink.astype(np.uint8), grow).astype(bool)
    background = _fill_outside(big, paper, size(p.bg_dpi))
    background[background.min(axis=2) >= 235] = 255
    return Layers(text, colored, color, background, rules, cells)
