"""Нарезки трансляций: каналы Twitch и YouTube. Чистит ссылки, следит за новыми записями (эфир, который ещё идёт, ждёт конца)
и объясняет сотрудникам цеха, как резать многочасовую запись, не скачивая её целиком (инструмент stream.py со склада)."""
import json
import os
import re
import shutil
import subprocess
import threading
import time

import studio_ws as W

RX = r"twitch|твич|твіч|\bстрим|\bстрім|трансляц|\bstream"
TW = re.compile(r"(?:https?://)?(?:www\.|m\.|go\.)?twitch\.tv/(?!videos\b|directory\b|settings\b|p/|downloads\b)([A-Za-z0-9_]{3,25})(?![\w])", re.I)
VOD = re.compile(r"(?:https?://)?(?:www\.|m\.)?twitch\.tv/(?:videos|\w+/v(?:ideo)?)/(\d+)", re.I)
YT = re.compile(r"(?:https?://)?(?:www\.|m\.)?youtube\.com/(@[\w.\-]+|(?:channel|c|user)/[\w.\-]+)(/streams)?", re.I)
TICK: dict[str, float] = {}
AIR: dict[tuple, dict] = {}                    # (цех, канал) → {"p": процесс, "dir": папка, "next": когда снова проверить эфир}
TOKEN = f"{os.getpid()}-{int(time.time())}"      # пульс этого запуска офиса
AIR_RX = re.compile(r"эфир|ефір|онлайн|прям\w+ трансл|\blive\b|пока (?:он |она )?(?:стрим|идёт)|поки (?:він |вона )?(?:стрим|йде)|во время (?:стрим|трансл)|під час (?:стрим|трансл)", re.I)


def norm(url: str) -> dict:
    """Ссылка владельца → {"kind": twitch|youtube|vod|"", "url", "name"}"""
    u = (url or "").strip()
    if m := VOD.match(u):
        return {"kind": "vod", "url": f"https://www.twitch.tv/videos/{m[1]}", "name": m[1]}
    if m := TW.match(u):
        return {"kind": "twitch", "url": f"https://www.twitch.tv/{m[1].lower()}", "name": m[1]}
    if m := YT.match(u):
        return {"kind": "youtube", "url": f"https://www.youtube.com/{m[1]}{m[2] or ''}", "name": m[1].split("/")[-1]}
    return {"kind": "", "url": u, "name": ""}


def said(text: str) -> list[str]:
    """Каналы, названные в описании цеха"""
    out = [norm(m[0])["url"] for rx in (TW, YT) for m in rx.finditer(text or "")]
    return list(dict.fromkeys(out))[:5]


def tool(*args, timeout=240) -> dict:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([str(W.studio_py()), str(W.TOOLS / "stream.py"), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=W.NOWIN, env=env)
    try:
        return json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "msg": (r.stderr or "").strip().splitlines()[-1][:160] if (r.stderr or "").strip() else "инструмент не ответил"}


def listing(url: str, seen=()) -> list[dict]:
    """Последние записи канала, новые первыми: [{id, title, url, live}]. Ошибка сайта — исключение с понятным текстом."""
    n = norm(url)
    if n["kind"] == "twitch":
        r = tool("list", n["url"], "--n", "5", "--seen", ",".join(seen) or "-")
        if not r.get("ok"):
            raise ValueError(r.get("msg") or "канал не открылся")
        return r.get("videos") or []
    return [dict(v, url=f"https://www.youtube.com/watch?v={v['id']}") for v in W.O["_yt_list"](n["url"] if n["kind"] == "youtube" else url)]


def brief(v: dict, twitch: bool) -> str:
    t = re.sub(r"[«»\r\n]+", " ", v.get("title") or "").strip()[:90]
    return f"Сделай нарезки из {'новой трансляции' if twitch else 'нового выпуска'}{f' «{t}»' if t else ''}. Ссылка на {'запись' if twitch else 'видео'}:\n{v['url']}"


def ready() -> bool:
    return W.studio_py().exists() and (W.TOOLS / "stream.py").exists() and any((W.TOOLS / "venv").rglob("yt_dlp/__init__.py"))


def put(w: dict, urls: list):
    """Каналы из описания цеха: записываем сразу, а первую проверку делает фон — склад в это время может ещё ставиться"""
    have = {norm(x.get("url", ""))["url"] for x in w.get("watch") or []}
    for u in urls[:5]:
        n = norm(str(u))
        if n["kind"] in ("twitch", "youtube") and n["url"] not in have:
            have.add(n["url"])
            w.setdefault("watch", []).append({"url": n["url"], "seen": [], "added": W.now(), "checked": "", "first": True})
            TICK.pop(w["id"], None)


def add(wid: str, url: str) -> str:
    n = norm(url)
    if n["kind"] == "vod":
        return "Это ссылка на одну запись. Вставь её в «Новый ролик», а сюда — ссылку на канал: twitch.tv/имя"
    if not n["kind"]:
        return "Вставь ссылку на канал: twitch.tv/имя или youtube.com/@имя"
    w = W.ws_get(wid)
    if not w:
        return "Нет такого цеха"
    if any(norm(x.get("url", ""))["url"] == n["url"] for x in w.get("watch", [])):
        return "Этот канал уже отслеживается"
    late = ""
    try:
        vids = listing(n["url"], ["?"])
        if not vids and n["kind"] == "youtube":
            return "Не получилось открыть канал на YouTube — проверь ссылку"
        if not vids:
            late = ". Сохранённых записей пока нет: в настройках Twitch стример должен включить «Сохранять прошедшие трансляции»"
    except Exception as e:
        if ready() and re.search(r"404|does not exist|уже нет|unable to", str(e), re.I):
            return f"Канал не открылся: {str(e)[:120]}"
        vids, late = None, ". Сейчас проверить его не получилось — офис попробует сам"      # склад ещё ставится или нет связи
    with W.LOCK:
        w = W.ws_get(wid)
        w.setdefault("watch", []).append({"url": n["url"], "seen": [v["id"] for v in vids or [] if not v.get("live")], "added": W.now(), "checked": W.now() if vids is not None else "",
                                          **({"first": True} if vids is None else {})})
        W.ws_save(w)
    W.log(f"цех {wid}: слежу за каналом {n['url']} — новые записи пойдут в нарезки")
    return ("Слежу за каналом Twitch: закончилась трансляция — цех сам её нарежет" if n["kind"] == "twitch" else "Слежу за каналом: каждый новый выпуск цех сам нарежет") + late


def last(wid: str, url: str) -> str:
    """«Нарезать последнюю»: не ждать нового эфира"""
    w = W.ws_get(wid)
    n = norm(url)
    if not w or not any(norm(x.get("url", ""))["url"] == n["url"] for x in w.get("watch", [])):
        return "Этого канала нет в списке"
    try:
        vids = listing(n["url"], ["?"])
    except Exception as e:
        return f"Не получилось открыть канал: {str(e)[:140]}"
    v = next((x for x in vids if not x.get("live")), None)
    if not v:
        return "Законченных записей у канала пока нет"
    if any(v["url"] in str(it.get("brief") or "") and not it.get("air") for it in W.items(wid)):
        return "Последняя запись уже взята в работу"
    W.action(wid, "", "new", brief(v, n["kind"] == "twitch"))
    for c in w["watch"]:                                 # фон не должен взять ту же запись второй раз
        if norm(c.get("url", ""))["url"] == n["url"]:
            _mark(wid, c["url"], seen=list(dict.fromkeys([v["id"], *(c.get("seen") or [])]))[:200], err="")
    return f"Взял в работу: «{(v.get('title') or 'последняя запись')[:80]}»"


def _mark(wid: str, url: str, **kw):
    with W.LOCK:
        w = W.ws_get(wid)
        for c in (w or {}).get("watch", []):
            if c.get("url") == url:
                c.update(kw, checked=W.now())
        if w:
            W.ws_save(w)


def check(wid: str, watch: list[dict]):
    """Проверяет каналы одного цеха. Эфир ещё идёт — не считаем его виденным и заглянем через 40 минут."""
    now, soon = time.time(), False
    if now < TICK.get(wid, 0):
        return
    if not ready():                                      # склад ещё ставит инструмент — заглянем через минуту
        TICK[wid] = now + 60
        return
    TICK[wid] = now + (3600 if any(norm(c["url"])["kind"] == "twitch" for c in watch) else 3 * 3600)
    for ch in watch:
        tw, seen = norm(ch["url"])["kind"] == "twitch", list(ch.get("seen") or [])
        try:
            vids = listing(ch["url"], seen)
        except Exception as e:
            W.log(f"цех {wid}: канал {ch.get('url')}: {str(e)[:100]}")
            _mark(wid, ch["url"], err=str(e)[:140])
            continue
        import cuts
        on = air_state(wid, ch["url"])
        if on.get("live"):                               # YouTube показывает идущий эфир среди обычных видео
            for v in vids:
                v["live"] = v.get("live") or cuts.link(v["url"]).get("key", "?") == cuts.link(on.get("url") or "").get("key")
        soon = soon or any(v.get("live") for v in vids)
        done = [v for v in vids if not v.get("live")]
        new = [] if ch.get("first") else [v for v in done if v["id"] not in seen]      # канал добавили до проверки — старые записи не догоняем
        with W.LOCK:
            cut = {(i.get("src") or {}).get("key") for i in W.items(wid) if i.get("air")}      # уже нарезан прямо во время эфира — второй раз не режем
            for v in reversed([v for v in new if cuts.link(v["url"]).get("key") not in cut][:2]):      # не больше двух записей за раз
                W.action(wid, "", "new", brief(v, tw))
                W.log(f"цех {wid}: {'закончилась трансляция' if tw else 'новый выпуск'} «{(v.get('title') or '')[:60]}» → в нарезки")
            _mark(wid, ch["url"], seen=list(dict.fromkeys([v["id"] for v in done] + seen))[:200], live=any(v.get("live") for v in vids), first=False, err="")
    if soon:
        TICK[wid] = now + 40 * 60


# ---------------------------------------------------------------- прямой эфир
def _dir(wid: str, url: str):
    return W.WS / "_live" / re.sub(r"\W+", "_", f"{wid}_{norm(url)['url'].split('//')[-1]}")[:90]


def air_state(wid: str, url: str) -> dict:
    a = AIR.get((wid, url))
    if not a or not a.get("p") or a["p"].poll() is not None:
        return {}
    s = W.rj(a["dir"] / "state.json", None) or {}
    return dict(s, live=True) if s.get("at", 0) > a["from"] else {"live": True, "wait": True, "title": a.get("title", ""), "url": a.get("url", "")}


def air_set(wid: str, url: str, yes: bool) -> str:
    with W.LOCK:
        w = W.ws_get(wid)
        c = next((x for x in (w or {}).get("watch", []) if x.get("url") == (url or "").strip()), None)
        if not c:
            return "Этого канала нет в списке"
        c["air"] = bool(yes)
        W.ws_save(w)
    AIR.setdefault((wid, c["url"]), {})["next"] = 0
    return "Буду резать прямо во время эфира: выйдет в эфир — начну сам" if yes else "Во время эфира не режу — нарежу, когда закончится"


def air_stop(k: tuple):
    p = (AIR.get(k) or {}).get("p")
    if p and p.poll() is None:
        W.kill_tree(p.pid)
    AIR.pop(k, None)


def air_take(w: dict, a: dict):
    """Готовые куски эфира → ролики цеха"""
    import cuts
    for f in sorted(a["dir"].glob("moment_*.json"), key=lambda p: (len(p.stem), p.stem)):
        m = W.rj(f, None)
        clip = a["dir"] / str((m or {}).get("file") or "-")
        if not m or not clip.exists():
            f.unlink(missing_ok=True)
            continue
        s = cuts.link(m.get("url") or "") or {"key": "air" + re.sub(r"\W", "", str(m.get("id") or m.get("title") or ""))[:40], "url": m.get("url") or ""}
        t = re.sub(r"[«»\r\n]+", " ", m.get("title") or "").strip()[:90]
        with W.LOCK:
            it = W.item_new(w["id"], f"Сделай ролик из прямого эфира{f' «{t}»' if t else ''}. Кусок уже вырезан: clip_1.mp4. Эфир:\n{s['url']}", "owner", title=f"Из эфира: {t}"[:80] if t else "Из эфира", status="paused")
            d = W.item_dir(w["id"], it["id"])
            shutil.move(str(clip), d / "clip_1.mp4")
            W.wj(d / "moments.json", [{"start": m["start"], "end": m["end"], "title": ""}])
            W.wj(d / "moments_raw.json", {"url": s["url"], "title": t, "moments": [{k: m.get(k) for k in ("peak", "start", "end", "text")}]})
            it.update(air=True, part=1, prio=1, status="queued", src=dict(s, title=t), moment={"start": m["start"], "end": m["end"], "title": ""})
            W.item_save(w["id"], it)
            cuts.used(w, it["src"], it["id"], m)
        f.unlink(missing_ok=True)
        W.log(f"{w['name']}: вырезал кусок прямого эфира «{t[:50]}» — делаю ролик")


def air_tick():
    """Раз в 20 секунд: пульс работающим, забрать готовое; раз в 5 минут — не вышел ли канал в эфир"""
    with W.LOCK:
        want = {(w["id"], c["url"]): w for w in W.ws_list() if w.get("active", True) for c in w.get("watch") or [] if c.get("air")}
    for k in [k for k in AIR if k not in want]:
        air_stop(k)
    for k, w in want.items():
        a = AIR.setdefault(k, {})
        a["dir"] = _dir(*k)
        a["dir"].mkdir(parents=True, exist_ok=True)
        (a["dir"] / "alive").write_text(TOKEN, encoding="utf-8")
        air_take(w, a)
    if not ready():
        return
    for k, w in want.items():
        a = AIR.get(k) or {}
        if not a.get("dir") or a.get("p") and a["p"].poll() is None or time.time() < a.get("next", 0):
            continue
        a["next"] = time.time() + 300
        r = tool("onair", k[1], timeout=360)
        for x in AIR.values():                           # пока ждали ответа сайта, пульс остальных не должен пропасть
            if x.get("dir") and x["dir"].exists():
                (x["dir"] / "alive").write_text(TOKEN, encoding="utf-8")
        old = W.rj(a["dir"] / "state.json", None) or {}
        if not r.get("live") or old.get("url") == r.get("url") and old.get("full"):       # с этого эфира уже взято сколько просили
            continue
        (a["dir"] / "alive").write_text(TOKEN, encoding="utf-8")
        with open(a["dir"] / "live.log", "w", encoding="utf-8") as fh:
            a.update(title=r.get("title") or "", url=r.get("url") or "", **{"from": int(time.time())},
                     p=subprocess.Popen([str(W.studio_py()), str(W.TOOLS / "stream.py"), "live", k[1], "--dir", str(a["dir"]), "--lang", W.lang_code(w), "--max", str(air_max(w)),
                                         "--alive", str(a["dir"] / "alive")], stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=W.NOWIN, env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")))
        W.log(f"{w['name']}: {k[1]} в эфире — слушаю и режу по ходу")


def air_max(w: dict) -> int:
    import cuts
    return cuts._n((w.get("cuts") or {}).get("n")) or 5


def air_loop():
    while True:
        try:
            air_tick()
        except Exception as e:
            W.log(f"прямой эфир: {str(e)[:150]}")
        time.sleep(20)


def start():
    threading.Thread(target=air_loop, daemon=True).start()


def view(w: dict) -> list[dict]:
    """Каналы цеха для страницы: у идущего эфира — сколько уже прослушано и вырезано"""
    out = []
    for c in w.get("watch") or []:
        s = air_state(w["id"], c.get("url", "")) if c.get("air") else {}
        out.append(dict(c, on={"title": s.get("title", ""), "min": int(s.get("heard", 0) / 60), "made": s.get("made", 0), "err": s.get("err", "")}) if s else c)
    return out


AIR_DOC = """
# Кусок прямого эфира уже вырезан: clip_1.mp4
Ничего не скачивай и ничего не ищи: find, get и yt-dlp не запускай. Что говорят и когда — moments_raw.json (время от начала эфира; clip_1.mp4 начинается со start из moments.json).
Из него нужен ОДИН законченный ролик 15–60 секунд: реши, где начать (за 2–4 секунды до события) и где закончить (на реакции), остальное отрежь. Сделай только шаги СВОЕГО этапа.
{do}
Если в куске правда ничего интересного (просто шум, музыка, пауза, реклама) — ролик не делай: запиши одну строку с причиной в skip.txt и остановись. Офис уберёт карточку сам.
"""


# ---------------------------------------------------------------- указания сотрудникам
def is_stream(w: dict, brief_: str = "") -> bool:
    if any(norm(c.get("url", ""))["kind"] == "twitch" for c in w.get("watch") or []) or re.search(r"twitch\.tv/", brief_ or ""):
        return True
    return bool(re.search(RX, " ".join([w.get("name", ""), w.get("goal", "")] + [s.get("do", "") for s in w.get("stages") or []]), re.I)) and not W._is_cartoon(w)


def prompt(w: dict, it: dict, si: int) -> str:
    """Как резать стрим: иначе ИИ пытается скачать 8 часов видео и упирается в лимит времени"""
    s = w["stages"][si]
    if it.get("air") and s.get("type", "ai") == "ai":
        T = f'"{W.studio_py()}" "{W.TOOLS / "stream.py"}"'
        return AIR_DOC.format(do=f"Монтаж: {T} look clip_1.mp4 → открой look_clip_1.jpg, выбери рамку вебки A, B или C (нет вебки — none); {T} vert clip_1.mp4 --cam A --cut 12.5-48 --subs auto --lang {W.lang_code(w)} --out final.mp4 --cover cover.jpg; "
                                 "остальные ключи — vert --help. Открой check_final.jpg и проверь.")
    if s.get("type", "ai") != "ai" or not is_stream(w, it.get("brief") or "") or not (W.TOOLS / "stream.py").exists() or W.stage_kind(s) in ("idea", "script", "voice", "art"):
        return ""
    P = f'"{W.studio_py()}" "{W.TOOLS / "stream.py"}"'
    lang = W.lang_code(w)
    return f"""
# Нарезка трансляции: инструмент stream.py (Twitch, длинные записи YouTube). Действует вместо общих слов «скачай видео» в задаче этапа
Запись стрима идёт часами. НИКОГДА не скачивай её целиком. Порядок работы на весь ролик, сделай только шаги СВОЕГО этапа, готовое от прошлых не повторяй:
1. Найти яркие места (скачивается только звук): {P} find <ссылка на запись или канал> --n 14 --lang {lang}
   Итог — moments_raw.json: время, оценка, что говорят, клипы зрителей. Это подсказки: выбирай по смыслу — реакция, спор, неожиданный исход, шутка с понятной развязкой.
2. moments.json — выбранные куски [{{"start":5025,"end":5070,"title":"…"}}]: начало за 2–4 секунды до события, конец — на реакции, а не на полуслове. Уже выходившее в цехе не бери.
3. Скачать только их: {P} get <запись> --moments moments.json   → clip_1.mp4, clip_2.mp4 …
4. Найти вебку: {P} look clip_1.mp4   → открой look_clip_1.jpg и выбери рамку A, B или C, где лицо стримера (рамка мимо — задай x,y,ширина,высота; вебки нет — none).
5. Собрать вертикально: {P} vert clip_1.mp4 --cam A --subs auto --lang {lang} --out final.mp4 --cover cover.jpg   (следующие — final_2.mp4 …).
   Вебка сверху, действие стрима снизу. Герой игры сбоку — сдвинь кадр: --gx 0.3. Подрезать — --cut 2.5-41. Остальные ключи — stream.py vert --help. Открой check_final.jpg и проверь.
Команды find и get идут долго: запускай их в фоне с выводом в файл и проверяй раз в минуту. «Трансляция ещё идёт» — не жди эфир, напиши об этом в ответе и остановись.
Если задан другой размер кадра, а не 9:16, кусок из шага 3 собирай ffmpeg сам.
"""
