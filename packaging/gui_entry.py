"""Точка входу для pdfmrc-gui.exe (PyInstaller не запускає модуль пакета з відносними імпортами)."""
from pdfmrc.gui import main

if __name__ == "__main__":
    main()
