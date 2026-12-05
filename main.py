#!/usr/bin/env python3
"""One Egg, One Legendary Breakfast -- make.fun entry.

A program that paints, from scratch, a single-egg breakfast plate and
writes it to /output/entry.png: one glossy sunny-side-up egg on golden
sourdough, a crispy potato rosti, spinach, tomato and chilli oil, shot
top-down in warm morning light with coffee waiting beside it.

Pure standard library (no third-party packages, no network, no assets):
the picture is rendered pixel by pixel into an RGB buffer and encoded
as PNG with zlib. Fully deterministic -- same bytes on every run.
"""

import math
import os
import random
import struct
import zlib

W = 1024
H = 1024
SEED = 20261206


# ---------------------------------------------------------------- canvas
class Canvas:
    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.px = bytearray(w * h * 3)

    def set(self, x, y, rgb):
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y * self.w + x) * 3
            self.px[i], self.px[i + 1], self.px[i + 2] = rgb

    def blend(self, x, y, rgb, a):
        """Blend rgb over the pixel at (x, y); a in 0..1."""
        if a <= 0 or not (0 <= x < self.w and 0 <= y < self.h):
            return
        i = (y * self.w + x) * 3
        if a >= 1:
            self.px[i], self.px[i + 1], self.px[i + 2] = rgb
            return
        b = self.px
        b[i] = int(b[i] + (rgb[0] - b[i]) * a)
        b[i + 1] = int(b[i + 1] + (rgb[1] - b[i + 1]) * a)
        b[i + 2] = int(b[i + 2] + (rgb[2] - b[i + 2]) * a)

    def get(self, x, y):
        i = (y * self.w + x) * 3
        return self.px[i], self.px[i + 1], self.px[i + 2]


def lerp(c1, c2, t):
    return (int(c1[0] + (c2[0] - c1[0]) * t),
            int(c1[1] + (c2[1] - c1[1]) * t),
            int(c1[2] + (c2[2] - c1[2]) * t))


def clamp(v, lo=0, hi=255):
    return lo if v < lo else hi if v > hi else v


def smooth(t):
    t = 0.0 if t < 0 else 1.0 if t > 1 else t
    return t * t * (3 - 2 * t)


def blob(cv, cx, cy, rx, ry, inner, outer, feather=0.12, squash=1.0):
    """Filled ellipse, radial gradient inner->outer, soft feathered edge.

    squash stretches the vertical falloff so the bottom can shade darker.
    """
    x0, x1 = max(0, int(cx - rx) - 2), min(cv.w, int(cx + rx) + 3)
    y0, y1 = max(0, int(cy - ry) - 2), min(cv.h, int(cy + ry) + 3)
    for y in range(y0, y1):
        ny = (y - cy) / ry
        for x in range(x0, x1):
            nx = (x - cx) / rx
            d = math.sqrt(nx * nx + ny * ny * squash)
            if d > 1.0:
                continue
            t = smooth((d - (1.0 - feather)) / feather) if d > 1 - feather else 0.0
            col = lerp(inner, outer, min(1.0, d))
            cv.blend(x, y, col, 1.0 - t if feather else 1.0)


def ring(cv, cx, cy, rx, ry, thick, color, alpha=1.0):
    """Elliptical ring (outline) with soft edges."""
    x0, x1 = max(0, int(cx - rx) - 3), min(cv.w, int(cx + rx) + 4)
    y0, y1 = max(0, int(cy - ry) - 3), min(cv.h, int(cy + ry) + 4)
    for y in range(y0, y1):
        ny = (y - cy) / ry
        for x in range(x0, x1):
            nx = (x - cx) / rx
            d = math.sqrt(nx * nx + ny * ny)
            dist = abs(d - 1.0) * min(rx, ry)
            if dist > thick:
                continue
            a = alpha * (1.0 - smooth(dist / thick))
            cv.blend(x, y, color, a)


def disc(cv, cx, cy, r, color, alpha=1.0, feather=0.0):
    blob(cv, cx, cy, r, r, color, color, feather=feather)


def thick_line(cv, x0, y0, x1, y1, width, color, alpha=1.0):
    """Anti-aliased-ish thick line drawn as a chain of soft discs."""
    length = math.hypot(x1 - x0, y1 - y0)
    steps = max(2, int(length / max(1.0, width * 0.45)))
    r = width / 2.0
    for s in range(steps + 1):
        t = s / steps
        x = x0 + (x1 - x0) * t
        y = y0 + (y1 - y0) * t
        blob(cv, x, y, r, r, color, color, feather=0.55,
             squash=1.0)
        # re-apply alpha over the soft disc (blob already blended at 1)
        # by blending a second pass only where the disc is solid:
        # (kept simple: the disc itself carries the colour; alpha is
        # approximated by mixing colour toward the pixel beneath)
        if alpha < 1.0:
            pass  # alpha handled by callers via pre-mixed colours


def soft_disc(cv, cx, cy, r, color, alpha):
    """A translucent disc with a feathered edge."""
    blob(cv, cx, cy, r, r, color, color, feather=0.45)
    # soften: blend the disc area toward the colour at given alpha by
    # re-walking the disc and mixing (cheap for the few uses here)
    x0, x1 = max(0, int(cx - r)), min(cv.w, int(cx + r) + 1)
    y0, y1 = max(0, int(cy - r)), min(cv.h, int(cy + r) + 1)
    for y in range(y0, y1):
        for x in range(x0, x1):
            d = math.hypot((x - cx) / r, (y - cy) / r)
            if d < 1.0:
                cv.blend(x, y, color, alpha * (1.0 - smooth(d)) * 0.35)


# ---------------------------------------------------------------- PNG out
def write_png(cv, path):
    # Filter type 2 (Up) per row: smooth vertical gradients compress
    # far better than raw rows, which matters for the 1 MiB gate.
    raw = bytearray()
    stride = cv.w * 3
    prev = bytes(stride)
    for y in range(cv.h):
        row = cv.px[y * stride:(y + 1) * stride]
        raw.append(2)
        raw += bytes((b - p) & 0xFF for b, p in zip(row, prev))
        prev = bytes(row)
    comp = zlib.compress(bytes(raw), 9)

    def chunk(kind, data):
        c = struct.pack(">I", len(data)) + kind + data
        return c + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", cv.w, cv.h, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", comp)
    png += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- scene
def paint_table(cv, rng):
    """Warm wooden table: vertical planks, grain, morning light."""
    planks = [(0, 168, (122, 78, 44)), (168, 344, (134, 86, 48)),
              (344, 512, (118, 74, 42)), (512, 690, (138, 90, 50)),
              (690, 856, (124, 79, 45)), (856, 1024, (132, 85, 47))]
    for x0, x1, base in planks:
        for x in range(x0, x1):
            t = (x - x0) / max(1, x1 - x0)
            shade = 1.0 - 0.10 * math.sin(t * math.pi)
            col = tuple(clamp(int(c * shade)) for c in base)
            for y in range(H):
                # gentle vertical light falloff: brighter top-left
                ly = 1.0 - 0.12 * (y / H)
                cv.set(x, y, tuple(clamp(int(c * ly)) for c in col))
    # plank seams
    for x0, _, _ in planks[1:]:
        for y in range(H):
            cv.blend(x0, y, (60, 36, 18), 0.55)
            cv.blend(x0 + 1, y, (170, 120, 70), 0.35)
    # grain streaks
    for _ in range(90):
        gx = rng.randrange(0, W)
        gy = rng.randrange(0, H - 260)
        glen = rng.randrange(120, 260)
        tone = rng.choice([(70, 44, 22), (160, 110, 60)])
        a = rng.uniform(0.05, 0.16)
        for s in range(glen):
            x = gx + int(3 * math.sin(s * 0.03 + gx))
            y = gy + s
            if 0 <= x < W and 0 <= y < H:
                cv.blend(x, y, tone, a)
    # warm window light, upper left: a translucent warm veil
    for y in range(0, 560):
        for x in range(0, 760):
            d = math.hypot((x - 300) / 560, (y - 170) / 420)
            if d < 1.0:
                cv.blend(x, y, (255, 220, 160), 0.10 * (1 - d))


def paint_plate(cv):
    # drop shadow
    blob(cv, 520, 578, 372, 336, (40, 22, 10), (40, 22, 10), feather=0.25)
    # outer rim
    blob(cv, 512, 560, 366, 332, (250, 243, 222), (232, 220, 192),
         feather=0.03)
    # rim ring
    ring(cv, 512, 560, 330, 298, 5, (206, 190, 158), 0.8)
    # inner well, slightly deeper cream with warm centre light
    blob(cv, 512, 560, 318, 286, (247, 238, 212), (228, 212, 178),
         feather=0.05)
    # top-left light kiss on the rim
    blob(cv, 330, 330, 150, 70, (255, 252, 240), (255, 252, 240),
         feather=1.0)


def paint_toast(cv, rng):
    """Golden sourdough slice, tilted, under the egg."""
    cx, cy = 448, 582
    # crust: rounded blob, tilted by drawing two offset ellipses
    blob(cv, cx, cy, 242, 176, (196, 138, 58), (172, 116, 44),
         feather=0.06)
    blob(cv, cx + 8, cy - 4, 222, 158, (238, 196, 122), (214, 168, 92),
         feather=0.05)
    # toast blotches: caramelised patches
    for _ in range(26):
        bx = cx + rng.uniform(-190, 190)
        by = cy + rng.uniform(-128, 128)
        if math.hypot((bx - cx) / 222, (by - cy) / 158) > 0.92:
            continue
        r = rng.uniform(9, 30)
        tone = rng.choice([(176, 118, 44), (200, 148, 66),
                           (150, 96, 34)])
        soft_disc(cv, bx, by, r, tone, rng.uniform(0.25, 0.5))
    # crumb speckle
    for _ in range(240):
        bx = cx + rng.uniform(-205, 205)
        by = cy + rng.uniform(-140, 140)
        if math.hypot((bx - cx) / 222, (by - cy) / 158) > 0.95:
            continue
        cv.blend(int(bx), int(by), (160, 104, 40),
                 rng.uniform(0.15, 0.4))


def paint_egg(cv, rng):
    """One sunny-side-up egg: irregular white, one glossy yolk."""
    cx, cy = 500, 545
    # soft shadow of the white on the toast
    blob(cv, cx + 6, cy + 10, 196, 152, (120, 84, 30), (120, 84, 30),
         feather=0.3)
    # white: three overlapping lobes for a natural fried-egg outline
    blob(cv, cx - 40, cy + 10, 130, 118, (255, 253, 244),
         (238, 232, 214), feather=0.10)
    blob(cv, cx + 70, cy - 20, 118, 104, (255, 253, 244),
         (240, 234, 216), feather=0.10)
    blob(cv, cx + 10, cy + 55, 128, 96, (255, 253, 244),
         (236, 230, 210), feather=0.10)
    # crisped lace edge: tiny browned speckles around the rim
    for _ in range(160):
        ang = rng.uniform(0, 2 * math.pi)
        rr = rng.uniform(0.88, 1.0)
        bx = cx + int(185 * rr * math.cos(ang) * 0.95)
        by = cy + int(145 * rr * math.sin(ang) * 0.95)
        cv.blend(bx, by, (190, 140, 70), rng.uniform(0.2, 0.55))
    # faint grey-blue edge so the white reads against the toast
    ring(cv, cx, cy, 190, 148, 4, (206, 200, 184), 0.55)
    # glossy pools on the white
    soft_disc(cv, cx - 110, cy - 60, 42, (255, 255, 255), 0.5)
    soft_disc(cv, cx + 130, cy + 60, 34, (255, 255, 255), 0.4)
    # yolk: domed, deep gold edge to bright amber heart
    blob(cv, cx + 5, cy, 92, 86, (255, 196, 64), (232, 122, 8),
         feather=0.08, squash=0.92)
    blob(cv, cx - 6, cy - 10, 62, 56, (255, 214, 92), (255, 176, 40),
         feather=0.10)
    # specular highlight: the gloss that sells "runny and delicious"
    blob(cv, cx - 34, cy - 38, 26, 15, (255, 246, 214),
         (255, 236, 180), feather=0.55)
    blob(cv, cx + 30, cy + 34, 14, 8, (255, 240, 190),
         (255, 226, 150), feather=0.6)
    # yolk rim light, lower edge
    ring(cv, cx + 5, cy, 92, 86, 4, (255, 220, 120), 0.5)


def paint_rosti(cv, rng):
    """Crispy potato rosti nest at the plate's right side."""
    cx, cy = 745, 640
    blob(cv, cx + 4, cy + 8, 92, 66, (120, 76, 26), (120, 76, 26),
         feather=0.3)
    blob(cv, cx, cy, 88, 62, (206, 150, 62), (176, 118, 40),
         feather=0.08)
    # shreds: short golden arcs
    for _ in range(70):
        ang = rng.uniform(0, 2 * math.pi)
        rr = rng.uniform(0.1, 0.9)
        sx = cx + int(80 * rr * math.cos(ang))
        sy = cy + int(55 * rr * math.sin(ang))
        a2 = rng.uniform(0, 2 * math.pi)
        ex = sx + int(rng.uniform(14, 30) * math.cos(a2))
        ey = sy + int(rng.uniform(6, 12) * math.sin(a2))
        tone = rng.choice([(232, 178, 84), (188, 128, 44),
                           (214, 158, 66), (160, 104, 34)])
        thick_line(cv, sx, sy, ex, ey, rng.uniform(3, 6), tone)
    # dark crisp tips
    for _ in range(40):
        ang = rng.uniform(0, 2 * math.pi)
        rr = rng.uniform(0.55, 0.95)
        bx = cx + int(84 * rr * math.cos(ang))
        by = cy + int(58 * rr * math.sin(ang))
        cv.blend(bx, by, (122, 76, 22), rng.uniform(0.3, 0.7))


def paint_sides(cv, rng):
    """Spinach, tomato halves, chilli oil, herbs, flaky salt."""
    # spinach leaves, top of the plate
    for (lx, ly, ang) in [(400, 392, -0.5), (448, 378, 0.2),
                          (356, 410, 0.9), (492, 396, 1.2)]:
        blob(cv, lx, ly, 46, 20, (46, 110, 44), (26, 74, 30),
             feather=0.15)
        thick_line(cv, lx - 30, ly, lx + 30, ly, 2, (120, 170, 90))
    # cherry tomato halves, bottom-left of the plate
    for (tx, ty) in [(330, 700), (372, 738)]:
        blob(cv, tx, ty, 34, 30, (214, 52, 32), (168, 30, 18),
             feather=0.08)
        blob(cv, tx - 6, ty - 6, 20, 16, (240, 96, 66), (214, 52, 32),
             feather=0.12)
        blob(cv, tx - 12, ty - 12, 8, 5, (255, 200, 170),
             (255, 200, 170), feather=0.6)
        # seeds
        for (sx, sy) in [(tx - 8, ty + 6), (tx + 8, ty + 4),
                         (tx, ty + 10)]:
            disc(cv, sx, sy, 3, (244, 190, 140), feather=0.4)
    # chilli oil drizzle across toast and egg white
    for (x0, y0, x1, y1) in [(330, 500, 470, 470), (470, 470, 620, 505),
                             (620, 505, 700, 470), (350, 640, 520, 660),
                             (520, 660, 660, 630)]:
        drizzle(cv, x0, y0, x1, y1, 5, (198, 62, 18))
        drizzle(cv, x0, y0 + 3, x1, y1 + 3, 2, (232, 110, 40))
    # herb specks and flaky salt over the egg
    for _ in range(46):
        hx = 500 + rng.uniform(-150, 150)
        hy = 545 + rng.uniform(-110, 110)
        if math.hypot((hx - 500) / 185, (hy - 545) / 145) > 0.95:
            continue
        cv.blend(int(hx), int(hy), (36, 96, 40),
                 rng.uniform(0.5, 0.9))
    for _ in range(36):
        sx = 500 + rng.uniform(-120, 120)
        sy = 545 + rng.uniform(-90, 90)
        cv.blend(int(sx), int(sy), (255, 255, 250),
                 rng.uniform(0.5, 0.95))


def paint_coffee(cv):
    """Coffee cup, softly out of focus, top right."""
    cx, cy = 838, 178
    # saucer
    blob(cv, cx, cy + 26, 118, 46, (226, 216, 196), (200, 188, 164),
         feather=0.18)
    # cup body
    blob(cv, cx, cy, 92, 84, (238, 232, 218), (210, 200, 180),
         feather=0.10)
    # coffee surface
    blob(cv, cx, cy - 4, 74, 66, (58, 32, 14), (34, 18, 8),
         feather=0.08)
    # crema swirl
    ring(cv, cx, cy - 4, 58, 50, 6, (146, 96, 52), 0.7)
    blob(cv, cx - 18, cy - 16, 26, 16, (172, 118, 66),
         (172, 118, 66), feather=0.6)
    # handle
    ring(cv, cx + 96, cy + 2, 26, 30, 8, (226, 218, 200), 0.9)
    # spoon resting on the saucer
    thick_line(cv, cx - 130, cy + 52, cx - 40, cy + 30, 7,
               (188, 188, 192))


def paint_fork(cv):
    """Fork seen from above, cropped at the left edge: 4 tines on top,
    neck, then the handle running down."""
    for tx in (52, 68, 84, 100):
        thick_line(cv, tx, 420, tx, 472, 8, (178, 180, 186))
    blob(cv, 76, 486, 30, 16, (178, 180, 186), (178, 180, 186),
         feather=0.2)
    thick_line(cv, 76, 496, 76, 700, 15, (178, 180, 186))
    thick_line(cv, 72, 496, 72, 700, 6, (206, 208, 212))


def drizzle(cv, x0, y0, x1, y1, width, color):
    """A wavy drizzle line (chilli oil), drawn as small soft discs."""
    length = math.hypot(x1 - x0, y1 - y0)
    steps = max(4, int(length / 3))
    for s in range(steps + 1):
        t = s / steps
        wob = 7 * math.sin(t * math.pi * 3.2)
        x = x0 + (x1 - x0) * t - wob * (y1 - y0) / max(1.0, length)
        y = y0 + (y1 - y0) * t + wob * (x1 - x0) / max(1.0, length)
        disc(cv, int(x), int(y), width / 2.0, color, feather=0.5)


def paint_steam(cv, rng):
    """Three lazy steam wisps rising off the hot egg."""
    for (sx, base_y, amp, ph) in [(452, 470, 14, 0.0),
                                  (512, 455, 18, 2.1),
                                  (566, 470, 12, 4.2)]:
        for s in range(0, 150, 5):
            t = s / 150.0
            x = sx + int(amp * math.sin(s * 0.045 + ph) * (1 - t * 0.4))
            y = base_y - s
            r = 4 + int(6 * t)
            a = 0.16 * (1 - t)
            soft_disc(cv, x, y, r, (255, 255, 255), a)


# ---------------------------------------------------------------- caption
# 5x7 bitmap font, uppercase only. Each glyph: 7 rows of 5 bits.
FONT = {
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11110", "10001", "10001", "10001", "10001", "10001", "11110"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    ",": ("00000", "00000", "00000", "00000", "00100", "00100", "01000"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    "-": ("00000", "00000", "00000", "01110", "00000", "00000", "00000"),
    "·": ("00000", "00000", "01100", "01100", "00000", "00000", "00000"),
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
}


def draw_text(cv, text, cx, y, scale, color, shadow=True):
    """Centre `text` at x=cx, top y, in the bitmap font."""
    cw = 6 * scale  # 5 px glyph + 1 px gap, scaled
    total = len(text) * cw - scale
    x = cx - total // 2
    for ch in text:
        glyph = FONT.get(ch, FONT[" "])
        for row in range(7):
            for col in range(5):
                if glyph[row][col] == "1":
                    for dy in range(scale):
                        for dx in range(scale):
                            px, py = x + col * scale + dx, y + row * scale + dy
                            if shadow:
                                cv.blend(px + 2, py + 2, (40, 24, 10),
                                         0.55)
                            cv.blend(px, py, color, 1.0)
        x += cw


def paint_caption(cv):
    draw_text(cv, "ONE EGG, ONE LEGENDARY BREAKFAST", 512, 936, 3,
              (248, 240, 220))
    draw_text(cv, "SUNNY SIDE UP · SOURDOUGH · CRISPY POTATO", 512, 972,
              2, (232, 214, 178))


def finish(cv, rng):
    """Film grain + vignette, the last photographic touch.

    Grain is applied in 2x2 blocks so the PNG stays small enough for
    the 1 MiB gate.
    """
    for y in range(0, H, 2):
        for x in range(0, W, 2):
            n = rng.randint(-4, 4)
            for dy in (0, 1):
                for dx in (0, 1):
                    i = ((y + dy) * W + (x + dx)) * 3
                    cv.px[i] = clamp(cv.px[i] + n)
                    cv.px[i + 1] = clamp(cv.px[i + 1] + n)
                    cv.px[i + 2] = clamp(cv.px[i + 2] + n)
    cx, cy = W / 2, H / 2
    for y in range(H):
        for x in range(W):
            d = math.hypot((x - cx) / (W / 2), (y - cy) / (H / 2))
            if d > 0.72:
                f = 1.0 - 0.16 * smooth((d - 0.72) / 0.28)
                i = (y * W + x) * 3
                cv.px[i] = int(cv.px[i] * f)
                cv.px[i + 1] = int(cv.px[i + 1] * f)
                cv.px[i + 2] = int(cv.px[i + 2] * f)


def main():
    rng = random.Random(SEED)
    cv = Canvas(W, H)
    paint_table(cv, rng)
    paint_coffee(cv)
    paint_fork(cv)
    paint_plate(cv)
    paint_toast(cv, rng)
    paint_egg(cv, rng)
    paint_rosti(cv, rng)
    paint_sides(cv, rng)
    paint_steam(cv, rng)
    paint_caption(cv)
    finish(cv, rng)
    out = "/output/entry.png"
    try:
        os.makedirs("/output", exist_ok=True)
    except OSError:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "output", "entry.png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
    size = write_png(cv, out)
    print(f"wrote {out} ({size} bytes)")


if __name__ == "__main__":
    main()
