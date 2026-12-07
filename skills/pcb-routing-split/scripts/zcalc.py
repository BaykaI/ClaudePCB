#!/usr/bin/env python3
"""Оценка импеданса микрополосковых линий и ширины дорожки по току.

Модели:
  - одиночный микрополосок: Хаммерстад–Дженсен с поправкой на толщину меди;
  - дифференциальная пара (боковая связь): Zdiff = 2*Z0*(1 - 0.48*exp(-0.96*s/h));
  - ширина по току: формула IPC-2221 (I = k * dT^0.44 * A^0.725, A в mil^2).

Без маски модель даёт завышенный импеданс. Поправочные коэффициенты
откалиброваны по таблице Резонита для типовой 4-слойной сборки
(внешний слой над L2, препрег 2116). Точность оценки несколько ом:
перед заказом проверить в калькуляторе KiCad или полевом решателе.

Примеры:
  python3 zcalc.py z0 --w 0.18 --h 0.115 --er 4.2 --foil 18
  python3 zcalc.py zdiff --w 0.125 --s 0.2 --h 0.115 --er 4.2 --foil 18
  python3 zcalc.py solve-diff --target 100 --h 0.115 --er 4.2 --foil 18 --wmin 0.125 --smin 0.125
  python3 zcalc.py solve-se --target 50 --h 0.115 --er 4.2 --foil 18 --wmin 0.125
  python3 zcalc.py current --amps 2 --foil 35 --dt 10
  python3 zcalc.py calibrate
"""
import argparse
import math

PLATING_MM = 0.025  # гальваническая медь на внешних слоях, мм

# Точки калибровки: данные Резонита (типовые сборки, внешний слой над L2).
# (тип, w, s, h, er, фольга мкм, целевое Z)
REZONIT_POINTS = [
    ("se", 0.180, None, 0.115, 4.2, 18, 50.0),   # TG150, 18 мкм
    ("se", 0.180, None, 0.115, 4.2, 35, 50.0),   # TG150, 35 мкм
    ("diff", 0.100, 0.115, 0.115, 4.2, 18, 100.0),  # TG150, 18 мкм
    ("diff", 0.150, 0.300, 0.115, 4.2, 35, 100.0),  # TG150, 35 мкм
]


def z0_raw(w, h, t, er):
    """Хаммерстад–Дженсен, микрополосок без маски. Размеры в мм."""
    if t > 0:
        coth = 1.0 / math.tanh(math.sqrt(6.517 * w / h))
        dw = t / math.pi * math.log(1 + 4 * math.e / (t / h * coth ** 2))
        dwr = 0.5 * (1 + 1 / math.cosh(math.sqrt(er - 1))) * dw
        w1, wr = w + dw, w + dwr
    else:
        w1 = wr = w

    def zfree(u):
        f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
        return 60 * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))

    def eeff(u):
        a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 \
            + math.log(1 + (u / 18.1) ** 3) / 18.7
        b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
        return (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)

    ur = wr / h
    return zfree(ur) / math.sqrt(eeff(ur)), eeff(ur)


def zdiff_raw(w, s, h, t, er):
    z, _ = z0_raw(w, h, t, er)
    return 2 * z * (1 - 0.48 * math.exp(-0.96 * s / h))


def t_of(foil_um):
    return foil_um / 1000.0 + PLATING_MM


def calibration():
    ks_se, ks_diff = [], []
    for kind, w, s, h, er, foil, target in REZONIT_POINTS:
        t = t_of(foil)
        if kind == "se":
            ks_se.append(target / z0_raw(w, h, t, er)[0])
        else:
            ks_diff.append(target / zdiff_raw(w, s, h, t, er))
    return sum(ks_se) / len(ks_se), sum(ks_diff) / len(ks_diff), ks_se, ks_diff


K_SE, K_DIFF, _, _ = calibration()


def z0(w, h, foil, er, corrected=True):
    z = z0_raw(w, h, t_of(foil), er)[0]
    return z * K_SE if corrected else z


def zdiff(w, s, h, foil, er, corrected=True):
    z = zdiff_raw(w, s, h, t_of(foil), er)
    return z * K_DIFF if corrected else z


def solve_se(target, h, er, foil, wmin):
    best = None
    w = wmin
    while w <= 3.0:
        z = z0(w, h, foil, er)
        if best is None or abs(z - target) < abs(best[1] - target):
            best = (w, z)
        w = round(w + 0.005, 3)
    return best


def solve_diff(target, h, er, foil, wmin, smin, step=0.005):
    rows = []
    w = wmin
    while w <= wmin + 0.3:
        s = smin
        while s <= 1.0:
            z = zdiff(w, s, h, foil, er)
            rows.append((abs(z - target), w, s, z))
            s = round(s + step, 3)
        w = round(w + step, 3)
    # для каждой ширины берём лучший зазор, затем показываем самые узкие решения,
    # которые попадают в ±1 Ом; если таких нет — пять ближайших
    best_per_w = {}
    for err, w, s, z in rows:
        if w not in best_per_w or err < best_per_w[w][0]:
            best_per_w[w] = (err, s, z)
    good = sorted((w, s, z) for w, (err, s, z) in best_per_w.items() if err <= 1.0)
    if good:
        return good[:5]
    near = sorted(best_per_w.items(), key=lambda kv: kv[1][0])[:5]
    return [(w, s, z) for w, (err, s, z) in near]


def width_for_current(amps, foil_um, dt=10.0, internal=False):
    """IPC-2221: минимальная ширина, мм. Внутренние слои вдвое консервативнее."""
    k = 0.024 if internal else 0.048
    area_mil2 = (amps / (k * dt ** 0.44)) ** (1 / 0.725)
    thick_um = foil_um + (0 if internal else PLATING_MM * 1000)
    thick_mil = thick_um / 25.4
    return area_mil2 / thick_mil * 0.0254


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("z0", "zdiff", "solve-se", "solve-diff"):
        q = sub.add_parser(name)
        q.add_argument("--h", type=float, default=0.115, help="диэлектрик до опорного слоя, мм")
        q.add_argument("--er", type=float, default=4.2)
        q.add_argument("--foil", type=int, default=18, help="фольга внешнего слоя, мкм")
        q.add_argument("--raw", action="store_true", help="без поправки на маску")
        if name in ("z0", "zdiff"):
            q.add_argument("--w", type=float, required=True)
        if name == "zdiff":
            q.add_argument("--s", type=float, required=True)
        if name.startswith("solve"):
            q.add_argument("--target", type=float, required=True)
            q.add_argument("--wmin", type=float, default=0.125)
        if name == "solve-diff":
            q.add_argument("--smin", type=float, default=0.125)
    c = sub.add_parser("current")
    c.add_argument("--amps", type=float, required=True)
    c.add_argument("--foil", type=int, default=35)
    c.add_argument("--dt", type=float, default=10.0)
    sub.add_parser("calibrate")
    a = p.parse_args()

    if a.cmd == "z0":
        print(f"Z0 = {z0(a.w, a.h, a.foil, a.er, not a.raw):.1f} Ом")
    elif a.cmd == "zdiff":
        print(f"Zdiff = {zdiff(a.w, a.s, a.h, a.foil, a.er, not a.raw):.1f} Ом")
    elif a.cmd == "solve-se":
        w, z = solve_se(a.target, a.h, a.er, a.foil, a.wmin)
        print(f"W = {w:.3f} мм -> Z0 = {z:.1f} Ом")
    elif a.cmd == "solve-diff":
        for w, s, z in solve_diff(a.target, a.h, a.er, a.foil, a.wmin, a.smin):
            print(f"W = {w:.3f} мм, S = {s:.3f} мм -> Zdiff = {z:.1f} Ом")
    elif a.cmd == "current":
        we = width_for_current(a.amps, a.foil, a.dt, False)
        wi = width_for_current(a.amps, a.foil, a.dt, True)
        print(f"Внешний слой: {we:.2f} мм, внутренний: {wi:.2f} мм (IPC-2221, нагрев {a.dt:.0f} °C)")
    elif a.cmd == "calibrate":
        kse, kd, lse, ld = calibration()
        print(f"K_SE = {kse:.3f} (точки: {', '.join(f'{k:.3f}' for k in lse)})")
        print(f"K_DIFF = {kd:.3f} (точки: {', '.join(f'{k:.3f}' for k in ld)})")
        for kind, w, s, h, er, foil, target in REZONIT_POINTS:
            zz = z0(w, h, foil, er) if kind == "se" else zdiff(w, s, h, foil, er)
            print(f"  {kind:4s} w={w} s={s} фольга {foil}: модель {zz:.1f} Ом, Резонит {target:.0f} Ом")


if __name__ == "__main__":
    main()
