"""Осторожное перемещение обозначений в памяти KiCad 10.

Вызывать propose(board) только по запросу на копии. Запись файла, проверку
DRC и решение о принятии изменений выполняет вызывающая программа.
"""
from dataclasses import dataclass

import pcbnew as k


@dataclass
class _Obstacle:
    box: tuple
    # Только физическое пересечение с рисунком маркировки или открытой
    # площадкой служит основанием для правки. Остальные объекты лишь запретны.
    shape: object = None
    expansion: int = 0


def _bounds(box, gap=0):
    return (box.GetLeft() - gap, box.GetTop() - gap,
            box.GetRight() + gap, box.GetBottom() + gap)


def _overlap(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def _sites(body, label, gap):
    """Центры на четырёх сторонах корпуса, начиная с ближайшего места."""
    l, t, r, b = body
    x, y, x1, y1 = label
    half_w, half_h = (x1-x)//2, (y1-y)//2
    cx, cy = x+half_w, y+half_h
    places = set()
    for extra in (0, k.FromMM(.5), k.FromMM(1.0)):
        dx = half_w + gap + extra
        dy = half_h + gap + extra
        for offset in (0, -1, 1, -2, 2):
            u = min(r, max(l, (l+r)//2 + k.FromMM(offset * .5)))
            v = min(b, max(t, (t+b)//2 + k.FromMM(offset * .5)))
            places.update(((u, t-dy), (u, b+dy), (l-dx, v), (r+dx, v)))
    return sorted(((u-cx, v-cy) for u, v in places),
                  key=lambda p: (p[0]**2 + p[1]**2, p))


def _side(board, parts, layer, mask, copper):
    obstacles = []
    movable = []

    def graphic(item):
        if not item.IsOnLayer(layer) and not item.IsOnLayer(mask):
            return
        if hasattr(item, "IsVisible") and not item.IsVisible():
            return
        active = item.IsOnLayer(layer)
        shape = item.GetEffectiveShape(layer) if active else None
        obstacles.append(_Obstacle(_bounds(item.GetBoundingBox()), shape))

    for item in board.GetDrawings():
        graphic(item)
    for zone in board.Zones():
        if zone.IsOnLayer(layer) or zone.IsOnLayer(mask):
            obstacles.append(_Obstacle(_bounds(zone.GetBoundingBox())))
    for track in board.GetTracks():
        if track.GetClass() == "PCB_VIA" and track.IsOnLayer(copper):
            obstacles.append(_Obstacle(_bounds(track.GetEffectiveShape(copper).BBox())))
    for fp in parts:
        body = _bounds(fp.GetBoundingBox(False, False))
        if fp.GetLayer() == copper:
            obstacles.append(_Obstacle(body))
        for item in fp.GraphicalItems():
            graphic(item)
        for pad in fp.Pads():
            if pad.IsOnLayer(mask):
                margin = pad.GetSolderMaskExpansion(mask)
                # При отрицательном расширении полная площадка больше
                # вскрытия. Блокируем её, но не используем как причину правки.
                shape = pad.GetEffectiveShape(copper) if margin >= 0 else None
                obstacles.append(_Obstacle(_bounds(pad.GetBoundingBox(), max(margin, 0)),
                                           shape, max(margin, 0)))
            elif pad.GetDrillSize().x or pad.GetDrillSize().y:
                obstacles.append(_Obstacle(_bounds(pad.GetBoundingBox())))
        ref = fp.Reference()
        for field in fp.GetFields():
            if not field.IsVisible() or field.GetLayer() != layer:
                continue
            graphic(field)
            if (int(field.this) == int(ref.this) and not fp.IsLocked() and not ref.IsLocked()
                    and fp.GetLayer() == copper and fp.GetReference().strip()):
                movable.append((fp, ref, body, obstacles[-1]))
    return obstacles, movable


def _safe(box, outline, edges, obstacles, own):
    x, y, right, bottom = box
    if not all(outline.Contains(k.VECTOR2I(a, b))
               for a, b in ((x, y), (x, bottom), (right, y), (right, bottom))):
        return False
    if any(item is not own and _overlap(box, item.box) for item in obstacles):
        return False
    area = k.SHAPE_RECT(x, y, right-x, bottom-y)
    return not any(edge.Collide(area, 0) for edge in edges)


def propose(board):
    """Сместить только видимые свободные поля Reference с явными пересечениями."""
    outline = k.SHAPE_POLY_SET()
    if not board.GetBoardPolygonOutlines(outline, False) or not outline.OutlineCount():
        return []
    parts = sorted(board.GetFootprints(), key=lambda fp: fp.GetReference())
    drawings = list(board.GetDrawings()) + [a for fp in parts for a in fp.GraphicalItems()]
    edges = [item.GetEffectiveShape(k.Edge_Cuts) for item in drawings
             if item.GetLayer() == k.Edge_Cuts]
    gap = max(k.FromMM(.2), board.GetDesignSettings().m_SilkClearance)
    moves = []
    for layer, mask, copper, name in ((k.F_SilkS, k.F_Mask, k.F_Cu, "F.SilkS"),
                                       (k.B_SilkS, k.B_Mask, k.B_Cu, "B.SilkS")):
        obstacles, refs = _side(board, parts, layer, mask, copper)
        for fp, ref, body, own in refs:
            if not any(o is not own and o.shape is not None and _overlap(o.box, own.box)
                       and own.shape.Collide(o.shape, o.expansion) for o in obstacles):
                continue
            before = ref.GetPosition()
            left, top, right, bottom = own.box
            for dx, dy in _sites(body, own.box, gap + k.FromMM(.1)):
                candidate = (left+dx-gap, top+dy-gap, right+dx+gap, bottom+dy+gap)
                if not _safe(candidate, outline, edges, obstacles, own):
                    continue
                after = k.VECTOR2I(before.x + dx, before.y + dy)
                ref.SetPosition(after)
                own.box = _bounds(ref.GetBoundingBox())
                own.shape = ref.GetEffectiveShape(layer)
                moves.append({"ref": fp.GetReference(), "before": list(k.ToMM(before)),
                              "after": list(k.ToMM(after)), "layer": name})
                break
    return moves
