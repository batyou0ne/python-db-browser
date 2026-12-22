"""Command line entry point: python -m dbbrowser [options] [files]"""
from __future__ import annotations

import argparse
import os
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="dbbrowser", description="A Python clone of DB Browser for SQLite")
    parser.add_argument("files", nargs="*", help="database, project, SQL or CSV files to open")
    parser.add_argument("-R", "--read-only", action="store_true", help="open the database read only")
    parser.add_argument("-s", "--sql", action="append", default=[], metavar="FILE", help="execute this SQL file after opening the database")
    parser.add_argument("-t", "--table", help="browse this table after opening the database")
    parser.add_argument("-q", "--quit", action="store_true", help="exit after running the scripts (changes are saved)")
    parser.add_argument("-o", "--option", action="append", default=[], metavar="KEY=VALUE", help="set a preference for this run, e.g. general/language=tr")
    parser.add_argument("-S", "--settings", metavar="FILE", help="use another settings file")
    args = parser.parse_args(argv)

    if args.quit:  # scripting mode needs no window
        return run_scripts(args)

    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication

    from .ui.common import icon
    from .ui.i18n import set_language
    from .ui.settings import DEFAULTS, Settings

    class App(QApplication):
        window = None

        def event(self, e):
            # macOS reports files double-clicked in Finder this way, not as arguments.
            if e.type() == QEvent.Type.FileOpen and self.window and e.file():
                open_file(self.window, e.file())
                return True
            return super().event(e)

    app = App(sys.argv[:1])
    app.setApplicationName("DB Browser")
    settings = Settings(args.settings)
    for item in args.option:
        key, _, value = item.partition("=")
        if key not in DEFAULTS or isinstance(DEFAULTS[key], (list, dict)):
            parser.error(f"unknown option {key}")
        kind = type(DEFAULTS[key])
        try:
            settings[key] = value.lower() in ("1", "true", "yes") if kind is bool else kind(value)
        except ValueError:
            parser.error(f"invalid value for {key}: {value}")
    set_language(settings["general/language"])
    if settings["general/font_size"]:
        font = app.font()
        font.setPointSize(settings["general/font_size"])
        app.setFont(font)

    from .ui.mainwindow import MainWindow
    window = app.window = MainWindow(settings)
    app.setWindowIcon(icon("db-open"))
    window.show()
    for path in args.files:
        open_file(window, path, args.read_only)
    for path in args.sql:
        if window.db.is_open:
            window.import_sql_file(path)
    if args.table:
        obj = next((o for o in window.db.tables(True) if o.name == args.table), None) if window.db.is_open else None
        if obj:
            window.browse_object(obj)
    return app.exec()


def open_file(window, path: str, readonly=False) -> None:
    low = path.lower()
    if low.endswith(".sql"):
        window.sql.open_path(path)
        window.show_tab("query")
    elif low.endswith((".csv", ".tsv")):
        if not window.db.is_open:
            window.db.open(":memory:")
            window.refresh_all()
        window.import_csv([path])
    elif os.path.exists(path):
        window.open_path(path, readonly)
    else:
        window.create_database(path)


def run_scripts(args) -> int:
    from .core.database import Database, Error, NotADatabase
    from .core.transfer import import_sql
    if len(args.files) != 1:
        print("exactly one database is needed with --quit", file=sys.stderr)
        return 2
    db = Database()
    try:
        db.open(args.files[0], args.read_only)
        for path in args.sql:
            with open(path, encoding="utf-8-sig") as f:
                import_sql(db, f.read())
        db.save()
    except (Error, NotADatabase, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
