"""Одна загрузка платы на процесс. У SWIG в KiCad 10 повторный LoadBoard нестабилен."""
import json
from pathlib import Path
import sys

import pcbnew as k
import board_snapshot
import placement_checks
import trace_geometry
import trace_tidy


def run(path, config):
    if k.Version() != config["version"]:
        raise RuntimeError("Разные версии pcbnew и kicad-cli")
    board = k.LoadBoard(str(path))
    if not board or not hasattr(board, "GetTracks"):
        raise ValueError(f"Не удалось загрузить {path.name}")
    action = config["action"]
    if action == "audit":
        data = board_snapshot.capture(board)
        rules = config["rules"]
        board_snapshot.measure(board, data, rules.get("ground_nets", ["GND"]))
        critical = set(config["manual"])
        for t in data["tracks"]:
            if set(t["classes"]).intersection(config["critical"]):
                critical.add(t["net"])
        data["critical"] = sorted(critical)
        data["placement"] = placement_checks.measure(data, rules)
        data["findings"] = trace_geometry.analyze(data, critical) + placement_checks.review(data, rules)
        return data
    if action == "silk":
        import silk_tidy
        result = silk_tidy.propose(board)
        if not result:
            return []
    elif action == "trace":
        for change in config["change"]:
            trace_tidy.apply(board, change)
        result = config["change"]
    else:
        raise ValueError("Неизвестный режим")
    if not k.SaveBoard(str(path), board):
        raise RuntimeError(f"Не удалось записать {path.name}")
    return result


if __name__ == "__main__":
    # Путь для записи всегда задаёт контроллер на свежей рабочей копии.
    work = Path(sys.argv[1])
    cfg = json.loads((work / "job.json").read_text(encoding="utf-8"))
    if Path(cfg["board"]).name != cfg["board"] or not cfg["board"].endswith(".kicad_pcb"):
        raise ValueError("Ожидалось имя файла рабочей копии без пути")
    output = run(work / cfg["board"], cfg)
    (work / "result.json").write_text(json.dumps(output, ensure_ascii=False, allow_nan=False), encoding="utf-8")
