"""Несколько роликов с одного стрима: у каждого своя карточка, одобрение и время выхода; в цехе — список нарезанных стримов с кнопкой «Ещё ролики».
Включается, только когда владелец попросил об этом в описании или в изменениях цеха: w["cuts"] = {"n": сколько роликов с записи (0 — решает редактор)}."""
import copy
import re
import shutil
import subprocess

import studio_ws as W

MAX = 10
LINK = re.compile(r"(?:https?://)?(?:www\.|m\.)?(?:twitch\.tv/(?:videos|\w+/v(?:ideo)?)/(\d+)|(?:youtube\.com/(?:watch\?(?:[^\s]*&)?v=|live/|shorts/)|youtu\.be/)([\w\-]{11}))", re.I)
ASK = (re.compile(r"ролик|нарез|наріз|клип|кліп|видео|відео|clip|video|short", re.I),
       re.compile(r"\d|нескольк|кільк|ещ[её]|\bще\b|списо|показ|сверху|зверху|снизу|знизу|скольк|скільк|кажд|кожн|several|list|each|more", re.I))
STATE = {"done": "опубликован", "pub_wait": "ждёт времени выхода", "ready": "готов", "review": "ждёт тебя", "owner": "ждёт тебя", "failed": "не получилось",
         "needs_login": "нужен вход в соцсеть", "working": "в работе", "queued": "в очереди", "paused": "остановлен"}


def _n(x) -> int:
    try:
        return max(0, min(MAX, int(x or 0)))
    except (TypeError, ValueError):
        return 0


def clean(x) -> dict | None:
    return {"n": _n(x.get("n"))} if isinstance(x, dict) and not x.get("off") else None


def said(text: str, x) -> dict | None:
    """Ответ архитектора принимаем, только если владелец правда об этом говорил"""
    if not isinstance(x, dict) or not all(rx.search(text or "") for rx in ASK):
        return None
    return {"off": True} if x.get("off") else clean(x)


def on(w: dict) -> bool:
    return isinstance(w.get("cuts"), dict)


def link(text: str) -> dict:
    m = LINK.search(text or "")
    if not m:
        return {}
    return {"key": "tw" + m[1], "url": f"https://www.twitch.tv/videos/{m[1]}"} if m[1] else {"key": "yt" + m[2], "url": f"https://www.youtube.com/watch?v={m[2]}"}


def src_of(w: dict, it: dict) -> dict:
    """Какую запись режет ролик: {"key", "url", "title"}. В задании мог быть канал — тогда запись назвал инструмент."""
    if (it.get("src") or {}).get("key"):
        return it["src"]
    raw = W.rj(W.item_dir(w["id"], it["id"]) / "moments_raw.json", None)
    raw = raw if isinstance(raw, dict) else {}
    s = link(str(raw.get("url") or "")) or link(it.get("brief") or "")
    if not s:
        return {}
    t = re.search(r"«([^»\n]{2,90})»", it.get("brief") or "")
    return dict(s, title=str(raw.get("title") or (t[1] if t else ""))[:90])


def _db(w: dict):
    return W.ws_dir(w["id"]) / "cuts.json"


def _raw(w: dict, key: str):
    return W.ws_dir(w["id"]) / "cuts" / f"{key}.json"


def _moments(d) -> list[dict]:
    m = W.rj(d / "moments.json", None)
    m = m.get("moments") if isinstance(m, dict) else m
    return [x for x in m if isinstance(x, dict)] if isinstance(m, list) else []


def note(w: dict, it: dict):
    """После каждого этапа запоминаем запись, найденные яркие места и взятые куски — пригодится для «Ещё ролики»"""
    if not on(w) or it.get("part"):
        return
    s = src_of(w, it)
    if not s:
        return
    it["src"], d = s, W.item_dir(w["id"], it["id"])
    with W.LOCK:
        db = W.rj(_db(w), {}) or {}
        r = db.setdefault(s["key"], {"url": s["url"], "at": W.now(), "used": []})
        r["title"] = s.get("title") or r.get("title") or ""
        if ms := _moments(d):
            r["used"] = ([u for u in r["used"] if u.get("iid") != it["id"]]
                         + [{"iid": it["id"], "start": m.get("start"), "end": m.get("end"), "title": str(m.get("title") or "")[:80]} for m in ms])[-200:]
        W.wj(_db(w), db)
    if (d / "moments_raw.json").exists():
        _raw(w, s["key"]).parent.mkdir(exist_ok=True)
        shutil.copy2(d / "moments_raw.json", _raw(w, s["key"]))


def used(w: dict, s: dict, iid: str, m: dict):
    """Кусок занят: «Ещё ролики» его не возьмёт"""
    with W.LOCK:
        db = W.rj(_db(w), {}) or {}
        r = db.setdefault(s["key"], {"url": s["url"], "at": W.now(), "used": []})
        r["title"] = s.get("title") or r.get("title") or ""
        r["used"] = (r["used"] + [{"iid": iid, "start": m.get("start"), "end": m.get("end"), "title": ""}])[-200:]
        W.wj(_db(w), db)


def split(w: dict, it: dict) -> list[dict]:
    """Монтаж сделал final.mp4, final_2.mp4 … — каждый следующий становится отдельным роликом. Первый остаётся в этой карточке."""
    if not on(w) or it.get("part") or it.get("pub") or not src_of(w, it) or any(s.get("type", "ai") == "ai" for s in w["stages"][it["stage"] + 1:]):
        return []
    d, fs = W.item_dir(w["id"], it["id"]), W.finals(w["id"], it["id"])
    if not fs:
        return []
    it["part"] = 1
    pj, ms = W.rj(d / "publish.json", None), _moments(d)
    pl = pj if isinstance(pj, list) else [pj]
    ms = ms if len(ms) == len(fs) else []
    clips = sorted(d.glob("clip_*.mp4"), key=lambda p: (len(p.stem), p.stem))
    clips = clips if len(clips) == len(fs) else []
    pts, seams = (x if isinstance(x, dict) else {} for x in (W.rj(d / "ad_points.json", None), W.rj(d / "seam.json", None)))
    out, base = [], it.get("title") or ""

    def text(x, i, own):
        """Название и текст публикации этого куска"""
        x["moment"] = ms[i] if ms else None
        t = str((own or {}).get("title") or (ms[i].get("title") if ms else "") or "").strip()
        if not x.get("title_owner"):
            x["title"] = (t or (f"{base} — {i + 1}" if i else base))[:80]

    for i, f in enumerate(fs[1:], 1):
        num = re.sub(r"\D", "", f.stem) or str(i + 1)
        own = W.rj(d / f"publish_{num}.json", None) or (pl[i] if i < len(pl) else None)
        own = own if isinstance(own, dict) else None
        x = W.item_new(w["id"], it.get("brief") or "", "cuts", status="paused")      # «пауза», пока файлы переезжают: конвейер его не схватит
        for k in ("ai", "style_preset", "format", "prio"):
            if k in it:
                x[k] = copy.deepcopy(it[k])
        x.update(stage=it["stage"], src=it.get("src") or src_of(w, it), part=i + 1, of=it["id"])
        text(x, i, own)
        nd = W.item_dir(w["id"], x["id"])
        shutil.move(str(f), nd / "final.mp4")
        cov = next((c for e in ("jpg", "jpeg", "png") if (c := d / f"cover_{num}.{e}").exists()), None)
        if cov and cov.suffix == ".jpg":
            shutil.move(str(cov), nd / "cover.jpg")
        else:
            _cover(cov or nd / "final.mp4", nd / "cover.jpg", 0 if cov else 1)
        if clips:                                        # исходный кусок нужен, если попросят переделать
            shutil.move(str(clips[i]), nd / "clip_1.mp4")
        if own:
            W.wj(nd / "publish.json", own)
        if ms:
            W.wj(nd / "moments.json", [ms[i]])
        for name, v in (("ad_points.json", pts), ("seam.json", seams)):
            if f.name in v:
                W.wj(nd / name, {"final.mp4": v[f.name]})
        W.item_save(w["id"], x)
        out.append(x)
    if out:
        own = pl[0] if isinstance(pl[0], dict) else None
        text(it, 0, own)
        if isinstance(pj, list) and own:
            W.wj(d / "publish.json", own)
        if ms:
            W.wj(d / "moments.json", [ms[0]])
        W.log(f"{w['name']}: с одной записи готово роликов: {len(fs)} — у каждого своя карточка")
    return out


def _cover(src, dst, sec: int):
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", *(["-ss", str(sec)] if sec else []), "-i", str(src), "-frames:v", "1", "-q:v", "3", str(dst)], timeout=60, creationflags=W.NOWIN)
    except Exception as e:
        W.log(f"обложка нарезки: {str(e)[:100]}")


def _t(x) -> str:
    try:
        s = int(float(x))
        return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"
    except (TypeError, ValueError):
        return "?"


def prompt(w: dict, it: dict, si: int) -> str:
    """Сколько роликов делать и какие моменты уже заняты"""
    if it.get("air") or not on(w) or w["stages"][si].get("type", "ai") != "ai":
        return ""
    s = src_of(w, it)
    if not s and "://" not in (it.get("brief") or ""):
        return ""
    if it.get("part"):
        m = it.get("moment") or {}
        where = f" Его кусок записи: {_t(m.get('start'))}–{_t(m.get('end'))} «{m.get('title') or ''}»." if m else ""
        return f"""
# Это ОДИН ролик из нарезки записи: остальные живут в своих карточках.{where}
Делай и исправляй только его: один final.mp4, другие моменты не бери, final_2.mp4 не создавай. Если есть clip_1.mp4 — это его исходный кусок, заново не скачивай.
"""
    n = _n(it.get("cuts_n")) or _n(w["cuts"].get("n"))
    many = (f"Сделай из этой записи {n} отдельных роликов (final.mp4, final_2.mp4 …). Сильных моментов меньше — сделай меньше, слабыми не добивай."
            if n else "Сделай из этой записи столько отдельных роликов, сколько в ней правда сильных моментов: обычно 3–5 (final.mp4, final_2.mp4 …).")
    used = [u for u in ((W.rj(_db(w), {}) or {}).get(s.get("key")) or {}).get("used", []) if u.get("iid") != it["id"]] if s else []
    busy = ("\nЭти моменты уже вышли в других роликах. НЕ бери их и соседние с ними куски:\n" + "\n".join(f"- {_t(u.get('start'))}–{_t(u.get('end'))} {u.get('title') or ''}" for u in used[-60:])) if used else ""
    raw = ("\nЯркие места этой записи уже найдены: moments_raw.json. Поиск заново не запускай; если свободных сильных моментов в нём не хватает — повтори find с --n 40."
           if it.get("cuts_n") and (W.item_dir(w["id"], it["id"]) / "moments_raw.json").exists() else "")
    return f"""
# Сколько роликов (важнее числа в задаче этапа)
{many}
Офис разложит их по отдельным карточкам, поэтому порядок везде один: первый кусок в moments.json → clip_1.mp4 → final.mp4 → первая запись в publish.json, второй → clip_2.mp4 → final_2.mp4 → вторая запись, и так далее.
publish.json — список: у каждого ролика своё название и описание. Обложки: cover.jpg, cover_2.jpg, cover_3.jpg …{raw}{busy}
"""


def more(wid: str, key: str, n) -> str:
    w, n = W.ws_get(wid), _n(n) or 3
    if not w or not on(w):
        return "В этом цехе список стримов выключен"
    r = (W.rj(_db(w), {}) or {}).get(key) or next((s for i in W.items(wid) if (s := src_of(w, i)).get("key") == key), None)
    if not r:
        return "Этой записи нет в списке"
    if key.startswith("air"):
        return "Канал не сохраняет записи эфиров — другие моменты взять неоткуда"
    with W.LOCK:
        if any(i.get("cuts_n") and not i.get("part") and i.get("status") in ("queued", "working") and (i.get("src") or {}).get("key") == key for i in W.items(wid)):
            return "Ещё ролики из этой записи уже делаются"
        t = re.sub(r"[«»\r\n]+", " ", r.get("title") or "").strip()
        it = W.item_new(wid, f"Сделай ещё ролики из записи{f' «{t}»' if t else ''}, новых: {n}. Моменты бери другие, не те, что уже выходили. Ссылка на запись:\n{r['url']}",
                        "owner", title=f"Ещё из «{t}»"[:80] if t else "", status="paused")
        if _raw(w, key).exists():
            shutil.copy2(_raw(w, key), W.item_dir(wid, it["id"]) / "moments_raw.json")
        it.update(prio=1, cuts_n=n, src={"key": key, "url": r["url"], "title": t}, status="queued")
        W.item_save(wid, it)
    return f"Взял в работу: ещё роликов из этой записи — {n}"


def act(wid: str, what: str, key: str = "", n=0) -> str:
    if what == "more":
        return more(wid, key, n)
    with W.LOCK:
        w = W.ws_get(wid)
        if not w:
            return "Нет такого цеха"
        if what == "off":
            w.pop("cuts", None)
        elif what == "n" and on(w):
            w["cuts"]["n"] = _n(n)
        else:
            return "Не понял команду"
        W.ws_save(w)
    return "Список стримов убран. Вернуть — «Описать изменения»" if what == "off" else "Сохранено"


def view(w: dict) -> dict:
    """{"n", "rows": [{key, title, url, at, total, out, wait, work, clips: [{id, title, n, st}]}]} — свежие записи первыми"""
    if not on(w):
        return {}
    rows, db = {}, W.rj(_db(w), {}) or {}
    for it in W.items(w["id"]):
        s = src_of(w, it)
        if not s or it.get("draft"):
            continue
        r = rows.setdefault(s["key"], {"key": s["key"], "url": s["url"], "title": "", "at": "", "total": 0, "out": 0, "wait": 0, "work": 0, "bad": 0, "rec": not s["key"].startswith("air"), "clips": []})
        r["title"] = r["title"] or (db.get(s["key"]) or {}).get("title") or s.get("title") or ""
        r["at"] = max(r["at"], str(it.get("created") or ""))
        k, st = len(W.finals(w["id"], it["id"])), it.get("status")
        r["total"] += k
        r["out"] += k if st == "done" else 0
        r["wait"] += k if st in ("review", "owner") else 0
        r["bad"] += st in ("failed", "needs_login")
        r["work"] += st in ("queued", "working") and not k
        r["clips"].append({"id": it["id"], "title": it.get("title") or "", "n": k, "st": STATE.get(st, st or "")})
    return {"n": _n(w["cuts"].get("n")), "rows": sorted(rows.values(), key=lambda r: r["at"], reverse=True)[:30]}
