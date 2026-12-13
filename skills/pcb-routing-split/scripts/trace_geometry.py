"""Проверка геометрии осей прямых дорожек по снимку KiCad.

Координаты снимка в мм, Y вниз. Для каждой цепи и слоя строится граф
с разбиением и в середине отрезков. Углы внутри собственной площадки
или переходного исключаются. Межсетевые зазоры и дуги проверяет DRC.
"""
from collections import defaultdict
from itertools import chain
import math


_NM = 1_000_000


def _nm(point):
    return tuple(round(x * _NM) for x in point)


def _mm(point):
    return [x / _NM for x in point]


def _diff(a, b):
    return a[0] - b[0], a[1] - b[1]


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _angle(a, b):
    return math.degrees(math.atan2(_cross(a, b), a[0] * b[0] + a[1] * b[1]))


def _masks(board):
    """Индексируем площадки по цепи и пространственным ячейкам 2×2 мм."""
    index = defaultdict(list)
    for pad in chain(board.get("pads", []), board.get("vias", [])):
        if "diameter" in pad:
            w = h = pad["diameter"]
            radius = w / 2
        else:
            w, h = pad["size"]
            shape = pad.get("shape", "rect")
            if shape in ("circle", "oval"):
                radius = min(w, h) / 2
            elif shape == "roundrect":
                # Если радиус не выгружен, исключаем лишь гарантированную внутреннюю область.
                radius = min(pad.get("radius", min(w, h) / 2), min(w, h) / 2)
            elif shape == "rect":
                radius = 0.0
            else:
                continue
        x, y = pad["at"]
        extent = math.hypot(w, h) / 2
        angle = math.radians(pad.get("angle", 0))
        data = (pad.get("layers", ["*.Cu"]), x, y, math.cos(angle), math.sin(angle),
                w / 2 - radius, h / 2 - radius, radius)
        for i in range(math.floor((x - extent) / 2), math.floor((x + extent) / 2) + 1):
            for j in range(math.floor((y - extent) / 2), math.floor((y + extent) / 2) + 1):
                index[pad["net"], i, j].append(data)

    def covered(net, layer, point):
        x, y = _mm(point)
        for layers, cx, cy, c, s, half_x, half_y, r in index.get((net, math.floor(x / 2), math.floor(y / 2)), ()):
            if layer not in layers and "*.Cu" not in layers:
                continue
            # Поворот KiCad положителен против часовой стрелки при Y вниз.
            dx, dy = x - cx, y - cy
            u = max(0, abs(dx * c - dy * s) - half_x)
            v = max(0, abs(dx * s + dy * c) - half_y)
            if u * u + v * v <= (r + 1e-7) ** 2:
                return True
        return False

    return covered


def _pairs(edges):
    """Сканирование вдоль меньшей суммарной проекции, затем отсев по второй оси."""
    axis = min((0, 1), key=lambda k: sum(abs(b[k] - a[k]) for a, b, _ in edges))
    boxes = []
    for i, (a, b, _) in enumerate(edges):
        lo, hi = sorted((a[axis], b[axis]))
        low, high = sorted((a[1 - axis], b[1 - axis]))
        boxes.append((lo, hi, low, high, i))
    active = []
    for lo, hi, low, high, i in sorted(boxes):
        active = [entry for entry in active if entry[0] >= lo]
        for _, u, v, j in active:
            if v >= low and u <= high:
                yield i, j
        active.append((hi, low, high, i))


def _graph(edges, emit):
    cuts = [{a, b} for a, b, _ in edges]
    crosses = set()
    for i, j in _pairs(edges):
        a, b, _ = edges[i]
        c, d, _ = edges[j]
        ab, cd, ac = _diff(b, a), _diff(d, c), _diff(c, a)
        den = _cross(ab, cd)
        if not den:
            if _cross(ab, ac):
                continue
            # Концы каждого отрезка упорядочены лексикографически.
            start, end = max(a, c), min(b, d)
            if start >= end:
                continue
            cuts[i].update((start, end))
            cuts[j].update((start, end))
            mid = tuple(round((x + y) / 2) for x, y in zip(start, end))
            back = (a == c) != (b == d)
            title = "Обратный ход" if back else "Перекрытие отрезков"
            length = f"{math.dist(start, end) / _NM:.4f}".replace(".", ",")
            for point in (mid, start, end):
                if emit("backtrack" if back else "overlap", point, f"{title} на {length} мм"):
                    break
            continue
        t, u = _cross(ac, cd), _cross(ac, ab)
        if den < 0:
            den, t, u = -den, -t, -u
        if not (0 <= t <= den and 0 <= u <= den):
            continue
        p = tuple(x + round(delta * t / den) for x, delta in zip(a, ab))
        cuts[i].add(p)
        cuts[j].add(p)
        if 0 < t < den and 0 < u < den:
            crosses.add(p)
    adj = defaultdict(dict)
    for points, (_, _, width) in zip(cuts, edges):
        points = sorted(points)
        for p, q in zip(points, points[1:]):
            adj[p][q] = adj[q][p] = max(width, adj[p].get(q, 0.0))
    return adj, crosses


def _stairs(adj, bends, emit):
    """Два и более соседних коротких звена с переменой направления поворота."""
    short = defaultdict(set)
    for p in bends:
        for q, width in adj[p].items():
            if q in bends and math.dist(p, q) <= _NM * min(1.5, max(0.6, 4 * width)):
                short[p].add(q)
    visited = set()
    for seed in sorted(short):
        if seed in visited:
            continue
        component, todo = set(), [seed]
        while todo:
            p = todo.pop()
            if p not in component:
                component.add(p)
                todo.extend(short[p] - component)
        visited.update(component)
        if len(component) < 3:
            continue
        # Один обычный скос между перпендикулярными участками сюда не попадает.
        for p in sorted(component):
            found = False
            for q in sorted(short[p]):
                left = next(k for k in adj[p] if k != q)
                right = next(k for k in adj[q] if k != p)
                pq = _diff(q, p)
                if _cross(_diff(p, left), pq) * _cross(pq, _diff(right, q)) < 0:
                    emit("staircase", p, "Короткая лесенка из поворотов 45°. Проверить возможность спрямления", "review")
                    found = True
                    break
            if found:
                break


def analyze(board, critical=()):
    """Вернуть список замечаний в мм. critical содержит имена цепей, а не классов."""
    groups = defaultdict(list)
    critical = set(critical)
    covered = _masks(board)
    for track in board["tracks"]:
        if track.get("arc") or track.get("kind") == "arc" or track.get("mid") is not None:
            continue
        a, b = sorted((_nm(track["a"]), _nm(track["b"])))
        if a != b:
            groups[track["net"], track["layer"]].append((a, b, track["width"]))
    result = {}
    for (net, layer), edges in groups.items():
        def emit(kind, point, message, severity="error"):
            if not covered(net, layer, point):
                key = net, layer, point, kind
                result[key] = dict(net=net, layer=layer, at=_mm(point), kind=kind,
                                   message=message, severity=severity)
                return True
            return False

        adj, crosses = _graph(edges, emit)
        bends = set()
        for p, neighbors in adj.items():
            degree = len(neighbors)
            if degree < 2 or covered(net, layer, p):
                continue
            rays = [_diff(q, p) for q in neighbors]
            if degree > 2:
                rays.sort(key=lambda v: math.atan2(v[1], v[0]))
            angle = min(abs(_angle(rays[i - 1], v)) for i, v in enumerate(rays))
            label = f"{angle:.1f}".replace(".", ",")
            if angle < 89.5:
                node = " в разветвлении" if degree > 2 else ""
                emit("acute_angle", p, f"Острый угол {label}°{node}")
            elif degree == 2 and net in critical and angle < 134.5:
                emit("critical_bend", p, f"Угол {label}° меньше 135° на критичной цепи")
            elif p in crosses:
                emit("intersection", p, "Пересечение внутри отрезков одной цепи. Проверить узел", "review")
            if degree == 2 and abs(angle - 135) <= 0.5:
                bends.add(p)
        _stairs(adj, bends, emit)
    return [result[key] for key in sorted(result)]
