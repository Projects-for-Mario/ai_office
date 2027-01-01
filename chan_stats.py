"""Статистика каналов: подписчики и просмотры по площадкам — для карточек цехов и под каждым роликом.

Считаем в фоне и редко (раз в несколько часов), карточки читают готовый файл — страница офиса от этого не тормозит.
YouTube — открытые страницы канала и лента RSS (без браузера), а точные числа — из YouTube Studio канала; TikTok — свой профиль в уже выполненном входе,
Instagram — сохранённая сессия. У каналов с агентом берём то, что агент уже собрал в свою базу.
Неделя и месяц YouTube: день, который уже посчитала аналитика Студии, — её число; остальные дни — свой счёт (см. _whole и lately).
Соцсеть отдаёт только последние ролики, поэтому просмотры каждого увиденного ролика остаются в файле («seen»): из них складываются
общее число просмотров и числа под роликами цеха."""
import datetime as dt
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

O: dict = {}
EVERY = {"youtube": 4, "yt_studio": 8, "tiktok": 6, "instagram": 8, "facebook": 12}          # часов между обновлениями
PAID = 4                                                       # цеху платят за просмотры — смотрим все площадки чаще
AGAIN = 2                                                      # через сколько часов повторить, если не получилось
NAMES = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
BUSY: set[str] = set()
CACHE: dict = {}
SAVE = threading.Lock()
KEEP = 3000                                                    # столько роликов помним у каждой соцсети


def num(t) -> int | None:
    """«1,2 тыс.», «12.5K», «1 234» → число"""
    m = re.search(r"([\d][\d.,\s\u00a0\u202f]*)\s*(тыс|тис|млн|млрд|K|M|B)?", str(t or ""), re.I)
    if not m:
        return None
    k = {"тыс": 1e3, "тис": 1e3, "k": 1e3, "млн": 1e6, "m": 1e6, "млрд": 1e9, "b": 1e9}.get((m.group(2) or "").lower())
    s = re.sub(r"[\s\u00a0\u202f]", "", m.group(1)).strip(".,")
    try:
        return int(float(s.replace(",", ".")) * k) if k else int(re.sub(r"[.,]", "", s))
    except ValueError:
        return None


def _file(kind: str, xid: str) -> Path:
    d = O["studio_ws"].ws_dir(xid) if kind == "ws" else O["BASE"] / "data" / "chan_stats"
    return d / ("chan_stats.json" if kind == "ws" else f"{re.sub(r'[^A-Za-z0-9_-]', '_', xid)}.json")


def load(kind: str, xid: str) -> dict:
    f = _file(kind, xid)
    try:
        mt = f.stat().st_mtime
        c = CACHE.get(str(f))
        if not c or c[0] != mt:
            c = CACHE[str(f)] = (mt, json.loads(f.read_text(encoding="utf-8")))
        return c[1]
    except (OSError, ValueError):
        return {}


def save(kind: str, xid: str, net: str, data: dict):
    with SAVE:                                                   # соцсети одного цеха собираются в разных потоках, а файл у них общий
        _save(kind, xid, net, data)


def _save(kind: str, xid: str, net: str, data: dict):
    s = json.loads(json.dumps(load(kind, xid) or {}))
    old = s.setdefault("nets", {}).get(net) or {}
    vids, daily = data.pop("all", None) or data.get("videos") or [], data.pop("daily", None)
    if not data.get("err"):
        k = "youtube" if net == "yt_studio" else net
        box, days = s.setdefault("seen", {}).setdefault(k, {}), s.setdefault("days", {})
        _twins(box, days, k, vids)
        late: dict = {}
        gain, first = _seen(box, vids, late, str(data.get("at") or ""))
        if k == "youtube":
            _whole(s, box, days, gain, first, data)
            s["daily"] = daily or s.get("daily")
            _exact(s, k, s["daily"])
        else:
            new: dict = {}
            for i in first:
                new[str(box[i][2])[:10]] = new.get(str(box[i][2])[:10], 0) + box[i][0]
            for since, n in late.items():
                _days(days, k, n, {}, since)
            _days(days, k, 0, new, "")
    if data.get("err") and old.get("at"):                        # не получилось — прошлые числа остаются
        data = dict(old, tried=data["tried"], err=data["err"])
    s["nets"][net] = data
    _write(kind, xid, s)


def _write(kind: str, xid: str, s: dict):
    f = _file(kind, xid)
    f.parent.mkdir(parents=True, exist_ok=True)
    t = f.with_suffix(".tmp")
    t.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    t.replace(f)


def _vkey(v: dict) -> str:
    """Один и тот же ролик в разных ответах соцсети — под одним именем"""
    m = re.search(r"(?:youtu\.be/|[?&]v=|/shorts/|/video/|/reel/|/p/)([\w-]{5,})", str(v.get("url") or ""))
    return m.group(1) if m else re.sub(r"\W+", "", f"{v.get('title') or ''}")[:40].lower() + "@" + str(v.get("at") or "")[:10]


def _twins(box: dict, days: dict, net: str, vids: list[dict]):
    """Раньше ролик приходил без ссылки и лёг в копилку под названием, теперь пришёл со своим номером — это один ролик, второй раз не считаем."""
    for v in vids:
        k, t = _vkey(v), _vkey(dict(v, url=""))
        if k == t or t not in box or t.startswith("@"):
            continue
        x = box.pop(t)
        if k not in box and len({_vkey(o) for o in vids if _vkey(dict(o, url="")) == t}) == 1:      # два ролика с одной подписью за день — чей был счёт, не узнать
            box[k] = x
            continue
        n, d = (x[0] or 0) - (x[4] if len(x) > 4 else 0), days.get(str(x[2])[:10]) or {}
        if n > 0 and d.get(net):
            d[net] = max(0, d[net] - n)


def loc(t: str) -> str:
    """YouTube и Instagram отдают время по Гринвичу, а дни и расписание у нас местные"""
    try:
        return dt.datetime.fromisoformat(str(t)[:16]).replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None).isoformat(timespec="minutes")
    except ValueError:
        return ""


def _seen(box: dict, vids: list[dict], late: dict | None = None, at_: str = "") -> tuple[int, list[str]]:
    """Просмотры только растут: соцсеть иногда отдаёт старое число — берём большее. {имя: [просмотры, текст, время, ссылка, старт, округлено]}
    Округлённое число («1,2 тыс.») годится только для первой встречи, прирост по нему не считаем; время «3 недели назад» точное не затирает.
    late — прирост по времени, когда число ролика менялось в прошлый раз: старый ролик могли не читать неделями, и всё набранное за это
    время — не сегодняшние просмотры. Когда читали, неизвестно — прирост относим ко дню выхода (в «старт»).
    Ответ: сколько прибавили уже знакомые ролики и кого увидели впервые."""
    gain, first = 0, []
    for v in vids:
        k = _vkey(v)
        o = box.get(k) or [None, "", "", ""]
        o = list(o) + [0, 0, ""][len(o) - 4:]
        was = o[0]
        n, near = v.get("views"), bool(v.get("near"))
        if n is None or (near and o[0] is not None) or (o[0] is not None and not o[5] and n <= o[0]):
            n = o[0]
        elif o[0] is None:
            first.append(k)
            o[5] = int(near)
        elif o[5]:                                               # узнали точное число вместо округлённого
            o[4], o[5] = n if o[4] else 0, 0
        else:
            gain += n - o[0]
            if o[6] and late is not None:
                late[o[6]] = late.get(o[6], 0) + n - o[0]
            elif late is not None:
                o[4] = (o[4] or 0) + n - o[0]
        if n != was:
            o[6] = at_
        at = (o[2] or v.get("at")) if v.get("guess") else (v.get("at") or o[2])
        box[k] = [n, v.get("title") or o[1], at or "", v.get("url") or o[3], *o[4:]]
    for k in sorted(box, key=lambda k: str(box[k][2]), reverse=True)[KEEP:]:
        box.pop(k)
    return gain, [k for k in first if k in box]


def _whole(s: dict, box: dict, days: dict, gain: int, first: list[str], data: dict):
    """YouTube: общий счётчик канала точный, но отстаёт на день-два, а ролики в Студии свежие. Всего = что больше: счётчик или прошлое
    число + прирост роликов. Насколько выросло «всего» — столько просмотров и прибавилось с прошлой проверки.
    Ролики, вышедшие до начала подсчёта, приносят «старт» — просмотры, набранные до нас; lately() относит их ко дню выхода."""
    at, w = data.get("at") or dt.datetime.now().isoformat(timespec="minutes"), data.get("views_all")
    m = s.setdefault("mark", {}).get("youtube")
    if not m:                                                    # первый подсчёт, в том числе после версии, где месяц складывался из 15 роликов
        for d in days.values():
            d.pop("youtube", None)
        for x in box.values():
            x[4:5] = [x[0] or 0]
        s["mark"]["youtube"] = {"from": at[:10], "at": at, "w": w, "t": max(w or 0, sum(x[0] or 0 for x in box.values()))}
        return
    t = m["t"]
    for k in first:
        x = box[k]
        if x[2][:10] < m["from"]:
            x[4] = x[0]
            t += x[0] if m["w"] is None and w is None else 0     # счётчик канала старые ролики уже учёл
        else:
            gain += x[0]
    if w is not None and m["w"] is not None and w < m["w"] * 0.98:                          # владелец удалил ролики
        t = max(w, t - (m["w"] - w), sum(x[0] or 0 for x in box.values()))
    now = max(t + gain, w or 0)
    _days(days, "youtube", now - t if m["w"] is not None or w is None else min(gain, now - t), {}, m["at"])      # счётчик появился впервые — это не прирост
    m.update(at=at, t=now, w=m["w"] if w is None else w)


def _exact(s: dict, net: str, daily: dict | None):
    """Просмотры по дням из аналитики Студии. Верим, только если это похоже на правду: не меньше недели, а сумма не больше всех просмотров
    канала. Последние дни аналитика досчитывает не сразу: нули в конце — это «ещё не знаю»."""
    today = dt.date.today()
    d = {k: int(v) for k, v in sorted((daily or {}).items()) if re.fullmatch(r"\d{4}-\d\d-\d\d", str(k)) and str(v).isdigit() and k < today.isoformat()}
    while d and not d[last := max(d)] and last > (today - dt.timedelta(days=5)).isoformat():
        d.pop(last)
    if len(d) < 7 or s["mark"][net]["w"] is None or not 0 < sum(d.values()) <= s["mark"][net]["t"] * 1.1 + 50:
        return
    edge = (today - dt.timedelta(days=62)).isoformat()
    box = s.setdefault("exact", {})
    box[net] = {k: v for k, v in sorted({**(box.get(net) or {}), **d}.items()) if k >= edge}


def _days(days: dict, net: str, gain: int, new: dict, since: str):
    """Просмотры по дням → {"2026-12-23": {"tiktok": 120}}. Прирост делим на дни, прошедшие с прошлой проверки (ПК мог быть выключен);
    ролик, который видим впервые, — это просмотры с его выхода."""
    now = dt.datetime.now()
    add = lambda d, n: days.setdefault(d, {}).__setitem__(net, days.get(d, {}).get(net, 0) + n) if n > 0 else None      # noqa: E731
    try:
        t0 = min(max(dt.datetime.fromisoformat(since), now - dt.timedelta(days=62)), now)
    except ValueError:
        t0 = now
    span, left, t = max(1.0, (now - t0).total_seconds()), gain, t0
    while t.date() < now.date() and left > 0:
        end = dt.datetime.combine(t.date() + dt.timedelta(days=1), dt.time())
        n = int(gain * (end - t).total_seconds() / span)
        add(t.date().isoformat(), n)
        left, t = left - n, end
    add(now.date().isoformat(), left)
    edge = (now - dt.timedelta(days=62)).date().isoformat()
    for d, n in new.items():
        if re.fullmatch(r"\d{4}-\d\d-\d\d", d) and edge <= d:
            add(min(d, now.date().isoformat()), n)
    for d in [d for d in days if d < edge]:
        days.pop(d)


def lately(s: dict, net: str, at: str = "") -> dict:
    """Просмотры с понедельника и с первого числа. None — в этой соцсети ещё не считали или с тех пор не проверяли"""
    box, today, now = (s.get("seen") or {}).get(net), dt.date.today(), dt.datetime.now()
    if not box:
        return {"week": None, "month": None}
    mon, first = (today - dt.timedelta(days=today.weekday())).isoformat(), today.replace(day=1).isoformat()
    per = {k: v.get(net, 0) for k, v in (s.get("days") or {}).items()}
    for x in box.values():
        if len(x) > 4 and x[4]:
            per[str(x[2])[:10]] = per.get(str(x[2])[:10], 0) + x[4]
    per.update((s.get("exact") or {}).get(net) or {})
    old = bool(at) and at < (now - dt.timedelta(hours=36)).isoformat(timespec="minutes")
    cap = total(s, net)[0] or 0
    res = {k: None if old and at[:10] < d0 else min(cap, sum(v for d, v in per.items() if d >= d0)) for k, d0 in (("week", mon), ("month", first))}
    return {k: None if old and not v else v for k, v in res.items()}      # давно не проверяли — ноль значит «не знаем», а не «никто не смотрел»


def seen(s: dict, net: str) -> list[dict]:
    return [{"id": k, "views": x[0], "title": x[1], "at": x[2], "url": x[3]} for k, x in ((s.get("seen") or {}).get(net) or {}).items()]


def total(s: dict, net: str) -> tuple[int | None, int]:
    """Все просмотры в соцсети и по скольким роликам они посчитаны. У YouTube есть точное число за всё время канала (роликов — 0)."""
    m = (s.get("mark") or {}).get(net)
    vids = [v for v in seen(s, net) if v["views"] is not None]
    if m and (vids or m["w"] is not None):
        return m["t"], 0 if m["w"] is not None else len(vids)
    mine = sum(v["views"] for v in vids) if vids else None
    whole = ((s.get("nets") or {}).get(net) or {}).get("views_all")
    return (whole, 0) if whole is not None and whole >= (mine or 0) else (mine, len(vids))


def _get(url: str) -> str:
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                                             "Accept-Language": "en-US,en;q=0.8", "Cookie": "SOCS=CAI; CONSENT=YES+1"})
    with urllib.request.urlopen(r, timeout=25) as x:
        return x.read(6_000_000).decode("utf-8", "replace")


def yt_head(page: str) -> str:
    """Шапка канала. Ниже на странице бывают чужие каналы со своими подписчиками — их числа брать нельзя."""
    for k in ('"pageHeaderRenderer"', '"c4TabbedHeaderRenderer"'):
        if (i := page.find(k)) >= 0:
            return page[i:i + 30000]
    return page


def yt_parse(rss: str, page: str = "") -> dict:
    page = yt_head(page)
    ns = {"a": "http://www.w3.org/2005/Atom", "m": "http://search.yahoo.com/mrss/", "yt": "http://www.youtube.com/xml/schemas/2015"}
    vids = []
    for e in ET.fromstring(rss).findall("a:entry", ns):
        st = e.find("m:group/m:community/m:statistics", ns)
        vids.append({"title": (e.findtext("a:title", "", ns) or "")[:90], "views": int(st.get("views") or 0) if st is not None else 0,
                     "at": loc(e.findtext("a:published", "", ns)), "url": "https://youtu.be/" + (e.findtext("yt:videoId", "", ns) or "")})
    m = re.search(r'"([\d.,]+\s?[KMB]?) subscribers?"', page) or re.search(r'content":"([\d.,]+\s?[KMB]?) subscribers?', page) \
        or re.search(r'"([\d.,\s\u00a0]+(?:тыс\.?|тис\.?|млн)?)[\s\u00a0]*(?:подписчик|підписник|Abonnent)', page)
    return {"followers": num(m.group(1)) if m else None, "videos": sorted(vids, key=lambda v: v["at"], reverse=True)[:12], "all": vids}


AGO = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30.4, "year": 365}


def yt_list(page: str) -> list[dict]:
    """Последние сто роликов со страницы плейлиста «все видео канала» (hl=en). В ленте RSS их только 15, а канал выпускает и по три в день.
    Просмотры до тысячи там точные, дальше округлены; вместо даты — «3 weeks ago»: ролики с одной подписью раскладываем по этому сроку поровну."""
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", page, re.S)
    rows: list[dict] = []

    def walk(n):
        if isinstance(n, dict):
            x = n.get("lockupViewModel")
            if x and re.fullmatch(r"[\w-]{11}", str(x.get("contentId"))):
                md = (x.get("metadata") or {}).get("lockupMetadataViewModel") or {}
                rows.append({"id": x["contentId"], "title": str((md.get("title") or {}).get("content") or ""), "t": json.dumps(md.get("metadata"))})
            x = n.get("playlistVideoRenderer")
            if x and x.get("videoId"):
                rows.append({"id": x["videoId"], "title": "".join(r.get("text", "") for r in (x.get("title") or {}).get("runs") or []), "t": json.dumps(x.get("videoInfo"))})
            n = list(n.values())
        if isinstance(n, list):
            for x in n:
                walk(x)
    try:
        walk(json.loads(m.group(1)) if m else {})
    except ValueError:
        return []
    out, lab = [], {}
    for r in rows:
        v = re.search(r"([\d.,]+) ?(thousand|million|billion|[KMB])? views?\b", r["t"])
        a = re.search(r"\b(\d+) (second|minute|hour|day|week|month|year)s? ago", r["t"])
        if not a or not (v or "No views" in r["t"]):               # премьера или прямой эфир
            continue
        lab.setdefault(a.group(0), []).append(r["id"])
        out.append({"id": r["id"], "title": r["title"][:90], "views": num(v.group(1) + (v.group(2) or "").replace("thousand", "K")[:1].upper()) if v else 0, "near": bool(v and v.group(2)), "ago": a})
    now, res = dt.datetime.now(), []
    for r in out:
        a, i = r.pop("ago"), r.pop("id")
        same = lab[a.group(0)]
        age = (int(a.group(1)) + (same.index(i) + .5) / len(same)) * AGO[a.group(2)]
        res.append(dict(r, guess=True, at=(now - dt.timedelta(days=age)).isoformat(timespec="minutes"), url="https://youtu.be/" + i))
    return res


def yt_about(page: str) -> dict:
    """Блок «О канале» (страница /about?hl=en): просмотры за всё время и подписчики именно этого канала"""
    i = page.rfind('"aboutChannelViewModel"')
    t = page[i:i + 12000] if i >= 0 else ""
    v, f = re.search(r'"viewCountText":"([\d.,\s\u00a0]+) views?"', t), re.search(r'"subscriberCountText":"([\d.,]+\s?[KMB]?) subscribers?"', t)
    return {"views": num(v.group(1)) if v else None, "subs": num(f.group(1)) if f else None}


def _youtube(xid: str) -> dict:
    lg = O["yt_logged"](xid)
    cid = lg.get("channel") or ""
    if not re.fullmatch(r"UC[\w-]{20,24}", cid):
        raise RuntimeError("нет номера канала")
    page, rss, err = "", "", None
    try:
        page = _get(f"https://www.youtube.com/channel/{cid}/about?hl=en")
    except Exception as e:
        err = e
    try:
        rss = _get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
    except Exception as e:                                       # у нового канала без роликов ленты нет — это не повод терять подписчиков
        err = e
    if not page and not rss:
        raise err or RuntimeError("YouTube не ответил")
    r = yt_parse(rss or "<feed/>", page)
    try:
        r["all"] = r["all"] + yt_list(_get(f"https://www.youtube.com/playlist?list=UU{cid[2:]}&hl=en"))
    except Exception as e:                                       # не ответил — остаются 15 роликов ленты и Студия
        O["log"](f"YouTube, список роликов: {str(e)[:120]}")
    own = yt_about(page)
    if own["subs"] is not None:
        r["followers"] = own["subs"]
    if own["views"] is not None:
        r["views_all"] = own["views"]
    if r["followers"] is None and lg.get("subs") is not None:
        r["followers"] = num(lg["subs"])
    return dict(r, name=lg.get("name") or "")


def _yt_studio(xid: str) -> dict:
    """Точные подписчики и просмотры — из YouTube Studio канала (вход уже выполнен). На открытой странице подписчиков может не
    быть вовсе (скрыты, ноль), а лента RSS отдаёт просмотры с опозданием: у новых роликов часами стоит ноль."""
    if not O["TT_LOCK"].acquire(timeout=1800):
        raise Busy
    try:
        r = O["yt_run"](["stats", xid], 420)
    finally:
        O["TT_LOCK"].release()
    if not r.get("ok"):
        raise RuntimeError(str(r.get("msg"))[:160])
    return studio_row(r)


def studio_row(r: dict) -> dict:
    vids = [{"title": v.get("title", ""), "views": v.get("views"), "at": loc(v.get("at")), "url": f"https://youtu.be/{v['id']}"} for v in r.get("videos") or [] if v.get("id")]
    return {"followers": num(r["subs"]) if r.get("subs") is not None else None, "videos": vids[:20], "all": vids, "daily": r.get("daily")}


def put_studio(xid: str, r: dict):
    """Сразу после входа в YouTube: проверка входа уже была в Студии и принесла числа."""
    if r.get("subs") is None and not r.get("videos"):
        return
    at = dt.datetime.now().isoformat(timespec="minutes")
    save("ws" if O["studio_ws"].ws_get(xid) else "ag", xid, "yt_studio", dict(studio_row(r), at=at, tried=at))
    AG.pop(xid, None)
    CONN.pop(xid, None)


def yt_merge(nets: dict) -> dict:
    """Открытые данные + Студия. Подписчики — из Студии, просмотры ролика — где больше (одни обновляются чаще, другие точнее)."""
    a, b = nets.get("youtube") or {}, nets.get("yt_studio") or {}
    if not b.get("at"):
        return dict(a, err=a.get("err") or b["err"]) if b.get("err") else a      # почему прочерк — видно в подсказке
    vids: dict = {}
    for v in (a.get("videos") or []) + (b.get("videos") or []):
        k = v.get("url") or v.get("title")
        o = vids.get(k)
        vids[k] = dict(v, views=max((x["views"] for x in (o, v) if x.get("views") is not None), default=None)) if o else v
    old = b["at"] < (dt.datetime.now() - dt.timedelta(hours=48)).isoformat(timespec="minutes")
    subs = [x for x in ((a, b) if old else (b, a)) if x.get("followers") is not None]
    r = dict(b if not a.get("at") else a, followers=subs[0]["followers"] if subs else None,
             videos=sorted(vids.values(), key=lambda v: v.get("at") or "", reverse=True)[:12], at=max(a.get("at") or "", b["at"]))
    r.pop("err", None)
    return r


class Busy(Exception):
    """Браузер занят публикацией — попробуем на следующем круге, а не через полдня."""


def _tt_public(xid: str) -> dict:
    """Запасной путь без браузера: открытая страница профиля. Там есть подписчики, а списка роликов нет."""
    user = ((load("ws", xid).get("nets") or {}).get("tiktok") or {}).get("name") or (O["read_settings"](O["SETTINGS"]).get(f"TIKTOK_USER_{xid.upper()}") or "").lstrip("@")
    if not re.fullmatch(r"[\w.]{2,30}", user):
        return {}
    try:
        m = re.search(r'"followerCount":\s*(\d+)', _get(f"https://www.tiktok.com/@{user}"))
    except Exception:
        return {}
    old = ((load("ws", xid).get("nets") or {}).get("tiktok") or {}).get("videos") or []
    return {"followers": int(m.group(1)), "name": user, "videos": old} if m else {}


def _tiktok(xid: str) -> dict:
    # браузер один на весь офис и часто занят публикациями каналов: встаём в очередь, а не пропускаем ход
    if not O["TT_LOCK"].acquire(timeout=1800):
        if d := _tt_public(xid):
            return d
        raise Busy
    try:
        r = O["tt_run"](["stats", xid], 400)
    except Exception as e:
        r = {"ok": False, "msg": f"{type(e).__name__}: {e}"}
    finally:
        O["TT_LOCK"].release()
    if not r.get("ok"):
        if d := _tt_public(xid):
            return d
        raise RuntimeError(str(r.get("msg"))[:160])
    d = tt_row(r)
    if d["followers"] is None:                                   # список из TikTok Studio, а подписчики — на открытой странице
        d["followers"] = _tt_public(xid).get("followers", ((load("ws", xid).get("nets") or {}).get("tiktok") or {}).get("followers"))
    return d


def tt_row(r: dict) -> dict:
    user = r.get("user") or ""
    vids = [{"title": (x.get("desc") or "")[:90], "views": int(x.get("views") or 0), "url": f"https://www.tiktok.com/@{user}/video/{x['id']}" if user else "",
             "at": dt.datetime.fromtimestamp(x.get("created") or int(x["id"]) >> 32).isoformat(timespec="minutes")}
            for x in r.get("items", []) if str(x.get("id", "")).isdigit() and not x.get("hidden") and (x.get("created") or 0) <= time.time()]
    return {"followers": num(r.get("followers")), "name": user, "videos": sorted(vids, key=lambda v: v["at"], reverse=True)[:12], "all": vids}


def _instagram(xid: str) -> dict:
    d = O["studio_ws"].ws_dir(xid)
    py = O["ig_python"]()
    if not py:
        raise RuntimeError("модуль Instagram ещё не установлен")
    deep = ((load("ws", xid).get("nets") or {}).get("instagram") or {}).get("deep")      # первый раз берём больше роликов: по ним складывается месяц
    r = subprocess.run([str(py), str(O["BASE"] / "ig_probe.py"), str(d / "instagram_session.json"), "-", "36" if deep else "100"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=240, env=dict(os.environ, PYTHONIOENCODING="utf-8", IG_SESSIONID=O["ws_ig_sessionid"](xid)),
                       stdin=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
    js = next((json.loads(x) for x in reversed(r.stdout.splitlines()) if x.startswith("{")), {"error": r.stderr[-160:]})
    if js.get("error"):
        raise RuntimeError(js["error"])
    vids = [dict(v, at=loc(v.get("at"))) for v in js.get("videos") or []]
    return {"followers": js.get("followers"), "name": js.get("username") or "", "videos": vids[:12], "all": vids, "deep": 1}


def _facebook(xid: str) -> dict:
    """Страница цеха в Facebook: браузер общий с публикациями, поэтому ждём очереди, а занят — попробуем на следующем круге."""
    if not O["TT_LOCK"].acquire(timeout=1800):
        raise Busy
    try:
        r = O["fb_run"](["stats", xid], 400)
    finally:
        O["TT_LOCK"].release()
    if not r.get("ok"):
        raise RuntimeError(str(r.get("msg"))[:160])
    vids = [{"title": "", "views": num(x.get("views")), "at": str(x.get("at") or "")[:16], "url": f"https://www.facebook.com/reel/{x['id']}"} for x in r.get("items") or []]
    return {"followers": num(r.get("followers")), "name": r.get("name") or "", "videos": sorted(vids, key=lambda v: v["at"], reverse=True)[:12], "all": vids}


FETCH = {"youtube": _youtube, "yt_studio": _yt_studio, "tiktok": _tiktok, "instagram": _instagram, "facebook": _facebook}


CONN: dict = {}


def connected(w: dict) -> list[str]:
    """Площадки, где у цеха выполнен вход (помним минуту: карточки обновляются каждые несколько секунд)."""
    wid, out = w["id"], []
    c = CONN.get(wid)
    if c and time.time() - c[0] < 60:
        return c[1]
    if O["tt_logged"](wid):
        out.append("tiktok")
    if O["yt_logged"](wid):
        out.append("youtube")
    if O["ws_ig_sessionid"](wid):
        out.append("instagram")
    if O["fb_logged"](wid):
        out.append("facebook")
    CONN[wid] = (time.time(), out)
    return out


def refresh(xid: str, net: str, kind: str = "ws"):
    key = f"{xid}:{net}"
    if key in BUSY:
        return
    BUSY.add(key)
    at = dt.datetime.now().isoformat(timespec="minutes")
    try:
        save(kind, xid, net, dict(FETCH[net](xid), at=at, tried=at))
        AG.pop(xid, None)
        if kind == "ws":
            clips(O["studio_ws"].ws_get(xid))
    except Busy:
        pass
    except Exception as e:
        save(kind, xid, net, {"tried": at, "err": f"{str(e)[:160]}"})
    finally:
        BUSY.discard(key)


PLACE = {"tiktok": "tiktok", "instagram": "caption", "facebook": "facebook"}             # каким текстом ролик подписан в соцсети; у YouTube — названием


def _txt(t: str) -> str:
    return re.sub(r"\W+", "", str(t or "")).lower()


def _near(a: str, b: str, sec: int = 420) -> bool:
    try:
        return abs((dt.datetime.fromisoformat(a[:16]) - dt.datetime.fromisoformat(b[:16])).total_seconds()) <= sec
    except ValueError:
        return False


def find(vids: list[dict], p: dict, text: str) -> dict | None:
    """Публикация цеха (it["pub"][…]) в списке роликов соцсети: по ссылке, потом по началу подписи, потом по времени выхода"""
    link = str(p.get("url") or "") or str(p.get("msg") or "")
    m = re.search(r"(?:youtu\.be/|[?&]v=|/shorts/|/video/|/reel/|/p/)([\w-]{5,})", link)
    if m and (v := next((v for v in vids if v["id"] == m.group(1)), None)):
        return v
    since, k = str(p.get("at") or "")[:10], _txt(text)[:45]
    for v in vids:
        q = _txt(v["title"])[:45]
        n = min(len(k), len(q))
        if n >= 6 and k[:n] == q[:n] and str(v["at"] or "9") >= since:
            return v
    when = str(p.get("slot") or "") if p.get("sched") else str(p.get("at") or "")
    same = [v for v in vids if when and _near(str(v["at"] or ""), when)]
    return same[0] if len(same) == 1 else None


def _clips_file(wid: str) -> Path:
    return O["studio_ws"].ws_dir(wid) / "clip_views.json"


def clips(w: dict | None) -> dict:
    """Просмотры каждого вышедшего ролика цеха по соцсетям → clip_views.json: {ролик: {"tiktok": [просмотры, ссылка]}}. Несколько видео в одном ролике — сумма."""
    if not w:
        return {}
    W, s, out = O["studio_ws"], load("ws", w["id"]), {}
    box = {net: seen(s, net) for net in NAMES}
    for it in W.items(w["id"]):
        taken: dict = dict.fromkeys(it.get("yt_gone") or [], 1)      # удалённые с YouTube при переопубликации
        for k, p in (it.get("pub") or {}).items():
            net, _, n = k.partition(":")
            if not p.get("ok") or not box.get(net):
                continue
            meta = W.publish_meta(w, it, int(n or 0))
            v = find([x for x in box[net] if x["id"] not in taken], p, meta[PLACE.get(net, "title")])
            if not v:
                continue
            taken[v["id"]] = 1
            o = out.setdefault(it["id"], {}).setdefault(net, [None, v["url"]])
            if v["views"] is not None:
                o[0] = (o[0] or 0) + v["views"]
    f = _clips_file(w["id"])
    t = f.with_suffix(".tmp")
    t.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    t.replace(f)
    return out


def clip_views(wid: str) -> dict:
    """Готовые числа для карточек роликов (читаем файл, соцсети не трогаем)"""
    f = _clips_file(wid)
    try:
        mt = f.stat().st_mtime
        c = CACHE.get(str(f))
        if not c or c[0] != mt:
            c = CACHE[str(f)] = (mt, json.loads(f.read_text(encoding="utf-8")))
        return c[1]
    except (OSError, ValueError):
        return {}


def now_(wid: str) -> str:
    """Кнопка «Обновить просмотры»: все подключённые соцсети цеха, каждая в своём потоке"""
    w = O["studio_ws"].ws_get(wid)
    on = connected(w) if w else []
    if not on:
        return "Сначала подключи соцсеть в настройках цеха"
    if (O.get("NET") or {}).get("off"):
        return "Интернета нет, обновлю просмотры, когда он появится"
    go = [n for n in on + (["yt_studio"] if "youtube" in on else []) if f"{wid}:{n}" not in BUSY]
    for n in go:
        threading.Thread(target=refresh, args=(wid, n), daemon=True).start()
    return "Спрашиваю соцсети. Числа обновятся через минуту-две" if go else "Уже обновляю, подожди минуту"


def due(xid: str, net: str, kind: str = "ws", every: int = 0) -> bool:
    s = load(kind, xid)
    n = (s.get("nets") or {}).get(net) or {}
    if net in ("youtube", "yt_studio") and n.get("at") and not n.get("err") and "mark" not in s:      # обновились с версии, где неделя и месяц считались неверно
        return True
    try:
        return dt.datetime.now() - dt.datetime.fromisoformat(n["tried"]) > dt.timedelta(hours=AGAIN if n.get("err") else every or EVERY[net])
    except (KeyError, ValueError):
        return True


def loop(lane: tuple):
    """TikTok и YouTube Studio ждут свободный браузер отдельно — остальные из-за них не стоят."""
    time.sleep(90)                                             # даём офису спокойно запуститься
    while True:
        try:
            if not (O.get("NET") or {}).get("off"):
                for w in O["studio_ws"].ws_list():
                    on = connected(w)
                    for net in on + (["yt_studio"] if "youtube" in on else []):
                        if net in lane and due(w["id"], net, every=PAID if (w.get("payout") or {}).get("on") else 0):
                            refresh(w["id"], net)
                if "yt_studio" in lane:
                    for a in O["load_agents"]():
                        if O["yt_logged"](a["id"]) and due(a["id"], "yt_studio", "ag"):
                            refresh(a["id"], "yt_studio", "ag")
        except Exception as e:
            O["log"](f"статистика каналов: {str(e)[:150]}")
        time.sleep(900)


def fresh(v: dict) -> bool:
    """Ролик только вышел и просмотров ещё нет — это не «0 просмотров у канала»."""
    try:
        return not v.get("views") and dt.datetime.now() - dt.datetime.fromisoformat(str(v.get("at"))[:16]) < dt.timedelta(hours=24)
    except ValueError:
        return False


def card(nets: dict, on: list[str], s: dict | None = None) -> dict | None:
    """Выжимка для карточки: своя строка у каждой подключённой соцсети — подписчики, все просмотры, столбики последних роликов.
    Чисел ещё нет — строка всё равно есть и говорит почему."""
    rows = []
    for k in on:
        n = yt_merge(nets) if k == "youtube" else nets.get(k) or {}
        vids = n.get("videos") or []
        known = [v for v in vids if v.get("views") is not None]            # счётчик неизвестен — это не ноль
        new = 0
        while new < len(known) and fresh(known[new]):
            new += 1
        if new == len(known):                                              # все ролики сегодняшние — показываем как есть
            new = 0
        known = known[new:]
        last = (known or [{}])[0]
        views, by = total(s or {"nets": nets}, k)
        if views is None and known:                                        # обновились с версии, где помнили только последние ролики
            views, by = sum(v["views"] for v in known), len(known)
        rows.append({"net": k, "name": NAMES[k], "followers": n.get("followers"), "views": views, "by": by, **lately(s or {}, k, n.get("at") or ""), "last": last.get("views"), "title": last.get("title", ""), "at": n.get("at", ""), "new": new,
                     "late": bool(n.get("at")) and n["at"] < (dt.datetime.now() - dt.timedelta(hours=48)).isoformat(timespec="minutes"),
                     "bars": [v["views"] for v in reversed(known[:12])],
                     "st": "" if n.get("followers") is not None or vids else "login" if re.search(r"вход в \w+ устарел|не выполнен вход|login_required|LoginRequired", str(n.get("err") or "")) else "err" if n.get("err") else "none" if n.get("at") else "wait", "err": str(n.get("err") or "")[:160]})
    if not rows:
        return None
    add = lambda k: sum(r[k] or 0 for r in rows) if any(r[k] is not None for r in rows) else None      # noqa: E731
    return {"nets": rows, "followers": add("followers"), "views": add("views"), "week": add("week"), "month": add("month")}


def of_ws(w: dict) -> dict | None:
    s = load("ws", w["id"])
    return card(s.get("nets") or {}, connected(w), s)


AG: dict = {}


def _tt_ids(aid: str):
    """Раньше ролик TikTok лежал в копилке под номером нашей загрузки (post12) — переносим под номер самого TikTok, чтобы не считать его дважды"""
    s = json.loads(json.dumps(load("ag", aid)))
    box = (s.get("seen") or {}).get("tiktok") or {}
    if not any(k.startswith("post") for k in box):
        return
    with O["olock"]:
        ids = O["odb"].execute("SELECT id, tt_id FROM tiktok_posts WHERE agent=? AND tt_id IS NOT NULL AND tt_id<>''", (aid,)).fetchall()
    n = 0
    for pid, tid in ids:
        x, y = box.pop(f"post{pid}", None), box.get(str(tid))
        if x:
            n += 1
            box[str(tid)] = x if not y or (x[0] or 0) >= (y[0] or 0) else y
    if n:
        with SAVE:
            _write("ag", aid, s)


def put_tiktok(aid: str, r: dict):
    """Канал с агентом: офис прочитал свой профиль TikTok — запоминаем все ролики профиля, а не только загруженные офисом"""
    _tt_ids(aid)
    at = dt.datetime.now().isoformat(timespec="minutes")
    save("ag", aid, "tiktok", dict(tt_row(r), at=at, tried=at))
    AG.pop(aid, None)


def _keep(aid: str, net: str, vids: list[dict], at: str):
    """Числа из базы агента — в ту же копилку, что у цехов: неделя, месяц, всё время. Не изменились — файл не трогаем."""
    box = (load("ag", aid).get("seen") or {}).get(net) or {}
    if any(v["views"] is not None and (box.get(_vkey(v)) or [None])[0] != v["views"] for v in vids):
        save("ag", aid, net, {"at": at, "tried": at, "videos": [], "all": vids})


def of_agent(a: dict) -> dict | None:
    """Канал с агентом: числа из базы агента и журнала публикаций, без новых запросов в сеть."""
    c = AG.get(a["id"])
    if c and time.time() - c[0] < 300:
        return c[1]
    nets, q, now = {}, O["db_query"], dt.datetime.now().isoformat(timespec="minutes")      # «обновлено» — когда числа прочитаны в соцсети, а не когда открыли карточку
    try:
        fol = {x["key"]: x["value"] for x in q(a, "SELECT key, value FROM meta WHERE key IN ('followers','growth_followers')")}
        f = num(fol.get("followers") or fol.get("growth_followers"))
        rows = [dict(x) for x in q(a, "SELECT * FROM ig_stats ORDER BY taken_at DESC")]
        # лайки есть, а просмотров ноль — Instagram не отдал счётчик
        vids = [{"title": "", "views": int(x["plays"] or 0) or (None if x["likes"] else 0), "at": str(x["taken_at"] or "")[:16], "url": f"https://www.instagram.com/reel/{x['code']}/"} for x in rows]
        at = max((str(x.get("updated_at") or "")[:16] for x in rows), default="") or now
        nets["instagram"] = {"followers": f, "at": at, "videos": vids[:12]}
        _keep(a["id"], "instagram", vids, at)
    except Exception:
        pass
    try:
        _tt_ids(a["id"])
        with O["olock"]:
            tt = O["odb"].execute("SELECT views, COALESCE(slot, done_at, sent_at, ''), caption, id, tt_id, stats_at FROM tiktok_posts WHERE agent=? AND status='done' AND views IS NOT NULL "
                                  "ORDER BY 2 DESC", (a["id"],)).fetchall()
        vids = [{"title": (r[2] or "")[:90], "views": int(r[0] or 0), "at": r[1][:16], "url": f"/video/{r[4] or f'post{r[3]}'}", "guess": True} for r in tt]      # done_at — когда офис загрузил, а вышел ролик в slot; точное время из TikTok не затираем
        at = max(max((str(r[5] or "")[:16] for r in tt), default=""), ((load("ag", a["id"]).get("nets") or {}).get("tiktok") or {}).get("at") or "", str(O["ometa"](f"tt_fol_at:{a['id']}") or "")[:16]) or now
        nets["tiktok"] = {"followers": num(O["ometa"](f"tt_fol:{a['id']}")), "at": at, "videos": vids[:12], "err": O["ometa"](f"tt_err:{a['id']}") or ""}
        _keep(a["id"], "tiktok", vids, at)
    except Exception:
        pass
    try:
        y = O["yt_logged"](a["id"])
        if y:
            both = load("ag", a["id"]).get("nets") or {}
            y2 = both.get("youtube") or {}
            nets["yt_studio"] = both.get("yt_studio") or {}
            nets["youtube"] = dict(y2, followers=y2.get("followers") if y2.get("followers") is not None else num(y.get("subs")))
            t = y2.get("tried", "")
            if (t < (dt.datetime.now() - dt.timedelta(hours=EVERY["youtube"])).isoformat(timespec="minutes") or due(a["id"], "youtube", "ag")) and f"ag:{a['id']}" not in BUSY:
                threading.Thread(target=_ag_youtube, args=(a["id"],), daemon=True).start()
    except Exception:
        pass
    has = lambda k: (nets.get(k) or {}).get("followers") is not None or (nets.get(k) or {}).get("videos")      # noqa: E731
    r = card(nets, [k for k, on in (("tiktok", O["tt_logged"](a["id"])), ("youtube", "youtube" in nets), ("instagram", a.get("instagram"))) if on or has(k)], dict(load("ag", a["id"]), nets=nets))
    AG[a["id"]] = (time.time(), r)
    return r


def _ag_youtube(aid: str):
    BUSY.add(f"ag:{aid}")
    at = dt.datetime.now().isoformat(timespec="minutes")
    try:
        save("ag", aid, "youtube", dict(_youtube(aid), at=at, tried=at))
    except Exception as e:
        save("ag", aid, "youtube", {"tried": at, "err": str(e)[:160]})
    finally:
        BUSY.discard(f"ag:{aid}")


def start(g: dict):
    O.update(g)
    for lane in (("youtube", "instagram"), ("tiktok", "yt_studio", "facebook")):
        threading.Thread(target=loop, args=(lane,), daemon=True).start()
