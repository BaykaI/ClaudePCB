"""Предложения по упрощению цепочек. Геометрия на целочисленной сетке KiCad, в нм."""
from collections import defaultdict
import math


def _nm(pt):
    return tuple(round(x*1e6) for x in pt)


def _mm(pt):
    return [x/1e6 for x in pt]


def _projection(pt, a, b):
    dx,dy = b[0]-a[0], b[1]-a[1]
    t = max(0, min(1, ((pt[0]-a[0])*dx + (pt[1]-a[1])*dy) / max(1, dx*dx+dy*dy)))
    return math.hypot(pt[0]-a[0]-t*dx, pt[1]-a[1]-t*dy), t


def _distance(pt, a, b):
    return _projection(pt, a, b)[0]


def _shift(old, new):
    """Верхняя граница смещения при монотонном движении по двум ломаным."""
    # Проверяем также новую вершину, иначе угол может выйти за допуск,
    # хотя каждая старая вершина находится рядом с новым отрезком.
    matches = []
    for path, other in ((old, new), (new, old)):
        for i, p in enumerate(path):
            dist, j = min((d, k + t) for k, (a, b) in enumerate(zip(other, other[1:]))
                          for d, t in [_projection(p, a, b)])
            matches.append((i, j, dist) if path is old else (j, i, dist))
    # Между соседними парами обе траектории прямые. Максимум расстояния
    # при линейном обходе будет на конце. Развороты требуют ручной проверки.
    matches.sort()
    if any(a[1] > b[1] for a, b in zip(matches, matches[1:])):
        return math.inf
    return max(pair[2] for pair in matches)


def _octilinear(a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    if not dx and not dy:
        return
    if not dx or not dy or abs(dx) == abs(dy):
        yield (a,b)
    else:
        d = min(abs(dx),abs(dy))
        sx,sy = d if dx>0 else -d, d if dy>0 else -d
        yield (a,(a[0]+sx,a[1]+sy),b)
        yield (a,(b[0]-sx,b[1]-sy),b)


def _length(pts):
    return sum(math.dist(a,b) for a,b in zip(pts,pts[1:]))


def _anchors(data, net, layer, width):
    # Консервативная описанная окружность вокруг каждой площадки.
    for p in data.get("pads", []) + data.get("vias", []):
        layers = p.get("layers", ["*.Cu"])
        if p["net"] == net and (layer in layers or "*.Cu" in layers):
            radius = p["diameter"] if "diameter" in p else math.hypot(*p["size"])
            yield _nm(p["at"]), (radius+width)*5e5


def _safe_path(nodes, new, contacts, edges, ids, width):
    # Сохраняем крайние точки цепочки. Не переносим ответвления, контакт с площадкой или via.
    for p, r in contacts:
        if any(math.dist(p,q) <= r for q in nodes[1:-1]):
            return False
        for path in (nodes, new):
            if min(math.dist(path[0],p), math.dist(path[-1],p)) > r:
                if any(_distance(p,a,b) <= r for a,b in zip(path,path[1:])):
                    return False
    for i,(p,q,w) in edges.items():
        if i in ids:
            continue
        r = (w+width)*5e5
        for path in (nodes,new):
            for a,b in zip(path,path[1:]):
                common = {a,b} & {p,q}
                if common:
                    if len(common)>1 or not common <= {nodes[0],nodes[-1]}:
                        return False
                    if path is new:
                        # Общий конец допускает контакт, но не обратный ход
                        # и не острый угол с оставшимся проводником.
                        tip = next(iter(common))
                        x = b if a == tip else a
                        y = q if p == tip else p
                        if sum((u-v)*(w-v) for u, v, w in zip(x, tip, y)) > 0:
                            return False
                    continue
                orient = lambda x,y,z: (y[0]-x[0])*(z[1]-x[1])-(y[1]-x[1])*(z[0]-x[0])
                if orient(a,b,p)*orient(a,b,q)<0 and orient(p,q,a)*orient(p,q,b)<0:
                    return False
                if min(_distance(p,a,b),_distance(q,a,b),_distance(a,p,q),_distance(b,p,q)) <= r:
                    return False
    return True


def proposals(data, allowed, max_shift=1.0, span=6):
    """Только явно разрешённые цепи. Для каждого пути максимум две формы замены."""
    groups = defaultdict(dict)
    eligible = set(allowed)
    if not math.isfinite(max_shift) or max_shift < 0:
        raise ValueError("Недопустимый предел смещения")
    for i,r in enumerate(data["tracks"]):
        if r["locked"] or r.get("mid") is not None or r["width"] <= 0:
            eligible.discard(r["net"])
        if r["net"] in eligible:
            groups[r["net"],r["layer"]][i] = (_nm(r["a"]),_nm(r["b"]),r["width"])
    ideas = []
    for (net,layer), edges in sorted(groups.items()):
        if not net or net not in eligible:
            continue
        adj = defaultdict(list)
        for i,(a,b,w) in edges.items():
            adj[a].append((i,b,w))
            adj[b].append((i,a,w))
        for start in sorted(adj):
            for first,end,width in adj[start]:
                ids,pts = [first],[start,end]
                contacts = list(_anchors(data,net,layer,width))
                while len(adj[pts[-1]]) == 2 and len(ids) < span:
                    options = [e for e in adj[pts[-1]] if e[0] != ids[-1]]
                    if len(options) != 1:
                        break
                    i,nxt,w = options[0]
                    if w != width or nxt in pts:
                        break
                    pts.append(nxt)
                    ids.append(i)
                    if start >= nxt:
                        continue
                    oldlen = _length(pts)
                    for new in _octilinear(start,nxt):
                        if len(new) >= len(pts) or _length(new) > oldlen + .1:
                            continue
                        delta = _shift(pts, new)
                        if delta > max_shift*1e6:
                            continue
                        if not _safe_path(pts,new,contacts,edges,ids,width):
                            continue
                        ideas.append(dict(net=net, layer=layer, width=width,
                            before=list(map(_mm,pts)), after=list(map(_mm,new)),
                            saved_mm=round((oldlen-_length(new))/1e6,6), removed=len(pts)-len(new),
                            displacement_mm=round(delta/1e6,6)))
    return sorted(ideas,key=lambda a:(-a["removed"],-a["saved_mm"],a["displacement_mm"],a["net"]))


def apply(board, change):
    """Поиск по геометрии, без зависимости от порядка перечисления в KiCad."""
    import pcbnew as k
    old,new = [list(map(_nm,change[key])) for key in ("before","after")]
    if (not 2 <= len(new) < len(old) or len(set(old)) != len(old)
            or new[0] != old[0] or new[-1] != old[-1]
            or tuple(new) not in _octilinear(old[0],old[-1])
            or _length(new) > _length(old) + .1):
        raise ValueError("Некорректная замена цепочки дорожек")
    found = defaultdict(list)
    for t in board.GetTracks():
        if t.GetNetname() != change["net"] or t.GetClass() == "PCB_VIA":
            continue
        if t.GetClass() != "PCB_TRACK" or t.IsLocked():
            raise ValueError("В цепи есть дуга или заблокированный участок")
        if board.GetLayerName(t.GetLayer()) != change["layer"] or t.GetWidth() != round(change["width"]*1e6):
            continue
        a,b = t.GetStart(),t.GetEnd()
        found[tuple(sorted(((a.x,a.y),(b.x,b.y))))].append(t)
    todo = []
    for a,b in zip(old,old[1:]):
        items = found[tuple(sorted((a,b)))]
        if len(items) != 1:
            raise ValueError("Исходный участок изменён или неоднозначен")
        todo.append(items[0])
    for t,a,b in zip(todo,new,new[1:]):
        t.SetStart(k.VECTOR2I(*a))
        t.SetEnd(k.VECTOR2I(*b))
    for t in todo[len(new)-1:]:
        # Delete освобождает C++ объект в KiCad. Remove оставляет его оболочке SWIG.
        board.Delete(t)
