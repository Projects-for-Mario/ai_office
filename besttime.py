"""Время публикации в промежутке «с … до …»: офис сам выбирает лучший момент.

Основа — когда зрители соцсети обычно смотрят; чем больше у канала своих роликов с просмотрами, тем сильнее решает его статистика.
Ролики не ставятся вплотную, а ждать «идеального» часа сутками офис не станет."""
import datetime as dt
import math
import re

STEP, GAP, WAIT = 15, 120, 0.02          # шаг минут · минут между роликами цеха · сколько «стоит» час ожидания
# насколько активны зрители по часам 0…23 (местное время)
DAY = {"tiktok": [35, 20, 10, 8, 8, 12, 25, 40, 45, 45, 45, 50, 62, 60, 52, 55, 62, 74, 86, 96, 100, 95, 78, 55],
       "youtube": [30, 18, 10, 8, 8, 10, 20, 32, 40, 45, 50, 55, 62, 62, 62, 68, 80, 92, 100, 98, 94, 85, 66, 45],
       "instagram": [30, 16, 8, 6, 8, 14, 32, 48, 50, 48, 52, 66, 72, 62, 52, 52, 60, 76, 92, 100, 96, 84, 62, 42]}
NAMES = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}


def clean(x) -> dict | None:
    """{"from":"10:00","to":"22:00"} или None — тогда действует точное время"""
    if not isinstance(x, dict):
        return None
    v = []
    for k in ("from", "to"):
        m = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*", str(x.get(k) or ""))
        if not m or int(m[1]) > 24 or int(m[2] or 0) > 59:
            return None
        v.append(f"{int(m[1]) % 24:02d}:{m[2] or '00'}")
    return {"from": v[0], "to": v[1]} if v[0] != v[1] else None


def window(w: dict) -> dict | None:
    return clean((w.get("publish") or {}).get("window"))


def _own(w: dict, net: str) -> tuple[list[float] | None, int]:
    """Свои ролики: во сколько вышли и сколько набрали → оценка каждого часа 0…1"""
    try:
        import chan_stats as S
        nets = S.load("ws", w["id"]).get("nets") or {}
        vids = (S.yt_merge(nets) if net == "youtube" else nets.get(net) or {}).get("videos") or []
    except Exception:
        return None, 0
    pts, now = [], dt.datetime.now()
    for v in vids:
        try:
            t = dt.datetime.fromisoformat(str(v.get("at"))[:16])
        except ValueError:
            continue
        if net != "tiktok":                                   # YouTube и Instagram отдают время по Гринвичу
            t = t.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
        if v.get("views") is not None and now - t > dt.timedelta(hours=36):      # свежий ролик ещё не набрал своё
            pts.append((t.hour + t.minute / 60, math.log1p(v["views"])))
    if len(pts) < 6 or max(p[1] for p in pts) - min(p[1] for p in pts) < 0.2:
        return None, len(pts)
    mid, lo, hi = sum(p[1] for p in pts) / len(pts), min(p[1] for p in pts), max(p[1] for p in pts)
    out = []
    for h in range(24):
        k = [(math.exp(-(min(abs(h + .5 - a), 24 - abs(h + .5 - a)) / 1.5) ** 2), y) for a, y in pts]
        s = sum(x for x, _ in k)
        out.append(((sum(x * y for x, y in k) + 1.5 * mid) / (s + 1.5) - lo) / (hi - lo))      # часы без своих роликов — «средне»
    return out, len(pts)


def curve(w: dict) -> tuple[list[float], int]:
    """(оценка каждого часа, сколько своих роликов учтено)"""
    p = w.get("publish") or {}
    nets = [n for n in DAY if p.get(n)] or list(DAY)
    tot, used = [0.0] * 24, 0
    for n in nets:
        own, k = _own(w, n)
        a = min(0.7, k / 30) if own else 0.0
        used += k if own else 0
        for h in range(24):
            tot[h] += ((1 - a) * DAY[n][h] / 100 + (a * own[h] if own else 0)) / len(nets)
    return tot, used


def pick(w: dict, taken: set[str], soon: dt.datetime) -> dt.datetime | None:
    """Лучшее свободное время в промежутке. Конец раньше начала — промежуток через полночь."""
    win = window(w)
    if not win:
        return None
    a, b = (dt.time.fromisoformat(win[k]) for k in ("from", "to"))
    c, _ = curve(w)
    busy = []
    for x in taken:
        try:
            busy.append(dt.datetime.fromisoformat(x))
        except ValueError:
            pass

    def val(t):                                               # между часами — плавно
        x = t.hour + t.minute / 60 - .5
        i = math.floor(x)
        return c[i % 24] * (1 - x + i) + c[(i + 1) % 24] * (x - i)
    for days in ((-1, 0, 1), *((d,) for d in range(2, 60))):        # сегодня и завтра сравниваем вместе; заняты — ближайший свободный день
        best = None
        for d in days:
            day = soon.date() + dt.timedelta(days=d)
            t, end = dt.datetime.combine(day, a), dt.datetime.combine(day + dt.timedelta(days=b <= a), b)
            while t <= end:
                if t >= soon and all(abs((t - x).total_seconds()) >= GAP * 60 for x in busy):
                    s = val(t) - WAIT * (t - soon).total_seconds() / 3600
                    if best is None or s > best[0] + 1e-9:
                        best = (s, t)
                t += dt.timedelta(minutes=STEP)
        if best:
            return best[1]
    return None


def view(w: dict) -> dict:
    """Для страницы: ближайшее время и на чём основан выбор"""
    if not window(w):
        return {}
    _, n = curve(w)
    import studio_ws
    t = studio_ws.next_slot(w)
    p = w.get("publish") or {}
    return {"next": t.strftime("%d.%m %H:%M"), "own": n, "nets": ", ".join(NAMES[k] for k in DAY if p.get(k))}
