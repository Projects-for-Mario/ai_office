"""Ярлык офиса: запускает офис (если ещё не запущен) и открывает его отдельным окном, как программу."""
import io
import json
import os
import re
import urllib.error
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
NOWIN = 0x08000000


def port() -> int:
    try:
        m = re.search(r"(?m)^\s*OFFICE_PORT\s*=\s*(\d{4,5})", (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
        return int(m.group(1)) if m else 8765
    except Exception:
        return 8765


def who(p: int):
    """None — порт свободен; True — тут этот офис; False — порт занят чем-то другим (другой офис на ПК)."""
    try:
        d = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{p}/api/whoami", timeout=2).read().decode("utf-8"))
        return Path(d.get("base", "")).resolve() == BASE
    except urllib.error.HTTPError:
        return False
    except Exception:
        try:
            import socket
            with socket.create_connection(("127.0.0.1", p), timeout=1):
                return False
        except OSError:
            return None


def set_port(p: int):
    f = BASE / "settings.txt"
    t = f.read_text(encoding="utf-8-sig", errors="replace") if f.exists() else ""
    if re.search(r"(?m)^\s*OFFICE_PORT\s*=", t):
        t = re.sub(r"(?m)^\s*OFFICE_PORT\s*=.*$", lambda _m: f"OFFICE_PORT={p}", t)
    else:
        t = t.rstrip("\r\n") + f"\nOFFICE_PORT={p}\n"
    f.write_text(t, encoding="utf-8")


def alive(p: int) -> bool:
    return who(p) is True


def get_webview():
    """Нет модуля окна — тихо доставляем его в фоне (uv из папки программы), со следующего запуска будет своё окно."""
    uv = BASE / "runtime" / "uv" / "uv.exe"
    py = BASE / "runtime" / "venv" / "Scripts" / "python.exe"
    if uv.exists() and py.exists():
        try:
            log = open(BASE / "runtime" / "webview_setup.log", "w", encoding="utf-8")
            subprocess.Popen([str(uv), "pip", "install", "--python", str(py), "pywebview", "pystray", "pillow"], cwd=str(BASE), stdout=log, stderr=log,
                             stdin=subprocess.DEVNULL, creationflags=0x00000008 | NOWIN,
                             env=dict(os.environ, UV_CACHE_DIR=str(BASE / "runtime" / "cache")))
        except Exception:
            pass


def native_window(url: str) -> bool:
    """Своё окно программы (WebView2 через pywebview): без вкладок, входа в аккаунт и уведомлений браузера."""
    try:
        import webview
        import pystray  # noqa: F401  (значок у часов)
    except Exception:
        get_webview()
        try:
            import webview
        except Exception:
            return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AIOffice.App")
    except Exception:
        pass
    title = "ИИ-офис"
    was = window_state()                            # что было до перезапуска окна: страница, полный экран, свёрнуто
    again = "--reopen" in sys.argv

    def set_icon():
        try:
            import ctypes
            winicon = _winicon()
            for _ in range(50):
                h = winicon.window(title)
                if h:
                    ctypes.windll.user32.ShowWindow(ctypes.c_void_p(h), 3)        # SW_MAXIMIZE — на весь экран, но обычным окном
                    winicon.set_window_icon(h)
                    if was.get("full"):
                        api.full(True)
                    if again and was.get("min"):                                   # окно было свёрнуто — не выскакиваем поверх чужой работы
                        ctypes.windll.user32.ShowWindow(ctypes.c_void_p(h), 7)
                    return
                time.sleep(0.2)
        except Exception:
            pass
    # Чёрный экран окна офиса. Главная причина — известная болезнь WebView2: он ошибочно считает окно перекрытым
    # и перестаёт рисовать (чернеет до перезапуска), особенно при перекрытии окна, смене фокуса, нескольких мониторах,
    # удалённом столе. Отключаем расчёт перекрытия и «усыпление» фоновых/перекрытых окон. Плюс снимаем окно с видеокарты
    # (панели она не нужна) — это убирает и чёрный экран от потери видеокарты при тяжёлом рендере. Blender и кодирование
    # видео видеокарту используют по-прежнему.
    # Главная причина у этого ПК — нехватка оперативной памяти: когда её мало, встроенный браузер сбрасывает
    # отрисовку и чернеет. Включаем режим экономии памяти, ограничиваем кэши и размер JS-кучи, собираем всё в один
    # процесс отрисовки — окно ест заметно меньше памяти. Видеокарту НЕ отключаем: на ней окно держит свои буферы
    # в видеопамяти, а не в оперативной. Плюс отключаем ошибочный расчёт перекрытия окна (вторая причина черноты).
    _flags = ("--enable-low-end-device-mode --disable-features=CalculateNativeWinOcclusion,WebContentsOcclusion "
              "--disable-backgrounding-occluded-windows --disable-renderer-backgrounding "
              "--disable-background-timer-throttling --renderer-process-limit=1 --site-per-process=0 "
              "--disk-cache-size=33554432 --media-cache-size=16777216 --js-flags=--max-old-space-size=384")
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "") + " " + _flags).strip()
    try:
        prof = BASE / "data" / "app_window"
        prof.mkdir(parents=True, exist_ok=True)
        api = Api()
        # Обычное окно, развёрнутое на весь экран (с рамкой и панелью задач), а не режим киоска.
        # Разворачиваем его через Windows API в set_icon (там окно уже найдено) — не зависим от версии pywebview.
        page = was.get("url", "") if again else ""
        win = webview.create_window(title, page if page.startswith(url) else url, width=1500, height=920, min_size=(900, 600), background_color="#15131D",
                                    js_api=api)
        win.events.closing += lambda *a: window_save(state="respawn" if RESPAWN["on"] else "closed")

        def on_start():
            window_save(state="open", pid=os.getpid(), min=False)
            set_icon()
            threading.Thread(target=guard, args=(win, url), daemon=True).start()
            try:
                import presence
                presence.start(_note)                          # статус в Discord, если он включён и настроен
            except Exception:
                pass
        webview.start(on_start, gui="edgechromium", private_mode=False, storage_path=str(prof))
        window_save(state="respawn" if RESPAWN["on"] else "closed")
        return True
    except Exception as e:
        _note(f"своё окно не открылось: {type(e).__name__}: {str(e)[:160]}")
        return False


RESPAWN = {"on": False}


def window_state() -> dict:
    """Окно офиса: чей процесс, закрыли его или оно пропало само, какая страница была открыта, полный ли экран."""
    try:
        return json.loads((BASE / "runtime" / "window.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def window_save(**kw):
    try:
        d = {**window_state(), **kw}
        f = BASE / "runtime" / "window.json"
        f.parent.mkdir(exist_ok=True)
        t = f.with_suffix(f".{os.getpid()}.tmp")
        t.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        t.replace(f)
    except Exception:
        pass


class Api:
    """Что страница офиса может попросить у окна."""
    def __init__(self):
        self._dialog = 0.0                                    # открыт вопрос «Да/Нет»: страница в это время не отвечает — и это нормально

    def _win(self):
        import webview
        return webview.windows[0] if webview.windows else None

    def _form(self):
        return self._win().native

    def close(self):
        w = self._win()
        if w:
            w.destroy()

    def min(self):
        w = self._win()
        if w:
            w.minimize()

    def is_full(self) -> bool:
        try:
            return bool(self._form().is_fullscreen)
        except Exception:
            return False

    def full(self, on=None) -> bool:
        """Полный экран: включить, выключить или переключить. Выбор помнится до следующего раза."""
        w = self._win()
        if not w:
            return False
        want = (not self.is_full()) if on is None else bool(on)
        if want != self.is_full():
            w.toggle_fullscreen()
            if not want:                                      # pywebview возвращает маленькое окно, а у офиса оно было развёрнуто
                w.maximize()
        window_save(full=want)
        return want

    def dialog(self, on: bool):
        self._dialog = time.time() if on else 0.0


_IMP = threading.Lock()


def _winicon():
    """Модуль знака офиса — из любого потока. Python 3.11, когда два потока грузят один модуль сразу, может отдать его недогруженным:
    тогда повторный щелчок по ярлыку не находил открытое окно."""
    with _IMP:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        import winicon
        return winicon


def _note(msg: str):
    try:
        with open(BASE / "office.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%d.%m %H:%M:%S')}  окно офиса: {msg}\n")
    except Exception:
        pass


RAF_JS = ("(function(){if(!window.__aioRaf){window.__aioRaf={n:0};(function f(){window.__aioRaf.n++;"
          "requestAnimationFrame(f)})();}return [document.readyState, window.__aioRaf.n, document.hidden?1:0,"
          "(window.__aioReady?1:0)].join('|')})()")


def user_here() -> bool:
    """Человек за ПК: экран не заблокирован и мышь или клавиатуру трогали в последнюю минуту. Без него окно законно может не рисоваться."""
    try:
        import ctypes
        u = ctypes.windll.user32
        u.OpenInputDesktop.restype = ctypes.c_void_p
        d = u.OpenInputDesktop(0, False, 0x0100)
        if not d:                                              # экран блокировки или запрос прав администратора
            return False
        u.CloseDesktop(ctypes.c_void_p(d))

        class LI(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_uint), ("t", ctypes.c_uint)]
        li = LI(ctypes.sizeof(LI), 0)
        u.GetLastInputInfo(ctypes.byref(li))
        return ((ctypes.windll.kernel32.GetTickCount() - li.t) & 0xFFFFFFFF) < 60000
    except Exception:
        return True


def is_min() -> bool:
    try:
        import ctypes
        h = _winicon().window()
        return bool(h and ctypes.windll.user32.IsIconic(ctypes.c_void_p(h)))
    except Exception:
        return False


FATAL, RELOAD = ("BrowserProcessExited",), ("RenderProcessExited",)
FAILS: list = []                                               # (когда, что упало) — события WebView2


def failed_action(kinds: list, renders: list, now_: float) -> str:
    """Что делать с упавшим процессом WebView2. Видеокарту, звук и песочницу он поднимает сам — окно ради них не закрываем.
    respawn — нужен новый браузер окна; reload — перезагрузить страницу; '' — ничего."""
    if any(k in FATAL for k in kinds):
        return "respawn"
    if any(k in RELOAD for k in kinds):
        renders.append(now_)
        renders[:] = [t for t in renders if now_ - t < 180]
        return "respawn" if len(renders) >= 3 else "reload"
    return ""


def guard(win, url: str):
    """Следит за окном офиса: страница упала — перезагружает её; окно умерло — открывает заново на той же странице.
    Раньше окно закрывалось и открывалось снова от любого сбоя видеокарты, при заблокированном экране, после сна ПК и пока на
    экране стоял вопрос «Да/Нет». Теперь новое окно — только когда страницу спасти нельзя."""
    import webview                         # модуль окна импортирован только внутри native_window — без этого NameError
    born = time.time()
    api = win._js_api if hasattr(win, "_js_api") else None

    def on_fail(s, a):
        def g(n):
            try:
                return str(getattr(a, n))
            except Exception:
                return ""
        kind = g("ProcessFailedKind")
        _note(f"WebView2: {kind} {g('Reason')} {g('ExitCode')}".strip())
        FAILS.append(kind)
    core = {}

    def hook():
        c = win.native.webview.CoreWebView2
        core["pid"] = int(c.BrowserProcessId)
        c.ProcessFailed += on_fail
    err = ""
    while "pid" not in core and time.time() - born < 30:       # WebView2 поднимается не сразу; обращаться к нему можно только из потока окна
        time.sleep(1.5)
        try:
            import System
            win.native.Invoke(System.Action(hook))
        except Exception as e:
            err = f"{type(e).__name__} {str(e)[:120]}"
    if "pid" not in core:
        _note(f"сбои WebView2 не отслеживаются: {err}")
    time.sleep(max(0, 20 - (time.time() - born)))              # странице нужно время загрузиться

    def reload(why: str):
        _note(f"{why} — перезагружаю страницу")
        try:
            win.load_url(window_state().get("url") or url)
        except Exception:
            pass

    def respawn(why: str):
        _note(f"{why} — открываю окно заново")
        RESPAWN["on"] = True
        window_save(state="respawn", min=is_min())
        open_app("--reopen")
        try:
            win.destroy()
        except Exception:
            pass
        time.sleep(15)                     # окно не закрылось само — освобождаем место новому
        os._exit(0)

    renders, bad, last_n, still, noapp, tries, p = [], 0, -1, 0, 0, 0, port()
    while win in webview.windows:
        t0 = time.time()
        time.sleep(10)
        if time.time() - t0 > 30:          # ПК спал — прошлые замеры ничего не значат, WebView2 нужно время проснуться
            bad = still = noapp = 0
            last_n = -1
            time.sleep(20)
            continue
        kinds, FAILS[:] = list(FAILS), []
        if core.get("pid") and not proc_alive(core["pid"]):      # событие о падении приходит не всегда, поэтому смотрим и на сам процесс
            kinds = kinds or [FATAL[0]]
        act = failed_action(kinds, renders, time.time())
        if act == "respawn":
            return respawn(f"WebView2: {', '.join(kinds)}")
        if act == "reload":
            reload("страница упала")
            time.sleep(15)
            last_n = -1
            continue
        if api is not None and api._dialog and time.time() - api._dialog < 3600:      # на экране вопрос «Да/Нет»
            continue
        box = {}

        def ping(box=box):                 # своя коробка: зависший прошлый ping не допишет ответ в новую
            try:
                box["v"] = win.evaluate_js(RAF_JS)
                box["u"] = win.get_current_url()
            except Exception as e:
                box["e"] = e
        t = threading.Thread(target=ping, daemon=True)
        t.start()
        t.join(20)
        parts = str(box.get("v") or "").split("|")
        if len(parts) >= 3 and parts[0] in ("complete", "interactive"):
            n, hidden, app, bad = int(parts[1] or 0), parts[2] == "1", len(parts) >= 4 and parts[3] == "1", 0
            if app:
                noapp = tries = 0
                if box.get("u") and box["u"] != window_state().get("url"):
                    window_save(url=box["u"])
            elif not hidden:               # страница отвечает, но это не офис: «Out of Memory», «нет связи»
                noapp += 1
                if noapp >= 2 and alive(p):            # сам офис работает — значит, дело в странице; не работает — ждём его
                    noapp, tries = 0, tries + 1
                    if tries > 2:
                        return respawn("страница офиса не загружается")
                    reload("вместо офиса пустая страница")
                    time.sleep(10)
                continue
            if hidden or n != last_n or not user_here() or is_min():
                still, last_n = 0, n
                continue
            still += 1                     # страница жива, человек за ПК, а кадры стоят минуту — чёрный экран
            if still >= 5:
                return respawn("окно перестало рисоваться")
            continue
        bad += 1                           # страница не отвечает; на слабом ПК во время рендера бывает и минуту
        if bad < 4 or not user_here():
            continue
        bad, tries = 0, tries + 1
        if tries > 2:
            return respawn("страница не отвечает, перезагрузка не помогла")
        reload("страница не отвечает")
        time.sleep(20)
        last_n = -1


def open_window(url: str):
    """Своё окно; если не вышло — Chrome/Edge в режиме приложения (без входа в аккаунт), иначе обычный браузер."""
    if native_window(url):
        return
    cands = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
             Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
             Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
             Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe"]
    for c in cands:
        if c.exists():
            prof = BASE / "data" / "window"
            prof.mkdir(parents=True, exist_ok=True)
            subprocess.Popen([str(c), f"--app={url}", f"--user-data-dir={prof}", "--window-size=1500,920", "--no-first-run",
                              "--no-default-browser-check", "--disable-sync", "--disable-features=msImplicitSignin,msEdgeSyncConsent,Translate",
                              "--disable-signin-promo"], creationflags=NOWIN)
            return
    import webbrowser
    webbrowser.open(url)


def pyw() -> str:
    py = Path(sys.executable)
    return str(py.with_name("pythonw.exe") if py.with_name("pythonw.exe").exists() else py)


def win_exe() -> str:
    """Чем открывать окно: AI-Office.exe — тогда и в диспетчере задач это офис, а не Python. Нет его — как раньше, pythonw."""
    f = BASE / "AI-Office.exe"
    return str(f) if os.name == "nt" and f.exists() else pyw()


def open_app(*args) -> bool:
    for exe in dict.fromkeys((win_exe(), pyw())):              # программу мог запретить антивирус — тогда обычным Python
        try:
            subprocess.Popen([exe, str(BASE / "launcher.pyw"), *args], cwd=str(BASE), creationflags=NOWIN if os.name == "nt" else 0)
            return True
        except OSError as e:
            _note(f"{Path(exe).name} не запустился: {str(e)[:120]}")
    return False


def start_tray():
    try:
        subprocess.Popen([pyw(), str(BASE / "launcher.pyw"), "--tray"], cwd=str(BASE), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | NOWIN)
    except Exception:
        pass


def setting(key: str, default: str = "") -> str:
    try:
        m = re.search(rf"(?m)^\s*{key}\s*=\s*(\S+)", (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
        return m.group(1) if m else default
    except Exception:
        return default


UK = {"Открыть ИИ-офис": "Відкрити ШІ-офіс", "Выключить офис": "Вимкнути офіс", "Включить офис": "Увімкнути офіс", "Закрыть совсем": "Закрити зовсім",
      "ИИ-офис": "ШІ-офіс", "ИИ-офис — работает": "ШІ-офіс — працює", "ИИ-офис — выключен": "ШІ-офіс — вимкнено",
      "ИИ-офис — запускается…": "ШІ-офіс — запускається…", "ИИ-офис не запускается — открой ярлык офиса": "ШІ-офіс не запускається — відкрий ярлик офісу",
      "Выключить ИИ-офис?\n\nАгенты и цеха остановятся. Включить снова — этот значок, ярлык офиса или телефон.":
      "Вимкнути ШІ-офіс?\n\nАгенти та цехи зупиняться. Увімкнути знову — цей значок, ярлик офісу або телефон.",
      "Закрыть ИИ-офис вместе со значком?\n\nС телефона его уже не включить — только ярлыком офиса на этом ПК.":
      "Закрити ШІ-офіс разом зі значком?\n\nЗ телефону його вже не ввімкнути — лише ярликом офісу на цьому ПК.",
      "ИИ-офис уже запущен.\n\nОкно офиса открыто (или открывается) — второй раз запускать не нужно. Если окна не видно, найди его на панели задач или открой через значок у часов.":
      "ШІ-офіс уже запущено.\n\nВікно офісу відкрите (або відкривається) — вдруге запускати не потрібно. Якщо вікна не видно, знайди його на панелі завдань або відкрий через значок біля годинника."}


def tr(t: str) -> str:
    return UK.get(t, t) if setting("UI_LANG") == "uk" else t


def set_autostart(on: bool):
    """Запуск вместе с Windows: значок и офис в фоне, без окна. Запись только у этого пользователя Windows, прав администратора не нужно."""
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            if on:
                winreg.SetValueEx(k, "AIOffice", 0, winreg.REG_SZ, f'"{pyw()}" "{BASE / "launcher.pyw"}" --tray --boot')
            else:
                try:
                    winreg.DeleteValue(k, "AIOffice")
                except FileNotFoundError:
                    pass
    except Exception as e:
        _note(f"автозапуск с Windows не настроился: {e}")


def proc_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False
    import ctypes
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000 | 0x100000, False, int(pid))
    if not h:
        return False
    run = k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 258          # WAIT_TIMEOUT: ещё работает
    k.CloseHandle(ctypes.c_void_p(h))
    return run


class Guard:
    """Сторож офиса: отдельный лёгкий процесс со значком у часов. Поднимает упавший офис, а пока офис выключен — отвечает
    телефону вместо него, чтобы офис можно было включить с телефона."""
    WAIT, BOOT = 90, 150                           # сколько ждём, пока офис вернётся сам; сколько даём на запуск

    def __init__(self, p: int, icon=None):
        self.p, self.icon, self.state, self.phone = p, icon, "run", None
        self.stop_flag = BASE / "runtime" / "stopped.flag"
        self.down = self.started = 0.0
        self.restarts: list[float] = []
        self.want = threading.Event()              # попросили включить: телефон или меню значка
        self.over, self.shown = False, ""
        self.seen, self.wins = 0, []               # окно, которое видели живым; когда открывали его заново

    def info(self) -> dict:
        s = "start" if self.want.is_set() else self.state
        return {"state": s, "sec": int(time.time() - self.started) if s == "start" and self.started else 0}

    def title(self, t: str):
        if self.icon and self.icon.title != tr(t):
            self.icon.title = tr(t)

    def start_office(self, why: str):
        _note(why)
        self.state, self.started = "start", time.time()
        self.title("ИИ-офис — запускается…")
        self.stop_flag.unlink(missing_ok=True)
        subprocess.Popen([pyw(), str(BASE / "office.py"), "--no-browser"], cwd=str(BASE), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                         creationflags=0x00000008 | NOWIN if os.name == "nt" else 0)

    def phone_start(self):
        """Часть «телефон» — тот же модуль, что и в офисе: те же привязанные телефоны, тот же порт и туннель."""
        try:
            os.environ["OFFICE_PORT"] = str(self.p)
            sys.path.insert(0, str(BASE))
            import office_dist
            import office_license
            import phone_link

            class Procs:                           # от модуля цехов нужна только проверка «жив ли процесс»
                pid_alive = staticmethod(proc_alive)

            def online():
                try:
                    urllib.request.urlopen(urllib.request.Request("https://www.google.com/generate_204", headers={"User-Agent": "ai-office"}), timeout=6).close()
                    return True
                except Exception:
                    return False

            def call(path, body=None, timeout=20):
                try:
                    return office_dist._srv_post(path, dict(office_dist._creds(), **(body or {})), timeout=timeout) if office_license.server() else {}
                except Exception as e:
                    return {"ok": False, "msg": str(e)[:80]}
            phone_link.guard_start({"log": _note, "studio_ws": Procs, "net_online": online, "notify_call": call, "office_license": office_license},
                                   self.info, self.want.set)
            self.phone = phone_link
        except Exception as e:
            _note(f"запуск с телефона недоступен: {type(e).__name__}: {str(e)[:160]}")

    def window(self, up: bool, now_: float):
        """Окно офиса пропало само (его не закрывали) — открываем снова. Не чаще трёх раз за 15 минут."""
        w = window_state()
        pid = int(w.get("pid") or 0)
        live = bool(pid) and proc_alive(pid)
        if live and w.get("state") == "open":
            self.seen = pid
            return
        if live or not pid or self.seen != pid or w.get("state") != "open" or not up:
            return
        self.seen = 0
        self.wins = [t for t in self.wins if now_ - t < 900]
        if len(self.wins) >= 3:
            return
        self.wins.append(now_)
        _note("окно закрылось само — открываю снова (подробности: runtime\\window_crash.log)")
        open_app("--reopen")

    def step(self):
        up = alive(self.p)
        now_ = time.time()
        self.window(up, now_)
        if up:
            self.want.clear()
            self.state, self.down, self.started = "run", 0.0, 0.0
            self.title("ИИ-офис — работает")
        else:
            self.down = self.down or now_
            if self.state == "start":
                if now_ - self.started > self.BOOT:
                    self.state = "fail"
                    self.want.clear()
                    self.title("ИИ-офис не запускается — открой ярлык офиса")
            elif self.want.is_set():
                self.start_office("включаю офис по просьбе с телефона или из меню значка")
            elif self.stop_flag.exists():          # выключили кнопкой — сам не поднимается, ждём просьбы
                self.state = "off"
                self.title("ИИ-офис — выключен")
            elif now_ - self.down >= self.WAIT:    # пропал сам: вылет, зависание, обновление не поднялось (обычный перезапуск ~30 с)
                self.restarts = [t for t in self.restarts if now_ - t < 900]
                if len(self.restarts) < 3:         # 3 раза за 15 минут не поднялся — дальше не долбим
                    self.restarts.append(now_)
                    self.start_office("офис не отвечает и не поднялся сам — запускаю его заново (значок у часов)")
                else:
                    self.state = "fail"
                    self.title("ИИ-офис не запускается — открой ярлык офиса")
            elif self.state != "fail":
                self.state = "down"
        if self.icon and self.state != self.shown:
            self.shown = self.state
            self.icon.update_menu()                # «Включить» / «Выключить» — по тому, что сейчас с офисом
        if self.phone:                             # пара секунд запаса: при обычном перезапуске порт занимает сам офис
            self.phone.guard_active(not up and (self.state in ("off", "start", "fail") or now_ - self.down > 8))

    def run(self, boot: bool = False):
        files = [BASE / "launcher.pyw", BASE / "phone_link.py"]
        stamp = lambda: [f.stat().st_mtime if f.exists() else 0 for f in files]      # noqa: E731
        was, conf_was = stamp(), None
        self.phone_start()
        if boot and not alive(self.p) and not self.stop_flag.exists():
            self.start_office("Windows запущен — включаю офис в фоне")
        while not self.over:
            try:
                self.step()
                if (a := setting("AUTOSTART_PC", "1")) != conf_was:
                    conf_was = a
                    set_autostart(a != "0")
                if stamp() != was:                 # пришло обновление — сторож тоже должен стать новым
                    time.sleep(8)
                    if self.phone:
                        self.phone.guard_active(False)
                    subprocess.Popen([pyw(), str(BASE / "launcher.pyw"), "--tray", "--again"], cwd=str(BASE), creationflags=0x00000008 | NOWIN if os.name == "nt" else 0)
                    break
            except Exception as e:
                _note(f"сторож: {type(e).__name__}: {str(e)[:120]}")
            self.want.wait(3) if not self.want.is_set() else time.sleep(3)
        if self.icon:
            self.icon.stop()


def tray():
    """Значок офиса у часов Windows: открыть, включить, выключить. Один на офис; живёт и когда офис выключен — чтобы его
    можно было включить отсюда и с телефона."""
    p = port()
    (BASE / "runtime").mkdir(exist_ok=True)
    if os.name != "nt":                                       # без Windows — только сторож, без значка
        return Guard(p).run("--boot" in sys.argv)
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    for _ in range(20 if "--again" in sys.argv else 1):       # после обновления ждём, пока закроется прежний значок
        h = k32.CreateMutexW(None, False, f"AIOffice_tray_{p}")
        if ctypes.get_last_error() != 183:
            break
        k32.CloseHandle(ctypes.c_void_p(h))
        time.sleep(0.5)
    else:                                                     # значок уже есть
        return
    (BASE / "runtime" / "tray.ver").write_text("2", encoding="utf-8")
    (BASE / "runtime" / "tray.pid").write_text(str(os.getpid()), encoding="utf-8")
    g = Guard(p)
    try:
        import pystray
        from PIL import Image
    except Exception:
        return g.run("--boot" in sys.argv)                    # значка нет, а сторож всё равно работает
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AIOffice.App")
    except Exception:
        pass

    def do_open(icon=None, item=None):
        open_app()

    def shut():
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{p}/api/shutdown", data=b"{}", method="POST",
                                                          headers={"Content-Type": "application/json"}), timeout=10).read()
        except Exception:
            pass

    def ask(text: str, yes):
        # Диалог показываем в отдельном потоке: иначе он рисуется поверх ещё открытого
        # меню трея (у него свой модальный цикл) и не получает фокус — кнопки не нажимаются.
        def worker():
            # MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND | MB_TOPMOST
            if ctypes.windll.user32.MessageBoxW(None, tr(text), tr("ИИ-офис"), 0x4 | 0x20 | 0x10000 | 0x40000) == 6:
                yes()
        threading.Thread(target=worker, daemon=True).start()

    def quit_all():
        if alive(p):
            shut()
        g.over = True
        if g.phone:
            g.phone.guard_active(False)
            g.phone.tunnel_stop()
        g.want.set()                                          # не ждать очередного круга

    run = lambda item: g.state == "run"                       # noqa: E731
    picture = Image.open(io.BytesIO((BASE / "logo.ico").read_bytes()))      # из памяти: открытый файл не дал бы обновлению сменить знак
    icon = g.icon = pystray.Icon("AIOffice", picture, tr("ИИ-офис"), menu=pystray.Menu(
        pystray.MenuItem(lambda i: tr("Открыть ИИ-офис"), do_open, default=True),
        pystray.MenuItem(lambda i: tr("Включить офис"), lambda ic, it: g.want.set(), visible=lambda i: g.state in ("off", "fail")),
        pystray.MenuItem(lambda i: tr("Выключить офис"), lambda ic, it: ask(
            "Выключить ИИ-офис?\n\nАгенты и цеха остановятся. Включить снова — этот значок, ярлык офиса или телефон.", shut), visible=run),
        pystray.MenuItem(lambda i: tr("Закрыть совсем"), lambda ic, it: ask(
            "Закрыть ИИ-офис вместе со значком?\n\nС телефона его уже не включить — только ярлыком офиса на этом ПК.", quit_all))))
    threading.Thread(target=g.run, args=("--boot" in sys.argv,), daemon=True).start()
    icon.run()


_window_lock = None


def first_window() -> bool:
    """Одно окно офиса на ПК: второй двойной щелчок по ярлыку не запускает ещё одну копию."""
    global _window_lock
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)      # код ошибки — сразу после вызова: иначе его успевает сбить соседний поток
        k.CreateMutexW.restype = ctypes.c_void_p
        h = k.CreateMutexW(None, False, "AIOffice_window")
        if ctypes.get_last_error() == 183:   # уже есть окно офиса — свой дескриптор отпускаем, чтобы не держать замок
            k.CloseHandle(ctypes.c_void_p(h))
            return False
        _window_lock = h
        return True
    except Exception:
        return True


def show_open() -> bool:
    """Офис уже открыт — показываем его окно: разворачиваем, если свёрнуто, и выводим вперёд."""
    try:
        import ctypes
        winicon, u = _winicon(), ctypes.windll.user32
        for _ in range(20):                      # окно могло только начать открываться
            h = winicon.window()
            if h:
                h = ctypes.c_void_p(h)
                if u.IsIconic(h):
                    u.ShowWindow(h, 9)
                u.SetForegroundWindow(h)
                return True
            time.sleep(0.5)
    except Exception as e:
        _note(f"открытое окно не показалось: {type(e).__name__}: {str(e)[:120]}")
    return False


def already_open_note():
    if show_open():
        return
    try:
        import ctypes
        # MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(None, tr("ИИ-офис уже запущен.\n\nОкно офиса открыто (или открывается) — второй раз запускать не нужно. "
                                                  "Если окна не видно, найди его на панели задач или открой через значок у часов."),
                                         tr("ИИ-офис"), 0x40 | 0x10000 | 0x40000)
    except Exception:
        pass


def crash_log():
    """Если окно вылетит — останется след: чем и где."""
    try:
        import faulthandler
        f = BASE / "runtime" / "window_crash.log"
        f.parent.mkdir(exist_ok=True)
        if f.exists() and f.stat().st_size > 300_000:
            f.unlink()
        fh = open(f, "a", encoding="utf-8")
        fh.write(f"--- {time.strftime('%d.%m.%Y %H:%M:%S')} окно запущено, процесс {os.getpid()}\n")
        fh.flush()
        faulthandler.enable(fh, all_threads=True)

        def hook(tp, e, tb):
            import traceback
            fh.write("".join(traceback.format_exception(tp, e, tb)))
            fh.flush()
        sys.excepthook = hook
        threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)
        globals()["_crash_fh"] = fh
    except Exception:
        pass


def ensure_pin():
    """Ярлыкам «ИИ-офис» — нынешний знак и номер приложения, чтобы на панели задач был офис, а не Python (winicon.py)."""
    try:
        _winicon().refresh_links()
    except Exception:
        pass


def main():
    threading.Thread(target=ensure_pin, daemon=True).start()
    crash_log()
    if "--reopen" in sys.argv:             # окно открывается заново после «чёрного экрана»: ждём, пока старое закроется
        for _ in range(40):
            if first_window():
                break
            time.sleep(0.5)
    elif not first_window():
        already_open_note()
        return
    p = port()
    for _ in range(20):                  # порт занят другим офисом (например, основным) — берём следующий
        if who(p) is not False:
            break
        p += 1
    if p != port():
        set_port(p)
    if not alive(p):
        subprocess.Popen([pyw(), "office.py", "--no-browser"], cwd=str(BASE), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | NOWIN)
        for _ in range(60):
            time.sleep(0.5)
            if alive(p):
                break
    start_tray()
    open_window(f"http://localhost:{p}/")


if __name__ == "__main__":
    if "--tray" in sys.argv:
        tray()
    else:
        main()
        os._exit(0)                        # окно закрыто: фоновые потоки не должны держать процесс и замок «окно уже открыто»
