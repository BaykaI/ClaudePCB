#!/usr/bin/env python3
"""Проверка готового комплекта для производства по Gerber X2, сверловке и файлу координат.

Не требует KiCad: работает с любым архивом, где в Gerber записаны атрибуты X2
(KiCad 6+ пишет их по умолчанию: цепь .N, площадка .P, назначение апертуры).
Цепи полигонов восстанавливаются по площадкам и дорожкам, которые в них лежат.

Что проверяется (нормы базового варианта Резонита, см. references/rezonit.md):
  1. Сборка слоёв из .gbrjob: число слоёв, толщина, фольга (типовые толщины 1,0/1,5/2,0 мм).
  2. Ширина дорожек и зазоры между разными цепями на каждом слое.
  3. Переходные и выводные отверстия: диаметр, поясок; пазы: ширина и длина.
  4. Медь до края платы, до неметаллизированных отверстий, цепи под головкой винта,
     отверстия до чужой меди на внутренних слоях.
  5. Маркировка тоньше 0,15 мм, перемычки маски уже 0,1 мм.
  6. Переходные в площадках SMD.
  7. Монтаж: реперы, детали ближе 5 мм к длинным краям, SMD на нижней стороне,
     совпадение файла координат с площадками.
  8. Контуры преобразователей: расстояние от конденсаторов до выводов питания и земли,
     ближайшее земляное переходное у вывода земли.
  9. Опорная медь под сигналами: участки дорожек над разрывами соседнего опорного слоя
     (разрезы земли на двухслойке, стыки полигонов на внутренних слоях).
 10. Отключённые проверки DRC, если в комплекте есть отчёт KiCad в JSON.

Gerber без атрибутов X2 (Altium по умолчанию, старые CAD): слои определяются по именам файлов,
назначение объектов — по сверловке (вспышка над отверстием 0,3–0,4 мм — переходное, над крупным
отверстием — выводная площадка, без отверстия — SMD). Цепи берутся из интерактивного перечня
InteractiveHtmlBom (--ibom file.html, ищется в папке автоматически): по нему каждой фигуре Gerber
приписывается цепь и вывод компонента. Без цепей проверки зазоров и контуров неполные.

Запуск (нужны gerbonara и shapely; matplotlib только для --png; lzstring для --ibom):
  python3 review_gerbers.py --dir Производство/ --out review.md --png review.png
  python3 review_gerbers.py --zip production.zip --cpl pos.csv --foil 35
"""
import argparse
import csv
import glob
import json
import math
import os
import re
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict

from gerbonara import ExcellonFile, GerberFile
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

# нормы базового варианта Резонита
NORM = {18: (0.125, 0.125), 35: (0.2, 0.2), 70: (0.3, 0.3), 105: (0.35, 0.35)}
VIA_RING, PAD_RING, MIN_HOLE = 0.15, 0.2, 0.3
SLOT_MIN_PLATED, SLOT_MIN_NPTH, SLOT_LEN = 0.5, 0.6, (2.4, 10.0)
EDGE_SCRIBE, EDGE_MILL = 0.4, 0.25
NPTH_COPPER, INNER_HOLE_COPPER = 0.2, 0.25
SILK_MIN, MASK_WEB = 0.15, 0.1
EDGE_PARTS, TYPICAL_THICK = 5.0, (1.0, 1.5, 2.0)

PWRNET_RE = re.compile(r"^\+|\dV|V\d|VIN|VBAT|VSYS|VCC|VDD|VBUS|RAW|BAT|PWR|SUPPLY|ПИТ", re.I)
CLK_RE = re.compile(r"CLK|SCK|XTAL|OSC|MCLK|BCLK|LRCK", re.I)
SW_RE = re.compile(r"(^|[-_(/])SW\d*($|[-_)])", re.I)
NOT_SUPPLY_RE = re.compile(r"SW|BST|BOOT|FB|SS|COMP|EN|PG|ILIM|RT|VCC|BYP|REF|SENSE|MODE|SYNC|PGOOD|UVLO", re.I)
IC_RE = re.compile(r"^(U|DA|DD|IC)\d+$")
GND_RE = re.compile(r"^(A|D|P|S)?GND\d*$|^VSS|^0V$", re.I)


def dec(s):
    s = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s or "")
    return s.split("/")[-1] if s else ""


# ---------- загрузка ----------

def file_function(path):
    try:
        head = open(path, encoding="utf-8", errors="replace").read(4000)
    except OSError:
        return None
    m = re.search(r"TF\.FileFunction,([^*\n%]+)", head)
    return m.group(1).strip() if m else None


def prim_geom(p):
    n = type(p).__name__
    if n == "Circle":
        return Point(p.x, p.y).buffer(p.r, 16)
    if n == "Line":
        return LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(p.width / 2, 8)
    if n == "Rectangle":
        r = box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2)
        return affinity.rotate(r, p.rotation, origin=(p.x, p.y), use_radians=True)
    if n in ("ArcPoly", "Arc"):
        ap = p if n == "ArcPoly" else p.to_arc_poly()
        try:
            pts = [tuple(q) for q in ap.approximate_arcs(0.01).outline]
        except (ZeroDivisionError, ValueError):
            pts = [tuple(q) for q in ap.outline]
        if len(pts) < 3:
            return None
        g = Polygon(pts)
        return g if g.is_valid else g.buffer(0)
    return None


def load_gerber(path):
    """Объекты слоя. Объекты с очищающей полярностью (LPC: вырезы в полигонах у Altium и
    других CAD) вычитаются из всех предыдущих тёмных объектов и в список не попадают."""
    g = GerberFile.open(path)
    items = []
    clears = []
    for o in g.objects:
        at = o.attrs if isinstance(getattr(o, "attrs", None), dict) else {}
        ap = getattr(o, "aperture", None)
        aa = ap.attrs if ap is not None and isinstance(ap.attrs, (dict, tuple, list)) else ()
        fn = dict(aa).get(".AperFunction", ("?",))[0] if ap is not None else "Region"
        geoms = []
        for pr in o.to_primitives():
            gg = prim_geom(pr)
            if gg is None or gg.is_empty:
                continue
            geoms.append(gg)
        if not geoms:
            continue
        geom = unary_union(geoms)
        if not getattr(o, "polarity_dark", True):
            clears.append((len(items), geom))
            continue
        kind = type(o).__name__
        w = getattr(ap, "diameter", None) if kind in ("Line", "Arc") else None
        line = ((o.x1, o.y1), (o.x2, o.y2)) if kind in ("Line", "Arc") else None
        pad = tuple(dec(x) if i == 0 else x for i, x in enumerate(at.get(".P") or ())) or None
        items.append({"net": dec((at.get(".N") or ("",))[0]), "pad": pad, "fn": fn, "kind": kind,
                      "geom": geom, "w": w, "line": line, "dark": True})
    if clears and items:
        tree = STRtree([i["geom"] for i in items])
        for upto, cg in clears:
            for j in tree.query(cg):
                if j < upto and items[j]["geom"].intersects(cg):
                    items[j]["geom"] = items[j]["geom"].difference(cg)
        items = [i for i in items if not i["geom"].is_empty and i["geom"].area > 1e-6]
    return items


def assign_region_nets(items):
    named = [i for i in items if i["fn"] != "Region" and i["net"]]
    if not named:
        return
    tree = STRtree([i["geom"] for i in named])
    for r in items:
        if r["fn"] != "Region" or r["net"]:
            continue
        c = Counter()
        for b in tree.query(r["geom"]):
            if named[b]["geom"].intersection(r["geom"]).area > 1e-3:
                c[named[b]["net"]] += 1
        r["net"] = c.most_common(1)[0][0] if c else "?"
    # островки полигона без площадок: цепь по касающимся объектам
    known = [i for i in items if i["net"] and i["net"] != "?"]
    kt = STRtree([i["geom"] for i in known])
    for r in items:
        if r["net"] != "?":
            continue
        c = Counter(known[b]["net"] for b in kt.query(r["geom"].buffer(0.001))
                    if known[b]["geom"].distance(r["geom"]) < 0.001)
        if c:
            r["net"] = c.most_common(1)[0][0]


def load_set(folder):
    files = [f for f in glob.glob(os.path.join(folder, "**", "*"), recursive=True) if os.path.isfile(f)]
    copper, other, drills, job, cpl, drc = {}, {}, [], None, None, []
    for f in files:
        low = f.lower()
        if low.endswith(".gbrjob"):
            job = json.load(open(f, encoding="utf-8"))
            continue
        if low.endswith((".drl", ".xln", ".exc", ".txt")):
            head = open(f, encoding="utf-8", errors="replace").read(3000)
            if low.endswith(".txt") and not re.search(r"^M48", head, re.M):
                continue
            ff = file_function(f) or ""
            base = os.path.basename(low)
            plated = not ("npth" in base or "nonplated" in base or "non-plated" in base or "NonPlated" in ff
                          or "TYPE=NON_PLATED" in head.upper())
            drills.append((f, plated))
            continue
        if low.endswith(".json"):
            try:
                d = json.load(open(f, encoding="utf-8"))
                if isinstance(d, dict) and "ignored_checks" in d:
                    drc.append((f, d))
            except Exception:
                pass
            continue
        if low.endswith(".csv") and cpl is None:
            head = open(f, encoding="utf-8-sig", errors="replace").read(3000)
            if "PosX" in head or "Mid X" in head or "Center-X" in head:
                cpl = f
            continue
        ff = file_function(f) or guess_function(f)
        if not ff:
            continue
        parts = ff.split(",")
        if parts[0] == "Copper":
            idx = int(parts[1][1:])
            copper[idx] = (f, parts[2] if len(parts) > 2 else "")
        elif parts[0] in ("SolderMask", "Legend", "SolderPaste"):
            other[parts[0] + "," + parts[1]] = f
        elif parts[0] == "Profile":
            other["Profile"] = f
    return copper, other, drills, job, cpl, drc


GUESS = [
    (r"copper[_ ]?signal[_ ]?top|copper[_ ]?top|top[_ ]?layer\b|[-_.]f[_.]cu|\.gtl$|\.cmp$", "Copper,L1,Top"),
    (r"copper[_ ]?signal[_ ]?bot|copper[_ ]?bot|bottom[_ ]?layer\b|[-_.]b[_.]cu|\.gbl$|\.sol$", "Copper,L99,Bot"),
    (r"soldermask[_ ]?top|mask[_ ]?top|[-_.]f[_.]mask|\.gts$|\.stc$", "SolderMask,Top"),
    (r"soldermask[_ ]?bot|mask[_ ]?bot|[-_.]b[_.]mask|\.gbs$|\.sts$", "SolderMask,Bot"),
    (r"legend[_ ]?top|silk\w*[_ ]?top|[-_.]f[_.]silk|\.gto$|\.plc$", "Legend,Top"),
    (r"legend[_ ]?bot|silk\w*[_ ]?bot|[-_.]b[_.]silk|\.gbo$|\.pls$", "Legend,Bot"),
    (r"paste[_ ]?top|[-_.]f[_.]paste|\.gtp$|\.crc$", "SolderPaste,Top"),
    (r"paste[_ ]?bot|[-_.]b[_.]paste|\.gbp$|\.crs$", "SolderPaste,Bot"),
    (r"profile|outline|edge[_ ]?cuts|board[_ ]?shape|\.gko$|\.gm1$|\.gml$", "Profile"),
]


def guess_function(path):
    """Назначение слоя по имени файла, если в Gerber нет TF.FileFunction."""
    low = os.path.basename(path).lower()
    if not re.search(r"\.(gbr|ger|pho|art|g[a-z0-9]{1,2}|cmp|sol|stc|sts|plc|pls|crc|crs)$", low):
        return None
    m = re.search(r"(?:inner|in|mid|signal)[_ ]?(\d+)|\.g(\d+)$|\.gp(\d+)$", low)
    for pat, ff in GUESS:
        if re.search(pat, low):
            return ff
    if m:
        n = next(g for g in m.groups() if g)
        return f"Copper,L{int(n) + 1},Inr"
    return None


def layer_names(copper):
    if 99 in copper:  # нижний слой, найденный по имени файла: поставить после внутренних
        f = copper.pop(99)
        copper[max(copper or {0: 0}) + 1] = f
    n = max(copper) if copper else 0
    names = {}
    for idx in copper:
        names[idx] = "F" if idx == 1 else ("B" if idx == n else f"In{idx - 1}")
    return names


def load_holes(drills):
    holes = []
    for f, plated in drills:
        ex = ExcellonFile.open(f)
        for o in ex.objects:
            d = o.aperture.diameter
            if type(o).__name__ == "Flash":
                holes.append({"x": o.x, "y": o.y, "d": d, "plated": plated, "slot": None})
            else:
                holes.append({"x": (o.x1 + o.x2) / 2, "y": (o.y1 + o.y2) / 2, "d": d, "plated": plated,
                              "slot": ((o.x1, o.y1), (o.x2, o.y2))})
    return holes


def load_outline(path):
    g = GerberFile.open(path)
    segs = []
    for o in g.objects:
        for pr in o.to_primitives():
            gg = prim_geom(pr)
            if gg is not None:
                segs.append(gg)
    widths = [getattr(o.aperture, "diameter", 0) or 0 for o in g.objects if getattr(o, "aperture", None) is not None]
    half = (max(widths) / 2) if widths else 0
    u = unary_union(segs)
    polys = [Polygon(r) for r in (u.interiors if u.geom_type == "Polygon" else [])]
    if polys:
        board = max(polys, key=lambda p: p.area).buffer(half, join_style=2)  # по средней линии контура
    else:
        x1, y1, x2, y2 = u.bounds
        board = box(x1, y1, x2, y2)
    return board, u


def load_cpl(path):
    rows = []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    start = next((i for i, ln in enumerate(lines) if re.search(r"Designator|\bRef\b", ln)), 0)
    body = "\n".join(lines[start:])
    import io
    f = io.StringIO(body)
    if True:
        dialect = csv.Sniffer().sniff(body[:2000], delimiters=",;\t")
        for r in csv.DictReader(f, dialect=dialect):
            ref = r.get("Ref") or r.get("Designator")
            x = r.get("PosX") or r.get("Mid X") or r.get("Center-X(mm)")
            y = r.get("PosY") or r.get("Mid Y") or r.get("Center-Y(mm)")
            side = (r.get("Side") or r.get("Layer") or "top").lower()
            if not ref or x is None:
                continue
            rows.append({"ref": ref, "val": r.get("Val") or r.get("Comment") or "",
                         "fp": r.get("Package") or r.get("Footprint") or "",
                         "x": float(str(x).replace("mm", "")), "y": float(str(y).replace("mm", "")),
                         "side": "bottom" if side.startswith("b") else "top"})
    return rows


def align_cpl(rows, byref):
    """Файл координат может быть в другой системе (своё начало, ось Y вверх или вниз).
    Подбирается знак Y и сдвиг по медиане расхождений с центрами площадок SMD."""
    import statistics
    best = None
    for sy in (1, -1):
        dx, dy = [], []
        for r in rows:
            ps = [p for p in byref.get(r["ref"], []) if p["fn"].startswith("SMD")]
            if len(ps) < 2:
                continue
            cx = sum(p["geom"].centroid.x for p in ps) / len(ps)
            cy = sum(p["geom"].centroid.y for p in ps) / len(ps)
            dx.append(cx - r["x"])
            dy.append(cy - sy * r["y"])
        if len(dx) < 3:
            continue
        mx, my = statistics.median(dx), statistics.median(dy)
        err = statistics.median([math.hypot(a - mx, b - my) for a, b in zip(dx, dy)])
        if best is None or err < best[0]:
            best = (err, sy, mx, my)
    if best is None or (best[1] == 1 and abs(best[2]) < 0.01 and abs(best[3]) < 0.01):
        return rows, None
    _, sy, mx, my = best
    out = [dict(r, x=r["x"] + mx, y=sy * r["y"] + my) for r in rows]
    return out, f"Y×{sy}, сдвиг ({mx:.2f}; {my:.2f}) мм"


def classify_no_x2(L, order, holes):
    """Без атрибутов X2 у всех объектов fn = '?': вспышки над отверстиями — переходные
    или выводные площадки, остальные вспышки — SMD, линии — дорожки."""
    pts = [Point(h["x"], h["y"]) for h in holes]
    tree = STRtree(pts) if pts else None
    for lname in order:
        for i in L[lname]:
            if i["fn"] == "Region":
                continue
            if i["kind"] in ("Line", "Arc"):
                i["fn"] = "Conductor"
                continue
            h = None
            if tree is not None:
                c = i["geom"].centroid
                for j in tree.query(c.buffer(0.05)):
                    h = holes[j]
            if h is None:
                i["fn"] = "SMDPad" if lname in (order[0], order[-1]) else "Conductor"
            elif h["plated"] and h["d"] <= 0.45 and i["geom"].area < math.pi * 0.5 ** 2:
                i["fn"] = "ViaPad"
            else:
                i["fn"] = "ComponentPad"


def ibom_shapes(d, layer_key, tf):
    """Фигуры InteractiveHtmlBom со своими цепями в системе Gerber (tf: (x, y) -> (x, y))."""
    out = []
    for fp in d.get("footprints", []):
        for k, p in enumerate(fp.get("pads", []), 1):
            if layer_key not in p.get("layers", []):
                continue
            x, y = tf(*p["pos"])
            w, h = p["size"]
            ang = p.get("angle", 0) or 0
            if p.get("shape") in ("circle",):
                g = Point(x, y).buffer(w / 2, 16)
            elif p.get("shape") == "oval":
                r = min(w, h) / 2
                L_ = max(w, h) / 2 - r
                g = LineString([(-L_, 0), (L_, 0)] if w >= h else [(0, -L_), (0, L_)]).buffer(r, 12)
                g = affinity.translate(affinity.rotate(g, -ang, origin=(0, 0)), x, y)
            else:
                g = affinity.translate(affinity.rotate(box(-w / 2, -h / 2, w / 2, h / 2), -ang, origin=(0, 0)), x, y)
            out.append({"net": p.get("net") or "", "pad": (fp.get("ref", "?"), str(k)), "geom": g, "kind": "pad"})
    for t in d.get("tracks", {}).get(layer_key, []):
        w = t.get("width", 0.2)
        if "end" in t:
            pts = [tf(*t["start"]), tf(*t["end"])]
        elif t.get("type") == "arc" or "radius" in t:
            cx, cy = t["start"]
            r = t["radius"]
            a0, a1 = math.radians(t["startangle"]), math.radians(t["endangle"])
            if a1 < a0:
                a1 += 2 * math.pi
            pts = [tf(cx + r * math.cos(a0 + (a1 - a0) * i / 12), cy + r * math.sin(a0 + (a1 - a0) * i / 12)) for i in range(13)]
        else:
            continue
        out.append({"net": t.get("net") or "", "pad": None, "geom": LineString(pts).buffer(w / 2, 6), "kind": "track"})
    for z in d.get("zones", {}).get(layer_key, []):
        polys = z.get("polygons")
        if isinstance(polys, str):
            polys = json.loads(polys)
        for poly in polys or []:
            pts = [tf(*q) for q in poly]
            if len(pts) >= 3:
                g = Polygon(pts)
                out.append({"net": z.get("net") or "", "pad": None, "geom": g if g.is_valid else g.buffer(0), "kind": "zone"})
    return out


def nets_by_connectivity(L, order, holes):
    """Цепи по связности меди Gerber: связные куски на слоях, сшитые металлизированными
    отверстиями; имя куска — по цепям площадок из перечня. Кусок с площадками разных цепей —
    возможное замыкание (или перечень от другой версии платы)."""
    parent = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    keys = []
    for lname in order:
        v = L[lname]
        for k in range(len(v)):
            parent[(lname, k)] = (lname, k)
            keys.append((lname, k))
        tree = STRtree([i["geom"] for i in v])
        for k, i in enumerate(v):
            for j in tree.query(i["geom"]):
                if j > k and v[j]["geom"].intersects(i["geom"]):
                    union((lname, k), (lname, j))
    for h in holes:
        if not h["plated"]:
            continue
        c = Point(h["x"], h["y"])
        at = []
        for lname in order:
            for k, i in enumerate(L[lname]):
                pass
        for lname in order:
            v = L[lname]
            tree = STRtree([i["geom"] for i in v]) if v else None
            for j in tree.query(c.buffer(h["d"] / 2 + 0.05)) if tree is not None else []:
                if v[j]["geom"].distance(c) < h["d"] / 2 + 0.01:
                    at.append((lname, j))
        for a_, b_ in zip(at, at[1:]):
            union(a_, b_)
    votes = defaultdict(Counter)
    hints = defaultdict(Counter)
    for key in keys:
        i = L[key[0]][key[1]]
        r = find(key)
        if i.get("pad_net"):
            votes[r][i["pad_net"]] += 1
        if i.get("hint_net"):
            hints[r][i["hint_net"]] += i["geom"].area
    conflicts = []
    for key in keys:
        r = find(key)
        i = L[key[0]][key[1]]
        if votes[r]:
            i["net"] = votes[r].most_common(1)[0][0]
        elif hints[r]:
            i["net"] = hints[r].most_common(1)[0][0]
        else:
            i["net"] = ""
    seen = set()
    for key in keys:
        r = find(key)
        if r in seen:
            continue
        seen.add(r)
        if len(votes[r]) > 1:
            conflicts.append(dict(votes[r]))
    return conflicts


def apply_ibom(L, order, path, board, holes=()):
    import lzstring
    text = open(path, encoding="utf-8", errors="replace").read()
    m = re.search(r"pcbdata\s*=\s*JSON\.parse\(LZString\.decompressFromBase64\(['\"]([^'\"]+)['\"]\)\)", text)
    if m:
        d = json.loads(lzstring.LZString().decompressFromBase64(m.group(1)))
    else:
        m = re.search(r"pcbdata\s*=\s*(\{.*?\});?\s*\n", text, re.S)
        d = json.loads(m.group(1))
    keys = {order[0]: "F", order[-1]: "B"}
    # подбор системы координат: знак Y и сдвиг так, чтобы площадки легли на вспышки Gerber
    flashes = [i["geom"].centroid for i in L[order[0]] if i["fn"] in ("SMDPad", "ComponentPad")]
    ftree = STRtree(flashes) if flashes else None
    eb = d.get("edges_bbox", {})
    best = None
    for sy in (1, -1):
        if board is not None and eb:
            y_lo = min(sy * eb["miny"], sy * eb["maxy"])
            dy = board.bounds[1] - y_lo
            dx = board.bounds[0] - eb["minx"]
        else:
            dx = dy = 0.0
        tf = (lambda sy, dx, dy: (lambda x, y: (x + dx, sy * y + dy)))(sy, dx, dy)
        hit = 0
        pads = [p for fp in d.get("footprints", []) for p in fp.get("pads", []) if "F" in p.get("layers", [])][:400]
        for p in pads:
            x, y = tf(*p["pos"])
            if ftree is not None and any(flashes[j].distance(Point(x, y)) < 0.05 for j in ftree.query(Point(x, y).buffer(0.05))):
                hit += 1
        if best is None or hit > best[0]:
            best = (hit, tf, len(pads))
    hit, tf, total = best
    assigned = Counter()
    for lname, key in keys.items():
        shapes = ibom_shapes(d, key, tf)
        if not shapes:
            continue
        tree = STRtree([s["geom"] for s in shapes])
        for i in L[lname]:
            c = i["geom"].representative_point()
            cand = [shapes[j] for j in tree.query(c) if shapes[j]["geom"].contains(c)]
            if not cand:
                cand = [shapes[j] for j in tree.query(i["geom"]) if shapes[j]["geom"].intersects(i["geom"])]
                cand.sort(key=lambda s: -s["geom"].intersection(i["geom"]).area)
            if not cand:
                continue
            pad = next((s for s in cand if s["kind"] == "pad"), None)
            if pad and i["fn"] in ("SMDPad", "ComponentPad"):
                i["pad"] = pad["pad"]
                i["pad_net"] = "" if pad["net"] in ("No Net", "<no net>") else pad["net"]
            i["hint_net"] = "" if cand[0]["net"] in ("No Net", "<no net>") else cand[0]["net"]
            assigned[lname] += 1
    conflicts = nets_by_connectivity(L, order, holes)
    msg = (f"площадок совпало {hit} из {total}, цепи восстановлены по связности меди")
    return msg, conflicts


def same_bus(a, b):
    """Такт и данные одного интерфейса (SPI_SCK и SPI_MISO, SWCLK и SWDIO): соседство штатное."""
    pa, pb = re.split(r"[_\-.]", a)[0].upper(), re.split(r"[_\-.]", b)[0].upper()
    if pa == pb and len(pa) >= 2:
        return True
    pair = {a.upper(), b.upper()}
    return pair == {"SWCLK", "SWDIO"} or pair == {"TCK", "TMS"}


def altium_stackup(folder):
    """Толщина и фольга из .PcbDoc Altium (записи V9_STACK_LAYER*)."""
    for f in glob.glob(os.path.join(folder, "**", "*.PcbDoc"), recursive=True):
        try:
            b = open(f, "rb").read()
        except OSError:
            continue
        lay = defaultdict(dict)
        for m in re.finditer(rb"V9_STACK_LAYER(\d+)_(NAME|COPTHICK|DIELHEIGHT|DIELTYPE)=([^|\r\n`]*)", b):
            lay[int(m.group(1))][m.group(2).decode()] = m.group(3).decode("latin1")
        if not lay:
            continue

        def mm(v):
            v = v.strip()
            return float(v[:-3]) * 0.0254 if v.endswith("mil") else float(v.rstrip("m")) if v.endswith("mm") else float(v)
        cu, thick = [], 0.0
        for k in sorted(lay):
            e = lay[k]
            if "COPTHICK" in e:
                cu.append(round(mm(e["COPTHICK"]) * 1000))
                thick += mm(e["COPTHICK"])
            elif "DIELHEIGHT" in e and e.get("DIELTYPE") != "3":
                thick += mm(e["DIELHEIGHT"])
        return os.path.basename(f), round(thick, 3), cu
    return None


def ellk(k):
    a, b = 1.0, math.sqrt(1 - k * k)
    for _ in range(30):
        a, b = (a + b) / 2, math.sqrt(a * b)
    return math.pi / (2 * a)


def cpwg_z0(w, s, h, er=4.5):
    """Копланарная линия с землёй снизу (оценка конформными отображениями)."""
    a, b = w, w + 2 * s
    k = a / b
    k1 = math.tanh(math.pi * a / (4 * h)) / math.tanh(math.pi * b / (4 * h))
    r = ellk(k) / ellk(math.sqrt(1 - k * k))
    r1 = ellk(k1) / ellk(math.sqrt(1 - k1 * k1))
    ee = (1 + er * r1 / r) / (1 + r1 / r)
    return 60 * math.pi / math.sqrt(ee) / (r + r1)


def microstrip_z0(w, h, er=4.5, t=0.035):
    we = w + t / math.pi * (1 + math.log(2 * h / t))
    u = we / h
    ee = (er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 / u)
    if u <= 1:
        return 60 / math.sqrt(ee) * math.log(8 / u + u / 4)
    return 120 * math.pi / math.sqrt(ee) / (u + 1.393 + 0.667 * math.log(u + 1.444))


# ---------- отчёт ----------

class Report:
    def __init__(self):
        self.lines = []
        self.marks = defaultdict(list)  # вид -> [(x, y)]
        self.counts = Counter()

    def h(self, t):
        self.lines += ["", f"## {t}"]

    def ok(self, t):
        self.lines.append(f"- норма: {t}")

    def bad(self, t, sev="исправить"):
        self.lines.append(f"- **{sev}:** {t}")
        self.counts[sev] += 1

    def info(self, t):
        self.lines.append(f"- {t}")


def fmt_xy(p):
    return f"({p[0]:.1f}; {p[1]:.1f})"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="папка с Gerber и сверловкой")
    ap.add_argument("--zip", help="архив комплекта")
    ap.add_argument("--cpl", help="файл координат (по умолчанию ищется в комплекте)")
    ap.add_argument("--foil", type=int, default=None, help="фольга внешних слоёв, мкм (по умолчанию из .gbrjob)")
    ap.add_argument("--scribe", action="store_true", help="контур скрайбируется (медь до края 0,4 мм)")
    ap.add_argument("--assembly", default="rezonit", help="rezonit или none: проверять требования монтажа")
    ap.add_argument("--out", default=None, help="отчёт в Markdown (по умолчанию в консоль)")
    ap.add_argument("--png", default=None, help="картинка с отметками замечаний")
    ap.add_argument("--ibom", default=None, help="InteractiveHtmlBom .html с цепями (для Gerber без X2)")
    ap.add_argument("--pcb", default=None, help="проверить .kicad_pcb напрямую (KiCad 6–10, без pcbnew и Gerber)")
    a = ap.parse_args()

    tmp = None
    folder = a.dir
    if a.zip:
        tmp = tempfile.mkdtemp(prefix="review_")
        with zipfile.ZipFile(a.zip) as z:
            z.extractall(tmp)
        folder = tmp
    if a.pcb:
        folder = os.path.dirname(os.path.abspath(a.pcb))
    if not folder:
        raise SystemExit("укажите --dir, --zip или --pcb")
    if a.pcb:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import kicad_geom
        kd = kicad_geom.load_kicad_pcb(a.pcb)
        copper = {i + 1: (None, "") for i in range(len(kd["order"]))}
        other = {"Legend,Top": kd["silk"]["Top"], "Legend,Bot": kd["silk"]["Bot"],
                 "SolderMask,Top": kd["mask"]["Top"], "SolderMask,Bot": kd["mask"]["Bot"]}
        inf = kd["info"]
        job = {"GeneralSpecs": {"BoardThickness": inf.get("stack_thickness") or inf.get("thickness"),
                                "Finish": inf.get("finish"),
                                "Size": {"X": round(kd["board"].bounds[2] - kd["board"].bounds[0], 2) if kd["board"] else "?",
                                         "Y": round(kd["board"].bounds[3] - kd["board"].bounds[1], 2) if kd["board"] else "?"}},
               "MaterialStackup": [{"Type": "Copper", "Thickness": c / 1000} for c in inf["copper_um"]]}
        cpl_path, drc = None, []
        order, L, holes, board = kd["order"], kd["L"], kd["holes"], kd["board"]
        pcb_rows = [r for r in kd["rows"] if not r["dnp"] and not r["board_only"]]
    else:
        pcb_rows = None
        copper, other, drills, job, cpl_path, drc = load_set(folder)
    if a.pcb:
        pass
    elif True:
        if not copper:
            raise SystemExit("не найдены Gerber меди (ни атрибута TF.FileFunction, ни узнаваемых имён файлов)")
        cpl_path = a.cpl or cpl_path
        names = layer_names(copper)
        order = [names[i] for i in sorted(copper)]
        L = {}
        for idx, (f, _) in copper.items():
            L[names[idx]] = load_gerber(f)
        holes = load_holes(drills)
        board, outline = load_outline(other["Profile"]) if "Profile" in other else (None, None)
    R = Report()
    R.lines.append("# Проверка платы " + (os.path.basename(a.pcb) + " (без Gerber, по файлу платы)" if a.pcb else "по комплекту Gerber"))
    if not a.pcb and all(i["fn"] in ("?", "Region") for v in L.values() for i in v):
        classify_no_x2(L, order, holes)
        R.info("в Gerber нет атрибутов X2: назначение объектов восстановлено по сверловке")
    ibom_path = a.ibom or next((f for f in glob.glob(os.path.join(folder, "**", "*.htm*"), recursive=True)
                                if "pcbdata" in open(f, encoding="utf-8", errors="replace").read(400000)), None)
    if ibom_path and not a.pcb and not any(i["net"] for v in L.values() for i in v):
        stat, conflicts = apply_ibom(L, order, ibom_path, board, holes)
        R.info(f"цепи взяты из {os.path.basename(ibom_path)}: {stat}")
        if conflicts:
            R.bad(f"в одном куске меди площадки разных цепей ({len(conflicts)} случаев): "
                  + "; ".join(" + ".join(f"{n} ({c})" for n, c in sorted(cf.items(), key=lambda t: -t[1])[:3]) for cf in conflicts[:6])
                  + ". Замыкание или перечень от другой версии платы: проверить в CAD", "внимание")
    for lname in order:
        assign_region_nets(L[lname])
    nets_found = any(i["net"] for v in L.values() for i in v)
    if not nets_found:
        R.bad("в Gerber нет атрибутов цепей (.N): проверки зазоров и контуров неполные. "
              "Выводить Gerber с расширенными атрибутами X2", "внимание")

    # 1. сборка
    R.h("1. Сборка слоёв")
    thick, foils, nlayers = None, [], len(copper)
    if job:
        gs = job.get("GeneralSpecs", {})
        thick = gs.get("BoardThickness")
        for m in job.get("MaterialStackup", []):
            if m.get("Type") == "Copper" and m.get("Thickness"):
                foils.append(round(m["Thickness"] * 1000))
        sz = gs.get("Size", {})
        R.info(f"плата {sz.get('X')} × {sz.get('Y')} мм, слоёв {nlayers}, толщина {thick} мм, "
               f"фольга {', '.join(map(str, foils)) or '?'} мкм, покрытие {gs.get('Finish', '?')}")
        if thick and round(float(thick), 2) not in TYPICAL_THICK:
            R.bad(f"толщина {thick} мм не из типовых у Резонита (1,0 / 1,5 / 2,0 мм): доплата и срок. "
                  "Для двухслойной обычно 1,5 мм")
        if len(set(foils)) > 1:
            R.bad(f"разная фольга по слоям ({', '.join(map(str, foils))} мкм): нетиповая сборка")
    elif altium_stackup(folder):
        fn_, th_, cu_ = altium_stackup(folder)
        thick, foils = th_, cu_
        R.info(f"сборка из {fn_}: толщина около {th_} мм (без маски), фольга {', '.join(map(str, cu_))} мкм")
        if round(th_, 1) not in TYPICAL_THICK:
            R.bad(f"толщина {th_} мм не из типовых у Резонита (1,0 / 1,5 / 2,0 мм)")
        if len(set(cu_)) > 1:
            R.bad(f"разная фольга по слоям ({', '.join(map(str, cu_))} мкм): нетиповая сборка")
    else:
        R.info("нет .gbrjob: толщина и фольга не проверены по файлу задания")
        for f in glob.glob(os.path.join(folder, "**", "*"), recursive=True):
            if f.lower().endswith((".txt", ".md")) and os.path.isfile(f):
                txt = open(f, encoding="utf-8", errors="replace").read()
                for m in re.finditer(r"(толщин[^\n]{0,40}?|thickness[^\n]{0,40}?)(\d[.,]\d+)\s*(мм|mm)", txt, re.I):
                    t = float(m.group(2).replace(",", "."))
                    if 0.4 <= t <= 3.2:
                        R.info(f"в {os.path.basename(f)} указана толщина {t} мм")
                        if t not in TYPICAL_THICK:
                            R.bad(f"толщина {t} мм (по {os.path.basename(f)}) не из типовых у Резонита (1,0 / 1,5 / 2,0 мм)")
                        break
    if not a.foil and not foils:
        R.info("фольга неизвестна (нет .gbrjob и --foil): нормы взяты для 18 мкм; при 35 мкм нужно 0,2/0,2 мм")
    foil_out = a.foil or (foils[0] if foils else 18)
    foil_in = foils[1] if len(foils) > 2 else foil_out
    nearest = lambda f: min(NORM, key=lambda k: abs(k - f))

    # 2. дорожки и зазоры
    R.h("2. Дорожки и зазоры")
    for lname in order:
        v = L[lname]
        foil = foil_out if lname in ("F", "B") else foil_in
        wmin, gmin = NORM[nearest(foil)]
        ws = [i["w"] for i in v if i["fn"] == "Conductor" and i["w"]]
        thin = [i for i in v if i["fn"] == "Conductor" and i["w"] and i["w"] < wmin - 1e-4]
        geoms = [i["geom"] for i in v]
        tree = STRtree(geoms)
        worst, bad = 9.0, []
        for k, i in enumerate(v):
            for j in tree.query(i["geom"].buffer(gmin + 0.05)):
                if j <= k:
                    continue
                o = v[j]
                if i["net"] == o["net"] and i["net"]:
                    continue
                if not i["net"] or not o["net"] or "?" in (i["net"], o["net"]):
                    continue
                d = i["geom"].distance(o["geom"])
                worst = min(worst, d)
                if d < gmin - 1e-3:
                    p = i["geom"].centroid
                    bad.append((d, i["net"], o["net"], (p.x, p.y)))
        msg = f"{lname}: дорожки от {min(ws):.3f} мм, наименьший зазор {worst:.3f} мм (норма {wmin}/{gmin} при {foil} мкм)" if ws else f"{lname}: дорожек нет"
        if thin or bad:
            R.bad(msg + (f"; дорожек тоньше нормы {len(thin)}" if thin else "") + (f"; зазоров меньше нормы {len(bad)}, худший {min(bad)[0]:.3f} мм у {min(bad)[1]} / {min(bad)[2]} {fmt_xy(min(bad)[3])}" if bad else ""))
            for b_ in bad:
                R.marks["зазор"].append(b_[3])
        else:
            R.ok(msg)

    floating = []
    for lname in order:
        area = sum(i["geom"].area for i in L[lname] if i["fn"] == "Region" and i["net"] in ("", "?"))
        if area > 1.0:
            floating.append((lname, area))
    if floating:
        big = [(l, a_) for l, a_ in floating if board is not None and a_ > 0.05 * board.area]
        R.bad("медь без цепи (полигон или островок не подключён): " + ", ".join(f"{l} {a_:.0f} мм²" for l, a_ in floating)
              + (". Сплошной полигон без цепи — плавающая плоскость: сигналы над ней теряют опорный слой, "
                 "плоскость переносит помехи. Назначить полигону цепь (обычно GND)" if big else ". Удалить островки или подключить к земле"),
              "исправить" if big else "желательно")

    # 3. отверстия и пазы
    R.h("3. Отверстия и пазы")
    F = L[order[0]]
    vias = [i for i in F if i["fn"] == "ViaPad"]
    vdiam = Counter(round(2 * math.sqrt(i["geom"].area / math.pi), 2) for i in vias)
    hole_tree_pts = [Point(h["x"], h["y"]) for h in holes]
    htree = STRtree(hole_tree_pts) if holes else None

    def hole_at(geom):
        if htree is None:
            return None
        c = geom.centroid
        for j in htree.query(c.buffer(0.05)):
            return holes[j]
        return None
    small_ring = []
    for i in vias:
        h = hole_at(i["geom"])
        if h:
            ring = math.sqrt(i["geom"].area / math.pi) - h["d"] / 2
            if ring < VIA_RING - 0.01:
                small_ring.append((ring, i["geom"].centroid))
    if vias:
        R.info(f"переходных {len(vias)}, площадки {dict(vdiam)} мм")
    if small_ring:
        R.bad(f"поясок переходных меньше {VIA_RING} мм: {len(small_ring)} шт., худший {min(r for r, _ in small_ring):.3f} мм")
    pad_ring = []
    for i in F:
        if i["fn"] == "ComponentPad":
            h = hole_at(i["geom"])
            if h and h["plated"] and not h["slot"]:
                ring = i["geom"].exterior.distance(Point(h["x"], h["y"])) - h["d"] / 2 if i["geom"].geom_type == "Polygon" else 1
                if ring < PAD_RING - 0.01:
                    pad_ring.append((ring, i["pad"], (h["x"], h["y"])))
    if pad_ring:
        R.bad(f"поясок выводных площадок меньше {PAD_RING} мм: {len(pad_ring)} шт., например "
              + ", ".join(f"{p[1][0]}.{p[1][1]} {p[0]:.2f}" for p in sorted(pad_ring)[:5] if p[1]))
    small = [h for h in holes if h["plated"] and h["d"] < MIN_HOLE - 1e-3]
    if small:
        R.bad(f"металлизированные отверстия меньше {MIN_HOLE} мм: {len(small)}")
    dl = Counter((round(h["d"], 2), "PTH" if h["plated"] else "NPTH", "паз" if h["slot"] else "") for h in holes)
    R.info("сверловка: " + ", ".join(f"{d} {p}{' ' + s if s else ''} × {n}" for (d, p, s), n in sorted(dl.items())))
    for h in holes:
        if not h["slot"]:
            continue
        (x1, y1), (x2, y2) = h["slot"]
        length = math.hypot(x2 - x1, y2 - y1) + h["d"]
        wmin = SLOT_MIN_PLATED if h["plated"] else SLOT_MIN_NPTH
        ratio = length / h["d"]
        probs = []
        if h["d"] < wmin - 1e-3:
            probs.append(f"ширина {h['d']:.2f} мм меньше {wmin}")
        if not SLOT_LEN[0] <= ratio <= SLOT_LEN[1]:
            probs.append(f"длина {length:.2f} мм = {ratio:.1f} ширины (нужно 2,4–10)")
        if probs:
            R.bad(f"паз {fmt_xy((h['x'], h['y']))}: " + "; ".join(probs))
            R.marks["паз"].append((h["x"], h["y"]))

    # 4. край, крепёж, внутренние слои
    R.h("4. Край платы и крепёж")
    n4 = len(R.lines)
    if board is not None:
        edge_lim = EDGE_SCRIBE if a.scribe else EDGE_MILL
        ext = board.exterior
        for lname in order:
            close = [(ext.distance(i["geom"]), i) for i in L[lname] if ext.distance(i["geom"]) < EDGE_SCRIBE]
            if not close:
                continue
            d0, i0 = min(close, key=lambda t: t[0])
            txt = f"{lname}: медь {d0:.3f} мм от края ({i0['net'] or '?'}, {i0['fn']}), объектов ближе 0,4 мм: {len(close)}"
            if d0 < edge_lim - 1e-3:
                R.bad(txt + f"; норма {edge_lim} мм")
            else:
                R.info(txt + ". Допустимо при фрезеровке контура (0,25 мм), при скрайбировании нужно 0,4 мм")
    if board is not None:
        near_edge = defaultdict(lambda: [9.0, 0.0])
        ext = board.exterior
        for lname in order:
            for i in L[lname]:
                if i["fn"] != "Conductor" or not i["line"] or not i["net"] or GND_RE.match(i["net"]):
                    continue
                d = ext.distance(i["geom"])
                if d < 2.0:
                    seg = LineString(i["line"])
                    inside = seg.intersection(ext.buffer(2.0 + (i["w"] or 0) / 2))
                    rec = near_edge[i["net"]]
                    rec[0] = min(rec[0], d)
                    rec[1] += inside.length
        long_runs = {n: v for n, v in near_edge.items() if v[1] > 5}
        if long_runs:
            R.bad("сигнальные дорожки ближе 2 мм к краю на длине больше 5 мм: "
                  + ", ".join(f"{n} {v[1]:.0f} мм (до {v[0]:.1f} мм)" for n, v in sorted(long_runs.items(), key=lambda t: -t[1][1])[:10])
                  + ". У края хуже экранирование и выше наводки, для чувствительных цепей увести внутрь на 3 мм", "желательно")
    for h in holes:
        if h["plated"] or h["slot"]:
            continue
        c = Point(h["x"], h["y"])
        head = c.buffer(h["d"] / 2 + max(1.3, h["d"] * 0.6))
        for lname in (order[0], order[-1]):
            disk = c.buffer(h["d"] / 2 + 0.01)
            near = [(c.distance(i["geom"]) - h["d"] / 2, i) for i in L[lname]
                    if c.distance(i["geom"]) - h["d"] / 2 < 3 and not i["geom"].within(disk)]
            if near:
                d0, i0 = min(near, key=lambda t: t[0])
                if d0 < NPTH_COPPER - 1e-3:
                    R.bad(f"отверстие {h['d']} мм {fmt_xy((h['x'], h['y']))}: медь {i0['net']} в {d0:.2f} мм на {lname} (норма {NPTH_COPPER})")
            under = sorted({i["net"] for i in L[lname] if i["geom"].intersects(head) and i["net"]
                            and not GND_RE.match(i["net"]) and not i["geom"].within(disk)})
            is_mount = not h.get("fp") or "mount" in h.get("fp", "").lower() or re.match(r"^M?H\d", h.get("ref") or "")
            if under and 2.5 <= h["d"] <= 4.6 and is_mount:
                R.bad(f"под головкой винта у отверстия {fmt_xy((h['x'], h['y']))} на {lname}: {', '.join(under[:6])}. "
                      "Маска не изолирует, нужна запретная зона", "желательно")
                R.marks["крепёж"].append((h["x"], h["y"]))
    if len(R.lines) == n4:
        R.ok("медь не ближе 0,4 мм к краю, у крепёжных отверстий только земля")
    inner = [n for n in order if n.startswith("In")]
    for lname in inner:
        v = L[lname]
        tree = STRtree([i["geom"] for i in v])
        cnt, worst = 0, None
        for h in holes:
            c = Point(h["x"], h["y"])
            hole_net = None
            for j in tree.query(c):
                if v[j]["geom"].contains(c) and v[j]["fn"] in ("ViaPad", "ComponentPad"):
                    hole_net = v[j]["net"]
            for j in tree.query(c.buffer(h["d"] / 2 + INNER_HOLE_COPPER)):
                o = v[j]
                if o["net"] == hole_net:
                    continue
                d = c.distance(o["geom"]) - h["d"] / 2
                if d < INNER_HOLE_COPPER - 1e-3:
                    cnt += 1
                    worst = min(worst or 9, d)
        if cnt:
            R.bad(f"{lname}: отверстие ближе {INNER_HOLE_COPPER} мм к чужой меди: {cnt} мест, худшее {worst:.2f} мм")
        else:
            R.ok(f"{lname}: отверстия не ближе {INNER_HOLE_COPPER} мм к чужой меди")

    # 5. маркировка и маска
    R.h("5. Маркировка и маска")
    for key in ("Legend,Top", "Legend,Bot"):
        if key in other:
            it = other[key] if isinstance(other[key], list) else load_gerber(other[key])
            thin = [i for i in it if i["w"] and i["w"] < SILK_MIN - 1e-3]
            if thin:
                R.bad(f"{key}: линий тоньше {SILK_MIN} мм — {len(thin)} (толщины {sorted({round(i['w'], 3) for i in thin})})", "желательно")
            else:
                R.ok(f"{key}: линии не тоньше {SILK_MIN} мм")
    for key in ("SolderMask,Top", "SolderMask,Bot"):
        if key not in other:
            continue
        ops = [i["geom"] for i in (other[key] if isinstance(other[key], list) else load_gerber(other[key])) if i["geom"] is not None]
        if isinstance(other[key], list):
            ops = list(unary_union(ops).geoms) if ops and hasattr(unary_union(ops), "geoms") else ([unary_union(ops)] if ops else [])
        tree = STRtree(ops)
        webs = []
        for k, g in enumerate(ops):
            for j in tree.query(g.buffer(MASK_WEB)):
                if j > k:
                    d = g.distance(ops[j])
                    if 0 < d < MASK_WEB - 1e-3:
                        webs.append((d, g.centroid))
        if webs:
            R.bad(f"{key}: перемычек маски уже {MASK_WEB} мм — {len(webs)}, худшая {min(w for w, _ in webs):.3f} мм "
                  "(перемычка не удержится, между площадками возможны мосты припоя)")
        else:
            R.ok(f"{key}: перемычки маски не уже {MASK_WEB} мм")

    # 6. переходные в площадках
    R.h("6. Переходные в площадках SMD")
    vip = Counter()
    for lname in (order[0], order[-1]):
        smd = [i for i in L[lname] if i["fn"] in ("SMDPad", "SMDPad,CuDef", "SMDPad,SMDef") or (i["fn"].startswith("SMDPad"))]
        if not smd:
            continue
        t = STRtree([i["geom"] for i in smd])
        for vv in [i for i in L[lname] if i["fn"] == "ViaPad"]:
            c = vv["geom"].centroid
            for j in t.query(c.buffer(0.05)):
                if smd[j]["geom"].buffer(0.05).contains(c):
                    p = smd[j]["pad"]
                    vip[f"{p[0]}.{p[1]}" if p else fmt_xy((c.x, c.y))] += 1
                    R.marks["переходное в площадке"].append((c.x, c.y))
    if vip:
        R.bad(f"переходные в площадках ({sum(vip.values())} шт.): " + ", ".join(f"{k} ({n})" if n > 1 else k for k, n in sorted(vip.items()))
              + ". Припой уходит в отверстие; Резонит просит не ставить переходные на площадки. Сдвинуть к краю площадки за вскрытие маски или заказать заполнение")
    else:
        R.ok("переходных в площадках нет")

    # 7. монтаж
    pads = []
    for lname in (order[0], order[-1]):
        for i in L[lname]:
            if i["pad"]:
                pads.append({"ref": i["pad"][0], "pin": i["pad"][1] if len(i["pad"]) > 1 else "",
                             "net": i["net"], "geom": i["geom"], "layer": lname, "fn": i["fn"]})
    byref = defaultdict(list)
    for p in pads:
        byref[p["ref"]].append(p)
    rows = pcb_rows if pcb_rows is not None else (load_cpl(cpl_path) if cpl_path else [])
    if a.assembly != "none":
        R.h("7. Монтаж")
        if board is not None:
            bw, bh = board.bounds[2] - board.bounds[0], board.bounds[3] - board.bounds[1]
            if min(bw, bh) < 70:
                R.bad(f"плата {bw:.0f} × {bh:.0f} мм меньше минимальной заготовки для монтажа у Резонита (70 × 70 мм): "
                      "монтаж только в групповой заготовке. Заложить её сразу: технологические поля 5 мм, реперы на полях", "внимание")
        fid = [i for lname in (order[0], order[-1]) for i in L[lname] if "Fiducial" in i["fn"]]
        fid_refs = [r for r in byref if r.upper().startswith(("FID", "REF", "FD"))]
        nf = max(len(fid), len(fid_refs))
        if nf < 3:
            R.bad(f"реперных знаков {nf}, для автоматического монтажа нужно не меньше трёх")
        else:
            R.ok(f"реперных знаков {nf}")
        if rows:
            rows, how = align_cpl(rows, byref)
            if how:
                R.info(f"координаты приведены к системе Gerber: {how}")
        if rows and board is not None:
            x1, y1, x2, y2 = board.bounds
            w_, h_ = x2 - x1, y2 - y1
            edges = ("y",) if w_ > h_ + 1 else (("x",) if h_ > w_ + 1 else ("x", "y"))
            near, bottom, mism = [], [], []
            for r in rows:
                if r["ref"].upper().startswith("FID"):
                    continue
                side = order[-1] if r["side"] == "bottom" else order[0]
                ps = [p for p in byref.get(r["ref"], []) if p["layer"] == side] or byref.get(r["ref"], [])
                if r["side"] == "bottom" and any(p["fn"].startswith("SMD") for p in ps):
                    bottom.append(r["ref"])
                if not ps:
                    continue
                bx1 = min(p["geom"].bounds[0] for p in ps)
                by1 = min(p["geom"].bounds[1] for p in ps)
                bx2 = max(p["geom"].bounds[2] for p in ps)
                by2 = max(p["geom"].bounds[3] for p in ps)
                ds = []
                if "y" in edges:
                    ds += [by1 - y1, y2 - by2]
                if "x" in edges:
                    ds += [bx1 - x1, x2 - bx2]
                d = min(ds)
                smd_part = any(p["fn"].startswith("SMD") for p in ps)
                if d < EDGE_PARTS - 0.05 and smd_part:
                    near.append((r["ref"], d))
                cx = sum(p["geom"].centroid.x for p in ps) / len(ps)
                cy = sum(p["geom"].centroid.y for p in ps) / len(ps)
                if math.hypot(cx - r["x"], cy - r["y"]) > 1.0 and all(p["fn"].startswith("SMD") for p in ps):
                    mism.append((r["ref"], math.hypot(cx - r["x"], cy - r["y"])))
            if near:
                R.bad(f"SMD-детали ближе {EDGE_PARTS:g} мм к {'длинным краям' if len(edges) == 1 else 'краям (плата квадратная)'} ({len(near)} шт.): "
                      + ", ".join(f"{r} {d:.1f}" for r, d in sorted(near, key=lambda t: t[1])[:25])
                      + ". Нужны технологические поля 5 мм или отодвинуть детали")
                for r, _ in near:
                    ps = byref.get(r, [])
                    if ps:
                        R.marks["у края"].append((sum(p["geom"].centroid.x for p in ps) / len(ps),
                                                   sum(p["geom"].centroid.y for p in ps) / len(ps)))
            else:
                R.ok("детали не ближе 5 мм к длинным краям")
            if bottom:
                R.bad(f"на нижней стороне {len(bottom)} SMD-деталей ({', '.join(bottom[:12])}{'…' if len(bottom) > 12 else ''}): "
                      "второй трафарет и второй проход. Перенести наверх, если есть место", "желательно")
                for r in rows:
                    if r["ref"] in bottom:
                        R.marks["SMD снизу"].append((r["x"], r["y"]))
            else:
                R.ok("SMD-монтаж односторонний")
            if mism:
                R.bad("координаты не совпадают с центром площадок: " + ", ".join(f"{r} {d:.1f} мм" for r, d in mism[:10])
                      + ". Сообщить монтажнику или исправить точку привязки посадочного места", "внимание")
        elif not rows:
            R.info("файл координат не найден: проверки размещения пропущены")

    # 8. контуры преобразователей
    R.h("8. Контуры преобразователей")
    gnd_vias = [i["geom"].centroid for i in F if i["fn"] == "ViaPad" and GND_RE.match(i["net"] or "")]
    caps = defaultdict(list)
    for p in pads:
        if re.match(r"^C\d+", p["ref"]):
            caps[p["ref"]].append(p)
    found = False
    n_lines = len(R.lines)
    net_pads = Counter(p["net"] for p in pads if p["net"])
    ind_nets = {p["net"] for p in pads if re.match(r"^L\d+", p["ref"]) and p["geom"].area > 2.5 and p["net"]
                and net_pads[p["net"]] <= 6}  # узел SW: микросхема, дроссель, конденсатор вольтдобавки
    for ref, ps in sorted(byref.items()):
        if not IC_RE.match(ref):
            continue
        if not any(SW_RE.search(p["net"] or "") or (p["net"] in ind_nets and not GND_RE.match(p["net"])) for p in ps):
            continue
        found = True
        gpins = [p for p in ps if GND_RE.match(p["net"] or "")]
        supply = sorted({p["net"] for p in ps if p["net"] and not GND_RE.match(p["net"]) and not NOT_SUPPLY_RE.search(p["net"])
                         and p["net"] not in ind_nets and not p["net"].startswith(("unconnected", "Net-("))
                         and PWRNET_RE.search(p["net"])})
        for net in supply:
            pin = [p for p in ps if p["net"] == net]
            best = None
            for cref, cps in caps.items():
                cn = [c for c in cps if c["net"] == net]
                cg = [c for c in cps if GND_RE.match(c["net"] or "")]
                if not cn or not cg:
                    continue
                dv = min(c["geom"].distance(q["geom"]) for c in cn for q in pin)
                dg = min(c["geom"].distance(q["geom"]) for c in cg for q in gpins) if gpins else 99
                if best is None or dv + dg < best[1] + best[2]:
                    best = (cref, dv, dg)
            if best:
                txt = f"{ref} {net}: ближайший конденсатор {best[0]}, до вывода {best[1]:.1f} мм, до земли микросхемы {best[2]:.1f} мм"
                if best[1] > 3 or best[2] > 3:
                    R.bad(txt + ". Контур с большой площадью: конденсатор вплотную к выводам", "желательно")
                else:
                    R.ok(txt)
        if gpins and gnd_vias:
            dmin = min(q["geom"].distance(v) for q in gpins for v in gnd_vias)
            if dmin > 1.5:
                R.bad(f"{ref}: ближайшее земляное переходное в {dmin:.1f} мм от вывода земли. Поставить 2–3 рядом", "желательно")
                c = gpins[0]["geom"].centroid
                R.marks["земля преобразователя"].append((c.x, c.y))
    if not found:
        R.info("микросхем с выводом SW не найдено")
    elif len(R.lines) == n_lines:
        R.info("у преобразователей не найдено конденсаторов между питанием и землёй (проверить вручную)")

    # 9. опорная медь под сигналами
    R.h("9. Опорная медь под сигналами")
    hole_pts = [Point(h["x"], h["y"]) for h in holes]
    hole_zone = unary_union([p.buffer(0.65) for p in hole_pts]) if hole_pts else None
    planes = {}
    for lname in order:
        area = Counter()
        for i in L[lname]:
            if i["fn"] == "Region" and i["net"]:
                area[i["net"]] += i["geom"].area
        big = {n for n, s in area.items() if board is not None and s > 0.05 * board.area}
        if big:
            planes[lname] = (big, unary_union([i["geom"] for i in L[lname] if i["net"] in big]))
    pairs = []
    for k, lname in enumerate(order):
        cand = [order[k - 1]] if k > 0 else []
        cand += [order[k + 1]] if k + 1 < len(order) else []
        refs = [c for c in cand if c in planes]
        if refs:
            pairs.append((lname, refs))
    for lname, refs in pairs:
        per_net = defaultdict(float)
        runs = defaultdict(int)
        for i in L[lname]:
            if i["fn"] != "Conductor" or not i["line"] or (i["net"] and any(i["net"] in planes[r][0] for r in refs)):
                continue
            seg = LineString(i["line"])
            if seg.length < 0.05:
                continue
            ref_cu = [planes[r][1] for r in refs]
            gap = seg
            for cu in ref_cu:
                gap = gap.difference(cu)
            if hole_zone is not None:
                gap = gap.difference(hole_zone)
            if gap.is_empty:
                continue
            parts = list(gap.geoms) if hasattr(gap, "geoms") else [gap]
            for part in parts:
                if part.length > 1.0:
                    per_net[i["net"] or "?"] += part.length
                    runs[i["net"] or "?"] += 1
                    R.marks["над разрывом"].append(part.centroid.coords[0])
        if per_net:
            top = sorted(per_net.items(), key=lambda t: -t[1])[:12]
            R.bad(f"{lname} над разрывами {'/'.join(refs)} (участков длиннее 1 мм: {sum(runs.values())}): "
                  + ", ".join(f"{n} {l:.0f} мм" for n, l in top)
                  + ". Для быстрых сигналов и тактов исправлять, медленным достаточно земляного переходного у разрыва", "желательно")
        else:
            R.ok(f"{lname}: под дорожками везде опорная медь {'/'.join(refs)}")
    if not pairs:
        R.info("опорных полигонов не найдено")
    if len(order) == 2 and order[-1] in planes:
        segs = [i for i in L[order[-1]] if i["fn"] == "Conductor" and i["line"] and i["net"] not in planes[order[-1]][0]]
        if segs:
            U = unary_union([i["geom"].buffer(0.25) for i in segs])
            chains = list(U.geoms) if hasattr(U, "geoms") else [U]
            spans = sorted((math.hypot(c.bounds[2] - c.bounds[0], c.bounds[3] - c.bounds[1]), c) for c in chains)[::-1]
            longn = defaultdict(float)
            for i in segs:
                (x1, y1), (x2, y2) = i["line"]
                longn[i["net"]] += math.hypot(x2 - x1, y2 - y1)
            R.info(f"разрезы нижней земли дорожками: самые длинные {', '.join(f'{s:.0f}' for s, _ in spans[:5])} мм; "
                   "больше всего меди снизу у " + ", ".join(f"{n} {l:.0f} мм" for n, l in sorted(longn.items(), key=lambda t: -t[1])[:6]))

    # 9а. сшивка земляных заливок
    stitch = [i["geom"].centroid for i in L[order[0]] if GND_RE.match(i["net"] or "") and i["fn"] in ("ViaPad", "ComponentPad")]
    if len(order) >= 2 and stitch:
        st_tree = STRtree(stitch)
        for lname in (order[0], order[-1]):
            pour = unary_union([i["geom"] for i in L[lname] if i["fn"] == "Region" and GND_RE.match(i["net"] or "")])
            if pour.is_empty or (board is not None and pour.area < 0.1 * board.area):
                continue
            x0, y0, x1, y1 = pour.bounds
            worst, wp = 0.0, None
            step = 1.0
            y = y0
            while y <= y1:
                x = x0
                while x <= x1:
                    pt = Point(x, y)
                    if pour.contains(pt):
                        j = st_tree.nearest(pt)
                        dd = pt.distance(stitch[j])
                        if dd > worst:
                            worst, wp = dd, (x, y)
                    x += step
                y += step
            nv = sum(1 for i in L[order[0]] if i["fn"] == "ViaPad" and GND_RE.match(i["net"] or ""))
            txt = (f"{lname}: заливка земли {pour.area:.0f} мм², земляных переходных {nv}, "
                   f"самая дальняя точка от сшивки {worst:.1f} мм {fmt_xy(wp) if wp else ''}")
            if worst > 15:
                R.bad(txt + ". Заливку сшивать с соседними земляными слоями сеткой 5–10 мм и по краю "
                      "(stitch_grid); несшитый кусок заливки работает как антенна", "желательно")
                R.marks["нет сшивки"].append(wp)
            else:
                R.ok(txt)

    # 9в. узкие места силовых полигонов
    conn_re = re.compile(r"^(X|J|XP|XS|CN|P)\d", re.I)
    area_by_net = Counter()
    for lname in order:
        for i in L[lname]:
            if i["fn"] == "Region" and i["net"] and not GND_RE.match(i["net"]) and i["net"] != "?":
                area_by_net[i["net"]] += i["geom"].area
    power_nets = [n for n, a_ in area_by_net.items() if a_ > 20]
    if power_nets:
        R.h("Силовые полигоны: узкие места")
        for net in power_nets:
            pads_n = [p for p in pads if p["net"] == net]
            conn = [p["geom"] for p in pads_n if conn_re.match(p["ref"])]
            other_ = [p for p in pads_n if not conn_re.match(p["ref"])]
            if not conn or not other_:
                continue
            big = Counter(p["ref"] for p in other_ if p["geom"].area > 1.0)
            if not big:
                continue
            tgt_ref = max(big, key=lambda r: sum(p["geom"].area for p in other_ if p["ref"] == r))
            tgt = [p["geom"] for p in other_ if p["ref"] == tgt_ref]
            total_i, parts = 0.0, []
            for lname in order:
                cu = unary_union([i["geom"] for i in L[lname] if i["net"] == net])
                if cu.is_empty:
                    continue
                a_g, b_g = unary_union(conn), unary_union(tgt)
                lo, hi = 0.0, 6.0
                if not any(c.intersects(a_g) and c.intersects(b_g) for c in (cu.geoms if hasattr(cu, "geoms") else [cu])):
                    continue
                for _ in range(18):
                    r = (lo + hi) / 2
                    e = cu.buffer(-r)
                    comps = list(e.geoms) if hasattr(e, "geoms") else [e]
                    if any(not c.is_empty and c.intersects(a_g.buffer(r + 0.01)) and c.intersects(b_g.buffer(r + 0.01)) for c in comps):
                        lo = r
                    else:
                        hi = r
                neck = 2 * lo
                foil = foil_out if lname in ("F", "B") else foil_in
                k = 0.048 if lname in ("F", "B") else 0.024
                amps = k * 20 ** 0.44 * ((neck / 0.0254) * (foil * 1.378 / 35)) ** 0.725
                total_i += amps
                parts.append(f"{lname} {neck:.1f} мм")
            if parts:
                R.info(f"{net}: от разъёма до {tgt_ref} узкое место {', '.join(parts)}; по IPC-2221 при нагреве 20 °C "
                       f"около {total_i:.0f} А. Сравнить с током цепи и с номиналом {tgt_ref}")

    # 9б. ВЧ-линии к антенным разъёмам
    rf_refs = [r["ref"] for r in rows if re.match(r"^(X|J|CN|ANT|AE|P)", r["ref"], re.I)
               and re.search(r"SMA|MMCX|U\.?FL|IPEX|ANT|BNC|SMB\b|MHF", r.get("fp", "") + " " + r.get("val", ""), re.I)] if rows else []
    rf_refs += [r for r in byref if re.match(r"^(XW|ANT|AE|J_?ANT)\d*", r, re.I) and r not in rf_refs]
    if rf_refs:
        R.h("ВЧ-тракт к антенным разъёмам")
        h_ = (thick or 1.6) - 0.07 if thick else 1.5
        for ref in rf_refs:
            nets = Counter(p["net"] for p in byref.get(ref, []) if p["net"] and not GND_RE.match(p["net"]))
            if not nets:
                continue
            net = nets.most_common(1)[0][0]
            segs = [i for i in L[order[0]] if i["fn"] == "Conductor" and i["net"] == net and i["w"]]
            if not segs:
                R.info(f"{ref} ({net}): дорожек на верхнем слое нет")
                continue
            length = sum(LineString(i["line"]).length for i in segs)
            w = min(i["w"] for i in segs)
            gnd_f = unary_union([i["geom"] for i in L[order[0]] if GND_RE.match(i["net"] or "")])
            gap = min(gnd_f.distance(i["geom"]) for i in segs) if not gnd_f.is_empty else 9
            z_ms = microstrip_z0(w, h_)
            z_cp = cpwg_z0(w, max(gap, 0.05), h_) if gap < 2 * h_ else z_ms
            wz = None
            for ww in [x / 100 for x in range(20, 400, 5)]:
                if cpwg_z0(ww, 0.2, h_) <= 50:
                    wz = ww
                    break
            txt = (f"{ref} ({net}): дорожка {w:.2f} мм, длина {length:.1f} мм, зазор до земли {gap:.2f} мм, "
                   f"оценка {z_cp:.0f} Ом при диэлектрике {h_:.2f} мм")
            if abs(z_cp - 50) > 10:
                R.bad(txt + f". Для 50 Ом копланарная линия с землёй снизу примерно {wz:.2f} мм при зазоре 0,2 мм "
                      "(уточнить в калькуляторе), вдоль неё ряд земляных переходных, площадки под П-цепь согласования", "желательно")
            else:
                R.ok(txt)

    # 10. соседство тактовых цепей
    R.h("10. Такты рядом с другими сигналами")
    clk_found = clk_bad = False
    for lname in order:
        segs = [i for i in L[lname] if i["fn"] == "Conductor" and i["line"] and i["net"]]
        if not segs:
            continue
        tree = STRtree([i["geom"] for i in segs])
        par = defaultdict(float)
        for i in segs:
            if not CLK_RE.search(i["net"]):
                continue
            clk_found = True
            zone = LineString(i["line"]).buffer((i["w"] or 0.2) / 2 + 0.4, cap_style=2)
            for j in tree.query(zone):
                o = segs[j]
                if o["net"] == i["net"] or GND_RE.match(o["net"]) or CLK_RE.search(o["net"]) or same_bus(i["net"], o["net"]):
                    continue
                inter = LineString(o["line"]).intersection(zone)
                if inter.length > 0:
                    par[(i["net"], o["net"])] += inter.length
        bad = {k: v for k, v in par.items() if v > 5}
        clk_bad = clk_bad or bool(bad)
        if bad:
            R.bad(f"{lname}: такт идёт вплотную (зазор до 0,3 мм) к другим цепям: "
                  + ", ".join(f"{c}–{o} {l:.0f} мм" for (c, o), l in sorted(bad.items(), key=lambda t: -t[1])[:8])
                  + ". Развести на 3 ширины или проложить землю между ними", "желательно")
    if not clk_found:
        R.info("тактовых цепей (CLK, SCK, XTAL, OSC) не найдено")
    elif not clk_bad:
        R.ok("такты не идут вплотную к другим цепям дольше 5 мм")

    if a.pcb:
        pro = os.path.splitext(a.pcb)[0] + ".kicad_pro"
        if os.path.exists(pro):
            try:
                pj = json.load(open(pro, encoding="utf-8"))
                sev = pj["board"]["design_settings"]["rule_severities"]
                ign = [k for k, v in sev.items() if v == "ignore"]
                drc.append((os.path.basename(pro), {"ignored_checks": [{"key": k} for k in ign]}))
                rules = pj["board"]["design_settings"].get("rules", {})
                R.info(f"правила проекта: зазор {rules.get('min_clearance')}, дорожка {rules.get('min_track_width')}, "
                       f"отверстие до меди {rules.get('min_hole_clearance')}, медь до края {rules.get('min_copper_edge_clearance')} мм")
                wmin, gmin = NORM[nearest(foil_out)]
                low = []
                cls = [c for c in pj.get("net_settings", {}).get("classes", []) if isinstance(c, dict)]
                for c in cls:
                    if (c.get("clearance") or 9) < gmin - 1e-6:
                        low.append(f"класс {c.get('name')}: зазор {c.get('clearance')}")
                    if (c.get("track_width") or 9) < wmin - 1e-6:
                        low.append(f"класс {c.get('name')}: дорожка {c.get('track_width')}")
                if (rules.get("min_hole_clearance") or 9) < INNER_HOLE_COPPER - 1e-6 and len(order) > 2:
                    low.append(f"отверстие до меди {rules.get('min_hole_clearance')} (внутренние слои Резонита 0,25)")
                if low:
                    R.bad(f"правила проекта ниже базовых норм Резонита при {foil_out} мкм ({wmin}/{gmin}): " + ", ".join(low)
                          + ". Поднять правила и перепроверить DRC, иначе заказ пойдёт по продвинутому варианту")
            except (KeyError, ValueError):
                pass

    # 11. отключённые проверки DRC
    if drc:
        R.h("11. Отключённые проверки DRC")
        for f, d in drc:
            keys = [c.get("key") for c in d.get("ignored_checks", [])]
            risky = [k for k in keys if k in ("solder_mask_bridge", "pth_inside_courtyard", "npth_inside_courtyard",
                                               "missing_courtyard", "net_conflict", "lib_footprint_mismatch", "footprint_type_mismatch")]
            R.info(f"{os.path.basename(f)}: отключено {len(keys)}, из них стоит перепроверить: {', '.join(risky) or 'нет'}")

    R.lines += ["", f"Итог: исправить {R.counts['исправить']}, желательно {R.counts['желательно']}, внимание {R.counts['внимание']}."]
    text = "\n".join(R.lines) + "\n"
    if a.out:
        open(a.out, "w", encoding="utf-8").write(text)
        print(f"Отчёт: {a.out}")
    else:
        sys.stdout.write(text)
    if a.png:
        draw_png(a.png, L, order, board, holes, R.marks)
        print(f"Картинка: {a.png}")


def draw_png(path, L, order, board, holes, marks):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    def fill(ax, g, **kw):
        for p in (g.geoms if hasattr(g, "geoms") else [g]):
            if p.geom_type == "Polygon":
                x, y = p.exterior.xy
                ax.fill(x, y, **kw)
    fig, ax = plt.subplots(figsize=(13, 10))
    for i in L[order[-1]]:
        if i["fn"] == "Conductor":
            fill(ax, i["geom"], color="#2c6fd0", alpha=0.45, lw=0)
    for i in L[order[0]]:
        fill(ax, i["geom"], color="#e8c9c6" if i["fn"] == "Region" else "#c0504d", alpha=0.9 if i["fn"] != "Region" else 0.6, lw=0)
    if board is not None:
        x, y = board.exterior.xy
        ax.plot(x, y, "k-", lw=1)
    for h in holes:
        if not h["plated"]:
            ax.add_patch(plt.Circle((h["x"], h["y"]), h["d"] / 2, color="k"))
    style = {"переходное в площадке": ("o", "red"), "паз": ("s", "magenta"), "у края": ("^", "orange"),
             "SMD снизу": ("s", "#0040ff"), "зазор": ("x", "red"), "крепёж": ("o", "purple"),
             "земля преобразователя": ("D", "#008000"), "над разрывом": (".", "#ff7f00"),
             "нет сшивки": ("*", "#8b0000")}
    for k, pts in marks.items():
        if not pts:
            continue
        m, c = style.get(k, ("o", "k"))
        xs, ys = zip(*pts)
        ax.scatter(xs, ys, marker=m, s=60 if m != "." else 14, facecolors="none" if m in "os^D" else c,
                   edgecolors=c, linewidths=1.6, label=f"{k} ({len(pts)})", zorder=5)
    ax.set_aspect("equal")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.04), ncol=4, fontsize=9, frameon=False)
    ax.set_title("Замечания проверки (вид сверху: верхний слой и дорожки нижнего)")
    fig.savefig(path, dpi=110, bbox_inches="tight")


if __name__ == "__main__":
    main()
