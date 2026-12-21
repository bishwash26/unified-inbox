"""Entry point for the packaged desktop app (PyInstaller) and for `python desktop/launch.py`."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.desktop import run  # noqa: E402

if __name__ == "__main__":
    run()
