"""Бліді клітинки таблиці: різкий край або прийнята сусідка."""
import numpy as np

from pdfmrc import shapes


def box(x0, y0, x1, y1):
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], float), (240, 240, 240)


def test_pale_rows_without_own_edge_are_accepted_after_their_neighbour():
    """Дві клітинки чекають на сусідку, і першою приймається не перша в черзі: раніше тут падало порівняння масивів."""
    dpi = 100
    level = np.full((500, 400), 200.0)
    level[:60] = 255.0                                   # край є лише зверху, далі рівний тон до кінця сторінки
    top, middle, bottom = box(0, 60, 400, 150), box(0, 150, 400, 240), box(0, 240, 400, 330)
    stranger = box(100, 420, 300, 480)                   # ні краю, ні прийнятої сусідки
    found = shapes._stepped([stranger, bottom, middle, top], level, dpi)
    assert [id(c) for c in found] == [id(top), id(middle), id(bottom)]


def test_fills_are_grouped_by_hue_not_only_by_difference():
    green, blue, deep_blue = (193, 238, 223), (215, 243, 255), (200, 232, 251)
    assert shapes._same_fill(blue, deep_blue)
    assert not shapes._same_fill(green, blue)
    assert not shapes._same_fill((253, 235, 247), (239, 253, 254))      # майже білі рожева й блакитна


def rule(x):
    return shapes.Rule(np.array([[x, 0], [x, 99]], float), 2, horizontal=False)


def test_fill_reaches_the_table_line_only_over_its_own_hue():
    page, skip = np.full((100, 400, 3), 255, np.uint8), np.zeros((100, 400), bool)
    page[:, 200:300] = (205, 235, 252)
    rules, color = [rule(50), rule(350)], np.array((205, 235, 252))
    reach = lambda: shapes._reach_rule(rules, page, skip, (200, 20, 100, 60), -1, color, 300)
    assert reach() is None                              # між заливкою й лінією папір
    page[:, 50:200] = (232, 246, 254)                   # та сама барва, але блідіша
    assert reach() is rules[0]
    page[:, 100:140] = (250, 225, 240)                  # рожева смуга посередині
    assert reach() is None
