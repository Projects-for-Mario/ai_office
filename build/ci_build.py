"""Сборка ИИ-офиса без запущенного офиса (GitHub Actions / любой сборщик).

python build/ci_build.py [--installer] [--notes "что нового"]

• Собирает поставку в dist/ИИ-офис с защитой кода (AIOFFICE_PROTECT=1) и архив dist/ai_office_vN.zip.
• С --installer — ещё и установщик dist/AIOffice-Setup-v1.0.N.exe (нужны Inno Setup и UV_EXE=путь к uv.exe).
• Номер версии берётся из version.json (+1) и записывается обратно — сборщик коммитит его в репозиторий.
• В конце пишет dist/build_result.json (версия, файлы) — его читает шаг публикации.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AIOFFICE_PROTECT", "1")


def lost_links() -> set[str]:
    """Телефону офис передаёт свои модули поимённо. Забыли одно имя (1.1.20) — и страница ролика не открывалась ни у кого."""
    t = (ROOT / "phone_link.py").read_text(encoding="utf-8")
    given = re.search(r"def start\(ns: dict\):\s+O\.update\(\{k: ns\[k\] for k in \((.*?)\)\}\)", t, re.S)
    return set(re.findall(r'\bO\["(\w+)"\]', t)) - set(re.findall(r'"(\w+)"', given.group(1) if given else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--installer", action="store_true")
    ap.add_argument("--notes", default="")
    ap.add_argument("--notes-file", default="")
    a = ap.parse_args()
    if a.notes_file and Path(a.notes_file).exists():
        a.notes = Path(a.notes_file).read_text(encoding="utf-8").strip()

    if (ROOT / "license_private.key").exists():
        print("⛔ В папке сборки лежит закрытый ключ лицензий — так собирать нельзя")
        return 2
    if lost := lost_links():
        print(f"⛔ phone_link.py обращается к тому, что офис ему не передаёт: {', '.join(sorted(lost))}")
        return 2
    import office_dist as D
    D.setup({"log": lambda m: print(m, flush=True), "read_settings": lambda p: {}, "SETTINGS": ROOT / "settings.txt",
             "load_agents": lambda: []})
    msg = D.build_installer(a.notes) if a.installer else D.dist_build(a.notes)
    print(msg, flush=True)
    if not msg.startswith("✅"):
        return 1
    v = D.version()
    res = {"version": v["version"], "display": v["display"], "notes": v.get("notes", ""),
           "zip": str(D.DIST / f"ai_office_v{v['version']}.zip"),
           "installer": str(D.DIST / f"AIOffice-Setup-v{v['display']}.exe") if a.installer else ""}
    (D.DIST / "build_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
