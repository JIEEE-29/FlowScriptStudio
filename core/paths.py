"""Centralized path resolution for both source mode and PyInstaller frozen portable builds."""

from __future__ import annotations

import sys
from pathlib import Path

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    # Writable user directory sits right next to FlowScriptStudio.exe
    APP_DIR = Path(sys.executable).resolve().parent
    # Read-only bundled assets (web/, etc.) live in PyInstaller's _internal / _MEIPASS
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR)).resolve()
else:
    APP_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = APP_DIR

WEB_DIR = BUNDLE_DIR / "web" if (BUNDLE_DIR / "web").exists() else APP_DIR / "web"
FLOWS_DIR = APP_DIR / "flows"
TEMPLATES_DIR = APP_DIR / "assets" / "templates"
EXPORTS_DIR = APP_DIR / "exports"
