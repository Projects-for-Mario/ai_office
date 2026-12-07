"""Сборка зашифрованного пакета ролей и навыков: pk/bundle.bin.

Запускается разработчиком перед выпуском (не входит в поставку):
  python build/pack_bundle.py

Источники (открытые, в поставку не попадают):
  agency-agents/agents.zip  — роли (MIT, лицензия сохраняется в пакете)
  skills/find-skills/       — навык поиска навыков (лицензия сохраняется в пакете)
После проверки обратной расшифровки исходные папки можно удалить — пакет самодостаточен.
"""
from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pack_loader as P  # noqa: E402


def collect() -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    z = ROOT / "agency-agents" / "agents.zip"
    if z.exists():
        with zipfile.ZipFile(z) as zf:
            for n in zf.namelist():
                if n.endswith(".md") and "/" not in n.strip("/"):
                    files[f"roles/{Path(n).name}"] = zf.read(n)
    lic = ROOT / "agency-agents" / "LICENSE.txt"
    if lic.exists():
        files["licenses/roles.txt"] = lic.read_bytes()
    sk = ROOT / "skills" / "find-skills"
    if sk.exists():
        for f in sk.rglob("*"):
            if f.is_file():
                files[f"skills/find-skills/{f.relative_to(sk).as_posix()}"] = f.read_bytes()
    return files


ECC = Path("/home/claude/affaan-m/everything-claude-code")          # MIT, навыки и агенты
HERMES = Path("/home/claude/nousresearch/hermes-agent")            # MIT, только навыки (среда не ставится)


def _fm(text: str) -> dict:
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    out = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip().strip('"\'')[:220]
    return out


def collect_external(files: dict[str, bytes]) -> None:
    index = []
    # ECC: навыки (папки с SKILL.md) и агенты (.md)
    if ECC.exists():
        for sk in sorted((ECC / "skills").iterdir()):
            if sk.is_dir() and (sk / "SKILL.md").exists():
                for f in sk.rglob("*"):
                    if f.is_file():
                        files[f"skills/{sk.name}/{f.relative_to(sk).as_posix()}"] = f.read_bytes()
                fm = _fm((sk / "SKILL.md").read_text(encoding="utf-8", errors="replace"))
                index.append({"kind": "skill", "name": sk.name, "description": fm.get("description", "")})
        for a in sorted((ECC / "agents").glob("*.md")):
            files[f"agents/{a.name}"] = a.read_bytes()
            fm = _fm(a.read_text(encoding="utf-8", errors="replace"))
            index.append({"kind": "agent", "name": a.stem, "description": fm.get("description", "")})
        files["licenses/ecc.txt"] = (ECC / "LICENSE").read_bytes()
    # Hermes: только навыки
    if HERMES.exists():
        for sk in sorted((HERMES / "skills").rglob("SKILL.md")):
            d = sk.parent
            name = d.name
            if f"skills/{name}/SKILL.md" in files:
                continue                       # имя занято (ECC важнее)
            for f in d.rglob("*"):
                if f.is_file():
                    files[f"skills/{name}/{f.relative_to(d).as_posix()}"] = f.read_bytes()
            fm = _fm(sk.read_text(encoding="utf-8", errors="replace"))
            index.append({"kind": "skill", "name": name, "description": fm.get("description", "")})
        files["licenses/hermes.txt"] = (HERMES / "LICENSE").read_bytes()
    # навык-маршрутизатор: выбирает роль/навык по индексу (полный текст подгружается только выбранного)
    index = [i for i in index if i["name"] != "ai-office-router"]
    files["skills/ai-office-router/index.json"] = json.dumps(index, ensure_ascii=False, indent=0).encode("utf-8")
    files["skills/ai-office-router/SKILL.md"] = ROUTER_SKILL.encode("utf-8")


ROUTER_SKILL = """---
name: ai-office-router
description: Выбирает нужного агента или навык под задачу из каталога ИИ-офиса (index.json). Используй, когда непонятно, какой навык или агент подходит.
---

# Маршрутизатор ИИ-офиса

1. Прочитай index.json рядом с этим файлом: в нём только имя, тип и краткое описание каждого агента и навыка.
2. Подбери 1–3 подходящих по описаниям к задаче. Сначала сравни описания, полный файл не открывай.
3. Открой полный SKILL.md (для навыка) или агента выбранного кандидата и работай по нему.
4. Если подходящего нет — скажи это и предложи ближайший вариант, не выдумывай навык.
"""


def main() -> int:
    files = collect()
    collect_external(files)
    if not files:
        print("нечего упаковывать: нет agents.zip и skills/find-skills")
        return 1
    blob = P.pack(files)
    out = ROOT / "pk" / "bundle.bin"
    out.parent.mkdir(exist_ok=True)
    out.write_bytes(blob)
    # проверка: расшифровка должна вернуть те же байты
    back = P.unpack(blob)
    if back != files:
        print("✖ проверка не прошла: пакет расшифровался не так")
        return 2
    print(f"✅ пакет: {len(files)} файлов → {out.name}, {len(blob)//1024} КБ (проверка пройдена)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
