"""Interface translation: English source strings, Turkish catalogue."""
from __future__ import annotations

import os

from PyQt6.QtCore import QLocale

from .tr import TURKISH

LANGUAGES = {"": "System language", "en": "English", "tr": "Türkçe"}
_catalogue: dict[str, str] = {}


def set_language(code: str) -> None:
    global _catalogue
    if not code:
        # LANG is only set in terminals; an app started from Finder asks the system.
        code = (os.environ.get("LANG") or QLocale.system().uiLanguages()[0])[:2].lower()
    _catalogue = TURKISH if code == "tr" else {}


def T(text: str, *args) -> str:
    """Translate *text*; %1, %2... are replaced with *args*."""
    out = _catalogue.get(text, text)
    for i, a in enumerate(args, 1):
        out = out.replace(f"%{i}", str(a))
    return out
