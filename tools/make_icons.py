"""Рисует иконки приложения (PNG) без сторонних библиотек.

Запуск:  python3 tools/make_icons.py   → app/static/icons/*.png
Рисунок: тёмно-синий фон, три белых столбца (продажи растут) и линия склада.
"""
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "app", "static", "icons")
BG = (0x1F, 0x3A, 0x5F)
FG = (0xFF, 0xFF, 0xFF)
ACCENT = (0x4C, 0xC3, 0x8A)


def png(w, h, pixels):
    raw = b"".join(b"\x00" + bytes(c for px in row for c in px) for row in pixels)
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def rounded(x, y, x0, y0, x1, y1, r):
    """Попадает ли точка в прямоугольник со скруглёнными углами (координаты 0..1)."""
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def draw(size, pad, corner):
    """pad — доля поля вокруг рисунка (для maskable больше); corner — скругление фона (0 — квадрат)."""
    s = 1 - 2 * pad
    bars = [(0.18, 0.56), (0.42, 0.40), (0.66, 0.22)]  # x слева, верх столбца (в долях рисунка)
    ss = 4  # сглаживание: 4×4 подточки
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    x = (px + (sx + 0.5) / ss) / size
                    y = (py + (sy + 0.5) / ss) / size
                    if corner and not rounded(x, y, 0, 0, 1, 1, corner):
                        continue
                    col = BG
                    u, v = (x - pad) / s, (y - pad) / s
                    for bx, top in bars:
                        if rounded(u, v, bx, top, bx + 0.16, 0.74, 0.03):
                            col = FG
                    if rounded(u, v, 0.12, 0.79, 0.88, 0.85, 0.03):
                        col = ACCENT
                    acc[0] += col[0]; acc[1] += col[1]; acc[2] += col[2]; acc[3] += 255
            n = ss * ss
            a = acc[3] / n
            row.append((int(acc[0] / max(1, acc[3] / 255)), int(acc[1] / max(1, acc[3] / 255)),
                        int(acc[2] / max(1, acc[3] / 255)), int(a)) if acc[3] else (0, 0, 0, 0))
        rows.append(row)
    return png(size, size, rows)


os.makedirs(OUT, exist_ok=True)
for name, size, pad, corner in [("icon-192.png", 192, 0.10, 0.18), ("icon-512.png", 512, 0.10, 0.18),
                                ("icon-maskable-512.png", 512, 0.20, 0), ("apple-touch-icon.png", 180, 0.12, 0),
                                ("favicon-32.png", 32, 0.06, 0.18)]:
    open(os.path.join(OUT, name), "wb").write(draw(size, pad, corner))
    print("ok", name)
