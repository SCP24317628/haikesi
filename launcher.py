"""PyInstaller bootstrap; the package also supports python -m haikesi."""
from haikesi.main import main

if __name__ == "__main__":
    raise SystemExit(main())
