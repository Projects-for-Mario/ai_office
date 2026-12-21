"""
Монтажная студия на Remotion — общий модуль для агентов и ИИ-офиса.

    import rstudio
    if rstudio.ready():
        rstudio.render("Reel", props, {"video": Path("исходник.mp4")}, Path("готово.mp4"))

В props вместо путей к файлам пишется "@имя" — модуль сам положит файл из словаря files во временную папку
public/jobs/<id>/ и подставит правильный путь. После рендера временная папка удаляется.

Композиции (src/Root.tsx): Reel — один ролик с субтитрами, крючком, знаком канала и концовкой;
Top5 — подборка с номерами; Story — ролик с нуля из стока + озвучка + субтитры.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0

BRANDS = {
    "comedy": {"name": "СМЕХОТЕРАПИЯ", "handle": "@smehterapiya", "color": "#20C9B2", "color2": "#0E808C",
               "accent": "#FFCD28", "avatar": "brand/comedy.png", "tagline": "приколы каждый день"},
    "rehab": {"name": "РЕХАБ", "handle": "@rehab_centr_live", "color": "#7C6CF0", "color2": "#4834AA",
              "accent": "#FFCD28", "avatar": "brand/rehab.png", "tagline": "жизнь центра без фильтров"},
}


def _node_bin(name: str) -> str:
    """npx / npm: из PATH или из стандартной папки Node.js на Windows."""
    exe = f"{name}.cmd" if IS_WIN else name
    found = shutil.which(exe)
    if found:
        return found
    std = Path(r"C:\Program Files\nodejs") / exe
    return str(std) if std.exists() else exe


def _npx() -> str:
    return _node_bin("npx")


def ready() -> bool:
    """Проект установлен (npm install сделан)."""
    return (ROOT / "node_modules" / "@remotion" / "cli").exists()


def brand(key: str, **override) -> dict:
    b = dict(BRANDS.get(key, BRANDS["comedy"]))
    b.update({k: v for k, v in override.items() if v})
    if b.get("avatar") and "://" not in b["avatar"] and not (ROOT / "public" / b["avatar"]).exists():
        b["avatar"] = "letter"               # своей картинки нет — кружок с буквой, рендер не падает
    return b


def words_ms(words: list[dict], offset_sec: float = 0.0, until_sec: float | None = None) -> list[dict]:
    """Слова из faster-whisper ({'word','start','end'} в секундах) → формат студии (мс от начала ролика)."""
    out = []
    for w in words or []:
        s, e = float(w["start"]) - offset_sec, float(w["end"]) - offset_sec
        if s < -0.05 or (until_sec is not None and e > until_sec + 0.05):
            continue
        t = (w.get("word") or w.get("text") or "").strip()
        if t:
            out.append({"text": t, "startMs": int(max(0, s) * 1000), "endMs": int(max(s + 0.05, e) * 1000)})
    return out


def _subst(obj, mapping: dict):
    if isinstance(obj, str) and obj.startswith("@") and obj[1:] in mapping:
        return mapping[obj[1:]]
    if isinstance(obj, list):
        return [_subst(x, mapping) for x in obj]
    if isinstance(obj, dict):
        return {k: _subst(v, mapping) for k, v in obj.items()}
    return obj


def render(comp: str, props: dict, files: dict[str, Path] | None, out: Path, timeout: int = 2400,
           log=None) -> Path:
    """Рендерит композицию в mp4. files: {"video": Path(...)} — в props на них ссылаются как "@video"."""
    if not ready():
        raise RuntimeError("Remotion не установлен — в ИИ-офисе: Видеостудия → «Установить Remotion»")
    job = ROOT / "public" / "jobs" / uuid.uuid4().hex[:12]
    job.mkdir(parents=True, exist_ok=True)
    try:
        mapping = {}
        for name, p in (files or {}).items():
            p = Path(p)
            dst = job / f"{name}{p.suffix.lower()}"
            try:
                os.link(p, dst)          # без копирования, если тот же диск
            except OSError:
                shutil.copy2(p, dst)
            mapping[name] = f"jobs/{job.name}/{dst.name}"
        pfile = job / "props.json"
        pfile.write_text(json.dumps(_subst(props, mapping), ensure_ascii=False), encoding="utf-8")
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.stem + ".rendering.mp4")
        cmd = [_npx(), "remotion", "render", "src/index.ts", comp, str(tmp), f"--props={pfile}",
               "--codec=h264", "--crf=20", "--audio-codec=aac", "--log=error", "--overwrite"]
        browser = os.environ.get("REMOTION_BROWSER", "")
        if browser:
            cmd.append(f"--browser-executable={browser}")
        t0 = time.time()
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=NO_WINDOW)
        if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 10000:
            raise RuntimeError(f"Remotion ({comp}): " + (r.stderr or r.stdout)[-600:])
        tmp.replace(out)
        if log:
            log(f"   🎬 Remotion: {comp} готов за {time.time() - t0:.0f} сек")
        return out
    finally:
        shutil.rmtree(job, ignore_errors=True)


def install(log=print) -> str:
    """npm install + браузер для рендера. Нужен Node.js (nodejs.org)."""
    steps = [([_node_bin("npm"), "install", "--no-audit", "--no-fund"], 1800),
             ([_npx(), "remotion", "browser", "ensure"], 900)]
    for cmd, to in steps:
        log("Remotion: " + " ".join(cmd[1:]))
        r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=to, creationflags=NO_WINDOW)
        (ROOT / "install.log").open("a", encoding="utf-8").write(" ".join(cmd) + "\n" + r.stdout[-4000:] + r.stderr[-4000:] + "\n")
        if r.returncode != 0:
            raise RuntimeError(f"не получилось: {' '.join(cmd[1:])} — смотри {ROOT / 'install.log'}")
    return "установлен"


if __name__ == "__main__":   # быстрая проверка: python rstudio.py
    print("Remotion готов" if ready() else "Remotion не установлен: запусти  python rstudio.py install")
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "install":
        print(install())
