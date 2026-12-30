"""Module entrypoint for `python3 -m dropin`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
