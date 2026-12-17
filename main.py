#!/usr/bin/env python3
"""A tiny flour-dusted kitchen robot proudly holding a lopsided sourdough.

Stdlib-only vector-style rasterizer: shapes are scanline-filled at 2x and
box-downsampled to a deterministic 1024x1024 PNG.
"""
import math
import os
import struct
import zlib

SS = 2
W = 1024 * SS
H = 1024 * SS
buf = bytearray(W * H * 3)


def C(hexcolor):
    h = hexcolor.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def mix(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ---------- shape row intervals (device pixels) ----------

def ellipse_rows(cx, cy, rx, ry, rot=0.0):
    cx, cy, rx, ry = cx * SS, cy * SS, rx * SS, ry * SS
    th = math.radians(rot)
    co, si = math.cos(th), math.sin(th)
    ext = math.sqrt((rx * co) ** 2 + (ry * si) ** 2)
    exty = math.sqrt((rx * si) ** 2 + (ry * co) ** 2)
    rows = {}
    y0 = max(0, int(cy - exty))
    y1 = min(H - 1, int(cy + exty) + 1)
    irx2 = 1.0 / (rx * rx)
    iry2 = 1.0 / (ry * ry)
    # (co*dx + si*dy)^2*irx2 + (-si*dx + co*dy)^2*iry2 <= 1, dx = x-cx
    qa = co * co * irx2 + si * si * iry2
    for y in range(y0, y1 + 1):
        dy = y + 0.5 - cy
        qb = 2.0 * dy * (co * si * irx2 - si * co * iry2)
        qc = dy * dy * (si * si * irx2 + co * co * iry2) - 1.0
        disc = qb * qb - 4.0 * qa * qc
        if disc < 0:
            continue
        root = math.sqrt(disc)
        xa = cx + (-qb - root) / (2.0 * qa)
        xb = cx + (-qb + root) / (2.0 * qa)
        rows[y] = [(max(0, int(math.ceil(xa - 0.5))),
                    min(W - 1, int(math.floor(xb - 0.5))))]
    return rows


def rrect_rows(x, y, w, h, r):
    x, y, w, h, r = x * SS, y * SS, w * SS, h * SS, r * SS
    rows = {}
    y0 = max(0, int(y))
    y1 = min(H - 1, int(y + h))
    for yy in range(y0, y1 + 1):
        cy = yy + 0.5
        if cy < y + r:
            dy = (y + r) - cy
        elif cy > y + h - r:
            dy = cy - (y + h - r)
        else:
            dy = 0.0
        inset = r - math.sqrt(max(0.0, r * r - dy * dy)) if dy else 0.0
        rows[yy] = [(max(0, int(x + inset)), min(W - 1, int(x + w - inset)))]
    return rows


def poly_rows(pts):
    pts = [(x * SS, y * SS) for x, y in pts]
    ys = [p[1] for p in pts]
    rows = {}
    y0 = max(0, int(min(ys)))
    y1 = min(H - 1, int(max(ys)) + 1)
    n = len(pts)
    for y in range(y0, y1 + 1):
        cy = y + 0.5
        xs = []
        for i in range(n):
            x1, y1p = pts[i]
            x2, y2p = pts[(i + 1) % n]
            if (y1p <= cy < y2p) or (y2p <= cy < y1p):
                xs.append(x1 + (cy - y1p) * (x2 - x1) / (y2p - y1p))
        if len(xs) < 2:
            continue
        xs.sort()
        ivs = []
        for i in range(0, len(xs) - 1, 2):
            ivs.append((max(0, int(math.ceil(xs[i] - 0.5))),
                        min(W - 1, int(math.floor(xs[i + 1] - 0.5)))))
        if ivs:
            rows[y] = ivs
    return rows


def capsule_pts(x1, y1, x2, y2, r, seg=14):
    ang = math.atan2(y2 - y1, x2 - x1)
    pts = []
    for i in range(seg + 1):
        a = ang - math.pi / 2 + math.pi * i / seg
        pts.append((x2 + r * math.cos(a), y2 + r * math.sin(a)))
    for i in range(seg + 1):
        a = ang + math.pi / 2 + math.pi * i / seg
        pts.append((x1 + r * math.cos(a), y1 + r * math.sin(a)))
    return pts


def shape_rows(spec):
    kind = spec[0]
    if kind == "e":
        return ellipse_rows(*spec[1:])
    if kind == "rr":
        return rrect_rows(*spec[1:])
    if kind == "poly":
        return poly_rows(spec[1])
    if kind == "cap":
        return poly_rows(capsule_pts(*spec[1:]))
    if kind == "line":
        pts, r = spec[1], spec[2]
        merged = {}
        for i in range(len(pts) - 1):
            sub = poly_rows(capsule_pts(pts[i][0], pts[i][1],
                                        pts[i + 1][0], pts[i + 1][1], r))
            merge_into(merged, sub)
        for px, py in pts:
            merge_into(merged, ellipse_rows(px, py, r, r))
        return merged
    raise ValueError(kind)


def merge_into(dst, src):
    for y, ivs in src.items():
        if y in dst:
            dst[y] = merge_ivs(dst[y] + ivs)
        else:
            dst[y] = list(ivs)


def merge_ivs(ivs):
    ivs = sorted(ivs)
    out = []
    for a, b in ivs:
        if b < a:
            continue
        if out and a <= out[-1][1] + 1:
            if b > out[-1][1]:
                out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def union_rows(specs):
    rows = {}
    for spec in specs:
        merge_into(rows, shape_rows(spec))
    return rows


def expand(spec, o):
    kind = spec[0]
    if kind == "e":
        _, cx, cy, rx, ry = spec[:5]
        rot = spec[5] if len(spec) > 5 else 0.0
        return ("e", cx, cy, rx + o, ry + o, rot)
    if kind == "rr":
        _, x, y, w, h, r = spec
        return ("rr", x - o, y - o, w + 2 * o, h + 2 * o, r + o)
    if kind == "cap":
        _, x1, y1, x2, y2, r = spec
        return ("cap", x1, y1, x2, y2, r + o)
    if kind == "line":
        return ("line", spec[1], spec[2] + o)
    if kind == "poly":
        pts = spec[1]
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        out = []
        for px, py in pts:
            dx, dy = px - cx, py - cy
            d = math.hypot(dx, dy) or 1.0
            out.append((px + dx / d * o, py + dy / d * o))
        return ("poly", out)
    raise ValueError(kind)


# ---------- filling ----------

_alpha_tables = {}


def alpha_table(src_byte, alpha):
    key = (src_byte, alpha)
    tab = _alpha_tables.get(key)
    if tab is None:
        tab = bytes(round(src_byte * alpha + i * (1.0 - alpha))
                    for i in range(256))
        _alpha_tables[key] = tab
    return tab


def fill_rows(rows, color, clip=None, alpha=None, grad=None):
    """color: RGB tuple. grad: (top_rgb, bottom_rgb, y0_1024, y1_1024)."""
    for y, ivs in rows.items():
        if clip is not None:
            civs = clip.get(y)
            if not civs:
                continue
            cut = []
            for a, b in ivs:
                for ca, cb in civs:
                    lo, hi = max(a, ca), min(b, cb)
                    if hi >= lo:
                        cut.append((lo, hi))
            ivs = cut
            if not ivs:
                continue
        if grad is not None:
            top, bot, gy0, gy1 = grad
            t = (y / SS - gy0) / max(1.0, gy1 - gy0)
            col = mix(top, bot, min(1.0, max(0.0, t)))
        else:
            col = color
        base = y * W * 3
        if alpha is None:
            px = bytes(col)
            for a, b in ivs:
                if b >= a:
                    buf[base + a * 3: base + (b + 1) * 3] = px * (b - a + 1)
        else:
            tabs = [alpha_table(col[ch], alpha) for ch in range(3)]
            for a, b in ivs:
                if b < a:
                    continue
                for ch in range(3):
                    s = base + a * 3 + ch
                    e = base + (b + 1) * 3 + ch
                    buf[s:e:3] = bytes(buf[s:e:3]).translate(tabs[ch])


def fill(specs, color, clip=None, alpha=None, grad=None):
    if isinstance(specs, tuple):
        specs = [specs]
    fill_rows(union_rows(specs), color, clip=clip, alpha=alpha, grad=grad)


def outlined(specs, color, outline_color, o=6.0, clip=None, grad=None):
    if isinstance(specs, tuple):
        specs = [specs]
    fill([expand(s, o) for s in specs], outline_color, clip=clip)
    fill(specs, color, clip=clip, grad=grad)


def star(cx, cy, r, squash=1.0):
    pts = []
    for i in range(8):
        ang = math.pi / 4 * i - math.pi / 2
        rad = r if i % 2 == 0 else r * 0.32
        pts.append((cx + rad * math.cos(ang), cy + rad * squash * math.sin(ang)))
    return ("poly", pts)


def arc_pts(cx, cy, r, a0, a1, n=16):
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / n)))
            for i in range(n + 1)]


# ---------- palette ----------
INK = C("#274b47")
WALL_T, WALL_B = C("#f6d9ae"), C("#e9b57e")
ARCH = C("#ffefcf")
TABLE_T, TABLE_B = C("#c98a52"), C("#9c5f33")
MINT, MINT_D, MINT_L = C("#5fbfa9"), C("#3d9482"), C("#93dcc9")
FACE = C("#fff6e0")
ORANGE = C("#f28c4b")
CHEEK = C("#ff9d8a")
CRUST, CRUST_D, CRUST_L = C("#cf8438"), C("#96501f"), C("#eda95c")
SCORE = C("#f8e0ae")
CREAM = C("#fff9ec")
FLOUR = C("#ffffff")

# ---------- background ----------
fill(("rr", -20, -20, 1064, 1064, 0), WALL_T, grad=(WALL_T, WALL_B, 0, 1024))
# soft arch of window light behind the subject
fill(("rr", 150, 40, 724, 830, 340), ARCH, alpha=0.75)
fill(("e", 512, 430, 430, 430), C("#fff7e2"), alpha=0.35)
# faint shelf silhouettes in the top corners (large, low contrast)
fill(("rr", -30, 150, 210, 26, 10), C("#d99a5f"), alpha=0.55)
fill(("rr", 30, 84, 52, 66, 12), C("#d99a5f"), alpha=0.45)
fill(("rr", 100, 98, 40, 52, 10), C("#d99a5f"), alpha=0.4)
fill(("rr", 850, 150, 210, 26, 10), C("#d99a5f"), alpha=0.55)
fill(("rr", 890, 92, 46, 58, 12), C("#d99a5f"), alpha=0.45)
fill(("rr", 952, 104, 38, 46, 10), C("#d99a5f"), alpha=0.4)
# warm bokeh dots
for bx, by, br in [(96, 330, 26), (930, 320, 30), (880, 470, 18),
                   (130, 500, 17), (70, 640, 22), (960, 640, 20)]:
    fill(("e", bx, by, br, br), C("#ffe9bd"), alpha=0.5)
# table
fill(("rr", -20, 848, 1064, 200, 0), TABLE_T, grad=(TABLE_T, TABLE_B, 848, 1024))
fill(("rr", -20, 848, 1064, 14, 0), C("#e0aa6e"))
for px in (150, 380, 640, 870):
    fill(("cap", px, 890, px - 40, 1020, 4), C("#8a5129"), alpha=0.5)
# flour dusting on the table
for fx, fy, frx in [(250, 930, 70), (760, 945, 84), (520, 975, 100)]:
    fill(("e", fx, fy, frx, 15), FLOUR, alpha=0.38)
# contact shadow
fill(("e", 512, 928, 300, 42), C("#6e3f1d"), alpha=0.45)

# ---------- the lopsided loaf ----------
loaf = [("e", 468, 272, 262, 238, -8),      # tall proud dome, left
        ("e", 712, 392, 228, 162, 14),       # sagging droop, right
        ("e", 576, 438, 336, 146, 0)]       # wide base
loaf_rows = union_rows(loaf)
outlined(loaf, CRUST, C("#6e3a14"), o=7,
         grad=(CRUST_L, CRUST, 40, 560))
# baked shading: dark belly + droop, bright crown
fill(("e", 610, 560, 330, 140), CRUST_D, clip=loaf_rows, alpha=0.42)
fill(("e", 780, 500, 190, 120), CRUST_D, clip=loaf_rows, alpha=0.38)
fill(("e", 420, 180, 210, 130, -15), C("#f6c177"), clip=loaf_rows, alpha=0.8)
fill(("e", 360, 130, 110, 62, -18), C("#ffd894"), clip=loaf_rows, alpha=0.85)
# crust speckles, deterministic
seed = 1234567


def rnd():
    global seed
    seed = (seed * 1103515245 + 12345) % 2147483648
    return seed / 2147483648


for _ in range(90):
    sx = 240 + rnd() * 680
    sy = 80 + rnd() * 470
    sr = 3 + rnd() * 7
    col = CRUST_D if rnd() < 0.55 else C("#f2bd76")
    fill(("e", sx, sy, sr, sr * 0.7), col, clip=loaf_rows, alpha=0.5)
# scoring slashes with a lifted ear, marching down the dome
for i, (sx, sy) in enumerate([(352, 168), (452, 226), (548, 292)]):
    # straight scoring slash: dark lip below, pale opened crumb above
    fill(("cap", sx - 54, sy + 38, sx + 58, sy - 40, 13), C("#7c4218"),
         clip=loaf_rows, alpha=0.85)
    fill(("cap", sx - 54, sy + 30, sx + 58, sy - 48, 10), SCORE,
         clip=loaf_rows)
# soft steam puffs drifting off both sides of the crust
for sx, sy in [(150, 250), (128, 196), (884, 300), (906, 244)]:
    fill(("e", sx, sy, 26, 17), C("#ffffff"), alpha=0.5)
    fill(("e", sx + 22, sy + 8, 18, 12), C("#ffffff"), alpha=0.4)
# short wobble ticks by the drooping tip: barely balanced
for tx, ty, ta in [(948, 430, -30), (958, 486, 0), (946, 542, 30)]:
    fill(("cap", tx, ty, tx + 26 * math.cos(math.radians(ta)),
          ty + 26 * math.sin(math.radians(ta)), 7), C("#a96a35"), alpha=0.85)

# ---------- robot arms (behind loaf hands, in front of body later) ----------
# left arm reaching up to the loaf's left underside
outlined(("line", [(372, 742), (296, 636), (272, 504)], 34), MINT, INK, o=6)
# right arm straining up to the drooping side
outlined(("line", [(618, 742), (704, 648), (752, 546)], 34), MINT, INK, o=6)

# ---------- robot body ----------
body = ("poly", [(392, 716), (600, 716), (636, 900), (356, 900)])
outlined(body, MINT, INK, o=7, grad=(MINT_L, MINT, 700, 910))
# belly shading + apron
fill(("e", 496, 884, 150, 60), MINT_D, alpha=0.5)
apron = ("poly", [(428, 740), (564, 740), (588, 892), (404, 892)])
outlined(apron, CREAM, INK, o=5)
fill(("cap", 428, 740, 404, 892, 5), C("#e7dcc6"))
# apron pocket with wheat emblem
outlined(("rr", 452, 812, 88, 62, 14), C("#fdf3da"), INK, o=4)
fill(("cap", 496, 862, 496, 824, 4), C("#d99a35"))
for gy in (830, 844, 856):
    fill(("e", 484, gy, 11, 6, -35), C("#e8b34e"))
    fill(("e", 508, gy, 11, 6, 35), C("#e8b34e"))
# chest light + buttons
outlined(("e", 496, 762, 17, 17), ORANGE, INK, o=4)
fill(("e", 490, 756, 6, 6), C("#ffd9a8"))
# flour smears on the apron
for fx, fy, fr in [(440, 790, 26), (552, 806, 20), (470, 884, 30)]:
    fill(("e", fx, fy, fr, fr * 0.55), FLOUR, alpha=0.8)
# feet: one planted, one braced against the lean
outlined(("rr", 372, 892, 104, 44, 20), ORANGE, INK, o=6)
outlined(("rr", 528, 892, 118, 44, 20), ORANGE, INK, o=6)
fill(("rr", 372, 918, 104, 18, 9), C("#c96a2e"))
fill(("rr", 528, 918, 118, 18, 9), C("#c96a2e"))

# ---------- robot head ----------
# ear dials
outlined(("e", 330, 648, 34, 44), ORANGE, INK, o=6)
outlined(("e", 662, 648, 34, 44), ORANGE, INK, o=6)
fill(("e", 330, 648, 14, 20), C("#c96a2e"))
fill(("e", 662, 648, 14, 20), C("#c96a2e"))
head = ("rr", 340, 500, 312, 248, 104)
head_rows = union_rows([head])
outlined(head, MINT, INK, o=7, grad=(MINT_L, MINT, 500, 748))
fill(("e", 496, 740, 170, 60), MINT_D, clip=head_rows, alpha=0.45)
# face plate
face = ("rr", 374, 534, 244, 182, 82)
outlined(face, FACE, INK, o=5)
# flour dust on the crown and cheek
fill(("e", 430, 522, 74, 30, -8), FLOUR, clip=head_rows, alpha=0.9)
fill(("e", 596, 540, 46, 22, 10), FLOUR, clip=head_rows, alpha=0.85)
fill(("e", 398, 668, 30, 18, -14), FLOUR, alpha=0.75)
# tiny tilted chef hat perched on the left of the crown
hat = [("e", 392, 464, 58, 44, -14), ("e", 442, 448, 52, 42, -6),
       ("e", 352, 486, 44, 34, -20)]
outlined(hat, C("#ffffff"), INK, o=5)
outlined(("poly", [(348, 492), (462, 470), (468, 504), (354, 526)]),
         C("#fdf6e8"), INK, o=5)
fill(("cap", 382, 488, 386, 512, 5), C("#e3d5bd"))
fill(("cap", 420, 480, 424, 504, 5), C("#e3d5bd"))
# antenna with a proud little ball, right side
fill(("cap", 612, 512, 648, 452, 9), INK)
outlined(("e", 654, 442, 24, 24), ORANGE, INK, o=5)
fill(("e", 646, 434, 8, 8), C("#ffd9a8"))
# eyes: big, sparkling, looking up at the loaf
for ex in (446, 546):
    outlined(("e", ex, 612, 33, 42), C("#ffffff"), INK, o=5)
    fill(("e", ex + 4, 598, 19, 26), C("#263238"))
    fill(("e", ex + 11, 586, 8, 10), C("#ffffff"))
    fill(("e", ex - 4, 612, 5, 6), C("#bfe8dc"))
    # raised proud brow
    fill(("line", arc_pts(ex, 566, 34, 205, 335), 7), INK)
# nose rivet + open proud smile
fill(("e", 496, 640, 9, 7), ORANGE)
mouth = ("poly", [(452, 656)] +
         [(496 + 46 * math.cos(math.radians(a)),
           652 + 40 * math.sin(math.radians(a))) for a in range(0, 181, 15)] +
         [(540, 656)])
outlined(mouth, C("#7c3b2e"), INK, o=5)
fill(("e", 496, 684, 26, 12), C("#e87a6b"))
fill(("rr", 466, 652, 60, 13, 6), C("#ffffff"))
# rosy cheeks
fill(("e", 408, 656, 26, 16), CHEEK, alpha=0.85)
fill(("e", 584, 656, 26, 16), CHEEK, alpha=0.85)
# a flour thumbprint on the forehead
fill(("e", 560, 556, 15, 19, 16), FLOUR, alpha=0.9)

# ---------- hands gripping the loaf ----------
# palms pressed under the crust, fingers curled up its front face
for hx, hy, tilt in [(272, 486, -18), (756, 528, 20)]:
    outlined(("e", hx, hy, 46, 38, tilt), CREAM, INK, o=6)
    for fi in range(3):
        fx = hx - 26 + fi * 26
        outlined(("cap", fx, hy - 14, fx + (6 if tilt > 0 else -6), hy - 58, 13),
                 CREAM, INK, o=5)
    fill(("e", hx - 12, hy - 8, 20, 13, tilt), FLOUR, alpha=0.9)

# ---------- flour puffs + sparkles ----------
for px, py, pr in [(300, 920, 34), (700, 924, 40), (210, 700, 20),
                   (820, 700, 22), (176, 420, 16), (856, 520, 15)]:
    fill(("e", px, py, pr, pr * 0.62), FLOUR, alpha=0.75)
    fill(("e", px + pr * 0.7, py + 6, pr * 0.6, pr * 0.4), FLOUR, alpha=0.65)
for sx, sy, sr in [(150, 180, 26), (884, 140, 30), (920, 790, 24),
                   (104, 810, 22), (806, 250, 18)]:
    fill(star(sx, sy, sr), C("#ffcf5e"))
    fill(star(sx, sy, sr * 0.45), C("#fff0bd"))
# drifting flour specks
for _ in range(70):
    sx = 60 + rnd() * 904
    sy = 60 + rnd() * 840
    sr = 2 + rnd() * 4
    fill(("e", sx, sy, sr, sr), FLOUR, alpha=0.55)
# gentle corner vignette
for vx, vy in [(-160, -160), (1184, -160), (-160, 1184), (1184, 1184)]:
    fill(("e", vx, vy, 420, 420), C("#7c4a22"), alpha=0.16)


# ---------- downsample + PNG ----------
def downsample():
    out = bytearray(1024 * 1024 * 3)
    stride = W * 3
    for y in range(1024):
        r0 = (2 * y) * stride
        r1 = r0 + stride
        o = y * 1024 * 3
        for x in range(1024):
            i0 = r0 + x * 6
            i1 = r1 + x * 6
            j = o + x * 3
            out[j] = (buf[i0] + buf[i0 + 3] + buf[i1] + buf[i1 + 3] + 2) >> 2
            out[j + 1] = (buf[i0 + 1] + buf[i0 + 4] + buf[i1 + 1] +
                          buf[i1 + 4] + 2) >> 2
            out[j + 2] = (buf[i0 + 2] + buf[i0 + 5] + buf[i1 + 2] +
                          buf[i1 + 5] + 2) >> 2
    return out


def write_png(path, pixels):
    raw = bytearray()
    stride = 1024 * 3
    for y in range(1024):
        raw.append(0)
        raw += pixels[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n" +
           chunk(b"IHDR", struct.pack(">IIBBBBB", 1024, 1024, 8, 2, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(bytes(raw), 9)) +
           chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)
    os.chmod(path, 0o644)


def main():
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "."
    os.makedirs(out_dir, exist_ok=True)
    write_png(os.path.join(out_dir, "entry.png"), downsample())


if __name__ == "__main__":
    main()
