"""pdfmrc: стискання сканованих PDF методом MRC (mixed raster content)."""

import sys

__version__ = "0.5.0"


def version_label() -> str:
    """Версія для показу: «rel» у зібраній програмі з релізу, «dev» під час запуску з вихідного коду.

    Теги й перевірка оновлень користуються самим __version__."""
    return f"{__version__} {'rel' if getattr(sys, 'frozen', False) else 'dev'}"
