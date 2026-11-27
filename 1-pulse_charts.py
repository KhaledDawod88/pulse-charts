#!/usr/bin/env python3
"""
pulse-charts: data-driven animated chart cards.

Reads a JSON (or single-series CSV) spec, draws dark chart cards on a black
background, and animates a red glowing dot with a short trail traveling along
each chart's marks, staggered, in a seamless loop. Exports an animated GIF
and MP4.

Dependencies: Python 3.8+, Pillow, and ffmpeg on PATH. Nothing else.

Usage:
    python pulse_charts.py spec.json                 # writes GIF + MP4 next to spec
    python pulse_charts.py spec.json --out ./out --name teaser
    python pulse_charts.py data.csv --type line --title "Trend" --caption "y over x"

Spec (JSON):
    {
      "title": "Project Charts Overview",
      "subtitle": "What Do You Need to Track?",
      "byline": "Khaled Dawod",
      "width": 800, "fps": 20, "seconds": 12,
      "note": "Synthetic sample data",
      "cards": [
        {"title": "Burndown Chart", "caption": "Work left vs time",
         "label": "Fixed scope", "type": "burndown", "series": [40, 34, 30, 22, 18, 9, 3]}
      ]
    }

Card types: line, bar, burndown, burnup, scurve, gantt, scatter
Series formats:
    line/burndown/burnup/scurve : [y, ...] or [[x, y], ...]
    bar                         : [y, ...]
    scatter                     : [[x, y], ...]
    gantt                       : [[start, end], ...]
Optional per card: "label": short pill text above the card,
    "end_label": text drawn at the end of the main series.
"""

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("Pillow is required: pip install Pillow")

# ---------------- style (dark dataviz) ----------------
BG = (5, 5, 8)
CARD = (21, 21, 28)
CARD_BORDER = (42, 42, 54)
GRID = (46, 46, 58)
AXIS = (70, 70, 86)
TXT = (235, 235, 242)
TXT_MUT = (150, 152, 168)
SUB = (160, 166, 186)
INDIGO = (129, 140, 248)
INDIGO_DEEP = (99, 102, 241)
RED = (251, 63, 98)
GRAY_LINE = (140, 144, 162)

DOT = RED            # signature red glow dot
DOT_TRAIL = 5

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
FONT_CANDIDATES_REG = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]


def find_font(candidates):
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def load_fonts():
    bold = find_font(FONT_CANDIDATES)
    reg = find_font(FONT_CANDIDATES_REG) or bold
    if bold:
        return {
            "title": ImageFont.truetype(bold, 30),
            "sub": ImageFont.truetype(reg, 16),
            "card_title": ImageFont.truetype(bold, 16),
            "cap": ImageFont.truetype(reg, 13),
            "pill": ImageFont.truetype(bold, 13),
            "inchart": ImageFont.truetype(bold, 11),
            "axis": ImageFont.truetype(reg, 10),
        }
    d = ImageFont.load_default()
    return {k: d for k in ("title", "sub", "card_title", "cap", "pill", "inchart", "axis")}


# ---------------- helpers ----------------
def dashed_line(d, p0, p1, fill, width=2, dash=6, gap=5):
    x0, y0 = p0
    x1, y1 = p1
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist == 0:
        return
    ux, uy = (x1 - x0) / dist, (y1 - y0) / dist
    t = 0.0
    while t < dist:
        e = min(t + dash, dist)
        d.line([x0 + ux * t, y0 + uy * t, x0 + ux * e, y0 + uy * e], fill=fill, width=width)
        t = e + gap


def smoothstep(t):
    return t * t * (3 - 2 * t)


def point_along(pts, t):
    segs = []
    total = 0.0
    for a, b in zip(pts, pts[1:]):
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        segs.append((a, b, L))
        total += L
    if total == 0:
        return pts[0]
    dist = max(0.0, min(1.0, t)) * total
    for a, b, L in segs:
        if dist <= L:
            f = dist / L if L else 0.0
            return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
    return pts[-1]


def norm_xy(series):
    """Accept [y, ...] or [[x, y], ...]; normalize to 0..1 box (y up)."""
    if not series:
        return [(0, 0)]
    if isinstance(series[0], (list, tuple)):
        xs = [p[0] for p in series]
        ys = [p[1] for p in series]
    else:
        xs = list(range(len(series)))
        ys = list(series)
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    sx = (x1 - x0) or 1
    sy = (y1 - y0) or 1
    return [((x - x0) / sx, (y - y0) / sy) for x, y in zip(xs, ys)]


def sigmoid_pts(n=40, end=1.0, k=6.0):
    lo = 1 / (1 + math.exp(k * 0.5))
    hi = 1 / (1 + math.exp(-k * 0.5))
    out = []
    for i in range(n + 1):
        x = i / n
        y = (1 / (1 + math.exp(-k * (x - 0.5))) - lo) / (hi - lo)
        out.append((x, y * end))
    return out


def end_label(d, fonts, p, text, color, dx=8, dy=-6):
    if not text:
        return
    d.text((p[0] + dx, p[1] + dy), text, font=fonts["inchart"], fill=color)


# ---------------- chart drawing ----------------
def draw_axes(d, area, x_ticks=None):
    ax, ay, aw, ah = area
    d.line([ax, ay, ax, ay + ah], fill=AXIS, width=2)
    d.line([ax, ay + ah, ax + aw, ay + ah], fill=AXIS, width=2)
    if x_ticks:
        n = len(x_ticks)
        for i, t in enumerate(x_ticks):
            x = ax + (i + 0.5) * aw / n
            d.line([x, ay + ah, x, ay + ah + 4], fill=AXIS, width=1)
            yield (t, x, ay + ah + 7)


def draw_chart(base, d, card, area, fonts):
    """Draw the static chart; return the animation path in absolute coords."""
    ax, ay, aw, ah = area
    ctype = card.get("type", "line")
    series = card.get("series", [])
    ov = Image.new("RGBA", base.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(ov)

    def to_abs(pts):
        return [(ax + x * aw, ay + (1 - y) * ah) for x, y in pts]

    path = []

    if ctype in ("line", "burndown", "burnup"):
        pts = norm_xy(series)
        path = to_abs(pts)
        if ctype == "burndown":
            ideal = to_abs([(0, 1), (1, 0)])
            dashed_line(d, ideal[0], ideal[1], GRAY_LINE, 2)
            end_label(d, fonts, ideal[1], card.get("ideal_label", "ideal"), GRAY_LINE, dx=-34, dy=10)
            # area under actual
            poly = path + [(path[-1][0], ay + ah), (path[0][0], ay + ah)]
            od.polygon(poly, fill=RED + (28,))
            d.line(path, fill=RED, width=4, joint="curve")
            end_label(d, fonts, path[-1], card.get("end_label", "actual"), RED, dx=-44, dy=-18)
        elif ctype == "burnup":
            scope = to_abs([(0, 1), (1, 1)])
            dashed_line(d, scope[0], scope[1], GRAY_LINE, 2)
            end_label(d, fonts, scope[1], card.get("scope_label", "scope"), GRAY_LINE, dx=-40, dy=8)
            poly = path + [(path[-1][0], ay + ah), (path[0][0], ay + ah)]
            od.polygon(poly, fill=INDIGO + (38,))
            d.line(path, fill=INDIGO, width=4, joint="curve")
            end_label(d, fonts, path[-1], card.get("end_label", "done"), INDIGO, dx=8, dy=-8)
        else:
            d.line(path, fill=RED, width=4, joint="curve")
            end_label(d, fonts, path[-1], card.get("end_label", ""), RED)
        base.alpha_composite(ov)

    elif ctype == "scurve":
        pts = norm_xy(series) if series else sigmoid_pts()
        path = to_abs(pts)
        pv = to_abs([((x * 1.10 - 0.04), min(1.0, y * 0.97)) for x, y in sigmoid_pts(k=5.0)])
        for a, b in zip(pv, pv[1:]):
            dashed_line(d, a, b, GRAY_LINE, 2, 4, 4)
        end_label(d, fonts, pv[-1], card.get("pv_label", "PV"), GRAY_LINE, dx=-30, dy=-16)
        poly = path + [(path[-1][0], ay + ah), (path[0][0], ay + ah)]
        od.polygon(poly, fill=RED + (26,))
        d.line(path, fill=RED, width=4, joint="curve")
        end_label(d, fonts, path[-1], card.get("end_label", "EV"), RED, dx=8, dy=-8)
        base.alpha_composite(ov)

    elif ctype == "bar":
        ys = [p[1] if isinstance(p, (list, tuple)) else p for p in series] or [1]
        m = max(ys) or 1
        n = len(ys)
        bw = aw / n * 0.6
        hi = max(range(n), key=lambda i: ys[i])
        for i, v in enumerate(ys):
            cx = ax + (i + 0.5) * aw / n
            top = ay + (1 - v / m) * (ah - 16)
            color = RED if i == hi else INDIGO_DEEP
            d.rounded_rectangle([cx - bw / 2, top, cx + bw / 2, ay + ah],
                                radius=5, fill=color)
            lbl = str(v)
            d.text((cx - d.textlength(lbl, font=fonts["inchart"]) / 2, top - 14),
                   lbl, font=fonts["inchart"], fill=TXT)
            path.append((cx, top))
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "gantt":
        rows = series or [[0, 1]]
        n = len(rows)
        emax = max(float(r[1]) for r in rows) or 1.0
        gap = ah / n
        today_x = ax + 0.62 * aw
        dashed_line(d, (today_x, ay - 4), (today_x, ay + ah + 4), RED, 2, 4, 4)
        d.text((today_x + 4, ay - 2), card.get("today_label", "today"),
               font=fonts["axis"], fill=RED)
        for i, row in enumerate(rows):
            s, e = float(row[0]), float(row[1])
            y = ay + (i + 0.5) * gap
            x0 = ax + (s / emax) * aw
            x1 = ax + (e / emax) * aw
            color = RED if i == 1 else INDIGO_DEEP
            d.rounded_rectangle([x0, y - gap * 0.26, x1, y + gap * 0.26],
                                radius=gap * 0.26, fill=color)
            path.extend([(x0, y), (x1, y)])
        # milestone diamond at end of last bar
        mx, my = path[-1]
        d.polygon([(mx, my - 7), (mx + 7, my), (mx, my + 7), (mx - 7, my)],
                  fill=(250, 204, 21))
        ticks = [t for t in draw_axes(d, area, x_ticks=["W1", "W2", "W3", "W4"])]
        for t, x, y in ticks:
            d.text((x - 8, y), t, font=fonts["axis"], fill=TXT_MUT)

    elif ctype == "milestone":
        xs = [p[0] if isinstance(p, (list, tuple)) else i for i, p in enumerate(series or [1, 2, 3])]
        labels = [p[1] if isinstance(p, (list, tuple)) and len(p) > 1 else "Q%d" % (i + 1)
                  for i, p in enumerate(series or [1, 2, 3])]
        x0, x1 = min(xs), max(xs)
        sx = (x1 - x0) or 1
        ay_line = ay + ah * 0.45
        d.line([ax, ay_line, ax + aw, ay_line], fill=AXIS, width=2)
        for i, x in enumerate(xs):
            mx = ax + (x - x0) / sx * aw
            color = RED if i == len(xs) - 1 else INDIGO
            d.polygon([(mx, ay_line - 8), (mx + 8, ay_line), (mx, ay_line + 8), (mx - 8, ay_line)],
                      fill=color)
            lbl = str(labels[i])
            d.text((mx - d.textlength(lbl, font=fonts["axis"]) / 2, ay_line + 12),
                   lbl, font=fonts["axis"], fill=TXT_MUT)
            path.append((mx, ay_line))
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "control":
        ys = [p[1] if isinstance(p, (list, tuple)) else p for p in series] or [1]
        mean = sum(ys) / len(ys)
        var = sum((v - mean) ** 2 for v in ys) / len(ys)
        sd = math.sqrt(var) or 1e-9
        y0, y1 = min(ys + [mean - 3 * sd]), max(ys + [mean + 3 * sd])
        sy = (y1 - y0) or 1

        def yy(v):
            return ay + (1 - (v - y0) / sy) * ah

        ucl, lcl = mean + 2 * sd, mean - 2 * sd
        dashed_line(d, (ax, yy(ucl)), (ax + aw, yy(ucl)), GRAY_LINE, 2, 4, 4)
        dashed_line(d, (ax, yy(lcl)), (ax + aw, yy(lcl)), GRAY_LINE, 2, 4, 4)
        d.text((ax + aw - 30, yy(ucl) - 14), card.get("ucl_label", "UCL"), font=fonts["inchart"], fill=GRAY_LINE)
        d.text((ax + aw - 28, yy(lcl) + 4), card.get("lcl_label", "LCL"), font=fonts["inchart"], fill=GRAY_LINE)
        n = len(ys)
        path = [(ax + (i + 0.5) * aw / n, yy(v)) for i, v in enumerate(ys)]
        d.line(path, fill=INDIGO, width=3, joint="curve")
        for p in path:
            d.ellipse([p[0] - 3, p[1] - 3, p[0] + 3, p[1] + 3], fill=INDIGO)

    elif ctype == "scatter":
        pts = norm_xy(series)
        path = to_abs(pts)
        # control line at 85% height of max
        cy = ay + 0.15 * ah
        dashed_line(d, (ax, cy), (ax + aw, cy), GRAY_LINE, 2, 4, 4)
        d.text((ax + aw - 34, cy - 14), card.get("control_label", "85%"),
               font=fonts["inchart"], fill=GRAY_LINE)
        for j, p in enumerate(path):
            color = RED if p[1] < cy else INDIGO
            d.ellipse([p[0] - 4, p[1] - 4, p[0] + 4, p[1] + 4], fill=color)
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "network":
        # nodes: [id, x, y] in 0..1 box; edges: [from_idx, to_idx]; critical: node idx set
        nodes = card.get("nodes", [[0, 0.05, 0.5], [1, 0.35, 0.15], [2, 0.35, 0.85],
                                   [3, 0.65, 0.5], [4, 0.95, 0.5]])
        edges = card.get("edges", [[0, 1], [0, 2], [1, 3], [2, 3], [3, 4]])
        crit = set(card.get("critical", [0, 1, 3, 4]))
        letters = card.get("letters", ["A", "B", "C", "D", "E"])
        pos = {nd[0]: (ax + nd[1] * aw, ay + nd[2] * ah) for nd in nodes}
        for a, b in edges:
            pa, pb = pos[a], pos[b]
            dashed_line(d, pa, pb, GRAY_LINE, 2, 4, 3)
            # arrowhead
            ang = math.atan2(pb[1] - pa[1], pb[0] - pa[0])
            hx, hy = pb[0] - 14 * math.cos(ang), pb[1] - 14 * math.sin(ang)
            d.polygon([(hx, hy),
                       (hx - 8 * math.cos(ang - 0.5), hy - 8 * math.sin(ang - 0.5)),
                       (hx - 8 * math.cos(ang + 0.5), hy - 8 * math.sin(ang + 0.5))],
                      fill=GRAY_LINE)
        for nd in nodes:
            x, y = pos[nd[0]]
            color = RED if nd[0] in crit else INDIGO_DEEP
            d.ellipse([x - 11, y - 11, x + 11, y + 11], fill=color)
            lt = letters[nd[0]] if nd[0] < len(letters) else str(nd[0])
            d.text((x - d.textlength(lt, font=fonts["inchart"]) / 2, y - 6),
                   lt, font=fonts["inchart"], fill=(255, 255, 255))
        order = card.get("path_nodes", sorted(crit))
        path = [pos[i] for i in order]
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "roadmap":
        phases = series or [[0, 2], [1, 3], [2, 4]]
        labels = card.get("ticks", ["Q1", "Q2", "Q3", "Q4"])
        emax = max(float(p[1]) for p in phases) or 1.0
        n_ticks = len(labels)
        for i, t in enumerate(labels):
            x = ax + (i + 0.5) * aw / n_ticks
            d.text((x - d.textlength(t, font=fonts["axis"]) / 2, ay),
                   t, font=fonts["axis"], fill=TXT_MUT)
            dashed_line(d, (x, ay + 14), (x, ay + ah), GRID, 1, 3, 4)
        n = len(phases)
        band_top = ay + 22
        band_h = (ah - 26) / n
        for i, p in enumerate(phases):
            s, e = float(p[0]), float(p[1])
            y = band_top + (i + 0.5) * band_h
            x0 = ax + s / emax * aw
            x1 = ax + e / emax * aw
            color = RED if i == 1 else INDIGO_DEEP
            d.rounded_rectangle([x0, y - band_h * 0.3, x1, y + band_h * 0.3],
                                radius=band_h * 0.3, fill=color)
            path.extend([(x0, y), (x1, y)])

    elif ctype == "kanban":
        cols_k = card.get("columns", ["To Do", "Doing", "Done"])
        counts = series or [4, 2, 3]
        n = len(cols_k)
        col_w = aw / n
        for i, name in enumerate(cols_k):
            x0 = ax + i * col_w + 3
            d.rounded_rectangle([x0, ay, x0 + col_w - 6, ay + ah], radius=6,
                                fill=(30, 30, 40))
            d.text((x0 + col_w / 2 - 3 - d.textlength(str(name), font=fonts["axis"]) / 2,
                    ay + 3), str(name), font=fonts["axis"], fill=TXT_MUT)
            for j in range(int(counts[i]) if i < len(counts) else 0):
                cy = ay + 20 + j * 16
                if cy + 11 > ay + ah:
                    break
                color = RED if (i == 1 and j == 0) else INDIGO_DEEP
                d.rounded_rectangle([x0 + 5, cy, x0 + col_w - 11, cy + 11],
                                    radius=3, fill=color)
                path.append((x0 + col_w / 2 - 3, cy + 5))
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "cumflow":
        # series: list of bands, each a list of y values (stacked bottom-up)
        bands = series or [[2, 4, 7, 10], [2, 3, 4, 5], [1, 2, 2, 3]]
        colors_cf = [INDIGO_DEEP, (196, 120, 200), RED]
        n = max(len(b) for b in bands)
        total_max = max(sum(b[i] for b in bands) for i in range(n)) or 1
        baseband = [0.0] * n
        for bi, b in enumerate(bands):
            top = [baseband[i] + b[i] for i in range(n)]
            pts = [(ax + i * aw / (n - 1), ay + (1 - v / total_max) * ah) for i, v in enumerate(top)]
            bot = [(ax + i * aw / (n - 1), ay + (1 - v / total_max) * ah) for i, v in enumerate(baseband)]
            od.polygon(pts + bot[::-1], fill=colors_cf[bi % 3] + (150,))
            d.line(pts, fill=colors_cf[bi % 3], width=2)
            baseband = top
            if bi == len(bands) - 1:
                path = pts
        base.alpha_composite(ov)
        d.text((ax + 4, ay + ah - 14), card.get("done_label", "done"), font=fonts["axis"], fill=INDIGO)

    elif ctype == "raci":
        letters = card.get("grid", [["R", "A", "C", "I"], ["A", "R", "I", "C"],
                                    ["C", "I", "R", "A"], ["I", "C", "A", "R"]])
        colmap = {"R": RED, "A": INDIGO_DEEP, "C": (90, 92, 120), "I": (60, 62, 84)}
        rows_r = len(letters)
        cols_r = len(letters[0])
        cw = aw / cols_r
        chh = ah / rows_r
        for ri, row in enumerate(letters):
            for ci, lt in enumerate(row):
                x = ax + (ci + 0.5) * cw
                y = ay + (ri + 0.5) * chh
                d.rounded_rectangle([x - 8, y - 8, x + 8, y + 8], radius=3,
                                    fill=colmap.get(lt, AXIS))
                d.text((x - d.textlength(lt, font=fonts["axis"]) / 2, y - 5),
                       lt, font=fonts["axis"], fill=(255, 255, 255))
                if ri == 0:
                    path.append((x, y))
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "histogram":
        ys = [p[1] if isinstance(p, (list, tuple)) else p for p in series] or [1]
        m = max(ys) or 1
        cap = card.get("capacity", m * 0.85)
        n = len(ys)
        bw = aw / n * 0.6
        for i, v in enumerate(ys):
            cx = ax + (i + 0.5) * aw / n
            top = ay + (1 - v / m) * (ah - 12)
            color = RED if v > cap else INDIGO_DEEP
            d.rectangle([cx - bw / 2, top, cx + bw / 2, ay + ah], fill=color)
            path.append((cx, top))
        cy = ay + (1 - cap / m) * (ah - 12)
        dashed_line(d, (ax, cy), (ax + aw, cy), RED, 2, 4, 4)
        d.text((ax + 2, cy - 13), card.get("capacity_label", "capacity"),
               font=fonts["axis"], fill=RED)
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "heatmap":
        size = int(card.get("size", 3))
        risks = card.get("risks", [[2, 0], [1, 1], [2, 2]])
        cw = aw / size
        chh = ah / size
        for ri in range(size):
            for ci in range(size):
                sev = (ri + ci) / (2 * size - 2)
                col = (int(99 + sev * 152), int(102 - sev * 40), int(160 - sev * 62))
                x0 = ax + ci * cw + 2
                y0 = ay + (size - 1 - ri) * chh + 2
                d.rounded_rectangle([x0, y0, x0 + cw - 4, y0 + chh - 4], radius=4, fill=col)
        for rx, ry in risks:
            x = ax + (rx + 0.5) * cw
            y = ay + (size - 1 - ry + 0.5) * chh
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=(20, 20, 26), outline=(255, 255, 255), width=2)
            path.append((x, y))
        d.text((ax + aw / 2 - 20, ay + ah + 2), card.get("x_label", "Impact"),
               font=fonts["axis"], fill=TXT_MUT)
        if len(path) == 1:
            path.append(path[0])

    elif ctype == "pigrid":
        quads = card.get("quadrants", ["Satisfy", "Manage", "Monitor", "Inform"])
        stakeholders = card.get("stakeholders", [[0.3, 0.3], [0.7, 0.25], [0.35, 0.75], [0.8, 0.8]])
        mx, my = ax + aw / 2, ay + ah / 2
        d.line([mx, ay, mx, ay + ah], fill=AXIS, width=2)
        d.line([ax, my, ax + aw, my], fill=AXIS, width=2)
        qpos = [(ax + 6, ay + 4), (mx + 6, ay + 4), (ax + 6, my + 4), (mx + 6, my + 4)]
        for qi, q in enumerate(quads[:4]):
            d.text(qpos[qi], q, font=fonts["axis"], fill=TXT_MUT)
        for sx, sy in stakeholders:
            x, y = ax + sx * aw, ay + sy * ah
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=RED, outline=(255, 255, 255), width=1)
            path.append((x, y))
        if len(path) == 1:
            path.append(path[0])

    else:
        path = to_abs(norm_xy(series))
        d.line(path, fill=RED, width=4, joint="curve")

    if ctype not in ("gantt",):
        for t, x, y in (draw_axes(d, area) or []):
            pass
    return path


def draw_section_header(d, fonts, name, color, x_left, x_right, y, card_centers):
    """Solid section pill with dashed connectors down to each card, reference style."""
    pw = d.textlength(name, font=fonts["pill"]) + 28
    cx = (x_left + x_right) / 2
    d.line([x_left, y + 11, x_right, y + 11], fill=(60, 62, 78), width=1)
    d.rounded_rectangle([cx - pw / 2, y, cx + pw / 2, y + 22], radius=11, fill=color)
    d.text((cx - d.textlength(name, font=fonts["pill"]) / 2, y + 3),
           name, font=fonts["pill"], fill=(255, 255, 255))
    for ccx in card_centers:
        dashed_line(d, (ccx, y + 11), (ccx, y + 26), (90, 92, 110), 2, 3, 3)


# ---------------- layout ----------------
def pick_cols(n):
    table = {1: 1, 2: 2, 3: 3, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4, 9: 3,
             10: 4, 11: 4, 12: 4}
    return table.get(n) or math.ceil(math.sqrt(n))


def render(spec, out_dir):
    width = int(spec.get("width", 800))
    fps = int(spec.get("fps", 20))
    seconds = float(spec.get("seconds", 12))
    frames_n = int(round(fps * seconds))
    byline = spec.get("byline", "")
    sections = spec.get("sections")
    if not sections:
        sections = [{"name": None, "cards": spec.get("cards", [])}]
    total_cards = sum(len(s.get("cards", [])) for s in sections)
    if not total_cards:
        sys.exit("spec has no cards")

    cols = min(4, max(1, max(len(s["cards"]) for s in sections)))
    margin = 26
    gap = 18
    cell_w = (width - 2 * margin - (cols - 1) * gap) // cols
    card_h = max(130, int(cell_w * 0.78))
    section_h = 34
    cap_h = 18
    title_h = 24
    cell_h = cap_h + card_h + title_h
    banner_h = 104
    footer_h = 34 if spec.get("note") else 14

    height = banner_h + footer_h + margin
    for s in sections:
        nrows = math.ceil(len(s["cards"]) / cols)
        height += (section_h if s.get("name") else 0) + nrows * cell_h + (nrows - 1) * gap + 18

    fonts = load_fonts()
    base = Image.new("RGB", (width, height), BG).convert("RGBA")
    d = ImageDraw.Draw(base)

    # banner
    d.text((margin, 22), spec.get("title", ""), font=fonts["title"], fill=(255, 255, 255))
    d.text((margin, 62), spec.get("subtitle", ""), font=fonts["sub"], fill=SUB)
    if byline:
        bw = d.textlength(byline, font=fonts["pill"])
        bx0 = width - margin - bw - 26
        d.rounded_rectangle([bx0, 26, width - margin, 54], radius=14, fill=INDIGO_DEEP)
        d.text((bx0 + 13, 33), byline, font=fonts["pill"], fill=(255, 255, 255))

    paths = []
    y_cursor = banner_h
    for si, s in enumerate(sections):
        cards = s["cards"]
        name = s.get("name")
        accent = INDIGO_DEEP if si % 2 == 0 else RED
        nrows = math.ceil(len(cards) / cols)
        if name:
            centers = []
            for i in range(len(cards)):
                r, c = divmod(i, cols)
                row_n = min(cols, len(cards) - r * cols)
                row_off = (cols - row_n) * (cell_w + gap) / 2
                centers.append(margin + row_off + c * (cell_w + gap) + cell_w / 2)
            draw_section_header(d, fonts, name, accent, margin, width - margin,
                                y_cursor + 4, centers)
            y_cursor += section_h
        for i, card in enumerate(cards):
            r, c = divmod(i, cols)
            row_n = min(cols, len(cards) - r * cols)
            row_off = (cols - row_n) * (cell_w + gap) / 2
            x0 = margin + row_off + c * (cell_w + gap)
            y0 = y_cursor + r * (cell_h + gap)

            cx = x0 + cell_w / 2
            cap = card.get("caption", "")
            if cap:
                d.text((cx - d.textlength(cap, font=fonts["cap"]) / 2, y0 + 1),
                       cap, font=fonts["cap"], fill=TXT_MUT)
            card_y = y0 + cap_h
            d.rounded_rectangle([x0, card_y, x0 + cell_w, card_y + card_h],
                                radius=12, fill=CARD, outline=CARD_BORDER, width=1)
            area = (x0 + 14, card_y + 12, cell_w - 28 - 8, card_h - 24 - 12)
            ax, ay, aw, ah = area
            for g in range(1, 4):
                gy = ay + g * ah / 4
                d.line([ax, gy, ax + aw, gy], fill=GRID, width=1)
            path = draw_chart(base, d, card, area, fonts)
            paths.append(path)
            d = ImageDraw.Draw(base)
            t = card.get("title", "")
            d.text((cx - d.textlength(t, font=fonts["card_title"]) / 2, card_y + card_h + 5),
                   t, font=fonts["card_title"], fill=TXT)
        y_cursor += nrows * cell_h + (nrows - 1) * gap + 18

    if spec.get("note"):
        d.text((margin, height - footer_h + 8), spec["note"], font=fonts["cap"], fill=TXT_MUT)

    # ---------------- animation ----------------
    sweep = int(frames_n * 0.55)
    n = total_cards
    tmp = tempfile.mkdtemp(prefix="pulse_frames_")
    for f in range(frames_n):
        fr = base.copy()
        ov = Image.new("RGBA", fr.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(ov)
        for i, path in enumerate(paths):
            if not path:
                continue
            t_raw = (f - round(i * frames_n / n)) % frames_n
            if t_raw < sweep:
                for k in range(DOT_TRAIL, 0, -1):
                    tb = t_raw - k * 2
                    if tb <= 0:
                        continue
                    xb, yb = point_along(path, smoothstep(tb / sweep))
                    rb = 2.0 + 1.6 * (DOT_TRAIL - k) / DOT_TRAIL
                    ab = int(40 + 90 * (DOT_TRAIL - k) / DOT_TRAIL)
                    od.ellipse([xb - rb, yb - rb, xb + rb, yb + rb], fill=DOT + (ab,))
                x, y = point_along(path, smoothstep(t_raw / sweep))
                for rr, a in ((13, 55), (9, 100), (6, 170)):
                    od.ellipse([x - rr, y - rr, x + rr, y + rr], fill=DOT + (a,))
                od.ellipse([x - 3.5, y - 3.5, x + 3.5, y + 3.5], fill=(255, 255, 255, 255))
        fr.alpha_composite(ov)
        fr.convert("RGB").save(os.path.join(tmp, "%04d.png" % f))

    os.makedirs(out_dir, exist_ok=True)
    name = spec.get("name", "pulse_charts")
    gif_path = os.path.join(out_dir, name + ".gif")
    mp4_path = os.path.join(out_dir, name + ".mp4")

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found on PATH; frames kept at %s" % tmp)
    palette = os.path.join(tmp, "palette.png")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps),
                    "-i", os.path.join(tmp, "%04d.png"),
                    "-vf", "palettegen=max_colors=128", palette], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps),
                    "-i", os.path.join(tmp, "%04d.png"), "-i", palette,
                    "-lavfi", "paletteuse=dither=bayer:bayer_scale=3",
                    gif_path], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(fps),
                    "-i", os.path.join(tmp, "%04d.png"), "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-crf", "22", "-movflags", "+faststart",
                    mp4_path], check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    return gif_path, mp4_path


# ---------------- CSV shorthand ----------------
def spec_from_csv(path, args):
    xs, ys = [], []
    with open(path, newline="") as fh:
        for row in csv.reader(fh):
            if not row or row[0].strip().startswith("#"):
                continue
            try:
                if len(row) >= 2:
                    xs.append(float(row[0]))
                    ys.append(float(row[1]))
                else:
                    ys.append(float(row[0]))
            except ValueError:
                continue  # header row
    series = list(zip(xs, ys)) if xs else ys
    return {
        "title": args.title or "Pulse Chart",
        "subtitle": args.subtitle or "",
        "byline": args.byline or "",
        "cards": [{"title": args.title or "Chart", "caption": args.caption or "",
                   "type": args.type, "series": series}],
    }


def main():
    ap = argparse.ArgumentParser(description="Animated data-driven chart cards")
    ap.add_argument("spec", help="spec JSON, or a CSV with --type")
    ap.add_argument("--type", default="line",
                    choices=["line", "bar", "burndown", "burnup", "scurve", "gantt",
                             "scatter", "milestone", "control", "network", "roadmap",
                             "kanban", "cumflow", "raci", "histogram", "heatmap", "pigrid"])
    ap.add_argument("--title", default="")
    ap.add_argument("--subtitle", default="")
    ap.add_argument("--caption", default="")
    ap.add_argument("--byline", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--name", default="")
    args = ap.parse_args()

    if args.spec.lower().endswith(".csv"):
        spec = spec_from_csv(args.spec, args)
    else:
        with open(args.spec) as fh:
            spec = json.load(fh)
    if args.name:
        spec["name"] = args.name
    out_dir = args.out or os.path.dirname(os.path.abspath(args.spec)) or "."
    gif_path, mp4_path = render(spec, out_dir)
    print(gif_path)
    print(mp4_path)


if __name__ == "__main__":
    main()
