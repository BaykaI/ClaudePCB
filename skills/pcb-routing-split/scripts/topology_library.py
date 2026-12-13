#!/usr/bin/env python3
"""Локальные рекомендации и сравнение фрагментов по снимкам платы. Python 3.10+.

search ADS1299
capture before.json --ref U1 --recipe ads1299 --radius 12 --out sample.json
compare sample.json after.json --out delta.json

Фрагмент сохраняется без абсолютных координат. Перенос всего узла не влияет
на результат. Включаются оси прямых дорожек в квадрате ±radius, площадки и
переходные по центрам. Заливки, апертуры и пути возврата проверяются отдельно.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path


LIBRARY = Path(__file__).resolve().parents[1] / "templates" / "topologies.json"
STATUS = "Справочный образец. Требуются проверка проекта, документации компонентов и правил изготовителя."


def read(path):
    raw = Path(path).read_bytes()
    return json.loads(raw.decode("utf-8-sig")), hashlib.sha256(raw).hexdigest()


def search(query="", library=LIBRARY):
    """Формат своей библиотеки аналогичен templates/topologies.json."""
    rows, _ = read(library)
    if not isinstance(rows, list):
        raise ValueError("Нужен массив описаний топологий")
    found, ids = [], set()
    for r in rows:
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip()
                                              for k in ("id", "name", "source")):
            raise ValueError("Укажите id, название и источник каждой топологии")
        if r["id"] in ids:
            raise ValueError("Повтор id " + r["id"])
        ids.add(r["id"])
        for field in ("tags", "placement", "routing", "manual"):
            if not isinstance(r.get(field), list) or not r[field] or not all(
                    isinstance(x, str) and x.strip() for x in r[field]):
                raise ValueError(f"{r['id']} — проверьте поле {field}")
        text = " ".join([r["id"], r["name"], *r["tags"]]).casefold()
        if all(s in text for s in query.casefold().split()):
            found.append(r)
    return found


def _clip(a, b, radius):
    lo, hi = 0., 1.
    for x, y in zip(a, b):
        if x == y:
            if abs(x) > radius:
                return None
        else:
            t, u = (-radius - x) / (y - x), (radius - x) / (y - x)
            lo, hi = max(lo, min(t, u)), min(hi, max(t, u))
    if lo >= hi:
        return None
    return sorted([[round(x + (y - x) * t, 6) for x, y in zip(a, b)] for t in (lo, hi)])


def capture(board, ref, recipe, radius, source_sha256):
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError("Задайте положительный полуразмер в мм")
    for key in ("parts", "pads", "tracks", "vias"):
        if not isinstance(board.get(key), list):
            raise ValueError("В снимке отсутствует массив " + key)
    matches = [p for p in board["parts"] if p["ref"] == ref]
    if len(matches) != 1:
        raise ValueError(f"В снимке найдено {len(matches)} компонентов с обозначением {ref}")
    part = matches[0]
    anchor = {k: part[k] for k in ("ref", "value", "footprint", "side", "angle")}

    def local(pt):
        if len(pt) != 2 or len(part["at"]) != 2 or not all(map(math.isfinite, [*pt, *part["at"]])):
            raise ValueError("Неверные координаты")
        return [round(x - y, 6) for x, y in zip(pt, part["at"])]

    geometry = {"pads": [], "vias": [], "tracks": []}
    for kind in ("pads", "vias"):
        for row in board[kind]:
            at = local(row["at"])
            if max(map(abs, at)) > radius:
                continue
            fields = ("net", "ref", "num", "size", "angle", "shape") if kind == "pads" else ("net", "diameter")
            item = {k: row[k] for k in fields}
            item["at"] = at
            if kind == "pads":
                item["layers"] = sorted(row["layers"])
            geometry[kind].append(item)
    skipped_arcs = 0
    for tr in board["tracks"]:
        # По хорде нельзя определить ни пересечение окна, ни длину дуги.
        if tr.get("mid") is not None or tr.get("arc") or tr.get("kind") == "arc":
            skipped_arcs += 1
            continue
        line = _clip(local(tr["a"]), local(tr["b"]), radius)
        if line and line[0] != line[1]:
            geometry["tracks"].append(dict(net=tr["net"], layer=tr["layer"], width=tr["width"],
                                           a=line[0], b=line[1]))
    for rows in geometry.values():
        rows.sort(key=lambda t: json.dumps(t, sort_keys=True))
    return dict(schema="topology-sample-v1", status=STATUS, source_sha256=source_sha256,
                frame="мм от центра компонента, Y вниз, квадрат ±radius_mm", anchor=anchor,
                radius_mm=radius, recipe=recipe, geometry=geometry, skipped_board_arcs=skipped_arcs,
                scope="Учитываются только прямые отрезки. Пропущенные дуги подсчитаны по всей плате.")


def _nets(geometry):
    data = defaultdict(lambda: {"pads": 0, "vias": 0, "length_mm": {}})
    for kind in ("pads", "vias"):
        for p in geometry[kind]:
            data[p["net"]][kind] += 1
    for t in geometry["tracks"]:
        d = data[t["net"]]["length_mm"]
        d[t["layer"]] = d.get(t["layer"], 0) + math.dist(t["a"], t["b"])
    return data


def compare(sample, board, source_sha256, ref=None):
    if sample.get("schema") != "topology-sample-v1":
        raise ValueError("Нужен фрагмент, полученный командой capture")
    original = sample["anchor"]
    current = capture(board, ref or original["ref"], sample["recipe"], sample["radius_mm"], source_sha256)
    for key in ("footprint", "side", "angle", "value"):
        if original[key] != current["anchor"][key]:
            raise ValueError(f"У опорного компонента отличается {key}. Автосопоставление остановлено")
    old, new = sample["geometry"], current["geometry"]
    changes = {}
    for kind in ("pads", "tracks", "vias"):
        a, b = [Counter(json.dumps(row, sort_keys=True) for row in g[kind]) for g in (old, new)]
        changes[kind] = {"added": sum((b - a).values()), "removed": sum((a - b).values())}
    left, right = _nets(old), _nets(new)
    nets = {}
    for net in sorted(left.keys() | right.keys()):
        u, v = left[net], right[net]
        a, b = u["length_mm"], v["length_mm"]
        nets[net] = {"pads": v["pads"] - u["pads"], "vias": v["vias"] - u["vias"],
                     "length_mm": {layer: round(b.get(layer, 0) - a.get(layer, 0), 6)
                                   for layer in sorted(a.keys() | b.keys())}}
    return dict(schema="topology-delta-v1", status=STATUS, recipe_id=sample["recipe"]["id"],
                before_sha256=sample["source_sha256"], after_sha256=source_sha256,
                before_anchor=original, after_anchor=current["anchor"], radius_mm=sample["radius_mm"],
                changes=changes, delta_by_net=nets,
                skipped_board_arcs={"before": sample.get("skipped_board_arcs"), "after": current["skipped_board_arcs"]},
                scope="Сопоставление по обозначениям и именам цепей. Изменения в квадрате, без полигонов и дуг."
                      " Пропущенные дуги подсчитаны по всей плате."
                      " Изменение разбивки дорожки на отрезки также считается изменением.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cmds = parser.add_subparsers(dest="command", required=True)
    find = cmds.add_parser("search")
    find.add_argument("query", nargs="?", default="")
    save = cmds.add_parser("capture")
    save.add_argument("snapshot", type=Path)
    save.add_argument("--ref", required=True)
    save.add_argument("--recipe", required=True)
    save.add_argument("--radius", type=float, default=12)
    diff = cmds.add_parser("compare")
    diff.add_argument("sample", type=Path)
    diff.add_argument("snapshot", type=Path)
    diff.add_argument("--ref")
    for command in (find, save):
        command.add_argument("--library", type=Path, default=LIBRARY)
    for command in (find, save, diff):
        command.add_argument("--out", type=Path, required=command is save)
    args = parser.parse_args(argv)
    try:
        if args.command == "search":
            result = dict(status=STATUS, recipes=search(args.query, args.library))
        else:
            board, sha = read(args.snapshot)
            if args.command == "capture":
                recipes = {r["id"]: r for r in search(library=args.library)}
                if args.recipe not in recipes:
                    raise ValueError("Неизвестная топология " + args.recipe)
                result = capture(board, args.ref, recipes[args.recipe], args.radius, sha)
            else:
                result = compare(read(args.sample)[0], board, sha, args.ref)
        text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(text + "\n")
        else:
            print(text)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
