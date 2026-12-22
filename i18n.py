"""Язык интерфейса. Исходный язык офиса — русский; украинский берётся из словаря uk.json (надпись → перевод, {0}, {1}… — подстановки).
На страницах текст заменяет i18n.js, а здесь — то же для того, что офис говорит вслух и пишет сам."""
import json
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent
_C: dict = {"key": None, "js": b"", "exact": {}, "tpl": []}


def ui_lang() -> str:
    try:
        m = re.search(r"(?m)^\s*UI_LANG\s*=\s*(\w+)", (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
        return "uk" if m and m[1] == "uk" else "ru"
    except Exception:
        return "ru"


def answer() -> str:
    """Для заданий ИИ: на каком языке писать владельцу."""
    return "по-украински (українською)" if ui_lang() == "uk" else "по-русски"


def _load():
    f, d = BASE / "i18n.js", BASE / "uk.json"
    key = (f.stat().st_mtime, d.stat().st_mtime)
    if _C["key"] == key:
        return
    words = json.loads(d.read_text(encoding="utf-8"))
    js = f.read_text(encoding="utf-8").replace("__DICT__", json.dumps(words, ensure_ascii=False, separators=(",", ":"))).encode()
    tpl = []
    for ru, uk in words.items():
        if "{0}" in ru and len(re.findall(r"[а-яё]", ru, re.I)) >= 4:
            rx = r"\s*(.*?)\s*".join(re.escape(x) for x in re.split(r"\s*\{\d+\}\s*", ru))
            tpl.append((len(ru), rx, uk))
    tpl.sort(key=lambda x: -x[0])
    _C.update(key=key, js=js, exact=words, tpl=tpl)


def stamp() -> str:
    """Версия словаря: телефон хранит его у себя и качает заново только после обновления."""
    return str(int(max((BASE / n).stat().st_mtime for n in ("i18n.js", "uk.json"))))


def js(lang: str) -> bytes:
    """Скрипт перевода для страниц офиса и телефона."""
    if lang != "uk":
        return b'window.UIL="ru";window.T=s=>s;'
    _load()
    return _C["js"]


def to_uk(text: str, deep: int = 0) -> str:
    """Готовые фразы офиса → украинский. Чего нет в словаре (названия, свой текст) — остаётся как есть."""
    t = str(text or "").strip()
    if not re.search(r"[а-яё]", t, re.I):
        return t
    _load()
    if t in _C["exact"]:
        return _C["exact"][t]
    first = None
    for _, rx, uk in _C["tpl"]:
        m = re.fullmatch(rx, t, re.S)
        if not m:
            continue
        clean = True                       # лучший шаблон — тот, после которого в подстановках не осталось русского
        for i, v in enumerate(m.groups()):
            x = to_uk(v, deep + 1) if deep < 3 else v
            clean = clean and not re.search(r"[.!?…]\s+[А-ЯЁІЇЄ]", v) and (x != v or not re.search(r"[а-яё]{3}", v, re.I))
            uk = uk.replace("{%d}" % i, x)
        if clean:
            return uk.strip()
        first = first or uk.strip()
    parts = re.split(r"(?<=[.!?…])\s+", t)
    if len(parts) > 1 and deep < 3:
        done = [to_uk(x, deep + 1) for x in parts]
        if not first or all(a != b for a, b in zip(parts, done, strict=True)):
            return " ".join(done)
    if first:
        return first
    if deep < 3:
        m = re.match(r"([^\w«(]+)(.+)", t, re.S)
        if m:
            return m[1] + to_uk(m[2], deep + 1)
    return t
