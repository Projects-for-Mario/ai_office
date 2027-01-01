"""phone_link.py — управление цехами с телефона (iPhone и Android), пока ПК включён.

Сам офис по-прежнему слушает только 127.0.0.1 и наружу не открывается. Для телефона поднимается ОТДЕЛЬНЫЙ маленький
сервер: он отдаёт страницу phone.html и короткий список действий цехов (смотреть, одобрить, поправить, поставить на
генерацию…). Ключей, паролей, настроек ПК, установки программ и удаления цехов в этом списке нет.

Вход — только с привязанных телефонов: на ПК «Добавить телефон» даёт QR с одноразовым кодом на 10 минут, телефон
меняет его на свой токен (на ПК хранится только его хэш). Любой телефон можно отключить на ПК одной кнопкой.

Связь из любой точки — защищённый туннель Cloudflare (cloudflared, без аккаунта и без открытия портов в роутере).
Адрес туннеля меняется после перезагрузки ПК, поэтому есть постоянный адрес на сервере лицензий (/p/…), который знает
текущий; если его нет — новый адрес приходит в Telegram. По желанию — ещё и напрямую по домашнему Wi-Fi.
По умолчанию всё выключено."""
import datetime as dt
import gzip
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import admin_panel
import i18n

BASE = Path(__file__).resolve().parent
CONF = BASE / "data" / "phone.json"
TUN = BASE / "data" / "phone_tunnel.json"
TUN_LOG = BASE / "data" / "phone_tunnel.log"
IS_WIN = os.name == "nt"


def _office_port() -> int:
    """Порт офиса. Офис и сторож у часов должны посчитать его одинаково — иначе туннель вёл бы не туда."""
    try:
        m = re.search(r"(?m)^\s*OFFICE_PORT\s*=\s*(\d{4,5})", (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
        return int(m[1]) if m else int(os.environ.get("OFFICE_PORT") or 8765)
    except Exception:
        return int(os.environ.get("OFFICE_PORT") or 8765)


PORT = _office_port() + 25
O: dict = {}                                   # функции офиса (globals office.py)
LOCK = threading.RLock()
ST = {"started": False, "srv": None, "bind": "", "msg": "", "url": "", "stable": "", "stable_at": 0.0, "bad": 0,
      "ok_at": 0.0, "ses": "", "tries": 0}
GUARD: dict = {}                               # заполнен, если модуль работает в «стороже» (значок у часов), пока сам офис выключен
SRV_LOCK = threading.RLock()
CODES: dict[str, dict] = {}                    # одноразовые коды привязки: код → {"till", "kind"}
FAILS = {"n": 0}
SEEN: dict[str, float] = {}                     # вход → когда был последний запрос (в памяти: для «сейчас на связи»)

# cloudflared — официальная сборка Cloudflare, версия и контрольная сумма закреплены: чужой файл не запустится
CF_VER = "2026.12.2"
CF = {"nt": ("cloudflared-windows-amd64.exe", "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"),
      "posix": ("cloudflared-linux-amd64", "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2")}
ALPH = "0123456789"                            # только цифры: M и N, B и 8 на экране путали. 20 ошибок — и код сгорает, подбор невозможен


def log(m: str):
    (O.get("log") or print)("📱 " + m)


def now() -> str:
    return dt.datetime.now().isoformat(timespec="minutes")


# ---------------------------------------------------------------- настройки
def conf() -> dict:
    with LOCK:
        try:
            c = json.loads(CONF.read_text(encoding="utf-8"))
        except Exception:
            c = {}
        c.setdefault("on", False)
        c.setdefault("lan", False)
        c.setdefault("awake", True)
        c.setdefault("devices", [])
        if not c.get("secret") or not c.get("id"):
            c["secret"], c["id"] = secrets.token_hex(32), secrets.token_hex(12)
            save(c)
        return c


def save(c: dict):
    with LOCK:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        t = CONF.with_suffix(".tmp")
        t.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
        t.replace(CONF)


def _h(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def new_code(kind: str = "qr", by: str = "") -> str:
    """qr — короткий код с экрана ПК (10 минут, его можно набрать руками); tgc — такой же, но приходит в Telegram владельца;
    app — длинный одноразовый: переносит вход из Telegram в Safari и из Safari в значок на экране «Домой»."""
    with LOCK:
        t = time.time()
        for k in [k for k, v in CODES.items() if v["till"] < t or (kind in SHORT and v["kind"] == kind)]:
            CODES.pop(k, None)
        code = "".join(secrets.choice(ALPH) for _ in range(8)) if kind in SHORT else secrets.token_hex(16)      # только буквы и цифры: «-» в конце ссылки мессенджер может отрезать
        CODES[code] = {"till": t + {"qr": 600, "tgc": 600, "app": APP_DAYS * 86400}[kind], "kind": kind, "by": by}
        if kind not in SHORT:                     # длинные коды переживают перезапуск офиса и работают, когда отвечает сторож
            c = conf()
            live = sorted(((k, v) for k, v in (c.get("codes") or {}).items() if v > t), key=lambda x: x[1])[-39:]
            c["codes"] = dict(live) | {_h(code): CODES[code]["till"]}
            for k in [k for k, v in CODES.items() if v["kind"] not in SHORT and _h(k) not in c["codes"]]:
                CODES.pop(k, None)
            save(c)
        if kind in SHORT:
            FAILS["n"] = 0
        return code


def drop_codes(c: dict):
    """Телефон отключили — ни старая ссылка, ни невостребованный код его обратно не впустят. Код с экрана ПК остаётся."""
    c["links"], c["codes"] = {}, {}
    for k in [k for k, v in CODES.items() if v["kind"] != "qr"]:
        CODES.pop(k, None)


LINK_DAYS = 30
APP_DAYS = 7                                   # значок часто добавляют сейчас, а открывают завтра: получаса не хватало
SHORT = ("qr", "tgc")


def new_link() -> str:
    """Код для ссылки в Telegram: многоразовый, живёт 30 дней после последнего входа. На диске — только его отпечаток.
    Помним последние 5; «Отключить» телефон или выключить доступ на ПК — все такие ссылки перестают действовать."""
    code = secrets.token_hex(16)
    with LOCK:
        c, t = conf(), time.time()
        live = sorted(((k, v) for k, v in (c.get("links") or {}).items() if v > t), key=lambda x: x[1])[-4:]
        c["links"] = dict(live) | {_h(code): t + LINK_DAYS * 86400}
        save(c)
    return code


def _sig(b: dict) -> str:
    """Приметы телефона (модель, экран): по ним несколько входов с одного телефона показываем одной строкой."""
    return re.sub(r"[^\w.x|-]", "", str(b.get("sig") or ""))[:60]


OLD = "old"


def phones(devs: list[dict]) -> list[dict]:
    """Телефоны для списка на ПК. У одного телефона бывает несколько входов: браузер, окно Telegram, значок на экране «Домой»."""
    out: dict[str, dict] = {}
    many = sum("host" not in d for d in devs) > 1
    for d in devs:
        old = many and "host" not in d           # входы сделаны до 1.1.10 и с тех пор не открывались: чьи они, уже не узнать
        k = OLD if old else d.get("phone") or d["id"]
        x = out.setdefault(k, {"id": k, "name": "Прежние входы" if old else d["name"], "old": old, "created": d["created"], "last": "", "n": 0, "now": False})
        x["n"] += 1
        x["now"] = x["now"] or time.time() - SEEN.get(d["id"], 0) < 90
        x["last"], x["created"] = max(x["last"], d.get("last") or ""), min(x["created"], d["created"])
    return sorted(out.values(), key=lambda x: x["last"], reverse=True)


def prune() -> int:
    """Вход хранится в браузере телефона отдельно для каждого адреса. Адрес туннеля сменился — старые входы уже никто не
    откроет, а в списке они выглядели как лишние телефоны. Входы через постоянный адрес и домашний Wi-Fi остаются."""
    url = ST["url"].removeprefix("https://")
    if not url:
        return 0
    try:
        born = dt.datetime.fromtimestamp(TUN.stat().st_mtime - 900).isoformat(timespec="minutes")      # «last» пишется раз в 10 минут
    except OSError:
        born = ""
    with LOCK:
        c = conf()

        def dead(d: dict) -> bool:
            h = d.get("host")
            if h is None:                        # привязан до 1.1.10, адрес не записан: судим по последнему заходу
                return not ST["stable"] and not c["lan"] and bool(born) and (d.get("last") or "") < born
            return h.endswith(".trycloudflare.com") and h != url
        keep = [d for d in c["devices"] if not dead(d)]
        n = len(c["devices"]) - len(keep)
        if n:
            c["devices"] = keep
            save(c)
            log(f"убрал входы по прежнему адресу: {n}")
        return n


def pair(code: str, name: str, b: dict | None = None, host: str = "") -> tuple[str, bool] | None:
    """Код → (токен устройства, многоразовый ли код). Код с экрана ПК одноразовый (после 20 неверных попыток сгорает), ссылка из Telegram — многоразовая."""
    raw = str(code or "").strip()
    short = re.sub(r"[^0-9A-Z]", "", raw.upper())
    with LOCK:
        key = raw if raw in CODES else short if short in CODES else None
        x = CODES.pop(key, None) if key else None
        c = conf()
        till = (c.get("codes") or {}).pop(_h(raw), 0)
        if till:
            save(c)
            x = x or {"till": till, "kind": "app"}
        if not x and (c.get("links") or {}).get(_h(raw), 0) > time.time():
            c["links"][_h(raw)] = time.time() + LINK_DAYS * 86400          # ссылкой пользуются — продлеваем
            x = {"till": c["links"][_h(raw)], "kind": "tg"}
        if not x or x["till"] < time.time():
            FAILS["n"] += 1
            if FAILS["n"] >= 20:
                for k in [k for k, v in CODES.items() if v["kind"] in SHORT]:
                    CODES.pop(k, None)
            return None
        tok, did = secrets.token_urlsafe(32), secrets.token_hex(4)
        name = re.sub(r"[^\w .,()\-]", "", str(name or ""))[:40].strip() or "Телефон"
        b = b or {}
        pid, sig = re.sub(r"[^0-9a-f]", "", str(b.get("pid") or ""))[:32], _sig(b)
        new = {"id": did, "name": name, "hash": _h(tok), "created": now(), "last": now(), "host": "shell" if b.get("shell") else host, "pid": pid, "sig": sig}
        devs = [d for d in c["devices"] if not (pid and d.get("pid") == pid)]           # тот же браузер вошёл заново — запись прежняя, вход новый
        same = [d for d in c["devices"] if (pid and d.get("pid") == pid) or (x.get("by") and d["id"] == x["by"]) or (sig and d.get("sig") == sig)]
        new["phone"] = (same[0].get("phone") or same[0]["id"]) if same else did
        c["devices"] = (devs + [new])[-20:]
        save(c)
    log(f"привязан телефон «{name}»")
    return f"{did}.{tok}", x["kind"] == "tg"


def device(token: str, host: str = "", sig: str = "") -> dict | None:
    did, _, tok = str(token or "").partition(".")
    if not tok:
        return None
    c = conf()
    for d in c["devices"]:
        if d["id"] == did and hmac.compare_digest(d["hash"], _h(tok)):
            SEEN[did] = time.time()
            if d.get("host") == "shell":         # вход хранит постоянная страница — смена адреса туннеля ему не страшна
                host = ""
            if d.get("last", "")[:15] != now()[:15] or (host and d.get("host") != host) or (sig and not d.get("sig")):      # не чаще раза в 10 минут
                with LOCK:
                    c = conf()
                    for y in c["devices"]:
                        if y["id"] == did:
                            y["last"] = now()
                            y["host"] = host or y.get("host", "")
                            if sig and not y.get("sig"):              # привязан старой версией — узнаём телефон по приметам
                                y["sig"] = sig
                                y["phone"] = next((z.get("phone") or z["id"] for z in c["devices"] if z is not y and z.get("sig") == sig), y.get("phone") or did)
                    save(c)
            return d
    return None


def media_token(did: str) -> str:
    """Для <video>/<img>: заголовок туда не поставить. Действует сутки и только на просмотр файлов роликов."""
    exp = int(time.time() // 3600 + 25) * 3600                        # меняется раз в час — картинки кэшируются
    return f"{did}.{exp}.{_msign(did, exp)}"


def _msign(did: str, exp: int) -> str:
    return hmac.new(conf()["secret"].encode(), f"m|{did}|{exp}".encode(), hashlib.sha256).hexdigest()[:40]


def media_ok(t: str) -> bool:
    m = re.fullmatch(r"([0-9a-f]{8})\.(\d{10})\.([0-9a-f]{40})", str(t or ""))
    return bool(m and int(m[2]) > time.time() and hmac.compare_digest(m[3], _msign(m[1], int(m[2])))
                and any(d["id"] == m[1] for d in conf()["devices"]))


# ---------------------------------------------------------------- что может телефон
WS_OPS = {"action", "ideas_gen", "idea_add", "idea_set", "pub_text", "pub_text_set", "pub_text_gen", "pub_titles", "pub_title_set", "cover_upload", "cover_gen",
          "cover_reset", "hero_set", "hero_sketch", "hero_approve", "hero_redraw", "hero_look_del", "idea_style", "idea_format", "hero_off", "hero_upload", "hero_pin", "voice_test", "voice_state",
          "watch_add", "watch_del", "new_item", "more", "more_plan", "more_act", "banners", "banners_set", "banner_del", "banner_item", "design", "create", "update", "style_presets",
          "watch_last", "watch_air", "payout", "cuts", "ex_drop", "niche"}
ACTS = {"first", "first_off", "pause", "resume", "new", "approve", "redo", "back", "restart", "retry", "skip", "pub_time", "publish_now", "ahead_now", "start", "stop",
        "delete", "ai", "brief", "format"}
SLOW = {"pub_text_gen", "pub_titles", "cover_gen", "watch_add", "watch_last"}             # до пары минут — туннель столько не ждёт, доделываем в фоне
WAITING = ("review", "owner", "failed", "needs_login")
UP_MAX = 95_000_000                              # через туннель больше 100 МБ за раз не проходит


def _next(wid: str) -> dict:
    """«Что сейчас» — та же строка, что на карточке цеха на ПК; кнопка — только если это можно сделать с телефона."""
    x = dict(O["studio_ws"].ws_next(wid))
    go = str(x.pop("go", ""))
    x["item"] = go.rsplit("/", 1)[1] if "/open/" in go else ""
    x["new"] = go.endswith("/new")
    if not (x["item"] or x["new"] or x.get("act") == "resume"):
        x["pc"] = x["k"] == "do" and "/settings" in go      # вход в соцсеть и установка — только на самом ПК
        x["b"] = ""
    return x


def _shop(w: dict, its: list[dict]) -> dict:
    act = [i for i in its if i.get("status") not in ("done", "failed")]
    return {"id": w["id"], "name": w["name"], "emoji": w.get("emoji", "🏭"), "color": w.get("color", "#74b9ff"),
            "active": w.get("active", True), "goal": (w.get("goal") or "")[:200], "format": O["studio_ws"].fmt(w), "both": bool(w.get("both")),
            "styles": [[x["id"], f"{x['emoji']} {x['name']}"] for x in O["studio_ws"].STYLE_PRESETS] if O["studio_ws"]._is_cartoon(w) else [],
            "stages": [{"name": s["name"], "emoji": s.get("emoji", ""), "who": s["who"], "type": s.get("type", "ai"),
                        "approve": bool(s.get("approve"))} for s in w["stages"]],
            "review": sum(1 for i in its if i.get("status") in ("review", "owner")),
            "failed": sum(1 for i in its if i.get("status") in ("failed", "needs_login")),
            "working": sum(1 for i in its if i.get("status") == "working"),
            "next": _next(w["id"]), "queued": sum(1 for i in act if i.get("status") in ("queued", "pub_wait")),
            "done": sum(1 for i in its if i.get("status") in ("done", "ready"))}


def _items(w: dict, limit: int = 60) -> list[dict]:
    W = O["studio_ws"]
    out = []
    for x in W.ws_items_view(w["id"], limit):
        try:
            x["cv"] = int((W.item_dir(w["id"], x["id"]) / "cover.jpg").stat().st_mtime) if x.get("cover") else 0
        except OSError:
            x["cv"] = 0
        x["ws"], x["brief"], x["last"] = w["id"], (x.get("brief") or "")[:300], (x.get("last") or "")[:200]
        x["error"] = (x.get("error") or "")[:300]
        out.append(x)
    return out


def view_home() -> dict:
    W = O["studio_ws"]
    shops, items = [], []
    for w in W.ws_list():
        its = _items(w)
        shops.append(dict(_shop(w, W.items(w["id"])), chan=O["chan_of"](w)))
        items += its
    items.sort(key=lambda x: str(x.get("updated") or x.get("created") or ""), reverse=True)
    chans, clips = [], []
    for a in _agents():
        chans.append(_chan(a))
        try:
            clips += [_clip(a, x) for x in _vids(a)["items"] if x["queue"]][:12]
        except Exception:
            pass
    def order(x):                                # как цех их возьмёт: идёт сейчас, поставленные первыми, остальные
        return (x["status"] != "working", *(-v for v in W.rank(x)), str(x.get("updated") or ""))
    return {"shops": shops, "chans": chans, "clips": clips, "wait": [x for x in items if x["status"] in WAITING][:30],
            "work": sorted((x for x in items if x["status"] in ("working", "queued")), key=order)[:30],
            "ready": [x for x in items if x["finals"] and x["status"] in ("done", "ready", "pub_wait")][:60],
            "version": O["office_dist"].version().get("display", ""), "net": not (O.get("NET") or {}).get("off"),
            "pc": socket.gethostname()[:40]}


# ---- каналы-нарезчики (у них свои агенты и своя база, поэтому и карточка своя)
VIDS: dict = {}


def _agents() -> list[dict]:
    return [a for a in O["load_agents"]() if Path(a["folder"]).exists()]


def _agent(aid) -> dict | None:
    return next((a for a in _agents() if a["id"] == str(aid)), None)


def _vids(a: dict, fresh: bool = False) -> dict:
    """Ролики канала; список собирается из базы и папок, поэтому помним его 20 секунд."""
    c = VIDS.get(a["id"])
    if fresh or not c or time.time() - c[0] > 20:
        c = VIDS[a["id"]] = (time.time(), O["videos_all"](a, 80))
    return c[1]


def _chan(a: dict) -> dict:
    try:
        n = _vids(a)["ready"]
    except Exception:                             # база канала занята — карточку всё равно показываем
        n = 0
    return {"id": a["id"], "name": a["name"], "on": bool(O["agent_pids"](a)), "ready": n, "handle": str(a.get("instagram") or "").lstrip("@"),
            "chan": O["chan_of"](a, True)}


def _clip(a: dict, x: dict) -> dict:
    return {k: x.get(k) for k in ("name", "size_mb", "ts", "made", "dur", "label", "queue", "link")} | {"a": a["id"], "caption": (x.get("caption") or "")[:2200]}


def view_channel(aid: str) -> dict:
    a = _agent(aid)
    if not a:
        return {"msg": "Канал не найден"}
    v = _vids(a)
    try:
        cuts = O["clipq"].view(a)
    except Exception as e:                        # база занята — ролики канала всё равно показываем
        log(f"нарезки канала: {str(e)[:120]}")
        cuts = {"items": []}
    return {"shop": _chan(a), "items": [_clip(a, x) for x in v["items"]], "total": v["total"], "cuts": cuts}


def cuts_do(b: dict) -> dict:
    """Нарезки канала с телефона: отменить, количество, первым, ещё, убрать."""
    r = O["clipq"].act({k: b.get(k) for k in ("op", "id", "n")})
    VIDS.clear()
    return r


def channel_do(b: dict) -> dict:
    """Действия с каналом: включить, остановить, а с готовым роликом — подпись и публикация."""
    a, act, name = _agent(b.get("a", "")), str(b.get("action", "")), str(b.get("name", ""))
    if not a:
        return {"msg": "Канал не найден"}
    fn = {"start": lambda: O["start_agent"](a), "stop": lambda: O["stop_agent"](a),
          "caption": lambda: O["caption_save"](a, name, str(b.get("text", ""))), "publish": lambda: O["publish_now"](a, name)}.get(act)
    if not fn:
        return {"msg": "С телефона это недоступно — открой офис на ПК"}
    msg = fn()
    VIDS.pop(a["id"], None)
    return {"msg": str(msg)}


# ---- сам офис: версия, обновление, перезапуск
BOOT = int(time.time())                          # меняется при каждом запуске — телефон видит, что офис поднялся заново


def view_office() -> dict:
    D = O["office_dist"]
    i, up = D.info(), D.STATE["update"] or {}
    return {"boot": BOOT, "version": i["version"].get("display", ""), "self": i["self"], "auto": i["auto"], "busy": i["busy"],
            "update": D.ver_str(up["version"]) if up.get("version") else "", "notes": str(up.get("notes") or "")[:400],
            "msg": str(i["msg"] or "")[:300], "pending": bool(O["RELOAD"].get("pending")), "news": O["changelog"]()[::-1][:6]}


def office_do(b: dict) -> dict:
    act, D = b.get("action"), O["office_dist"]
    if act == "restart":
        if O["TT_LOCK"].locked() and not b.get("force"):      # перезапуск оборвал бы публикацию на середине
            return {"ask": "Сейчас идёт работа с соцсетью: загрузка ролика или вход. Перезапуск её оборвёт."}
        log("перезапуск офиса с телефона")
        threading.Timer(1.0, O["respawn"]).start()            # сначала ответ телефону, потом перезапуск
        return {"ok": True, "boot": BOOT}
    if act not in ("check", "update"):
        return {"msg": "С телефона это недоступно — открой офис на ПК"}
    if D.cfg().get("UPDATE_SOURCE") == "self":
        return {"msg": "Этот офис сам раздаёт обновления — ему обновляться неоткуда"}
    if D.STATE["busy"]:
        return {"ok": True, "msg": "Обновление уже ставится"}
    if act == "update" and D.STATE["update"]:
        O["bg"](D.apply)
        return {"ok": True, "msg": "Ставлю обновление"}
    r = D.check(force=True)                                   # при автообновлении проверка сама запускает установку
    if not r.get("ok"):
        return {"msg": str(r.get("msg") or "Не получилось проверить")[:200]}
    if not r.get("update"):
        return {"ok": True, "msg": "Стоит последняя версия"}
    if act == "update" and D.cfg().get("UPDATE_AUTO", "1") != "1":
        O["bg"](D.apply)
    return {"ok": True, "msg": "Нашлась новая версия" + (" — ставлю" if act == "update" or D.cfg().get("UPDATE_AUTO", "1") == "1" else "")}


def view_shop(ws: str) -> dict:
    W = O["studio_ws"]
    w = W.ws_get(ws)
    if not w:
        return {"msg": "Цех не найден"}
    keep = {k: w.get(k) for k in ("id", "name", "emoji", "goal", "style", "format", "duration", "both", "auto_per_day", "auto_wide", "duration_wide", "backlog", "active",
                                  "tg_notify", "publish", "inputs", "voices", "ai", "watch")}
    import adbanner
    import besttime
    import cuts
    import payouts
    import repost
    import sklad
    keep["banners"] = adbanner.view(w)
    import streams
    keep["watch"] = streams.view(w)
    keep.update(ideas_mode=w.get("ideas_mode") or "auto", style_preset=W.style_preset_of(w)["id"],
                stages=w["stages"], cartoon=W._is_cartoon(w))
    return {"shop": _shop(w, W.items(ws)), "ws": keep, "items": _items(w), "more": repost.brief(ws), "ideas": W.ideas(ws)[-80:],
            "hero": W.hero_state(w), "pay": payouts.view(w), "cut": cuts.view(w), "best": besttime.view(w), "lack": [x for x in sklad.lack(w) if x["auto"]],
            "presets": [dict({k: p[k] for k in ("id", "emoji", "name", "engine")},
                             desc=p["desc"] + (("" if W.painter() else " Нужен ChatGPT: подключи его на ПК, Настройки → Подключение ИИ.") if p["engine"] == "live" else ""))
                        for p in W.STYLE_PRESETS] if keep["cartoon"] else []}


def view_item(ws: str, iid: str) -> dict:
    W = O["studio_ws"]
    w, it = W.ws_get(ws), W.item_get(ws, iid)
    if not w or not it:
        return {"msg": "Ролик не найден — возможно, его убрали"}
    import ahead
    fl = W.files_cut([f for f in W.files_of(ws, iid) if MEDIA.search(f["f"]) or f["f"] in ("script.md", "idea.md")], 400)
    return {"item": dict({k: v for k, v in it.items() if k != "pid"}, format=W.fmt(w, it), nets=ahead.plan(w, it), views=O["chan_stats"].clip_views(ws).get(iid) or {}), "files": fl, "shop": _shop(w, W.items(ws)),
            "banners": len(w.get("banners") or []), "needs_video": W.stage_needs_video(w, it["stage"]) if it["stage"] < len(w["stages"]) else False}


def view_ai() -> dict:
    s = O["AI"].status()
    return {"current": s["current"], "effort": s["effort"], "ready": s["ready"],
            "engines": [{k: e.get(k) for k in ("id", "name", "emoji", "installed", "logged", "models", "model", "msg")} for e in s["engines"]]}


# ---------- админ-панель на телефоне: только в офисе владельца программы и только у входа, где ввели код из его Telegram
ADM: dict = {}                                 # вход → {"h": хэш кода, "till", "n": ошибок}
ADM_SENT = {"at": 0.0, "day": "", "n": 0}
ADM_MIN = 600


def _adm_on() -> bool:
    try:
        return bool(admin_panel.can())
    except Exception:
        return False


def _adm_ok(d: dict) -> bool:
    """Разрешение хранится на ПК у самого входа. По модели телефона его не раздаём: у чужого такого же iPhone приметы те же."""
    return _adm_on() and any(x["id"] == d["id"] and x.get("adm") for x in conf()["devices"])


def adm_view(d: dict) -> dict:
    ok = _adm_ok(d)
    return {"on": _adm_on(), "ok": ok, "n": admin_panel.badge() if ok else 0}


def adm_code(d: dict) -> dict:
    """Код уходит только в Telegram, подключённый к этому офису. Не чаще раза в минуту и не больше 10 в сутки."""
    if not _adm_on():
        return {"msg": "Только у владельца офиса"}
    with LOCK:
        t, day = time.time(), now()[:10]
        if ADM_SENT["day"] != day:
            ADM_SENT.update(day=day, n=0)
        if t - ADM_SENT["at"] < 60:
            return {"msg": "Код уже отправлен — посмотри в Telegram. Новый можно попросить через минуту", "sent": d["id"] in ADM}
        if ADM_SENT["n"] >= 10:
            return {"msg": "Сегодня кодов было слишком много — попробуй завтра"}
        ADM_SENT.update(at=t, n=ADM_SENT["n"] + 1)
        code = "".join(secrets.choice(ALPH) for _ in range(6))
        ADM[d["id"]] = {"h": _h(code), "till": t + ADM_MIN, "n": 0}
    r = O["notify_call"]("/api/notify/send", {"text": f"🛡 <b>Админ-панель на телефоне</b>\n\nКод: <code>{code}</code>\n\nВведи его на телефоне в течение 10 минут. Не просил код? Никому его не говори, без него панель не откроется."})
    if r.get("ok"):
        return {"msg": "Код отправлен в Telegram", "sent": True}
    with LOCK:
        ADM.pop(d["id"], None)
        ADM_SENT["at"] = 0.0
    return {"msg": "Не получилось: Telegram не подключён к офису или нет связи с сервером"}


def adm_open(d: dict, code: str) -> dict:
    with LOCK:
        x = ADM.get(d["id"])
        if not _adm_on() or not x or x["till"] < time.time():
            ADM.pop(d["id"], None)
            return {"msg": "Код устарел — запроси новый", "old": True}
        if not hmac.compare_digest(x["h"], _h(re.sub(r"\D", "", str(code or ""))[:12])):
            x["n"] += 1
            if x["n"] >= 5:
                ADM.pop(d["id"], None)
                return {"msg": "Слишком много ошибок — запроси новый код", "old": True}
            return {"msg": "Код не совпал — сверь цифры"}
        ADM.pop(d["id"], None)
        c = conf()
        for y in c["devices"]:
            if y["id"] == d["id"]:
                y["adm"] = now()
        save(c)
    log(f"открыл админ-панель на телефоне «{d['name']}»")
    return {"ok": True, "msg": "Готово, админ-панель открыта"}


def adm_list() -> list[dict]:
    return [{"id": d["id"], "name": d["name"], "at": d["adm"], "last": d.get("last") or ""} for d in conf()["devices"] if d.get("adm")]


def adm_close(did: str) -> dict:
    with LOCK:
        c = conf()
        for d in c["devices"]:
            if d["id"] == did:
                d.pop("adm", None)
        save(c)
    return {"ok": True, "msg": "Доступ закрыт"}


def adm_call(d: dict, b: dict) -> dict:
    """Действие из админ-панели. Разрешение проверяем на каждый запрос, а права самого ПК ещё раз проверяет сервер."""
    if not _adm_ok(d):
        return {"ok": False, "need": "code", "msg": "Этому телефону админ-панель не открыта"}
    box: dict = {}
    x = b.get("b") if isinstance(b.get("b"), dict) else {}
    th = threading.Thread(target=lambda: box.update(admin_panel.call(str(b.get("op", "")), x)), daemon=True)
    th.start()
    th.join(80)                                  # дольше туннель не ждёт — действие доделается само
    return dict(box) if box else {"ok": True, "msg": "Ещё делаю — появится само через минуту"}


def adm_page() -> bytes:
    """Та же страница, что на ПК, только внутри страницы телефона: запросы она передаёт ей, поэтому вход и права — как у телефона."""
    page = (BASE / "admin.html").read_text(encoding="utf-8")
    for a, b in (('<script src="/i18n.js"></script>', ADM_LANG.replace("__LANG__", i18n.ui_lang()).replace("__I18N__", i18n.stamp())), ('<script src="/ui.js"></script>', ADM_UI)):
        if a not in page:
            raise ValueError("admin.html: нет " + a)
        page = page.replace(a, b, 1)
    return page.encode()


ADM_LANG = """<script>var PL="__LANG__";try{PL=localStorage.getItem("lang")||PL}catch(e){}if(PL==="uk")document.write('<script src="/i18n.js?l=uk&v=__I18N__"><\\/script>');</script>"""
ADM_UI = """<script>document.documentElement.className="ph";document.documentElement.setAttribute("data-theme",(parent!==window&&parent.document.documentElement.dataset.theme)||"");
window.UI={side(){},nav(){},poll(){},nums(d){parent.admNum(d.adm)},post:(op,b)=>parent.admPost(op,b)};</script>"""


def call(op: str, b: dict) -> dict:
    """Все запросы телефона. Неизвестное — отказ: список разрешённого короткий и задан выше."""
    if op == "home":
        return view_home()
    if op == "shop":
        return view_shop(str(b.get("ws", "")))
    if op == "repost":
        w = O["studio_ws"].ws_get(str(b.get("ws", "")))
        return dict(O["ws_post"]("more", b), shop={"id": w["id"], "name": w["name"]}) if w else {"msg": "Цех не найден"}
    if op == "item":
        return view_item(str(b.get("ws", "")), str(b.get("id", "")))
    if op == "channel":
        return view_channel(str(b.get("a", "")))
    if op == "office":
        return view_office()
    if op == "office_do":
        return office_do(b)
    if op == "channel_do":
        return channel_do(b)
    if op == "cuts_do":
        return cuts_do(b)
    if op == "ai":
        return view_ai()
    if op in ("learn", "learn1"):
        import learn
        return dict(learn.view(), shop=True)
    if op == "learn_do":
        import learn
        return learn.act(b)
    if op == "niche_view":
        import niche
        return niche.view()
    if op == "design_status":
        return O["studio_ws"].design_status(str(b.get("job", "")))
    if op not in WS_OPS or (op == "action" and b.get("action") not in ACTS):
        return {"msg": "С телефона это недоступно — открой офис на ПК"}
    if op not in SLOW:
        return O["ws_post"](op, b)
    box: dict = {}
    th = threading.Thread(target=lambda: box.update(O["ws_post"](op, b)), daemon=True)
    th.start()
    th.join(60)
    return dict(box) if box else {"msg": "Ещё делаю — появится само через минуту", "later": True}


# ---------------------------------------------------------------- сервер для телефона
MEDIA = re.compile(r"\.(mp4|webm|mov|mp3|wav|m4a|png|jpe?g|webp|gif)$", re.I)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60
    server_version, sys_version = "office", ""

    def log_message(self, *a):
        pass

    def _head(self, code: int, ctype: str, n: int, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(n))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if GUARD:                                # туннель держит соединения открытыми — иначе и после запуска офиса отвечал бы сторож
            self.send_header("Connection", "close")
        self.end_headers()

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self._head(code, "application/json; charset=utf-8", len(b), {"Cache-Control": "no-store"})
        self.wfile.write(b)

    def _drop(self, obj, code):                  # тело не читали — соединение дальше не используем
        self.close_connection = True
        self._json(obj, code)

    def _file(self, f: Path, ctype: str = "", cache: int = 0, dl: bool = False):
        size = f.stat().st_size
        a, z, code = 0, size - 1, 200
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m[1] or m[2]) and size:
            a = int(m[1]) if m[1] else max(0, size - int(m[2]))
            z = min(size - 1, int(m[2])) if m[1] and m[2] else size - 1
            if a > z:
                return self._head(416, "text/plain", 0, {"Content-Range": f"bytes */{size}"})
            z, code = min(z, a + 8 * 1048576 - 1), 206
        ex = {"Accept-Ranges": "bytes", "Cache-Control": f"private, max-age={cache}" if cache else "no-store"}
        if code == 206:
            ex["Content-Range"] = f"bytes {a}-{z}/{size}"
        if dl:
            ex["Content-Disposition"] = "attachment; filename*=UTF-8''" + urllib.parse.quote(f.name)
        self._head(code, ctype or mimetypes.guess_type(f.name)[0] or "application/octet-stream", max(0, z - a + 1), ex)
        left = z - a + 1
        with open(f, "rb") as fh:
            fh.seek(a)
            while left > 0:
                chunk = fh.read(min(262144, left))
                if not chunk:
                    self.close_connection = True
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_GET(self):
        try:
            self._get()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def do_POST(self):
        try:
            self._post()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def _get(self):
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == "/":
            shell = _server() or "'none'"
            page = (BASE / "phone.html").read_text(encoding="utf-8").replace("__SHELL__", _server()).replace("__LANG__", i18n.ui_lang()).replace("__I18N__", i18n.stamp())
            b = page.encode()
            return self._head_body(b, "text/html; charset=utf-8", {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'none'; "
                f"frame-ancestors {shell}"})
        if u.path == "/i18n.js":
            js = i18n.js(q.get("l", ""))
            ex = {"Cache-Control": "private, max-age=86400" if q.get("v") else "no-store"}
            if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                js, ex["Content-Encoding"] = gzip.compress(js, 6), "gzip"
            return self._head_body(js, "text/javascript; charset=utf-8", ex)
        if u.path == "/admin" and not GUARD and _adm_on():      # сама страница без данных: данные — только через /api/adm
            return self._head_body(adm_page(), "text/html; charset=utf-8", {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                f"object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self' {_server()}"})
        if u.path == "/ui.css":
            return self._file(BASE / "ui.css", "text/css; charset=utf-8", 3600)
        if u.path == "/icon.png":
            return self._file(BASE / "phone_icon.png", "image/png", 3600)
        if u.path == "/manifest.json":
            return self._head_body(json.dumps(manifest("/"), ensure_ascii=False).encode(), "application/manifest+json", {"Cache-Control": "no-store"})
        if u.path == "/ping":                    # офис проверяет, что по адресу туннеля отвечает именно он
            return self._json({"ok": True, "ses": _h(ST["ses"] + str(q.get("n", ""))[:40])[:24]})
        if u.path in ("/m", "/mh", "/mv", "/ma", "/ml") and not GUARD:       # файлы ролика, картинки героя, пробы голосов, ролики каналов
            if not media_ok(q.get("t", "")):
                return self._json({"msg": "нет доступа"}, 401)
            W, ws, f = O["studio_ws"], q.get("ws", ""), q.get("f", "")
            p = None
            if u.path == "/m" and (MEDIA.search(f) or f in ("script.md", "idea.md")):
                p = W.file_path(ws, q.get("id", ""), f)
            elif u.path == "/mh" and W.ws_get(ws) and f in W.hero_files(ws, q.get("style", "")):
                p = W.hero_dir(ws, q.get("style", "")) / f
            elif u.path == "/mv" and W.ws_get(ws) and re.fullmatch(r"[\w\-]+", f):
                p = W.vt_dir(ws) / f"{f}.mp3"
            elif u.path == "/ml":
                import learn
                p = learn.file(q.get("id", ""), f)
            elif u.path == "/ma" and (a := _agent(q.get("a", ""))):
                p = (O["video_thumb"] if q.get("th") else O["prepared_file"])(a, f)
            if p and p.is_file():
                return self._file(p, "text/plain; charset=utf-8" if p.suffix == ".md" else "", 3600 if q.get("v") else 0, bool(q.get("dl")))
        return self._json({"msg": "нет такой страницы"}, 404)

    def _head_body(self, b: bytes, ctype: str, extra: dict):
        self._head(200, ctype, len(b), extra)
        self.wfile.write(b)

    def _post(self):
        u = urllib.parse.urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or self.headers.get("Transfer-Encoding"):
            return self._drop({"msg": "плохой запрос"}, 400)
        if u.path == "/api/pair":
            if n > 2000:
                return self._drop({"msg": "плохой запрос"}, 400)
            b = self._body(n)
            got = pair(b.get("code", ""), b.get("name", ""), b, self._host())
            if not got:
                time.sleep(1)
                live = any(v["kind"] in SHORT and v["till"] > time.time() for v in list(CODES.values()))
                return self._json({"msg": "Код не совпал — сверь цифры" if live else "Код устарел. Нажми «Прислать код в Telegram» или возьми новый на ПК"}, 403)
            return self._json({"token": got[0], "multi": got[1]})
        if u.path == "/api/new_link":            # не у ПК и без кода: ссылка уходит только в Telegram владельца, сюда её не отдаём
            return self._drop({"msg": send_link()}, 200)
        d = device((self.headers.get("Authorization") or "").removeprefix("Bearer ").strip(), self._host(), _sig({"sig": self.headers.get("X-Phone")}))
        if not d:
            return self._drop({"msg": "Телефон не привязан", "auth": False}, 401)
        if GUARD:                                # офис выключен: телефон видит это и может его запустить
            if u.path == "/api/office_start":
                GUARD["start"]()
            return self._drop(dict(GUARD["state"](), off=True), 200)
        if not O["license_ok"]():
            return self._drop({"msg": "Офис не активирован"}, 403)
        if u.path == "/api/upload":
            return self._upload(u, n)
        if n > 22_000_000 or not u.path.startswith("/api/"):
            return self._drop({"msg": "Слишком большой запрос"}, 413)
        b, op = self._body(n), u.path[5:]
        if op == "unpair":
            revoke(d["id"], one=True)
            return self._json({"msg": "Телефон отвязан"})
        if op == "app_code":                     # значок на экране «Домой» у iPhone хранит вход отдельно от Safari
            code = new_code("app", d["id"])
            return self._json({"code": code, "link": f"{ST['stable'] or 'https://' + self._host()}/#{code}"})
        try:
            r = {"adm_code": lambda: adm_code(d), "adm_open": lambda: adm_open(d, b.get("code")), "adm": lambda: adm_call(d, b)}.get(op, lambda: call(op, b))()
            if op == "home":
                r["adm"] = adm_view(d)
        except Exception as e:
            log(f"ошибка запроса {op}: {type(e).__name__}: {str(e)[:150]}")
            r = {"msg": "Не получилось — попробуй ещё раз", "again": True}      # страница телефона повторит сама
        if op in ("home", "shop", "item", "channel", "learn", "learn1"):
            r["t"] = media_token(d["id"])
        self._json(r)

    def _host(self) -> str:
        """Где у телефона хранится вход: постоянный адрес (наша страница в рамке) или тот адрес, что открыт в браузере."""
        return "shell" if self.headers.get("X-Shell") else re.sub(r"[^\w.:-]", "", self.headers.get("Host") or "")[:120].lower()

    def _body(self, n: int) -> dict:
        try:
            b = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            return b if isinstance(b, dict) else {}
        except ValueError:
            return {}

    def _save(self, dst: Path, n: int) -> bool:
        left = n
        try:
            with open(dst, "wb") as fh:
                while left > 0:
                    c = self.rfile.read(min(1048576, left))
                    if not c:
                        break
                    fh.write(c)
                    left -= len(c)
        finally:
            if left:
                dst.unlink(missing_ok=True)
        return not left

    def _upload(self, u, n: int):
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        import adbanner
        import examples
        ban = q.get("banner", "")
        if q.get("learn"):                       # ролик, на котором учится агент
            import learn
            dst = learn.upload_path(q.get("name", "")) if 0 < n <= UP_MAX else None
            if not dst:
                return self._drop({"ok": False, "msg": "Нужно видео до 95 МБ — файл больше загрузи на ПК"}, 400)
            if not self._save(dst, n):
                return self._drop({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json({"ok": True, "file": dst.name})
        if q.get("ex"):                          # пример «хочу похоже» для нового цеха
            dst = examples.dst(q["ex"], q.get("name", ""))
            if not dst or not 0 < n <= UP_MAX:
                return self._drop({"ok": False, "msg": "Нужен скриншот или видео до 95 МБ"}, 400)
            if not self._save(dst, n):
                return self._drop({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json(examples.uploaded(q["ex"], dst))
        dst = adbanner.upload_path(q.get("ws", ""), ban, q.get("name", "")) if ban else O["studio_ws"].item_upload_path(q.get("ws", ""), q.get("id", ""), q.get("name", "file.bin"))
        if not dst or not 0 < n <= UP_MAX or not MEDIA.search(dst.name):
            return self._drop({"ok": False, "msg": "Нужны фото, видео или звук до 95 МБ — файлы больше загрузи на ПК"}, 400)
        if not self._save(dst, n):
            return self._drop({"ok": False, "msg": "Загрузка оборвалась"}, 400)
        self._json({"ok": True, "msg": adbanner.uploaded(q.get("ws", ""), ban, dst)} if ban else {"ok": True, "name": dst.name})


class Srv(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not IS_WIN
    slots = threading.BoundedSemaphore(80)       # поток запросов снаружи не должен задушить офис

    def server_bind(self):
        if IS_WIN:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, addr):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        try:
            super().process_request(request, addr)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, addr):
        try:
            super().process_request_thread(request, addr)
        finally:
            self.slots.release()

    def handle_error(self, request, addr):
        pass


def manifest(start: str) -> dict:
    return {"name": "ИИ-офис", "short_name": "ИИ-офис", "start_url": start, "scope": start, "display": "standalone", "lang": "ru",
            "background_color": "#0e0c15", "theme_color": "#0e0c15",
            "icons": [{"src": "/icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}


def serve(on: bool):
    with SRV_LOCK:
        _serve(on and (not GUARD or GUARD["active"]))


def _serve(on: bool):
    want = ("0.0.0.0" if conf()["lan"] else "127.0.0.1") if on else ""
    if ST["bind"] == want:
        return
    if ST["srv"]:
        ST["srv"].shutdown()
        ST["srv"].server_close()
        ST.update(srv=None, bind="")
    if not want:
        return
    for _ in range(1 if GUARD else 12):          # после перезапуска офиса старый ещё закрывается
        try:
            s = Srv((want, PORT), H)
            break
        except OSError as e:
            err = e
            time.sleep(1)
    else:
        ST["msg"] = f"порт {PORT} занят: {err}"
        return
    ST.update(srv=s, bind=want)
    threading.Thread(target=s.serve_forever, daemon=True, name="phone").start()


# ---------------------------------------------------------------- туннель Cloudflare
def cf_exe() -> Path:
    return BASE / "data" / "bin" / ("cloudflared.exe" if IS_WIN else "cloudflared")


def cf_install() -> bool:
    exe, (name, sha) = cf_exe(), CF["nt" if IS_WIN else "posix"]
    mark = exe.with_suffix(".ver")
    if exe.exists() and mark.exists() and mark.read_text() == sha:
        return True
    exe.parent.mkdir(parents=True, exist_ok=True)
    tmp = exe.with_suffix(".part")
    ST["msg"] = "скачиваю модуль связи Cloudflare (~55 МБ)…"
    try:
        h = hashlib.sha256()
        rq = urllib.request.Request(f"https://github.com/cloudflare/cloudflared/releases/download/{CF_VER}/{name}", headers={"User-Agent": "ai-office"})
        with urllib.request.urlopen(rq, timeout=60) as r, open(tmp, "wb") as fh:
            total, got = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1048576):
                fh.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if total:
                    ST["msg"] = f"скачиваю модуль связи Cloudflare: {got * 100 // total}%"
        if h.hexdigest() != sha:
            raise RuntimeError("файл повреждён (не сошлась контрольная сумма)")
        exe.unlink(missing_ok=True)
        tmp.replace(exe)
        if not IS_WIN:
            exe.chmod(0o755)
        mark.write_text(sha)
        return True
    except Exception as e:
        tmp.unlink(missing_ok=True)
        ST["msg"] = f"не скачался модуль связи: {str(e)[:120]} — попробую ещё раз"
        return False


def _tun() -> dict:
    try:
        return json.loads(TUN.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _is_cf(pid: int) -> bool:
    """Тот ли это процесс (номера процессов Windows раздаёт повторно)."""
    if not pid or not O["studio_ws"].pid_alive(pid):
        return False
    try:
        if IS_WIN:
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace",
                                 timeout=20, creationflags=0x08000000).stdout
            return "cloudflared" in out.lower() or not out.strip()       # tasklist промолчал (ПК перегружен) — процесс-то жив
        return "cloudflared" in Path(f"/proc/{pid}/cmdline").read_text(errors="replace")
    except Exception:
        return IS_WIN                            # не ответил tasklist — не повод бросать рабочий адрес


def tunnel_stop():
    pid = int(_tun().get("pid") or 0)
    if _is_cf(pid):
        try:
            if IS_WIN:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=20, creationflags=0x08000000)
            else:
                os.kill(pid, signal.SIGTERM)
        except Exception as e:
            log(f"туннель не остановился: {e}")
    TUN.unlink(missing_ok=True)
    ST.update(url="", ok_at=0.0, bad=0)


def tunnel_start() -> bool:
    """Туннель живёт отдельным процессом: офис обновился и перезапустился — адрес у телефона прежний."""
    if not cf_install():
        return False
    ST["msg"] = "открываю защищённый туннель…"
    empty = BASE / "data" / "phone_tunnel.yml"           # чужой ~/.cloudflared/config.yml не должен подмешаться
    empty.write_text("{}\n", encoding="utf-8")
    with open(TUN_LOG, "wb") as fh:
        p = subprocess.Popen([str(cf_exe()), "tunnel", "--config", str(empty), "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"],
                             cwd=str(cf_exe().parent), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                             creationflags=(0x00000200 | 0x08000000) if IS_WIN else 0, start_new_session=not IS_WIN)
    TUN.write_text(json.dumps({"pid": p.pid, "url": ""}), encoding="utf-8")
    for _ in range(45):
        time.sleep(1)
        if GUARD and not GUARD["active"]:                # офис поднялся сам и открывает туннель — свой убираем
            p.kill()
            return False
        m = re.search(r"https://(?!api\.)[a-z0-9\-]+\.trycloudflare\.com", TUN_LOG.read_text(encoding="utf-8", errors="replace"))
        if m:
            TUN.write_text(json.dumps({"pid": p.pid, "url": m[0]}), encoding="utf-8")
            ST.update(url=m[0], bad=0, ok_at=0.0, msg="туннель открыт, проверяю связь…")
            time.sleep(6)                                # новое имя появляется в интернете не мгновенно
            return True
        if p.poll() is not None:
            break
    tunnel_stop()
    ST["msg"] = "Cloudflare не дал адрес — попробую ещё раз" + (" (проверь интернет или VPN)" if ST["tries"] else "")
    return False


def ping(url: str) -> bool:
    n = secrets.token_hex(8)
    try:
        rq = urllib.request.Request(f"{url}/ping?n={n}", headers={"User-Agent": "ai-office"})
        with urllib.request.urlopen(rq, timeout=15) as r:
            return json.loads(r.read(500).decode()).get("ses") == _h(ST["ses"] + n)[:24]
    except Exception:
        return False


# ---------------------------------------------------------------- постоянный адрес и Telegram
def _server() -> str:
    try:
        s = str(O["office_license"].server() or "").rstrip("/")
        return s if re.fullmatch(r"https://[\w.\-]+", s) else ""
    except Exception:
        return ""


LINK = {"at": 0.0, "day": "", "n": 0}


def _link_text(head: str, code: str = "") -> dict:
    url = f'{ST["stable"] or ST["url"]}/#{new_link()}'
    short = f"\n\nПросит код на экране входа? Введи <code>{code[:4]}-{code[4:]}</code>, он действует 10 минут." if code else ""
    return {"text": f"📱 <b>{head}</b>\n\n👉 <a href=\"{url}\"><b>Открыть ИИ-офис</b></a>\n\nНажми — вход выполнится сам, код не нужен. В офисе будет кнопка «На экран „Домой“»: "
                    f"с ней он открывается как обычное приложение.{short}\n\nСсылка многоразовая. Никому её не пересылай: по ней входят в твой офис.",
            "open": {"text": "📱 Открыть ИИ-офис", "url": url}}


def send_link() -> str:
    """«Прислать ссылку в Telegram» с экрана входа. Нажать может любой, кто знает адрес, поэтому: не чаще раза в минуту,
    не больше 10 в сутки, а сама ссылка приходит только в Telegram, подключённый к этому офису."""
    with LOCK:
        t, day = time.time(), now()[:10]
        if LINK["day"] != day:
            LINK.update(day=day, n=0)
        if t - LINK["at"] < 60:
            return "Код уже отправлен — посмотри в Telegram. Новый можно попросить через минуту"
        if LINK["n"] >= 10 or not ST["url"]:
            return "Сейчас код прислать нельзя — попробуй позже"
        LINK.update(at=t, n=LINK["n"] + 1)
    r = O["notify_call"]("/api/notify/send", _link_text("Вход в ИИ-офис с телефона", new_code("tgc")))
    if r.get("ok"):
        log("отправил в Telegram новую ссылку для входа с телефона")
        return "✅ Отправил в Telegram. Введи здесь 8 цифр из сообщения"
    return "Не получилось: Telegram не подключён к офису или нет связи с сервером"


# ---------- подключение через Telegram: на ПК QR ведёт в бота, владелец жмёт «Запустить» — и бот сам присылает ссылку со входом
TG = {"step": "", "url": "", "till": 0.0, "msg": "", "n": 0}      # step: scan — ждём «Запустить» в боте, send — ждём связь и шлём, sent, fail


def tg_begin(other: bool = False) -> dict:
    """«Подключить через Telegram» на ПК. Если Telegram уже привязан к офису — ссылка уходит сразу."""
    c = conf()
    if not c["on"]:
        c["on"] = True
        save(c)
        WAKE.set()
    call_ = O["notify_call"]
    TG["n"] += 1
    if other:
        call_("/api/notify/unlink")
    r = {} if other else call_("/api/notify/status")
    if r.get("linked"):
        TG.update(step="send", url="", till=time.time() + 300, msg="")
    else:
        r = call_("/api/notify/link")
        if not re.fullmatch(r"https://t\.me/\w+\?start=n_[a-z0-9]+", r.get("url", "")):
            TG.update(step="fail", url="", msg="Не получилось: " + (r.get("msg") or "нет связи с сервером") + ". Подключи телефон по QR-коду ниже")
            return dict(state())
        TG.update(step="scan", url=r["url"], till=time.time() + 1700, msg="")
    threading.Thread(target=_tg_wait, args=(TG["n"],), daemon=True, name="phone_tg").start()
    return dict(state())


def _tg_wait(n: int):
    while TG["n"] == n and TG["step"] in ("scan", "send"):
        if time.time() > TG["till"]:
            TG.update(step="fail", url="", msg="Время вышло — нажми «Подключить через Telegram» ещё раз" if TG["step"] == "scan" else
                      "Связь с интернетом ещё не готова — попробуй через минуту")
            return
        try:
            if TG["step"] == "scan" and O["notify_call"]("/api/notify/status").get("linked"):
                TG.update(step="send", url="", till=time.time() + 300)
            if TG["step"] == "send" and ST["ok_at"] and ST["url"] and TG["n"] == n:
                r = O["notify_call"]("/api/notify/send", _link_text("ИИ-офис на телефоне"))
                if r.get("ok"):
                    TG.update(step="sent", till=time.time() + 600)
                    log("отправил в Telegram ссылку для входа с телефона")
                    return
                TG["msg"] = r.get("msg", "")
        except Exception as e:
            TG["msg"] = str(e)[:120]
        time.sleep(3)


def stable_push(force: bool = False):
    """Сообщаем серверу лицензий текущий адрес туннеля. Старый сервер такого не умеет — тогда просто без постоянного адреса."""
    if not ST["url"] or (not force and time.time() - ST["stable_at"] < 1800):
        return
    ST["stable_at"] = time.time()
    c = conf()
    r = O["notify_call"]("/api/phone/register", {"id": c["id"], "url": ST["url"]})
    ok = bool(r.get("ok")) and r.get("phone") == 1
    ST["stable"] = f"{_server()}/p/{c['id']}" if ok else ""
    if ok and c.get("told") != ST["url"]:
        c["told"] = ST["url"]
        save(c)
    elif not ok and c.get("told") != ST["url"] and c["devices"]:       # адрес сменился, постоянного нет — шлём в Telegram
        t = O["notify_call"]("/api/notify/send", _link_text("Новый адрес ИИ-офиса для телефона"))
        if t.get("ok"):
            c["told"] = ST["url"]
            save(c)


# ---------------------------------------------------------------- присмотр
def _awake(on: bool):
    if IS_WIN:                                   # не даём ПК уснуть (экран гаснет как обычно)
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if on else 0))
        except Exception:
            pass


def _step():
    c = conf()
    _awake(bool(c["on"] and c["awake"]))
    serve(c["on"])
    if not c["on"]:
        if ST["url"] or TUN.exists():
            tunnel_stop()
        ST["msg"] = ""
        return 5
    if not ST["srv"]:
        return 20
    t = _tun()
    if not ST["url"] and t.get("url") and _is_cf(int(t.get("pid") or 0)):
        ST["url"] = t["url"]                     # офис перезапускался, туннель работает дальше
    if not ST["url"] or not _is_cf(int(t.get("pid") or 0)):
        if t.get("url") and ping(t["url"]):      # по прежнему адресу отвечает этот офис — менять его незачем
            ST.update(url=t["url"], bad=0, ok_at=time.time(), msg="")
            return 45
        if t.get("url"):
            log(f"прежний адрес для телефона не отвечает (туннель {t.get('pid')}: {'работает' if _is_cf(int(t.get('pid') or 0)) else 'закрыт'}) — открываю новый")
        ST["url"] = ""
        ST["tries"] += 1
        if not tunnel_start():
            return min(300, 15 * ST["tries"])
        ST["tries"] = 0
    if ping(ST["url"]):
        ST.update(bad=0, ok_at=time.time(), msg="")
        stable_push(force=conf().get("told") != ST["url"] and time.time() - ST["stable_at"] > 60)
        prune()
        return 45
    if not O["net_online"]():
        ST["msg"] = "нет интернета — жду"
        return 20
    ST["bad"] += 1
    ST["msg"] = "проверяю связь через туннель…"
    gone = re.search(r"(?i)tunnel not found", TUN_LOG.read_text(encoding="utf-8", errors="replace")[-20000:]) if TUN_LOG.exists() else None
    if ST["bad"] >= (3 if gone else 20):         # новый адрес — это новый вход с телефона, поэтому не спешим: короткие сбои связи пережидаем (~5 минут)
        log("туннель перестал отвечать — открываю заново")
        tunnel_stop()
        return 2
    return 12


WAKE = threading.Event()


def _loop():
    while True:
        try:
            if GUARD and not GUARD["active"]:
                serve(False)
                ST.update(url="", ok_at=0.0, bad=0, tries=0)
                w = 3600
            else:
                w = _step()
        except Exception as e:
            ST["msg"] = f"ошибка: {str(e)[:120]}"
            log(ST["msg"])
            w = 30
        WAKE.wait(w)
        WAKE.clear()


def start(ns: dict):
    O.update({k: ns[k] for k in ("log", "studio_ws", "ws_post", "AI", "office_dist", "office_license", "license_ok", "notify_call", "net_online", "NET", "load_agents", "agent_pids",
                                 "videos_all", "clipq", "prepared_file", "video_thumb", "start_agent", "stop_agent", "caption_save", "publish_now", "chan_of",
                                 "respawn", "bg", "RELOAD", "TT_LOCK", "changelog", "chan_stats")})
    if ST["started"]:
        return
    ST.update(started=True, ses=secrets.token_hex(16))
    threading.Thread(target=_loop, daemon=True, name="phone_link").start()


def guard_start(ns: dict, state, start):
    """Сторож у часов: пока офис выключен, на том же порту и через тот же туннель отвечает он — чтобы офис можно было
    запустить с телефона. Из офиса ему нужны только журнал, проверка процессов, интернет и отправка нового адреса."""
    O.update(ns)
    GUARD.update(state=state, start=start, active=False)
    ST.update(started=True, ses=secrets.token_hex(16))
    threading.Thread(target=_loop, daemon=True, name="phone_guard").start()


def guard_active(on: bool):
    if GUARD["active"] == on:
        return
    GUARD["active"] = on
    if not on:
        serve(False)                             # офис поднимается — порт нужен ему сразу
        _awake(False)
    WAKE.set()


# ---------------------------------------------------------------- управление на ПК (только из окна офиса)
def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def revoke(did: str, one: bool = False) -> bool:
    """Отключить телефон целиком (все его входы) или, если просит он сам, только этот вход."""
    with LOCK:
        c = conf()
        n = len(c["devices"])
        c["devices"] = [d for d in c["devices"] if d["id"] != did and (one or d.get("phone") != did) and (did != OLD or "host" in d)]
        drop_codes(c)                            # иначе отключённый телефон вошёл бы снова по старой ссылке
        save(c)
        return len(c["devices"]) < n


def state() -> dict:
    c = conf()
    live = bool(ST["ok_at"] and ST["url"])
    ip = lan_ip() if c["on"] and c["lan"] else ""
    return {"on": c["on"], "lan": c["lan"], "awake": c["awake"], "live": live, "msg": ST["msg"], "url": ST["url"] if live else "",
            "stable": ST["stable"] if live else "", "lan_url": f"http://{ip}:{PORT}" if ip else "",
            "devices": phones(c["devices"]), "tg": {k: TG[k] for k in ("step", "url", "msg")} if TG["till"] > time.time() or TG["step"] == "fail" else {"step": ""}}


def post(op: str, b: dict) -> dict:
    if op == "tg":                               # тут запросы в сеть — без общего замка
        return tg_begin(bool(b.get("other")))
    if op == "tg_stop":
        TG.update(step="", url="", n=TG["n"] + 1)
        return state()
    with LOCK:
        c = conf()
        if op == "on":
            c["on"] = bool(b.get("on"))
            if not c["on"]:
                drop_codes(c)
            save(c)
            msg = "Включаю доступ с телефона…" if c["on"] else "Доступ с телефона выключен"
        elif op in ("lan", "awake"):
            c[op] = bool(b.get("on"))
            save(c)
            msg = "Сохранено"
        elif op == "revoke":
            msg = "Телефон отключён" if revoke(str(b.get("id", ""))) else "Уже отключён"
        elif op == "pair":
            s = state()
            base = (s["stable"] or s["url"]) if not b.get("lan") else s["lan_url"]
            if not base:
                return {"msg": "Связь ещё не готова — подожди полминуты"}
            code = new_code("qr")
            return {"code": f"{code[:4]}-{code[4:]}", "link": f"{base}/#{code}" if base != s["stable"] else f"{base}#{code}", "sec": 600}
        else:
            return {"msg": "?"}
    WAKE.set()
    return dict(state(), msg=msg)
