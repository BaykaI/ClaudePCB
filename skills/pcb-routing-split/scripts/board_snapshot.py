"""Снимок меди, площадок и компонентов. Все координаты в мм, Y вниз."""
from collections import defaultdict, Counter
import math
import pcbnew as k
from kicad_compat import via_width

mm = k.ToMM


def xy(point):
    return [mm(point.x), mm(point.y)]


def box(bb):
    return [mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())]


def _layer_call(method, layer):
    try:
        return method(layer)
    except TypeError:
        return method()


def classes(item):
    try:
        return [s.strip() for s in item.GetNetClassName().split(",") if s.strip()]
    except AttributeError:
        return [item.GetEffectiveNetClass().GetName()]


def capture(b):
    layers = list(b.GetEnabledLayers().CuStack())
    names = {l: b.GetLayerName(l) for l in layers}
    data = {"schema": 1, "bounds": box(b.GetBoardEdgesBoundingBox()),
            "layers": list(names.values()), "tracks": [], "vias": [], "pads": [], "parts": []}
    for t in b.GetTracks():
        kind = t.GetClass()
        item = dict(net=t.GetNetname(), locked=t.IsLocked(), classes=classes(t))
        if kind == "PCB_VIA":
            ls = [l for l in layers if t.IsOnLayer(l)]
            widths = {names[l]: mm(via_width(t, l)) for l in ls}
            data["vias"].append(dict(item, at=xy(t.GetPosition()), drill=mm(t.GetDrillValue()),
                                     diameter=max(widths.values()), widths=widths, layers=list(widths)))
        elif kind in ("PCB_TRACK", "PCB_ARC"):
            item.update(layer=names[t.GetLayer()], a=xy(t.GetStart()), b=xy(t.GetEnd()),
                        width=mm(t.GetWidth()), length=round(t.GetLength()/1e6, 8))
            if kind == "PCB_ARC":
                item["mid"] = xy(t.GetMid())
            data["tracks"].append(item)
        else:
            raise ValueError("Неизвестный тип проводника " + kind)
    shapes = {getattr(k, "PAD_SHAPE_"+s.upper()): s for s in ("circle", "oval", "rect", "roundrect")}
    for f in b.GetFootprints():
        ref = f.GetReference()
        data["parts"].append(dict(ref=ref, value=f.GetValue(), side=b.GetLayerName(f.GetLayer()),
                                  footprint=str(f.GetFPID().GetLibItemName()), at=xy(f.GetPosition()),
                                  angle=f.GetOrientationDegrees(), bbox=box(f.GetBoundingBox(False, False))))
        for p in f.Pads():
            ls = [l for l in layers if p.IsOnLayer(l)]
            if not ls:
                continue
            l = ls[0]
            shape = shapes.get(_layer_call(p.GetShape, l), "other")
            pad = dict(net=p.GetNetname(), ref=ref, num=p.GetNumber(), at=xy(p.GetPosition()),
                       size=xy(_layer_call(p.GetSize, l)), shape=shape, layers=[names[a] for a in ls],
                       angle=p.GetOrientationDegrees(), drill=xy(p.GetDrillSize()))
            if shape == "roundrect":
                pad["radius"] = mm(_layer_call(p.GetRoundRectCornerRadius, l))
            data["pads"].append(pad)
    return data


def measure(b, data, grounds=("GND",), pitch=0.25):
    """Длина сегментов и выборка по оси на соседних плоскостях. Пропуски не равны дефектам."""
    layers = list(b.GetEnabledLayers().CuStack())
    refs = {b.GetLayerName(l): [layers[j] for j in (i-1, i+1) if 0 <= j < len(layers)]
            for i, l in enumerate(layers)}
    fills = defaultdict(list)
    for z in b.Zones():
        if z.GetIsRuleArea() or z.GetNetname() not in grounds:
            continue
        for layer in layers:
            if z.IsOnLayer(layer):
                fills[layer].append(z.GetFilledPolysList(layer))
    stats = defaultdict(lambda: dict(mm=0., segments=0, vias=0, layers=Counter(), missing_mm=0.,
                                     unchecked_mm=0., bends=0, pads=0))
    joints = defaultdict(list)
    for p in data["pads"]:
        if p["net"]:
            stats[p["net"]]["pads"] += 1
    for v in data["vias"]:
        stats[v["net"]]["vias"] += 1
    for r in data["tracks"]:
        name, layer = r["net"], r["layer"]
        st = stats[name]
        st["segments"] += 1
        st["layers"][layer] += r["length"]
        st["mm"] += r["length"]
        if "mid" in r:
            st["unchecked_mm"] += r["length"]
            continue
        a, b1 = r["a"], r["b"]
        for p,q in ((a,b1), (b1,a)):
            joints[name, layer, tuple(p)].append((q[0]-p[0], q[1]-p[1]))
        if name in grounds:
            continue
        adjacent = [poly for l in refs[layer] for poly in fills[l]]
        if not adjacent:
            st["unchecked_mm"] += r["length"]
            continue
        n = max(1, math.ceil(r["length"]/pitch))
        for i in range(n):
            t = (i+.5)/n
            pt = k.VECTOR2I(*(round((x+t*(y-x))*1e6) for x,y in zip(a,b1)))
            if not any(poly.Contains(pt) for poly in adjacent):
                st["missing_mm"] += r["length"]/n
    for (name, _, _), vecs in joints.items():
        if len(vecs) == 2:
            (x,y),(u,v) = vecs
            if abs(x*v-y*u) > 1e-10:
                stats[name]["bends"] += 1
    for s in stats.values():
        for key in ("mm", "missing_mm", "unchecked_mm"):
            s[key] = round(s[key], 6)
        s["layers"] = {l: round(a, 6) for l,a in sorted(s["layers"].items())}
    data["nets"] = dict(sorted(stats.items()))
    data["summary"] = dict(parts=len(data["parts"]), nets=len(stats), segments=len(data["tracks"]),
                           vias=len(data["vias"]), bends=sum(s["bends"] for s in stats.values()),
                           length_mm=round(sum(s["mm"] for s in stats.values()), 6),
                           missing_mm=round(sum(s["missing_mm"] for s in stats.values()), 4),
                           unchecked_mm=round(sum(s["unchecked_mm"] for s in stats.values()), 4))
    return data
