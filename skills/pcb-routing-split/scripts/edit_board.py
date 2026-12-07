#!/usr/bin/env python3
"""Применить к плате правки из JSON: расстановка, дорожки, дифпары, переходные, сшивка.

Нужен для ручной работы Claude: геометрия задаётся в файле спецификации, правки
воспроизводимы, исходная плата не изменяется (результат пишется в --out).
Все созданные дорожки и переходные блокируются (lock), если в спецификации не указано "lock": false.
KiCad экспортирует заблокированные дорожки в DSN как (type fix), и Freerouting их не трогает.

Координаты в мм, система KiCad (ось Y вниз). Слои: "F.Cu", "In1.Cu", "B.Cu" и т. д.

Операции ("ops"):
  {"op": "move", "ref": "U1", "at": [x, y], "rot": 90, "side": "top", "lock": true}
  {"op": "track", "net": "XTAL_IN", "layer": "F.Cu", "width": 0.2, "points": [[x, y], ...]}
  {"op": "pad_track", "from": ["U1", "5"], "to": ["Y1", "1"], "via_points": [[x, y]], "layer": "F.Cu", "width": 0.2}
  {"op": "diffpair", "p": "USB_DP", "n": "USB_DN", "layer": "F.Cu", "width": 0.15, "gap": 0.15,
       "centerline": [[x, y], ...], "p_side": "left",
       "p_pads": [["J1", "3"], ["U1", "3"]], "n_pads": [["J1", "2"], ["U1", "4"]]}
       (p_side: с какой стороны от направления центральной линии идёт P; *_pads — к каким
        площадкам дотянуть короткие отводы от концов пары)
  {"op": "via", "net": "GND", "at": [x, y], "drill": 0.3, "diameter": 0.6}
  {"op": "fanout", "ref": "C1", "pad": "2", "dir": [0, 1], "length": 0.5, "width": 0.3}
       (отвод от площадки и переходное на конце, цепь берётся из площадки)
  {"op": "stitch", "net": "GND", "points": [[x, y], ...], "pitch": 1.5}
       (сшивающие переходные вдоль ломаной с заданным шагом)

Полигоны и запретные зоны (форма: "polygon": [[x, y], ...], "rect": [x1, y1, x2, y2],
"circle": [x, y, r] или "board": true — по габариту контура платы):
  {"op": "zone", "net": "SYS_RAW", "layers": ["F.Cu"], "polygon": [...], "priority": 4,
       "clearance": 0.25, "min_width": 0.25, "connect": "solid", "protect": true}
       Силовой остров: простой многоугольник на 4–10 вершин по всему пути тока (от выводов
       разъёма до выводов нагрузки), приоритет выше фона земли, выводы подключены сплошь.
       Тот же остров на втором слое под выводами разъёма — второй zone с "layers": ["B.Cu"],
       затем stitch_grid с "area" острова, чтобы слои были сшиты. Для выводов, которые
       паяют паяльником, "connect": "thermal" и "current": ток, А — ширина спиц по току.
       Силовой остров или опорный слой. Виден Freerouting как (plane). При "protect": true
       (по умолчанию для полигона не на весь слой) поверх кладётся запретная зона для дорожек
       и переходных с отступом 0,3 мм внутрь, чтобы Freerouting не провёл сквозь остров чужие цепи.
  {"op": "pour", "net": "GND", "layers": ["F.Cu", "B.Cu"], "board": true, "priority": 0}
       Фон земли на весь слой: термобарьеры 0,5/0,5 мм, островки меньше 10 мм² удаляются.
       После заливки обязательна сшивка stitch_grid: заливка без переходных хуже, чем без заливки.
       Заливка после трассировки. Имя полигона начинается с POUR, route_freerouting.py
       прячет такие полигоны на время трассировки и возвращает после неё.
  {"op": "keepout", "circle": [x, y, r], "layers": ["F.Cu", "B.Cu"],
       "tracks": true, "vias": true, "pour": true, "footprints": false, "name": "H1"}
       Запретная зона: под крепёж, антенну, вскрытие репера.
  {"op": "fiducial", "ref": "FID1", "at": [x, y], "side": "top"}
       Репер Резонита: площадка 1 мм, вскрытие маски 3 мм, запрет меди в радиусе 1,5 мм.
  {"op": "fill"}
       Залить все полигоны (после zone и pour выполняется автоматически в конце).
  {"op": "stitch_grid", "net": "GND", "pitch": 2.5, "layers": ["F.Cu", "B.Cu"], "margin": 0.15,
       "area": [x1, y1, x2, y2]}
       Сетка сшивающих переходных: переходное ставится только там, где его площадка
       с отступом margin целиком лежит в залитой меди цепи на всех указанных слоях.

Пример:
  python3 edit_board.py --board board.kicad_pcb --out board_step1.kicad_pcb --spec step1.json
"""
import argparse
import json
import math

import pcbnew

FMM = pcbnew.FromMM
TMM = pcbnew.ToMM
VIA_DRILL, VIA_DIAM = 0.3, 0.6  # базовый вариант Резонита


def V(x, y):
    return pcbnew.VECTOR2I(FMM(x), FMM(y))


def find_pad(board, ref, num):
    fp = board.FindFootprintByReference(ref)
    if fp is None:
        raise SystemExit(f"нет компонента {ref}")
    for p in fp.Pads():
        if p.GetNumber() == str(num):
            return p
    raise SystemExit(f"нет площадки {ref}-{num}")


def pad_xy(board, ref, num):
    p = find_pad(board, ref, num).GetPosition()
    return (TMM(p.x), TMM(p.y))


def add_track(board, net, layer, width, p1, p2, lock):
    if math.hypot(p1[0] - p2[0], p1[1] - p2[1]) < 1e-6:
        return None
    t = pcbnew.PCB_TRACK(board)
    t.SetStart(V(*p1))
    t.SetEnd(V(*p2))
    t.SetWidth(FMM(width))
    t.SetLayer(board.GetLayerID(layer))
    n = board.FindNet(net)
    if n is None:
        raise SystemExit(f"нет цепи {net}")
    t.SetNet(n)
    t.SetLocked(lock)
    board.Add(t)
    return t


def add_polyline(board, net, layer, width, pts, lock):
    L = 0.0
    for a, b in zip(pts, pts[1:]):
        if add_track(board, net, layer, width, a, b, lock):
            L += math.hypot(b[0] - a[0], b[1] - a[1])
    return L


def add_via(board, net, at, drill, diam, lock):
    v = pcbnew.PCB_VIA(board)
    v.SetPosition(V(*at))
    try:
        v.SetWidth(FMM(diam))
    except TypeError:
        v.SetWidth(pcbnew.F_Cu, FMM(diam))
    v.SetDrill(FMM(drill))
    v.SetViaType(pcbnew.VIATYPE_THROUGH)
    try:
        v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
    except Exception:
        pass
    v.SetNet(board.FindNet(net))
    v.SetLocked(lock)
    board.Add(v)
    return v


def offset_polyline(pts, d):
    """Смещение ломаной на d (мм) влево по ходу движения (в системе с осью Y вниз «влево» — это −нормаль)."""
    n = len(pts)
    normals = []
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        normals.append((dy / L, -dx / L))  # левая нормаль на экране (Y вниз)
    out = []
    for i in range(n):
        if i == 0:
            nx, ny = normals[0]
            out.append((pts[0][0] + nx * d, pts[0][1] + ny * d))
        elif i == n - 1:
            nx, ny = normals[-1]
            out.append((pts[-1][0] + nx * d, pts[-1][1] + ny * d))
        else:
            n1, n2 = normals[i - 1], normals[i]
            bx, by = n1[0] + n2[0], n1[1] + n2[1]
            bl = math.hypot(bx, by)
            bx, by = bx / bl, by / bl
            cos_half = bx * n1[0] + by * n1[1]
            k = d / max(cos_half, 0.2)
            out.append((pts[i][0] + bx * k, pts[i][1] + by * k))
    return out


def op_diffpair(board, o, lock):
    w, g = o["width"], o["gap"]
    half = (w + g) / 2.0
    c = [tuple(p) for p in o["centerline"]]
    left = offset_polyline(c, half)
    right = offset_polyline(c, -half)
    p_pts, n_pts = (left, right) if o.get("p_side", "left") == "left" else (right, left)
    res = {}
    for net, pts, pads in ((o["p"], p_pts, o.get("p_pads")), (o["n"], n_pts, o.get("n_pads"))):
        pts = list(pts)
        if pads:
            if pads[0]:
                pts = [pad_xy(board, *pads[0])] + pts
            if len(pads) > 1 and pads[1]:
                pts = pts + [pad_xy(board, *pads[1])]
        res[net] = add_polyline(board, net, o["layer"], w, pts, lock)
    return res


# ---------- полигоны ----------

ZONE_CONNECT = {"solid": "ZONE_CONNECTION_FULL", "thermal": "ZONE_CONNECTION_THERMAL",
                "none": "ZONE_CONNECTION_NONE"}


def shape_points(board, o):
    if "polygon" in o:
        return [tuple(p) for p in o["polygon"]]
    if "rect" in o:
        x1, y1, x2, y2 = o["rect"]
        return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    if "circle" in o:
        x, y, r = o["circle"]
        return [(x + r * math.cos(2 * math.pi * i / 32), y + r * math.sin(2 * math.pi * i / 32)) for i in range(32)]
    if o.get("board"):
        bb = board.GetBoardEdgesBoundingBox()
        x1, y1, x2, y2 = TMM(bb.GetLeft()), TMM(bb.GetTop()), TMM(bb.GetRight()), TMM(bb.GetBottom())
        return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    raise SystemExit("у полигона нет формы: polygon, rect, circle или board")


def inset(pts, d):
    """Смещение простого многоугольника внутрь на d: каждое ребро сдвигается по внутренней
    нормали, вершины — пересечения соседних сдвинутых рёбер. Годится для островов без
    очень коротких рёбер; для круга и прямоугольника точно."""
    pts = [p for i, p in enumerate(pts) if i == 0 or p != pts[i - 1]]
    if pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    area = sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n)) / 2
    sgn = 1 if area > 0 else -1  # обход против часовой (в осях x вправо, y вниз — по часовой на экране)
    lines = []
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        L = math.hypot(x2 - x1, y2 - y1) or 1.0
        nx, ny = -(y2 - y1) / L * sgn, (x2 - x1) / L * sgn  # внутренняя нормаль
        lines.append(((x1 + nx * d, y1 + ny * d), (x2 - x1, y2 - y1)))
    out = []
    for i in range(n):
        (p1, d1), (p2, d2) = lines[i - 1], lines[i]
        den = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(den) < 1e-12:
            out.append(p2)
            continue
        t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / den
        out.append((p1[0] + d1[0] * t, p1[1] + d1[1] * t))
    return out


def point_in_poly(x, y, pts):
    inside = False
    n = len(pts)
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def foreign_pads_under(board, pts, layers, net, margin=0.25):
    """Площадки чужих цепей, которые задевает многоугольник (с запасом margin)."""
    lids = [board.GetLayerID(L) for L in layers]
    hits = []
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetNetname() == net or not any(p.IsOnLayer(l) for l in lids):
                continue
            bb = p.GetBoundingBox()
            x1, y1 = TMM(bb.GetLeft()) - margin, TMM(bb.GetTop()) - margin
            x2, y2 = TMM(bb.GetRight()) + margin, TMM(bb.GetBottom()) + margin
            probe = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), ((x1 + x2) / 2, y1), ((x1 + x2) / 2, y2),
                     (x1, (y1 + y2) / 2), (x2, (y1 + y2) / 2), ((x1 + x2) / 2, (y1 + y2) / 2)]
            if any(point_in_poly(x, y, pts) for x, y in probe) or any(x1 <= x <= x2 and y1 <= y <= y2 for x, y in pts):
                hits.append(f"{fp.GetReference()}.{p.GetNumber()} ({p.GetNetname() or 'без цепи'})")
    return hits


def layer_set(board, layers):
    ls = pcbnew.LSET()
    for name in layers:
        ls.AddLayer(board.GetLayerID(name))
    return ls


def new_zone(board, pts, layers, name):
    z = pcbnew.ZONE(board)
    if len(layers) == 1:
        z.SetLayer(board.GetLayerID(layers[0]))
    else:
        z.SetLayerSet(layer_set(board, layers))
    ol = z.Outline()
    ol.NewOutline()
    for x, y in pts:
        ol.Append(FMM(x), FMM(y))
    if name:
        z.SetZoneName(name)
    return z


def set_priority(z, p):
    for fn in ("SetAssignedPriority", "SetPriority"):
        if hasattr(z, fn):
            getattr(z, fn)(int(p))
            return


def spoke_for_current(amps, foil_um=35):
    """Ширина спицы термобарьера, чтобы две спицы из четырёх несли ток (IPC-2221, нагрев 20 °C)."""
    import os
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import zcalc
        w = zcalc.width_for_current(amps / 2, foil_um, 20, False)
        return max(0.5, round(w + 0.05, 2))
    except Exception:
        return 0.5


def add_copper_zone(board, o, name, kind="zone"):
    """kind = zone: силовой остров — сплошное подключение выводов, островки не удаляются.
    kind = pour: фон земли — термобарьеры 0,5/0,5 мм, островки меньше 10 мм² удаляются.
    Стиль взят с хорошей ручной разводки (модуль ключа питания); всё переопределяется в спецификации."""
    layers = o.get("layers") or [o.get("layer", "F.Cu")]
    pts = shape_points(board, o)
    z = new_zone(board, pts, layers, name)
    n = board.FindNet(o["net"])
    if n is None:
        raise SystemExit(f"нет цепи {o['net']}")
    z.SetNet(n)
    set_priority(z, o.get("priority", 0))
    z.SetLocalClearance(FMM(o.get("clearance", 0.25)))
    z.SetMinThickness(FMM(o.get("min_width", 0.25)))
    connect = o.get("connect", "solid" if kind == "zone" else "thermal")
    z.SetPadConnection(getattr(pcbnew, ZONE_CONNECT[connect]))
    z.SetThermalReliefGap(FMM(o.get("thermal_gap", 0.5)))
    spoke = o.get("spoke") or (spoke_for_current(o["current"], o.get("foil", 35)) if o.get("current") else 0.5)
    z.SetThermalReliefSpokeWidth(FMM(spoke))
    try:
        if kind == "zone":
            z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_NEVER)
        else:
            z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_AREA)
            z.SetMinIslandArea(int(o.get("min_island_mm2", 10) * 1e12))
    except Exception:
        pass
    board.Add(z)
    return z, pts, layers


def add_keepout(board, pts, layers, name, tracks=True, vias=True, pour=True, pads=False, footprints=False):
    z = new_zone(board, pts, layers, name)
    z.SetIsRuleArea(True)
    z.SetDoNotAllowTracks(tracks)
    z.SetDoNotAllowVias(vias)
    z.SetDoNotAllowCopperPour(pour)
    z.SetDoNotAllowPads(pads)
    z.SetDoNotAllowFootprints(footprints)
    board.Add(z)
    return z


def fill_all(board):
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())


def add_fiducial(board, o):
    ref = o.get("ref", "FID1")
    side_b = o.get("side", "top") == "bottom"
    x, y = o["at"]
    fp = pcbnew.FOOTPRINT(board)
    fp.SetReference(ref)
    fp.SetValue("Fiducial")
    fp.SetFPID(pcbnew.LIB_ID("Fiducial", "Fiducial_1mm_Mask3mm"))
    try:
        fp.SetAttributes(pcbnew.FP_SMD | pcbnew.FP_EXCLUDE_FROM_BOM | pcbnew.FP_BOARD_ONLY)
    except Exception:
        pass
    board.Add(fp)
    pad = pcbnew.PAD(fp)
    pad.SetNumber("")
    pad.SetShape(pcbnew.PAD_SHAPE_CIRCLE)
    pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
    pad.SetSize(pcbnew.VECTOR2I(FMM(1.0), FMM(1.0)))
    ls = pcbnew.LSET()
    ls.AddLayer(pcbnew.F_Cu)
    ls.AddLayer(pcbnew.F_Mask)
    pad.SetLayerSet(ls)
    pad.SetLocalSolderMaskMargin(FMM(1.0))
    fp.Add(pad)
    fp.SetPosition(V(x, y))
    pad.SetPosition(V(x, y))
    if side_b:
        try:
            fp.Flip(fp.GetPosition(), False)
        except TypeError:
            fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    layer = "B.Cu" if side_b else "F.Cu"
    add_keepout(board, shape_points(board, {"circle": [x, y, 1.5]}), [layer], f"{ref}_KEEPOUT",
                tracks=True, vias=True, pour=True)
    return fp


def stitch_grid(board, o):
    net = o["net"]
    layers = o.get("layers", ["F.Cu", "B.Cu"])
    pitch = o.get("pitch", 2.5)
    margin = o.get("margin", 0.15)
    diam = o.get("diameter", VIA_DIAM)
    drill = o.get("drill", VIA_DRILL)
    fill_all(board)
    fills = {L: [] for L in layers}
    for z in board.Zones():
        if z.GetIsRuleArea() or z.GetNetname() != net:
            continue
        for L in layers:
            lid = board.GetLayerID(L)
            if z.IsOnLayer(lid):
                fills[L].append(z.GetFilledPolysList(lid))
    if any(not v for v in fills.values()):
        raise SystemExit(f"stitch_grid: нет залитых полигонов {net} на одном из слоёв {layers}")
    obstacles = []  # (x, y, r): переходные и отверстия
    for t in board.GetTracks():
        if t.GetClass() == "PCB_VIA":
            p = t.GetPosition()
            obstacles.append((TMM(p.x), TMM(p.y), diam))
    pad_boxes = []
    for pad in board.GetPads():
        bb = pad.GetBoundingBox()
        pad_boxes.append((TMM(bb.GetLeft()), TMM(bb.GetTop()), TMM(bb.GetRight()), TMM(bb.GetBottom())))
    bb = board.GetBoardEdgesBoundingBox()
    x1, y1, x2, y2 = o.get("area") or (TMM(bb.GetLeft()), TMM(bb.GetTop()), TMM(bb.GetRight()), TMM(bb.GetBottom()))
    r = diam / 2 + margin
    ring = [(r * math.cos(2 * math.pi * i / 12), r * math.sin(2 * math.pi * i / 12)) for i in range(12)] + [(0, 0)]
    count = 0
    y = y1 + pitch / 2
    while y < y2:
        x = x1 + pitch / 2
        while x < x2:
            ok = all(any(poly.Contains(V(x + dx, y + dy)) for poly in fills[L]) for L in layers for dx, dy in ring)
            if ok:
                ok = all(math.hypot(x - ox, y - oy) >= (od / 2 + diam / 2 + 0.2) for ox, oy, od in obstacles)
            if ok:
                ok = all(not (bx1 - r <= x <= bx2 + r and by1 - r <= y <= by2 + r) for bx1, by1, bx2, by2 in pad_boxes)
            if ok:
                add_via(board, net, (x, y), drill, diam, o.get("lock", True))
                obstacles.append((x, y, diam))
                count += 1
            x += pitch
        y += pitch
    fill_all(board)
    print(f"stitch_grid {net}: {count} переходных, шаг {pitch} мм")
    return count


def copy_rules(src_board, dst_board):
    """SaveBoard пишет .kicad_pro для нового имени, но не .kicad_dru: копируем правила рядом."""
    import os
    import shutil
    src = os.path.splitext(src_board)[0] + ".kicad_dru"
    dst = os.path.splitext(dst_board)[0] + ".kicad_dru"
    if os.path.exists(src) and os.path.abspath(src) != os.path.abspath(dst):
        shutil.copy2(src, dst)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--spec", required=True)
    a = ap.parse_args()
    if a.board == a.out:
        raise SystemExit("--out должен отличаться от --board")
    spec = json.load(open(a.spec, encoding="utf-8"))
    lock_default = spec.get("lock", True)
    board = pcbnew.LoadBoard(a.board)
    lengths = {}
    need_fill = False
    for o in spec["ops"]:
        lock = o.get("lock", lock_default)
        op = o["op"]
        if op == "move":
            fp = board.FindFootprintByReference(o["ref"])
            if fp is None:
                raise SystemExit(f"нет компонента {o['ref']}")
            want_back = o.get("side", "top") == "bottom"
            if want_back != (fp.GetLayer() == pcbnew.B_Cu):
                try:
                    fp.Flip(fp.GetPosition(), False)
                except TypeError:  # KiCad 9+: Flip(позиция, FLIP_DIRECTION)
                    fp.Flip(fp.GetPosition(), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
            fp.SetPosition(V(*o["at"]))
            if "rot" in o:
                fp.SetOrientationDegrees(float(o["rot"]))
            fp.SetLocked(o.get("lock", False))
        elif op == "track":
            L = add_polyline(board, o["net"], o["layer"], o["width"], [tuple(p) for p in o["points"]], lock)
            lengths[o["net"]] = lengths.get(o["net"], 0) + L
        elif op == "pad_track":
            p1 = find_pad(board, *o["from"])
            net = p1.GetNetname()
            pts = [pad_xy(board, *o["from"])] + [tuple(p) for p in o.get("via_points", [])] + [pad_xy(board, *o["to"])]
            L = add_polyline(board, net, o["layer"], o["width"], pts, lock)
            lengths[net] = lengths.get(net, 0) + L
        elif op == "diffpair":
            for net, L in op_diffpair(board, o, lock).items():
                lengths[net] = lengths.get(net, 0) + L
        elif op == "via":
            add_via(board, o["net"], o["at"], o.get("drill", VIA_DRILL), o.get("diameter", VIA_DIAM), lock)
        elif op == "fanout":
            pad = find_pad(board, o["ref"], o["pad"])
            x, y = pad_xy(board, o["ref"], o["pad"])
            dx, dy = o["dir"]
            dl = math.hypot(dx, dy)
            end = (x + dx / dl * o["length"], y + dy / dl * o["length"])
            add_track(board, pad.GetNetname(), o.get("layer", "F.Cu"), o.get("width", 0.3), (x, y), end, lock)
            add_via(board, pad.GetNetname(), end, o.get("drill", VIA_DRILL), o.get("diameter", VIA_DIAM), lock)
        elif op == "stitch":
            pts = [tuple(p) for p in o["points"]]
            pitch = o.get("pitch", 1.5)
            carry = 0.0
            count = 0
            for a_, b_ in zip(pts, pts[1:]):
                L = math.hypot(b_[0] - a_[0], b_[1] - a_[1])
                s = carry
                while s <= L + 1e-9:
                    t = s / L if L else 0
                    add_via(board, o["net"], (a_[0] + (b_[0] - a_[0]) * t, a_[1] + (b_[1] - a_[1]) * t),
                            o.get("drill", VIA_DRILL), o.get("diameter", VIA_DIAM), lock)
                    count += 1
                    s += pitch
                carry = s - L
            print(f"stitch {o['net']}: {count} переходных")
        elif op in ("zone", "pour"):
            name = o.get("name") or (f"POUR_{o['net']}" if op == "pour" else f"ZONE_{o['net']}")
            if op == "pour" and not name.startswith("POUR"):
                name = "POUR_" + name
            z, pts, layers = add_copper_zone(board, o, name, op)
            need_fill = True
            full = o.get("board", False)
            if op == "zone" and o.get("protect", not full):
                kp = inset(pts, 0.3)
                hits = foreign_pads_under(board, kp, layers, o["net"])
                if hits:
                    print(f"ВНИМАНИЕ: запретная зона острова {name} задевает чужие площадки: {', '.join(hits[:10])}. "
                          "Обрезать полигон, иначе Freerouting не подойдёт к этим выводам")
                add_keepout(board, kp, layers, name + "_PROTECT", tracks=True, vias=True, pour=False)
            print(f"{op} {o['net']} на {', '.join(layers)}: {name}")
        elif op == "keepout":
            layers = o.get("layers", ["F.Cu", "B.Cu"])
            add_keepout(board, shape_points(board, o), layers, o.get("name", "KEEPOUT"),
                        tracks=o.get("tracks", True), vias=o.get("vias", True), pour=o.get("pour", True),
                        pads=o.get("pads", False), footprints=o.get("footprints", False))
            need_fill = True
        elif op == "fiducial":
            add_fiducial(board, o)
            need_fill = True
        elif op == "fill":
            fill_all(board)
            need_fill = False
        elif op == "stitch_grid":
            stitch_grid(board, o)
            need_fill = False
        else:
            raise SystemExit(f"неизвестная операция {op}")
    if need_fill:
        fill_all(board)
    board.BuildConnectivity()
    pcbnew.SaveBoard(a.out, board)
    copy_rules(a.board, a.out)
    for net, L in sorted(lengths.items()):
        print(f"{net}: добавлено {L:.3f} мм")
    print(f"Сохранено: {a.out}")


if __name__ == "__main__":
    main()
