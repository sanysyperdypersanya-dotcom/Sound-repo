"""Точка входу для зібраного exe (PyInstaller). Запускає той самий main()."""

import sys

from sound2mp3.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
