#!/usr/bin/env python3
"""Сводка по плате для планирования расстановки и разводки.

Печатает: размер платы и число слоёв, компоненты (позиция, поворот, сторона, блокировка),
полигоны, цепи с числом площадок и длиной воздушных связей (минимальное остовное дерево),
суммарную длину воздушных связей как метрику качества расстановки.
С --pads REF,REF печатает площадки выбранных компонентов с координатами и цепями.

Пример:
  python3 inspect_board.py --board board.kicad_pcb --pads U1,J1
  python3 inspect_board.py --board board.kicad_pcb --json > board.json
"""
import argparse
import json
import math

import pcbnew

MM = pcbnew.ToMM


def mst(points):
    if len(points) < 2:
        return 0.0
    n = len(points)
    used = [False] * n
    dist = [math.inf] * n
    dist[0] = 0
    tot = 0.0
    for _ in range(n):
        u = min((d, i) for i, d in enumerate(dist) if not used[i])[1]
        used[u] = True
        tot += dist[u]
        for v in range(n):
            if not used[v]:
                d = math.hypot(points[v][0] - points[u][0], points[v][1] - points[u][1])
                dist[v] = min(dist[v], d)
    return tot


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True)
    ap.add_argument("--pads", default="", help="компоненты, для которых вывести площадки")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skip-nets", default="GND", help="цепи, исключаемые из суммарной длины связей")
    a = ap.parse_args()
    b = pcbnew.LoadBoard(a.board)
    bb = b.GetBoardEdgesBoundingBox()
    info = {"size_mm": [round(MM(bb.GetWidth()), 2), round(MM(bb.GetHeight()), 2)],
            "origin_mm": [round(MM(bb.GetX()), 2), round(MM(bb.GetY()), 2)],
            "copper_layers": b.GetCopperLayerCount(), "footprints": [], "zones": [], "nets": []}
    want = {r for r in a.pads.split(",") if r}
    for fp in sorted(b.GetFootprints(), key=lambda f: f.GetReference()):
        p = fp.GetPosition()
        e = {"ref": fp.GetReference(), "value": fp.GetValue(), "fpid": fp.GetFPIDAsString(),
             "at": [round(MM(p.x), 3), round(MM(p.y), 3)], "rot": round(fp.GetOrientationDegrees(), 1),
             "side": "bottom" if fp.GetLayer() == pcbnew.B_Cu else "top", "locked": fp.IsLocked()}
        if fp.GetReference() in want:
            e["pads"] = []
            for pd in fp.Pads():
                q = pd.GetPosition()
                try:
                    fn = pd.GetPinFunction()
                except Exception:
                    fn = ""
                e["pads"].append({"num": pd.GetNumber(), "net": pd.GetNetname(), "pin": fn,
                                  "at": [round(MM(q.x), 3), round(MM(q.y), 3)],
                                  "size": [round(MM(pd.GetSize().x), 3), round(MM(pd.GetSize().y), 3)]})
        info["footprints"].append(e)
    for z in b.Zones():
        layers = [b.GetLayerName(l) for l in range(pcbnew.PCB_LAYER_ID_COUNT) if z.IsOnLayer(l) and pcbnew.IsCopperLayer(l)]
        info["zones"].append({"net": z.GetNetname(), "layers": layers, "priority": z.GetAssignedPriority() if hasattr(z, "GetAssignedPriority") else None})
    nets = {}
    for pd in b.GetPads():
        if pd.GetNetname():
            q = pd.GetPosition()
            nets.setdefault(pd.GetNetname(), []).append((MM(q.x), MM(q.y)))
    skip = {s for s in a.skip_nets.split(",") if s}
    total = 0.0
    for n, pts in sorted(nets.items()):
        L = mst(pts)
        if n not in skip:
            total += L
        info["nets"].append({"net": n, "pads": len(pts), "ratsnest_mm": round(L, 2)})
    info["ratsnest_total_mm"] = round(total, 1)
    if a.json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return
    print(f"Плата {info['size_mm'][0]} × {info['size_mm'][1]} мм, начало ({info['origin_mm'][0]}; {info['origin_mm'][1]}), слоёв меди: {info['copper_layers']}")
    print(f"Суммарная длина воздушных связей (без {', '.join(sorted(skip))}): {info['ratsnest_total_mm']} мм")
    print("\nКомпоненты:")
    for e in info["footprints"]:
        lock = ", закреплён" if e["locked"] else ""
        print(f"  {e['ref']:6s} {e['value'][:16]:16s} ({e['at'][0]}; {e['at'][1]}) {e['rot']}° {e['side']}{lock}")
        for pd in e.get("pads", []):
            print(f"      {pd['num']:>4s} {pd['net'][:20]:20s} {pd['pin'][:12]:12s} ({pd['at'][0]}; {pd['at'][1]})")
    print("\nПолигоны:")
    for z in info["zones"]:
        print(f"  {z['net']} на {', '.join(z['layers'])}")
    print("\nЦепи (площадок, воздушная связь, мм):")
    for n in sorted(info["nets"], key=lambda x: -x["ratsnest_mm"]):
        print(f"  {n['net'][:28]:28s} {n['pads']:4d} {n['ratsnest_mm']:8.1f}")


if __name__ == "__main__":
    main()
