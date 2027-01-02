"""
YouTube Shorts для ИИ-офиса: вход (ты сам входишь в Google в обычном окне Chrome) и загрузка роликов
в YouTube Studio с отложенной публикацией. Работает в окружении TikTok-загрузчика (там есть Playwright).

    python youtube_worker.py login  <канал>
    python youtube_worker.py check  <канал>
    python youtube_worker.py stats  <канал>          (подписчики и просмотры роликов — из YouTube Studio)
    python youtube_worker.py delete <канал> <job.json> [dry]      (удалить ролик навсегда; dry — только открыть окно удаления)
    python youtube_worker.py upload <канал> <видео.mp4> <meta.json> <когда: местное время ISO или now>

meta.json: {"title": "...", "description": "..."}.  Последняя строка вывода — JSON {"ok": ..., "msg": ...}.
Пароль нигде не сохраняется: вход живёт в отдельном профиле браузера youtube\\<канал>\\profile.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "youtube"
UK_MON = ["січ.", "лют.", "бер.", "квіт.", "трав.", "черв.", "лип.", "серп.", "вер.", "жовт.", "лист.", "груд."]
RU_MON = ["янв.", "февр.", "мар.", "апр.", "мая", "июн.", "июл.", "авг.", "сент.", "окт.", "нояб.", "дек."]


def out(ok: bool, msg: str, **kw):
    print(json.dumps({"ok": ok, "msg": msg, **kw}, ensure_ascii=True), flush=True)
    sys.exit(0 if ok else 1)


def chan_dir(ch: str) -> Path:
    d = ROOT / ch
    d.mkdir(parents=True, exist_ok=True)
    return d


def browser_exe() -> tuple[str, str]:
    """(путь к exe, канал Playwright): Chrome, если есть, иначе Edge."""
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
              os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")):
        if Path(p).exists():
            return p, "chrome"
    w = shutil.which("chrome")
    if w:
        return w, "chrome"
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if Path(p).exists():
            return p, "msedge"
    return "", "chrome"


def open_ctx(ch: str, show: bool = False):
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    args = [] if show or os.environ.get("YT_WINDOW") == "show" else ["--start-minimized"]
    kw = dict(channel=browser_exe()[1], headless=False, args=args, viewport={"width": 1280, "height": 900})
    try:
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), chromium_sandbox=True,
                                                    ignore_default_args=["--enable-automation", "--no-sandbox"], **kw)
    except Exception:
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), **kw)
    ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if args:        # окно свёрнуто, чтобы не мешать работать (YT_WINDOW=show — показывать)
        try:
            cdp = page.context.new_cdp_session(page)
            wid = cdp.send("Browser.getWindowForTarget")["windowId"]
            cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "minimized"}})
        except Exception:
            pass
    return pw, ctx, page


def close_ctx(pw, ctx):
    for x in (ctx.close, pw.stop):
        try:
            x()
        except Exception:
            pass


def studio_channel(page) -> str:
    """Открывает YouTube Studio; возвращает id канала (UC…) или '' если не вошли / канала нет."""
    page.goto("https://studio.youtube.com/", wait_until="domcontentloaded", timeout=120000)
    for _ in range(100):
        try:
            href = page.evaluate("location.href") or page.url
        except Exception:
            href = page.url
        try:     # id канала есть и в ссылках меню Студии — на случай, если адрес ещё не сменился
            href += " " + (page.evaluate("Array.from(document.querySelectorAll('a[href*=\"/channel/UC\"]')).map(a=>a.href).join(' ')") or "")
        except Exception:
            pass
        m = re.search(r"/channel/(UC[\w-]+)", href)
        if m:
            time.sleep(3)
            for sel in ("ytcp-button#dismiss-button", "#dismiss-button", "ytcp-warm-welcome-dialog #close-button"):
                try:      # окно «Добро пожаловать в Студию» при первом входе
                    b = page.locator(sel).first
                    if b.is_visible():
                        b.click(timeout=5000)
                except Exception:
                    pass
            return m.group(1)
        # accounts.google.com мелькает и при «тихом» входе (перенаправление) — считаем, что входа нет, только
        # если там видна форма ввода логина
        try:
            if "accounts.google.com" in page.url and page.locator("#identifierId, input[type=email]").first.is_visible():
                return ""
        except Exception:
            pass
        time.sleep(1.5)
    return ""


def _stage(ch: str, name: str):
    try:
        (chan_dir(ch) / "stage.txt").write_text(name, encoding="utf-8")
    except OSError:
        pass


def _profile_busy(prof: Path) -> bool:
    """Профиль держит открытый Chrome (Windows не даёт удалить его файл-замок)."""
    try:
        (prof / "lockfile").unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return True
    return False


def cmd_login(ch: str, url: str = ""):
    """Обычное окно Chrome (не автоматизированное — Google иначе не пускает) с профилем канала.
    Владелец входит в Google, открывает YouTube Studio своего канала и закрывает окно."""
    exe, _ = browser_exe()
    if not exe:
        out(False, "не нашёл Google Chrome или Edge — установи Chrome (google.com/chrome) и нажми ещё раз")
    import tiktok_worker as W
    prof = chan_dir(ch) / "profile"
    _stage(ch, "wait")
    before = W._browser_windows()
    W.raise_new_window(before)
    p = subprocess.Popen([exe, f"--user-data-dir={prof}", "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                          "--new-window", url or "https://studio.youtube.com/"])
    t0, seen, gone = time.time(), False, 0.0
    while time.time() - t0 < 1500:
        time.sleep(2)
        if p.poll() is not None and not _profile_busy(prof):
            break
        if os.name == "nt" and p.poll() is None:      # окно закрыли, а Chrome остался в фоне — дальше ждать нечего
            mine = [h for h, pid in W._browser_windows().items() if pid == p.pid]
            seen = seen or bool(mine)
            gone = 0.0 if mine or not seen else gone or time.time()
            if gone and time.time() - gone > 6:
                p.terminate()
                break
    else:
        out(False, "окно входа открыто дольше 25 минут — закрой его и нажми «Войти» ещё раз")
    if time.time() - t0 < 5 and p.returncode not in (0, None):
        out(False, f"браузер не запустился (код {p.returncode}) — перезагрузи ПК или переустанови Chrome")
    _stage(ch, "check")
    time.sleep(3)
    cmd_check(ch)


# весь видимый текст страницы вместе с теневыми деревьями: Студия рисует почти всё в них
DEEP_TEXT = """() => { const o = []; const walk = n => { if (n.nodeType === 3) { const t = n.nodeValue.trim(); if (t) o.push(t); return; }
  if (n.nodeType !== 1 && n.nodeType !== 11) return; if (['SCRIPT', 'STYLE', 'TEMPLATE'].includes(n.nodeName)) return;
  if (n.shadowRoot) walk(n.shadowRoot); for (let c = n.firstChild; c; c = c.nextSibling) walk(c); }; walk(document.body); return o.join('\\n'); }"""
SUBS_WORD = r"subscriber|подписчик|підписник|abonn|suscriptor|iscritt|inscrit|subskryb|abone|odběratel|abonat"
NOW_WORD = r"current|текущ|поточн|aktuell|actual|actuel|attual|atua|obecn|bieżąc|mevcut|şu an|aktuáln|huidig"


VIEWS = {"VIEWS", "EXTERNAL_VIEWS", "VIDEO_VIEWS"}      # как аналитика Студии называет показатель «Просмотры»


def _own_subs(node, cid: str, mine: bool = False):
    """Подписчики именно этого канала: в ответах Студии бывают и чужие каналы (новые подписчики со своими счётчиками)."""
    if isinstance(node, dict):
        c = node.get("channelId") or node.get("externalChannelId")
        if isinstance(c, str) and c.startswith("UC"):
            mine = c == cid
        if mine:
            for k, v in node.items():
                if k.lower() in ("subscribercount", "subscriberscount", "currentsubscribercount") and str(v).isdigit():
                    return int(v)
        node = list(node.values())
    if isinstance(node, list):
        for x in node:
            r = _own_subs(x, cid, mine)
            if r is not None:
                return r
    return None


def _studio_video(v: dict) -> dict | None:
    """Строка списка «Контент» → вышедший ролик. Черновики, закрытые и отложенные не считаются."""
    m, now = v.get("metrics") or {}, time.time()
    at = str(v.get("timePublishedSeconds") or "")
    if not v.get("videoId") or not at.isdigit() or not 0 < int(at) <= now:
        return None
    if "PUBLIC" not in str(v.get("privacy") or v.get("visibility") or "PUBLIC").upper() or (v.get("scheduledPublishingDetails") or {}).get("scheduledPublishings"):
        return None
    if str(m.get("viewCount", "")).isdigit():
        n = int(m["viewCount"])
    else:
        n = None                                 # счётчика в ответе нет — это не ноль
    return {"id": v["videoId"], "title": str(v.get("title") or "")[:90], "views": n,
            "at": dt.datetime.fromtimestamp(int(at), dt.timezone.utc).isoformat()[:16]}


def _text_subs(txt: str) -> str:
    """«Текущее число подписчиков / 1 234» с главной страницы Студии — на любом из языков."""
    rows = [x.strip() for x in txt.splitlines() if x.strip()]
    for i, x in enumerate(rows[:-1]):
        if re.search(SUBS_WORD, x, re.I) and re.search(NOW_WORD, x, re.I) and len(x) < 60 and re.fullmatch(r"\d[\d.,\s\u00a0\u202f]*(?:тыс\.?|тис\.?|млн\.?|K|M|Tsd\.?|Mio\.?)?", rows[i + 1], re.I):
            return rows[i + 1]
    return ""


def _days_of(rows: list) -> dict:
    """[{x: время, y: число}, …] с шагом в сутки → {день: число}. Ноль Студия может не писать вовсе."""
    if len(rows) < 7 or not all(isinstance(r, dict) for r in rows):
        return {}
    val = lambda v: float(v) if not isinstance(v, (bool, dict, list, type(None))) and re.fullmatch(r"\d+(\.\d+)?", str(v)) else None      # noqa: E731
    keys = {k for r in rows for k in r if val(r[k]) is not None}
    for t in keys:
        ts = [val(r.get(t)) for r in rows]
        if None in ts or not all(1e9 < x < 1e14 for x in ts):
            continue
        ts = [x / 1000 if x > 1e11 else x for x in ts]
        rest = keys - {t}
        if len(rest) == 1 and all(abs(b - a - 86400) <= 3700 for a, b in zip(ts, ts[1:], strict=False)):
            v = rest.pop()
            return {dt.datetime.fromtimestamp(x, dt.timezone.utc).date().isoformat(): int(val(r.get(v)) or 0) for x, r in zip(ts, rows, strict=True)}
    return {}


def _daily_views(node, metric: str = "") -> list[dict]:
    """Просмотры канала по дням в ответах аналитики Студии. Имена полей у неё внутренние и меняются, поэтому ищем по смыслу: ряд чисел
    с шагом в сутки (или столбцы «дата» и «число») внутри блока, у которого показатель — просмотры."""
    res = []
    if isinstance(node, dict):
        m = node.get("metric")
        m = m.get("type") if isinstance(m, dict) else m
        metric = m if isinstance(m, str) else metric
        dates = next((c["dateIds"]["values"] for c in node.get("dimensionColumns") or [] if isinstance(c, dict) and isinstance((c.get("dateIds") or {}).get("values"), list)), None)
        for c in node.get("metricColumns") or [] if dates else []:
            m, v = c.get("metric") or {}, (c.get("counts") or {}).get("values")
            if str(m.get("type") if isinstance(m, dict) else m).upper() in VIEWS and isinstance(v, list) and len(v) == len(dates) and all(re.fullmatch(r"20\d{6}", str(d)) for d in dates):
                res.append({f"{str(d)[:4]}-{str(d)[4:6]}-{str(d)[6:]}": int(float(n or 0)) for d, n in zip(dates, v, strict=True)})
        node = list(node.values())
    if isinstance(node, list):
        if metric.upper() in VIEWS and (d := _days_of(node)):
            res.append(d)
        for x in node:
            if isinstance(x, (dict, list)):
                res += _daily_views(x, metric)
    return res


def _best_daily(rows: list[dict]) -> dict:
    """Рядов бывает несколько: прошлый период для сравнения и отдельно Shorts. Нужен самый свежий, а из них самый большой."""
    return max(rows, key=lambda d: (max(d), sum(d.values())), default={})


def _collect_stats(page, ch: str, cid: str) -> dict:
    """Подписчики и ролики канала из YouTube Studio. Берём готовые данные, которыми Студия рисует свои страницы: в них точные
    числа, и они не зависят от языка аккаунта и от того, скрыт ли счётчик подписчиков на канале."""
    got = {"subs": None, "how": "", "vids": {}, "urls": [], "lists": 0, "last": "", "daily": [], "raw": []}

    def on_resp(r):
        if "/youtubei/" not in r.url:
            return
        try:
            d = r.json()
        except Exception:
            return
        got["urls"].append(r.url.split("?")[0].rsplit("/", 1)[-1])
        if got["subs"] is None and (n := _own_subs(d, cid)) is not None:
            got.update(subs=n, how="данные Студии")
        if isinstance(d, dict) and isinstance(d.get("videos"), list) and "video" in r.url:
            got["last"] = ""                          # самый старый ролик этой страницы списка
            for v in d["videos"]:
                if isinstance(v, dict) and (x := _studio_video(v)):
                    got["vids"][x["id"]] = x
                    got["last"] = min(got["last"] or x["at"], x["at"])
            got["lists"] += 1
        if "yta" in r.url or "analytic" in r.url.lower():
            got["daily"] += _daily_views(d)
            got["raw"].append({"url": r.url.split("?")[0], "data": d})
    page.on("response", on_resp)
    text, edge = "", (dt.date.today().replace(day=1) - dt.timedelta(days=1)).isoformat()
    try:
        for tab in ("", "/videos/upload", "/videos/short"):
            seen = got["lists"]
            try:
                page.goto(f"https://studio.youtube.com/channel/{cid}{tab}", wait_until="domcontentloaded", timeout=90000)
            except Exception:
                continue
            for i in range(20):
                page.wait_for_timeout(1000)      # не time.sleep: во время него Playwright не раздаёт ответы страницы
                if tab and got["lists"] > seen:
                    break
                if not tab and i >= 4:
                    try:
                        text = page.evaluate(DEEP_TEXT)[:60000]
                    except Exception:
                        pass
                    if got["subs"] is None and (t := _text_subs(text)):
                        got.update(subs=t, how="главная страница Студии")
                    if got["subs"] is not None:
                        break
            for _ in range(8 if tab and got["lists"] > seen else 0):      # на странице списка 30 роликов — листаем до начала месяца
                seen, nxt = got["lists"], page.locator("#navigate-after").first
                try:
                    if (got["last"] and got["last"][:10] < edge) or not nxt.is_visible() or not nxt.is_enabled() or nxt.get_attribute("disabled") is not None or nxt.get_attribute("aria-disabled") == "true":
                        break
                    nxt.click(timeout=5000)
                except Exception:
                    break
                for _ in range(15):
                    page.wait_for_timeout(700)
                    if got["lists"] > seen:
                        break
                else:
                    break
        try:                                     # просмотры по дням: из них складываются точные неделя и месяц
            page.goto(f"https://studio.youtube.com/channel/{cid}/analytics/tab-overview/period-default", wait_until="domcontentloaded", timeout=90000)
            for _ in range(20):
                page.wait_for_timeout(1000)
                if got["daily"]:
                    page.wait_for_timeout(1500)
                    break
        except Exception:
            pass
        if got["subs"] is None:                  # запасной путь: страница канала глазами вошедшего владельца
            try:
                page.goto(f"https://www.youtube.com/channel/{cid}?hl=en", wait_until="domcontentloaded", timeout=60000)
                h = page.content()
                i = max(h.find('"pageHeaderRenderer"'), h.find('"c4TabbedHeaderRenderer"'))
                h = h[i:i + 30000] if i >= 0 else h      # только шапка: ниже бывают чужие каналы со своими подписчиками
                m = re.search(r'"([\d.,]+\s?[KMB]?) subscribers?"', h)
                if m:
                    got.update(subs=m.group(1), how="страница канала")
            except Exception:
                pass
    finally:
        try:
            page.remove_listener("response", on_resp)
        except Exception:
            pass
    vids, daily = sorted(got["vids"].values(), key=lambda v: v["at"], reverse=True)[:400], _best_daily(got["daily"])
    try:      # для разбора, если чисел не будет: что ответила Студия (без паролей и ключей)
        (chan_dir(ch) / "last_stats.txt").write_text(
            f"{dt.datetime.now():%Y-%m-%d %H:%M}\nподписчики: {got['subs']} ({got['how'] or 'не нашёл'})\nроликов: {len(vids)}, списков: {got['lists']}\n"
            f"просмотры по дням: {json.dumps(daily) if daily else 'не нашёл, ответы аналитики — в last_analytics.json'}\n"
            f"ответы: {', '.join(sorted(set(got['urls'])))}\n\n{text[:3000]}", encoding="utf-8")
        raw = chan_dir(ch) / "last_analytics.json"
        if daily:
            raw.unlink(missing_ok=True)
        else:
            raw.write_text(json.dumps(got["raw"], ensure_ascii=False)[:3_000_000], encoding="utf-8")
    except OSError:
        pass
    return {"subs": got["subs"], "videos": vids, "daily": daily}


def cmd_stats(ch: str):
    pw, ctx, page = open_ctx(ch)
    try:
        cid = studio_channel(page)
        if not cid:
            out(False, "вход в YouTube устарел — нужно «Войти в YouTube» заново")
        r = _collect_stats(page, ch, cid)
    finally:
        close_ctx(pw, ctx)
    if r["subs"] is None and not r["videos"]:
        out(False, "YouTube Studio не отдала статистику")
    out(True, f"роликов: {len(r['videos'])}", channel=cid, **r)


def cmd_check(ch: str):
    pw, ctx, page = open_ctx(ch)
    try:
        cid = studio_channel(page)
        try:      # для разбора: что видит проверка (без паролей — только адрес и текст страницы)
            page.screenshot(path=str(chan_dir(ch) / "last_check.png"))
            (chan_dir(ch) / "last_check.txt").write_text(page.url + "\n\n" + page.inner_text("body")[:3000],
                                                       encoding="utf-8")
        except Exception:
            pass
        name, st = "", {"subs": None, "videos": [], "daily": {}}
        if cid:
            try:
                name = page.locator("#entity-name").first.inner_text(timeout=8000).strip()
            except Exception:
                pass
            try:                 # заодно подписчики и просмотры: карточка цеха покажет их сразу после входа
                st = _collect_stats(page, ch, cid)
            except Exception:
                pass
    finally:
        close_ctx(pw, ctx)
    if not cid:
        out(False, "вход не найден: войди в Google, дождись страницы YouTube Studio и только потом закрой окно (у аккаунта должен быть канал)")
    (chan_dir(ch) / "login.json").write_text(json.dumps({"at": dt.datetime.now().isoformat(timespec="minutes"),
                                                         "channel": cid, "name": name, "subs": st["subs"]}, ensure_ascii=False),
                                            encoding="utf-8")
    out(True, f"вход выполнен: {name or cid}", channel=cid, name=name, subs=st["subs"], videos=st["videos"], daily=st["daily"])


def cmd_cookies(ch: str, dst: str):
    """Куки YouTube из профиля канала — для yt-dlp, когда YouTube просит «войдите, что вы не бот».
    Файл остаётся только на ПК (youtube\\<канал>\\yt_cookies.txt), в журналы не пишется."""
    pw, ctx, page = open_ctx(ch)
    try:
        page.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=120000)
        time.sleep(5)
        cookies = ctx.cookies(["https://www.youtube.com", "https://accounts.google.com", "https://google.com"])
    finally:
        close_ctx(pw, ctx)
    if not any(c["name"] in ("SAPISID", "__Secure-3PSID", "LOGIN_INFO") for c in cookies):
        out(False, "в профиле нет входа в YouTube")
    far = int(time.time()) + 30 * 86400
    lines = ["# Netscape HTTP Cookie File"]
    for c in cookies:
        dom = c.get("domain", ".youtube.com")
        lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE", c.get("path", "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(int(c.get("expires") or 0) if (c.get("expires") or 0) > 0 else far),
                                c["name"], c["value"]]))
    Path(dst).write_text("\n".join(lines) + "\n", encoding="utf-8")
    out(True, f"куки сохранены ({len(cookies)})")


def _keep_upload(page):
    """Если всплыло «Отмена загрузки?» — жмём «Закрыть» (загрузку НЕ отменяем)."""
    try:
        dlg = page.get_by_text(re.compile(r"Отмена загрузки|Cancel upload", re.I))
        if dlg.count() and any(x.is_visible() for x in dlg.all()[:3]):
            box = page.locator("tp-yt-paper-dialog, ytcp-dialog, [role=dialog], [role=alertdialog]").filter(
                has_text=re.compile(r"Отмена загрузки|Cancel upload", re.I)).last
            box.get_by_role("button", name=re.compile(r"^\s*(Закрыть|Close)\s*$", re.I)).first.click(timeout=5000)
            time.sleep(1)
    except Exception:
        pass


OVER = """el => { const r = el.getBoundingClientRect(), t = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!t || el.contains(t) || t.contains(el)) return ''; const b = t.closest('[role=dialog],[role=listbox],tp-yt-iron-dropdown,tp-yt-paper-dialog,ytcp-dialog') || t;
    return (b.tagName.toLowerCase() + (b.id ? '#' + b.id : '') + ' ' + (b.innerText || '').replace(/\\s+/g, ' ').slice(0, 80)).trim(); }"""


def _calm(page):
    """Убирает с формы то, что всплывает само: подсказки хэштегов под описанием, «Понятно» у новинок Студии. Escape не жмём — он закрывает окно загрузки."""
    try:
        page.evaluate("() => { let e = document.activeElement; while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement; if (e && e !== document.body) e.blur(); }")
        time.sleep(.4)
        tip = page.get_by_role("button", name=re.compile(r"^\s*(Понятно|ОК|OK|Got it|Зрозуміло|Verstanden|J.ai compris)\s*$", re.I))
        for b in tip.all()[:3]:
            if b.is_visible():
                b.click(timeout=3000)
                time.sleep(.4)
    except Exception:
        pass
    _keep_upload(page)


def _press(page, loc, what: str, radio: bool = False, wait: int = 30000):
    """Нажать кнопку Студии, даже если её что-то перекрыло: обычный клик → убрать всплывшее и ещё раз → клик мимо перекрытия.
    У переключателя проверяем, что он включился. Не вышло — понятная причина вместо текста браузера."""
    loc.wait_for(state="attached", timeout=wait)
    on = lambda: loc.get_attribute("aria-checked", timeout=3000) == "true" or loc.get_attribute("checked", timeout=3000) is not None      # noqa: E731
    if radio and on():
        return                                           # уже выбрано (настройка канала)
    over, err, hit = "", None, False
    for step in range(4):
        try:
            if step < 2:
                loc.click(timeout=8000 if step else 12000)
            elif step == 2:
                loc.evaluate("el => el.click()")
            else:
                loc.focus(timeout=3000)
                page.keyboard.press("Space")
            hit = hit or step < 2
            time.sleep(.5)
            if not radio or on() or loc.get_attribute("aria-checked", timeout=3000) is None:
                if step:
                    print(f"{what}: нажал с {step + 1}-й попытки", over, flush=True)
                return
        except Exception as e:
            err = e
            try:
                over = over or str(loc.evaluate(OVER) or "")
            except Exception:
                pass
        _calm(page)
    if radio and loc.get_attribute("aria-disabled") == "true" and page.locator("tp-yt-paper-radio-button[name^='VIDEO_MADE_FOR_KIDS'][aria-checked='true']").count():
        print(f"{what}: выбор закреплён в YouTube Studio, оставляю его", flush=True)
        return
    if hit:                                              # клик прошёл, а состояние Студия не показала — дальше решит кнопка «Далее»
        print(f"{what}: нажал, но включился ли — не видно", flush=True)
        return
    if err:
        print(f"{what}: {str(err)[:1500]}", flush=True)
    raise RuntimeError(f"не нажимается «{what}»" + (f" — её закрывает окно «{over[:80]}»" if over else ""))


def _type_box(page, sel: str, text: str):
    """Пишем в поле Студии (contenteditable). Фокус ставим именно на это поле и проверяем, что текст попал туда —
    иначе описание может уйти в поле названия."""
    box = page.locator(sel).first
    box.wait_for(state="visible", timeout=60000)
    want = re.sub(r"\s+", " ", text or "").strip()
    for attempt in range(3):
        _keep_upload(page)
        box.scroll_into_view_if_needed()
        box.click()
        box.focus()
        time.sleep(0.4)
        if not box.evaluate("el => el === document.activeElement || el.contains(document.activeElement)"):
            time.sleep(1)
            continue
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        if text:
            page.keyboard.insert_text(text)
        time.sleep(0.6)
        got = re.sub(r"\s+", " ", box.inner_text() or "").strip()
        if got[:40] == want[:40]:
            _keep_upload(page)   # Escape не жмём: в окне загрузки он вызывает «Отмена загрузки»
            return
    raise RuntimeError(f"не получилось заполнить поле {sel}")


def _fmt_date(d: dt.date, sample: str) -> str:
    s = sample or ""
    if re.search(r"\d{1,2}\.\d{1,2}\.\d{4}", s):
        return d.strftime("%d.%m.%Y")
    if re.search(r"\d\s*р\.|[іїєґ]|лют|бер\.|квіт|трав|черв|лип|серп|вер\.|жовт|лист|груд", s, re.I):
        return f"{d.day} {UK_MON[d.month - 1]} {d.year} р."
    if re.search(r"[а-яё]", s, re.I):
        return f"{d.day} {RU_MON[d.month - 1]} {d.year} г."
    if re.search(r"\d{4}-\d{2}-\d{2}", s):
        return d.isoformat()
    return d.strftime("%b ") + str(d.day) + d.strftime(", %Y")


def _fmt_time(t: dt.datetime, sample: str) -> str:
    if re.search(r"[AaPp]\.?\s*[Mm]", sample or ""):
        return t.strftime("%I:%M %p").lstrip("0")
    return t.strftime("%H:%M")


def _wrong_date(text: str, d: dt.date) -> bool:
    """Студия не поняла дату и оставила свою: ролик вышел бы не в тот день. Непонятную запись ошибкой не считаем."""
    from tiktok_worker import _is_date, _months
    n = [int(x) for x in re.findall(r"\d+", text or "")]
    m = _months(text or "")
    if len(m) == 1 and any(x > 2000 for x in n):
        return m != {d.month} or d.day not in n or d.year not in n
    return len(n) == 3 and max(n) > 2000 and not _is_date(text, d) and n != [d.month, d.day, d.year]


def _wait_upload(page, limit: int = 1500):
    """Ждём, пока файл догрузится (проценты пропадут из строки прогресса)."""
    t0 = time.time()
    gone = 0
    while time.time() - t0 < limit:
        try:
            txt = " ".join(x.inner_text() for x in page.locator(".progress-label, ytcp-video-upload-progress").all()[:3])
        except Exception:
            txt = ""
        if txt and not re.search(r"\d+\s*%", txt):
            return
        try:      # окно загрузки закрыли (загрузку отменили вручную) — не ждём часами
            alive = (page.locator(".progress-label, ytcp-video-upload-progress").count() > 0
                     or page.locator("#next-button, #done-button").count() > 0)
            gone = 0 if alive else gone + 1
        except Exception:
            gone = gone          # временная ошибка страницы — не считаем
        if gone >= 20:
            raise RuntimeError("окно загрузки закрыто — загрузку отменили")
        time.sleep(3)
    raise RuntimeError(f"файл не догрузился за {limit // 60} минут")


def _snap(page, ch: str, name: str):
    """Снимок шага загрузки (youtube\\<канал>\\steps) — чтобы разбирать сбои по картинкам."""
    try:
        d = chan_dir(ch) / "steps"
        d.mkdir(exist_ok=True)
        page.screenshot(path=str(d / f"{name}.png"))
    except Exception:
        pass


def _open_upload(page, ch: str):
    """Окно загрузки: по ссылке ?d=ud оно открывается не всегда — тогда «Создать» → «Загрузить видео».
    Кнопку ищем по тексту (у Студии меняются id и оформление, в т.ч. тёмная тема)."""
    inp = page.locator("input[type=file]").first
    try:
        inp.wait_for(state="attached", timeout=15000)
        return
    except Exception:
        pass
    create_re = re.compile(r"^\s*(Создать|Create|Створити|Erstellen)\s*$", re.I)
    upload_re = re.compile(r"Загрузить видео|Upload videos?|Завантажити відео|Videos? hochladen", re.I)
    for attempt in range(4):
        try:            # на главной Студии есть отдельная кнопка-стрелка «Загрузить видео» — сначала она
            up = page.get_by_role("button", name=upload_re)
            if up.count() and up.first.is_visible() and not up.first.is_disabled():
                up.first.click(timeout=10000)
                inp.wait_for(state="attached", timeout=30000)
                return
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
        try:
            btn = None
            # именно «Создать» в шапке Студии, не «Создать Shorts» в карточке на главной
            for cand in (page.locator("ytcp-header, #header, header").get_by_role("button", name=create_re),
                         page.get_by_role("button", name=create_re),
                         page.locator("ytcp-button#create-icon, #create-icon")):
                try:
                    cand.first.wait_for(state="visible", timeout=10000)
                    btn = cand.first
                    break
                except Exception:
                    continue
            if btn is None:
                raise RuntimeError("нет кнопки «Создать»")
            if btn.is_disabled() or (btn.get_attribute("aria-disabled") or "") == "true":
                time.sleep(8)           # пока Студия грузится, кнопка серая
                continue
            btn.click(timeout=15000)
            time.sleep(1.5)
            item = page.get_by_role("menuitem", name=upload_re)
            if not item.count():
                item = page.get_by_text(upload_re)
            item.first.click(timeout=15000)
            inp.wait_for(state="attached", timeout=30000)
            return
        except Exception:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            time.sleep(4)
            if attempt == 1:      # ещё раз через страницу «Контент»
                try:
                    page.goto(page.url.split("?")[0].split("/videos")[0] + "/videos/upload?d=ud",
                              wait_until="domcontentloaded", timeout=60000)
                    inp.wait_for(state="attached", timeout=20000)
                    return
                except Exception:
                    pass
    _snap(page, ch, "0_no_upload_dialog")
    raise RuntimeError("Студия не открыла окно загрузки (не нашёл «Создать» → «Загрузить видео»)")


def _set_tags(page, tags: list) -> bool:
    """Теги (под «Показать дополнительные настройки»): через запятую, до 500 символов."""
    tags = [t.strip().lstrip("#") for t in tags if t and t.strip().lstrip("#")]
    if not tags:
        return False
    try:
        inp = page.locator("#tags-container input#text-input").first
        if not inp.is_visible():
            page.locator("ytcp-button#toggle-button").first.click(timeout=10000)
            inp.wait_for(state="visible", timeout=15000)
        text, out_ = "", []
        for t in dict.fromkeys(tags):
            if len(text) + len(t) + 2 > 480:
                break
            out_.append(t)
            text = ", ".join(out_)
        inp.scroll_into_view_if_needed()
        inp.click(timeout=10000)
        page.keyboard.type(text + ",", delay=15)
        time.sleep(1)
        page.keyboard.press("Tab")
        return True
    except Exception as e:
        print("теги не добавились:", str(e)[:150], flush=True)
        return False


def _set_related(page, title: str) -> bool:
    """«Видео по теме» у Shorts → наш последний длинный ролик (поле #linked-video-editor-link, окно выбора видео)."""
    if not title:
        return False
    try:
        trig = page.locator("#linked-video-editor-link").first
        trig.wait_for(state="attached", timeout=8000)
        if title[:30] in (trig.inner_text(timeout=3000) or ""):
            return True                               # уже стоит
        trig.scroll_into_view_if_needed()
        trig.click(timeout=10000)
        dlg = page.locator("ytcp-video-pick-dialog").first
        dlg.locator("ytcp-entity-card").first.wait_for(state="visible", timeout=20000)
        card = dlg.locator("ytcp-entity-card").filter(has_text=title[:40]).first
        card.click(timeout=10000)
        time.sleep(2)
        try:
            if dlg.locator("ytcp-entity-card").first.is_visible():     # окно не закрылось само — кнопка подтверждения
                dlg.get_by_role("button", name=re.compile(r"Выбрать|Готово|Сохранить|Select|Done|Save", re.I)).last.click(timeout=5000)
        except Exception:
            pass
        time.sleep(1)
        return title[:30] in (trig.inner_text(timeout=3000) or "")
    except Exception as e:
        print("видео по теме не выбралось:", str(e)[:150], flush=True)
        return False


def _related_after(page, ch: str, vid: str, title: str) -> bool:
    """Если в окне загрузки поля не было — ставим «Видео по теме» на странице «Сведения» и сохраняем."""
    try:
        page.goto(f"https://studio.youtube.com/video/{vid}/edit", wait_until="domcontentloaded", timeout=90000)
        page.locator("#linked-video-editor-link").first.wait_for(state="attached", timeout=40000)
        if not _set_related(page, title):
            return False
        save = page.locator("ytcp-button#save, #save").first
        save.click(timeout=15000)
        for _ in range(20):
            time.sleep(1)
            if (save.get_attribute("aria-disabled") or "") == "true" or save.is_disabled():
                break
        _snap(page, ch, "5_related_saved")
        return True
    except Exception as e:
        print("видео по теме (после загрузки):", str(e)[:150], flush=True)
        return False


TOP = """() => { const at = (x, y) => { let r = document, t = null; for (;;) { const n = r.elementFromPoint(x, y); if (!n || n === t) return t; t = n; if (!n.shadowRoot) return t; r = n.shadowRoot; } };
    const has = (e, t) => { for (let n = t; n; n = n.parentNode || n.host) if (n === e) return true; return false; };
    const text = [], links = [], roots = [document];
    while (roots.length) for (const e of roots.pop().querySelectorAll('*')) {
        if (e.shadowRoot) roots.push(e.shadowRoot);
        if (['STYLE', 'SCRIPT', 'TEMPLATE'].includes(e.tagName) || e.isContentEditable) continue;
        const own = [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()), a = e.tagName === 'A' ? e.href : '';
        if (!own && !a) continue;
        const r = e.getClientRects()[0]; if (!r || !r.width || !r.height || e.checkVisibility && !e.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
        const t = at(r.x + r.width / 2, r.y + r.height / 2); if (!t || !has(e, t) && !has(t, e)) continue;
        if (own) text.push((e.textContent || '').slice(0, 400)); if (a) links.push(a); }
    return [text.join('\\n'), links]; }"""
DONE_RE = re.compile(r"Публикация видео запланирована|Видео опубликовано|Video scheduled|Video published|"
                     r"Публікацію відео заплановано|Відео (опубліковано|заплановано)|Video (geplant|veröffentlicht)", re.I)
WORK_RE = re.compile(r"Обработка видео|мы установим для|Обробка відео|Video processing|we.ll set|Video wird verarbeitet", re.I)
VID_RE = re.compile(r"(?:youtube\.com/shorts/|youtu\.be/|youtube\.com/watch\?v=)([\w-]{11})")


def _top(page) -> tuple[str, str]:
    """Что на самом деле видно поверх остального: (текст, id ролика из ссылки). Поиск Playwright по словам здесь не годится: Студия ставит
    неразрывные пробелы, и «Публикация видео запланирована» не находилась, хотя окно было на экране."""
    text, links = page.evaluate(TOP)
    text = re.sub(r"[\s\u00a0\u200b]+", " ", text)
    m = VID_RE.search(" ".join(links)) or VID_RE.search(text)
    return text, m.group(1) if m else ""


def _finish(page, done, what: str, limit: int = 150) -> tuple[bool, str]:
    """Последняя кнопка загрузки и подтверждение Студии: (вышло ли, ссылка). Пока кнопка на экране, ролик остаётся черновиком, что бы ни было
    написано рядом: «Обработка видео…» висит на обложке в самом окне загрузки, и раньше офис принимал её за подтверждение."""
    _press(page, done, what)
    t0, gone = time.time(), 0.0
    again = t0
    while time.time() - t0 < limit:
        # бывает окно-предупреждение («опубликовать всё равно?») — подтверждаем
        for sel in ("ytcp-prechecks-warning-dialog #primary-action-button",
                    "ytcp-dialog[opened] #primary-action-button"):
            try:
                b = page.locator(sel).first
                if b.is_visible():
                    b.click(timeout=5000)
                    again = time.time()
            except Exception:
                pass
        try:
            text, vid = _top(page)
            here = done.is_visible()
            if DONE_RE.search(text) or not here and WORK_RE.search(text):      # окно «Публикация видео запланирована» / «Видео опубликовано»
                return True, "https://youtu.be/" + vid if vid else ""
            if here:
                if time.time() - again > 40 and done.get_attribute("aria-disabled") != "true":      # нажатие не дошло: это тот же ролик, второго не будет
                    _press(page, done, what)
                    again = time.time()
                gone = 0.0
                time.sleep(1)
                continue
        except Exception as e:
            print("подтверждение:", str(e)[:200], flush=True)
        gone = gone or time.time()
        if time.time() - gone > 20:                      # окно загрузки закрылось, а знакомых слов нет — проверит _is_out
            break
        time.sleep(1)
    return False, ""


def _is_out(page, cid: str, vid: str, title: str, since: float, sched) -> tuple[bool, str]:
    """Вышел ли ролик (или встал в расписание) по данным самой Студии: (да, id). Черновик в списке закрытый и без времени выхода.
    Id неизвестен — берём ролик с этим названием, загруженный только что; если таких несколько, ничего не утверждаем."""
    key = lambda s: re.sub(r"\W+", "", str(s or "")).lower()      # noqa: E731
    try:
        vs = _content(page, cid)
        mine = [v for v in vs if v["videoId"] == vid] if vid else [
            v for v in vs if key(v.get("title")) == key(title) and float(v.get("timeCreatedSeconds") or 0) >= since - 120]
        if len(mine) != 1:
            return False, vid
        v, at = mine[0], _when(mine[0])
        if sched:
            return any(abs(x - sched.timestamp()) < 120 for x in at), v["videoId"]
        return bool(at) and str(v.get("privacy") or "").upper().endswith("PUBLIC"), v["videoId"]
    except Exception as e:
        print("проверка по списку роликов:", str(e)[:200], flush=True)
        return False, vid


def _already(page, cid: str, title: str, sched) -> str:
    """Id ролика, который уже стоит в расписании с тем же названием и на то же время: прошлая загрузка удалась, а офис этого не увидел."""
    key = lambda s: re.sub(r"\W+", "", str(s or "")).lower()      # noqa: E731
    try:
        return next((v["videoId"] for v in _content(page, cid) if key(title) and key(v.get("title")) == key(title)
                     and any(abs(x - sched.timestamp()) < 120 for x in _when(v))), "")
    except Exception as e:
        print("проверка, не загружен ли уже:", str(e)[:200], flush=True)
        return ""


def cmd_upload(ch: str, video: str, meta_file: str, when: str):
    meta = json.loads(Path(meta_file).read_text(encoding="utf-8"))
    sched = None
    of = Path(video).parent / "meta_override.json"   # доработанные описание/теги для этого ролика
    if of.exists():
        try:
            ov = json.loads(of.read_text(encoding="utf-8"))
            if ov.get("description_prefix"):
                meta["description"] = (ov["description_prefix"].strip() + "\n\n" + meta.get("description", ""))[:4900]
            for k in ("title", "tags"):
                if ov.get(k):
                    meta[k] = ov[k]
        except Exception as e:
            print("meta_override:", e, flush=True)
    sf = Path(video).parent / "schedule_at.txt"       # владелец задал время публикации для этого ролика
    if sf.exists() and sf.read_text(encoding="utf-8").strip():
        when = sf.read_text(encoding="utf-8").strip()
    if when and when != "now":
        sched = dt.datetime.fromisoformat(when)
        if sched < dt.datetime.now() + dt.timedelta(minutes=20):
            sched = None
    pw, ctx, page = open_ctx(ch)
    shot = chan_dir(ch) / "last_error.png"
    try:
        cid = studio_channel(page)
        if not cid:
            out(False, "вход в YouTube устарел — нужно «Войти в YouTube» заново")
        was = _already(page, cid, meta.get("title", "")[:100], sched) if sched else ""
        if was:
            out(True, "запланирован", scheduled=True, video_id=was)
        page.goto(f"https://studio.youtube.com/channel/{cid}/videos/upload?d=ud", wait_until="domcontentloaded",
                  timeout=120000)
        for old in (chan_dir(ch) / "steps").glob("*.png") if (chan_dir(ch) / "steps").exists() else []:
            old.unlink(missing_ok=True)
        _open_upload(page, ch)
        t_up = time.time()
        page.locator("input[type=file]").first.set_input_files(video)
        time.sleep(4)
        try:      # суточный лимит загрузок канала: «Загрузка недоступна. Загрузить это видео можно будет через 24 часа»
            lim = page.get_by_text(re.compile(r"Загрузка недоступна|можно будет через 24|daily upload limit|Завантаження недоступне|"
                                              r"Upload unavailable|upload more videos in 24", re.I))
            if lim.count() and any(x.is_visible() for x in lim.all()[:3]):
                _snap(page, ch, "0_daily_limit")
                try:
                    page.locator("ytcp-uploads-dialog #close-button, #close-button").first.click(timeout=5000)
                except Exception:
                    pass
                out(False, "YouTube: дневной лимит загрузок канала — следующие загрузки через 24 часа "
                           "(лимит больше после подтверждения канала по телефону)", limit=True)
        except SystemExit:
            raise
        except Exception:
            pass
        title = meta.get("title", "")[:100]
        _type_box(page, "#title-textarea #textbox", title)
        _type_box(page, "#description-textarea #textbox", meta.get("description", "")[:4900])
        t_now = re.sub(r"\s+", " ", page.locator("#title-textarea #textbox").first.inner_text() or "").strip()
        if t_now != re.sub(r"\s+", " ", title).strip():      # описание всё-таки попало в название — исправляем
            _type_box(page, "#title-textarea #textbox", title)
        thumb_ok = None
        if meta.get("thumb") and Path(meta["thumb"]).exists():      # своя обложка (только для обычных видео)
            try:
                ti = page.locator("ytcp-thumbnails-compact-editor-uploader input[type=file], input#file-loader").first
                ti.wait_for(state="attached", timeout=30000)
                ti.set_input_files(meta["thumb"])
                time.sleep(5)
                thumb_ok = True
                _snap(page, ch, "1b_thumb")
            except Exception as e:
                thumb_ok = False
                print("обложка не встала:", str(e)[:150], flush=True)
        _calm(page)                                     # подсказки хэштегов под описанием закрывают переключатель ниже
        _press(page, page.locator("tp-yt-paper-radio-button[name='VIDEO_MADE_FOR_KIDS_NOT_MFK']").first, "Видео не для детей", radio=True)
        related_ok = _set_related(page, meta.get("related", "")) if meta.get("related") else None
        if meta.get("tags"):
            _set_tags(page, meta["tags"])
        _keep_upload(page)
        _snap(page, ch, "1_details")
        link = ""
        vis = page.locator("#second-container-expand-button, tp-yt-paper-radio-button[name='PUBLIC']").first
        for _ in range(5):         # Детали → Элементы → Проверки → Доступ (шагов может быть меньше)
            if vis.is_visible():
                break
            nb = page.locator("#next-button").first
            for _w in range(60):
                if nb.get_attribute("aria-disabled") != "true":
                    break
                time.sleep(1)
            _press(page, nb, "Далее")
            time.sleep(2)
        if not vis.is_visible():
            _snap(page, ch, "2_no_visibility")
            raise RuntimeError("не дошёл до шага «Доступ»")
        _snap(page, ch, "2_visibility")
        try:
            link = page.locator("span.video-url-fadeable a, a.ytcp-video-info").first.get_attribute("href", timeout=5000) or ""
        except Exception:
            pass
        if sched:
            _press(page, page.locator("#second-container-expand-button").first, "Запланировать")
            time.sleep(1)
            _press(page, page.locator("#datepicker-trigger").first, "Дата")
            din = page.locator("ytcp-date-picker tp-yt-paper-input input, ytcp-date-picker input").first
            din.wait_for(state="visible", timeout=20000)
            din.fill(_fmt_date(sched.date(), din.input_value()))
            din.press("Enter")
            time.sleep(1)
            tin = page.locator("#time-of-day-container tp-yt-paper-input input, #time-of-day-container input").first
            tin.wait_for(state="visible", timeout=20000)
            tin.fill(_fmt_time(sched, tin.input_value()))
            tin.press("Enter")
            time.sleep(1)
            got = page.locator("#datepicker-trigger").first.inner_text(timeout=5000)
            if _wrong_date(got, sched.date()):
                raise RuntimeError(f"дата не выставилась: «{' '.join(got.split())[:40]}» вместо {sched:%d.%m.%Y}")
            _snap(page, ch, "2b_schedule_set")
        else:
            _press(page, page.locator("tp-yt-paper-radio-button[name='PUBLIC']").first, "Открытый доступ", radio=True)
        _keep_upload(page)
        _snap(page, ch, "3_before_done")
        _wait_upload(page, int(meta.get("wait", 1500)))
        done = page.locator("ytcp-uploads-dialog #done-button, #done-button").first
        for _w in range(60):
            if done.get_attribute("aria-disabled") != "true":
                break
            time.sleep(1)
        ok, got = _finish(page, done, "Запланировать" if sched else "Опубликовать")
        link = got or link
        _snap(page, ch, "4_after_done")
        m = VID_RE.search(link or "")
        if not ok or not m:          # подтверждения или ссылки не видно — спрашиваем список роликов Студии
            out_, vid = _is_out(page, cid, m.group(1) if m else "", title, t_up, sched)
            ok, link = ok or out_, f"https://youtu.be/{vid}" if vid else link
        if not ok:          # повтор загрузил бы ролик второй раз — решает владелец
            out(False, "после «Запланировать» YouTube не показал подтверждение — проверь в YouTube Studio, не остался ли ролик черновиком", maybe_posted=True,
                video_id=(VID_RE.search(link or "") or ["", ""])[1])
        time.sleep(3)          # даём Студии сохранить, прежде чем закрыть браузер
        m = VID_RE.search(link or "")
        if meta.get("related") and not related_ok and m:
            related_ok = _related_after(page, ch, m.group(1), meta["related"])
        out(True, ("запланирован" if sched else "опубликован"), scheduled=bool(sched), video_id=m.group(1) if m else "",
            thumb=thumb_ok, related=related_ok)
    except SystemExit:
        raise
    except Exception as e:
        try:
            page.screenshot(path=str(shot), full_page=True)
            (chan_dir(ch) / "last_error.txt").write_text(f"{page.url}\n\n{type(e).__name__}: {str(e)[:3000]}\n\n" + page.inner_text("body")[:5000],
                                                       encoding="utf-8")
        except Exception:
            pass
        if isinstance(e, RuntimeError):
            out(False, f"YouTube: {str(e)[:250]}")
        if re.search(r"net::|has been closed", str(e)):
            out(False, "YouTube Studio не открылась — проверь интернет, повторю сам")
        if type(e).__name__ == "TimeoutError":          # текст браузера владельцу ни о чём не говорит — он остаётся в last_error.txt
            out(False, "YouTube Studio не ответила вовремя — повторю сам")
        out(False, f"YouTube не принял ролик: {type(e).__name__}: {str(e).split('Call log')[0].strip()[:220]}")
    finally:
        close_ctx(pw, ctx)


DEL_RE = re.compile(r"^\s*(Удалить навсегда|Удалить( видео)?|Delete forever|Delete( video)?|Видалити назавжди|Видалити( відео)?|Endgültig löschen|(Video )?löschen)\s*$", re.I)
MENU_RE = re.compile(r"^\s*(Параметры|Ещё|Еще|Другие действия|Действия|Меню|Options|More( actions| options)?|Параметри|Інші дії|Більше|Optionen|Weitere (Aktionen|Optionen)|Mehr)\s*$", re.I)


def _when(v: dict) -> list[float]:
    """Время выхода ролика из списка «Контент»: настоящее или назначенное."""
    out_ = []

    def walk(x):
        for y in x.values() if isinstance(x, dict) else x if isinstance(x, list) else []:
            if isinstance(y, (dict, list)):
                walk(y)
            elif str(y).isdigit() and 1e9 < int(y) < 1e10:
                out_.append(float(y))
    walk(v.get("scheduledPublishingDetails") or {})
    t = str(v.get("timePublishedSeconds") or "")
    return out_ or ([float(t)] if t.isdigit() and int(t) > 0 else [])


def _pick(vids: list[dict], titles: list[str], at: str) -> tuple[str, str]:
    """Какой ролик канала — тот самый: (id, что помешало). Удаление не вернуть, поэтому при любом сомнении не выбираем ничего."""
    key = lambda s: re.sub(r"\W+", "", str(s or "")).lower()      # noqa: E731
    want = {key(t) for t in titles if key(t)}
    same = [v for v in vids if key(v.get("title")) in want]
    near = []
    if at:
        t0 = dt.datetime.fromisoformat(at).timestamp()
        near = [v for v in vids if any(abs(x - t0) <= 20 * 60 for x in _when(v))]
    both = [v for v in same if v in near]
    for g in (both, same, near):
        if len(g) == 1:
            return g[0]["videoId"], ""
        if g:
            return "", "на канале несколько похожих роликов, не понял, какой удалять"
    return "", "не нашёл этот ролик на канале"


def _content(page, cid: str) -> list[dict]:
    """Все ролики списка «Контент» (видео и Shorts) — теми данными, которыми Студия рисует страницу."""
    got, n = {}, [0]

    def on_resp(r):
        if "/youtubei/" not in r.url or "video" not in r.url:
            return
        try:
            d = r.json()
        except Exception:
            return
        if isinstance(d, dict) and isinstance(d.get("videos"), list):
            got.update({v["videoId"]: v for v in d["videos"] if isinstance(v, dict) and v.get("videoId")})
            n[0] += 1
    page.on("response", on_resp)
    try:
        for tab in ("/videos/upload", "/videos/short"):
            seen = n[0]
            page.goto(f"https://studio.youtube.com/channel/{cid}{tab}", wait_until="domcontentloaded", timeout=90000)
            for _ in range(25):
                page.wait_for_timeout(1000)
                if n[0] > seen:
                    break
            for _ in range(8 if n[0] > seen else 0):
                seen, nxt = n[0], page.locator("#navigate-after").first
                try:
                    if not nxt.is_visible() or not nxt.is_enabled() or nxt.get_attribute("aria-disabled") == "true":
                        break
                    nxt.click(timeout=5000)
                except Exception:
                    break
                for _ in range(15):
                    page.wait_for_timeout(700)
                    if n[0] > seen:
                        break
                else:
                    break
    finally:
        page.remove_listener("response", on_resp)
    if not n[0]:
        raise RuntimeError("YouTube Studio не показала список роликов")
    return list(got.values())


def _open_video(page, vid: str) -> bool:
    """Страница «Сведения» ролика открылась — ролик на канале есть."""
    page.goto(f"https://studio.youtube.com/video/{vid}/edit", wait_until="domcontentloaded", timeout=90000)
    try:
        page.locator("#title-textarea #textbox").first.wait_for(state="visible", timeout=40000)
        return True
    except Exception:
        return False


def _delete_dialog(page, cid: str, vid: str):
    """Открывает окно «Удалить навсегда?»: меню «⋮» на странице ролика, а не нашлось — меню в строке списка «Контент»."""
    dlg = page.locator("ytcp-dialog, tp-yt-paper-dialog, ytcp-confirmation-dialog, [role=dialog], [role=alertdialog]")

    def shown():
        for d in dlg.all():
            try:
                if d.is_visible() and d.get_by_role("button", name=DEL_RE).count():
                    return d
            except Exception:
                pass
        return None

    def item() -> bool:
        for loc in (page.get_by_role("menuitem", name=DEL_RE), page.get_by_role("option", name=DEL_RE), page.locator("tp-yt-paper-item, ytcp-text-menu a").filter(has_text=DEL_RE)):
            for x in loc.all():
                if x.is_visible():
                    _press(page, x, "Удалить навсегда")
                    return True
        return False

    def menus(box) -> list:
        return [x for loc in (box.locator("#overflow-menu-button, .open-menu-button"), box.get_by_role("button", name=MENU_RE)) for x in loc.all() if x.is_visible()]

    def walk(box):
        for b in menus(box)[:6]:
            try:
                b.click(timeout=8000)
                time.sleep(1.2)
                if item():
                    for _ in range(15):
                        if d := shown():
                            return d
                        time.sleep(1)
                page.keyboard.press("Escape")
                time.sleep(.5)
            except Exception as e:
                print("меню ролика:", str(e)[:200], flush=True)
        return None
    time.sleep(2)
    _calm(page)
    if d := walk(page):
        return d
    for tab in ("/videos/upload", "/videos/short"):
        page.goto(f"https://studio.youtube.com/channel/{cid}{tab}", wait_until="domcontentloaded", timeout=90000)
        row = page.locator("ytcp-video-row").filter(has=page.locator(f"a[href*='/video/{vid}/']")).first
        try:
            row.wait_for(state="visible", timeout=25000)
            row.hover(timeout=8000)
        except Exception:
            continue
        if d := walk(row):
            return d
    raise RuntimeError("не нашёл в YouTube Studio кнопку «Удалить навсегда»")


def cmd_delete(ch: str, job_file: str, dry: bool = False):
    """Удалить ролик с канала навсегда. job: {"vid": "" | id, "titles": [...], "at": местное время выхода | ""}.
    maybe — кнопку нажали, а удалился ли ролик, не видно. dry — дойти до окна подтверждения и закрыть его, ничего не удаляя."""
    job = json.loads(Path(job_file).read_text(encoding="utf-8"))
    vid, hit = str(job.get("vid") or ""), False
    pw, ctx, page = open_ctx(ch)
    try:
        cid = studio_channel(page)
        if not cid:
            out(False, "вход в YouTube устарел — нужно «Войти в YouTube» заново")
        if not vid or not _open_video(page, vid):
            vids = _content(page, cid)
            if vid and any(v["videoId"] == vid for v in vids):
                raise RuntimeError("страница ролика в YouTube Studio не открылась")
            if vid:                                      # удалили руками: в списке канала его уже нет
                out(True, "этого ролика на канале уже нет", video_id=vid, gone=True)
            vid, why = _pick(vids, job.get("titles") or [], str(job.get("at") or ""))
            if not vid:
                raise RuntimeError(why)
            if not _open_video(page, vid):
                raise RuntimeError("страница ролика в YouTube Studio не открылась")
        d = _delete_dialog(page, cid, vid)
        _snap(page, ch, "d1_dialog")
        box = d.get_by_role("checkbox").first
        try:
            box.wait_for(state="visible", timeout=5000)
        except Exception:
            box = None                                   # галочки «понимаю, что навсегда» может и не быть
        if box and box.get_attribute("aria-checked") != "true":
            _press(page, box, "Понимаю, что ролик удалится навсегда", radio=True)
        btn = d.get_by_role("button", name=DEL_RE).last
        for _ in range(20):
            if btn.get_attribute("aria-disabled") != "true" and btn.is_enabled():
                break
            time.sleep(.5)
        else:
            raise RuntimeError("кнопка «Удалить навсегда» не включилась")
        if dry:
            _snap(page, ch, "d1_ready")
            page.keyboard.press("Escape")
            out(True, "окно удаления готово, ничего не удалил", video_id=vid, dry=True, checkbox=bool(box), button=btn.inner_text())
        hit = True                                       # с этого места «не удалил» сказать уже нельзя
        btn.click(timeout=12000)
        for _ in range(60):
            time.sleep(1)
            try:
                if not btn.is_visible():
                    break
            except Exception:
                break
        time.sleep(4)
        _snap(page, ch, "d2_after")
        for _ in range(3):                               # проверяем по самому каналу, а не по закрывшемуся окну
            if all(v["videoId"] != vid for v in _content(page, cid)) and not _open_video(page, vid):
                out(True, "удалён", video_id=vid)
            time.sleep(8)
        out(False, "YouTube не подтвердил, что ролик удалён", video_id=vid, maybe=True)
    except SystemExit:
        raise
    except Exception as e:
        try:
            _snap(page, ch, "d_err")
            (chan_dir(ch) / "last_error.txt").write_text(f"{page.url}\n\n{type(e).__name__}: {str(e)[:3000]}\n\n" + page.evaluate(DEEP_TEXT)[:5000], encoding="utf-8")
        except Exception:
            pass
        msg = str(e)[:250] if isinstance(e, RuntimeError) else "YouTube Studio не ответила вовремя" if type(e).__name__ == "TimeoutError" else \
            "YouTube Studio не открылась — проверь интернет" if re.search(r"net::|has been closed", str(e)) else f"{type(e).__name__}: {str(e).split('Call log')[0].strip()[:200]}"
        out(False, msg, maybe=hit, video_id=vid)
    finally:
        close_ctx(pw, ctx)


def cmd_edit(ch: str, jobs_file: str):
    """Переписать название/описание (+ «Видео по теме») у уже загруженных видео. jobs: [{"vid","title","description","related"}]."""
    jobs = json.loads(Path(jobs_file).read_text(encoding="utf-8"))
    pw, ctx, page = open_ctx(ch)
    res = []
    try:
        if not studio_channel(page):
            out(False, "вход в YouTube устарел — нужно «Войти в YouTube» заново")
        for j in jobs:
            vid = j["vid"]
            try:
                page.goto(f"https://studio.youtube.com/video/{vid}/edit", wait_until="domcontentloaded", timeout=90000)
                page.locator("#title-textarea #textbox").first.wait_for(state="visible", timeout=60000)
                time.sleep(2)
                _type_box(page, "#title-textarea #textbox", j["title"][:100])
                _type_box(page, "#description-textarea #textbox", j["description"][:4900])
                t_now = re.sub(r"\s+", " ", page.locator("#title-textarea #textbox").first.inner_text() or "").strip()
                if t_now != re.sub(r"\s+", " ", j["title"][:100]).strip():
                    _type_box(page, "#title-textarea #textbox", j["title"][:100])
                rel = _set_related(page, j.get("related", "")) if j.get("related") else None
                if j.get("tags"):
                    _set_tags(page, j["tags"])
                if j.get("thumb") and Path(j["thumb"]).exists():
                    try:
                        ti = page.locator("ytcp-thumbnails-compact-editor-uploader input[type=file], input#file-loader").first
                        ti.wait_for(state="attached", timeout=20000)
                        ti.set_input_files(j["thumb"])
                        time.sleep(5)
                    except Exception as e:
                        print("значок не встал:", str(e)[:120], flush=True)
                save = page.locator("ytcp-button#save, #save").first
                save.click(timeout=15000)
                saved = False
                for _ in range(25):
                    time.sleep(1)
                    if (save.get_attribute("aria-disabled") or "") == "true" or save.is_disabled():
                        saved = True
                        break
                _snap(page, ch, f"edit_{vid}")
                res.append({"vid": vid, "ok": saved, "related": rel})
            except Exception as e:
                _snap(page, ch, f"edit_{vid}_err")
                res.append({"vid": vid, "ok": False, "err": str(e)[:150]})
        out(True, "готово", results=res)
    finally:
        try:
            ctx.close()
            pw.stop()
        except Exception:
            pass


if __name__ == "__main__":
    if len(sys.argv) < 3:
        out(False, "нужно: login|check|upload <канал> ...")
    c, ch = sys.argv[1], sys.argv[2]
    try:
        if c == "login":
            cmd_login(ch, sys.argv[3] if len(sys.argv) > 3 else "")
        elif c == "check":
            cmd_check(ch)
        elif c == "stats":
            cmd_stats(ch)
        elif c == "cookies" and len(sys.argv) >= 4:
            cmd_cookies(ch, sys.argv[3])
        elif c == "edit" and len(sys.argv) >= 4:
            cmd_edit(ch, sys.argv[3])
        elif c == "delete" and len(sys.argv) >= 4:
            cmd_delete(ch, sys.argv[3], "dry" in sys.argv[4:])
        elif c == "upload" and len(sys.argv) >= 6:
            cmd_upload(ch, sys.argv[3], sys.argv[4], sys.argv[5])
        else:
            out(False, "неизвестная команда")
    except SystemExit:
        raise
    except Exception as e:
        if re.search(r"existing browser|launch_persistent_context|has been closed", str(e)):       # профиль держит открытое окно
            out(False, "браузер канала занят — закрой окно YouTube Studio этого цеха, повторю сам")
        out(False, f"ошибка: {str(e)[:300]}")
