"""Выплаты за просмотры: владелец делает нарезки по чужому заданию («50 000 просмотров — 1 800 UC, ролик не старше 5 дней»).
Офис сам смотрит статистику вышедших роликов, говорит, когда порог взят, что и кому отправить, и напоминает до конца срока."""
import datetime as dt
import re
import time

import studio_ws as W

TICK = {"at": 0.0}


def num(v) -> int:
    """50 000 | 50к | 1,5 млн | 50000 → число"""
    if isinstance(v, (int, float)):
        return int(v)
    m = re.search(r"(\d[\d\s\u00a0.,]*)\s*(к|k|тыс|тис|м|m|млн)?", str(v or ""), re.I)
    if not m:
        return 0
    t, k = re.sub(r"[\s\u00a0]", "", m[1]).strip(".,"), (m[2] or "").lower()
    if k:
        return int(float(t.replace(",", ".")) * (1_000_000 if k[0] in "мm" else 1000))
    return int(re.sub(r"\D", "", t) or 0)


def clean(x) -> dict:
    """Условия от архитектора или из формы — в безопасный вид; без порогов следить не за чем"""
    x = x if isinstance(x, dict) else {}
    tiers = {num(t.get("views")): re.sub(r"\s+", " ", str(t.get("pay") or "")).strip()[:40] for t in x.get("tiers") or [] if isinstance(t, dict)}
    tiers = [{"views": v, "pay": p} for v, p in sorted(tiers.items()) if v > 0 and p][:12]
    if not tiers:
        return {}
    send = x.get("send") if isinstance(x.get("send"), list) else [x.get("send")] if x.get("send") else []
    try:
        days = max(0, min(365, int(float(x.get("days") or 0))))
    except (TypeError, ValueError):
        days = 0
    return {"on": bool(x.get("on", True)), "days": days, "tiers": tiers, "to": str(x.get("to") or "").strip()[:80], "send": [str(s).strip()[:60] for s in send if str(s or "").strip()][:6]}


def on(w: dict) -> bool:
    p = w.get("payout") or {}
    return bool(p.get("on") and p.get("tiers"))


def _f(wid: str):
    return W.ws_dir(wid) / "payouts.json"


def _key(t: str) -> str:
    return re.sub(r"\W+", "", str(t or "")).lower()


def _find(vids: list[dict], text: str, since: str) -> dict | None:
    """Ролик в статистике соцсети — по началу текста, с которым его выложили"""
    k = _key(text)[:45]
    for v in vids:
        q = _key(v.get("title"))[:45]
        n = min(len(k), len(q))
        if n >= 6 and k[:n] == q[:n] and str(v.get("at") or "9") >= since[:10]:
            return v
    return None


def update(w: dict) -> dict:
    """Свежие просмотры каждого вышедшего ролика → payouts.json: {"iid:n": {title, nets: {tiktok: {views, at, url}}, got, told}}"""
    import chan_stats
    db = W.rj(_f(w["id"]), {}) or {}
    nets = dict(chan_stats.load("ws", w["id"]).get("nets") or {})
    nets["youtube"] = chan_stats.yt_merge(nets)
    edge = (dt.datetime.now() - dt.timedelta(days=max(14, 2 * ((w.get("payout") or {}).get("days") or 30)))).isoformat(timespec="minutes")
    for it in W.items(w["id"]):
        pub = {k: v for k, v in (it.get("pub") or {}).items() if v.get("ok") and str(v.get("at") or "") >= edge}
        for k, v in pub.items():
            net, _, n = k.partition(":")
            m = W.publish_meta(w, it, int(n or 0))
            hit = _find((nets.get(net) or {}).get("videos") or [], {"tiktok": m["tiktok"], "instagram": m["caption"]}.get(net, m["title"]), str(v.get("at")))
            row = db.setdefault(f"{it['id']}:{n or 0}", {"nets": {}})
            row["title"] = m["title"]
            old = row["nets"].get(net) or {}
            sched = str(v.get("slot") or "") if v.get("sched") else ""
            row["nets"][net] = {"views": max(int((hit or {}).get("views") or 0), old.get("views") or 0) if hit or old.get("views") else None,
                                "at": str(next((x for x in ((hit or {}).get("at"), old.get("at")) if "T" in str(x or "")), "") or sched or v.get("at"))[:16], "url": (hit or {}).get("url") or v.get("url") or old.get("url") or ""}
    W.wj(_f(w["id"]), db)
    return db


def rows(w: dict, db: dict | None = None) -> list[dict]:
    p, now, out = w.get("payout") or {}, dt.datetime.now(), []
    for k, r in (db if db is not None else W.rj(_f(w["id"]), {}) or {}).items():
        best = max(r.get("nets", {}).items(), key=lambda x: (x[1].get("views") or -1), default=None)      # выплата — за один ролик, берём лучшую площадку
        if not best:
            continue
        net, x = best
        try:
            age = (now - dt.datetime.fromisoformat(x["at"])).total_seconds() / 86400
        except ValueError:
            continue
        left, views = (p["days"] - age if p.get("days") else 999), x.get("views")
        tier = next((t for t in reversed(p.get("tiers") or []) if views and views >= t["views"]), None)
        up = next((t for t in p.get("tiers") or [] if t["views"] > (views or 0)), None)
        out.append({"k": k, "title": r.get("title", ""), "net": net, "views": views, "url": x.get("url", ""), "at": x["at"], "left": round(left, 1), "pay": tier["pay"] if tier else "",
                    "tier": tier["views"] if tier else 0, "next": up, "got": r.get("got", ""),
                    "state": "got" if r.get("got") else "late" if left < 0 else "ready" if tier else "wait"})
    rank = {"ready": 0, "wait": 1, "got": 2, "late": 3}
    return sorted(out, key=lambda r: (rank[r["state"]], -(r["views"] or 0)))


def view(w: dict) -> dict:
    return dict(w["payout"], rows=[dict(r, how=tell(w["payout"], r) if r["state"] == "ready" else "") for r in rows(w)[:30]]) if on(w) else {}


def spaced(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def tell(p: dict, r: dict) -> str:
    """Что сделать, чтобы забрать выплату"""
    what = ", ".join(p.get("send") or ["ссылка на ролик", "скриншот статистики"])
    t = f"Напиши {p['to']}" if p.get("to") else "Отправь заказчику"
    t += f" одним сообщением: {what}."
    if r.get("url"):
        t += f" Ролик: {r['url']}"
    return t


def tick():
    """Раз в 10 минут: взят порог — сообщаем один раз на каждый порог; сутки до конца срока — напоминаем"""
    if time.time() < TICK["at"]:
        return
    TICK["at"] = time.time() + 600
    for w in W.ws_list():
        if not on(w):
            continue
        p, db = w["payout"], update(w)
        said = False
        for r in rows(w, db):
            x = db[r["k"]]
            if r["state"] != "ready":
                continue
            net = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}[r["net"]]
            if x.get("told", 0) < r["tier"]:
                x["told"], said = r["tier"], True
                more = f" До {r['next']['pay']} не хватает {spaced(r['next']['views'] - r['views'])} просмотров" + (f", осталось дней: {max(0, int(r['left']))}" if p["days"] else "") + "." if r["next"] else ""
                W._notify(f"💰 {w['name']}: «{r['title']}» набрал {spaced(r['views'])} просмотров в {net} — положено {r['pay']}.{more} {tell(p, r)}")
            elif p["days"] and r["left"] < 1 and not x.get("last"):
                x["last"], said = True, True
                W._notify(f"⏰ {w['name']}: последний день, чтобы забрать {r['pay']} за «{r['title']}». {tell(p, r)}")
        if said:
            W.wj(_f(w["id"]), db)


def act(wid: str, k: str, a: str) -> str:
    w = W.ws_get(wid)
    if not w or not w.get("payout"):
        return "Нет такого цеха"
    if a == "off":
        w["payout"]["on"] = False
        W.ws_save(w)
        return "Больше не слежу за выплатами. Вернуть — «Доработать цех»"
    db = W.rj(_f(wid), {}) or {}
    if k not in db:
        return "Ролик не найден"
    if a == "got":
        db[k]["got"] = W.now()
    elif a == "back":
        db[k].pop("got", None)
    W.wj(_f(wid), db)
    return "Отметил: выплата получена" if a == "got" else "Вернул в список"


def prompt(w: dict) -> str:
    """Этапам цеха: за что платят — чтобы выбирали моменты, которые наберут просмотры, а не «лишь бы ролик»"""
    if not on(w):
        return ""
    p = w["payout"]
    return "\nЗа ролик платят по просмотрам" + (f" за первые {p['days']} дн." if p["days"] else "") + ": " + "; ".join(f"{spaced(t['views'])} — {t['pay']}" for t in p["tiers"]) + \
        ". Поэтому бери только самые сильные моменты и цепляй с первой секунды. Накрутка, перезаливы и чужие готовые клипы запрещены."
