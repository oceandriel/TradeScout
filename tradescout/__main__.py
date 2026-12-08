"""Module entry point for `python -m tradescout`."""

import sys

from tradescout.server import main

if __name__ == "__main__":
    sys.exit(main())
