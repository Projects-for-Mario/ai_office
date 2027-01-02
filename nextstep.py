"""«Что сейчас»: одна строка и одна кнопка для каждого цеха — на карточке, на странице цеха и в телефоне.

Новичку не нужно читать очередь и статусы: офис сам говорит, что происходит и что нажать."""
import datetime as dt

NET = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
_DAYS = ("в понедельник", "во вторник", "в среду", "в четверг", "в пятницу", "в субботу", "в воскресенье")


def _name(i: dict) -> str:
    t = str(i.get("title") or i.get("brief") or "").strip().split("\n")[0]
    return t if len(t) <= 46 else t[:46].rsplit(" ", 1)[0].rstrip(" ,.:;—-") + "…"


def when(iso: str) -> str:
    """2026-12-24T19:00 → «завтра в 19:00»"""
    try:
        t = dt.datetime.fromisoformat(str(iso)[:16])
    except ValueError:
        return ""
    d = (t.date() - dt.date.today()).days
    day = "сегодня" if d <= 0 else "завтра" if d == 1 else _DAYS[t.weekday()] if d < 7 else f"{t:%d.%m}"
    return f"{day} в {t:%H:%M}"


def need_login(w: dict, chan: dict | None) -> list[str]:
    """Куда цех публикует, а входа ещё нет (или он слетел)"""
    p, on = w.get("publish") or {}, {n.get("net") for n in (chan or {}).get("nets") or [] if n.get("st") != "login"}
    return [k for k in NET if p.get(k) and k not in on and not (k == "instagram" and p.get("instagram_agent") not in (None, "", "self"))]


def of(w: dict, its: list[dict], lack: list[dict] | None = None, chan: dict | None = None, hold: str = "") -> dict:
    """{k: do|run|wait|ok|off, t: текст, b: кнопка, go: куда, act: действие}. do — нужен владелец; у остального кнопки может не быть."""
    u, st = f"/studio#ws/{w['id']}", {}
    for i in its:
        st.setdefault(i.get("status"), []).append(i)
    n = lambda *a: [i for s in a for i in st.get(s, [])]
    act = lambda k, t, b="", go="", a="": {"k": k, "t": t, "b": b, "go": go, "act": a}
    one = lambda l: f"{u}/open/{l[0]['id']}" if len(l) == 1 else u
    bad = [x for x in lack or [] if x.get("auto") and x.get("state") == "bad"]
    login = need_login(w, chan)
    if bad:
        return act("do", f"Не поставился инструмент «{bad[0]['name']}»", "Починить", u)
    if l := n("review", "owner"):
        return act("do", f"Проверь ролик «{_name(l[0])}»" if len(l) == 1 and _name(l[0]) else f"Ждут твоего решения: {len(l)}", "Посмотреть", one(l))
    if l := n("needs_login"):
        return act("do", "Ролик готов, осталось войти в соцсеть", "Войти", f"{u}/settings/pub")
    if l := n("failed"):
        return act("do", f"Не получился ролик «{_name(l[0])}»" if len(l) == 1 and _name(l[0]) else f"Не получились ролики: {len(l)}", "Разобраться", one(l))
    if not w.get("active", True):
        return act("off", "Цех на паузе", "Запустить", "", "resume")
    if login and its:
        return act("do", f"Войди в {' и '.join(NET[k] for k in login)}, чтобы ролики выходили сами", "Войти", f"{u}/settings/pub")
    if l := n("working"):
        i, S = l[0], w.get("stages") or []
        s = S[i["stage"]] if i.get("stage", 0) < len(S) else {}
        return act("run", (f"«{_name(i)}»" if _name(i) else "Новый ролик") + f": {str(s.get('name') or 'работа').lower()}, этап {i.get('stage', 0) + 1} из {len(S)}" + (f", ещё роликов в работе: {len(l) - 1}" if len(l) > 1 else ""))
    run = [x for x in lack or [] if x.get("auto") and x.get("state") in ("queue", "work")]
    if run:
        x = next((x for x in run if x["state"] == "work"), run[0])
        return act("run", f"Ставлю «{x['name']}»" + (f": {x['msg']}" if x.get("msg") else ""))
    if l := n("queued"):
        i = min(l, key=lambda i: str(i.get("retry_at") or ""))
        if i.get("retry_at") and "лимит" in str(i.get("error")):
            return act("wait", f"Лимит ИИ, продолжу {when(i['retry_at'])}", "Подключить ещё ИИ", "/#settings/ai")
        return act("wait", hold or f"В очереди роликов: {len(l)}, возьму, как освободится место")
    if l := [i for i in n("pub_wait") if i.get("pub_at")]:
        i = min(l, key=lambda i: i["pub_at"])
        return act("ok", f"Следующий ролик выйдет {when(i['pub_at'])}" + (f", ещё готово: {len(l) - 1}" if len(l) > 1 else ""))
    if n("paused"):
        return act("wait", "Есть остановленные ролики", "Открыть", u)
    if w.get("watch"):
        return act("ok", "Жду новую трансляцию, нарежу сам")
    if not its:
        return act("do", "Цех готов. Запусти первый ролик", "Первый ролик", f"{u}/new")
    if w.get("auto_per_day") and w.get("ideas_mode", "auto") == "auto":
        return act("ok", "Всё сделано, следующий ролик начну сам")
    return act("ok", "Цех свободен, дай новую тему", "Новый ролик", f"{u}/new")
