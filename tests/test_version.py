"""Позначка версії: rel у зібраній програмі, dev під час запуску з коду."""
import sys

import pdfmrc


def test_label_tells_release_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert pdfmrc.version_label() == f"{pdfmrc.__version__} dev"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert pdfmrc.version_label() == f"{pdfmrc.__version__} rel"
