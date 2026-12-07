#!/usr/bin/env python3
"""Записать классы цепей и правила DRC под базовый вариант Резонита.

Читает routing_plan.csv (см. references/routing_plan_format.md) и:
  1. добавляет классы цепей и шаблоны назначения в <проект>.kicad_pro;
  2. пишет <проект>.kicad_dru с базовыми нормами Резонита и правилами по классам.

Перед записью делает резервные копии *.bak. KiCad с этим проектом должен быть закрыт:
открытый KiCad перезапишет файлы при сохранении. Если KiCad открыт, используйте
--dry-run и внесите классы через Board Setup вручную или через IPC API.

Пример:
  python3 apply_rules.py --project board.kicad_pro --plan routing_plan.csv --foil 18
"""
import argparse
import csv
import json
import os
import shutil
import sys

# Базовый вариант Резонита (мм). Источник: таблицы технологических возможностей rezonit.ru, 12.2026.
REZONIT_BASE = {
    18: {"track": 0.125, "clearance": 0.125},
    35: {"track": 0.200, "clearance": 0.200},
    70: {"track": 0.300, "clearance": 0.300},
}
VIA_DRILL = 0.30          # мин. металлизированное отверстие
VIA_RING = 0.15           # поясок VIA
VIA_DIAM = VIA_DRILL + 2 * VIA_RING
ZONE_CLEARANCE = 0.20     # зазор полигона до топологии
HOLE_TO_COPPER = 0.25     # отступ отверстия до топологии на внутренних слоях
EDGE = 0.40               # отступ меди от края (скрайбирование)
SILK_LINE = 0.15
SILK_HEIGHT = 1.0

DEFAULT_MARGIN = 0.05     # запас к базовому минимуму для класса Default


def fnum(x, default=None):
    try:
        return float(str(x).replace(",", "."))
    except (TypeError, ValueError):
        return default


def read_plan(path):
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
            if r.get("net"):
                rows.append(r)
    return rows


def build_classes(rows, foil):
    base = REZONIT_BASE[foil]
    classes = {}
    for r in rows:
        name = r.get("class") or "Default"
        if name == "Default":
            continue
        c = classes.setdefault(name, {"nets": [], "width": None, "gap": None, "clearance": None,
                                      "skew": None, "length_max": None, "via_max": None,
                                      "via_d": None, "via_drill": None})
        c["nets"].append(r["net"])
        for key, col in (("width", "width"), ("gap", "gap"), ("clearance", "clearance"),
                         ("skew", "skew_max"), ("length_max", "length_max"), ("via_max", "via_max"),
                         ("via_d", "via_diameter"), ("via_drill", "via_drill")):
            val = fnum(r.get(col))
            if val is not None:
                c[key] = val
    problems = []
    for name, c in classes.items():
        if c["width"] is None:
            c["width"] = base["track"]
        if c["width"] < base["track"] - 1e-9:
            problems.append(f"{name}: ширина {c['width']} мм меньше базового минимума {base['track']} мм")
        if c["gap"] is not None and c["gap"] < base["clearance"] - 1e-9:
            problems.append(f"{name}: зазор пары {c['gap']} мм меньше базового минимума {base['clearance']} мм")
        if c["clearance"] is None:
            c["clearance"] = max(base["clearance"], ZONE_CLEARANCE)
    return classes, problems


def diff_pairs(nets):
    """Вернуть базовые имена пар по суффиксам KiCad (+/-, _P/_N, P/N)."""
    s = set(nets)
    pairs = []
    for n in nets:
        for pos, neg in (("_P", "_N"), ("+", "-"), ("P", "N")):
            if n.endswith(pos) and n[: -len(pos)] + neg in s:
                pairs.append((n[: -len(pos)], n, n[: -len(pos)] + neg))
                break
    return pairs


def patch_project(pro_path, classes, foil, dry):
    with open(pro_path, encoding="utf-8") as f:
        pro = json.load(f)
    ns = pro.setdefault("net_settings", {})
    cls_list = ns.setdefault("classes", [])
    default = next((c for c in cls_list if c.get("name") == "Default"), None)
    template = dict(default) if default else {}
    base = REZONIT_BASE[foil]
    if default is not None:
        default["track_width"] = round(base["track"] + DEFAULT_MARGIN, 3)
        default["clearance"] = round(max(base["clearance"] + DEFAULT_MARGIN, ZONE_CLEARANCE), 3)
        default["via_diameter"] = VIA_DIAM
        default["via_drill"] = VIA_DRILL
    for name, c in classes.items():
        entry = next((x for x in cls_list if x.get("name") == name), None)
        if entry is None:
            entry = dict(template)
            entry["name"] = name
            cls_list.append(entry)
        entry["track_width"] = c["width"]
        entry["clearance"] = c["clearance"]
        entry["via_diameter"] = c["via_d"] or VIA_DIAM
        entry["via_drill"] = c["via_drill"] or VIA_DRILL
        if c["gap"] is not None:
            entry["diff_pair_width"] = c["width"]
            entry["diff_pair_gap"] = c["gap"]
            entry["diff_pair_via_gap"] = c["gap"]
    pats = ns.get("netclass_patterns") or []
    managed = set(classes)
    pats = [p for p in pats if p.get("netclass") not in managed]
    for name, c in classes.items():
        for n in c["nets"]:
            pats.append({"netclass": name, "pattern": n})
    ns["netclass_patterns"] = pats
    if dry:
        print(json.dumps(ns, ensure_ascii=False, indent=1)[:4000])
        return
    shutil.copy2(pro_path, pro_path + ".bak")
    with open(pro_path, "w", encoding="utf-8") as f:
        json.dump(pro, f, ensure_ascii=False, indent=2)
    print(f"Обновлён {pro_path} (резервная копия .bak)")


def q(s):
    return s.replace("'", "\\'")


def build_dru(classes, foil):
    base = REZONIT_BASE[foil]
    L = ["(version 1)",
         f"# Базовый вариант Резонита, фольга {foil} мкм. Сгенерировано apply_rules.py.",
         "",
         '(rule "rezonit_base_track"',
         f"  (constraint track_width (min {base['track']}mm)))",
         "",
         '(rule "rezonit_base_clearance"',
         f"  (constraint clearance (min {base['clearance']}mm)))",
         "",
         '(rule "rezonit_zone_clearance"',
         f"  (constraint clearance (min {ZONE_CLEARANCE}mm))",
         "  (condition \"A.Type == 'Zone' || B.Type == 'Zone'\"))",
         "",
         '(rule "rezonit_via"',
         f"  (constraint hole_size (min {VIA_DRILL}mm))",
         f"  (constraint annular_width (min {VIA_RING}mm))",
         "  (condition \"A.Type == 'Via'\"))",
         "",
         '(rule "rezonit_pth_hole"',
         f"  (constraint hole_size (min {VIA_DRILL}mm))",
         "  (condition \"A.Type == 'Pad'\"))",
         "",
         '(rule "rezonit_hole_to_copper"',
         f"  (constraint hole_clearance (min {HOLE_TO_COPPER}mm)))",
         "",
         '(rule "rezonit_edge"',
         f"  (constraint edge_clearance (min {EDGE}mm)))",
         "",
         '(rule "rezonit_silk_text"',
         f"  (constraint text_height (min {SILK_HEIGHT}mm))",
         f"  (constraint text_thickness (min {SILK_LINE}mm))",
         "  (layer \"F.Silkscreen\"))",
         "",
         '(rule "rezonit_silk_text_back"',
         f"  (constraint text_height (min {SILK_HEIGHT}mm))",
         f"  (constraint text_thickness (min {SILK_LINE}mm))",
         "  (layer \"B.Silkscreen\"))",
         ""]
    for name, c in classes.items():
        cond = f"A.NetClass == '{q(name)}'"
        L += [f'(rule "{name}_width"',
              f"  (constraint track_width (min {c['width']}mm) (opt {c['width']}mm))",
              f"  (condition \"{cond}\"))", ""]
        # зазор от дорожек класса до чужих дорожек и переходных: не меньше 3W для пар и тактовых цепей
        # (к площадкам не применяется, иначе ложные ошибки на соседних выводах корпуса)
        far = max(c["clearance"], 3 * c["width"]) if (c["gap"] is not None or "CLK" in name.upper()) else c["clearance"]
        L += [f'(rule "{name}_clearance_to_others"',
              f"  (constraint clearance (min {round(far, 3)}mm))",
              f"  (condition \"{cond} && A.Type == 'Track' && B.NetClass != '{q(name)}' && (B.Type == 'Track' || B.Type == 'Via')\"))", ""]
        if c["gap"] is not None:
            L += [f'(rule "{name}_dp_gap"',
                  f"  (constraint diff_pair_gap (min {round(c['gap'] - 0.01, 3)}mm) (opt {c['gap']}mm) (max {round(c['gap'] + 0.01, 3)}mm))",
                  f"  (constraint diff_pair_uncoupled (max 3mm))",
                  f"  (condition \"{cond} && AB.isCoupledDiffPair()\"))", ""]
            for base_name, p, n in diff_pairs(c["nets"]):
                if c["skew"] is not None:
                    L += [f'(rule "{name}_skew_{base_name}"',
                          f"  (constraint skew (max {c['skew']}mm))",
                          f"  (condition \"A.inDiffPair('{q(base_name)}')\"))", ""]
        if c["length_max"] is not None:
            L += [f'(rule "{name}_length"',
                  f"  (constraint length (max {c['length_max']}mm))",
                  f"  (condition \"{cond}\"))", ""]
        if c["via_max"] is not None:
            L += [f'(rule "{name}_vias"',
                  f"  (constraint via_count (max {int(c['via_max'])}))",
                  f"  (condition \"{cond}\"))", ""]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True, help="путь к .kicad_pro")
    ap.add_argument("--plan", required=True, help="routing_plan.csv")
    ap.add_argument("--foil", type=int, default=18, choices=sorted(REZONIT_BASE))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    rows = read_plan(a.plan)
    classes, problems = build_classes(rows, a.foil)
    if problems:
        print("Выход за базовый вариант Резонита:")
        for p in problems:
            print("  -", p)
        print("Исправьте план или подтвердите продвинутый вариант с пользователем.")
        if not a.dry_run:
            sys.exit(2)
    patch_project(a.project, classes, a.foil, a.dry_run)
    dru = build_dru(classes, a.foil)
    dru_path = os.path.splitext(a.project)[0] + ".kicad_dru"
    if a.dry_run:
        print(dru)
        return
    if os.path.exists(dru_path):
        shutil.copy2(dru_path, dru_path + ".bak")
    with open(dru_path, "w", encoding="utf-8") as f:
        f.write(dru)
    print(f"Записан {dru_path}")
    validate(a.project)


def validate(pro_path):
    """Проверить, что KiCad разбирает правила: прогнать DRC платы проекта во временный файл."""
    pcb = os.path.splitext(pro_path)[0] + ".kicad_pcb"
    try:
        import pcbnew
    except ImportError:
        print("pcbnew недоступен: проверьте правила в KiCad (Board Setup → Custom Rules → Check rule syntax)")
        return
    if not os.path.exists(pcb):
        return
    import tempfile
    board = pcbnew.LoadBoard(pcb)
    units = getattr(pcbnew, "EDA_UNITS_MILLIMETRES", None) or getattr(pcbnew, "EDA_UNITS_MM")
    with tempfile.TemporaryDirectory() as td:
        rpt = os.path.join(td, "drc.rpt")
        pcbnew.WriteDRCReport(board, rpt, units, True)
        if not os.path.exists(rpt):
            raise SystemExit("KiCad не разобрал .kicad_dru (ошибка выведена выше). Верните .bak и исправьте план.")
    print("Правила разобраны KiCad без ошибок.")


if __name__ == "__main__":
    main()
