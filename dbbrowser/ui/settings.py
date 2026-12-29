"""Preferences stored as JSON, with defaults declared in one place."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from PyQt6.QtCore import QStandardPaths

DEFAULTS = {
    "general/location_mode": 0,         # 0 remember, 1 fixed, 2 this session only
    "general/location": "",
    "general/language": "",
    "general/theme": 0,                 # 0 green and white, 1 system, 2 dark, 3 light
    "general/font_size": 0,             # 0 = system default
    "general/max_recent": 10,
    "general/recent": [],
    "general/toolbar_style": 2,
    "general/prompt_save_sql": True,
    "general/extensions": "*.db *.sqlite *.sqlite3 *.db3",
    "general/geometry": "",
    "general/state": "",
    "db/encoding": "UTF-8",
    "db/foreign_keys": True,
    "db/hide_linebreaks": False,
    "db/chunk": 5000,
    "db/default_type": "INTEGER",
    "db/structure_font_size": 0,
    "db/watch_readonly": False,
    "db/search_env": False,
    "db/init_sql": "",
    "browse/font": "",
    "browse/font_size": 0,
    "browse/null_text": "NULL",
    "browse/blob_text": "BLOB",
    "browse/null_fg": "#8a8a8a", "browse/null_bg": "",
    "browse/blob_fg": "#8a8a8a", "browse/blob_bg": "",
    "browse/text_fg": "", "browse/text_bg": "",
    "browse/formatted_fg": "#3178c6", "browse/formatted_bg": "",
    "browse/symbol_limit": 5000,
    "browse/threshold": 100000,
    "browse/show_images": False,
    "browse/word_wrap": False,
    "browse/filter_delay": 250,
    "browse/filter_escape": "\\",
    "sql/font": "",
    "sql/font_size": 13,
    "sql/results_font_size": 0,
    "sql/tab_size": 4,
    "sql/use_tabs": False,
    "sql/wrap": 0,
    "sql/quotes": 0,
    "sql/completion": True,
    "sql/upper_keywords": False,
    "sql/error_indicators": True,
    "sql/horizontal": False,
    "sql/close_buttons": True,
    "sql/colors": {},                   # overrides of the theme's editor colours
    "ext/list": [],
    "ext/disable_regexp": False,
    "ext/extras": True,
    "ext/allow_sql": False,
    "schema/drop": "select",            # what dragging a table inserts: names, select, insert
    "schema/qualified": False,
    "schema/enquoted": True,
    "schema/row_counts": False,
    "editor/auto_switch": True,
    "editor/auto_format": True,
    "editor/word_wrap": True,
    "plot/legend": False,
    "plot/stacked": False,
}

EDITOR_COLORS = {
    "light": {"keyword": "#0b4fa8", "function": "#7a3e9d", "table": "#1f7a72", "comment": "#6b7a6b",
              "identifier": "#8a4b08", "string": "#a3312c", "number": "#8a4b08", "currentline": "#eaf3ee",
              "background": "#ffffff", "foreground": "#1d1f21", "selected_bg": "#bfe0d0",
              "selected_fg": "#1d1f21", "highlight": "#ffe08a"},
    "dark": {"keyword": "#7fb2f0", "function": "#c9a0e0", "table": "#79c7bd", "comment": "#8a968a",
             "identifier": "#e0b070", "string": "#e59a8f", "number": "#e0b070", "currentline": "#2a2e33",
             "background": "#1e2124", "foreground": "#dfe2e5", "selected_bg": "#3b5673",
             "selected_fg": "#ffffff", "highlight": "#7a6420"},
}


class Settings:
    def __init__(self, path: str | None = None):
        if path is None:
            path = os.environ.get("DBBROWSER_SETTINGS") or os.path.join(
                QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericConfigLocation),
                "py-db-browser", "settings.json")
        self.path = Path(path)
        self.values: dict = {}
        self.session_location = ""
        self.load(self.path)

    def load(self, path) -> None:
        try:
            data = json.loads(Path(path).read_text("utf-8"))
        except (OSError, ValueError):
            return
        # Wrongly typed entries of a damaged or foreign file are ignored.
        if isinstance(data, dict):
            self.values.update({k: v for k, v in data.items() if k in DEFAULTS and type(v) is type(DEFAULTS[k])})

    def save(self, path=None) -> None:
        target = Path(path or self.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(self.values, indent=1, ensure_ascii=False), "utf-8")
        os.replace(tmp, target)

    def __getitem__(self, key):
        return self.values[key] if key in self.values else copy.deepcopy(DEFAULTS[key])

    def __setitem__(self, key, value) -> None:
        if key not in DEFAULTS:
            raise KeyError(key)
        self.values[key] = value

    def start_dir(self) -> str:
        mode = self["general/location_mode"]
        return (self.session_location if mode == 2 else self["general/location"]) or str(Path.home())

    def used_dir(self, file_path: str) -> None:
        folder = os.path.dirname(os.path.abspath(file_path))
        mode = self["general/location_mode"]
        if mode == 0:
            self["general/location"] = folder
        elif mode == 2:
            self.session_location = folder
