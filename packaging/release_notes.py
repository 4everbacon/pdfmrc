"""Записує розділ CHANGELOG.md для вказаної версії у файл (опис релізу): release_notes.py 0.2.0 notes.md"""
import re
import sys
from pathlib import Path

version = sys.argv[1]
text = Path(__file__).parent.parent.joinpath("CHANGELOG.md").read_text(encoding="utf-8")
match = re.search(rf"^## \[?{re.escape(version)}\]?.*?\n(.*?)(?=^## |\Z)", text, re.S | re.M)
notes = match.group(1).strip() if match else f"pdfmrc {version}"
Path(sys.argv[2]).write_text(notes + "\n", encoding="utf-8")
