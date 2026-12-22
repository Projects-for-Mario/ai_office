"""Статистика каналов для карточек цехов: подписчики и просмотры последних роликов по площадкам.

Считаем в фоне и редко (раз в несколько часов), карточки читают готовый файл — страница офиса от этого не тормозит.
YouTube — открытая страница канала и лента RSS (без браузера), TikTok — свой профиль в уже выполненном входе,
Instagram — сохранённая сессия. У каналов с агентом берём то, что агент уже собрал в свою базу."""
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
EVERY = {"youtube": 4, "tiktok": 12, "instagram": 12}          # часов между обновлениями
AGAIN = 2                                                      # через сколько часов повторить, если не получилось
NAMES = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}
BUSY: set[str] = set()
CACHE: dict = {}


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
    s = json.loads(json.dumps(load(kind, xid) or {}))
    old = s.setdefault("nets", {}).get(net) or {}
    if data.get("err") and old.get("at"):                        # не получилось — прошлые числа остаются
        data = dict(old, tried=data["tried"], err=data["err"])
    s["nets"][net] = data
    f = _file(kind, xid)
    f.parent.mkdir(parents=True, exist_ok=True)
    t = f.with_suffix(".tmp")
    t.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    t.replace(f)


def _get(url: str) -> str:
    r = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
                                             "Accept-Language": "en-US,en;q=0.8", "Cookie": "SOCS=CAI; CONSENT=YES+1"})
    with urllib.request.urlopen(r, timeout=25) as x:
        return x.read(6_000_000).decode("utf-8", "replace")


def yt_parse(rss: str, page: str = "") -> dict:
    ns = {"a": "http://www.w3.org/2005/Atom", "m": "http://search.yahoo.com/mrss/", "yt": "http://www.youtube.com/xml/schemas/2015"}
    vids = []
    for e in ET.fromstring(rss).findall("a:entry", ns):
        st = e.find("m:group/m:community/m:statistics", ns)
        vids.append({"title": (e.findtext("a:title", "", ns) or "")[:90], "views": int(st.get("views") or 0) if st is not None else 0,
                     "at": (e.findtext("a:published", "", ns) or "")[:16], "url": "https://youtu.be/" + (e.findtext("yt:videoId", "", ns) or "")})
    m = re.search(r'"([\d.,]+\s?[KMB]?) subscribers?"', page) or re.search(r'content":"([\d.,]+\s?[KMB]?) subscribers?', page) \
        or re.search(r'"([\d.,\s\u00a0]+(?:тыс\.?|тис\.?|млн)?)[\s\u00a0]*(?:подписчик|підписник|Abonnent)', page)
    return {"followers": num(m.group(1)) if m else None, "videos": sorted(vids, key=lambda v: v["at"], reverse=True)[:12]}


def _youtube(xid: str) -> dict:
    lg = O["yt_logged"](xid)
    cid = lg.get("channel") or ""
    if not re.fullmatch(r"UC[\w-]{20,24}", cid):
        raise RuntimeError("нет номера канала")
    try:
        page = _get(f"https://www.youtube.com/channel/{cid}?hl=en")
    except Exception:
        page = ""
    r = yt_parse(_get(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"), page)
    if r["followers"] is None and lg.get("subs"):
        r["followers"] = num(lg["subs"])
    return dict(r, name=lg.get("name") or "")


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
    vids = [{"title": (x.get("desc") or "")[:90], "views": int(x.get("views") or 0), "url": "",
             "at": dt.datetime.fromtimestamp(x.get("created") or int(x["id"]) >> 32).isoformat(timespec="minutes")}
            for x in r.get("items", []) if str(x.get("id", "")).isdigit()]
    return {"followers": num(r.get("followers")), "name": r.get("user") or "", "videos": sorted(vids, key=lambda v: v["at"], reverse=True)[:12]}


def _instagram(xid: str) -> dict:
    d = O["studio_ws"].ws_dir(xid)
    py = O["ig_python"]()
    if not py:
        raise RuntimeError("модуль Instagram ещё не установлен")
    r = subprocess.run([str(py), str(O["BASE"] / "ig_probe.py"), str(d / "instagram_session.json"), "-"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=240, env=dict(os.environ, PYTHONIOENCODING="utf-8", IG_SESSIONID=O["ws_ig_sessionid"](xid)),
                       stdin=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
    js = next((json.loads(x) for x in reversed(r.stdout.splitlines()) if x.startswith("{")), {"error": r.stderr[-160:]})
    if js.get("error"):
        raise RuntimeError(js["error"])
    return {"followers": js.get("followers"), "name": js.get("username") or "", "videos": js.get("videos") or []}


FETCH = {"youtube": _youtube, "tiktok": _tiktok, "instagram": _instagram}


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
    CONN[wid] = (time.time(), out)
    return out


def refresh(xid: str, net: str):
    key = f"{xid}:{net}"
    if key in BUSY:
        return
    BUSY.add(key)
    at = dt.datetime.now().isoformat(timespec="minutes")
    try:
        save("ws", xid, net, dict(FETCH[net](xid), at=at, tried=at))
    except Busy:
        pass
    except Exception as e:
        save("ws", xid, net, {"tried": at, "err": f"{str(e)[:160]}"})
    finally:
        BUSY.discard(key)


def due(xid: str, net: str) -> bool:
    n = (load("ws", xid).get("nets") or {}).get(net) or {}
    try:
        return dt.datetime.now() - dt.datetime.fromisoformat(n["tried"]) > dt.timedelta(hours=AGAIN if n.get("err") else EVERY[net])
    except (KeyError, ValueError):
        return True


def loop(lane: tuple):
    """TikTok ждёт свободный браузер отдельно — YouTube и Instagram из-за него не стоят."""
    time.sleep(90)                                             # даём офису спокойно запуститься
    while True:
        try:
            if not (O.get("NET") or {}).get("off"):
                for w in O["studio_ws"].ws_list():
                    for net in connected(w):
                        if net in lane and due(w["id"], net):
                            refresh(w["id"], net)
        except Exception as e:
            O["log"](f"статистика каналов: {str(e)[:150]}")
        time.sleep(900)


def card(nets: dict, on: list[str]) -> dict | None:
    """Выжимка для карточки: своя строка у каждой подключённой соцсети — подписчики, последний ролик, просмотры последних.
    Чисел ещё нет — строка всё равно есть и говорит почему."""
    rows = []
    for k in on:
        n = nets.get(k) or {}
        vids = n.get("videos") or []
        last = (vids or [{}])[0]
        rows.append({"net": k, "name": NAMES[k], "followers": n.get("followers"), "last": last.get("views"), "title": last.get("title", ""), "at": n.get("at", ""),
                     "bars": [v.get("views") or 0 for v in reversed(vids[:12])],
                     "st": "" if n.get("followers") is not None or vids else "err" if n.get("err") else "none" if n.get("at") else "wait", "err": str(n.get("err") or "")[:160]})
    if not rows:
        return None
    return {"nets": rows, "followers": sum(r["followers"] or 0 for r in rows) if any(r["followers"] is not None for r in rows) else None}


def of_ws(w: dict) -> dict | None:
    return card(load("ws", w["id"]).get("nets") or {}, connected(w))


AG: dict = {}


def of_agent(a: dict) -> dict | None:
    """Канал с агентом: числа из базы агента и журнала публикаций, без новых запросов в сеть."""
    c = AG.get(a["id"])
    if c and time.time() - c[0] < 300:
        return c[1]
    nets, q, day = {}, O["db_query"], dt.datetime.now().isoformat(timespec="minutes")
    try:
        fol = {x["key"]: x["value"] for x in q(a, "SELECT key, value FROM meta WHERE key IN ('followers','growth_followers')")}
        f = num(fol.get("followers") or fol.get("growth_followers"))
        ig = q(a, "SELECT plays, taken_at FROM ig_stats ORDER BY taken_at DESC LIMIT 12")
        nets["instagram"] = {"followers": f, "at": day,
                             "videos": [{"views": int(x["plays"] or 0), "at": str(x["taken_at"] or "")[:16]} for x in ig]}
    except Exception:
        pass
    try:
        with O["olock"]:
            tt = O["odb"].execute("SELECT views, COALESCE(done_at, slot, sent_at, ''), caption FROM tiktok_posts WHERE agent=? AND status='done' AND views IS NOT NULL "
                                  "ORDER BY 2 DESC LIMIT 12", (a["id"],)).fetchall()
        nets["tiktok"] = {"followers": num(O["ometa"](f"tt_fol:{a['id']}")), "at": day, "videos": [{"views": int(r[0] or 0), "at": r[1][:16], "title": (r[2] or "")[:90]} for r in tt]}
    except Exception:
        pass
    try:
        y = O["yt_logged"](a["id"])
        if y:
            y2 = (load("ag", a["id"]).get("nets") or {}).get("youtube") or {}
            nets["youtube"] = dict(y2, followers=y2.get("followers") if y2.get("followers") is not None else num(y.get("subs")))
            t = y2.get("tried", "")
            if t < (dt.datetime.now() - dt.timedelta(hours=EVERY["youtube"])).isoformat(timespec="minutes") and f"ag:{a['id']}" not in BUSY:
                threading.Thread(target=_ag_youtube, args=(a["id"],), daemon=True).start()
    except Exception:
        pass
    has = lambda k: (nets.get(k) or {}).get("followers") is not None or (nets.get(k) or {}).get("videos")      # noqa: E731
    r = card(nets, [k for k, on in (("tiktok", O["tt_logged"](a["id"])), ("youtube", "youtube" in nets), ("instagram", a.get("instagram"))) if on or has(k)])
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
    for lane in (("youtube", "instagram"), ("tiktok",)):
        threading.Thread(target=loop, args=(lane,), daemon=True).start()
