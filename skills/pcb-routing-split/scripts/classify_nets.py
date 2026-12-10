#!/usr/bin/env python3
"""Черновик плана разводки: какие цепи разводит Codex, какие Freerouting.

Читает .kicad_pcb, по именам цепей, именам выводов и подключённым компонентам
предлагает класс цепи и исполнителя, оценивает длину воздушных связей (минимальное
остовное дерево по площадкам) и сравнивает её с критической длиной l_кр ≈ 2,5 см/нс · t_r.

Результат: routing_plan.csv. Это черновик: Codex проверяет каждую строку по
даташитам, дописывает ток для силовых цепей и показывает таблицу пользователю.

Пример:
  python3 classify_nets.py --board board.kicad_pcb --out routing_plan.csv --tr 1.5 --foil 18
"""
import argparse
import csv
import math
import os
import re
import sys

import pcbnew

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zcalc  # noqa: E402  (свой модуль навыка)

R = lambda p: re.compile(p, re.I)  # noqa: E731
GND_RE = R(r"^(/)?(A|D|P|S)?GND\w*$|^GND|^(/)?(PE|EARTH|CHASSIS|SHIELD)$|^(/)?VSS|^(/)?AVSS|^(/)?DGND")
PWR_RE = R(r"^(/)?(\+?\d+V\d*|\+?\d+V|V(CC|DD|IN|BUS|BAT|SYS|OUT|MOT)\w*|AVDD\w*|DVDD\w*|VIO\w*|\+\w+)$")
USB_RE = R(r"USB.*D[\+\-PNM]$|^(/)?D[\+\-]$|USB_?D[PNM]")
ETH_RE = R(r"(ETH|MDI|PHY|RJ45)?.*(T[XD][\+\-]|R[XD][\+\-]|TX_?[PN]|RX_?[PN]|TXO?[PN]|RXI?[PN]|TRX\d?_?[PN])$")
DIFF_SUFFIX = (("_P", "_N"), ("+", "-"), ("P", "N"))
RMII_RE = R(r"RMII|REF_?CLK|CRS_?DV|TX_?EN|TXD\d|RXD\d|RX_?ER|MDIO|MDC")
CLK_RE = R(r"CLK|XTAL|XIN|XOUT|OSC|MCLK|BCLK|LRCLK|SCLK|XI$|XO$|HSE|LSE")
RF_RE = R(r"\bRF|ANT|LNA|_PA\b|RFIN|RFOUT")
AN_RE = R(r"AIN|ADC|VREF|REF[PN]?$|BIAS|SRB|EEG|EMG|ECG|SENS|ISENSE|SHUNT|\bIN\d+[PN]?\b|_IN\d+[PN]?$|AN\d+|FB$|_FB|FEEDBACK|THERM|NTC")
SW_PIN_RE = R(r"^(SW|LX|PH|SW\d|LX\d)$")
SW_NET_RE = R(r"(^|_|/)(SW|LX|PHASE)(\d)?$")


def mst_length(points):
    if len(points) < 2:
        return 0.0
    n = len(points)
    in_tree = [False] * n
    dist = [math.inf] * n
    dist[0] = 0.0
    total = 0.0
    for _ in range(n):
        u = min((d, i) for i, d in enumerate(dist) if not in_tree[i])[1]
        in_tree[u] = True
        total += dist[u]
        ux, uy = points[u]
        for v in range(n):
            if not in_tree[v]:
                d = math.hypot(points[v][0] - ux, points[v][1] - uy)
                if d < dist[v]:
                    dist[v] = d
    return total


def pair_partner(name, names):
    for pos, neg in DIFF_SUFFIX:
        if name.endswith(pos) and name[: -len(pos)] + neg in names:
            return name[: -len(pos)] + neg
        if name.endswith(neg) and name[: -len(neg)] + pos in names:
            return name[: -len(neg)] + pos
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", required=True)
    ap.add_argument("--out", default="routing_plan.csv")
    ap.add_argument("--tr", type=float, default=1.5, help="время нарастания фронтов, нс (по умолчанию 1,5)")
    ap.add_argument("--foil", type=int, default=18)
    ap.add_argument("--h", type=float, default=0.115, help="диэлектрик до опорного слоя, мм")
    ap.add_argument("--er", type=float, default=4.2)
    a = ap.parse_args()

    board = pcbnew.LoadBoard(a.board)
    lcrit = 25.0 * a.tr  # мм: 2,5 см/нс · t_r
    base = {18: 0.125, 35: 0.2, 70: 0.3}.get(a.foil, 0.2)

    nets = {}
    for footprint in board.GetFootprints():
        ref = footprint.GetReference()
        for pad in footprint.Pads():
            name = pad.GetNetname()
            if not name:
                continue
            d = nets.setdefault(name, {"pads": [], "refs": set(), "pins": set()})
            p = pad.GetPosition()
            d["pads"].append((pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)))
            d["refs"].add(ref)
            fn = pad.GetPinFunction() if hasattr(pad, "GetPinFunction") else ""
            if fn:
                d["pins"].add(fn)
    names = set(nets)

    # ширины под импеданс на базовом варианте
    def diff_geom(target):
        # с запасом 0,02 мм к базовому минимуму по ширине и зазору, если решение есть
        sol = zcalc.solve_diff(target, a.h, a.er, a.foil, base + 0.02, base + 0.02) or \
            zcalc.solve_diff(target, a.h, a.er, a.foil, base, base)
        w, s, z = sol[0]
        return round(w, 3), round(s, 3)

    usb_w, usb_s = diff_geom(90)
    eth_w, eth_s = diff_geom(100)
    se_w, _ = zcalc.solve_se(50, a.h, a.er, a.foil, base)

    rows = []
    for name in sorted(nets):
        d = nets[name]
        L = mst_length(d["pads"])
        refs = d["refs"]
        has_L = any(re.match(r"^L\d", r) for r in refs)
        row = {"net": name, "class": "Default", "router": "freerouting", "reason": "",
               "width": "", "gap": "", "clearance": "", "skew_max": "", "length_max": "", "via_max": "",
               "pads": len(d["pads"]), "ratsnest_mm": f"{L:.1f}", "refs": " ".join(sorted(refs))}
        partner = pair_partner(name, names)
        if GND_RE.search(name):
            row.update({"class": "GND", "router": "plane", "reason": "земля: сплошной слой или полигон, переходные к выводам ставит Codex у развязки, остальное Freerouting"})
        elif SW_NET_RE.search(name) or (has_L and any(SW_PIN_RE.match(x) for x in d["pins"])):
            row.update({"class": "PWR_SW", "router": "manual", "reason": "узел переключения DC-DC: минимальная площадь, широкая короткая связь"})
        elif USB_RE.search(name) and (partner or name.endswith(("+", "-"))):
            row.update({"class": "HS_DIFF_USB", "router": "manual", "reason": "USB 2.0, дифпара 90 Ом",
                        "width": usb_w, "gap": usb_s, "skew_max": 1.27, "via_max": 4})
        elif partner and ETH_RE.search(name):
            row.update({"class": "HS_DIFF_ETH", "router": "manual", "reason": "Ethernet MDI, дифпара 100 Ом",
                        "width": eth_w, "gap": eth_s, "skew_max": 1.27, "via_max": 0, "length_max": 50.8})
        elif partner and AN_RE.search(name):
            row.update({"class": "AN_SENS", "router": "manual",
                        "reason": "аналоговая дифференциальная пара: симметрия по длине и окружению, охранное кольцо, без требований к импедансу"})
        elif partner:
            row.update({"class": "HS_DIFF", "router": "manual", "reason": "дифпара по суффиксу имени: уточнить интерфейс и импеданс",
                        "width": eth_w, "gap": eth_s, "skew_max": 0.13})
        elif RF_RE.search(name):
            row.update({"class": "RF_50", "router": "manual", "reason": "ВЧ тракт 50 Ом", "width": se_w, "via_max": 0})
        elif RMII_RE.search(name):
            row.update({"class": "MATCH_RMII", "router": "manual", "reason": "группа RMII/MDIO: выравнивание длин, длина < 152 мм",
                        "length_max": 152.4})
        elif re.search(r"SCK|SPI.*CLK|I2C|SCL", name, re.I):
            row.update({"reason": "тактовый SPI или I2C: при частоте выше ~10 МГц или длине > l_кр перевести в HS_CLK"})
        elif CLK_RE.search(name):
            row.update({"class": "HS_CLK", "router": "manual", "reason": "тактовый сигнал или кварц: кратко, без переходных, 3W"})
            if re.search(r"XTAL|XIN|XOUT|OSC|HSE|LSE|XI$|XO$", name, re.I):
                row.update({"via_max": 0, "length_max": 10})
        elif AN_RE.search(name):
            row.update({"class": "AN_SENS", "router": "manual", "reason": "чувствительный аналог: симметрия, охранное кольцо, вдали от цифры"})
        elif PWR_RE.search(name):
            row.update({"class": "PWR", "router": "manual", "reason": "питание: полигон или ширина по току (уточнить ток)"})
        elif L > lcrit:
            row.update({"class": "Default", "router": "freerouting",
                        "reason": f"проверить: воздушная связь {L:.0f} мм > l_кр {lcrit:.0f} мм при t_r {a.tr} нс"})
        else:
            row["reason"] = "медленный или короткий сигнал"
        rows.append(row)

    cols = ["net", "class", "router", "reason", "width", "gap", "clearance", "skew_max",
            "length_max", "via_max", "pads", "ratsnest_mm", "refs"]
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    by = {}
    for r in rows:
        by.setdefault((r["class"], r["router"]), 0)
        by[(r["class"], r["router"])] += 1
    print(f"l_кр = {lcrit:.0f} мм при t_r = {a.tr} нс. План: {a.out}")
    for (c, who), n in sorted(by.items()):
        print(f"  {c:12s} {who:12s} {n}")


if __name__ == "__main__":
    main()
