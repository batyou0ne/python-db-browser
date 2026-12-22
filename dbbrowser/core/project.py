"""Project files (.sqbpro): an XML document compatible in structure with DB4S.

The database path, its pragmas and the SQL tabs use the original element names.
Browser state that has no common format lives in a JSON element of our own.
"""
from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field


@dataclass
class Project:
    db_path: str = ""
    readonly: bool = False
    attached: list[tuple[str, str]] = field(default_factory=list)       # (schema, path)
    pragmas: dict[str, str] = field(default_factory=dict)
    sql_tabs: list[tuple[str, str, str]] = field(default_factory=list)  # (name, text, file)
    current_sql: int = 0
    main_tab: str = "structure"
    state: dict = field(default_factory=dict)

    def save(self, path: str) -> None:
        base = os.path.dirname(os.path.abspath(path))

        def rel(p):
            try:
                return os.path.relpath(p, base) if p and p != ":memory:" else p
            except ValueError:  # another drive on Windows
                return p
        root = ET.Element("sqlb_project")
        ET.SubElement(root, "db", {"path": rel(self.db_path), "readonly": str(int(self.readonly)), **self.pragmas})
        attached = ET.SubElement(root, "attached")
        for schema, p in self.attached:
            ET.SubElement(attached, "db", schema=schema, path=rel(p))
        window = ET.SubElement(root, "window")
        ET.SubElement(window, "main_tabs", open="structure browser pragmas query",
                      current=str(("structure", "browser", "pragmas", "query").index(self.main_tab)))
        tabs = ET.SubElement(root, "tab_sql")
        for name, text, file in self.sql_tabs:
            el = ET.SubElement(tabs, "sql", name=name, **({"filename": rel(file)} if file else {}))
            el.text = "".join(c for c in text if c in "\t\n\r" or c >= " ")
        ET.SubElement(tabs, "current_tab", id=str(self.current_sql))
        ET.SubElement(root, "py_db_browser").text = json.dumps(self.state, ensure_ascii=True)
        tmp = path + ".part"
        ET.ElementTree(root).write(tmp, encoding="UTF-8", xml_declaration=True)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: str) -> "Project":
        """Raises ValueError for files that are not projects."""
        base = os.path.dirname(os.path.abspath(path))
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError as e:
            raise ValueError(str(e)) from e
        if root.tag != "sqlb_project":
            raise ValueError("Not a project file")

        def full(p):
            return p if not p or p == ":memory:" else os.path.normpath(os.path.join(base, p))
        db = root.find("db")
        attrs = dict(db.attrib) if db is not None else {}
        out = cls(full(attrs.pop("path", "")), attrs.pop("readonly", "0") == "1", pragmas=attrs)
        out.attached = [(e.get("schema", ""), full(e.get("path", ""))) for e in root.findall("attached/db")]
        out.sql_tabs = [(e.get("name", ""), e.text or "", full(e.get("filename", ""))) for e in root.findall("tab_sql/sql")]
        cur = root.find("tab_sql/current_tab")
        main = root.find("window/main_tabs")
        try:
            out.current_sql = int(cur.get("id", "0")) if cur is not None else 0
            names = (main.get("open") or "structure browser pragmas query").split() if main is not None else ["structure"]
            out.main_tab = names[int(main.get("current", "0"))] if main is not None else "structure"
        except (ValueError, IndexError):
            pass
        if out.main_tab not in ("structure", "browser", "pragmas", "query"):
            out.main_tab = "structure"
        try:
            state = json.loads(root.findtext("py_db_browser") or "{}")
            out.state = state if isinstance(state, dict) else {}
        except ValueError:
            pass
        return out
