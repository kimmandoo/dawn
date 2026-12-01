"""Render Dawn's app icons from its single vector mark."""
from pathlib import Path

from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


ROOT = Path(__file__).resolve().parents[1] / "dawn"
SIZE = 1024


def render_icons() -> None:
    renderer = QSvgRenderer(str(ROOT / "logo.svg"))
    if not renderer.isValid():
        raise SystemExit("Cannot render dawn/logo.svg")
    image = QImage(SIZE, SIZE, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter)
    if not image.save(str(ROOT / "icon.png")):
        raise SystemExit("Cannot save dawn/icon.png")
    with Image.open(ROOT / "icon.png") as icon:
        icon.save(ROOT / "icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
        icon.save(ROOT / "icon.icns")
    print("Rendered icon.png, icon.ico and icon.icns from dawn/logo.svg")


if __name__ == "__main__":
    render_icons()
