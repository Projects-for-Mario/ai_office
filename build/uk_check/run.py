"""Проверка украинского перевода перед сборкой: ни одной русской надписи без перевода. Нужен Node и модуль acorn (UK_MODULES — где он лежит)."""
import subprocess
import sys
import tempfile
from pathlib import Path

here, root = Path(__file__).resolve().parent, Path(__file__).resolve().parents[2]
sys.stdout.reconfigure(encoding="utf-8")
with tempfile.TemporaryDirectory() as t:
    ui, py = Path(t) / "ui.json", Path(t) / "py.json"
    for cmd in ([sys.executable, "-X", "utf8", here / "collect.py", root, py], ["node", here / "collect.mjs", root, ui], ["node", here / "check.mjs", root, ui, py]):
        r = subprocess.run([str(x) for x in cmd], encoding="utf-8")
        if r.returncode:
            sys.exit(r.returncode)
