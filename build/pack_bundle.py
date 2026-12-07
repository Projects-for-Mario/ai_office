"""Сборка зашифрованного пакета ролей и навыков: pk/bundle.bin.

Запускается разработчиком перед выпуском (не входит в поставку):
  python build/pack_bundle.py

Источники (открытые, в поставку не попадают):
  agency-agents/agents.zip  — роли (MIT, лицензия сохраняется в пакете)
  skills/find-skills/       — навык поиска навыков (лицензия сохраняется в пакете)
После проверки обратной расшифровки исходные папки можно удалить — пакет самодостаточен.
"""
from __future__ import annotations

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


def main() -> int:
    files = collect()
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
