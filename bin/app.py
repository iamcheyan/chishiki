#!/usr/bin/env python3
"""Stable entry point: recover updates before loading the application."""
from pathlib import Path
import runpy

from template_update_bootstrap import recover

ROOT = Path(__file__).resolve().parent.parent

if __name__ == '__main__':
    recover(ROOT)
    runpy.run_path(str(ROOT / 'bin' / 'chishiki_app.py'), run_name='__main__')
