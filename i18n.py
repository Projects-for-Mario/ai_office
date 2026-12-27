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
            word = max(re.findall(r"[а-яёa-z]+", re.sub(r"\{\d+\}", " ", ru).lower()), key=len)      # без этого слова шаблон не подойдёт — не тратим на него время
            tpl.append((len(ru), rx, uk, word))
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
    first, low = None, t.lower()
    for _, rx, uk, word in _C["tpl"]:
        if word not in low:
            continue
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
        a, _, z = t.partition(": ")                    # «TikTok: причина: подробности» — причина бывает с двоеточием внутри
        if ": " in z and not re.search(r"[а-яё]", a, re.I) and (x := to_uk(z, deep + 1)) != z:
            return f"{a}: {x}"
        for s in (" · ", " — ", ": "):                 # составная строка; половину фразы не переводим — выйдет смесь языков
            if s in t:
                old = t.split(s)
                new = [to_uk(x, deep + 1) for x in old]
                if any(x != y for x, y in zip(old, new, strict=True)) and (s == " · " or all(x != y or not re.search(r"[а-яё]", x, re.I) for x, y in zip(old, new, strict=True))):
                    return s.join(new)
    return t


def tg(text: str) -> str:
    """Письмо в Telegram на языке офиса: по строкам и между тегами, разметка и ссылки не меняются. Ошибка перевода письмо не задержит."""
    if ui_lang() != "uk" or not text:
        return text
    try:
        out, code = [], 0                              # подпись к ролику внутри <code> бывает в несколько строк
        for line in str(text).split("\n"):
            for i, x in enumerate(parts := re.split(r"(<[^<>]+>)", line)):
                if i % 2:                              # тег; внутри <code> — промты и команды, их не трогаем
                    code += (x.startswith("<code")) - (x == "</code>")
                elif x.strip() and not code:
                    a, z = x[:len(x) - len(x.lstrip())], x[len(x.rstrip()):]
                    parts[i] = a + to_uk(x) + z
            out.append("".join(parts))
        return "\n".join(out)
    except Exception:
        return text


def tg_buttons(rows):
    """Подписи кнопок под письмом; что кнопка делает, остаётся прежним."""
    if ui_lang() != "uk" or not isinstance(rows, list):
        return rows
    return [[dict(b, text=tg(b["text"])) if isinstance(b, dict) and b.get("text") else b for b in r] if isinstance(r, list) else r for r in rows]
