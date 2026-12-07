"""Защита кода ИИ-офиса при сборке (работает только на сборщике, в поставку не попадает).

1. Ядро — в машинный код (Nuitka, модули .pyd): office.py → office_core, проверка ключа, студия, ИИ-движки,
   обновления, шифрование. Исходников ядра в поставке нет, вместо office.py — маленькая заглушка запуска.
2. Остальной Python-код (воркеры, шаблон агента, Remotion-модуль) — байткод _X.pyc без исходника.
   На месте X.py остаётся заглушка: при запуске и при импорте она подгружает _X.pyc. Так продолжают работать
   и запуск воркеров по пути X.py, и взаимные импорты (ig_login → tiktok_worker, ext_prep → longvid).
3. Рядом с ядром — office_onetime.txt: список разовых правок владельца, чтобы скомпилированный офис
   у чужих людей их не запускал (раньше он находил их, читая собственный исходник).

Вызов: protect(out_dir) — после того как сборка разложила файлы поставки в out_dir.
Байткод и модули привязаны к версии Python сборщика — она должна совпадать с Python у пользователей (3.11).
"""
from __future__ import annotations

import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CORE = {"office.py": "office_core", "office_license.py": "office_license", "studio_ws.py": "studio_ws",
        "ai_engines.py": "ai_engines", "office_dist.py": "office_dist", "secure.py": "secure",
        "pack_loader.py": "pack_loader", "pack_key.py": "pack_key"}
STUB_MARK = "# ИИ-офис: заглушка"
OFFICE_STUB = f'''{STUB_MARK} запуска. Сам офис скомпилирован (office_core).
import office_core

if __name__ == "__main__":
    office_core.main()
'''
LOADER_STUB = f'''{STUB_MARK}: настоящий код — в байткоде рядом (_{{name}}.pyc).
import importlib.util as _u
import sys as _s
from pathlib import Path as _P

_p = _P(__file__).with_name("_{{name}}.pyc")
if __name__ == "__main__":
    import runpy as _r
    _s.argv[0] = str(_p)
    _r.run_path(str(_p), run_name="__main__")
else:
    _sp = _u.spec_from_file_location(__name__, _p)
    _m = _u.module_from_spec(_sp)
    _s.modules[__name__] = _m
    _sp.loader.exec_module(_m)
'''
ONETIME_RE = re.compile(r'(?m)^if ometa\("([^"]+)"\) != "done"')


def log(m: str):
    print(f"[protect] {m}", flush=True)


def _nuitka(src: Path, module: str, work: Path, python: str) -> Path:
    """Компилирует один модуль в .pyd/.so. Возвращает путь к готовому файлу."""
    tmp = work / module
    tmp.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, tmp / f"{module}.py")
    cmd = [python, "-m", "nuitka", "--module", "--nofollow-imports", "--assume-yes-for-downloads",
           "--remove-output", f"--output-dir={tmp / 'out'}", str(tmp / f"{module}.py")]
    if sys.platform == "win32":
        cmd.insert(3, "--msvc=latest")
    log(f"компилирую {src.name} → {module} …")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode:
        raise RuntimeError(f"Nuitka не собрал {src.name}:\n{(r.stdout + r.stderr)[-3000:]}")
    built = [p for p in (tmp / "out").iterdir() if p.name.startswith(module + ".") and p.suffix in (".pyd", ".so")]
    if not built:
        raise RuntimeError(f"Nuitka не оставил модуль для {src.name}")
    return built[0]


def protect(out: Path, python: str | None = None) -> dict:
    out = Path(out)
    python = python or sys.executable
    report = {"core": [], "bytecode": []}
    office_src = out / "office.py"
    if not office_src.exists():
        raise RuntimeError("в сборке нет office.py — нечего защищать")
    keys = ONETIME_RE.findall(office_src.read_text(encoding="utf-8"))
    if not keys:
        raise RuntimeError("не нашёл разовых правок владельца в office.py — проверь шаблон ONETIME_RE")
    (out / "office_onetime.txt").write_text("\n".join(keys) + "\n", encoding="utf-8")
    log(f"office_onetime.txt: {len(keys)} разовых правок")

    with tempfile.TemporaryDirectory(prefix="aio_nuitka_") as w:
        work = Path(w)
        for fname, module in CORE.items():
            src = out / fname
            if not src.exists():
                raise RuntimeError(f"в сборке нет {fname}")
            built = _nuitka(src, module, work, python)
            shutil.copy2(built, out / built.name)
            src.unlink()
            report["core"].append(built.name)
        (out / "office.py").write_text(OFFICE_STUB, encoding="utf-8")

    for py in sorted(out.rglob("*.py")):
        if py.read_text(encoding="utf-8", errors="replace").startswith(STUB_MARK):
            continue
        name = py.stem
        pyc = py.with_name(f"_{name}.pyc")
        py_compile.compile(str(py), cfile=str(pyc), dfile=py.name, doraise=True)
        py.write_text(LOADER_STUB.replace("{name}", name), encoding="utf-8")
        report["bytecode"].append(str(py.relative_to(out)))
    for junk in list(out.rglob("*.pyi")) + list(out.rglob("__pycache__")):
        shutil.rmtree(junk) if junk.is_dir() else junk.unlink()

    left = [str(p.relative_to(out)) for p in out.rglob("*.py")
            if not p.read_text(encoding="utf-8", errors="replace").startswith(STUB_MARK)]
    if left:
        raise RuntimeError("остались открытые исходники: " + ", ".join(left))
    log(f"ядро: {', '.join(report['core'])}; байткод: {len(report['bytecode'])} файлов")
    return report


if __name__ == "__main__":
    print(protect(Path(sys.argv[1])))
