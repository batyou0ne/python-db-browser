import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="session")
def app():
    from PyQt6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication(["test"])


class Asked(list):
    """Records message boxes; 'answers' are used up by confirm and ask_save."""
    answers: list


@pytest.fixture
def asked(monkeypatch):
    from dbbrowser.ui import common
    log = Asked()
    log.answers = []
    monkeypatch.setattr(common, "show_error", lambda _p, m, title=None: log.append(("error", str(m))))
    monkeypatch.setattr(common, "show_info", lambda _p, m, title=None: log.append(("info", str(m))))

    def confirm(_p, m, yes=None):
        log.append(("confirm", m))
        return log.answers.pop(0) if log.answers else True

    def ask_save(_p, m):
        log.append(("save?", m))
        return log.answers.pop(0) if log.answers else "discard"
    monkeypatch.setattr(common, "confirm", confirm)
    monkeypatch.setattr(common, "ask_save", ask_save)
    return log


@pytest.fixture
def win(app, tmp_path, asked, monkeypatch):
    import sys
    from dbbrowser.ui.mainwindow import MainWindow
    from dbbrowser.ui.settings import Settings
    crashes = []
    monkeypatch.setattr(sys, "excepthook", lambda *e: crashes.append(e))
    s = Settings(str(tmp_path / "settings.json"))
    s["browse/filter_delay"] = 0
    w = MainWindow(s)
    w.show()
    w.db.open(":memory:")
    w.db.conn.executescript("""
        CREATE TABLE author(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE book(id INTEGER PRIMARY KEY, title TEXT, year INT, price REAL, cover BLOB, author REFERENCES author(id));
        CREATE VIEW recent AS SELECT id, title FROM book WHERE year > 2000;
        CREATE INDEX by_title ON book(title);
        INSERT INTO author VALUES(1,'Ada'),(2,'Banu');
        INSERT INTO book VALUES(1,'Alpha',1999,10.5,NULL,1),(2,'Beta',2005,20,x'00ff',2),(3,'Gamma',2010,NULL,NULL,1);
    """)
    w.refresh_all()
    app.processEvents()
    yield w
    if w.sql.runner:
        w.sql.runner.wait()
    app.processEvents()
    w.db.close()
    w.close()
    w.deleteLater()
    app.processEvents()
    assert not crashes, crashes
