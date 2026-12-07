#!/usr/bin/env python3
"""Чтение .kicad_pcb (KiCad 6–10) без модуля pcbnew: геометрия меди по цепям, отверстия,
контур, маска, маркировка, компоненты. Нужен для review_gerbers.py --pcb, когда версия
KiCad проекта новее установленной или KiCad нет вовсе.

Ограничения: площадки custom и trapezoid берутся прямоугольником по размеру, скругления
roundrect не учитываются (зазоры получаются чуть меньше настоящих, в запас), заливки
полигонов берутся из файла как есть (если плата сохранена без заливки, полигонов не будет).
"""
import math
import re
from collections import defaultdict

from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union


# ---------- S-выражения ----------

TOKEN = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


def parse(text):
    stack = [[]]
    for m in TOKEN.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append([])
        elif t == ")":
            node = stack.pop()
            stack[-1].append(node)
        elif t.startswith('"'):
            stack[-1].append(bytes(t[1:-1], "utf-8").decode("unicode_escape").encode("latin1").decode("utf-8", "replace")
                             if "\\" in t else t[1:-1])
        else:
            stack[-1].append(t)
    return stack[0][0]


def kids(node, name):
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def kid(node, name):
    for c in node:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def num(node, i=1, default=0.0):
    try:
        return float(node[i])
    except (TypeError, IndexError, ValueError):
        return default


def xy(node):
    return (num(node, 1), num(node, 2))


# ---------- геометрия ----------

def tf_point(p, at):
    """Точка из системы посадочного места в систему платы (ось Y вниз, поворот против часовой на экране)."""
    x, y = p
    fx, fy, rot = at
    a = math.radians(rot)
    return (fx + x * math.cos(a) + y * math.sin(a), fy - x * math.sin(a) + y * math.cos(a))


def arc3(p1, pm, p2, n=16):
    (x1, y1), (xm, ym), (x2, y2) = p1, pm, p2
    d = 2 * (x1 * (ym - y2) + xm * (y2 - y1) + x2 * (y1 - ym))
    if abs(d) < 1e-12:
        return [p1, p2]
    ux = ((x1 * x1 + y1 * y1) * (ym - y2) + (xm * xm + ym * ym) * (y2 - y1) + (x2 * x2 + y2 * y2) * (y1 - ym)) / d
    uy = ((x1 * x1 + y1 * y1) * (x2 - xm) + (xm * xm + ym * ym) * (x1 - x2) + (x2 * x2 + y2 * y2) * (xm - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, am, a2 = (math.atan2(p[1] - uy, p[0] - ux) for p in (p1, pm, p2))

    def norm(a):
        return a % (2 * math.pi)
    # направление: через среднюю точку
    s1 = norm(am - a1)
    s2 = norm(a2 - a1)
    sweep = s2 if s1 <= s2 else s2 - 2 * math.pi
    return [(ux + r * math.cos(a1 + sweep * i / n), uy + r * math.sin(a1 + sweep * i / n)) for i in range(n + 1)]


def pad_shape(shape, w, h, rratio=0.0):
    if shape == "circle":
        return Point(0, 0).buffer(w / 2, 16)
    if shape == "oval":
        r = min(w, h) / 2
        L = max(w, h) / 2 - r
        seg = [(-L, 0), (L, 0)] if w >= h else [(0, -L), (0, L)]
        return LineString(seg).buffer(r, 12) if L > 1e-6 else Point(0, 0).buffer(r, 16)
    if shape == "roundrect" and rratio > 0:
        r = min(w, h) * rratio
        return box(-w / 2 + r, -h / 2 + r, w / 2 - r, h / 2 - r).buffer(r, 6)
    return box(-w / 2, -h / 2, w / 2, h / 2)


def net_of(node, netnames):
    n = kid(node, "net")
    if not n or len(n) < 2:
        return ""
    if len(n) >= 3:
        return n[2]
    v = n[1]
    return netnames.get(v, v) if not re.fullmatch(r"\d+", str(v)) else netnames.get(v, "")


def layers_of(node):
    ls = kid(node, "layers")
    if ls:
        return list(ls[1:])
    l = kid(node, "layer")
    return [l[1]] if l else []


def expand_layers(ls, copper):
    out = []
    for l in ls:
        if l in ("*.Cu", "F&B.Cu"):
            out += copper
        elif l.endswith(".Cu"):
            out.append(l)
    return out


def stroke_width(node):
    st = kid(node, "stroke")
    if st and kid(st, "width"):
        return num(kid(st, "width"))
    w = kid(node, "width")
    return num(w) if w else None


def load_kicad_pcb(path):
    root = parse(open(path, encoding="utf-8").read())
    netnames = {}
    for n in kids(root, "net"):
        if len(n) >= 3:
            netnames[n[1]] = n[2]
    copper = []
    lay = kid(root, "layers")
    for l in lay[1:] if lay else []:
        if isinstance(l, list) and len(l) >= 2 and str(l[1]).endswith(".Cu"):
            copper.append(l[1])
    order_cu = ["F.Cu"] + sorted([c for c in copper if c.startswith("In")], key=lambda s: int(re.sub(r"\D", "", s) or 0)) + ["B.Cu"]
    short = {c: ("F" if c == "F.Cu" else "B" if c == "B.Cu" else c.replace(".Cu", "")) for c in order_cu}
    L = {short[c]: [] for c in order_cu}
    holes, edges, silk, mask, rows = [], [], {"Top": [], "Bot": []}, {"Top": [], "Bot": []}, []
    setup = kid(root, "setup")
    mask_margin = num(kid(setup, "pad_to_mask_clearance")) if setup is not None and kid(setup, "pad_to_mask_clearance") else 0.0
    # сборка
    info = {"thickness": None, "copper_um": [], "finish": None}
    gen = kid(root, "general")
    if gen is not None and kid(gen, "thickness"):
        info["thickness"] = num(kid(gen, "thickness"))
    st = kid(setup, "stackup") if setup is not None else None
    if st is not None:
        th = 0.0
        for l in kids(st, "layer"):
            t = kid(l, "type")
            thk = kid(l, "thickness")
            if t and t[1] == "copper":
                info["copper_um"].append(round(num(thk) * 1000) if thk else 0)
            if thk and t and t[1] in ("copper", "core", "prepreg"):
                th += num(thk)
        info["stack_thickness"] = round(th, 3)
        if kid(st, "copper_finish"):
            info["finish"] = kid(st, "copper_finish")[1]

    def add(layer, item):
        if layer in short:
            L[short[layer]].append(item)

    # дорожки и переходные
    for seg in kids(root, "segment"):
        a, b = xy(kid(seg, "start")), xy(kid(seg, "end"))
        w = num(kid(seg, "width"))
        add(kid(seg, "layer")[1], {"net": net_of(seg, netnames), "pad": None, "fn": "Conductor", "kind": "Line",
                                   "geom": LineString([a, b]).buffer(w / 2, 8) if a != b else Point(a).buffer(w / 2, 8),
                                   "w": w, "line": (a, b)})
    for arc in kids(root, "arc"):
        pts = arc3(xy(kid(arc, "start")), xy(kid(arc, "mid")), xy(kid(arc, "end")))
        w = num(kid(arc, "width"))
        add(kid(arc, "layer")[1], {"net": net_of(arc, netnames), "pad": None, "fn": "Conductor", "kind": "Arc",
                                   "geom": LineString(pts).buffer(w / 2, 8), "w": w, "line": (pts[0], pts[-1])})
    for v in kids(root, "via"):
        at = xy(kid(v, "at"))
        size = num(kid(v, "size"))
        drill = num(kid(v, "drill"))
        ls = layers_of(v)
        i0, i1 = order_cu.index(ls[0]) if ls and ls[0] in order_cu else 0, order_cu.index(ls[-1]) if ls and ls[-1] in order_cu else len(order_cu) - 1
        for c in order_cu[min(i0, i1):max(i0, i1) + 1]:
            add(c, {"net": net_of(v, netnames), "pad": None, "fn": "ViaPad", "kind": "Flash",
                    "geom": Point(at).buffer(size / 2, 16), "w": None, "line": None})
        holes.append({"x": at[0], "y": at[1], "d": drill, "plated": True, "slot": None})
    # полигоны
    for z in kids(root, "zone"):
        zn = net_of(z, netnames)
        if kid(z, "keepout") or kid(z, "rule_area"):
            continue
        for fp in kids(z, "filled_polygon"):
            layer = kid(fp, "layer")[1]
            pts = []
            for p in kid(fp, "pts")[1:]:
                if p[0] == "xy":
                    pts.append(xy(p))
                elif p[0] == "arc":
                    pts += arc3(xy(kid(p, "start")), xy(kid(p, "mid")), xy(kid(p, "end")))
            if len(pts) >= 3:
                g = Polygon(pts)
                add(layer, {"net": zn, "pad": None, "fn": "Region", "kind": "Region",
                            "geom": g if g.is_valid else g.buffer(0), "w": None, "line": None})
    # графика платы
    def collect_graphics(node, at=None):
        for g in node:
            if not isinstance(g, list) or not g or not str(g[0]).startswith(("gr_", "fp_")):
                continue
            kind = g[0][3:]
            layer = kid(g, "layer")[1] if kid(g, "layer") else ""
            w = stroke_width(g)
            T = (lambda p: tf_point(p, at)) if at else (lambda p: p)
            pts = None
            if kind == "line":
                pts = [T(xy(kid(g, "start"))), T(xy(kid(g, "end")))]
            elif kind == "arc" and kid(g, "mid"):
                pts = [T(p) for p in arc3(xy(kid(g, "start")), xy(kid(g, "mid")), xy(kid(g, "end")))]
            elif kind == "rect":
                (x1, y1), (x2, y2) = xy(kid(g, "start")), xy(kid(g, "end"))
                pts = [T(p) for p in ((x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1))]
            elif kind == "circle":
                c, e = xy(kid(g, "center")), xy(kid(g, "end"))
                r = math.dist(c, e)
                pts = [T((c[0] + r * math.cos(2 * math.pi * i / 48), c[1] + r * math.sin(2 * math.pi * i / 48))) for i in range(49)]
            elif kind == "poly":
                pp = kid(g, "pts")
                pts = [T(xy(p)) for p in pp[1:] if p[0] == "xy"] if pp else None
                if pts:
                    pts = pts + [pts[0]]
            elif kind == "text":
                eff = kid(g, "effects")
                font = kid(eff, "font") if eff else None
                tw = num(kid(font, "thickness")) if font and kid(font, "thickness") else None
                hidden = kid(eff, "hide") if eff else None
                if layer in ("F.SilkS", "B.SilkS") and tw and not hidden:
                    silk["Top" if layer.startswith("F") else "Bot"].append({"w": tw, "geom": None, "text": True})
                continue
            if not pts or len(pts) < 2:
                continue
            if layer == "Edge.Cuts":
                edges.append(LineString(pts))
            elif layer in ("F.SilkS", "B.SilkS") and w:
                silk["Top" if layer.startswith("F") else "Bot"].append({"w": w, "geom": LineString(pts).buffer(w / 2, 4)})
    collect_graphics(root)
    # посадочные места
    for fp in kids(root, "footprint"):
        a = kid(fp, "at")
        at = (num(a, 1), num(a, 2), num(a, 3) if len(a) > 3 else 0.0)
        side = "bottom" if kid(fp, "layer")[1] == "B.Cu" else "top"
        ref = val = ""
        for p in kids(fp, "property"):
            if p[1] == "Reference":
                ref = p[2]
            elif p[1] == "Value":
                val = p[2]
        for t in kids(fp, "fp_text"):
            if t[1] == "reference" and not ref:
                ref = t[2]
            elif t[1] == "value" and not val:
                val = t[2]
        attr = kid(fp, "attr")
        attrs = set(attr[1:]) if attr else set()
        rows.append({"ref": ref, "val": val, "fp": fp[1], "x": at[0], "y": at[1], "side": side,
                     "dnp": "dnp" in attrs, "board_only": "board_only" in attrs})
        collect_graphics(fp, at)
        # текст ссылки и значения через property (KiCad 8+)
        for p in kids(fp, "property"):
            lay_ = kid(p, "layer")
            eff = kid(p, "effects")
            font = kid(eff, "font") if eff else None
            if lay_ and lay_[1] in ("F.SilkS", "B.SilkS") and font and kid(font, "thickness") and not kid(p, "hide") and not (eff and kid(eff, "hide")):
                silk["Top" if lay_[1].startswith("F") else "Bot"].append({"w": num(kid(font, "thickness")), "geom": None, "text": True})
        for pad in kids(fp, "pad"):
            pnum, ptype, pshape = pad[1], pad[2], pad[3]
            pa = kid(pad, "at")
            px, py = num(pa, 1), num(pa, 2)
            prot = num(pa, 3) if len(pa) > 3 else at[2]
            sz = kid(pad, "size")
            w, h = num(sz, 1), num(sz, 2, num(sz, 1))
            rr = num(kid(pad, "roundrect_rratio")) if kid(pad, "roundrect_rratio") else 0.0
            g0 = pad_shape(pshape, w, h, rr)
            cx, cy = tf_point((px, py), at)
            geom = affinity.translate(affinity.rotate(g0, -prot, origin=(0, 0)), cx, cy)
            pls = layers_of(pad)
            net = net_of(pad, netnames)
            dr = kid(pad, "drill")
            if dr is not None and ptype in ("thru_hole", "np_thru_hole"):
                if len(dr) > 1 and dr[1] == "oval":
                    dw, dh = num(dr, 2), num(dr, 3, num(dr, 2))
                    off = kid(dr, "offset")
                    ox, oy = (num(off, 1), num(off, 2)) if off else (0, 0)
                    ln = max(dw, dh) / 2 - min(dw, dh) / 2
                    seg = [(-ln, 0), (ln, 0)] if dw >= dh else [(0, -ln), (0, ln)]
                    p1 = affinity.rotate(Point(seg[0][0] + ox, seg[0][1] + oy), -prot, origin=(0, 0))
                    p2 = affinity.rotate(Point(seg[1][0] + ox, seg[1][1] + oy), -prot, origin=(0, 0))
                    s1, s2 = (cx + p1.x, cy + p1.y), (cx + p2.x, cy + p2.y)
                    holes.append({"x": cx, "y": cy, "d": min(dw, dh), "plated": ptype == "thru_hole",
                                  "slot": (s1, s2) if ln > 1e-6 else None, "ref": ref, "fp": fp[1]})
                else:
                    holes.append({"x": cx, "y": cy, "d": num(dr, 1), "plated": ptype == "thru_hole", "slot": None,
                                  "ref": ref, "fp": fp[1]})
            fn = "SMDPad" if ptype == "smd" else ("ComponentPad" if ptype == "thru_hole" else "NPTH")
            if ptype in ("smd", "thru_hole", "connect"):
                for c in expand_layers(pls, order_cu):
                    if ptype == "smd" and c not in pls:
                        continue
                    add(c, {"net": net, "pad": (ref, str(pnum)), "fn": fn if c in ("F.Cu", "B.Cu") or ptype != "smd" else fn,
                            "kind": "Flash", "geom": geom, "w": None, "line": None})
            margin = num(kid(pad, "solder_mask_margin")) if kid(pad, "solder_mask_margin") else mask_margin
            for ml, key in (("F.Mask", "Top"), ("B.Mask", "Bot")):
                if ml in pls or "*.Mask" in pls:
                    mask[key].append({"w": None, "geom": geom.buffer(margin, 8) if margin else geom})
    # контур
    board = None
    if edges:
        polys = list(polygonize(unary_union(edges)))
        if polys:
            board = max(polys, key=lambda p: p.area)
        else:
            board = box(*unary_union(edges).bounds)
    return {"L": L, "order": [short[c] for c in order_cu], "holes": holes, "board": board,
            "silk": silk, "mask": mask, "rows": rows, "info": info}


if __name__ == "__main__":
    import sys
    d = load_kicad_pcb(sys.argv[1])
    print({k: len(v) for k, v in d["L"].items()}, len(d["holes"]), d["board"].bounds if d["board"] else None, d["info"])
