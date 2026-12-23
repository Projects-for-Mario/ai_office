"""Очередь нарезок канала: отмена (и на ходу тоже), сколько клипов делать, что резать и публиковать первым, обложки для галереи.
Сама нарезка — campaign_run в office.py; здесь всё, чем владелец управляет на ПК (/studio#clips/<канал>) и с телефона."""
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

G: dict = {}                                     # глобальные имена office.py (bind)
LOCK = threading.RLock()                         # статус в базе и остановка меняются только вместе
TL = threading.local()                           # .run — нарезка, которую ведёт этот поток
THUMB = threading.Lock()
MISS: dict = {}                                  # обложка или название не нашлись — когда спросить ещё раз
ACTIVE = ("new", "download", "transcribe", "pick", "cut")
IS_WIN = os.name == "nt"
NOWIN = 0x08000000 if IS_WIN else 0
MAX = 30                                         # клипов с одного видео за раз
VID = re.compile(r"(?:[?&]v=|youtu\.be/|/shorts/|/live/|/embed/)([\w\-]{11})")


class Stop(BaseException):
    """Владелец отменил нарезку. Не Exception: иначе ИИ-модуль принял бы остановку за сбой и пошёл к следующему ИИ."""


def bind(ns: dict):
    G.update(o=ns)
    with ns["olock"]:
        for t in ("campaigns", "camp_clips"):
            try:
                ns["odb"].execute(f"ALTER TABLE {t} ADD COLUMN prio INTEGER DEFAULT 0")
            except sqlite3.OperationalError:
                pass                             # колонка уже есть
        ns["odb"].commit()


def g(k: str):
    return G["o"][k]


def _q(sql: str, *a) -> list[dict]:
    with g("olock"):
        return [dict(r) for r in g("odb").execute(sql, a)]


def _x(sql: str, *a) -> int:
    with g("olock"):
        n = g("odb").execute(sql, a).rowcount
        g("odb").commit()
        return n


def _int(x, lo: int, hi: int, d: int) -> int:
    try:
        return max(lo, min(hi, int(x)))
    except (TypeError, ValueError):
        return d


def _dir(cid: int) -> Path:
    return g("BASE") / "campaigns" / str(int(cid))


# ---------------------------------------------------------------- идущая нарезка
def begin(cid: int) -> dict | None:
    """Занять место: одновременно режется одно видео. Занято — видео остаётся в очереди."""
    C = g("CAMP")
    with LOCK:
        c = _q("SELECT status FROM campaigns WHERE id=?", cid)
        if not c or c[0]["status"] in ("cancelled", "removed"):
            return None
        if C["running"]:
            C.setdefault("tried", set()).discard(cid)
            return None
        r = {"cid": cid, "stop": False, "p": None, "asked": 0, "want": 0, "more": False, "out": None}
        C.update(running=cid, run=r)
        TL.run = r
        return r


def end(r: dict):
    C = g("CAMP")
    with LOCK:
        TL.run = None
        if C.get("run") is r:
            C.update(running=None, run=None)
            (_dir(r["cid"]) / "run.lock").unlink(missing_ok=True)


def current(r: dict) -> bool:
    return g("CAMP").get("run") is r


def check():
    r = getattr(TL, "run", None)
    if r and r["stop"]:
        raise Stop()


def _kill(p):
    if p.poll() is None:
        if IS_WIN:
            g("studio_ws").kill_tree(p.pid)      # yt-dlp держит рядом ffmpeg — закрываем всё дерево
        else:
            p.kill()


def run(cmd: list[str], timeout: float | None = None, capture_output: bool = False, **kw):
    """subprocess.run, который останавливается кнопкой «Отменить» (в потоке нарезки; в остальных — обычный)."""
    r = getattr(TL, "run", None)
    if r is None:
        return subprocess.run(cmd, timeout=timeout, capture_output=capture_output, **kw)
    check()
    if capture_output:
        kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p = subprocess.Popen(cmd, **kw)
    with LOCK:
        r["p"] = p
        late = r["stop"]
    if late:
        _kill(p)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(p)
        try:
            p.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        r["p"] = None
    check()
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def ask(fn, *a, **k):
    """Вопрос к ИИ, который тоже можно отменить: ИИ-модуль показывает нам свой процесс до и после ответа."""
    r, A = getattr(TL, "run", None), g("AI")

    def seen(p):
        with LOCK:
            r["p"] = p if p.poll() is None else None
            if not r["stop"]:
                return
        _kill(p)
        raise Stop()
    if r is None:
        return fn(*a, **k)
    check()
    A.WATCH.cb = seen
    try:
        return fn(*a, **k)
    finally:
        A.WATCH.cb = None
        r["p"] = None
        check()


def set_status(cid: int, status: str, note: str):
    with LOCK:
        check()                                  # отменили — статус «отменено» не затираем
        _x("UPDATE campaigns SET status=?, note=? WHERE id=?", status, note[:300], cid)


def count(cid: int, d: int = 12) -> int:
    c = _q("SELECT count FROM campaigns WHERE id=?", cid)
    return _int(c[0]["count"] if c else d, 1, MAX, d)


def plan(n: int, more: bool) -> int:
    """Сколько клипов просим у ИИ; дальше число может поменять владелец."""
    r = TL.run
    with LOCK:
        r.update(asked=n, want=n, more=more)
    return n


def got(n: int):
    """ИИ дал больше, чем просили, и лишние пригодились — вторым заходом их не повторяем."""
    TL.run["asked"] = max(TL.run["asked"], n)


def want() -> int:
    return TL.run["want"]


def rest() -> int:
    """Прибавили клипов, когда ИИ уже выбирал моменты, — доделываем отдельным заходом."""
    r = TL.run
    return max(0, r["want"] - r["asked"])


def stopped(r: dict):
    """Уборка после отмены: недорезанный клип и куски; нет ни одного клипа — и скачанное видео (это гигабайты)."""
    w = _dir(r["cid"])
    if r["out"]:
        _rm(Path(r["out"]))
    for f in [*w.glob("_part*"), w / "_joined.mp4", w / "_subs.ass"]:
        _rm(f)
    if not current(r) and g("CAMP").get("running") == r["cid"]:
        return                                   # это видео уже вернули в работу — его файлы нужны
    if not _q("SELECT 1 FROM camp_clips WHERE campaign=? AND status<>'removed'", r["cid"]):
        _source_rm(r["cid"])


def _rm(f: Path):
    for _ in range(4):                           # Windows отпускает файл не сразу после закрытия программы
        try:
            return f.unlink(missing_ok=True)
        except OSError:
            time.sleep(0.5)


def _source_rm(cid: int):
    for f in [*_dir(cid).glob("source*"), _dir(cid) / "audio.wav"]:
        _rm(f)


def next_id() -> int | None:
    """Что резать следующим: поставленные первыми (последний нажатый — самый первый), затем по порядку."""
    tried = g("CAMP").setdefault("tried", set())
    return next((c["id"] for c in _q(f"SELECT id FROM campaigns WHERE status IN ({','.join('?' * len(ACTIVE))}) "
                                     "ORDER BY prio DESC, id", *ACTIVE) if c["id"] not in tried), None)


def kick():
    if g("CAMP")["running"]:
        return
    cid = next_id()
    if cid:
        g("CAMP")["tried"].add(cid)
        c = _q("SELECT agent FROM campaigns WHERE id=?", cid)[0]
        g("bg")(g("campaign_run"), cid, g("CHANNEL_BOTS").get(c["agent"]) or g("BOT").get("bot"))


# ---------------------------------------------------------------- время публикации
def assign(a: dict, cands: list[dict], slots: list[dt.datetime]) -> list[tuple]:
    """Кому какое время в TikTok. Обычным клипам — времена канала; поставленным первыми — ближайшие часы, и между обычными тоже:
    расписание забито на двое суток вперёд, иначе «первый» вышел бы послезавтра. Части одной серии — только по порядку."""
    slots, gap, out, seen = sorted(slots), None, [], {}
    for c in cands:
        key, lo = (c.get("cid"), c.get("series")), dt.datetime.min
        if c.get("series"):
            lo = seen.get(key) or _after(a, c)
        if c.get("prio") and gap is None:
            gap = gaps(a, slots)
        s = min((x for x in slots + (gap if c.get("prio") else []) if x > lo), default=None)
        if s is None:
            continue
        (slots if s in slots else gap).remove(s)
        if c.get("series"):
            seen[key] = s
        out.append((s, c))
    return out


def _after(a: dict, c: dict) -> dt.datetime:
    r = _q("SELECT MAX(p.slot) AS s FROM tiktok_posts p JOIN camp_clips k ON k.id=-p.clip_id WHERE p.agent=? AND k.campaign=? "
           "AND k.series=? AND k.part<? AND p.status IN ('scheduled','done','check')", a["id"], c["cid"], c["series"], c.get("n") or 0)
    return _dt(r[0]["s"]) or dt.datetime.min


def _dt(s) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(s)[:16])
    except ValueError:
        return None


def gaps(a: dict, slots: list[dt.datetime]) -> list[dt.datetime]:
    """Свободные часы между занятыми временами. В сутки у канала выходит не больше TIKTOK_MAX_DAY роликов — столько принимает TikTok."""
    cfg, now = g("read_settings")(g("SETTINGS")), dt.datetime.now()
    taken = [x for x in (_dt(r["slot"]) for r in _q("SELECT slot FROM tiktok_posts WHERE agent=? AND slot IS NOT NULL "
                                                    "AND status IN ('scheduled','done','check')", a["id"])) if x]
    top = _int(cfg.get("TIKTOK_MAX_DAY"), 1, 50, 15)
    if g("TT_STATE")["live"].get(a["id"]):       # TikTok не даёт ставить на время — публикуем сами, но не чаще раза в час
        day = sum(x.date() == now.date() for x in taken)
        return [] if day >= top or any(abs(x - now) < dt.timedelta(minutes=50) for x in taken) else [now.replace(second=0, microsecond=0)]
    busy = taken + list(slots) + ([] if g("clips_only")(a) else g("tt_slots")(a))
    n: dict = {}
    for x in busy:
        n[x.date()] = n.get(x.date(), 0) + 1
    out, h = [], (now + dt.timedelta(minutes=90)).replace(minute=0, second=0, microsecond=0)
    last = now.date() + dt.timedelta(days=_int(cfg.get("TIKTOK_AHEAD_DAYS"), 0, 10, 2))
    while h.date() <= last:
        if n.get(h.date(), 0) < top and all(abs(h - x) >= dt.timedelta(minutes=45) for x in busy):
            out.append(h)
            n[h.date()] = n.get(h.date(), 0) + 1
        h += dt.timedelta(hours=1)
    return out


def alive(clip: int) -> bool:
    r = _q("SELECT status FROM camp_clips WHERE id=?", clip)
    return bool(r) and r[0]["status"] == "ready"


def _posted(aid: str) -> set:
    return {r["clip_id"] for r in _q("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN ('scheduled','done','check','skipped')", aid)}


def replan(a: dict | None):
    """Порядок поменялся — загрузчик бросает старый список и собирает новый."""
    if a and g("tt_auto")(a):
        g("TT_STATE").setdefault("replan", {})[a["id"]] = True
        g("bg")(g("tiktok_auto_plan"), a, g("CHANNEL_BOTS").get(a["id"]))


# ---------------------------------------------------------------- обложки и названия
def vid(url: str) -> str:
    m = VID.search(url or "")
    return m[1] if m else ""


def _get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=10) as r:
        return r.read(3_000_000)


def _later(key: str) -> bool:
    """Не чаще раза в 10 минут: нет интернета или видео закрыто."""
    if MISS.get(key, 0) > time.time():
        return True
    MISS[key] = time.time() + 600
    return False


def meta(cid: int):
    """Название видео сразу, а не когда до него дойдёт очередь."""
    c = _q("SELECT url, title FROM campaigns WHERE id=?", cid)
    if not c or c[0]["title"] or not vid(c[0]["url"]) or _later(f"t{cid}"):
        return
    try:
        u = urllib.parse.quote(f"https://www.youtube.com/watch?v={vid(c[0]['url'])}", safe="")
        d = json.loads(_get(f"https://www.youtube.com/oembed?format=json&url={u}"))
        t = " — ".join(str(d.get(k) or "").strip() for k in ("author_name", "title") if d.get(k))
        if t:
            _x("UPDATE campaigns SET title=? WHERE id=? AND COALESCE(title,'')=''", t[:200], cid)
    except (OSError, ValueError):
        pass


def _frame(src: Path, out: Path, at: str) -> Path | None:
    tmp = out.with_name("_" + out.name)
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", at, "-i", str(src), "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", str(tmp)],
                       timeout=60, creationflags=NOWIN)
        if tmp.exists() and tmp.stat().st_size > 300:
            tmp.replace(out)
    except (OSError, subprocess.SubprocessError):
        pass
    tmp.unlink(missing_ok=True)
    return out if out.exists() else None


def poster(cid: int) -> Path | None:
    """Обложка видео: с YouTube, а если не отдал — кадр из скачанного."""
    c = _q("SELECT url FROM campaigns WHERE id=?", cid)
    f = _dir(cid) / "poster.jpg"
    if not c or f.exists():
        return f if c else None
    with THUMB:
        if f.exists():
            return f
        if vid(c[0]["url"]) and not _later(f"p{cid}"):
            try:
                b = _get(f"https://i.ytimg.com/vi/{vid(c[0]['url'])}/mqdefault.jpg")
                if b[:2] == b"\xff\xd8":
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(b)
                    return f
            except OSError:
                pass
        src = _dir(cid) / "source.mp4"
        return _frame(src, f, "60") if src.exists() else None


def clip_thumb(f: Path) -> Path | None:
    out = f.with_suffix(".jpg")
    if out.exists():
        return out
    with THUMB:
        return out if out.exists() else _frame(f, out, "1")


# ---------------------------------------------------------------- что видит владелец
def view(a: dict | None) -> dict:
    """Видео канала: режется сейчас → очередь в порядке нарезки → клипы ждут выхода → остальное."""
    C = g("CAMP")
    if not a:
        return {"items": [], "running": C["running"], "msg": C["msg"]}
    r, posted = C.get("run") or {}, {}
    for p in _q("SELECT clip_id, status, slot, tt_id, views FROM tiktok_posts WHERE agent=? AND clip_id<0 AND status IN ('scheduled','done','check')", a["id"]):
        posted[-p["clip_id"]] = p
    order = g("camp_candidates")(a, _posted(a["id"]))
    line = {-c["id"]: i for i, c in enumerate(order, 1)}
    when = {}
    if g("tt_auto")(a):
        when = {-c["id"]: s.isoformat(timespec="minutes") for s, c in assign(a, order, g("tt_slots")(a, camp=True))}
    out, old = [], 0
    for c in _q("SELECT * FROM campaigns WHERE agent=? AND status<>'removed' ORDER BY id DESC LIMIT 300", a["id"]):
        cl = []
        for k in _q("SELECT id, title, start, end, status, prio, series, part FROM camp_clips WHERE campaign=? AND status<>'removed' ORDER BY id", c["id"]):
            p = posted.get(k["id"]) or {}
            cl.append({"id": k["id"], "title": k["title"], "start": k["start"], "end": k["end"], "part": k["part"], "tt": p.get("status"), "slot": p.get("slot"),
                       "tt_id": p.get("tt_id"), "views": p.get("views"), "wait": k["id"] in line, "pos": line.get(k["id"]), "eta": when.get(k["id"]),
                       "top": bool(k["prio"]), "skip": k["status"] == "skipped"})
        wait, act = sum(k["wait"] for k in cl), c["status"] in ACTIVE
        if not act and not wait:
            old += 1
            if old > 12:
                continue
        on = C["running"] == c["id"]
        more = _int(g("ometa")(f"camp_more:{c['id']}"), 0, MAX, 0)
        n = (r["want"] if on and r.get("asked") else 0) or more or _int(c["count"], 1, MAX, 12)
        out.append({"id": c["id"], "url": c["url"], "name": c["name"] if c["name"] != "auto" else c["title"] or "", "status": c["status"], "note": c["note"] or "",
                    "ends": c["ends"] or "", "count": n, "more": bool(more or on and r.get("more")), "top": bool(c["prio"]), "on": on, "clips": cl, "wait": wait,
                    "_k": (0 if on else 1 if act else 2 if wait else 3, -(c["prio"] or 0), c["id"] if act else -c["id"])})
        if c["name"] == "auto" and not c["title"] and act and MISS.get(f"t{c['id']}", 0) < time.time():
            threading.Thread(target=meta, args=(c["id"],), daemon=True).start()
    out.sort(key=lambda x: x.pop("_k"))
    for i, x in enumerate((x for x in out if x["status"] in ACTIVE and not x["on"]), 1):
        x["pos"] = i
    pause = g("TT_STATE")["pause_until"].get(a["id"], 0)
    return {"items": out, "running": C["running"], "msg": C["msg"], "auto": bool(g("tt_auto")(a)),
            "pause": dt.datetime.fromtimestamp(pause).strftime("%H:%M") if pause > time.time() else ""}


# ---------------------------------------------------------------- что владелец делает
def act(b: dict) -> dict:
    op, i = str(b.get("op") or ""), _int(b.get("id"), 0, 2 ** 62, 0)
    if op in ("clip_del", "clip_first", "clip_first_off"):
        k = _q("SELECT k.*, c.agent, c.url FROM camp_clips k JOIN campaigns c ON c.id=k.campaign WHERE k.id=? AND k.status<>'removed'", i)
        return {"msg": _clip(op, k[0]) if k else "Клип не найден"}
    c = _q("SELECT * FROM campaigns WHERE id=? AND status<>'removed'", i)
    fn = {"cancel": cancel, "back": back, "retry": back, "drop": drop, "count": set_count, "more": more, "first": first, "first_off": first}.get(op)
    if not c or not fn:
        return {"msg": "Видео не найдено" if fn else "?"}
    return {"msg": fn(c[0], b)}


def _agent(c: dict) -> dict | None:
    return g("agent_by_id")(c["agent"])


def _clip(op: str, k: dict) -> str:
    a = _agent(k)
    if -k["id"] in _posted(k["agent"]):
        return "Этот клип уже стоит в TikTok — убрать или сдвинуть его можно только там"
    if op == "clip_del":
        if g("TT_STATE").get("up") == -k["id"]:
            return "Этот клип прямо сейчас загружается в TikTok — убрать можно только там"
        _x("UPDATE camp_clips SET status='removed', prio=0 WHERE id=?", k["id"])
        _clip_rm(k)
        return "Клип убран — в TikTok не пойдёт"
    on = int(time.time() * 1000) if op == "clip_first" else 0
    if k["series"]:                              # части одной истории не разлучаем
        _x("UPDATE camp_clips SET prio=? WHERE campaign=? AND series=? AND status='ready'", on, k["campaign"], k["series"])
    else:
        _x("UPDATE camp_clips SET prio=? WHERE id=?", on, k["id"])
    replan(a)
    if not on:
        return "Клип вернулся в общую очередь"
    return "Клип выйдет первым" + _soon(a, {k["id"]})


def _soon(a: dict | None, ids: set) -> str:
    """Когда ждать: честное время, а не «скоро»."""
    if not a:
        return ""
    if not g("tt_auto")(a):
        return ", как только подключишь TikTok"
    if g("TT_STATE")["pause_until"].get(a["id"], 0) > time.time():
        return f", но TikTok на паузе после ошибок до {dt.datetime.fromtimestamp(g('TT_STATE')['pause_until'][a['id']]):%H:%M}"
    s = next((s for s, c in assign(a, g("camp_candidates")(a, _posted(a["id"])), g("tt_slots")(a, camp=True)) if -c["id"] in ids), None)
    return f": {s:%d.%m в %H:%M}" if s else ", как только в расписании появится место"


def _clip_rm(k: dict):
    f = g("video_path")(_agent(k), k["file"]) if _agent(k) else None
    if f:
        for x in (f, f.with_suffix(".jpg")):
            try:
                x.unlink(missing_ok=True)
            except OSError:
                pass                             # открыт в плеере — в TikTok всё равно не пойдёт


def cancel(c: dict, b: dict | None = None) -> str:
    cid, C, p = c["id"], g("CAMP"), None
    with LOCK:
        c = _q("SELECT * FROM campaigns WHERE id=?", cid)[0]
        if c["status"] not in ACTIVE:
            return "Это видео уже не режется"
        n = len(_q("SELECT id FROM camp_clips WHERE campaign=? AND status<>'removed'", cid))
        g("ometa")(f"camp_more:{cid}", "0")
        r = C.get("run")
        if r and r["cid"] == cid:
            r["stop"], p = True, r["p"]
            C.update(running=None, run=None, msg="")         # место свободно сразу, старый поток доубирает сам
            (_dir(cid) / "run.lock").unlink(missing_ok=True)
        _x("UPDATE campaigns SET status=?, note='', prio=0 WHERE id=?", "ready" if n else "cancelled", cid)
    if p:
        _kill(p)
    elif not n:
        _source_rm(cid)
    g("log")(f"кампания #{cid}: владелец отменил нарезку" + (f", готовых клипов {n}" if n else ""))
    kick()
    return f"Нарезку остановил. Готовые клипы остались: {n}" if n else "Нарезка отменена"


def back(c: dict, b: dict | None = None) -> str:
    if c["status"] in ACTIVE:
        return "Это видео уже в очереди"
    _x("UPDATE campaigns SET status='new', note='' WHERE id=?", c["id"])
    g("CAMP").setdefault("tried", set()).discard(c["id"])
    busy = g("CAMP")["running"]
    kick()
    return "Вернул в очередь: начну, как только закончу текущую нарезку" if busy else "Начинаю нарезку"


def drop(c: dict, b: dict | None = None) -> str:
    if c["status"] in ACTIVE:
        cancel(c)
    done, up, n = _posted(c["agent"]), g("TT_STATE").get("up"), 0
    for k in _q("SELECT k.*, c.agent FROM camp_clips k JOIN campaigns c ON c.id=k.campaign WHERE k.campaign=? AND k.status<>'removed'", c["id"]):
        if -k["id"] in done or -k["id"] == up:
            continue                             # уже в TikTok: файл ещё нужен для Instagram
        _x("UPDATE camp_clips SET status='removed', prio=0 WHERE id=?", k["id"])
        _clip_rm(k)
        n += 1
    _x("UPDATE campaigns SET status='removed', prio=0 WHERE id=?", c["id"])
    _source_rm(c["id"])
    return f"Видео убрано, снято с публикации клипов: {n}" if n else "Видео убрано из списка"


def set_count(c: dict, b: dict) -> str:
    n, cid, r = _int(b.get("n"), 1, MAX, 12), c["id"], g("CAMP").get("run")
    with LOCK:
        if c["status"] not in ACTIVE:
            return "Клипы уже готовы: лишние убери крестиком, а новые сделает кнопка «Сделать ещё»"
        if r and r["cid"] == cid and r["asked"]:
            r["want"] = n
            if not r["more"]:
                _x("UPDATE campaigns SET count=? WHERE id=?", n, cid)
        elif _int(g("ometa")(f"camp_more:{cid}"), 0, MAX, 0):
            g("ometa")(f"camp_more:{cid}", str(n))
        else:
            _x("UPDATE campaigns SET count=? WHERE id=?", n, cid)
    return f"Клипов из этого видео: {n}"


def more(c: dict, b: dict) -> str:
    if not g("ai_ok")():
        return "Нужен Claude Code на ПК (вход: claude → /login)"
    if c["status"] in ACTIVE:
        return "Это видео ещё режется — просто прибавь количество"
    n, busy = _int(b.get("n") or b.get("count"), 1, MAX, 12), g("CAMP")["running"]
    g("ometa")(f"camp_more:{c['id']}", str(n))
    _x("UPDATE campaigns SET status='new', note=? WHERE id=?", f"ещё {n} нарезок — выбираю новые моменты", c["id"])
    g("CAMP").setdefault("tried", set()).discard(c["id"])
    kick()
    return f"Сделаю ещё {n} — " + ("как только закончу текущую нарезку" if busy else "новые моменты, без повторов (20–60 минут)")


def first(c: dict, b: dict) -> str:
    on = b.get("op") == "first"
    _x("UPDATE campaigns SET prio=? WHERE id=?", int(time.time() * 1000) if on else 0, c["id"])
    ids = {k["id"] for k in _q("SELECT id FROM camp_clips WHERE campaign=? AND status='ready'", c["id"])}
    ids -= {-x for x in _posted(c["agent"])}
    if ids:
        replan(_agent(c))
    if not on:
        return "Видео вернулось в общую очередь"
    if c["status"] in ACTIVE and not ids:
        return "Это видео режу следующим, и его клипы выйдут первыми" if g("CAMP")["running"] != c["id"] else "Клипы этого видео выйдут первыми"
    return "Клипы этого видео выйдут первыми" + (_soon(_agent(c), ids) if ids else "")
