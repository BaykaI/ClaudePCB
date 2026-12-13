"""Проверка и сравнение независимых вариантов платы в отдельном каталоге (KiCad 10)."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

import pcb_gallery
import trace_tidy


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def project(board):
    return [p for p in (board, board.with_suffix(".kicad_pro"), board.with_suffix(".kicad_dru")) if p.is_file()]


def hashes(board):
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in project(board)}


def duplicate(board, folder):
    folder.mkdir()
    for path in project(board):
        shutil.copyfile(path, folder / path.name)
    table = board.parent / "fp-lib-table"
    if table.is_file():
        shutil.copyfile(table, folder / table.name)
        for lib in board.parent.glob("*.pretty"):
            if lib.is_dir() and not lib.is_symlink():
                dest = folder / lib.name
                dest.mkdir()
                for fp in lib.glob("*.kicad_mod"):
                    if fp.is_file() and not fp.is_symlink():
                        shutil.copyfile(fp, dest / fp.name)
    return folder / board.name


def plan(path, critical):
    manual = set()
    classes = {s.strip() for s in critical.split(",") if s.strip()}
    if path:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream)
            if not {"net", "router"} <= set(rows.fieldnames or []):
                raise ValueError("Для плана нужны столбцы net и router")
            for row in rows:
                if row["router"].strip().lower() in ("manual", "claude"):
                    manual.add(row["net"].strip())
                    classes.update(s.strip() for s in (row.get("class") or "").split(",") if s.strip())
    return sorted(manual), sorted(classes)


def allowed(data, names, rules):
    active = (set(names) & set(data["nets"])) - {""}
    active.difference_update(data["critical"], rules.get("ground_nets", ["GND"]), rules.get("power_nets", []))
    for t in data["tracks"] + data["vias"]:
        if t["locked"] or set(t["classes"]) != {"Default"} or "mid" in t:
            active.discard(t["net"])
    return active


def run_worker(board, action, settings, change=None):
    work = board.parent
    write(work / "job.json", dict(settings, action=action, board=board.name, change=change))
    worker = Path(__file__).with_name("layout_worker.py")
    subprocess.run([sys.executable, "-B", "-X", "utf8", str(worker), str(work)], check=True, timeout=300)
    result = read(work / "result.json")
    (work / "result.json").unlink()
    (work / "job.json").unlink()
    return result


def audit(board, cli, settings):
    report = board.parent / "drc.json"
    subprocess.run([cli, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json",
                    "--severity-all", "--output", str(report), str(board)], check=True, timeout=600)
    drc = read(report)
    if drc["coordinate_units"] != "mm" or drc["kicad_version"] != settings["version"]:
        raise ValueError("Проверьте версию KiCad и единицы DRC")
    data = run_worker(board, "audit", settings)
    data["drc"] = entries = drc["violations"] + drc["unconnected_items"] + drc.get("schematic_parity", [])
    data["ignored"] = drc["ignored_checks"]
    data["summary"].update(errors=sum(v["severity"] == "error" for v in drc["violations"]),
                           warnings=sum(v["severity"] == "warning" for v in drc["violations"]),
                           unconnected=len(drc["unconnected_items"]),
                           stairs=sum(f["kind"] == "staircase" for f in data["findings"]))
    for v in entries:
        item = next((p for p in v.get("items", []) if "pos" in p), None)
        if item:
            data["findings"].append(dict(net="", layer="", kind="DRC " + v["type"],
                at=[item["pos"]["x"], item["pos"]["y"]], message=v["description"],
                severity="error" if v["severity"] == "error" else "review"))
    return data


def bag(items):
    return Counter(json.dumps(x, sort_keys=True, ensure_ascii=False) for x in items)


def edges(tracks):
    return Counter((t["net"], t["layer"], t["width"], tuple(sorted([tuple(t["a"]), tuple(t["b"])])),
                    tuple(t.get("mid", [])), t["locked"], tuple(sorted(t["classes"]))) for t in tracks)


def expected(before, changes):
    result = edges(before["tracks"])
    for change in (changes or []):
        for key, delta in (("before", -1), ("after", 1)):
            path = change[key]
            for a, b in zip(path, path[1:]):
                pair = tuple(sorted([tuple(a), tuple(b)]))
                result[change["net"], change["layer"], change["width"], pair, (), False, ("Default",)] += delta
    return result


def reject(a, b, change=None, silk=None):
    reasons = []
    summary = b["summary"]
    if summary["errors"] or summary["unconnected"]:
        reasons.append(f"DRC — ошибок {summary['errors']}, обрывов {summary['unconnected']}")
    if b["ignored"] or any(v["severity"] not in ("warning", "error") or v.get("excluded") for v in b["drc"]):
        reasons.append("Отключённые проверки или исключения DRC требуют просмотра")
    if bag(b["drc"]) - bag(a["drc"]):
        reasons.append("Новые замечания DRC")
    if bag(b["findings"]) - bag(a["findings"]):
        reasons.append("Новые замечания при проверке геометрии, расстановки или DRC")
    if any(b[key] != a[key] for key in ("layers", "bounds", "critical")) or any(
            bag(b[key]) != bag(a[key]) for key in ("parts", "pads", "vias")):
        reasons.append("Изменились слои, контур, состав, размещение, площадки или переходы")
    if edges(b["tracks"]) != expected(a, change):
        reasons.append("Изменения вне согласованного участка")
    if a["nets"].keys() != b["nets"].keys():
        reasons.append("Изменён состав цепей")
    for net in sorted(a["nets"].keys() & b["nets"].keys()):
        for metric in ("vias", "bends", "segments", "mm", "missing_mm", "unchecked_mm"):
            if b["nets"][net][metric] > a["nets"][net][metric] + 1e-5:
                reasons.append(f"{net} — вырос показатель {metric}")
    if not silk and summary["segments"] >= a["summary"]["segments"]:
        reasons.append("Нет упрощения")
    return reasons


def score(summary):
    return tuple(summary[k] for k in ("stairs", "bends", "vias", "length_mm", "segments", "missing_mm"))


def metric_csv(path, a, b):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=";")
        keys = ["mm", "segments", "vias", "bends", "missing_mm", "unchecked_mm"]
        writer.writerow(["net", "protected", "pads"] + [k + suffix for k in keys for suffix in ("_before", "_after")])
        for net, old in a["nets"].items():
            new = b["nets"][net]
            name = "'" + net if net.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) else net
            writer.writerow([name, int(net in a["critical"]), old["pads"]] +
                            [str(row[k]).replace(".", ",") for k in keys for row in (old, new)])


def report(out, info, a, b):
    def row(name, summary, outcome):
        s = summary
        return (f"| {name} | {s['errors']} / {s['warnings']} / {s['unconnected']} | {s['segments']} | "
                f"{s['bends']} | {s['vias']} | {s['length_mm']:.3f} | {s['missing_mm']:.3f} | "
                f"{s['unchecked_mm']:.3f} | {s['stairs']} | {outcome} |")

    best = info["selected"]
    lines = [f"# Проверка {info['board']} в KiCad {info['version']}", "",
             f"Для просмотра выбран [{best}]({best}/{quote(info['board'])}). Исходные файлы оставлены без изменений.",
             "", "[Сравнение участков](review.html) · [По цепям](nets.csv) · [Все результаты](compare.json)", "",
             "| Вариант | DRC ошибки / предупреждения / обрывы | Отрезки | Повороты | Переходы | Длина, мм | "
             "Вне GND, мм | Без оценки, мм | Лесенки | Результат |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---|",
             row("base", a["summary"], "Исходная копия")]
    for v in info["variants"]:
        name = v["name"]
        nets = ", ".join(t["net"] for t in v["changes"]) or "маркировка"
        label = f"[{name}]({name}/drc.json) {nets}"
        lines.append(row(label, v["summary"], "Отклонён" if v["reasons"] else "Прошёл проверки"))
    lines += ["", "## Подробности", "", f"Подходящих замен до DRC — {info['proposals']}. "
              f"Предложено переносов маркировки — {info['silk_moves']}.",
              f"Задано фиксированных позиций — {len(info['rules'].get('fixed', {}))}. "
              "Совместимость с корпусом требует проверки по механической модели.", ""]
    if a["ignored"] or a["drc"]:
        lines += ["Проверьте [исходный DRC](base/drc.json), включая исключения и отключённые проверки.", ""]
    if info["blocked"]:
        lines += ["Без изменений из-за ограничений или отсутствия цепи — " + ", ".join(info["blocked"]), ""]
    for v in info["variants"]:
        if v["name"] == best:
            for t in v["changes"]:
                lines.append(f"- {t['net']} {t['layer']} — длина уменьшилась на {t['saved_mm']:.3f} мм, "
                             f"удалено отрезков — {t['removed']}.")
            for m in v["silk"]:
                lines.append(f"- {m['ref']} {m['layer']} — перенос с {m['before']} на {m['after']}.")
        if v["reasons"]:
            lines.append(f"- {v['name']} — " + ". ".join(v["reasons"] + v["details"][:2]))
    lines += ["", "## Участки для просмотра", ""]
    for f in b["findings"]:
        x, y = f["at"]
        lines.append(f"- {f['net']} {f.get('layer') or ''} ({x:.3f}, {y:.3f}) — {f['message']}")
    lines += ["", "Длины указаны по осевым линиям без вертикальных участков переходов. "
              "Вне GND — оценка по точкам с шагом до 0,25 мм, включая вырезы у отверстий. "
              "Без оценки — дуги и участки без доступной соседней опорной заливки. "
              "Оценка не учитывает ток возврата через другие слои. "
              "Перед выпуском нужна проверка по схеме, правилам изготовителя и полному перечню check_layout.py."]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def process(args):
    board, out = args.board.resolve(), args.out.resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise ValueError("Нужен файл .kicad_pcb")
    if (args.allow_net or args.tidy_silk) and not board.with_suffix(".kicad_pro").is_file():
        raise ValueError("Для сравнения вариантов нужен одноимённый .kicad_pro")
    rules = read(args.rules) if args.rules else {}
    manual, critical = plan(args.plan, args.critical)
    cli = shutil.which("kicad-cli", path=str(Path(sys.executable).parent)) or shutil.which("kicad-cli")
    if not cli:
        raise ValueError("Нужен kicad-cli")
    version = subprocess.check_output([cli, "--version"], text=True).strip()
    if not version.startswith("10."):
        raise ValueError("Сравнение проверено на KiCad 10. Для других версий используйте check_layout.py")
    cfg = dict(version=version, rules=rules, manual=manual, critical=critical)
    out.mkdir(parents=True, exist_ok=False)
    initial = hashes(board)
    def check_rules(copy):
        state = hashes(copy)
        if any(state.get(key) != value for key, value in initial.items() if key != board.name):
            raise ValueError("Правила или параметры проекта изменились при проверке")

    base = duplicate(board, out / "base")
    original = audit(base, cli, cfg)
    check_rules(base)
    write(out / "before.json", original)
    eligible = allowed(original, args.allow_net, rules)
    ideas = trace_tidy.proposals(original, eligible)
    stairs = {f["net"] for f in original["findings"] if f["kind"] == "staircase"}
    ideas.sort(key=lambda t: t["net"] not in stairs)
    info = dict(cfg, board=board.name, source_sha256=initial, selected="base", proposals=len(ideas),
                baseline=original["summary"], variants=[], silk_moves=0, allowed=sorted(eligible),
                blocked=sorted(set(args.allow_net) - eligible))
    chosen = original
    accepted = {}

    def attempt(name, changes):
        with tempfile.TemporaryDirectory(dir=out) as tmp:
            trial(name, changes, Path(tmp) / name)

    def trial(name, changes, folder):
        nonlocal chosen
        print(name, [t["net"] for t in changes], flush=True)
        copy = duplicate(board, folder)
        silk = []
        if changes:
            run_worker(copy, "trace", cfg, changes)
        else:
            silk = run_worker(copy, "silk", cfg)
            info["silk_moves"] = len(silk)
            if not silk:
                return
        data = audit(copy, cli, cfg)
        check_rules(copy)
        reasons = reject(original, data, changes, silk)
        entry = dict(name=name, changes=changes, silk=silk, summary=data["summary"], reasons=reasons,
                     details=[v["description"] for v in data["drc"]], sha256=hashes(copy))
        info["variants"].append(entry)
        if reasons:
            (out / name).mkdir()
            shutil.copyfile(folder / "drc.json", out / name / "drc.json")
            return
        shutil.copytree(folder, out / name)
        if len(changes) == 1:
            net = changes[0]["net"]
            if net not in accepted or score(entry["summary"]) < score(accepted[net]["summary"]):
                accepted[net] = entry
        if info["selected"] == "base" or score(data["summary"]) < score(chosen["summary"]):
            chosen = data
            info["selected"] = name

    if args.tidy_silk:
        attempt("silk", [])
    for i, idea in enumerate(ideas[:args.variants], 1):
        attempt(f"v{i:02}", [idea])
    if len(accepted) > 1:
        attempt("combined", [v["changes"][0] for v in accepted.values()])
    if hashes(board) != initial:
        raise ValueError("Исходный проект изменился во время проверки. Повторите в новом каталоге")
    write(out / "after.json", chosen)
    write(out / "compare.json", info)
    metric_csv(out / "nets.csv", original, chosen)
    report(out, info, original, chosen)
    # Отметки изменённых мест добавляем только к галерее, отдельно от результатов проверки.
    markers = []
    for v in info["variants"]:
        if v["name"] == info["selected"]:
            for t in v["changes"]:
                markers.append(dict(net=t["net"], layer=t["layer"], at=t["before"][1], severity="info",
                    kind="Сравнить", message=f"Снято отрезков — {t['removed']}, сокращение на {t['saved_mm']:.3f} мм"))
    preview = dict(original, findings=markers + original["findings"])
    (out / "review.html").write_text(pcb_gallery.render(preview, chosen if chosen is not original else None),
                                     encoding="utf-8", newline="\n")
    print(f"Выбран {info['selected']} — {out / 'report.md'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="Новый каталог результатов")
    parser.add_argument("--rules", type=Path, help="JSON с ограничениями расстановки")
    parser.add_argument("--critical", default="", help="Защищённые классы через запятую")
    parser.add_argument("--plan", type=Path, help="План трассировки в CSV")
    parser.add_argument("--allow-net", action="append", default=[], help="Явно разрешённая обычная цепь")
    parser.add_argument("--variants", type=int, default=4, help="Предел числа отдельных вариантов трассы")
    parser.add_argument("--tidy-silk", action="store_true", help="Отдельный вариант с переносом маркировки")
    args = parser.parse_args()
    if args.variants < 0:
        parser.error("Число вариантов должно быть неотрицательным")
    try:
        process(args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
