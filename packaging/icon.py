"""把 App 圖示存成 .ico（給打包用）。"""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QBuffer, QIODevice  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
from newses.ui.app import draw_icon  # noqa: E402

images = []
for size in (16, 20, 24, 32, 48, 64, 256):
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    draw_icon(size).save(buf, "PNG")
    images.append((size, bytes(buf.data())))
head, body, at = struct.pack("<HHH", 0, 1, len(images)), b"", 6 + 16 * len(images)
for size, png in images:
    head += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), at + len(body))
    body += png
Path(sys.argv[1]).write_bytes(head + body)
