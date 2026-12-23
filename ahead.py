"""Планирование заранее: ролик загружается сразу и ставится в расписание самой соцсети — выйдет, даже если ПК выключен.

TikTok и YouTube умеют это всегда. Instagram — не у всех: раз в день пробуем на ролике, которому и так скоро выходить
(если Instagram время не учтёт и покажет ролик сразу, он выйдет максимум на час раньше). Получилось — планируем и дальше,
нет — проверим завтра. Что бы ни случилось, ролик не теряется: не встал в расписание — офис сам выложит его в назначенное время.

Запись о таком ролике: it["pub"]["tiktok:0"] = {"ok": True, "sched": True, "slot": "2026-12-23T18:00", …}; "check" — непонятно, встал ли."""
import datetime as dt
import threading

import repost as R
import studio_ws as W

HORIZON = {"tiktok": 9, "youtube": 14, "instagram": 14}        # дней вперёд (у TikTok предел — 10)
SOON = 50                   # минут: ближе — в расписание соцсети уже не успеть, офис выложит сам
TRY = (30, 75)              # Instagram проверяем на ролике, которому выходить через столько минут
QUIET = 3                   # минут без правок: дать дописать название и описание
MAX_DAY = {"tiktok": 15, "youtube": 10, "instagram": 8}         # роликов в сутки в расписание одной соцсети (только загруженные: сорванная попытка места не занимает)
TRIES = 3                   # после стольких неудач подряд говорим владельцу, но пробуем дальше — до самого срока
AGAIN = (10, 30, 60, 120, 180)          # через сколько минут пробуем этот ролик снова после неудачи
REST = (3, 3, 3, 15, 40, 90)            # пауза соцсети: сколько неудач подряд — столько и отдыхаем (минут)
VER = 4                     # загрузчик исправлен — прежние неудачные попытки и паузы не в счёт
LANE = "ahead"
LANE_IG = "ahead:ig"        # Instagram обходится без общего браузера и очереди за ним не ждёт
WAIT = 3 * 3600             # сколько ждём, пока браузер освободят каналы
CUR: dict = {}              # {(цех, ролик, соцсеть): "queue" | "up"} — чем заняты прямо сейчас


def _now() -> dt.datetime:
    return dt.datetime.now()


def _iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="minutes")


def on(w: dict) -> bool:
    return bool((w.get("publish") or {}).get("ahead", True))


def _file(wid: str):
    return W.ws_dir(wid) / "ahead.json"


def state(wid: str) -> dict:
    d = W.rj(_file(wid), {})
    return d if isinstance(d, dict) else {}


def _set(wid: str, plat: str, **kw):
    with W.LOCK:
        d = state(wid)
        d.setdefault(plat, {}).update(kw)
        W.wj(_file(wid), d)


def future(v: dict) -> bool:
    return bool(v.get("sched")) and str(v.get("slot", "")) > _iso(_now())


def note(it: dict) -> str:
    """Предупреждение к действиям с роликом, который уже лежит в расписании соцсети: отсюда его не снять."""
    s = {R.NETS[k.split(":")[0]]: v["slot"] for k, v in (it.get("pub") or {}).items() if k.split(":")[0] in R.NETS and future(v)}
    if not s:
        return ""
    t = min(s.values())
    return (f". Ролик уже стоит в расписании {', '.join(s)} на {t[8:10]}.{t[5:7]} в {t[11:]} — "
            "время там меняется и отменяется только в приложении самой соцсети")


def info(w: dict) -> dict:
    """Для настроек цеха: что умеет каждая соцсеть и что мешает."""
    st, out = state(w["id"]), {}
    for p in R.NETS:
        s = st.get(p) or {}
        if not on(w):
            out[p] = "выкладывает офис в назначенное время — ПК должен быть включён"
        elif p != "instagram" or s.get("can") == "yes":
            out[p] = "ролики встают в расписание соцсети заранее и выходят, даже если ПК выключен"
        elif s.get("can") == "wait":
            out[p] = "проверяю, выйдет ли запланированный ролик сам"
        elif s.get("can") == "no":
            out[p] = "запланировать пока нельзя — проверю снова на следующий день, а ролики выкладывает офис, когда ПК включён"
        else:
            out[p] = "проверю возможность планировать на ближайшем ролике, а пока выкладывает офис, когда ПК включён"
        if on(w) and p != "instagram" and s.get("err"):
            out[p] = f"{s['err_at'][8:10]}.{s['err_at'][5:7]} в {s['err_at'][11:16]} в расписание не встал: {s['err']}"
    return out


def _paused(s: dict) -> bool:
    return str(s.get("pause") or "") > _iso(_now()) and (s.get("pv") == VER or "лимит" in str(s.get("msg") or ""))


def _tried(it: dict, plat: str) -> dict:
    a = (it.get("ahead") or {}).get(plat) or {}
    return a if a.get("v") == VER else {}


def _full(s: dict, plat: str) -> str:
    """За сутки уже положили в расписание сколько можно — когда продолжим (пусто — место есть)."""
    day, ups = dt.timedelta(days=1), sorted(s.get("ups") or [])
    k = MAX_DAY[plat]
    at = _iso(dt.datetime.fromisoformat(ups[-k]) + day) if len(ups) >= k else ""
    return at if at > _iso(_now()) else ""


def wait_why(w: dict, it: dict, k: str, at: str, s: dict) -> dict:
    """Ролик ещё не в расписании соцсети: когда туда встанет и что мешает."""
    t, a, x = _now(), _tried(it, k), {"st": "soon", "at": "", "msg": ""}
    try:
        out = dt.datetime.fromisoformat(at)
    except ValueError:
        return x
    left, cur = (out - t).total_seconds() / 60, CUR.get((w["id"], it["id"], k))
    pause = str(s["pause"]) if _paused(s) else ""
    if cur:
        x["st"] = cur
    elif not R.ready(w, k):
        x["st"] = "login"
    elif not on(w):
        x.update(st="self", msg="планирование заранее выключено в настройках цеха")
    elif left < SOON:
        x.update(st="self", msg=str(a.get("msg") or ""))
    elif k == "instagram" and s.get("can") != "yes":
        x.update(st="self", msg="планировать Instagram пока не даёт — проверяю это раз в день" if s.get("can") == "no" else "проверяю, даёт ли Instagram планировать")
    elif left > HORIZON[k] * 1440:
        x.update(st="later", at=_iso(out - dt.timedelta(days=HORIZON[k])))
    elif str(a.get("next") or "") > _iso(t) or pause > _iso(t + dt.timedelta(minutes=10)):
        x.update(st="retry" if a.get("n") else "later", at=max(str(a.get("next") or ""), pause), msg=str(a.get("msg") or s.get("msg") or s.get("err") or ""))
    elif not a.get("now") and _full(s, k):
        x.update(st="later", at=_full(s, k), msg=f"за сутки в {R.NETS[k]} уже загружено роликов: {MAX_DAY[k]} — больше за раз соцсеть может принять за спам")
    else:
        x["msg"] = str(a.get("msg") or "")
    if x["st"] in ("retry", "later") and x["at"] > _iso(out - dt.timedelta(minutes=SOON)):
        x.update(st="self", at="")
    return x


def plan(w: dict, it: dict, st: dict | None = None) -> list[dict]:
    """Для карточки ролика, который ждёт выхода: что с ним в каждой соцсети прямо сейчас."""
    if it.get("status") != "pub_wait" or not it.get("pub_at"):
        return []
    st, p = state(w["id"]) if st is None else st, W.ws_for(w, it).get("publish") or {}
    try:
        dt.datetime.fromisoformat(it["pub_at"])
    except ValueError:
        return []
    out = []
    for k, name in R.NETS.items():
        if not p.get(k):
            continue
        x = {"net": k, "name": name, "st": "soon", "at": "", "msg": ""}
        have = [v for q, v in (it.get("pub") or {}).items() if q.startswith(k + ":") and v.get("ok")]
        if have and not R.missing(w, it, k):
            f = next((v for v in have if future(v)), None)
            x.update(st="check" if f and f.get("check") else "sched" if f else "out", at=(f or have[0]).get("slot") or have[0].get("at", ""), msg=f["msg"] if f and f.get("check") else "")
            if f and str(f.get("slot"))[:16] == it["pub_at"][:16]:
                x["at"] = ""                                # время то же, что у ролика, — второй раз не пишем
        else:
            x.update(wait_why(w, it, k, it["pub_at"], st.get(k) or {}))
        out.append(x)
    return out


def push(wid: str, iid: str) -> str:
    """Кнопка «Поставить в расписание сейчас»: без пауз и счёта прежних попыток."""
    w, it = W.ws_get(wid), W.item_get(wid, iid)
    todo = [x for x in plan(w, it) if x["net"] != "instagram" and x["st"] in ("soon", "retry", "self", "login", "later")] if w and it else []
    if not todo:
        return "Ставить нечего: где можно, ролик уже в расписании"
    if not on(w):
        return "Включи в настройках цеха «Ставить ролики в расписание соцсети заранее»"
    if dt.datetime.fromisoformat(it["pub_at"]) < _now() + dt.timedelta(minutes=SOON):
        return "До выхода меньше часа — в назначенное время выложу сам"
    if all(x["st"] == "login" for x in todo):
        return "Сначала войди: " + ", ".join(x["name"] for x in todo) + " — «Настройки цеха → Куда публиковать»"
    go = [x for x in todo if x["st"] != "login" and dt.datetime.fromisoformat(it["pub_at"]) <= _now() + dt.timedelta(days=HORIZON[x["net"]])]
    if not go:
        return "Так далеко вперёд соцсеть не планирует — поставлю в расписание ближе к дате"

    def fn(i):
        for x in go:
            i.setdefault("ahead", {})[x["net"]] = {"v": VER, "now": True}
    R.edit(wid, iid, fn)
    for x in go:
        _set(wid, x["net"], pause="", msg="", bad=0)
    return "Ставлю в расписание: " + ", ".join(x["name"] for x in go) + (". Браузер сейчас занят другой загрузкой — начну сразу после неё" if W.O["TT_LOCK"].locked() else ". Это займёт несколько минут")


def push_more(wid: str, plat: str, iid: str = "") -> str:
    """То же для допубликации: один ролик или все, что ждут своего времени в этой соцсети."""
    w, nm = W.ws_get(wid), R.NETS[plat]
    if not on(w):
        return "Включи в настройках цеха «Ставить ролики в расписание соцсети заранее»"
    if plat == "instagram" and (state(wid).get(plat) or {}).get("can") != "yes":
        return "Instagram пока не даёт планировать — выложу сам в назначенное время"
    if not R.ready(w, plat):
        return f"Сначала войди: {nm} — «Настройки цеха → Куда публиковать»"
    t = _now()
    wait = [(at, it) for at, k, it, src in _pending(w) if k == plat and src == "more" and (not iid or it["id"] == iid)]
    go = [it for at, it in wait if t + dt.timedelta(minutes=SOON) <= dt.datetime.fromisoformat(at) <= t + dt.timedelta(days=HORIZON[plat])]
    if not go:
        return "Ставить нечего: где можно, ролик уже в расписании" if not wait else \
            "До выхода меньше часа — в назначенное время выложу сам" if dt.datetime.fromisoformat(wait[0][0]) < t + dt.timedelta(hours=1) else \
            "Так далеко вперёд соцсеть не планирует — поставлю в расписание ближе к дате"
    for it in go:
        R.edit(wid, it["id"], lambda i: i.setdefault("ahead", {}).update({plat: {"v": VER, "now": True}}))
    _set(wid, plat, pause="", msg="", bad=0)
    return (f"Ставлю в расписание {nm}" + (f" роликов: {len(go)}, по одному" if len(go) > 1 else "")
            + (". Браузер сейчас занят другой загрузкой — начну сразу после неё" if W.O["TT_LOCK"].locked() else ". На один ролик уходит несколько минут"))


def _pending(w: dict) -> list[tuple]:
    """(время, соцсеть, ролик, откуда) — всё, что ждёт публикации: новые ролики и допубликация."""
    out = []
    for it in W.items(w["id"]):
        p = W.ws_for(w, it).get("publish") or {}
        if it.get("status") == "pub_wait" and it.get("pub_at"):
            out += [(it["pub_at"], k, it, "new") for k in R.NETS if p.get(k) and R.missing(w, it, k)]
        for k, m in (it.get("more") or {}).items():
            if k in R.NETS and m.get("state") == "wait" and m.get("at") and R.missing(w, it, k):
                out.append((m["at"], k, it, "more"))
    return sorted(out, key=lambda x: x[0])


def _may(w: dict, st: dict, at: str, plat: str, it: dict, src: str, quiet: bool = True) -> bool:
    t, s = _now(), st.get(plat) or {}
    try:
        left = (dt.datetime.fromisoformat(at) - t).total_seconds() / 60
    except ValueError:
        return False
    a = _tried(it, plat)
    if _paused(s) or str(a.get("next") or "") > _iso(t) or not R.ready(w, plat):
        return False
    if a.get("now") and plat != "instagram":
        return SOON <= left <= HORIZON[plat] * 1440
    if _full(s, plat):
        return False
    if plat == "instagram" and s.get("can") != "yes":
        return s.get("can") != "wait" and str(s.get("next") or "") <= _iso(t) and TRY[0] <= left <= TRY[1]
    if quiet and src == "new" and str(it.get("updated") or "") > _iso(t - dt.timedelta(minutes=QUIET)):
        return False
    return SOON <= left <= HORIZON[plat] * 1440


def tick(ws: list[dict]):
    """Один ролик за раз: браузер общий, и публикация «в срок» всегда важнее. Браузер занят каналами — встаём за ними
    в очередь: раньше цех просто пропускал ход, и при частых загрузках каналов его ролики не попадали в расписание вовсе."""
    import adbanner
    busy = W.STATE["publishing"]
    if LANE in busy and LANE_IG in busy:
        return
    t = _now()
    for w in ws:
        if not w.get("active", True):
            continue
        st = state(w["id"])
        for x in (st.get("instagram") or {}).get("watch") or []:
            if x["next"] <= _iso(t):
                if LANE_IG not in busy:
                    _start(LANE_IG, _watch, w["id"], x)
                break
    todo = [(at, plat, w, it, src) for w in ws if w.get("active", True) and on(w) for at, plat, it, src in _pending(w)]
    if any(at <= _iso(t + dt.timedelta(minutes=10)) and plat != "instagram" for at, plat, *_ in todo):
        return                                              # вот-вот публикация в срок — браузер нужен ей (Instagram выкладывается без него)
    sts = {}
    for at, plat, w, it, src in sorted(todo, key=lambda x: (not _tried(x[3], x[1]).get("now"), x[0])):
        lane = LANE_IG if plat == "instagram" else LANE
        if lane in busy:
            continue
        key = f"{w['id']}/{it['id']}"
        if key in busy or key in adbanner.BUSY:
            continue
        if _may(w, sts.setdefault(w["id"], state(w["id"])), at, plat, it, src):
            _start(lane, _run, w["id"], it["id"], plat, src)


def _start(lane: str, fn, *a):
    W.STATE["publishing"].add(lane)

    def go():
        try:
            fn(*a)
        except Exception as e:
            W.log(f"планирование заранее: {type(e).__name__}: {str(e)[:150]}")
        finally:
            W.STATE["publishing"].discard(lane)
    threading.Thread(target=go, daemon=True).start()


def _tomorrow() -> str:
    return _iso(dt.datetime.combine(dt.date.today() + dt.timedelta(days=1), dt.time(0, 5)))


def _run(wid: str, iid: str, plat: str, src: str):
    """Сначала текст, потом очередь за браузером: пока ждём, ролик свободен — владелец может его поправить или выложить сразу."""
    lock = W.O["TT_LOCK"] if plat != "instagram" else None
    CUR[(wid, iid, plat)] = "queue"
    try:
        if not (W.item_get(wid, iid) or {}).get("desc_owner"):
            W.desc_auto(wid, iid, plat)
        if lock and not lock.acquire(timeout=WAIT):
            return
        try:
            CUR[(wid, iid, plat)] = "up"
            _load(wid, iid, plat, src)
        finally:
            if lock:
                lock.release()
    finally:
        CUR.pop((wid, iid, plat), None)


def _load(wid: str, iid: str, plat: str, src: str):
    key = f"{wid}/{iid}"
    if key in W.STATE["publishing"]:
        return
    W.STATE["publishing"].add(key)
    try:
        w, it = W.ws_get(wid), W.item_get(wid, iid)
        now_ = [x for x in _pending(w) if x[1] == plat and x[2]["id"] == iid and x[3] == src] if w and it else []
        if not now_ or not _may(w, state(wid), now_[0][0], plat, now_[0][2], src, False):
            return                                          # пока ждали очереди, владелец всё поменял
        at, nm, title = now_[0][0], R.NETS[plat], it.get("title") or "ролик"
        if it.get("ad_wait"):
            import adbanner
            adbanner.apply(w, it)
            R.edit(wid, iid, lambda x: (x.pop("ad_wait", None), x.update(ad=it.get("ad"))))
        if src == "more":
            R.edit(wid, iid, R._put(plat, state="busy", msg="ставлю в расписание соцсети…"))
        it = W.item_get(wid, iid) or it
        fs, bad, when = W.finals(wid, iid), None, dt.datetime.fromisoformat(at)
        for n in R.missing(w, it, plat):
            try:
                r = W.publish_one(w, it, n, fs[n], plat, when, True)
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200]}
            _log(wid, plat, None if r.get("late") else bool(r["ok"] or r.get("maybe")))
            if not r["ok"] and not r.get("maybe"):
                bad = r
                break
            if r["ok"] and not r.get("sched"):                      # соцсеть время не учла — ролик уже вышел
                rec = r
            else:
                rec = dict(r, ok=True, sched=True, slot=at, at=at,
                           msg=r["msg"] if r.get("maybe") else f"стоит в расписании {nm}")
                if rec.pop("maybe", None):
                    rec["check"] = True
                    W._notify(f"❓ {w['name']}: «{title}» — не увидел, встал ли ролик в расписание {nm}. Проверь там сам, второй раз не выкладываю.")

            def ok(x, n=n, rec=rec):
                x.setdefault("pub", {})[f"{plat}:{n}"] = rec
            R.edit(wid, iid, ok)
            if plat == "instagram":
                _ig_after(wid, iid, n, rec, at)
        if not bad:
            def done(x):
                (x.get("ahead") or {}).pop(plat, None)
                _set(wid, plat, err="")
                if src == "more":
                    R._drop(plat)(x)
                    if x.get("status") == "ready":
                        x.update(status="done", done_at=W.now())
            R.edit(wid, iid, done)
            W.log(f"{w['name']}: «{title}» — {nm}, {at.replace('T', ' ')}")
            return
        _failed(w, wid, iid, plat, src, str(bad.get("msg") or "")[:300], bad)
    finally:
        W.STATE["publishing"].discard(key)


def _log(wid: str, plat: str, good: bool | None):
    """good: ролик загружен · False — сорвалось · None — не успели и начать (ничья вина)."""
    s, t = state(wid).get(plat) or {}, _now()
    ups = [x for x in s.get("ups") or [] if x > _iso(t - dt.timedelta(days=1))] + ([_iso(t)] if good else [])
    bad = 0 if good else int(s.get("bad") or 0) + (good is False)
    _set(wid, plat, pv=VER, ups=ups, bad=bad, pause=_iso(t + dt.timedelta(minutes=REST[min(bad, len(REST) - 1)])))


def _failed(w: dict, wid: str, iid: str, plat: str, src: str, msg: str, r: dict):
    """Не встал в расписание — не беда: время выхода не трогаем, офис выложит сам."""
    t, nm = _now(), R.NETS[plat]

    def fn(x):
        a = x.setdefault("ahead", {}).setdefault(plat, {})
        n = (a.get("n", 0) if a.get("v") == VER else 0) + (0 if r.get("late") else 1)
        a.pop("now", None)
        a.update(v=VER, n=n, next=_iso(t + dt.timedelta(minutes=AGAIN[max(0, min(n, len(AGAIN)) - 1)])), msg=msg)
        m = (x.get("more") or {}).get(plat)
        if src == "more" and m:
            m.update(state="wait", msg="")
    R.edit(wid, iid, fn)
    if not r.get("late"):
        _set(wid, plat, err=msg, err_at=_iso(t))
        x = W.item_get(wid, iid) or {}
        if plat != "instagram" and not W.login_fail(msg) and ((x.get("ahead") or {}).get(plat) or {}).get("n") == TRIES \
                and str((state(wid).get(plat) or {}).get("told") or "") < _iso(t - dt.timedelta(hours=6)):        # не по сообщению на каждый ролик
            _set(wid, plat, told=_iso(t))
            W._notify(f"⚠️ {w['name']}: «{x.get('title') or 'ролик'}» не встал в расписание {nm} после трёх попыток: {msg[:160]}. "
                      "Пробую дальше, а не встанет — выложу сам в назначенное время, ПК должен быть включён.")
    if r.get("limit"):                                      # суточный лимит загрузок канала
        _set(wid, plat, pv=VER, pause=_iso(t + dt.timedelta(hours=24)), msg=msg)
    elif W.login_fail(msg):
        _set(wid, plat, pv=VER, pause=_iso(t + dt.timedelta(hours=6)), msg=msg)
        W._notify(f"🔑 {w['name']}: чтобы поставить ролики в расписание {nm}, нужен вход — «Настройки цеха → Куда публиковать».")
    elif plat == "instagram" and not r.get("late"):
        _set(wid, plat, can="no", next=_tomorrow(), msg=msg)
    W.log(f"{w['name']}: {nm} — в расписание не встал, выложу сам в назначенное время ({msg[:120]})")


# ---------- Instagram: поверил — проверь

def _ig_after(wid: str, iid: str, n: int, rec: dict, at: str):
    if not rec.get("sched"):
        return _set(wid, "instagram", can="no", next=_tomorrow(), msg="Instagram не учёл время и показал ролик сразу")
    s = state(wid).get("instagram") or {}
    w8 = {"iid": iid, "k": f"instagram:{n}", "pk": rec.get("pk", ""), "slot": at, "n": 0,
          "next": _iso(dt.datetime.fromisoformat(at) + dt.timedelta(minutes=12))}
    _set(wid, "instagram", can="yes" if s.get("can") == "yes" else "wait", watch=(s.get("watch") or []) + [w8])


def _watch(wid: str, x: dict):
    """Время вышло — смотрим, появился ли ролик в аккаунте на самом деле."""
    w, it = W.ws_get(wid), W.item_get(wid, x["iid"])
    r = W.ig_seen(w, it, x) if w and it else {"seen": None, "gone": True}

    def put(rest):
        with W.LOCK:
            cur = (state(wid).get("instagram") or {}).get("watch") or []
            _set(wid, "instagram", watch=[y for y in cur if (y["iid"], y["k"]) != (x["iid"], x["k"])] + rest)
    if r.get("gone"):
        put([])
        if (state(wid).get("instagram") or {}).get("can") == "wait":
            _set(wid, "instagram", can="", next="")
        return
    if r.get("seen"):
        put([])
        _set(wid, "instagram", can="yes", msg="")

        def ok(i):
            v = (i.get("pub") or {}).get(x["k"])
            if v:
                v.pop("check", None)
                v["msg"] = f"instagram.com/reel/{r['code']}" if r.get("code") else v["msg"]
        R.edit(wid, x["iid"], ok)
        return
    if x["n"] < (8 if r.get("seen") is None else 2):        # нет связи — ждём дольше; ролика нет — ещё пара проверок
        put([dict(x, n=x["n"] + 1, next=_iso(_now() + dt.timedelta(minutes=30)))])
        return
    put([])
    if r.get("seen") is None:                               # посмотреть так и не вышло — ничего не утверждаем
        if (state(wid).get("instagram") or {}).get("can") == "wait":
            _set(wid, "instagram", can="no", next=_tomorrow(), msg="не получилось проверить")
        return
    _set(wid, "instagram", can="no", next=_tomorrow(), msg="запланированный ролик не вышел")
    miss = "Instagram принял ролик, но в назначенное время он не появился"

    def lost(i):
        v = (i.get("pub") or {}).get(x["k"])
        if v:
            v.update(ok=False, msg=miss)
            v.pop("sched", None)
        if i.get("status") in ("done", "ready"):
            i.setdefault("more", {})["instagram"] = {"at": x["slot"], "state": "check", "msg": miss}
    R.edit(wid, x["iid"], lost)
    W._notify(f"❓ {w['name']}: «{it.get('title') or 'ролик'}» — {miss}. Открой ролик и нажми «Уже там» или «Сейчас».")


def login_ok(wid: str, plat: str):
    if (state(wid).get(plat) or {}).get("pause"):
        _set(wid, plat, pause="")
