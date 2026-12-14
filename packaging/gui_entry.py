"""Точка входу для pdfmrc-gui.exe (PyInstaller не запускає модуль пакета з відносними імпортами)."""
import multiprocessing

from pdfmrc.gui import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
