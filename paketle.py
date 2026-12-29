"""Build a double-clickable application: python paketle.py ["App Name"]

Another name is built next to the existing application instead of replacing it.

macOS: dist/DB Browser.app and a zip of it to share. Windows: dist/DB Browser/DB Browser.exe
Each system can only build for itself. Needs: pip install pyinstaller
"""
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = sys.argv[1] if len(sys.argv) > 1 else "DB Browser"
BUNDLE_ID = "org.dbbrowser.python-klon" + ("" if NAME == "DB Browser" else "." + "".join(c for c in NAME.lower() if c.isascii() and c.isalnum()))
MAC = sys.platform == "darwin"


def draw_icon(size: int):
    """A database cylinder on a green tile, drawn on a 1024 grid."""
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
    image = QImage(size, size, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 1024, size / 1024)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#1d5a49"))
    p.drawRoundedRect(QRectF(100, 100, 824, 824), 185, 185)
    left, width, top, bottom, h = 292, 440, 330, 700, 130
    body = QPainterPath(QPointF(left, top))
    body.lineTo(left, bottom)
    body.arcTo(QRectF(left, bottom - h / 2, width, h), 180, 180)
    body.lineTo(left + width, top)
    p.setBrush(QColor("#ffffff"))
    p.drawPath(body)
    p.setBrush(QColor("#f2b632"))
    p.drawEllipse(QRectF(left, top - h / 2, width, h))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#1d5a49"), 26, cap=Qt.PenCapStyle.FlatCap))
    for y in (453, 576):
        p.drawArc(QRectF(left, y - h / 2, width, h), 180 * 16, 180 * 16)
    p.end()
    return image


def make_icon(folder: Path) -> Path:
    if not MAC:
        path = folder / "icon.ico"
        draw_icon(256).save(str(path))
        return path
    iconset = folder / "icon.iconset"
    iconset.mkdir()
    for size in (16, 32, 128, 256, 512):
        draw_icon(size).save(str(iconset / f"icon_{size}x{size}.png"))
        draw_icon(size * 2).save(str(iconset / f"icon_{size}x{size}@2x.png"))
    subprocess.run(["iconutil", "-c", "icns", iconset], check=True)
    return folder / "icon.icns"


def finish_mac(app: Path) -> None:
    """Declare languages and file types, then sign again because Info.plist changed."""
    path = app / "Contents/Info.plist"
    info = plistlib.loads(path.read_bytes())
    info.update({
        "CFBundleDisplayName": NAME,
        "CFBundleShortVersionString": "1.0",
        "CFBundleLocalizations": ["en", "tr"],
        "NSHighResolutionCapable": True,
        "NSRequiresAquaSystemAppearance": False,
        "CFBundleDocumentTypes": [{
            "CFBundleTypeName": kind, "CFBundleTypeRole": "Editor",
            "LSHandlerRank": "Alternate", "CFBundleTypeExtensions": extensions,
        } for kind, extensions in (
            ("SQLite", ["db", "db3", "sqlite", "sqlite3", "sqbpro"]), ("SQL / CSV", ["sql", "csv", "tsv"]))],
    })
    path.write_bytes(plistlib.dumps(info))
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)


def main() -> None:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    # Built outside the project: folders synced by iCloud add attributes that break signing.
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        start = tmp / "start.py"
        start.write_text("import sys\nfrom dbbrowser.__main__ import main\nsys.exit(main())\n")
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--log-level", "WARN",
            "--name", NAME, "--icon", make_icon(tmp), "--paths", ROOT,
            "--collect-submodules", "dbbrowser", "--exclude-module", "pyqtgraph.opengl", "--hidden-import", "sqlcipher3",
            "--osx-bundle-identifier", BUNDLE_ID,
            "--exclude-module", "tkinter", "--exclude-module", "pytest", "--exclude-module", "matplotlib",
            "--distpath", tmp / "dist", "--workpath", tmp / "build", "--specpath", tmp, start,
        ], check=True, cwd=tmp)
        name = NAME + (".app" if MAC else "")
        built, target = tmp / "dist" / name, dist / name
        if MAC:
            finish_mac(built)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(built, target, symlinks=True)
        if MAC:
            archive = dist / f"{NAME}.zip"
            archive.unlink(missing_ok=True)
            subprocess.run(["ditto", "-c", "-k", "--keepParent", built, archive], check=True)
    print("Hazır:", target)


if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    main()
