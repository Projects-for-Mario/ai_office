"""
TikTok для ИИ-офиса: вход (ты сам вводишь логин/пароль в окне браузера) и загрузка роликов в TikTok Studio,
в том числе с отложенной публикацией. Работает в своём окружении F:\\ai_office\\tiktok\\venv (ставит офис).

    python tiktok_worker.py login  <канал>
    python tiktok_worker.py upload <канал> <видео.mp4> <подпись.txt> <когда: ISO-время UTC или now>
    python tiktok_worker.py check  <канал>

Последняя строка вывода — JSON {"ok": true/false, "msg": "..."}.
Загрузку делает библиотека tiktok-uploader (Playwright, открытый код, обновляется под изменения TikTok).
Браузер — установленный Chrome или Edge (отдельный Chromium не скачиваем).
Логин и пароль нигде не сохраняются — только cookies сессии в tiktok\\<канал>\\cookies.txt, как сессия Instagram.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

BORN = time.time()                                # офис обрывает чтение просмотров через 400 секунд

ROOT = Path(__file__).resolve().parent / "tiktok"


def out(ok: bool, msg: str, **kw):
    print(json.dumps({"ok": ok, "msg": msg, **kw}, ensure_ascii=False), flush=True)
    sys.exit(0 if ok else 1)


def chan_dir(ch: str) -> Path:
    d = ROOT / ch
    d.mkdir(parents=True, exist_ok=True)
    return d


def browser_name() -> str:
    """Chrome, если установлен, иначе Edge (он есть в любой Windows)."""
    forced = os.environ.get("TIKTOK_BROWSER", "").lower()
    if forced in ("chrome", "edge"):
        return forced
    if shutil.which("chrome") or any(Path(p).exists() for p in (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"))):
        return "chrome"
    return "edge"


def _browser_windows() -> dict:
    """Видимые окна Chrome/Edge: {окно: id процесса} (только Windows)."""
    if os.name != "nt":
        return {}
    import ctypes
    from ctypes import wintypes
    u, res = ctypes.windll.user32, {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, name, 64)
        if name.value.startswith("Chrome_WidgetWin") and u.IsWindowVisible(h) and u.GetWindowTextLengthW(h):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            res[int(h)] = pid.value
        return True
    u.EnumWindows(each, 0)
    return res


def raise_new_window(before: dict, secs: int = 25):
    """Окно входа — поверх развёрнутого окна офиса: иначе Windows открывает его сзади, и кажется, что ничего не произошло."""
    if os.name != "nt":
        return

    def go():
        import ctypes
        from ctypes import wintypes
        u, t0, done = ctypes.windll.user32, time.time(), set()
        u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
        while time.time() - t0 < secs:
            for h in _browser_windows():
                if h in before or h in done:
                    continue
                done.add(h)
                u.ShowWindow(h, 5)
                for top in (-1, -2):              # поверх всех и сразу обратно — окно остаётся впереди, но не «прилипает»
                    u.SetWindowPos(h, wintypes.HWND(top), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                u.SetForegroundWindow(h)
            time.sleep(0.5)
    import threading
    threading.Thread(target=go, daemon=True).start()


def open_login_browser(ch: str):
    """Обычное окно Chrome/Edge со своим профилем для канала — в нём владелец сам входит в TikTok."""
    from playwright.sync_api import sync_playwright
    stage = chan_dir(ch) / "stage.txt"
    stage.unlink(missing_ok=True)
    raise_new_window(_browser_windows())
    pw = sync_playwright().start()
    kw = dict(channel="chrome" if browser_name() == "chrome" else "msedge", headless=False,
              args=[], locale="ru-RU", no_viewport=True, timeout=60000)
    try:
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), chromium_sandbox=True,
                                                    ignore_default_args=["--enable-automation", "--no-sandbox"], **kw)
    except Exception:
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), **kw)
    stage.write_text("open", encoding="utf-8")           # окно на экране — офис пишет это в карточке
    return pw, ctx


def open_page(page, url: str):
    """Страница входа. Долго грузится — окно не закрываем: владелец увидит её сам или обновит (F5)."""
    for _ in range(2):
        try:
            page.goto(url, wait_until="commit", timeout=60000)
            return
        except Exception as e:
            if "has been closed" in str(e):
                return
            print("страница входа:", str(e)[:150], flush=True)


def save_netscape(cookies: list[dict], path: Path):
    lines = ["# Netscape HTTP Cookie File"]
    far = int(time.time()) + 180 * 86400
    for c in cookies:
        dom = c.get("domain", ".tiktok.com")
        lines.append("\t".join([dom, "TRUE" if dom.startswith(".") else "FALSE", c.get("path", "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(int(c.get("expiry") or far)),
                                c["name"], c["value"]]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def cmd_login(ch: str):
    """Открывает окно TikTok. Ты сам входишь (логин/пароль/код). Как только вход состоялся — сохраняем сессию."""
    pw, ctx = open_login_browser(ch)
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        open_page(page, "https://www.tiktok.com/login")
        t0 = time.time()
        while time.time() - t0 < 900:          # 15 минут на вход
            try:
                cookies = ctx.cookies("https://www.tiktok.com")
            except Exception:
                out(False, "окно входа закрыли до входа")
            if any(c["name"] == "sessionid" and c.get("value") for c in cookies):
                time.sleep(4)                  # даём TikTok дописать остальные cookies
                cookies = [{**c, "expiry": c.get("expires")} for c in ctx.cookies("https://www.tiktok.com")
                           if (c.get("expires") or 0) > 0]
                save_netscape(cookies, chan_dir(ch) / "cookies.txt")
                (chan_dir(ch) / "login.json").write_text(json.dumps(
                    {"at": dt.datetime.now().isoformat(timespec="minutes")}), encoding="utf-8")
                out(True, "вход выполнен, сессия сохранена")
            time.sleep(2)
        out(False, "за 15 минут вход не выполнен")
    finally:
        for x in (ctx.close, pw.stop):
            try:
                x()
            except Exception:
                pass


def cmd_check(ch: str):
    f = chan_dir(ch) / "cookies.txt"
    if not f.exists() or "sessionid" not in f.read_text(encoding="utf-8"):
        out(False, "не выполнен вход")
    out(True, "сессия есть")


STATE = {"clicked": False, "sched_fail": False, "dom": None, "why": "", "login": False}


def _dismiss(page):
    """Всплывающие окна TikTok Studio, которые перекрывают кнопки. Настройки аккаунта не меняем — только «Отмена»/«Понятно»."""
    for name in ("Got it", "Понятно", "Зрозуміло", "Not now", "Не сейчас", "Не зараз"):
        try:
            b = page.get_by_role("button", name=name, exact=True)
            if b.count() and b.first.is_visible():
                b.first.click(timeout=2000)
        except Exception:
            pass
    try:
        m = page.get_by_text("Turn on automatic content checks?")
        if m.count() and m.first.is_visible():
            _no_checks(page)
    except Exception:
        pass


def _no_checks(page):
    """«Cancel» именно в окне про проверки: такие же кнопки есть на странице (отменяет загрузку) и в окне обложки."""
    d = page.locator("[role=dialog], [class*=odal]").filter(has_text="Turn on automatic content checks?").get_by_role("button", name="Cancel", exact=True)
    (d.last if d.count() else page.get_by_role("button", name="Cancel", exact=True).first).click(timeout=3000)


def _install_handlers(page):
    """Playwright сам закроет эти окна, если они всплывут посреди любого действия."""
    if STATE.get("handlers") is page:
        return
    STATE["handlers"] = page

    def h_checks(_=None):
        _no_checks(page)
    def h_gotit(_=None):
        page.get_by_role("button", name="Got it", exact=True).first.click(timeout=3000)
    def h_allow(_=None):
        btns = [x for x in page.get_by_role("button", name="Allow", exact=True).all() if x.is_visible()]
        if btns:
            btns[-1].click(timeout=3000)
    hs = [(page.get_by_text("Turn on automatic content checks?"), h_checks),
          (page.get_by_role("button", name="Got it", exact=True), h_gotit)]
    if os.environ.get("TIKTOK_ALLOW_SCHEDULE", "0") == "1":   # владелец разрешил — жмём «Allow», когда бы оно ни всплыло
        hs.append((page.get_by_text("Allow your video to be saved for scheduled posting?"), h_allow))
    for loc, fn in hs:
        try:
            page.add_locator_handler(loc, fn, no_wait_after=True)
        except Exception:
            pass


def _visible_inputs(page):
    out_ = []
    for el in page.locator("input").all():
        try:
            if el.is_visible():
                out_.append((el, el.input_value()))
        except Exception:
            pass
    return out_


def _pick_option(page, text: str, nth: int = 0):
    """Кликает видимый пункт выпадающего списка с точным текстом (nth — какой по счёту из видимых)."""
    opts = [o for o in page.get_by_text(text, exact=True).all() if o.is_visible()]
    if len(opts) <= nth:
        raise RuntimeError(f"нет пункта «{text}» в выборе времени/даты")
    opts[nth].scroll_into_view_if_needed()
    opts[nth].click()


LOC_ALIASES = {"москва": ["москв", "moscow", "moskau"]}


def set_location(page) -> None:
    """Метка места (TIKTOK_LOCATION, напр. «Москва»): ищем в поле Location и берём подходящий вариант.
    Не нашлось — публикуем без метки, загрузку из-за этого не срываем."""
    q = (os.environ.get("TIKTOK_LOCATION") or "").strip()
    if not q or STATE.get("loc_done"):
        return
    STATE["loc_done"] = True
    keys = LOC_ALIASES.get(q.lower(), [q.lower()[:5]])
    try:
        page.keyboard.press("Escape")
        trig = page.locator(".poi-search button[role='combobox']").first
        trig.scroll_into_view_if_needed(timeout=8000)
        trig.click(timeout=8000)
        inp = page.locator(".poi-search input.Select__searchInput").first
        inp.click(timeout=5000)
        inp.fill("")
        page.keyboard.type(q, delay=80)
        pick = None
        for _ in range(16):
            time.sleep(0.5)
            for o in page.locator("[role='option']").all():
                try:
                    if o.is_visible() and any(k in (o.inner_text() or "").lower() for k in keys):
                        pick = o
                        break
                except Exception:
                    continue
            if pick:
                break
        if pick:
            pick.click(timeout=5000)
            time.sleep(1)
        else:
            page.keyboard.press("Escape")
        try:
            page.screenshot(path=str(chan_dir(STATE.get("ch", "x")) / "location.png"))
        except Exception:
            pass
    except Exception:
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass


# TikTok может открыться на языке аккаунта, а не браузера — узнаём кнопки и даты на трёх языках
ALLOW = r"^\s*(Allow|Разрешить|Дозволити)\s*$"
ASK_SAVE = r"saved for scheduled posting|(сохран|хран)[^\n]{0,80}(заплан|отлож)|(заплан|отлож)[^\n]{0,80}(сохран|хран)|(збер)[^\n]{0,80}(заплан|відклад)|(заплан|відклад)[^\n]{0,80}(збер)"
MONTHS = ["jan янв січ", "feb фев лют", "mar мар бер", "apr апр кві", "may май мая тра", "jun июн чер", "jul июл лип", "aug авг сер", "sep сен вер", "oct окт жов", "nov ноя лис", "dec дек гру"]


def _months(text: str) -> set:
    """Номера месяцев, названных в тексте: «Dec 24, 2026», «24 дек. 2026 г.», «Грудень 2026»"""
    import re as _re
    w = {x[:3] for x in _re.findall(r"[^\W\d_]{3,}", text.lower())}
    return {i for i, m in enumerate(MONTHS, 1) if w & set(m.split())}


def _is_date(text: str, t) -> bool:
    import re as _re
    n = [int(x) for x in _re.findall(r"\d+", text)]
    m = _months(text)
    if m:
        return m == {t.month} and sorted(n) == sorted([t.day, t.year])
    return n in ([t.day, t.month, t.year], [t.year, t.month, t.day])      # «24.12.2026», «2026-12-24»


def _asks_save(page):
    """Видимые кнопки «Разрешить» в окне «сохранить видео до выхода по расписанию»"""
    import re as _re
    if not (_re.search(ASK_SAVE, _seen(page, "[role=dialog], [class*=odal]"), _re.I) or
            any(x.is_visible() for x in page.get_by_text("Allow your video to be saved for scheduled posting?").all())):
        return None
    return [x for x in page.get_by_role("button", name=_re.compile(ALLOW, _re.I)).all() if x.is_visible()]


def _val(cb) -> str:
    return cb.locator(".Picker__value").inner_text().strip()


def _till(fn, sec: float) -> bool:
    """Ждёт, пока условие выполнится: на занятом ПК TikTok отвечает на нажатие не за секунду, а за несколько."""
    t0 = time.time()
    while True:
        try:
            if fn():
                return True
        except Exception:
            pass
        if time.time() - t0 > sec:
            return False
        time.sleep(0.2)


PICK_TRIES = 4


def _pop_open(page, cb, inside: str) -> bool:
    """Открывает список даты или времени, если он закрыт; inside — что в нём должно быть видно"""
    def ready():
        return any(x.is_visible() for x in page.locator(inside).all()[:3])
    if ready():
        return True
    cb.click(timeout=8000)
    return _till(ready, 8)


def _pop_close(page, cb):
    """Закрывает список, если он открыт: открытый календарь перекрывает поле времени"""
    if cb.get_attribute("aria-expanded") == "true":
        page.keyboard.press("Escape")
        _till(lambda: cb.get_attribute("aria-expanded") != "true", 4)


def _shown_days(page, day: int) -> list:
    """Дни календаря с этим числом. Хвосты соседних месяцев и дни, которые TikTok не даёт выбрать, не берём."""
    return [d for d in page.locator("button.DatePicker__day[data-outside='false']:not([disabled])").all()
            if d.is_visible() and d.inner_text().strip() == str(day)]


def _set_date(page, date_cb, t):
    for n in range(PICK_TRIES):
        if _is_date(_val(date_cb), t):
            break
        try:
            if not _pop_open(page, date_cb, ".DatePicker__day"):
                break                                    # календарь другого вида — ниже прежний способ
            head = page.locator(".DatePicker__header").first
            for _ in range(2):                           # нужный месяц: листаем вперёд, если надо
                if t.month in _months(head.inner_text()):
                    break
                was = head.inner_text()
                head.locator("button").last.click(timeout=5000)
                _till(lambda: head.inner_text() != was, 5)
            if not _till(lambda: _shown_days(page, t.day), 5):
                raise RuntimeError(f"в календаре нет дня {t.day}")
            _shown_days(page, t.day)[0].click(timeout=5000)
            _till(lambda: _is_date(_val(date_cb), t), 6)
        except Exception as e:
            print(f"дата, попытка {n + 1}: {str(e)[:200]}")
            time.sleep(1)
    if not _is_date(_val(date_cb), t):
        _old_date(page, date_cb, t)
    if not _is_date(_val(date_cb), t):
        STATE["dom"] = page.content()
        raise RuntimeError(f"дата не выставилась: «{_val(date_cb)}» вместо «{t:%b} {t.day}, {t.year}»")
    _pop_close(page, date_cb)


def _old_date(page, date_cb, t):
    """Календарь без разметки DatePicker__day: ищем день по числу"""
    if date_cb.get_attribute("aria-expanded") != "true":
        date_cb.click(timeout=8000)
        time.sleep(1)
    for _ in range(2):
        pop = page.locator("[role='dialog'], [class*='Picker__content'], [class*='calendar'], [class*='Calendar']")
        if not pop.count() or t.month in _months(pop.first.inner_text()):
            break
        nxt = [a for a in page.locator("[aria-label*='ext'], [aria-label*='ледующ'], [aria-label*='аступн'], [class*='next'], [class*='Next'], [data-icon='ChevronRight'], [data-icon='ArrowRight']").all() if a.is_visible()]
        if not nxt:
            break
        nxt[-1].click()
        time.sleep(0.7)
    days = [d for d in page.get_by_text(str(t.day), exact=True).all() if d.is_visible()]
    if not days:
        raise RuntimeError(f"в календаре нет дня {t.day}")
    for i in range(len(days)):          # «30» бывает и хвостом прошлого месяца — жмём, пока дата не станет нужной
        try:
            if i and not days[i].is_visible():
                date_cb.click(timeout=3000)
                time.sleep(1)
                days = [d for d in page.get_by_text(str(t.day), exact=True).all() if d.is_visible()] or days
            days[min(i, len(days) - 1)].click(timeout=3000)
        except Exception:
            continue
        if _till(lambda: _is_date(_val(date_cb), t), 5):
            break


def _wheel(page, col: int, num: int):
    """Время в TikTok Studio — барабан: выбранным становится то, что стоит посередине. Прокрутка «до видимости» ставила нужный час
    нижней строкой, и на занятом ПК TikTok записывал час из середины — ровно на 3 меньше. Поэтому нажимаем без прокрутки:
    барабан сам подводит нажатую строку к середине."""
    o = page.locator(".TimePicker__column").nth(col).locator(f".TimePicker__item:text-is('{num:02d}')").first
    o.evaluate("e => e.click()")
    _till(lambda: o.get_attribute("aria-selected") == "true", 5)


def _set_time(page, time_cb, t):
    want = f"{t.hour:02d}:{t.minute:02d}"

    def steady() -> bool:
        """Время нужное и не меняется: барабан ещё может докрутиться и переписать его"""
        for _ in range(5):
            if _val(time_cb) != want:
                return False
            time.sleep(0.3)
        return True
    for n in range(PICK_TRIES):
        if steady():
            break
        try:
            if not _pop_open(page, time_cb, ".TimePicker__column"):
                break                                    # выбор времени другого вида — ниже прежний способ
            time.sleep(0.5 + n)                          # барабан при открытии сам встаёт на текущее время
            _wheel(page, 0, t.hour)
            _wheel(page, 1, t.minute)
            _till(lambda: _val(time_cb) == want, 4)
        except Exception as e:
            print(f"время, попытка {n + 1}: {str(e)[:200]}")
            time.sleep(1)
    if _val(time_cb) != want and not page.locator(".TimePicker__column").count():
        _old_time(page, time_cb, t, want)
    if _val(time_cb) != want:
        STATE["dom"] = page.content()                    # снимок с открытым списком — для разбора
    _pop_close(page, time_cb)
    if not steady():
        raise RuntimeError(f"время не выставилось: «{_val(time_cb)}» вместо «{want}»")


def _old_time(page, time_cb, t, want: str):
    """Список времени без барабана: часы и минуты отдельно или строки вида «18:00», «18:15»…"""
    if time_cb.get_attribute("aria-expanded") != "true":
        time_cb.click(timeout=8000)
        time.sleep(1)
    hrs = [h for h in page.get_by_text(f"{t.hour:02d}", exact=True).all() if h.is_visible()]
    if hrs:
        hrs[0].click()
        time.sleep(0.6)
        mins = [m for m in page.get_by_text(f"{t.minute:02d}", exact=True).all() if m.is_visible()]
        if mins:
            mins[-1].click()
    else:
        opts = [o for o in page.get_by_text(want, exact=True).all() if o.is_visible()]
        if not opts:
            raise RuntimeError(f"в выборе времени нет «{want}»")
        opts[-1].click()
    _till(lambda: _val(time_cb) == want, 4)


def my_schedule(page, schedule):
    """Отложенная публикация в новом TikTok Studio: «When to post» → «Schedule» → дата → время.
    Если что-то не так — сохраняем разметку страницы для разбора и сообщаем офису (он опубликует в нужное время сам)."""
    import pytz
    tz = pytz.timezone(page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone"))
    t = schedule.astimezone(tz)
    set_location(page)
    try:
        page.keyboard.press("Escape")          # закрыть подсказки хэштегов
        _dismiss(page)
        radio = page.locator("input[name='postSchedule'][value='schedule']")
        try:      # переключится только после «Allow», поэтому не check(); перехода страницы не ждём — его нет
            radio.click(force=True, timeout=15000, no_wait_after=True)
        except Exception:
            if not (radio.count() and radio.first.is_checked()):
                raise
        time.sleep(1.5)
        # TikTok спрашивает разрешение хранить ролик до публикации — подтверждаем, только если владелец разрешил
        for _ in range(4):                    # TikTok может спросить «Allow» дважды подряд
            btns = _asks_save(page)
            if btns is None:
                break
            if os.environ.get("TIKTOK_ALLOW_SCHEDULE", "0") != "1":
                raise RuntimeError("TikTok спрашивает разрешение на отложенную публикацию — нужно согласие владельца")
            if btns:
                try:                          # окно мог уже закрыть обработчик из _install_handlers — тогда кнопки больше нет
                    btns[-1].click(timeout=5000, no_wait_after=True)
                except Exception:
                    pass
            time.sleep(2)
        _dismiss(page)
        if not radio.is_checked():
            radio.click(force=True, timeout=5000)
            time.sleep(1.5)
        if not radio.is_checked():
            raise RuntimeError("переключатель «Schedule» не включился")
        # Новый TikTok Studio: дата и время — выпадающие списки (combobox «Select date» / «Select time»)
        date_cb = page.locator("[role='combobox'][aria-label='Select date']").first
        time_cb = page.locator("[role='combobox'][aria-label='Select time']").first
        try:
            date_cb.wait_for(state="visible", timeout=6000)
        except Exception:                                # подписи на другом языке — узнаём по содержимому: у времени «18:00»
            import re as _re
            pk = [c for c in page.locator("[role='combobox']:has(.Picker__value)").all() if c.is_visible()]
            tm = [c for c in pk if _re.fullmatch(r"\d{1,2}:\d{2}", c.locator(".Picker__value").inner_text().strip())]
            dd = [c for c in pk if _re.search(r"20\d\d", c.locator(".Picker__value").inner_text())]
            if not tm or not dd:
                raise RuntimeError("не нашёл поля даты и времени") from None
            date_cb, time_cb = dd[0], tm[0]
        date_cb.wait_for(state="visible", timeout=10000)
        _set_date(page, date_cb, t)
        _set_time(page, time_cb, t)
        if not _is_date(_val(date_cb), t):               # время могло сдвинуть дату — сверяем оба поля перед публикацией
            raise RuntimeError(f"дата не выставилась: «{_val(date_cb)}» вместо «{t:%b} {t.day}, {t.year}»")
    except Exception as e:
        STATE["sched_fail"] = True
        try:
            STATE["dom"] = STATE["dom"] or page.content()
        except Exception:
            pass
        raise RuntimeError(str(e))


GO = r"^\s*(Post now|Schedule now|Post anyway|Post|Schedule|Continue|Опубликовать сейчас|Опубликовать|Запланировать|Продолжить|Опублікувати зараз|Опублікувати|Запланувати|Продовжити)\s*$"
REFUSED = (r"(couldn.t (post|upload|schedule)[^\n]{0,160}|(maximum|limit)[^\n]{0,40}(posts|videos|uploads|scheduled)[^\n]{0,120}|you.ve reached[^\n]{0,160}|too many (posts|attempts|requests)[^\n]{0,120}|"
           r"something went wrong[^\n]{0,120}|(account|posting)[^\n]{0,40}(suspended|restricted|banned)[^\n]{0,120}|не удалось (опубликовать|загрузить|запланировать)[^\n]{0,160}|достигнут[^\n]{0,20}лимит[^\n]{0,120}|"
           r"не вдалося (опублікувати|завантажити)[^\n]{0,160})")


def _seen(page, sel: str) -> str:
    """Текст видимых элементов (окна и всплывающие сообщения)"""
    t = []
    for x in page.locator(sel).all()[:12]:
        try:
            if x.is_visible():
                t.append(x.inner_text(timeout=1500))
        except Exception:
            pass
    return "\n".join(t)


def _path(page) -> str:
    return page.url.split("?")[0].split("#")[0]


def logged_out(page) -> bool:
    return "/login" in _path(page)


def my_goto_upload(page) -> None:
    """Открывает страницу загрузки. Вход слетел или нужна проверка — говорим сразу, а не ждём форму, которой не будет."""
    import re as _re

    from tiktok_uploader import config
    u = str(config.paths.upload)
    page.goto(u if "lang=" in u else u + ("&" if "?" in u else "?") + "lang=en")
    t0 = time.time()
    while time.time() - t0 < 120:
        if logged_out(page):
            STATE["login"] = True
            raise RuntimeError("сессия TikTok устарела — нужно «Войти заново»")
        if page.locator("input[type=file]").count():
            return
        time.sleep(1)
    body = page.inner_text("body")[:3000]
    if _re.search(r"drag the slider|verify to continue|puzzle|пазл|подтвердите, что вы", body, _re.I):
        raise RuntimeError("TikTok просит проверку «я не робот» — открой вход в TikTok в настройках и пройди её")
    raise RuntimeError("страница загрузки TikTok не открылась за 2 минуты — проверь интернет или VPN")


def my_video(page, path: str = "", num_retries: int = 1, **kw) -> None:
    """Отдаёт файл и ждёт форму. Формы нет — это ошибка: библиотека молча шла дальше и теряла минуты."""
    import re as _re
    page.locator("input[type=file]").first.set_input_files(path)
    t0 = time.time()
    while time.time() - t0 < 240:
        if logged_out(page):
            STATE["login"] = True
            raise RuntimeError("сессия TikTok устарела — нужно «Войти заново»")
        if page.locator("xpath=//div[contains(@class, 'resolution-label-text')]").count():
            return
        ed = page.locator("xpath=//div[@contenteditable='true']").first
        if time.time() - t0 > 20 and ed.count() and ed.is_visible():      # подпись «1080P» TikTok мог переименовать, а форма уже есть
            return
        m = _re.search(REFUSED, _seen(page, "[role=dialog], [role=alert], [class*=oast]"), _re.I)
        if m:
            raise RuntimeError("TikTok не взял файл: " + m[0].strip()[:200])
        time.sleep(1)
    raise RuntimeError("TikTok не принял файл за 4 минуты — медленный интернет или изменилась страница")


def my_post(page):
    """Нажимает «Post/Schedule» и ждёт подтверждения. После нажатия считаем, что ролик мог уйти (без повторов)."""
    import re as _re
    set_location(page)          # при публикации «сейчас» my_schedule не вызывается
    btn = page.locator("xpath=//button[@data-e2e='post_video_button']").first
    btn.wait_for(state="attached", timeout=30000)
    ready, t0 = False, time.time()
    while time.time() - t0 < 420:            # видео ещё догружается: на медленном интернете это минуты
        try:
            if btn.get_attribute("data-disabled", timeout=5000) in ("false", None) and btn.is_enabled(timeout=5000):
                ready = True
                break
        except Exception:
            pass
        time.sleep(2)
    if not ready:                            # раньше жали неактивную кнопку и считали, что ролик «возможно ушёл»
        raise RuntimeError("видео не догрузилось в TikTok за 7 минут — кнопка публикации так и не включилась")
    _dismiss(page)
    btn.scroll_into_view_if_needed()
    btn.click()
    STATE["clicked"] = True
    _mark()
    ok = _re.compile(r"your video has been uploaded|video published|(video|post)[^\n]{0,30}scheduled|видео опубликовано|запланировано|відео опубліковано", _re.I)
    t0 = time.time()
    while time.time() - t0 < 120:
        try:
            p = _path(page)
            if "/content" in p or "/manage" in p:
                return
            seen = _seen(page, "[role=dialog], [role=alert], [class*=oast], [class*=odal]")
            m = _re.search(REFUSED, seen, _re.I)
            if m:                            # TikTok прямо отказал — ролик точно не вышел, можно повторить
                STATE["clicked"] = False
                _mark()
                raise PermissionError("TikTok отказал: " + _re.sub(r"\s+", " ", m[0]).strip()[:220])
            if ok.search(seen):
                return
            # «Continue to post?» всплывает через несколько секунд после нажатия — подтверждаем, когда бы ни появилось
            for b in page.locator("[role=dialog] button, [class*=odal] button").all():
                if b.is_visible() and _re.match(GO, b.inner_text(timeout=1500), _re.I) and b.get_attribute("data-e2e") != "post_video_button":
                    b.click(timeout=5000)
                    time.sleep(2)
                    break
        except PermissionError as e:
            raise RuntimeError(str(e)) from None
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError("после нажатия «Опубликовать» не дождался подтверждения")


def _mark():
    """Если загрузчик оборвут по времени, офис узнает отсюда: кнопку уже нажали или ролик точно не вышел"""
    try:
        (chan_dir(STATE.get("ch") or "x") / "upload_state.json").write_text(json.dumps({"clicked": STATE["clicked"], "step": STATE.get("step", "")}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _step(name: str, fn):
    """Библиотека глотает ошибки — запоминаем шаг и причину сами, чтобы владелец увидел её, а не «не принял ролик»"""
    def g(*a, **k):
        STATE["step"] = name
        _mark()
        try:
            return fn(*a, **k)
        except Exception as e:
            STATE["why"] = STATE.get("why") or f"{name}: {(str(e).strip().splitlines() or [type(e).__name__])[0][:260]}"
            raise
    return g


def _quick(fn, ms: int = 6000):
    """Необязательный шаг: переключатель спрятан или переименован — не ждать его полторы минуты"""
    def g(page, *a, **k):
        from tiktok_uploader import config
        page.set_default_timeout(ms)
        try:
            return fn(page, *a, **k)
        finally:
            page.set_default_timeout(config.implicit_wait * 1000)
    return g


def _free_profile(ch: str):
    """Прошлую загрузку оборвали, а её браузер остался и держит профиль канала — закрываем только его"""
    prof = str(chan_dir(ch) / "profile")
    try:
        if os.name == "nt":
            import subprocess
            subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe' or Name='msedge.exe'\" | "
                            "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($env:TT_PROFILE) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                           env=dict(os.environ, TT_PROFILE=prof), capture_output=True, timeout=40, creationflags=0x08000000)
        else:
            import signal
            for p in Path("/proc").glob("[0-9]*/cmdline"):
                a = p.read_bytes().decode("utf-8", "replace").split("\0")
                if f"--user-data-dir={prof}" in a:
                    os.kill(int(p.parent.name), signal.SIGKILL)
    except Exception:
        pass
    time.sleep(2)


def _hide_window():
    """Окно браузера открывается за пределами экрана — не мешает работать. Полностью «невидимый» режим (headless)
    TikTok распознаёт чаще и чаще просит «я не робот», поэтому так. TIKTOK_WINDOW=show — показывать окно."""
    if os.environ.get("TIKTOK_WINDOW", "hidden") == "show":
        return
    from playwright.sync_api import BrowserType
    orig = BrowserType.launch
    def launch(self, *a, **kw):
        kw["args"] = list(kw.get("args") or []) + ["--start-minimized", "--window-size=1280,900"]
        return orig(self, *a, **kw)
    BrowserType.launch = launch


def _minimize(page):
    """Сворачиваем окно браузера сразу после запуска (Chrome не даёт держать окно за краем экрана)."""
    if os.environ.get("TIKTOK_WINDOW", "hidden") == "show":
        return
    try:
        cdp = page.context.new_cdp_session(page)
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "minimized"}})
    except Exception:
        pass


PERSIST = {"ch": "", "ctx": None, "pw": None}


def _persistent_page(ch: str, headless: bool):
    """Загружаем из того же профиля браузера, в котором владелец входил в TikTok. Для TikTok это «тот же браузер»,
    поэтому он не разлогинивает (с подставленными cookies в чистом браузере TikTok часто сбрасывал вход)."""
    from playwright.sync_api import sync_playwright
    from tiktok_uploader import config
    pw = sync_playwright().start()
    args = []
    if os.environ.get("TIKTOK_WINDOW", "hidden") != "show":
        args += ["--start-minimized"]
    kw = dict(channel="chrome" if browser_name() == "chrome" else "msedge", headless=headless, args=args,
              viewport={"width": 1280, "height": 900}, locale="en-US")
    try:      # обычный Chrome с «песочницей» и без плашки «управляется автоматически»
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), chromium_sandbox=True,
                                                    ignore_default_args=["--enable-automation", "--no-sandbox"], **kw)
    except Exception:
        _free_profile(ch)
        ctx = pw.chromium.launch_persistent_context(str(chan_dir(ch) / "profile"), **kw)
    ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    PERSIST.update(ch=ch, ctx=ctx, pw=pw)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.set_default_timeout(config.implicit_wait * 1000)
    _orig_goto = page.goto

    def _goto(url, **k):   # TikTok тяжёлый: ждать полного «load» долго — хватает готового DOM; при сбое сети — ещё раз
        k.setdefault("wait_until", "domcontentloaded")
        k["timeout"] = max(k.get("timeout") or 0, 150000)
        try:
            return _orig_goto(url, **k)
        except Exception as e:
            if "Timeout" not in str(e) and "net::" not in str(e):
                raise
            time.sleep(10)
            return _orig_goto(url, **k)
    page.goto = _goto
    _minimize(page)
    return page


def _close_persistent():
    ctx, pw = PERSIST.get("ctx"), PERSIST.get("pw")
    if ctx:
        try:   # обновляем сохранённую сессию — TikTok её продлевает
            cookies = [{**c, "expiry": c.get("expires")} for c in ctx.cookies("https://www.tiktok.com")
                       if (c.get("expires") or 0) > 0]
            if any(c["name"] == "sessionid" for c in cookies):
                save_netscape(cookies, chan_dir(PERSIST["ch"]) / "cookies.txt")
        except Exception:
            pass
        for x in (ctx.close, pw.stop):
            try:
                x()
            except Exception:
                pass
    PERSIST.update(ctx=None, pw=None)


COVER_T = 45                # секунд на каждое ожидание в окне обложки: интернет бывает медленным
COVER_TRIES = 3


def my_cover(page, cover_path: str) -> None:
    """Своя обложка через окно TikTok Studio («Edit cover» → «Upload cover» → «Save»).
    Открыто ли окно обложки — проверяем по его шапке и кнопке «Upload cover» (они есть только в нём): кнопка «Cancel»
    есть и на самой странице загрузки и отменяет загрузку — её не трогаем. Сорвалось — закрываем окно и пробуем заново
    на той же странице: файл уже загружен, а причина обычно в том, что TikTok не догрузил окно или показал поверх другое."""
    import re as _re
    shots = Path(cover_path).parent
    up_re = _re.compile(r"Upload cover|Загрузить обложку|Завантажити обкладинку")
    pics = "input[type=file][accept*='image'], input[type=file][accept*='jpg'], input[type=file][accept*='png']"

    def snap(n):
        try:
            page.screenshot(path=str(shots / f"cover_step_{n}.png"))
        except Exception:
            pass

    def shown(loc) -> list:
        try:
            return [x for x in loc.all() if x.is_visible()]
        except Exception:
            return []

    def dialog_open() -> bool:
        """Окно обложки открыто: шапка «Edit cover» (кнопка «Upload cover» после загрузки картинки пропадает)."""
        return bool(shown(page.locator(".cover-editor-header")) or shown(page.get_by_text(up_re)))

    def till(fn, sec: float) -> bool:
        end = time.time() + sec
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.5)
        return bool(fn())

    def press(loc, hard: bool):
        """Обычное нажатие, а со второй попытки — прямо в страницу: так не мешают ни плашка поверх, ни свёрнутое окно."""
        if hard:
            loc.evaluate("e => (e.closest('button,[role=button]') || e).click()", timeout=COVER_T * 1000)
        else:
            loc.click(timeout=COVER_T * 1000)

    def keep_upload():
        """Если всплыло «Sure you want to cancel your upload?» — отвечаем «No»."""
        try:
            if page.get_by_text(_re.compile(r"cancel your upload|отменить загрузку", _re.I)).first.is_visible():
                page.get_by_role("button", name=_re.compile(r"^(No|Нет|Ні)$")).first.click(timeout=5000)
        except Exception:
            pass

    def window():
        d = page.locator("[role=dialog]").filter(has=page.locator(".cover-editor-header"))
        return d.last if d.count() else page

    def close():
        """Закрыть именно окно обложки: «Cancel» внутри него (не на странице!), иначе Esc."""
        if dialog_open():
            try:
                d = page.locator("[role=dialog]").filter(has=page.locator(".cover-editor-header")).last
                d.get_by_role("button", name=_re.compile(r"^(Cancel|Отмена|Скасувати)$")).first.click(timeout=5000)
                time.sleep(1)
            except Exception:
                try:
                    page.keyboard.press("Escape")
                except Exception:
                    pass
        keep_upload()

    def pic(tag: str) -> str:
        """Копия картинки под новым именем: повторный выбор того же файла браузер не считает изменением, и TikTok его не видит."""
        p = chan_dir(STATE.get("ch") or "x") / f"cover_{tag}{Path(cover_path).suffix}"
        try:
            shutil.copyfile(cover_path, p)
            return str(p)
        except OSError:
            return cover_path

    def once(n: int):
        hard = n > 0
        STATE["cover_why"] = "кнопка «Edit cover» не нажалась"
        _dismiss(page)
        if not dialog_open():
            press(page.get_by_text(_re.compile(r"^\s*(Edit cover|Изменить обложку|Змінити обкладинку)\s*$")).first, hard)
        STATE["cover_why"] = "окно обложки не открылось"
        if not till(lambda: shown(page.get_by_text(up_re)), COVER_T):
            raise RuntimeError(STATE["cover_why"])
        snap(1)
        time.sleep(2)                   # окно обложки догружается (лента кадров)
        STATE["cover_why"] = "картинка не загрузилась в окно обложки"
        # Ждём, пока картинка реально загрузится: на месте кнопки «Upload cover» появляется её миниатюра. Нажать «Save»
        # раньше — TikTok оставит кадр из видео. Смотрим ВСЕ совпадения: первое может быть скрытым.
        gone = lambda: not shown(page.get_by_text(up_re))
        done = False
        if not hard:
            try:                        # надёжнее всего — как человек: «Upload cover» → выбор файла
                with page.expect_file_chooser(timeout=15000) as fc:
                    shown(page.get_by_text(up_re))[0].click(timeout=10000)
                fc.value.set_files(pic(f"{n}a"))
                done = till(gone, COVER_T)
            except Exception:
                pass
        if not done:                    # через скрытое поле файла
            inp = page.locator(pics)
            if inp.count():
                inp.last.set_input_files(pic(f"{n}b"))
            if not till(gone, COVER_T):
                raise RuntimeError(STATE["cover_why"])
        time.sleep(5)                   # картинка в превью дорисовывается
        snap(2)
        STATE["cover_why"] = "окно обложки не закрылось после «Save»"
        end = time.time() + COVER_T
        while dialog_open() and time.time() < end:      # бывает шаг подтверждения/обрезки, потом основное «Save»
            btn = shown(window().get_by_role("button", name=_re.compile(r"^(Save|Confirm|Сохранить|Подтвердить|Зберегти|Підтвердити)$")))
            if btn:
                try:
                    press(btn[-1], hard)
                except Exception:
                    pass
            till(lambda: not dialog_open(), 4)
        if dialog_open():
            raise RuntimeError(STATE["cover_why"])
        keep_upload()
        STATE["cover_why"] = ""

    _install_handlers(page)             # «Turn on automatic content checks?» и «Got it» всплывают как раз в это время
    for n in range(COVER_TRIES):
        try:
            once(n)
            # TikTok догружает обложку на сервер уже после «Save»; если сразу жать «Опубликовать»/«Запланировать»,
            # он иногда публикует с кадром из видео. Даём ему время.
            time.sleep(12)
            snap(3)
            return
        except Exception as e:
            print(f"обложка, попытка {n + 1}: {STATE.get('cover_why')} | {str(e)[:300]}")
            snap("err")
            close()
            time.sleep(3 + 5 * n)
    if os.environ.get("TIKTOK_COVER_REQUIRED", "1") == "1":
        # владелец не хочет роликов без обложки: эту загрузку прерываем, офис повторит её с обложкой первым кадром ролика.
        # Библиотека сама глотает ошибки обложки и публикует с кадром из видео — поэтому уводим страницу,
        # чтобы ей нечего было опубликовать, и помечаем неудачу.
        STATE["cover_fail"] = True
        try:
            page.goto("about:blank")
        except Exception:
            pass
        raise RuntimeError("обложка не встала: " + (STATE.get("cover_why") or "TikTok не ответил"))
    STATE["cover_fail"] = False         # обложка уже первым кадром самого ролика — TikTok возьмёт её


def _patch_library():
    _hide_window()
    import tiktok_uploader.upload as U
    def get_browser(*a, **kw):
        return _persistent_page(PERSIST["ch"], bool(kw.get("headless")))
    U.get_browser = get_browser
    from tiktok_uploader import config
    try:
        config.max_description_length = 2000        # у TikTok лимит 4000, у библиотеки по умолчанию 150
        config.implicit_wait = 90                   # интернет через телефон медленный — ждём страницы дольше
        config.explicit_wait = 150
        config.uploading_wait = 400
    except Exception:
        pass
    U._go_to_upload = _step("открываю страницу загрузки", my_goto_upload)
    U._set_video = _step("загружаю файл", my_video)
    U._set_interactivity = _quick(U._set_interactivity)
    U._remove_cookies_window = _quick(U._remove_cookies_window)
    U._remove_split_window = _quick(U._remove_split_window)
    U._set_schedule_video = _step("выставляю время", my_schedule)
    U._post_video = _step("публикую", my_post)
    U._set_cover = _step("ставлю обложку", my_cover)
    def set_desc(page, d):
        """Подпись вставляем целиком одним куском (родной способ библиотеки печатает по словам и путает текст)."""
        import re as _re
        _install_handlers(page)
        _dismiss(page)
        box = page.locator("xpath=//div[@contenteditable='true']").first
        box.wait_for(state="visible", timeout=60000)
        flat = lambda s: _re.sub(r"[\s\u200b\ufeff]+", "", s or "")
        lines, got = d.split("\n"), ""
        for n in range(3):                # TikTok сам подставляет имя файла, иногда уже после нас — сверяем и пишем заново
            box.click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            time.sleep(0.5 + n)
            for i, line in enumerate(lines):
                if line:
                    page.keyboard.insert_text(line)
                if i < len(lines) - 1:
                    page.keyboard.press("Shift+Enter")
            time.sleep(1)
            page.keyboard.press("Escape")     # закрыть подсказки хэштегов
            time.sleep(1.5)
            got = box.inner_text()
            if flat(got) == flat(d):
                break
        else:
            print(f"подпись в TikTok отличается: {got[:300]!r}")
    U._set_description = _step("пишу подпись", set_desc)


def _save_log(ch: str, junk: io.StringIO):
    """Журнал последней загрузки без строк с cookies (там сессия)."""
    lines = [x for x in junk.getvalue().splitlines() if "cookie" not in x.lower() and "sessionid" not in x.lower()]
    (chan_dir(ch) / "last_upload.log").write_text("\n".join(lines[-300:]), encoding="utf-8")


def cmd_upload(ch: str, video: str, cap_file: str, when: str):
    cookies = chan_dir(ch) / "cookies.txt"
    if not cookies.exists():
        out(False, "не выполнен вход в TikTok")
    desc = Path(cap_file).read_text(encoding="utf-8").strip()
    import re as _re
    tags = _re.findall(r"(?<!\w)#\w+", desc)
    for t in tags[5:]:                        # больше пяти хэштегов TikTok не принимает — лишние убираем с конца
        i = desc.rfind(t)
        desc = (desc[:i].rstrip(" ") + desc[i + len(t):]).strip()
    sched = None
    if when and when != "now":
        sched = dt.datetime.fromisoformat(when).replace(tzinfo=dt.timezone.utc)   # библиотеке нужно время с поясом
        if sched < dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=21):
            sched = None                          # слишком близко — публикуем сразу
        else:
            sched = sched.replace(minute=sched.minute - sched.minute % 5, second=0, microsecond=0)
            # библиотека ломается на времени с поясом UTC («Not naive datetime»): даём местное время без пояса —
            # она сама переведёт его в UTC, а потом в пояс браузера
            sched = sched.astimezone().replace(tzinfo=None)
    headless = os.environ.get("TIKTOK_HEADLESS", "0") == "1"
    kw = {"description": desc}
    cov = os.environ.get("TIKTOK_COVER", "")
    if cov and Path(cov).is_file():          # своя обложка (если не получится — библиотека оставит кадр из видео)
        kw["cover"] = cov
    if sched:
        kw["schedule"] = sched
    junk = io.StringIO()      # библиотека печатает cookies в вывод — глушим, чтобы сессия не попала в журналы
    import logging
    h = logging.StreamHandler(junk)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.DEBUG)
    res, shot = False, chan_dir(ch) / "last_error.png"
    try:
        with contextlib.redirect_stdout(junk), contextlib.redirect_stderr(junk):
            from tiktok_uploader.upload import TikTokUploader
            PERSIST["ch"] = ch
            _patch_library()
            up = TikTokUploader(cookies=str(cookies), browser=browser_name(), headless=headless)
            try:
                STATE["cover_fail"] = False
                STATE["loc_done"] = False
                STATE["ch"] = ch
                _mark()
                res = up.upload_video(video, **kw)
                if STATE.get("cover_fail"):
                    res = False
                if not res:
                    if STATE["dom"]:
                        (chan_dir(ch) / "schedule_dom.html").write_text(STATE["dom"], encoding="utf-8")
                    try:
                        up.page.screenshot(path=str(shot), full_page=True)
                        (chan_dir(ch) / "last_error.txt").write_text(up.page.url + "\n\n" + up.page.inner_text("body")[:6000],
                                                                    encoding="utf-8")
                    except Exception:
                        pass
            finally:
                _close_persistent()
    except Exception as e:
        _save_log(ch, junk)
        name = type(e).__name__
        if name == "InsufficientAuth":
            out(False, "сессия TikTok устарела — нужно «Войти заново»")
        if _re.search(r"has been closed|existing browser|launch_persistent_context", str(e)):
            out(False, "браузер канала занят или закрылся раньше времени — закрой его окна, повторю сам")
        if _re.search(r"net::|Timeout \d+ms|to_have_title", str(e)):
            out(False, "TikTok не открылся — проверь интернет или VPN")
        out(False, f"загрузка не удалась: {name}: {str(e)[:250]}")
    _save_log(ch, junk)
    why = STATE["why"]
    if not res and STATE["login"]:
        out(False, "сессия TikTok устарела — нужно «Войти заново»")
    if not res and STATE["clicked"]:
        out(False, "кнопку «Опубликовать» нажал, но подтверждения не увидел — проверь TikTok Studio", maybe_posted=True)
    if not res and STATE.get("cover_fail") and not STATE["clicked"]:
        out(False, "обложка не встала (" + (STATE.get("cover_why") or "TikTok не ответил") + ") — ролик без обложки не публикую, повторю позже", cover_fail=True)
    if not res and STATE["sched_fail"]:
        out(False, "TikTok Studio: " + (why or "не получилось выставить время отложенной публикации")[:280], sched_fail=True)
    if not res:
        out(False, (f"TikTok, {why}" if why else "TikTok не принял ролик (возможно, проверка «я не робот» или изменилась страница)")[:300])
    out(True, "запланирован" if sched else "опубликован", scheduled=bool(sched))


def _num(t: str) -> int:
    """«1.2K» / «3,4M» / «987» → число."""
    t = (t or "").strip().upper().replace(",", ".").replace(" ", "")
    m = __import__("re").match(r"([\d.]+)([KMB])?", t)
    if not m:
        return 0
    v = float(m.group(1)) if m.group(1).count(".") <= 1 else float(m.group(1).replace(".", ""))
    return int(v * {"K": 1e3, "M": 1e6, "B": 1e9}.get(m.group(2) or "", 1))


def _studio_rows(node, res: dict):
    """Ролики в ответах TikTok Studio. Имена полей внутренние и меняются, поэтому ищем по смыслу: длинный номер ролика и просмотры рядом.
    Отложенные не берём: просмотров у них нет, а офис по этому списку отмечает ролик вышедшим."""
    if isinstance(node, list):
        for x in node:
            _studio_rows(x, res)
        return
    if not isinstance(node, dict):
        return
    box = dict(node)
    for k in ("stats", "statsV2", "statistics"):
        if isinstance(node.get(k), dict):
            box = {**node[k], **box}
    pick = lambda *ks: next((str(box[k]) for k in ks if str(box.get(k, "")).isdigit()), "")      # noqa: E731
    vid, views, now = pick("item_id", "itemId", "aweme_id", "id"), pick("play_count", "playCount", "view_count", "viewCount"), time.time()
    if len(vid) >= 17 and views:
        ts = [int(x) for x in (pick("schedule_time", "scheduleTime"), pick("post_time", "postTime"), pick("create_time", "createTime")) if x]
        ts = [x // 1000 if x > 1e11 else x for x in ts]
        if int(views) > 0 and all(x <= now for x in ts):
            res[vid] = {"id": vid, "desc": str(box.get("desc") or box.get("title") or ""), "views": int(views),
                        "likes": int(pick("like_count", "likeCount", "digg_count", "diggCount") or 0), "created": max(ts, default=0), "hidden": False}
        return
    for x in node.values():
        if isinstance(x, (dict, list)):
            _studio_rows(x, res)


LIST_DOWN = """() => {
  const all = [document.scrollingElement, ...document.querySelectorAll('div,main,section,ul,tbody')].filter(e => e && e.scrollHeight > e.clientHeight + 40
    && e.clientHeight > 200 && (e === document.scrollingElement || /auto|scroll|overlay/.test(getComputedStyle(e).overflowY)));
  for (const e of all) { e.scrollTop = Math.max(0, e.scrollHeight - e.clientHeight - 60); e.scrollTop = e.scrollHeight; e.dispatchEvent(new Event('scroll', { bubbles: true })); }
  return all.map(e => `${e.tagName} ${String(e.className).slice(0, 40)} ${Math.round(e.scrollTop)}/${e.scrollHeight}`).slice(0, 6);
}"""


def _studio_items(page, ch: str) -> dict:
    """Свои ролики с просмотрами из TikTok Studio — раздела, где офис и загружает ролики. На открытой странице профиля TikTok
    вместо списка показывает проверку «я не робот»."""
    res, seen, body, moved = {}, [], "", []

    def on_resp(r):
        if "tiktok" not in r.url or "json" not in str(r.headers.get("content-type", "")):
            return
        try:
            d = r.json()
        except Exception:
            return
        n, url = len(res), r.url.split("?")[0]
        if "creator" in url or "studio" in url:   # остальные ответы — рекомендации и чужие ролики
            _studio_rows(d, res)
        if len(res) > n or re.search(r"item|creator|studio|post|video", url):
            seen.append((url, len(res) - n, _shape(d)))
    page.on("response", on_resp)
    try:
        for _ in range(2):                        # главная страница ещё может сама перейти на другую — тогда второй раз
            try:
                page.goto("https://www.tiktok.com/tiktokstudio/content", wait_until="domcontentloaded", timeout=120000)
                break
            except Exception as e:
                if "interrupted" not in str(e):
                    raise
                time.sleep(4)
        for _ in range(60):                       # сразу после запуска офиса ПК занят, и список появляется не за секунды
            time.sleep(1)
            if res:
                break
        _dismiss(page)
        idle, old = 0, time.time() - 62 * 86400
        page.mouse.move(700, 600)
        for _ in range(90 if res else 0):         # листаем до двух месяцев назад; следующая порция на занятом ПК идёт до 20 секунд
            n = len(res)
            if time.time() - BORN > 290:          # медленный ПК: лучше отдать прочитанное, чем не отдать ничего
                break
            if idle > 9 or min((v["created"] or time.time()) for v in res.values()) < old:
                break
            page.mouse.wheel(0, 3000)
            moved = page.evaluate(LIST_DOWN)      # список лежит в своей прокрутке: колесо мимо неё оставляло нас на первых 50 роликах
            time.sleep(2)
            idle = idle + 1 if len(res) == n else 0
        body = page.locator("body").inner_text(timeout=5000)[:1500]
    except Exception as e:
        body = f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        page.remove_listener("response", on_resp)
    try:      # для разбора: какие ответы пришли (только имена полей, без ключей и содержимого)
        (chan_dir(ch) / "last_studio.txt").write_text(f"{dt.datetime.now():%Y-%m-%d %H:%M}\nроликов: {len(res)}\nпрокрутка: {moved}\n"
                                                      + "\n".join(f"{u} +{n} {s}" for u, n, s in sorted(seen, key=lambda x: -x[1])[:25]) + f"\n\n{body}", encoding="utf-8")
    except OSError:
        pass
    return res


def _shape(d, deep: int = 5) -> str:
    """Устройство ответа без значений"""
    if isinstance(d, dict):
        return "{" + ", ".join(f"{k}: {_shape(v, deep - 1)}" if deep and isinstance(v, (dict, list)) else str(k) for k, v in list(d.items())[:60]) + "}"
    return f"[{len(d)} × {_shape(d[0], deep - 1) if d and deep else ''}]" if isinstance(d, list) else ""


def cmd_stats(ch: str):
    """Просмотры роликов канала: из своей TikTok Studio, а не вышло — со страницы профиля."""
    import re as _re
    if not (chan_dir(ch) / "cookies.txt").exists():
        out(False, "не выполнен вход в TikTok")
    junk = io.StringIO()
    items, user, err, fol = {}, os.environ.get("TIKTOK_USER", "").lstrip("@"), "", None
    capture = {"on": False}      # ловим список роликов только на СВОЕЙ странице (на главной — чужая лента)
    try:
        with contextlib.redirect_stdout(junk), contextlib.redirect_stderr(junk):
            from tiktok_uploader import config
            config.implicit_wait = 90
            page = _persistent_page(ch, os.environ.get("TIKTOK_HEADLESS", "0") == "1")
            def on_resp(r):
                if not capture["on"] or "item_list" not in r.url:
                    return
                try:
                    for it in (r.json().get("itemList") or []):
                        au = ((it.get("author") or {}).get("uniqueId") or "").lower()
                        if au and user and au != user.lower():
                            continue
                        st = it.get("stats") or it.get("statsV2") or {}
                        items[str(it.get("id"))] = {"id": str(it.get("id")), "desc": it.get("desc", ""),
                                                    "views": int(st.get("playCount") or 0),
                                                    "likes": int(st.get("diggCount") or 0),
                                                    "created": int(it.get("createTime") or 0),
                                                    "hidden": bool(it.get("privateItem") or it.get("secret"))}      # закрытый или отложенный: видит только владелец
                except Exception:
                    pass
            page.on("response", on_resp)
            page.goto("https://www.tiktok.com/", wait_until="domcontentloaded", timeout=120000)
            time.sleep(4)
            if not user:     # свой ник: сначала из данных аккаунта, потом из меню сайта
                try:
                    info = page.request.get("https://www.tiktok.com/passport/web/account/info/?aid=1459").json()
                    user = ((info or {}).get("data") or {}).get("username", "") or ""
                except Exception:
                    user = ""
            if not user:
                for sel in ("a[data-e2e='nav-profile']", "a[href^='/@'][data-e2e]", "nav a[href^='/@']"):
                    loc = page.locator(sel)
                    if loc.count():
                        m = _re.search(r"/@([\w.]+)", loc.first.get_attribute("href") or "")
                        if m:
                            user = m.group(1)
                            break
            if not user:
                err = "не нашёл ник профиля — впиши TIKTOK_USER_<КАНАЛ>=ник (без @) в settings.txt офиса"
            elif mine := _studio_items(page, ch):
                items.update(mine)
            else:
                capture["on"] = True
                page.goto(f"https://www.tiktok.com/@{user}", wait_until="domcontentloaded", timeout=120000)
                time.sleep(6)
                def _scroll():
                    for _ in range(6):               # долистываем, чтобы подгрузились старые ролики
                        page.mouse.wheel(0, 4000)
                        page.evaluate("window.scrollBy(0, 4000)")
                        time.sleep(2.5)
                _scroll()
                try:                                  # число подписчиков — прямо со страницы профиля
                    fe = page.locator("[data-e2e='followers-count']").first
                    if fe.count():
                        fol = _num(fe.inner_text())
                except Exception:
                    pass
                if not items and not page.locator("[data-e2e='user-post-item']").count():
                    # список не появился (свёрнутое окно, плашка cookie, «что-то пошло не так») — пробуем ещё раз
                    for txt in ("Отклонить", "Decline", "Refresh", "Обновить"):
                        try:
                            b = page.get_by_role("button", name=_re.compile(txt, _re.I))
                            if b.count():
                                b.first.click(timeout=3000)
                                time.sleep(2)
                        except Exception:
                            pass
                    try:
                        page.bring_to_front()
                    except Exception:
                        pass
                    page.reload(wait_until="domcontentloaded", timeout=120000)
                    time.sleep(8)
                    _scroll()
                if not items and not page.locator("[data-e2e='user-post-item']").count():
                    try:      # для разбора: что было на экране
                        page.screenshot(path=str(chan_dir(ch) / "last_stats.png"))
                        robot = _re.search(r"drag the slider|verify to continue|puzzle|пазл", page.locator("body").inner_text(timeout=5000), _re.I)
                        err = "TikTok вместо списка роликов просит проверку «я не робот»" if robot else f"страница профиля открылась без списка роликов ({page.title()[:60]})"
                    except Exception:
                        err = "страница профиля открылась без списка роликов"
                for card in page.locator("[data-e2e='user-post-item']").all():   # запасной путь — сама страница
                    try:
                        href = card.locator("a").first.get_attribute("href") or ""
                        m = _re.search(r"/video/(\d+)", href)
                        if not m or m.group(1) in items:
                            continue
                        views = _num(card.locator("[data-e2e='video-views']").first.inner_text())
                        alt = card.locator("img").first.get_attribute("alt") or ""
                        items[m.group(1)] = {"id": m.group(1), "desc": alt, "views": views, "likes": 0, "created": 0}
                    except Exception:
                        pass
    except Exception as e:
        err = f"статистика не получилась: {type(e).__name__}: {str(e)[:200]}"
    finally:
        _close_persistent()
    (chan_dir(ch) / "last_stats.log").write_text(
        "\n".join(x for x in junk.getvalue().splitlines() if "cookie" not in x.lower())[-5000:], encoding="utf-8")
    if err and not items:
        out(False, err)
    out(True, f"роликов: {len(items)}", user=user, followers=fol, items=list(items.values()))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        out(False, "нужно: login|check|upload <канал> ...")
    c, ch = sys.argv[1], sys.argv[2]
    try:
        if c == "login":
            cmd_login(ch)
        elif c == "check":
            cmd_check(ch)
        elif c == "stats":
            cmd_stats(ch)
        elif c == "upload" and len(sys.argv) >= 6:
            cmd_upload(ch, sys.argv[3], sys.argv[4], sys.argv[5])
        else:
            out(False, "неизвестная команда")
    except SystemExit:
        raise
    except Exception as e:
        out(False, f"ошибка: {str(e)[:300]}")
