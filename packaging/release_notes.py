"""Друкує розділ CHANGELOG.md для вказаної версії: з нього береться опис релізу."""
import re
import sys
from pathlib import Path

version = sys.argv[1]
text = Path(__file__).parent.parent.joinpath("CHANGELOG.md").read_text(encoding="utf-8")
match = re.search(rf"^## \[?{re.escape(version)}\]?.*?\n(.*?)(?=^## |\Z)", text, re.S | re.M)
sys.stdout.reconfigure(encoding="utf-8")
print(match.group(1).strip() if match else f"pdfmrc {version}")
