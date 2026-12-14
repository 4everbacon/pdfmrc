"""Створює pdfmrc/glyphless.ttf — шрифт без видимих гліфів для невидимого текстового шару OCR.

Кожен символ шару показується одним гліфом шириною в пів кегля, а точну ширину слова задає горизонтальне
масштабування. Текст шару має режим 3 (невидимий), тож контур гліфа не малюється ніколи; він лише дає символу
рамку на всю висоту рядка. Без рамки pdfium (переглядач Chrome і Edge) губить текст на повернутих сторінках. Так шар займає сотні байтів на сторінку, а не десятки кілобайтів, як
вбудований справжній шрифт. Запуск (потрібен fonttools): python packaging/make_glyphless_font.py
"""
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

fb = FontBuilder(1000, isTTF=True)
fb.setupGlyphOrder([".notdef", "blank"])  # «blank» — історична назва, гліф 1
fb.setupCharacterMap({0x20: "blank"})
empty = TTGlyphPen(None).glyph()
pen = TTGlyphPen(None)
pen.moveTo((0, 0))
pen.lineTo((0, 1000))
pen.lineTo((500, 1000))
pen.lineTo((500, 0))
pen.closePath()
fb.setupGlyf({".notdef": empty, "blank": pen.glyph()})
fb.setupHorizontalMetrics({".notdef": (500, 0), "blank": (500, 0)})
fb.setupHorizontalHeader(ascent=1000, descent=0)
fb.setupNameTable({"familyName": "GlyphLessFont", "styleName": "Regular"})
fb.setupOS2(sTypoAscender=1000, sTypoDescender=0, usWinAscent=1000, usWinDescent=0, fsType=0)
fb.setupPost()
out = Path(__file__).resolve().parent.parent / "pdfmrc" / "glyphless.ttf"
fb.save(str(out))
print(out, out.stat().st_size, "bytes")
