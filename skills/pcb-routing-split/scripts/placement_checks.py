"""Проверка размещения по снимку. Размеры в мм, Y вниз, измерения между центрами площадок.

Пример правил проекта в JSON (все поля необязательны)
{
  "ground_nets": ["GND"], "power_nets": ["AVDD", "DVDD"], "decap_mm": 3,
  "crystals": {"Y1": {"controller": "U1", "max_mm": 6}},
  "fixed": {"H1": {"at": [5, 5], "tol_mm": 0.05}, "J1": {"side": "F.Cu", "max_height_mm": 7}},
  "heights_mm": {"J1": 8},
  "edge_connectors": {"J1": {"edge": "left", "max_mm": 2}},
  "keepouts": [{"rect": [1, 2, 3, 4], "side": "F.Cu", "except": ["H1"]}]
}

decap_mm по умолчанию 3 мм, как в check_layout.py. Это порог ручной проверки.
Автопоиск кварцев по обозначению и корпусу. Явная карта crystals заменяет
автопоиск. Для механики необходимы ограничения пользователя. Габариты AABB
годятся для первичного отбора, точную форму корпуса и контура проверяют по CAD.
"""
from collections import defaultdict
import math
import re


POWER = re.compile(r"(?:[+-]?\d+V[\w.]*|[AD]?V(?:CC|DD|SS|EE|IN|BAT|BUS|SYS|IO|CORE)\w*)", re.I)
GROUND = re.compile(r"(?:[ADP]?GND\d*|0V)", re.I)
IC = re.compile(r"(?:U|DD|DA|IC)\d", re.I)
XTAL = re.compile(r"(?:Y|X|ZQ|XTAL)\d", re.I)
EPS = 1e-6


def _limit(x):
    value = float(x)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Размеры и допуски должны быть конечными и неотрицательными")
    return value


def _nets(board, key, pattern, rules):
    if key in rules:
        if not isinstance(rules[key], list):
            raise ValueError(key + " — укажите массив имён цепей")
        return set(rules[key])
    return {p["net"] for p in board["pads"] if p.get("net") and pattern.fullmatch(p["net"].split("/")[-1])}


def _passive_crystal(part):
    words = f"{part.get('footprint', '')} {part.get('value', '')}".casefold()
    if "oscillator" in words or "генератор" in words:
        return False
    return bool(XTAL.match(part["ref"]) and
                (part["ref"].upper().startswith(("Y", "ZQ", "XTAL")) or
                 any(s in words for s in ("xtal", "crystal", "кварц"))))


def measure(board, rules=None):
    """По одному кандидату на вывод. Заменой расчёта длины проводников это не служит."""
    rules = rules or {}
    parts = {p["ref"]: p for p in board["parts"]}
    pins, by_net, caps = defaultdict(list), defaultdict(list), defaultdict(list)
    grounds = _nets(board, "ground_nets", GROUND, rules)
    power = _nets(board, "power_nets", POWER, rules) - grounds
    threshold = _limit(rules.get("decap_mm", 3.0))
    for pad in board["pads"]:
        if pad.get("net") and pad["ref"] in parts:
            pins[pad["ref"]].append(pad)
            by_net[pad["net"]].append(pad)
    for ref, pp in pins.items():
        if re.fullmatch(r"C\d+[A-Za-z]*", ref, re.I) and len(pp) == 2 and any(p["net"] in grounds for p in pp):
            for p in pp:
                if p["net"] in power:
                    caps[p["net"]].append(p)
    rows = []

    def record(kind, p, candidates, limit):
        def distance(q):
            return math.dist(p["at"], q["at"])
        nearest = min(candidates, key=lambda q: (distance(q), q["ref"], str(q["num"])), default=None)
        side = parts[p["ref"]]["side"]
        rows.append(dict(kind=kind, ref=p["ref"], pad=p["num"], net=p["net"], at=p["at"], layer=side,
                         target=nearest["ref"] if nearest else None,
                         target_pad=nearest["num"] if nearest else None,
                         distance_mm=round(distance(nearest), 6) if nearest else None,
                         limit_mm=limit, same_side=(parts[nearest["ref"]]["side"] == side) if nearest else None))

    for ref in sorted(pins):
        if IC.match(ref):
            for p in pins[ref]:
                if p["net"] in power:
                    record("decap", p, caps[p["net"]], threshold)
    crystals = rules.get("crystals")
    if crystals is None:
        crystals = {r: {} for r, p in parts.items() if _passive_crystal(p)}
    for ref, rule in crystals.items():
        ctl = rule.get("controller")
        limit = _limit(rule["max_mm"]) if "max_mm" in rule else None
        signal = [p for p in pins[ref] if p["net"] not in grounds | power
                  and p["net"].upper() not in ("N/C", "NC") and not p["net"].startswith("unconnected-")]
        # Нельзя молча выбирать ближайший МК из нескольких независимых потребителей.
        targets = {q["ref"] for p in signal for q in by_net[p["net"]] if IC.match(q["ref"])}
        if not ctl and len(targets) == 1:
            ctl = next(iter(targets))
        for p in signal:
            record("crystal", p, [q for q in by_net[p["net"]] if q["ref"] == ctl], limit)
        if not signal:
            part = parts.get(ref, {})
            rows.append(dict(kind="crystal", ref=ref, pad="?", net="", at=part.get("at"),
                             layer=part.get("side"), target=None, target_pad=None, same_side=None,
                             distance_mm=None, limit_mm=limit))
    return rows


def review(board, rules=None):
    """Возвращает только замечания. Без ограничений не даёт заключения о совместимости с корпусом."""
    rules = rules or {}
    parts = {p["ref"]: p for p in board["parts"]}
    bounds = board.get("bounds")
    fallback = [(a + b) / 2 for a, b in zip(bounds[:2], bounds[2:])] if bounds else [0, 0]
    results = []

    def add(kind, ref, message, severity="review", pin=None, expected=None):
        p = pin or parts.get(ref, {})
        results.append(dict(kind=kind, ref=ref, net=p.get("net", ""),
                            layer=p.get("layer") or p.get("side") or "F.Cu",
                            at=p.get("at") or expected or fallback, message=f"{ref} — {message}", severity=severity))

    for p in measure(board, rules):
        ref = p["ref"]
        prefix = f"вывод {p['pad']}"
        if p["target"] is None:
            if p["kind"] == "decap":
                add("decap_missing", ref, prefix + ", не найден двухвыводный конденсатор этой цепи на землю",
                    pin=p)
            else:
                add("crystal_link", ref, prefix + ", проверьте связь кварца с контроллером по схеме", pin=p)
            continue
        d, limit = p["distance_mm"], p["limit_mm"]
        label = f"{prefix}, до {p['target']}.{p['target_pad']} по центрам {d:.3f} мм"
        if limit is not None and d > limit + EPS:
            add(p["kind"] + "_far", ref, label + f", порог проверки {limit:g} мм", pin=p)
        if p["same_side"] is False:
            add(p["kind"] + "_side", ref, label + ", компоненты на разных сторонах", pin=p)

    fixed = rules.get("fixed", {})
    edges = rules.get("edge_connectors", {})
    for ref in sorted(set(fixed) | set(edges)):
        rule = fixed.get(ref, {})
        part = parts.get(ref)
        if not part:
            add("mech_missing", ref, "объект из ограничений отсутствует в снимке", "error", expected=rule.get("at"))
            continue
        if "at" in rule:
            shift = math.dist(part["at"], rule["at"])
            tolerance = _limit(rule.get("tol_mm", 0))
            if shift > tolerance + EPS:
                add("mech_position", ref, f"смещение от заданной позиции {shift:.3f} мм при допуске "
                    f"{tolerance:g} мм", "error")
        if "side" in rule and part["side"] != rule["side"]:
            add("mech_side", ref, f"требуется сторона {rule['side']}, в снимке {part['side']}", "error")
        if "max_height_mm" in rule:
            limit = _limit(rule["max_height_mm"])
            height = rules.get("heights_mm", {}).get(ref, part.get("height_mm"))
            if height is None:
                add("mech_unknown", ref, "высота неизвестна, проверьте по модели или паспорту детали")
            elif _limit(height) > limit + EPS:
                add("mech_height", ref, f"высота {height} мм превышает заданные {limit:g} мм", "error")
        if ref in edges:
            edge = edges[ref]
            box = part.get("bbox")
            if not box or not bounds:
                add("mech_unknown", ref, "нет габаритов детали или платы для проверки края")
                continue
            x, y, x1, y1 = box
            a, b, a1, b1 = bounds
            distances = {"left": max(x-a, a-x1, 0), "right": max(a1-x1, x-a1, 0),
                         "top": max(y-b, b-y1, 0), "bottom": max(b1-y1, y-b1, 0)}
            side = edge["edge"]
            if side not in distances:
                raise ValueError("Задайте сторону left, right, top или bottom")
            limit = _limit(edge["max_mm"])
            if distances[side] > limit + EPS:
                add("mech_edge", ref, f"от габарита разъёма до края {side} {distances[side]:.3f} мм, "
                    f"порог {limit:g} мм. Проверьте контур и ответную часть")
    for index, zone in enumerate(rules.get("keepouts", []), 1):
        a, b, c, d = zone["rect"]
        if not (a < c and b < d):
            raise ValueError("Зона должна иметь положительную площадь")
        if zone.get("side") not in (None, "F.Cu", "B.Cu"):
            raise ValueError("Допустимы стороны F.Cu или B.Cu")
        for ref, part in parts.items():
            if ref in zone.get("except", []) or (zone.get("side") and part["side"] != zone["side"]):
                continue
            if not part.get("bbox"):
                add("mech_unknown", ref, f"нет габарита для проверки зоны {index}")
                continue
            x, y, xx, yy = part["bbox"]
            if max(x, a) < min(xx, c) and max(y, b) < min(yy, d):
                add("mech_keepout", ref, f"габарит пересекает запретную зону {index}. Уточните по модели")
    return results
