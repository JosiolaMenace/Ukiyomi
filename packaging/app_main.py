"""Entry point of Ukiyomi.exe (Windows) and Ukiyomi.app (Mac): without arguments, launches the application (otherwise, same commands as python -m ukiyomi)."""
import sys

from ukiyomi.__main__ import main

if __name__ == "__main__":
    main(sys.argv[1:] or ["run"])
