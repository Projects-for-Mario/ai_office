"""Допубликация: ролики, которые уже вышли в одних соцсетях, выходят и в других — по расписанию, без повторов.

У ролика в item.json появляется "more": {"tiktok": {"at": "2026-12-23T18:00", "state": "wait", …}}.
Статус самого ролика («готов», «опубликован») при этом не меняется: очередь новых роликов живёт своей жизнью.
"again" у YouTube — переопубликовать: сначала удалить прежний ролик, потом загрузить заново. Пока он стоит, прежний ролик ещё на канале.
Состояния: wait — ждёт времени · busy — выкладывается · login — нужен вход · check — непонятно, вышел ли · failed — не вышел."""
import datetime as dt
import re
import subprocess
import threading

import studio_ws as W

NETS = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
# удобное зрителю время: сначала вечер, потом обед — берём столько, сколько роликов в день
GOOD = {"tiktok": ["18:00", "21:00", "12:00", "15:00", "09:00", "23:00"], "youtube": ["17:00", "20:00", "12:00", "14:30", "10:00", "22:00"],
        "instagram": ["18:30", "20:30", "11:30", "14:00", "09:00", "22:30"],
        "facebook": ["19:00", "12:30", "21:00", "15:30", "09:30", "17:30"]}
GAP = 45                    # минут между роликами в одной соцсети
PAUSE = 60                  # минут: меньше между роликами одной соцсети не бывает, если владелец сам не поставил время чаще
LATE = 90                   # опоздали больше (ПК был выключен) — не выкладываем пачкой, а ставим на следующее свободное время
MAX_DAY = 6


def good_times(plat: str, per_day: int) -> list[str]:
    return sorted(GOOD[plat][:max(1, min(MAX_DAY, per_day))])


def conf(w: dict, plat: str) -> dict:
    c = (w.get("repost") or {}).get(plat) or {}
    n = max(1, min(MAX_DAY, int(c.get("per_day") or 2)))
    return {"per_day": n, "times": c.get("times") or good_times(plat, n)}


def ready(w: dict, plat: str) -> bool:
    """Есть ли куда выкладывать: выполнен вход цеха или выбран аккаунт канала (Instagram)."""
    try:
        if plat in W.O["chan_stats"].connected(w):
            return True
    except Exception:
        return False
    ag = (w.get("publish") or {}).get("instagram_agent")
    return plat == "instagram" and ag not in (None, "", "self")


def missing(w: dict, it: dict, plat: str) -> list[int]:
    """Номера готовых видео ролика, которых в этой соцсети ещё нет."""
    pub = it.get("pub") or {}
    return [n for n in range(len(W.finals(w["id"], it["id"]))) if not (pub.get(f"{plat}:{n}") or {}).get("ok")]


def fits(w: dict, it: dict, plat: str) -> bool:
    """Владелец мог оставить соцсеть только для вертикальных или только для горизонтальных."""
    v = ((w.get("publish") or {}).get("only") or {}).get(plat)
    return v not in ("tall", "wide") or (v == "wide") == (W.fmt(w, it) == "16:9")


def can(it: dict) -> bool:
    return it.get("status") in ("done", "ready") and not it.get("draft")


def edit(wid: str, iid: str, fn) -> dict | None:
    """Правка свежей карточки под замком; «обновлён» не трогаем — порядок роликов в списках не прыгает."""
    with W.LOCK:
        it = W.item_get(wid, iid)
        if it:
            fn(it)
            W.wj(W.item_dir(wid, iid) / "item.json", it)
        return it


def _put(plat: str, **kw):
    def fn(it):
        it.setdefault("more", {}).setdefault(plat, {}).update(kw)
    return fn


def _drop(plat: str):
    def fn(it):
        (it.get("more") or {}).pop(plat, None)
        if not it.get("more"):
            it.pop("more", None)
    return fn


def taken(w: dict, plat: str, skip: str = "") -> list[dt.datetime]:
    out = []
    for it in W.items(w["id"]):
        on = (W.ws_for(w, it).get("publish") or {}).get(plat)
        m = (it.get("more") or {}).get(plat) or {}
        for v in ([m.get("at")] if m.get("state") in ("wait", "busy") and it["id"] != skip else []) \
                + ([it.get("pub_at")] if on and it.get("status") == "pub_wait" and it["id"] != skip else []) \
                + [x.get("at") for k, x in (it.get("pub") or {}).items() if k.startswith(plat + ":") and x.get("ok")]:
            try:
                out.append(dt.datetime.fromisoformat(str(v)[:16]))
            except ValueError:
                pass
    return out


def peers(w: dict, plat: str) -> list[dict]:
    """Цеха, которые выкладывают в тот же аккаунт: у Instagram один аккаунт канала бывает на несколько цехов."""
    ag = (w.get("publish") or {}).get("instagram_agent")
    if plat != "instagram" or ag in (None, "", "self"):
        return [w]
    return [w] + [x for x in W.ws_list() if x["id"] != w["id"] and x.get("active", True) and (x.get("publish") or {}).get("instagram_agent") == ag]


def pause(w: dict, plat: str) -> int:
    """Пауза в минутах. Владелец сам поставил времена чаще — слушаемся его."""
    out = [PAUSE]
    p = w.get("publish") or {}
    for times in ((p.get("times") or []) + ((p.get("times_wide") or []) if w.get("both") else []), conf(w, plat)["times"]):
        try:
            m = sorted(x.hour * 60 + x.minute for x in map(dt.time.fromisoformat, times))
        except ValueError:
            continue
        out += [b - a for a, b in zip(m, m[1:]) if b > a]
    return min(out)


def near(w: dict, plat: str, it: dict) -> bool:
    """В этой соцсети только что вышел, вот-вот выйдет по её расписанию или прямо сейчас выкладывается другой ролик."""
    t, gap = dt.datetime.now(), dt.timedelta(minutes=pause(w, plat))
    now_, me = t.isoformat(timespec="minutes"), (str(it.get("pub_at") or ""), it["id"])
    for p in peers(w, plat):
        for x in W.items(p["id"]):
            if x["id"] == it["id"]:
                continue
            m = (x.get("more") or {}).get(plat) or {}
            if m.get("state") == "busy" and str(m.get("at") or "") <= now_:
                return True
            if x.get("status") == "pub_wait" and (W.ws_for(p, x).get("publish") or {}).get(plat) and missing(p, x, plat) \
                    and str(x.get("pub_at") or "~") <= now_ and (it.get("status") != "pub_wait" or (x["pub_at"], x["id"]) < me):
                return True                                         # его очередь раньше
            for k, v in (x.get("pub") or {}).items():
                try:
                    if k.startswith(plat + ":") and v.get("ok") and abs(dt.datetime.fromisoformat(str(v.get("at"))[:16]) - t) < gap:
                        return True
                except ValueError:
                    pass
    return False


def best(w: dict, plats: list[str], iid: str) -> dt.datetime:
    """Когда лучше выложить: больше зрителей, не ночью и не рядом с другими роликами этих соцсетей."""
    import besttime
    t = dt.datetime.now()
    busy = {b.isoformat(timespec="minutes") for k in plats for p in peers(w, k) for b in taken(p, k, iid)}
    if any(near(w, k, {"id": iid}) for k in plats):
        busy.add(t.isoformat(timespec="minutes"))
    p = w.get("publish") or {}
    w = dict(w, publish={**p, **{k: k in plats for k in NETS}, "window": besttime.window(w) or {"from": "09:00", "to": "22:30"}})
    return besttime.pick(w, busy, t + dt.timedelta(minutes=5)) or t + dt.timedelta(days=1)


def slots(w: dict, plat: str, times: list[str], n: int, busy: list[dt.datetime]) -> list[dt.datetime]:
    """n ближайших свободных времён: не в прошлом и не впритык к другим роликам этой соцсети."""
    out, soon = [], dt.datetime.now() + dt.timedelta(minutes=5)
    tt = sorted(dt.time.fromisoformat(t) for t in times)
    for d in range(400):
        for t in tt:
            s = dt.datetime.combine(dt.date.today() + dt.timedelta(days=d), t)
            if s >= soon and all(abs((s - b).total_seconds()) >= GAP * 60 for b in busy + out):
                out.append(s)
                if len(out) >= n:
                    return out
    return out


def clean_times(v) -> list[str]:
    v = v if isinstance(v, list) else re.split(r"[,;\s]+", str(v or ""))
    out = set()
    for x in v:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(x).strip())
        if m and int(m[1]) < 24 and int(m[2]) < 60:
            out.add(f"{int(m[1]):02d}:{m[2]}")
    return sorted(out)[:MAX_DAY]


def _order(it: dict) -> str:
    return str(it.get("done_at") or it.get("created") or "")


def view(wid: str) -> dict:
    """Всё для окна «Допубликовать»: по каждой соцсети — каких роликов там нет, что запланировано и что мешает."""
    w = W.ws_get(wid)
    if not w:
        return {"nets": []}
    import ahead
    its, how, sts = [i for i in W.items(wid) if can(i)], ahead.info(w), ahead.state(wid)
    nets = []
    for plat, name in NETS.items():
        rows, have = [], 0
        for it in sorted(its, key=_order):
            m, fs = (it.get("more") or {}).get(plat), W.finals(wid, it["id"])
            if not fs or not m and not fits(w, it, plat) and missing(w, it, plat):
                continue
            if not missing(w, it, plat) and not (m or {}).get("again"):
                v = next((x for k, x in (it.get("pub") or {}).items() if k.startswith(plat + ":") and ahead.future(x)), None)
                if not v:
                    have += 1
                    continue
                m = {"at": v["slot"], "state": "sched", "msg": v["msg"] if v.get("check") else ""}
            ah = ahead.wait_why(w, it, plat, m["at"], sts.get(plat) or {}) if m and m.get("state") == "wait" and m.get("at") else {}
            rows.append({"ah": ah, "id": it["id"], "title": it.get("title") or (it.get("brief") or "")[:60] or "Ролик", "at": (m or {}).get("at", ""), "state": (m or {}).get("state", ""),
                         "msg": (m or {}).get("msg", ""), "day": _order(it)[:10], "cover": (W.item_dir(wid, it["id"]) / "cover.jpg").exists(),
                         "f": fs[0].name, "in": sorted({NETS[k.split(":")[0]] for k, v in (it.get("pub") or {}).items() if v.get("ok") and not ahead.future(v) and k.split(":")[0] in NETS})})
        ns, nw = sum(1 for r in rows if r["state"] == "sched"), sum(1 for r in rows if r["ah"].get("st") in ("soon", "retry", "later", "up", "queue"))
        if nw and plat != "instagram":
            how[plat] = f"в расписании соцсети: {ns} из {ns + nw}. Остальные офис ставит туда сам, по одному — пока не поставит, ПК должен быть включён"
        nets.append(dict(conf(w, plat), id=plat, name=name, login=ready(w, plat), on=bool((w.get("publish") or {}).get(plat)), have=have, rows=rows,
                         free=sum(1 for r in rows if not r["state"]), wait=sum(1 for r in rows if r["state"] in ("wait", "busy", "sched")), how=how[plat],
                         bad=sum(1 for r in rows if r["state"] in ("login", "check", "failed"))))
    return {"nets": nets, "active": w.get("active", True), "good": GOOD}


def brief(wid: str) -> dict:
    """Коротко для карточки цеха: сколько роликов можно допубликовать и сколько уже ждут."""
    return {n["id"]: {"free": n["free"], "wait": n["wait"], "bad": n["bad"], "login": n["login"], "on": n["on"], "have": n["have"]} for n in view(wid)["nets"]}


def plan(wid: str, plat: str, ids=None, per_day: int = 2, times=None, order: str = "old") -> str:
    """Ставит ролики в очередь на хорошее время. ids пусто — все, которых там ещё нет."""
    w = W.ws_get(wid)
    if not w or plat not in NETS:
        return "Нет такого цеха или соцсети"
    per_day = max(1, min(MAX_DAY, int(per_day or 2)))
    tt = clean_times(times) or good_times(plat, per_day)
    with W.LOCK:
        its = [i for i in sorted(W.items(wid), key=_order, reverse=order == "new") if can(i) and missing(w, i, plat) and fits(w, i, plat)
               and ((i.get("more") or {}).get(plat) or {}).get("state") not in ("wait", "busy") and (not ids or i["id"] in ids)]
        # «непонятно, вышел ли» в общую пачку не берём: можно выложить второй раз
        its = [i for i in its if ids or ((i.get("more") or {}).get(plat) or {}).get("state") != "check"]
        if not its:
            return f"Все готовые ролики уже есть в {NETS[plat]} или ждут своего времени"
        w.setdefault("repost", {})[plat] = {"per_day": len(tt), "times": tt}
        W.ws_save(w)
        ss = slots(w, plat, tt, len(its), taken(w, plat))
        for it, s in zip(its, ss):
            edit(wid, it["id"], _put(plat, at=s.isoformat(timespec="minutes"), state="wait", tries=0, msg=""))
    W.log(f"{w['name']}: в {NETS[plat]} запланировано роликов: {len(ss)}")
    tail = "" if ready(w, plat) else f". Теперь войди в {NETS[plat]}: «Настройки цеха → Публикация»"
    return (f"Запланировано: {len(ss)}. Первый выйдет {ss[0]:%d.%m в %H:%M}" + (f", последний — {ss[-1]:%d.%m}" if len(ss) > 1 else "")) + tail


def act(wid: str, iid: str, plat: str, what: str, text: str = "") -> str:
    w, it = W.ws_get(wid), W.item_get(wid, iid)
    if not w or plat not in NETS:
        return "Нет такого цеха или соцсети"
    if what == "ahead":                             # в расписание соцсети прямо сейчас: один ролик или все
        import ahead
        return ahead.push_more(wid, plat, iid)
    if what == "cancel_all":
        n = 0
        for x in W.items(wid):
            if ((x.get("more") or {}).get(plat) or {}).get("state") not in (None, "busy"):
                edit(wid, x["id"], _drop(plat))
                n += 1
        return f"Снял с очереди в {NETS[plat]}: {n}"
    if not it:
        return "Нет такого ролика"
    cur = (it.get("more") or {}).get(plat) or {}
    if cur.get("state") == "busy" and f"{wid}/{iid}" in W.STATE["publishing"]:
        return "Ролик прямо сейчас выкладывается — подожди пару минут"
    if what == "cancel":
        edit(wid, iid, _drop(plat))
        return "Отменил: прежний ролик остаётся на YouTube" if cur.get("again") else f"В {NETS[plat]} этот ролик не пойдёт"
    if what == "again":
        return _again(w, it, plat, cur)
    if cur.get("again") and what != "have":
        return "Уже в очереди: удалю прежний ролик и загружу заново"
    if what == "have":                              # владелец сам выложил этот ролик раньше
        def fn(x):
            for n in range(len(W.finals(wid, iid))):
                x.setdefault("pub", {}).setdefault(f"{plat}:{n}", {}).update(ok=True, msg="уже там — отметил владелец", at=W.now())
                for k in ("check", "sched"):
                    x["pub"][f"{plat}:{n}"].pop(k, None)
            _drop(plat)(x)
        edit(wid, iid, fn)
        return f"Запомнил: в {NETS[plat]} этот ролик уже есть"
    if not can(it):
        return "Сначала ролик должен быть готов"
    if not missing(w, it, plat):
        return f"В {NETS[plat]} этот ролик уже есть"
    if what == "now":
        edit(wid, iid, _put(plat, at=W.now()[:16], state="wait", tries=0, msg="", now=True))
        return f"Выкладываю в {NETS[plat]} в ближайшую минуту"
    if what == "plan":
        s = slots(w, plat, conf(w, plat)["times"], 1, taken(w, plat, iid))[0]
    elif what == "time":
        try:
            s = dt.datetime.fromisoformat(text.strip().replace(" ", "T")[:16])
        except ValueError:
            return "Выбери дату и время"
        if s < dt.datetime.now() - dt.timedelta(minutes=1):
            return "Это время уже прошло"
    else:
        return "?"
    edit(wid, iid, _put(plat, at=s.isoformat(timespec="minutes"), state="wait", tries=0, msg="", now=False))
    return f"Выйдет в {NETS[plat]} {s:%d.%m в %H:%M}"


def _again(w: dict, it: dict, plat: str, cur: dict) -> str:
    """Переопубликовать на YouTube: прежний ролик удаляется вместе с просмотрами, новый загружается на его место."""
    import ahead
    fs, pub = W.finals(w["id"], it["id"]), it.get("pub") or {}
    if plat != "youtube":
        return "Переопубликовать можно только на YouTube"
    if cur:
        return "Этот ролик уже в очереди на YouTube"
    if not can(it):
        return "Сначала ролик должен быть готов"
    if not any((pub.get(f"{plat}:{n}") or {}).get("ok") for n in range(len(fs))):
        return "Переопубликовывать нечего: на YouTube этого ролика нет" if fs else "Видео этого ролика на ПК нет — загрузить заново будет нечего"
    if not ready(w, plat):
        return "Сначала войди в YouTube: «Настройки цеха → Публикация»"
    s = ahead.state(w["id"]).get(plat) or {}
    if "лимит" in str(s.get("msg") or "") and str(s.get("pause") or "") > W.now()[:16]:      # удалить получится, а загрузить — нет
        return "Сегодня YouTube больше не принимает загрузки: дневной лимит канала. Прежний ролик не трогаю, попробуй завтра"
    edit(w["id"], it["id"], _put(plat, at=W.now()[:16], state="wait", tries=0, msg="", now=True, again=True))
    return "Удалю ролик с YouTube и загружу заново. Это займёт несколько минут"


def _doubt(n: int, msg: str):
    """Удалился ли прежний ролик, непонятно: второй раз не загружаем, спрашиваем владельца."""
    def fn(x):
        v = (x.get("pub") or {}).get(f"youtube:{n}")
        if v:
            v["ok"] = False
            for k in ("sched", "check"):
                v.pop(k, None)
        _put("youtube", state="check", msg=msg)(x)
        for k in ("again", "cur"):
            x["more"]["youtube"].pop(k, None)
    return fn


ASK = "Посмотри в YouTube Studio: ролика нет — нажми «Сейчас», он на месте — «Уже там»"


def yt_delete(w: dict, it: dict, n: int) -> dict:
    """Удалить с YouTube вышедший ролик, чтобы выложить его заново. maybe — кнопку нажали, а удалился ли он, не видно."""
    v, jd = (it.get("pub") or {}).get(f"youtube:{n}") or {}, W.item_dir(w["id"], it["id"]) / ".job"
    jd.mkdir(exist_ok=True)
    m = re.search(r"(?:youtu\.be/|[?&]v=|/shorts/|/video/)([\w-]{11})", str(v.get("url") or ""))
    titles = [(W.rj(jd / f"yt_meta_{n}.json", {}) or {}).get("title"), W.publish_meta(w, it, n)["title"]]      # название могли поменять уже после выхода
    own = str(v.get("msg") or "").startswith("уже там")                                # выкладывал сам владелец: когда, не знаем
    jf = jd / f"yt_delete_{n}.json"
    W.wj(jf, {"vid": m.group(1) if m else "", "titles": [t for t in titles if t], "at": "" if own else str(v.get("slot") or v.get("at") or "")[:16]})
    with W.O["TT_LOCK"]:
        try:
            return W.O["yt_run"](["delete", w["id"], str(jf)], 1200)
        except Exception as e:
            return {"ok": False, "msg": "YouTube Studio не ответила вовремя" if isinstance(e, subprocess.TimeoutExpired) else str(e)[:200], "maybe": isinstance(e, subprocess.TimeoutExpired)}


def _wipe(w: dict, iid: str) -> bool:
    """Удаляет прежний ролик с YouTube. True — можно загружать заново прямо сейчас."""
    import ahead
    wid, it = w["id"], W.item_get(w["id"], iid) or {}
    title, slot, gone, bad = it.get("title") or "ролик", "", 0, None
    for n in range(len(W.finals(wid, iid))):
        v = (it.get("pub") or {}).get(f"youtube:{n}") or {}
        if not v.get("ok"):
            continue
        edit(wid, iid, _put("youtube", cur=n, msg="удаляю прежний ролик…"))
        r = yt_delete(w, it, n)
        if r.get("maybe"):
            edit(wid, iid, _doubt(n, f"не понял, удалился ли прежний ролик. {ASK}"))
            W.log(f"{w['name']}: «{title}» — удаление с YouTube не подтвердилось: {str(r.get('msg'))[:150]}")
            W._notify(f"❓ {w['name']}: «{title}» — не понял, удалился ли прежний ролик с YouTube. {ASK}.")
            return False
        if not r.get("ok"):
            bad = str(r.get("msg") or "не получилось")[:200]
            break
        slot, gone = slot or (str(v["slot"])[:16] if ahead.future(v) else ""), gone + 1

        def off(x, n=n, vid=str(r.get("video_id") or "")):
            (x.get("pub") or {}).pop(f"youtube:{n}", None)
            (x.get("more") or {}).get("youtube", {}).pop("cur", None)
            if vid:
                x["yt_gone"] = [*(x.get("yt_gone") or []), vid][-20:]      # по ним статистика не примет прежний ролик за новый
        edit(wid, iid, off)
        W.log(f"{w['name']}: «{title}» удалён с YouTube, загружу заново")
    if bad:
        W.log(f"{w['name']}: «{title}» не удалён с YouTube — {bad}")
        W._notify(f"⚠️ {w['name']}: «{title}» не получилось удалить с YouTube: {bad}. " + ("Остальное загружу заново." if gone else "Прежний ролик на месте, второй раз не загружаю."))
    if not gone:
        edit(wid, iid, _drop("youtube"))
        return False

    def fresh(x):
        m = x.setdefault("more", {}).setdefault("youtube", {})
        for k in ("again", "cur"):
            m.pop(k, None)
        if slot:                                        # ролик ещё не вышел, а ждал в расписании — новый выйдет в то же время
            m.update(at=slot, state="wait", now=False, msg="")
    edit(wid, iid, fresh)
    return not slot


def login_ok(wid: str, plat: str):
    """Вход выполнен — всё, что ждало входа, возвращаем в очередь на свободные времена (не пачкой)."""
    w = W.ws_get(wid)
    if not w:
        return
    with W.LOCK:
        its = [i for i in sorted(W.items(wid), key=_order) if ((i.get("more") or {}).get(plat) or {}).get("state") == "login"]
        for it, s in zip(its, slots(w, plat, conf(w, plat)["times"], len(its), taken(w, plat))):
            edit(wid, it["id"], _put(plat, at=s.isoformat(timespec="minutes"), state="wait", tries=0, msg=""))


def _unsure(w: dict, t: dt.datetime):
    """Встал ли ролик в расписание соцсети, загрузчик так и не увидел, а время выхода прошло. Молча считать его вышедшим
    нельзя: возвращаем в список с вопросом «проверь сам» — владелец нажмёт «Уже там» или «Сейчас»."""
    past, names = (t - dt.timedelta(minutes=15)).isoformat(timespec="minutes"), {}
    for it in W.items(w["id"]):
        for plat in ("tiktok", "youtube"):                          # Instagram офис проверяет сам (ahead._watch)
            def bad(x, plat=plat):
                return [v for k, v in (x.get("pub") or {}).items() if k.startswith(plat + ":") and v.get("ok") and v.get("check") and str(v.get("slot") or "~") <= past]
            if not can(it) or not bad(it) or f"{w['id']}/{it['id']}" in W.STATE["publishing"]:
                continue

            def ask(x, plat=plat, bad=bad):
                vs = bad(x)
                for v in vs:
                    v["ok"] = False
                    v.pop("check", None)
                    v.pop("sched", None)
                if vs:
                    _put(plat, at=vs[0]["slot"], state="check", msg="не увидел, встал ли ролик в расписание — посмотри в соцсети, вышел ли он")(x)
            edit(w["id"], it["id"], ask)
            names.setdefault(plat, []).append(it.get("title") or "ролик")
    for plat, tt in names.items():
        W._notify(f"❓ {w['name']}: проверь, вышли ли в {NETS[plat]} ролики: {', '.join('«' + x + '»' for x in tt[:5])}{'…' if len(tt) > 5 else ''}. "
                  "Открой «Допубликовать» и нажми «Уже там» или «Сейчас».")


def tick(ws: list[dict]):
    """Каждый проход цехов: что пора выложить и что застряло."""
    import adbanner
    t = dt.datetime.now()
    for w in ws:
        if not w.get("active", True):
            continue
        _unsure(w, t)
        for plat in NETS:
            due, late = [], []
            for it in W.items(w["id"]):
                m = (it.get("more") or {}).get(plat)
                if not m:
                    continue
                key = f"{w['id']}/{it['id']}"
                if m.get("again") and m.get("state") == "busy" and key not in W.STATE["publishing"]:       # офис закрыли посреди удаления
                    edit(w["id"], it["id"], _drop(plat) if m.get("cur") is None else _doubt(m["cur"], f"офис закрылся, пока удалял прежний ролик. {ASK}"))
                elif m.get("state") == "busy" and key not in W.STATE["publishing"]:       # офис закрыли посреди загрузки
                    edit(w["id"], it["id"], _put(plat, state="check", msg="офис закрылся во время загрузки — посмотри в соцсети, вышел ли ролик"))
                elif m.get("state") == "wait" and str(m.get("at", "")) <= t.isoformat(timespec="minutes") and key not in W.STATE["publishing"] and key not in adbanner.BUSY:
                    old = dt.datetime.fromisoformat(m["at"]) < t - dt.timedelta(minutes=LATE)
                    (late if old and not m.get("now") else due).append((m["at"], it))
            if late:
                late.sort(key=lambda x: x[0])
                ss = slots(w, plat, conf(w, plat)["times"], len(late), taken(w, plat))
                for (_, it), s in zip(late, ss):
                    edit(w["id"], it["id"], _put(plat, at=s.isoformat(timespec="minutes")))
                W.log(f"{w['name']}: {NETS[plat]} — пропущено время выхода, перенёс роликов: {len(ss)}")
                W._notify(f"🕒 {w['name']}: в {NETS[plat]} не вышло в срок роликов: {len(ss)} — ПК был выключен или офис занят. "
                          f"Перенёс, ближайший выйдет {ss[0]:%d.%m в %H:%M}. Нужно, чтобы ПК в это время работал.")
            lane = f"more:{w['id']}:{plat}"
            if due and lane not in W.STATE["publishing"]:       # в одну соцсеть — по одному
                due.sort(key=lambda x: x[0])
                m, it = due[0][1]["more"][plat], due[0][1]
                if not m.get("now") and near(w, plat, it):
                    s = best(w, [plat], it["id"]).isoformat(timespec="minutes")
                    edit(w["id"], it["id"], _put(plat, at=s))
                    W.log(f"{w['name']}: «{it.get('title')}» — {NETS[plat]}: пауза между роликами, перенёс на {s.replace('T', ' ')}")
                    continue
                W.STATE["publishing"].add(lane)
                threading.Thread(target=_run, args=(w["id"], due[0][1]["id"], plat, lane), daemon=True).start()


def _run(wid: str, iid: str, plat: str, lane: str):
    key = f"{wid}/{iid}"
    if key in W.STATE["publishing"]:
        W.STATE["publishing"].discard(lane)
        return
    W.STATE["publishing"].add(key)
    hold, wiped = (wid, iid, plat, "again"), False
    try:
        w, it = W.ws_get(wid), W.item_get(wid, iid)
        if not w or not it or plat not in (it.get("more") or {}):
            return
        edit(wid, iid, _put(plat, state="busy", msg="выкладываю…"))
        W.desc_auto(wid, iid, plat)
        if it["more"][plat].get("again"):
            W.UPLOADS.add(hold)                                     # между удалением и загрузкой офис не перезапускается
            wiped = True
            if not _wipe(w, iid):
                return
            edit(wid, iid, _put(plat, msg="выкладываю…"))
        it = W.item_get(wid, iid) or it
        fs, bad = W.finals(wid, iid), None
        for n in missing(w, it, plat):
            try:
                r = W.publish_one(w, it, n, fs[n], plat)
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200]}
            if not r["ok"]:
                bad = r
                break

            def ok(x, n=n, r=r):
                x.setdefault("pub", {})[f"{plat}:{n}"] = {k: v for k, v in r.items() if k != "maybe"}
            edit(wid, iid, ok)
        nm, title = NETS[plat], it.get("title") or "ролик"
        if not bad:
            def done(x):
                _drop(plat)(x)
                if x.get("status") == "ready":                     # лежал готовым без площадок — теперь опубликован
                    x.update(status="done", done_at=W.now())
            edit(wid, iid, done)
            left = view(wid)
            wait = next(x["wait"] for x in left["nets"] if x["id"] == plat)
            W.log(f"{w['name']}: «{title}» " + ("переопубликован на YouTube" if wiped else f"теперь и в {nm}"))
            W._notify((f"🔁 {w['name']}: «{title}» переопубликован на YouTube." if wiped else f"📤 {w['name']}: «{title}» теперь и в {nm}.") + (f" Осталось в очереди: {wait}." if wait else ""))
            return
        msg = str(bad.get("msg") or "не вышел")[:300]
        m = ((W.item_get(wid, iid) or {}).get("more") or {}).get(plat) or {}
        tries = int(m.get("tries") or 0) + 1
        if bad.get("maybe"):
            edit(wid, iid, _put(plat, state="check", msg=msg))
        elif W.login_fail(msg):
            edit(wid, iid, _put(plat, state="login", msg=msg))
            W._notify(f"🔑 {w['name']}: чтобы выложить «{title}» в {nm}, нужен вход — «Настройки цеха → Публикация».")
        elif tries < 3:
            at = (dt.datetime.now() + dt.timedelta(minutes=1445 if "дневной лимит" in msg else 40)).isoformat(timespec="minutes")
            edit(wid, iid, _put(plat, state="wait", at=at, tries=tries, msg=msg))
        else:
            edit(wid, iid, _put(plat, state="failed", tries=tries, msg=msg))
            W._notify(f"⚠️ {w['name']}: «{title}» не вышел в {nm}: {msg[:120]}")
        W.log(f"{w['name']}: «{title}» в {nm} не вышел — {msg[:150]}")
    finally:
        W.UPLOADS.discard(hold)
        W.STATE["publishing"].discard(key)
        W.STATE["publishing"].discard(lane)
        if wiped:
            try:                                                    # просмотры прежнего ролика с карточки убираем
                W.O["chan_stats"].clips(W.ws_get(wid))
            except Exception as e:
                W.log(f"просмотры после переопубликации: {str(e)[:120]}")
