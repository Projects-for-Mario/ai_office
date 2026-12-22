"""Образец владельца: скриншоты или ролик, «хочу похоже на это». Кадры получает ИИ-архитектор при сборке цеха, а потом — монтажёр цеха.
До создания цеха кадры лежат в workshops/_examples/<номер>, после — в эталоне цеха (style_ref)."""
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import studio_ws as W

ROOT = W.WS / "_examples"
IMG, VID = (".png", ".jpg", ".jpeg", ".webp"), (".mp4", ".mov", ".webm", ".mkv")
MAX = 12
BUSY: set[str] = set()


def folder(sid: str) -> Path | None:
    return ROOT / sid if re.fullmatch(r"[a-z0-9]{6,24}", sid or "") else None


def dst(sid: str, name: str) -> Path | None:
    """Куда положить загружаемый файл"""
    d, ext = folder(sid), Path(name or "").suffix.lower()
    if not d or ext not in IMG + VID:
        return None
    clean()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"src_{time.time_ns()}{ext}"


def frames(sid: str) -> list[Path]:
    d = folder(sid)
    return sorted(d.glob("ref_*.jpg")) if d and d.exists() else []


def cut(src: Path, d: Path, n: int = 8) -> int:
    """Картинка или видео → кадры ref_NN.jpg (картинка — один, видео — несколько по всей длине). Исходник не храним."""
    have = len(list(d.glob("ref_*.jpg")))
    ff = lambda out, *a: subprocess.run(["ffmpeg", "-y", "-v", "error", *a, "-i", str(src), "-frames:v", "1", "-vf", "scale='min(1080,iw)':-2", "-q:v", "3", str(out)],      # noqa: E731
                                        capture_output=True, timeout=120, creationflags=W.NOWIN)
    if src.suffix.lower() in IMG:
        ff(d / f"ref_{have + 1:02d}.jpg")
    else:
        dur = 0.0
        try:
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)], capture_output=True, text=True, timeout=60,
                                       creationflags=W.NOWIN).stdout.strip() or 0)
        except ValueError:
            pass
        for i in range(min(n, MAX - have)):
            ff(d / f"ref_{have + i + 1:02d}.jpg", "-ss", f"{max(0.1, dur * (i + .5) / n) if dur else i * 2:.2f}")
    src.unlink(missing_ok=True)
    return len(list(d.glob("ref_*.jpg"))) - have


def uploaded(sid: str, src: Path) -> dict:
    d = folder(sid)
    try:
        n = cut(src, d) if len(frames(sid)) < MAX else 0
    except Exception as e:
        src.unlink(missing_ok=True)
        return {"ok": False, "msg": f"Не получилось открыть файл: {str(e)[:100]}", "frames": view(sid)}
    return {"ok": n > 0, "msg": "Пример добавлен" if n else f"Не больше {MAX} кадров" if len(frames(sid)) >= MAX else "Не получилось открыть этот файл", "frames": view(sid)}


def view(sid: str) -> list[str]:
    return [f.name for f in frames(sid)]


def drop(sid: str, name: str = "") -> dict:
    for f in frames(sid):
        if not name or f.name == name:
            f.unlink(missing_ok=True)
    return {"frames": view(sid)}


def clean():
    """Брошенные примеры (цех так и не создали) живут два дня"""
    for d in ROOT.iterdir() if ROOT.exists() else ():
        if d.is_dir() and re.fullmatch(r"[a-z0-9]{6,24}", d.name) and d.stat().st_mtime < time.time() - 2 * 86400:
            shutil.rmtree(d, ignore_errors=True)


COPY = "Повторяй подачу, а не содержание: чужие ник, логотип, водяной знак, лицо, слова и тему из образца не бери."


def design_prompt(sid: str) -> str:
    """Архитектору: открыть кадры и описать, как это сделано, мерками, понятными монтажёру"""
    fs = frames(sid)
    if not fs:
        return ""
    lst = "\n".join(f"- {f}" for f in fs)
    return f"""
# Образец владельца: «хочу, чтобы ролики были похожи на это»
Сначала открой и внимательно рассмотри каждый кадр:
{lst}
Добавь в ответ поле "look" — разбор подачи образца для монтажёра, до 1800 знаков, конкретно и измеримо, в долях кадра:
раскладка (что где: лицо, игра, фон — сверху/снизу, доля высоты), заголовок (есть ли, где, размер, цвет букв и подложки, регистр), субтитры (место по высоте, сколько слов сразу, размер, цвет обычных
и выделенных слов, обводка, регистр), рамки и подписи, цвета HEX, крупность и темп смены планов (если видно). Чего на кадрах не видно — не придумывай, так и напиши.
Цех собирает вертикальные нарезки стримов через stream.py — добавь в "look" готовые ключи команды vert, повторяющие образец:
--cam-at top|bottom, --cam-h 0.36 (доля высоты под вебку), --title "…" --title-bg FF3B30 --title-color FFFFFF (если заголовок есть: текст, цвет плашки, цвет букв), --sub-y 0.67, --sub-size 78, --sub-color FFE500, --sub-words 3, --sub-case upper|asis.
{COPY}
Инструкции этапов монтажа ("do") согласуй с разбором. В "does" добавь строку о том, что именно возьмётся из образца."""


def attach(w: dict, sid: str, look: str = ""):
    """Кадры образца переезжают в цех. Разбор уже сделал архитектор; нет его (или цех рисованный) — разбирает арт-директор."""
    fs = frames(sid)
    if not fs:
        return
    d = W.style_dir(w["id"])
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    for f in fs:
        shutil.copy2(f, d / f.name)
    shutil.rmtree(folder(sid), ignore_errors=True)
    if look.strip() and not W._is_cartoon(w):
        (d / "style.md").write_text(look.strip()[:6000], encoding="utf-8")
        W.wj(d / "state.json", {"busy": False, "msg": "✅ образец разобран — монтаж идёт по нему"})
    else:
        W.wj(d / "state.json", {"busy": True, "msg": "⏳ разбираю образец…"})
        threading.Thread(target=W.style_ref_read, args=(w["id"],), daemon=True).start()
