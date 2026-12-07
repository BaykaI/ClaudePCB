#!/usr/bin/env python3
"""Проверка и сборка скиллов репозитория.

Для каждой папки skills/<имя>/:
  1. SKILL.md начинается с заголовка YAML с полями name и description;
     name совпадает с именем папки, description не длиннее 1024 символов и без угловых скобок.
  2. Все скрипты Python в папке компилируются (синтаксис).
  3. Папка упаковывается в dist/<имя>.skill (zip, внутри одна папка <имя>/ с SKILL.md).

Запуск: python tools/build_skills.py [имя ...] [--check]
  --check — только проверка, без сборки.
Работает в Windows, Linux и macOS, нужен только Python 3.9+.
"""
import argparse
import pathlib
import py_compile
import re
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
DIST = ROOT / "dist"
SKIP = {"__pycache__", ".pytest_cache", ".DS_Store"}
SKIP_SUFFIX = {".pyc", ".bak", ".kicad_prl", ".lck"}


def frontmatter(text):
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m:
        return None
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def files_of(folder):
    for p in sorted(folder.rglob("*")):
        if p.is_dir() or any(part in SKIP for part in p.parts) or p.suffix in SKIP_SUFFIX:
            continue
        yield p


def check(folder):
    errors = []
    sk = folder / "SKILL.md"
    if not sk.exists():
        return [f"{folder.name}: нет SKILL.md"]
    fm = frontmatter(sk.read_text(encoding="utf-8"))
    if fm is None:
        errors.append(f"{folder.name}: SKILL.md без заголовка --- name/description ---")
    else:
        if fm.get("name") != folder.name:
            errors.append(f"{folder.name}: name в SKILL.md ({fm.get('name')}) не совпадает с именем папки")
        d = fm.get("description", "")
        if not d:
            errors.append(f"{folder.name}: пустое description")
        if len(d) > 1024:
            errors.append(f"{folder.name}: description длиннее 1024 символов ({len(d)})")
        if "<" in d or ">" in d:
            errors.append(f"{folder.name}: в description есть угловые скобки")
        if re.search(r"claude|anthropic", fm.get("name", ""), re.I):
            errors.append(f"{folder.name}: в имени скилла нельзя использовать claude/anthropic")
    for py in folder.rglob("*.py"):
        if any(part in SKIP for part in py.parts):
            continue
        try:
            py_compile.compile(str(py), doraise=True, cfile=str(DIST / ".pyc_check" / (py.name + "c")))
        except py_compile.PyCompileError as e:
            errors.append(f"{folder.name}: ошибка синтаксиса {py.relative_to(folder)}: {e.msg}")
    return errors


def build(folder):
    DIST.mkdir(exist_ok=True)
    out = DIST / f"{folder.name}.skill"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files_of(folder):
            z.write(p, pathlib.Path(folder.name) / p.relative_to(folder))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="какие скиллы (по умолчанию все)")
    ap.add_argument("--check", action="store_true", help="только проверка")
    a = ap.parse_args()
    folders = [p for p in sorted(SKILLS.iterdir()) if p.is_dir() and (not a.names or p.name in a.names)]
    if not folders:
        sys.exit("скиллы не найдены")
    errors = []
    for f in folders:
        errors += check(f)
    if errors:
        print("\n".join(errors))
        sys.exit(1)
    for f in folders:
        if a.check:
            print(f"ok   {f.name}")
        else:
            out = build(f)
            print(f"ok   {f.name} -> {out.relative_to(ROOT)} ({out.stat().st_size // 1024} КБ)")


if __name__ == "__main__":
    main()
