"""Запуск DRC в той же версии KiCad, которая загрузила плату."""
import shutil
import subprocess
import sys
from pathlib import Path

import pcbnew


def write_report(board, report):
    if int(pcbnew.Version().split(".")[0]) < 10:
        units = getattr(pcbnew, "EDA_UNITS_MILLIMETRES", None)
        if units is None:
            units = pcbnew.EDA_UNITS_MM
        pcbnew.WriteDRCReport(board, str(report), units, True)
        return

    # В KiCad 10 вызов WriteDRCReport из отдельного python.exe требует GUI.
    # CLI загружает проект по имени платы и может залить зоны в памяти.
    cli = shutil.which("kicad-cli", path=str(Path(sys.executable).parent)) or shutil.which("kicad-cli")
    if not cli:
        raise SystemExit("Для автономного DRC нужен kicad-cli из установки KiCad.")
    cli_version = subprocess.check_output([cli, "--version"], text=True).strip()
    if cli_version != pcbnew.Version():
        raise SystemExit(f"Версии kicad-cli ({cli_version}) и pcbnew ({pcbnew.Version()}) различаются")
    subprocess.run([cli, "pcb", "drc", "--refill-zones", "--output", str(report), board.GetFileName()],
                   check=True, stdout=sys.stderr)
