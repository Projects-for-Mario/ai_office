"""Команда ИИ: кто из подключённых ИИ какую работу делает.

Один ИИ — делает всё. Подключено несколько — офис раздаёт им роли по сильным сторонам и поровну по нагрузке: тяжёлый монтаж не ложится
на того же, кто пишет сценарии и описания. Упёрся один в лимит — его работу берёт следующий, цех не ждёт.
Владелец может назначить роль сам (AI_ROLE_<роль>) или вернуть всё основному ИИ (AI_TEAM=main)."""
import datetime as dt
import json
import threading
import time
from pathlib import Path

import ai_engines as AI

BASE = Path(__file__).resolve().parent
USE = BASE / "data" / "ai_use.json"                 # сколько этапов сделал каждый ИИ по дням и кто до какого времени упёрся в лимит
LOCK = threading.Lock()

# роль: (знак, название, что входит, сколько весит в нагрузке)
ROLES = {
    "anim": ("🎬", "Анимация и монтаж", "сборка ролика, движение, субтитры, звук", 4),
    "art": ("🎨", "Герои и графика", "персонажи, фоны, стиль рисовки", 3),
    "script": ("📝", "Идеи и сценарии", "темы, сюжет, реплики", 2),
    "voice": ("🎙", "Озвучка", "голоса и эмоции по готовому сценарию", 1),
    "text": ("💬", "Названия и описания", "подписи под каждую соцсеть, хэштеги, ответы помощника", 1),
    "check": ("🔎", "Проверка качества", "разбор образцов и честная оценка чужой работы", 1),
}
KIND = {"idea": "script", "script": "script", "art": "art", "voice": "voice", "anim": "anim", "cut": "anim", "pick": "anim", "check": "check", "text": "text"}
# сила ИИ в роли по 10-балльной шкале: по тому, как они справляются с задачами цехов
STRONG = {
    "claude": {"anim": 10, "art": 10, "script": 10, "voice": 9, "text": 9, "check": 9},
    "codex": {"anim": 9, "art": 9, "script": 8, "voice": 8, "text": 8, "check": 9},
    "gemini": {"anim": 6, "art": 6, "script": 6.4, "voice": 7, "text": 9, "check": 8.5},
    "qwen": {"anim": 5, "art": 5, "script": 5, "voice": 6, "text": 6, "check": 4},
}
BEST = {"claude": "сценарии, графика, монтаж", "codex": "графика, монтаж, проверка", "gemini": "описания, озвучка, проверка", "qwen": "описания и простые правки"}
MIN = 6                                             # слабее этого сам роль не получает


def _use() -> dict:
    try:
        return json.loads(USE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _put(d: dict):
    USE.parent.mkdir(exist_ok=True)
    t = USE.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    t.replace(USE)


def note(eid: str, role: str = ""):
    """Этап сделан: +1 этому ИИ за сегодня (для строки «кто сколько сделал»)"""
    if eid not in AI.ENGINES:
        return
    with LOCK:
        d, day = _use(), f"{dt.date.today()}"
        n = d.setdefault("days", {}).setdefault(day, {})
        n[eid] = n.get(eid, 0) + 1
        for old in sorted(d["days"])[:-31]:
            d["days"].pop(old)
        _put(d)


def week() -> dict:
    since = f"{dt.date.today() - dt.timedelta(days=6)}"
    out: dict = {}
    for day, n in (_use().get("days") or {}).items():
        if day >= since:
            for e, k in n.items():
                out[e] = out.get(e, 0) + k
    return out


def limit(eid: str, until: float):
    """Этот ИИ упёрся в лимит до указанного времени"""
    if eid not in AI.ENGINES:
        return
    AI.LIMITED[eid] = until
    with LOCK:
        d = _use()
        d["limit"] = {k: v for k, v in {**(d.get("limit") or {}), eid: until}.items() if v > time.time()}
        _put(d)


def load():
    """После перезапуска офиса помним, кто ждёт сброса лимита"""
    AI.LIMITED.update({k: v for k, v in (_use().get("limit") or {}).items() if v > time.time()})


def team() -> list[str]:
    """Кто готов работать: установлен и вход выполнен. Основной — всегда, даже если про вход неизвестно."""
    cur = AI.current()
    out = [e for e in AI.ENGINES if e != cur and AI.exe_of(e) and AI.logged_hint(e) and not str(AI.STATE["msg"].get(e, "")).startswith("⚠️")]
    return ([cur] if cur else []) + out


def mode() -> str:
    return "main" if AI.cfg().get("AI_TEAM") == "main" else "auto"


def plan(T: list[str] | None = None) -> dict:
    """{роль: ИИ}. Тяжёлые роли раздаём первыми; чем больше на ИИ уже висит, тем охотнее роль уходит другому."""
    T = team() if T is None else T
    if not T:
        return {}
    if len(T) == 1 or mode() == "main":
        return {r: T[0] for r in ROLES}
    c, out, load_ = AI.cfg(), {}, {e: 0.0 for e in T}
    mine = {r: c.get(f"AI_ROLE_{r}") for r in ROLES if c.get(f"AI_ROLE_{r}") in T}
    for r, e in mine.items():
        out[r] = e
        load_[e] += ROLES[r][3]
    for r in sorted((r for r in ROLES if r not in out), key=lambda r: -ROLES[r][3]):
        ok = [e for e in T if STRONG[e][r] >= MIN] or T
        e = max(ok, key=lambda e: STRONG[e][r] - 0.5 * load_[e] - (2 if r == "check" and out.get("anim") == e else 0))      # свою работу оценивает другой
        out[r] = e
        load_[e] += ROLES[r][3]
    for e in T:                                     # подключённый без дела — нет смысла подключать: даём ему лёгкую роль
        if e not in out.values():
            free = [r for r in ("text", "voice", "check") if r not in mine and STRONG[e][r] >= 5]
            if free:
                out[max(free, key=lambda r: STRONG[e][r] - STRONG[out[r]][r])] = e
    return out


def order(kind: str = "", busy: dict | None = None) -> list[str]:
    """Кого звать на эту работу: назначенный, за ним остальные по силе. busy — сколько этапов уже ведёт каждый:
    если назначенный занят, а такой же сильный свободен — этап берёт свободный, и ролики идут параллельно."""
    T = team()
    if len(T) < 2 or not kind or mode() == "main":
        return T
    r = KIND.get(kind, "anim")
    first = plan(T).get(r, T[0])
    rest = sorted((e for e in T if e != first), key=lambda e: -STRONG[e][r])
    if busy and busy.get(first) and AI.cfg().get(f"AI_ROLE_{r}") != first:
        idle = next((e for e in rest if not busy.get(e) and STRONG[e][r] >= 8), "")
        if idle:
            rest.remove(idle)
            return [idle, first, *rest]
    return [first, *rest]


def pick(kind: str = "", busy: dict | None = None) -> str:
    """Кто сделает этап прямо сейчас: первый из очереди, кто не ждёт сброса лимита"""
    T = order(kind, busy)
    return next((e for e in T if AI.LIMITED.get(e, 0) <= time.time()), T[0] if T else "")


def spare(eid: str, kind: str = "") -> str:
    """Кто подхватит работу вместо того, кто упёрся в лимит ('' — некому)"""
    return next((e for e in order(kind) if e != eid and AI.LIMITED.get(e, 0) <= time.time()), "")


# ─────────────────────────────────────────── художник: кто рисует картинки для мультиков «живые кадры»
PAINT = {"codex": ("ChatGPT по подписке", "картинки уже входят в подписку, отдельно платить не нужно"),
         "openai": ("Ключ OpenAI", "платно, за каждую картинку: примерно 5–20 центов"),
         "gemini": ("Ключ Google Gemini", "платно, за каждую картинку: около 4 центов"),
         "off": ("Не рисовать", "живые кадры выключены, мультики рисует встроенный движок")}
_PAINT = {"at": 0.0, "v": ""}


def painters() -> dict:
    """{кто: можно ли им рисовать прямо сейчас}"""
    import os
    return {"codex": bool(AI.exe_of("codex") and AI.logged_hint("codex")), "openai": bool(os.environ.get("OPENAI_TTS_KEY")), "gemini": bool(os.environ.get("GEMINI_TTS_KEY"))}


def painter(fresh: bool = False) -> str:
    """Кто рисует ('' — некому). Сам офис берёт только подписку ChatGPT: ключи платные, их включает владелец."""
    if fresh or time.time() - _PAINT["at"] > 20:
        want, have = AI.cfg().get("PIC_BY", ""), painters()
        _PAINT.update(at=time.time(), v="" if want == "off" else want if have.get(want) else "codex" if have["codex"] and want in ("", "codex") else "")
    return _PAINT["v"]


def paint_env() -> dict:
    """Переменные для picture.py: чем рисовать. Ключи берутся из тех, что владелец вписал для голосов"""
    import os
    p, out = painter(), {"AIO_PIC": "", "AIO_CODEX": "", "GEMINI_IMG_KEY": ""}
    if p:
        out.update(AIO_PIC=p, AIO_CODEX=AI.exe_of("codex") or "" if p == "codex" else "", GEMINI_IMG_KEY=os.environ.get("GEMINI_TTS_KEY", "") if p == "gemini" else "")
    return out


def paint_view() -> dict:
    have, want = painters(), AI.cfg().get("PIC_BY", "")
    return {"now": painter(True), "mine": want if want in PAINT else "", "ways": [{"id": k, "name": n, "about": a, "ok": k == "off" or have[k]} for k, (n, a) in PAINT.items()]}


NEXT = {"claude": "Самый сильный в сценариях и монтаже: с ним ролики заметно лучше.", "codex": "Подписка ChatGPT Plus уже включает его. Сильный в графике и монтаже: возьмёт на себя половину работы.",
        "gemini": "Подключается бесплатно, по ключу Google. Возьмёт описания, озвучку и проверку и сбережёт лимит главного ИИ."}


def view() -> dict:
    """Для страницы «Подключение ИИ»: роли, нагрузка, лимиты и что посоветовать"""
    T, p, n = team(), plan(), week()
    load_ = {e: sum(ROLES[r][3] for r in ROLES if p.get(r) == e) for e in T}
    total = sum(load_.values()) or 1
    c = AI.cfg()
    want = [e for e in ("claude", "codex", "gemini") if e not in T]
    return {"team": T, "mode": mode(), "paint": paint_view(), "week": n, "best": BEST, "share": {e: round(v * 100 / total) for e, v in load_.items()},
            "limit": {e: f"{dt.datetime.fromtimestamp(t):%H:%M}" if t < time.time() + 72000 else f"{dt.datetime.fromtimestamp(t):%d.%m %H:%M}" for e, t in AI.LIMITED.items() if t > time.time()},
            "roles": [{"id": r, "emoji": e, "name": nm, "about": ab, "engine": p.get(r, ""), "mine": c.get(f"AI_ROLE_{r}", "") if c.get(f"AI_ROLE_{r}") in T else ""} for r, (e, nm, ab, _) in ROLES.items()],
            "next": [{"id": e, "why": NEXT[e]} for e in want[:2]]}


def put(role: str, eid: str) -> dict:
    """role: mode (auto/main) или роль; eid '' — офис решает сам"""
    w = AI.CFG["write"]
    if role == "mode":
        w("AI_TEAM", "main" if eid == "main" else "auto")
        return {"ok": True, "msg": "Всё делает основной ИИ, остальные — запасные на случай лимита" if eid == "main" else "Работу делят все подключённые ИИ"}
    if role == "paint":
        if eid and eid not in PAINT or eid in ("openai", "gemini") and not painters()[eid]:
            return {"ok": False, "msg": "Сначала впиши этот ключ: Настройки → Склад → Озвучка"}
        w("PIC_BY", eid)
        now = painter(True)
        return {"ok": True, "msg": f"Картинки рисует: {PAINT[now][0]}" if now else "Живые кадры выключены" if eid == "off" else "Рисовать пока некому — подключи ChatGPT"}
    if role not in ROLES or eid and eid not in team():
        return {"ok": False, "msg": "Такого ИИ среди подключённых нет"}
    w(f"AI_ROLE_{role}", eid)
    return {"ok": True, "msg": f"{ROLES[role][1]}: {AI.ENGINES[eid]['name'] if eid else 'офис выберет сам'}"}
