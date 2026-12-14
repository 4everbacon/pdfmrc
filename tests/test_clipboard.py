import struct
import sys

import pytest

from pdfmrc import clipboard
from pdfmrc.preview import insert_at


def test_drop_files_layout(tmp_path):
    a, b = tmp_path / "скан 1.pdf", tmp_path / "b.pdf"
    data = clipboard.drop_files([a, b])
    offset, x, y, nc, wide = struct.unpack("<IiiII", data[:20])
    assert (offset, x, y, nc, wide) == (20, 0, 0, 0, 1)
    names = data[20:].decode("utf-16-le")
    assert names == f"{a.resolve()}\0{b.resolve()}\0\0"


@pytest.mark.skipif(sys.platform != "win32", reason="буфер обміну Windows")
def test_copy_files_round_trip(tmp_path):
    files = [tmp_path / "Акт 1.pdf", tmp_path / "b.pdf"]
    for f in files:
        f.write_bytes(b"%PDF-1.7\n")
    clipboard.copy_files(files)
    assert clipboard.copied_files() == [f.resolve() for f in files]


@pytest.mark.parametrize("order, items, position, expected", [
    ([0, 1, 2, 3, 4], [4], 1, [0, 4, 1, 2, 3]),          # назад
    ([0, 1, 2, 3, 4], [0], 3, [1, 2, 0, 3, 4]),          # уперед: місце рахується в початковому порядку
    ([0, 1, 2, 3, 4], [0, 2], 5, [1, 3, 4, 0, 2]),       # кілька в кінець, взаємний порядок той самий
    ([0, 1, 2, 3, 4], [3, 1], 0, [1, 3, 0, 2, 4]),
    ([0, 1, 2], [1], 1, [0, 1, 2]),                      # на своє ж місце
])
def test_insert_at(order, items, position, expected):
    assert insert_at(order, items, position) == expected
