#!/usr/bin/env python3
"""Развести некритичные цепи Freerouting, не трогая то, что развёл Codex.

Что делает:
  1. загружает плату, запоминает геометрию защищённых цепей (классы из --protect
     и все заблокированные дорожки и переходные) в <out>.protected.json;
  2. экспортирует DSN (pcbnew.ExportSpecctraDSN, работает без GUI);
  3. запускает Freerouting без GUI с -inc <защищённые классы>;
  4. читает SES своим парсером и добавляет на плату только дорожки и переходные
     незащищённых цепей (заблокированные дорожки KiCad экспортирует как (type fix),
     Freerouting их сохраняет; дубликаты существующих сегментов отбрасываются). Штатный импорт SES не используется: он удаляет
     существующие дорожки и снимает блокировку, а в KiCad 7 без GUI не работает;
  5. сохраняет результат в НОВЫЙ файл (--out), сверяет защищённую геометрию
     и печатает число неразведённых связей.

Полигоны с именем POUR... (операция pour в edit_board.py) на время трассировки убираются
с платы и возвращаются после неё с перезаливкой: иначе Freerouting считает заливку земли
на сигнальном слое уже готовым соединением и не ставит переходные. Если у цепи заливки нет
видимого опорного полигона (операция zone) и её класс состоит только из таких цепей,
класс исключается из трассировки: выводы соединит заливка, оставшиеся Codex подключает
переходными (fanout, stitch_grid). Полигоны без префикса POUR уходят в DSN как (plane).

Исходная плата не изменяется. Freerouting скачивается пользователем вручную
с официальной страницы релизов freerouting/freerouting.

Пример:
  python3 route_freerouting.py --board board.kicad_pcb --out board_routed.kicad_pcb \\
      --jar ~/tools/freerouting-2.1.0.jar --plan routing_plan.csv --passes 100
"""
import argparse
import json
import os
import re
import subprocess
import sys

import pcbnew

NM_PER_MM = 1_000_000


# ---------- снимок защищённой геометрии ----------

def net_class(item):
    try:
        return item.GetNetClassName()
    except Exception:
        try:
            return item.GetEffectiveNetClass().GetName()
        except Exception:
            return ""


def via_width(v):
    try:
        return v.GetWidth(v.TopLayer())
    except TypeError:
        return v.GetWidth()


def item_key(t):
    cls = t.GetClass()
    if cls == "PCB_VIA":
        p = t.GetPosition()
        return ("via", t.GetNetname(), p.x, p.y, via_width(t), t.GetDrillValue())
    s, e = t.GetStart(), t.GetEnd()
    a, b = sorted([(s.x, s.y), (e.x, e.y)])
    key = ("arc" if cls == "PCB_ARC" else "track", t.GetNetname(), t.GetLayer(), a, b, t.GetWidth())
    if cls == "PCB_ARC":
        m = t.GetMid()
        key = key + ((m.x, m.y),)
    return key


def protected_items(board, classes):
    out = []
    for t in board.GetTracks():
        if t.IsLocked() or net_class(t) in classes:
            out.append(t)
    return out


def snapshot(board, classes):
    items = protected_items(board, classes)
    return sorted([list(map(lambda x: list(x) if isinstance(x, tuple) else x, item_key(t))) for t in items], key=str)


def compare(before, after):
    sb = {json.dumps(x) for x in before}
    sa = {json.dumps(x) for x in after}
    return [json.loads(x) for x in sb - sa], [json.loads(x) for x in sa - sb]


# ---------- Freerouting ----------

def run_freerouting(jar, dsn, ses, protect, passes, via_cost, java="java", minutes=20, neck_um=None):
    """Ключи подобраны под Freerouting 2.1 и 2.6 одновременно: незнакомый версии ключ она
    пропускает с сообщением в журнале. Проверено на 2.1.0: число проходов CLI не ограничивает,
    пока есть неразведённое (идёт до 999), а job_timeout останавливает трассировку и SES пишется.
    Freerouting по умолчанию шлёт аналитику на api.freerouting.app: здесь она выключена ключами,
    но надёжнее запускать без сети."""
    cmd = [java, "-Djava.awt.headless=true", "-jar", jar, "-de", dsn, "-do", ses,
           f"--router.max_passes={passes}", f"--router.autorouter.max_passes={passes}",
           f"--router.job_timeout={minutes // 60:02d}:{minutes % 60:02d}:00",
           "--router.automatic_neckdown=false",
           "--usage_and_diagnostic_data.disable_analytics=true", "--profile.allow_telemetry=false",
           "--gui.enabled=false", "-da"]
    if neck_um:
        cmd += [f"--router.neck_width_um={neck_um}"]  # 2.6: запрет «Necked retry» до 150 мкм
    if protect:
        cmd += ["-inc", ",".join(protect)]
    if via_cost is not None:
        add_via_cost(dsn, via_cost)
    print("Запуск:", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True)
    log = (r.stdout or "") + (r.stderr or "")
    last = [ln for ln in log.splitlines() if "Auto-router pass" in ln]
    if last:
        print("Freerouting:", last[-1].split("INFO")[-1].strip())
    if r.returncode != 0 or not os.path.exists(ses):
        print(log[-3000:])
        raise SystemExit("Freerouting завершился с ошибкой или не создал SES")
    return log


# ---------- разбор SES ----------

TOKEN = re.compile(r'"[^"]*"|\(|\)|[^\s()]+')


def parse_sexpr(text):
    stack = [[]]
    for tok in TOKEN.findall(text):
        if tok == "(":
            stack.append([])
        elif tok == ")":
            node = stack.pop()
            stack[-1].append(node)
        else:
            stack[-1].append(tok.strip('"'))
    return stack[0][0]


def find(node, name):
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def ses_routes(ses_path):
    tree = parse_sexpr(open(ses_path, encoding="utf-8", errors="replace").read())
    routes = find(tree, "routes")[0]
    res = find(routes, "resolution")[0]
    unit, per = res[1], float(res[2])
    unit_nm = {"um": 1000.0, "mm": 1e6, "mil": 25400.0, "inch": 25.4e6}[unit.lower()]
    scale = unit_nm / per  # нм на единицу SES
    padstacks = {}
    lib = find(routes, "library_out")
    for ps in (find(lib[0], "padstack") if lib else []):
        name = ps[1]
        diam = None
        for sh in find(ps, "shape"):
            for c in find(sh, "circle"):
                diam = float(c[2]) * scale
        padstacks[name] = diam
    wires, vias = [], []
    netout = find(routes, "network_out")
    for net in (find(netout[0], "net") if netout else []):
        name = net[1]
        for w in find(net, "wire"):
            protect = any(isinstance(c, list) and len(c) > 1 and c[0] == "type" and c[1] in ("protect", "fix") for c in w)
            for path in find(w, "path"):
                layer, width = path[1], float(path[2]) * scale
                coords = [float(x) for x in path[3:] if not isinstance(x, list)]
                pts = [(coords[i] * scale, -coords[i + 1] * scale) for i in range(0, len(coords) - 1, 2)]
                wires.append({"net": name, "layer": layer, "width": width, "pts": pts, "protect": protect})
        for v in find(net, "via"):
            protect = any(isinstance(c, list) and len(c) > 1 and c[0] == "type" and c[1] in ("protect", "fix") for c in v)
            ps = v[1]
            x, y = float(v[2]) * scale, -float(v[3]) * scale
            m = re.search(r"_(\d+):(\d+)_um", ps)
            diam = padstacks.get(ps) or (float(m.group(1)) * 1000 if m else None)
            drill = float(m.group(2)) * 1000 if m else None
            vias.append({"net": name, "x": x, "y": y, "diam": diam, "drill": drill, "protect": protect})
    return wires, vias


def apply_routes(board, wires, vias, skip_nets):
    added_t = added_v = 0
    existing = {item_key(t) for t in board.GetTracks()}
    ds = board.GetDesignSettings()
    for w in wires:
        if w["protect"] or w["net"] in skip_nets or len(w["pts"]) < 2:
            continue
        net = board.FindNet(w["net"])
        layer = board.GetLayerID(w["layer"])
        for (x1, y1), (x2, y2) in zip(w["pts"], w["pts"][1:]):
            if (round(x1), round(y1)) == (round(x2), round(y2)):
                continue
            t = pcbnew.PCB_TRACK(board)
            t.SetStart(pcbnew.VECTOR2I(int(round(x1)), int(round(y1))))
            t.SetEnd(pcbnew.VECTOR2I(int(round(x2)), int(round(y2))))
            t.SetWidth(int(round(w["width"])))
            t.SetLayer(layer)
            if net:
                t.SetNet(net)
            if item_key(t) in existing:
                continue
            board.Add(t)
            added_t += 1
    for v in vias:
        if v["protect"] or v["net"] in skip_nets:
            continue
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(int(round(v["x"])), int(round(v["y"]))))
        diam = int(round(v["diam"] or ds.GetCurrentViaSize()))
        try:
            via.SetWidth(diam)
        except TypeError:
            via.SetWidth(pcbnew.F_Cu, diam)
        via.SetDrill(int(round(v["drill"] or ds.GetCurrentViaDrill())))
        via.SetViaType(pcbnew.VIATYPE_THROUGH)
        try:
            via.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
        except Exception:
            pass
        net = board.FindNet(v["net"])
        if net:
            via.SetNet(net)
        if item_key(via) in existing:
            continue
        board.Add(via)
        added_v += 1
    return added_t, added_v


def add_via_cost(dsn, cost):
    """Стоимость переходного — через DSN (structure (autoroute_settings (via_costs N))):
    в Freerouting 2.6 ключа --router.via_costs нет."""
    t = open(dsn, encoding="utf-8", errors="replace").read()
    if "(autoroute_settings" in t:
        t = re.sub(r"\(via_costs \d+\)", f"(via_costs {int(cost)})", t)
        if "(via_costs" not in t:
            t = t.replace("(autoroute_settings", f"(autoroute_settings (via_costs {int(cost)})", 1)
    else:
        t = t.replace("  (structure\n", f"  (structure\n    (autoroute_settings (via_costs {int(cost)}))\n", 1)
    open(dsn, "w", encoding="utf-8").write(t)


def edge_segments(board):
    """Отрезки контура платы (мм) для временных запретов у края."""
    segs = []
    for d in board.GetDrawings():
        if d.GetLayer() != pcbnew.Edge_Cuts or d.GetClass() not in ("PCB_SHAPE", "DRAWSEGMENT"):
            continue
        st = d.GetShape()
        if st == pcbnew.SHAPE_T_SEGMENT:
            a, b = d.GetStart(), d.GetEnd()
            segs.append(((a.x / 1e6, a.y / 1e6), (b.x / 1e6, b.y / 1e6)))
        elif st == pcbnew.SHAPE_T_RECT:
            a, b = d.GetStart(), d.GetEnd()
            x1, y1, x2, y2 = a.x / 1e6, a.y / 1e6, b.x / 1e6, b.y / 1e6
            pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
            segs += list(zip(pts, pts[1:]))
        elif st == pcbnew.SHAPE_T_ARC:
            try:
                pts = [d.GetStart(), d.GetArcMid(), d.GetEnd()]
                pts = [(p.x / 1e6, p.y / 1e6) for p in pts]
                segs += list(zip(pts, pts[1:]))
            except Exception:
                pass
    return segs


def add_dsn_keepouts(dsn, board, edge_mm=0.4, npth_mm=0.25):
    """DSN теряет зазор до неметаллизированных отверстий и отступ меди от края — Freerouting
    ведёт дорожки по своим общим зазорам. Добавляем временные запреты прямо в текст DSN
    (плату не трогаем: Remove/Add зон в pcbnew KiCad 10 потом роняет процесс)."""
    t = open(dsn, encoding="utf-8", errors="replace").read()
    layers = re.findall(r"\(layer ([^\s()]+)\s*\n\s*\(type signal\)", t)
    if not layers:
        return 0
    um = lambda v: round(v * 1000, 1)
    items = []
    for a, b in edge_segments(board):
        for L in layers:
            items.append(f'    (keepout "" (path {L} {um(2 * edge_mm)} {um(a[0])} {um(-a[1])} {um(b[0])} {um(-b[1])}))')
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            if pad.GetAttribute() != pcbnew.PAD_ATTRIB_NPTH:
                continue
            p = pad.GetPosition()
            d = min(pad.GetDrillSize().x, pad.GetDrillSize().y) / 1e6 + 2 * npth_mm
            for L in layers:
                items.append(f'    (keepout "" (circle {L} {um(d)} {um(p.x / 1e6)} {um(-p.y / 1e6)}))')
    if not items:
        return 0
    i = t.find("\n  (placement")
    j = t.rfind("\n  )", 0, i)
    if i < 0 or j < 0:
        return 0
    t = t[:j] + "\n" + "\n".join(items) + t[j:]
    open(dsn, "w", encoding="utf-8").write(t)
    return len(items)


def strip_planes(dsn, net_layers):
    """Убрать из DSN полигоны заливок (net, layer): Freerouting не должен считать их соединением."""
    t = open(dsn, encoding="utf-8", errors="replace").read()
    for net, layer in net_layers:
        q = '"' + net + '"' if re.search(r'[\s()"]', net) else net
        head = f"(plane {q} (polygon {layer} "
        while head in t:
            j = t.find(head)
            depth, k = 0, j
            while k < len(t):
                if t[k] == "(":
                    depth += 1
                elif t[k] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            t = t[:j] + t[k + 1:]
    open(dsn, "w", encoding="utf-8").write(t)


def strip_nets_from_dsn(path, nets):
    """Убрать цепи из DSN: блоки (net ...) в network, (plane ...) и имена в (class ...).
    Freerouting тогда не пытается их соединять; выводы остаются препятствиями."""
    if not nets:
        return
    text = open(path, encoding="utf-8", errors="replace").read()

    def quoted(n):
        return '"' + n + '"' if re.search(r"[\s()\"]", n) else n

    def cut_blocks(text, head):
        out, i = [], 0
        while True:
            j = text.find(head, i)
            if j < 0:
                out.append(text[i:])
                return "".join(out)
            depth, k = 0, j
            while k < len(text):
                if text[k] == "(":
                    depth += 1
                elif text[k] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            out.append(text[i:j])
            i = k + 1
    for n in nets:
        q = quoted(n)
        for head in (f"(net {q}\n", f"(net {q} ", f"(plane {q} "):
            text = cut_blocks(text, head)
        text = re.sub(r"(\(class [^\n]*?) " + re.escape(q) + r"(?=[ \n)])", r"\1", text)
    open(path, "w", encoding="utf-8").write(text)


def zone_only_nets(board):
    """Цепи, у которых все выводы лежат внутри полигонов своей цепи (не POUR) на своём слое:
    их соединяет заливка, Freerouting их не трогает."""
    zones = [z for z in board.Zones() if not z.GetIsRuleArea() and not z.GetZoneName().startswith("POUR")]
    by_net = {}
    for z in zones:
        by_net.setdefault(z.GetNetname(), []).append(z)
    result = set()
    for net, zs in by_net.items():
        pads = [p for p in board.GetPads() if p.GetNetname() == net]
        if not pads:
            continue
        ok = True
        for p in pads:
            pos = p.GetPosition()
            if not any(any(p.IsOnLayer(l) and z.IsOnLayer(l) for l in (pcbnew.F_Cu, pcbnew.B_Cu)) and
                       z.Outline().Contains(pos) for z in zs):
                ok = False
                break
        if ok:
            result.add(net)
    return result


def unconnected(board):
    board.BuildConnectivity()
    conn = board.GetConnectivity()
    for args in ((True,), (False,), ()):
        try:
            return conn.GetUnconnectedCount(*args)
        except TypeError:
            continue
    return -1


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
    ap.add_argument("--jar", required=True, help="путь к freerouting-X.Y.Z.jar")
    ap.add_argument("--protect", default="", help="классы цепей, которые Freerouting не трогает, через запятую")
    ap.add_argument("--plan", default=None, help="routing_plan.csv: защитить классы со значением router = manual (или claude)")
    ap.add_argument("--passes", type=int, default=100)
    ap.add_argument("--via-cost", type=int, default=None, help="стоимость переходного (больше — меньше переходных)")
    ap.add_argument("--java", default="java")
    ap.add_argument("--minutes", type=int, default=20, help="предел времени Freerouting (router.job_timeout), SES при этом пишется")
    ap.add_argument("--edge-mm", type=float, default=0.4, help="временный запрет у края: 0,4 скрайб, 0,25 фрезеровка")
    ap.add_argument("--npth-mm", type=float, default=0.25, help="временный запрет вокруг неметаллизированных отверстий")
    a = ap.parse_args()

    if os.path.abspath(a.board) == os.path.abspath(a.out):
        raise SystemExit("--out должен отличаться от --board")
    protect = [c for c in a.protect.split(",") if c]
    if a.plan:
        import csv
        with open(a.plan, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                c = (r.get("class") or "").strip()
                if (r.get("router") or "").strip() in ("manual", "claude") and c and c not in protect and c != "Default":
                    protect.append(c)
    board = pcbnew.LoadBoard(a.board)
    pours = [z for z in board.Zones() if not z.GetIsRuleArea() and z.GetZoneName().startswith("POUR")]
    pour_nets = {z.GetNetname() for z in pours}
    plane_nets = {z.GetNetname() for z in board.Zones()
                  if not z.GetIsRuleArea() and not z.GetZoneName().startswith("POUR")}
    pour_layers = sorted({(z.GetNetname(), board.GetLayerName(l)) for z in pours for l in z.GetLayerSet().Seq()
                          if board.GetLayerName(l).endswith(".Cu")})
    if pours:
        print(f"Заливки на время трассировки убираются из DSN: {len(pours)} ({', '.join(sorted(pour_nets))})")
        cls_nets = {}
        for pad in board.GetPads():
            cls_nets.setdefault(net_class(pad), set()).add(pad.GetNetname())
        for c, nets in cls_nets.items():
            if c and c != "Default" and nets <= (pour_nets - plane_nets) and c not in protect:
                protect.append(c)
                print(f"Класс {c} не трассируется: его цепи соединит заливка")
    before = snapshot(board, set(protect))
    base = os.path.splitext(a.out)[0]
    with open(base + ".protected.json", "w", encoding="utf-8") as f:
        json.dump(before, f)
    print(f"Защищено элементов: {len(before)} (классы: {', '.join(protect) or 'нет'}; плюс заблокированные)")

    # цепи защищённых классов при импорте пропускаются целиком; у остальных цепей
    # заблокированные дорожки KiCad экспортирует как (type fix), Freerouting их не трогает,
    # а дубликаты уже существующих сегментов при импорте отбрасываются
    skip_nets = set()
    dsn, ses = base + ".dsn", base + ".ses"
    if not pcbnew.ExportSpecctraDSN(board, dsn):
        raise SystemExit("Экспорт DSN не удался")
    if pours:
        strip_planes(dsn, pour_layers)
    ds = board.GetDesignSettings()
    nk = add_dsn_keepouts(dsn, board, a.edge_mm, a.npth_mm)
    if nk:
        print(f"Временные запреты у края ({a.edge_mm} мм) и у неметаллизированных отверстий ({a.npth_mm} мм): {nk}")
    island = zone_only_nets(board)
    if island:
        strip_nets_from_dsn(dsn, island)
        print(f"Цепи, которые целиком соединяет полигон, убраны из трассировки: {', '.join(sorted(island))}")
    dsn_text = open(dsn, encoding="utf-8", errors="replace").read()
    for c in protect:
        if f"(class {c} " not in dsn_text and f'(class "{c}" ' not in dsn_text:
            print(f"Внимание: класс {c} не найден в DSN, проверьте назначение классов в проекте")
    neck = None
    try:
        widths = [nc.GetTrackWidth() for nc in ds.m_NetSettings.GetNetclasses().values()] if hasattr(ds, "m_NetSettings") else []
        neck = int(min(widths) / 1000) if widths else None
    except Exception:
        neck = None
    run_freerouting(a.jar, dsn, ses, protect, a.passes, a.via_cost, a.java, a.minutes, neck)

    # цепи защищённых классов и цепи островов пропускаем при импорте целиком
    skip_nets |= island
    for t in board.GetTracks():
        if net_class(t) in protect:
            skip_nets.add(t.GetNetname())
    for pad in board.GetPads():
        if net_class(pad) in protect:
            skip_nets.add(pad.GetNetname())

    wires, vias = ses_routes(ses)
    nt, nv = apply_routes(board, wires, vias, skip_nets)
    print(f"Добавлено дорожек: {nt}, переходных: {nv}")

    # повторно заблокировать защищённые элементы и сверить геометрию
    for t in protected_items(board, set(protect)):
        t.SetLocked(True)
    after = snapshot(board, set(protect))
    lost, extra = compare(before, after)
    if lost or extra:
        print(f"ОШИБКА: защищённая геометрия изменилась (пропало {len(lost)}, появилось {len(extra)}). Результат не сохранён.")
        sys.exit(3)
    print("Защищённая геометрия не изменилась.")
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    pcbnew.SaveBoard(a.out, board)
    copy_rules(a.board, a.out)
    print(f"Сохранено: {a.out}")
    n = unconnected(board)
    print(f"Неразведённых связей после заливки: {n}")
    if n and pours:
        print("Выводы цепей заливки, отрезанные дорожками, подключить переходными (fanout) "
              "или сеткой stitch_grid, затем check_layout.py")


if __name__ == "__main__":
    main()
