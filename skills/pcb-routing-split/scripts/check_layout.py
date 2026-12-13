#!/usr/bin/env python3
"""Проверка разведённой платы по чек-листу навыка. Печатает отчёт в Markdown.

Проверки:
  1. DRC KiCad (с файлом .kicad_dru проекта) после заливки полигонов; неразведённые связи.
  2. Разбег длин в дифпарах (по сумме длин дорожек каждой цепи).
  3. Есть ли земляное переходное рядом (по умолчанию 2 мм) с каждым переходным критичных цепей.
  4. Опорный слой: доля длины критичных дорожек, под которой на соседнем слое нет залитой земли,
     и на сколько частей дорожки разрезали земляные полигоны.
  5. Расстояние критичных дорожек до края платы (по умолчанию не меньше 3 мм).
  6. Острые углы между сегментами одной цепи (кислотные ловушки) и углы 90° на критичных цепях.
  7. Развязывающие конденсаторы: расстояние от площадки до ближайшего вывода питания микросхемы
     и наличие земляного переходного у земляной площадки.
  8. Неизменность защищённой геометрии (если передан .protected.json от route_freerouting.py).
  9. Производство и монтаж по нормам Резонита: переходные в площадках SMD, пазы, толщина
     маркировки, толщина платы, реперы, детали у длинных краёв, SMD на нижней стороне,
     отключённые проверки DRC в проекте. Полная проверка готового комплекта — review_gerbers.py.

Плата не изменяется: заливка выполняется в памяти.

Пример:
  python3 check_layout.py --board board_routed.kicad_pcb --critical HS_DIFF_USB,HS_CLK --gnd GND \\
      --protected board_routed.protected.json > report.md
"""
import argparse
import json
import math
import os
import re
import sys
import tempfile
from collections import defaultdict

import pcbnew
from kicad_compat import matches_class
from kicad_drc import write_report

MM = pcbnew.ToMM
PWR_RE = re.compile(r"^(/)?(\+?\d+V\d*|V(CC|DD|IN|BUS|BAT|SYS|IO|REF)\w*|AVDD\w*|DVDD\w*|IOVDD\w*|\+\w+)$", re.I)


def net_class(item):
    try:
        return item.GetNetClassName()
    except Exception:
        try:
            return item.GetEffectiveNetClass().GetName()
        except Exception:
            return ""


def tracks_of(board):
    return [t for t in board.GetTracks() if t.GetClass() in ("PCB_TRACK", "PCB_ARC")]


def vias_of(board):
    return [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]


def dist_pt_seg(p, a, b):
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def outline_segments(board):
    poly = pcbnew.SHAPE_POLY_SET()
    try:
        board.GetBoardPolygonOutlines(poly)
    except TypeError:
        board.GetBoardPolygonOutlines(poly, False)
    segs = []
    for i in range(poly.OutlineCount()):
        ch = poly.Outline(i)
        n = ch.PointCount()
        pts = [(MM(ch.CPoint(k).x), MM(ch.CPoint(k).y)) for k in range(n)]
        segs += list(zip(pts, pts[1:] + pts[:1]))
    return segs


def copper_order(board):
    """Медные слои сверху вниз. CuStack() учитывает разную нумерацию слоёв в KiCad 7–8 и 9+."""
    try:
        return [l for l in board.GetEnabledLayers().CuStack()]
    except Exception:
        return [pcbnew.F_Cu, pcbnew.B_Cu]


def adjacent_layers(board, layer):
    order = copper_order(board)
    if layer not in order:
        return []
    i = order.index(layer)
    return [order[j] for j in (i - 1, i + 1) if 0 <= j < len(order)]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True)
    ap.add_argument("--critical", default="", help="критичные классы через запятую")
    ap.add_argument("--plan", default=None, help="routing_plan.csv: критичные классы = router manual (или claude)")
    ap.add_argument("--gnd", default="GND", help="имена земляных цепей через запятую")
    ap.add_argument("--via-gnd-mm", type=float, default=2.0)
    ap.add_argument("--edge-mm", type=float, default=3.0)
    ap.add_argument("--decap-mm", type=float, default=3.0)
    ap.add_argument("--skew-mm", type=float, default=None, help="допуск разбега для пар без своего правила")
    ap.add_argument("--protected", default=None)
    a = ap.parse_args()

    critical = {c for c in a.critical.split(",") if c}
    skew_by_net = {}
    if a.plan:
        import csv
        with open(a.plan, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get("router") or "").strip() in ("manual", "claude"):
                    critical.add(r["class"].strip())
                try:
                    skew_by_net[r["net"].strip()] = float((r.get("skew_max") or "").replace(",", "."))
                except ValueError:
                    pass
    gnds = {g for g in a.gnd.split(",") if g}

    board = pcbnew.LoadBoard(a.board)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    board.BuildConnectivity()
    out = [f"# Проверка платы {os.path.basename(a.board)}", ""]
    issues = 0

    # 1. DRC
    with tempfile.TemporaryDirectory() as td:
        rpt = os.path.join(td, "drc.rpt")
        write_report(board, rpt)
        if not os.path.exists(rpt):
            print("DRC не запущен: KiCad не смог разобрать правила (.kicad_dru). "
                  "Сообщение об ошибке с номером строки выведено выше.")
            sys.exit(2)
        text = open(rpt, encoding="utf-8", errors="replace").read()
    kinds = defaultdict(int)
    for line in text.splitlines():
        m = re.match(r"^\[(\w+)\]", line)
        if m:
            kinds[m.group(1)] += 1
    errors = sum(1 for ln in text.splitlines() if re.search(r"(?:Severity:\s*|;\s*)error\s*$", ln, re.I))
    out += ["## 1. DRC", f"Ошибок: {errors}. По видам:"]
    for k, n in sorted(kinds.items(), key=lambda kv: -kv[1]):
        out.append(f"- {k}: {n}")
    try:
        unc = board.GetConnectivity().GetUnconnectedCount(True)
    except TypeError:
        unc = board.GetConnectivity().GetUnconnectedCount()
    out += [f"Неразведённых связей после заливки: {unc}"]
    blocks = text.split("\n[")
    for kind in ("unconnected_items", "starved_thermal"):
        items = []
        for b_ in blocks:
            if b_.startswith(kind + "]"):
                where = [ln.strip() for ln in b_.splitlines() if ln.strip().startswith("@(")]
                items.append(" ↔ ".join(w.split(": ", 1)[-1] for w in where))
        if items:
            title = "не подключены" if kind == "unconnected_items" else "термобарьер с одной спицей"
            out.append(f"- {title}: " + "; ".join(items[:15]) + (" …" if len(items) > 15 else ""))
    out.append("")
    issues += errors + unc

    tracks, vias = tracks_of(board), vias_of(board)
    crit_tracks = [t for t in tracks if matches_class(net_class(t), critical)]
    crit_vias = [v for v in vias if matches_class(net_class(v), critical)]

    # 2. Разбег длин в парах
    length = defaultdict(float)
    for t in tracks:
        length[t.GetNetname()] += MM(t.GetLength())
    names = set(length)
    out += ["## 2. Разбег длин в дифпарах"]
    seen = set()
    rows = 0
    for n in sorted(names):
        for pos, neg in (("_P", "_N"), ("+", "-"), ("P", "N")):
            if n.endswith(pos) and n[: -len(pos)] + neg in names:
                m = n[: -len(pos)] + neg
                if (n, m) in seen:
                    break
                seen.add((n, m))
                d = abs(length[n] - length[m])
                flag = ""
                lim = skew_by_net.get(n, a.skew_mm)
                if lim is not None and d > lim:
                    flag = "  ← больше допуска"
                    issues += 1
                out.append(f"- {n} {length[n]:.2f} мм / {m} {length[m]:.2f} мм, разбег {d:.3f} мм{flag}")
                rows += 1
                break
    if not rows:
        out.append("- пар не найдено")
    out.append("")

    # 3. Земляные переходные у переходных критичных цепей
    gvias = [v for v in vias if v.GetNetname() in gnds]
    out += [f"## 3. Земляное переходное в пределах {a.via_gnd_mm} мм от переходных критичных цепей"]
    bad = 0
    for v in crit_vias:
        p = v.GetPosition()
        dmin = min((math.hypot(MM(p.x - g.GetPosition().x), MM(p.y - g.GetPosition().y)) for g in gvias), default=math.inf)
        if dmin > a.via_gnd_mm:
            bad += 1
            out.append(f"- {v.GetNetname()} ({MM(p.x):.2f}; {MM(p.y):.2f}): ближайшее земляное {dmin:.2f} мм")
    if not bad:
        out.append(f"- нарушений нет (переходных критичных цепей: {len(crit_vias)})")
    issues += bad
    out.append("")

    # 4. Опорный слой под критичными дорожками
    out += ["## 4. Сплошная земля на соседнем слое под критичными дорожками"]
    gnd_fill = defaultdict(list)
    for z in board.Zones():
        if z.GetNetname() in gnds:
            for lyr in range(pcbnew.PCB_LAYER_ID_COUNT):
                if z.IsOnLayer(lyr) and pcbnew.IsCopperLayer(lyr):
                    gnd_fill[lyr].append(z.GetFilledPolysList(lyr))
    per_net = defaultdict(lambda: [0, 0])
    for t in crit_tracks:
        s, e = t.GetStart(), t.GetEnd()
        L = MM(t.GetLength())
        nseg = max(2, int(L / 0.25))
        refs = adjacent_layers(board, t.GetLayer())
        for k in range(nseg + 1):
            x = s.x + (e.x - s.x) * k / nseg
            y = s.y + (e.y - s.y) * k / nseg
            pt = pcbnew.VECTOR2I(int(x), int(y))
            ok = any(poly.Contains(pt) for lyr in refs for poly in gnd_fill.get(lyr, []))
            per_net[t.GetNetname()][0] += 1
            per_net[t.GetNetname()][1] += 0 if ok else 1
    bad = 0
    for n, (tot, miss) in sorted(per_net.items()):
        if miss:
            bad += 1
            out.append(f"- {n}: {100 * miss / tot:.0f}% длины без земли на соседнем слое")
    if not bad:
        out.append("- нарушений нет")
    issues += bad
    # целостность земляных полигонов: на сколько частей их разрезали дорожки
    for lyr, polys in sorted(gnd_fill.items()):
        parts = sum(p.OutlineCount() for p in polys)
        if parts > len(polys):
            out.append(f"- земля на {board.GetLayerName(lyr)} разрезана на {parts} частей: сшить переходными или убрать дорожки с этого слоя")
            issues += 1
    out.append("")

    # 5. Расстояние до края
    segs = outline_segments(board)
    out += [f"## 5. Критичные дорожки ближе {a.edge_mm} мм к краю"]
    bad = 0
    for t in crit_tracks:
        pts = [(MM(t.GetStart().x), MM(t.GetStart().y)), (MM(t.GetEnd().x), MM(t.GetEnd().y))]
        d = min(dist_pt_seg(p, s0, s1) for p in pts for s0, s1 in segs) if segs else math.inf
        if d < a.edge_mm:
            bad += 1
            out.append(f"- {t.GetNetname()} у ({pts[0][0]:.2f}; {pts[0][1]:.2f}): {d:.2f} мм")
    if not bad:
        out.append("- нарушений нет")
    issues += bad
    out.append("")

    # 6. Углы
    out += ["## 6. Углы между сегментами"]
    ends = defaultdict(list)
    for t in tracks:
        if t.GetClass() != "PCB_TRACK":
            continue
        for p, q in ((t.GetStart(), t.GetEnd()), (t.GetEnd(), t.GetStart())):
            ends[(t.GetNetname(), t.GetLayer(), p.x, p.y)].append((t, q))
    bad = 0
    for (net, lyr, x, y), lst in ends.items():
        if len(lst) != 2:
            continue
        (t1, q1), (t2, q2) = lst
        v1 = (q1.x - x, q1.y - y)
        v2 = (q2.x - x, q2.y - y)
        n1, n2 = math.hypot(*v1), math.hypot(*v2)
        if n1 == 0 or n2 == 0:
            continue
        cosang = max(-1, min(1, (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)))
        ang = math.degrees(math.acos(cosang))  # внутренний угол: 180° — прямая
        crit = matches_class(net_class(t1), critical)
        if ang < 89.5 or (crit and ang < 134.5):
            bad += 1
            if ang < 1:
                kind = "сегменты накладываются (обратный ход дорожки, убрать)"
            elif ang < 89.5:
                kind = f"острый угол {ang:.0f}° (кислотная ловушка)"
            else:
                kind = f"угол {ang:.0f}° меньше 135° на критичной цепи"
            out.append(f"- {net}: {kind} в ({MM(x):.2f}; {MM(y):.2f})")
    if not bad:
        out.append("- нарушений нет")
    issues += bad
    out.append("")

    # 7. Развязывающие конденсаторы
    out += [f"## 7. Развязка: конденсатор дальше {a.decap_mm} мм от вывода питания микросхемы или без земляного переходного рядом"]
    ic_pads = defaultdict(list)
    for fp in board.GetFootprints():
        if re.match(r"^(U|IC|DD|DA)\d", fp.GetReference()):
            for p in fp.Pads():
                ic_pads[p.GetNetname()].append(p)
    bad = 0
    for fp in board.GetFootprints():
        if not re.match(r"^C\d", fp.GetReference()):
            continue
        pads = list(fp.Pads())
        if len(pads) != 2:
            continue
        gp = [p for p in pads if p.GetNetname() in gnds]
        pp = [p for p in pads if p.GetNetname() not in gnds]
        if len(gp) != 1 or len(pp) != 1 or not ic_pads.get(pp[0].GetNetname()):
            continue
        pnet = pp[0].GetNetname()
        if not (PWR_RE.search(pnet) or net_class(pp[0]).upper().startswith("PWR")):
            continue  # не цепь питания (например, нагрузочные конденсаторы кварца)
        pw = pp[0].GetPosition()
        d = min(math.hypot(MM(pw.x - q.GetPosition().x), MM(pw.y - q.GetPosition().y)) for q in ic_pads[pp[0].GetNetname()])
        g = gp[0].GetPosition()
        dv = min((math.hypot(MM(g.x - v.GetPosition().x), MM(g.y - v.GetPosition().y)) for v in gvias), default=math.inf)
        msgs = []
        if d > a.decap_mm:
            msgs.append(f"до вывода {pp[0].GetNetname()} {d:.1f} мм")
        if dv > 1.0 and board.GetCopperLayerCount() > 2:
            msgs.append(f"земляное переходное в {dv:.1f} мм от площадки")
        if msgs:
            bad += 1
            out.append(f"- {fp.GetReference()}: " + ", ".join(msgs))
    if not bad:
        out.append("- нарушений нет")
    issues += bad
    out.append("")

    # 9. Производство и монтаж
    out += ["## 9. Производство и монтаж (Резонит, базовый вариант)"]
    bad = 0
    for z in board.Zones():
        if not z.GetIsRuleArea() and not z.GetNetname():
            bad += 1
            lyr = ", ".join(board.GetLayerName(l) for l in z.GetLayerSet().Seq())
            out.append(f"- полигон без цепи на {lyr} ({z.GetZoneName() or 'без имени'}): плавающая медь. Назначить цепь, обычно GND")
    smd = [(fp.GetReference(), p) for fp in board.GetFootprints() for p in fp.Pads()
           if p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD]
    vip = defaultdict(int)
    for v in vias:
        pos = v.GetPosition()
        for ref, p in smd:
            if p.HitTest(pos):
                vip[f"{ref}.{p.GetNumber()}"] += 1
    if vip:
        bad += 1
        out.append(f"- переходные в площадках SMD ({sum(vip.values())}): " + ", ".join(f"{k} ({n})" if n > 1 else k for k, n in sorted(vip.items()))
                   + ". Сдвинуть к краю площадки за вскрытие маски")
    for fp in board.GetFootprints():
        for p in fp.Pads():
            if p.GetDrillShape() != getattr(pcbnew, "PAD_DRILL_SHAPE_OBLONG", -1):
                continue
            ds = p.GetDrillSize()
            w, L_ = sorted((MM(ds.x), MM(ds.y)))
            plated = p.GetAttribute() == pcbnew.PAD_ATTRIB_PTH
            wmin = 0.5 if plated else 0.6
            if w < wmin - 1e-3 or not 2.4 <= L_ / w <= 10:
                bad += 1
                out.append(f"- паз {fp.GetReference()}.{p.GetNumber()}: {w:.2f} × {L_:.2f} мм "
                           f"(ширина от {wmin} мм, длина 2,4–10 ширин)")
    thin = 0
    silk = {pcbnew.F_SilkS, pcbnew.B_SilkS}

    def width_of(it):
        for fn in ("GetWidth",):
            if hasattr(it, fn):
                try:
                    return MM(getattr(it, fn)())
                except Exception:
                    pass
        if hasattr(it, "GetTextThickness"):
            return MM(it.GetTextThickness())
        return None
    items = list(board.GetDrawings())
    for fp in board.GetFootprints():
        items += list(fp.GraphicalItems())
        items += [fp.Reference(), fp.Value()]
    for it in items:
        try:
            if it.GetLayer() not in silk or (hasattr(it, "IsVisible") and not it.IsVisible()):
                continue
        except Exception:
            continue
        w = width_of(it)
        if w is not None and 0 < w < 0.15 - 1e-4:
            thin += 1
    if thin:
        bad += 1
        out.append(f"- маркировка тоньше 0,15 мм: {thin} объектов")
    th = MM(board.GetDesignSettings().GetBoardThickness())
    if round(th, 2) not in (1.0, 1.5, 2.0):
        bad += 1
        out.append(f"- толщина платы {th:.2f} мм не из типовых у Резонита (1,0 / 1,5 / 2,0 мм)")
    fids = [fp for fp in board.GetFootprints() if fp.GetReference().upper().startswith("FID")
            or "fiducial" in str(fp.GetFPID().GetLibItemName()).lower()]
    fid_refs = {fp.GetReference() for fp in fids}
    if len(fids) < 3:
        bad += 1
        out.append(f"- реперных знаков {len(fids)}, нужно не меньше трёх (операция fiducial в edit_board.py)")
    bb = board.GetBoardEdgesBoundingBox()
    x1, y1, x2, y2 = MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())
    horiz = (x2 - x1) >= (y2 - y1)
    near, bottom = [], []
    for fp in board.GetFootprints():
        if fp.GetReference() in fid_refs or not len(fp.Pads()):
            continue
        pb = [p.GetBoundingBox() for p in fp.Pads()]
        if horiz:
            d = min(min(MM(b.GetTop()) for b in pb) - y1, y2 - max(MM(b.GetBottom()) for b in pb))
        else:
            d = min(min(MM(b.GetLeft()) for b in pb) - x1, x2 - max(MM(b.GetRight()) for b in pb))
        if d < 5 - 0.05:
            near.append(f"{fp.GetReference()} {d:.1f}")
        if fp.GetLayer() == pcbnew.B_Cu and any(p.GetAttribute() == pcbnew.PAD_ATTRIB_SMD for p in fp.Pads()):
            bottom.append(fp.GetReference())
    if near:
        bad += 1
        out.append(f"- детали ближе 5 мм к длинным краям ({len(near)}): {', '.join(near[:20])}. Технологические поля или отодвинуть")
    if bottom:
        bad += 1
        out.append(f"- SMD на нижней стороне ({len(bottom)}): {', '.join(bottom[:15])}. Второй трафарет и проход, перенести наверх если можно")
    pro = os.path.splitext(a.board)[0] + ".kicad_pro"
    if os.path.exists(pro):
        try:
            sev = json.load(open(pro, encoding="utf-8"))["board"]["design_settings"]["rule_severities"]
            ign = [k for k, v in sev.items() if v == "ignore"]
            risky = [k for k in ign if k in ("solder_mask_bridge", "clearance", "hole_clearance", "copper_edge_clearance",
                                             "unconnected_items", "track_width", "annular_width", "hole_near_hole",
                                             "silk_over_copper")]
            if risky:
                out.append(f"- в проекте отключены проверки DRC: {', '.join(risky)}. Включить и перепроверить")
                bad += 1
        except (KeyError, ValueError):
            pass
    if not bad:
        out.append("- нарушений нет")
    issues += bad
    out.append("")

    # 8. Защищённая геометрия
    if a.protected:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import route_freerouting as rf  # свой модуль навыка
        before = json.load(open(a.protected, encoding="utf-8"))
        prot_classes = critical
        after = rf.snapshot(board, prot_classes)
        lost, extra = rf.compare(before, after)
        out += ["## 8. Защищённая геометрия",
                f"- пропало элементов: {len(lost)}, появилось: {len(extra)}", ""]
        issues += len(lost)

    out += ["## Итог", f"Замечаний: {issues}. Плата не готова, пока есть ошибки DRC, неразведённые связи и замечания разделов 3–7 и 9."]
    print("\n".join(out))


if __name__ == "__main__":
    main()
