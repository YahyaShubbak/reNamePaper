"""Startet ReNamePaper (siehe [tool.launcher] in pyproject.toml).

Liegt neben dem Paket, weil Python den Ordner des Skripts durchsucht, den aktuellen Ordner aber nicht.
"""

import sys

from renamepaper.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
