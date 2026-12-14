import pymupdf
import pytest

from pdfmrc.preview import Pages, save_pages


def test_moving_and_placing():
    p = Pages(5, [0] * 5)
    p.move([1, 2], -1)
    assert p.order == [1, 2, 0, 3, 4]
    p.move([1], -1)                       # уже перша, лишається
    assert p.order == [1, 2, 0, 3, 4]
    p.move([4], 1)
    assert p.order == [1, 2, 0, 3, 4]
    p.place([1], 5)                       # у кінець
    assert p.order == [2, 0, 3, 4, 1]
    p.place([3, 4], 0)                    # на початок, зберігаючи порядок
    assert p.order == [3, 4, 2, 0, 1]
    p.place([3], 2)                       # перед сторінкою на місці 2 (тобто перед 2)
    assert p.order == [4, 3, 2, 0, 1]


def test_rotate_delete_and_nothing_changed():
    p = Pages(3, [0, 90, 0])
    assert not p.changed
    p.rotate([1], 270)
    p.rotate([1], 90)
    assert not p.changed
    p.delete([0])
    assert p.order == [1, 2] and p.changed
    with pytest.raises(ValueError):
        p.delete([1, 2])


def test_saved_file(tmp_path):
    path = tmp_path / "scan.pdf"
    with pymupdf.open() as doc:
        for n in range(4):
            doc.new_page(width=200 + n, height=300).insert_text((20, 50), f"page {n}")
        doc[2].set_rotation(270)
        doc.save(path)
    p = Pages(4, [0, 0, 270, 0])
    p.delete([1])
    p.place([3], 0)
    p.rotate([2], 90)
    p.rotate([0], 180)
    save_pages(path, p)
    with pymupdf.open(path) as doc:
        assert [round(pg.mediabox.width) for pg in doc] == [203, 200, 202]
        assert [pg.rotation for pg in doc] == [0, 180, 0]
    assert not list(tmp_path.glob(".*"))
