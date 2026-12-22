"""Ярлык «ИИ-офис»: запускает офис (если ещё не запущен) и открывает его отдельным окном, как программу."""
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

    def set_icon():
        try:
            import ctypes
            u = ctypes.windll.user32
            ico = str(BASE / "office.ico")
            for _ in range(50):
                h = u.FindWindowW(None, title)
                if h:
                    u.ShowWindow(h, 3)        # SW_MAXIMIZE — на весь экран, но обычным окном
                    big = u.LoadImageW(None, ico, 1, 256, 256, 0x10)
                    small = u.LoadImageW(None, ico, 1, 32, 32, 0x10)
                    u.SendMessageW(h, 0x80, 1, big)
                    u.SendMessageW(h, 0x80, 0, small)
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
        class Api:
            def close(self):
                for w in list(webview.windows):
                    w.destroy()

            def full(self):          # кнопка ⛶ / F11 в офисе: полный экран ⇄ обычное окно
                for w in list(webview.windows):
                    w.toggle_fullscreen()
        # Обычное окно, развёрнутое на весь экран (с рамкой и панелью задач), а не режим киоска.
        # Разворачиваем его через Windows API в set_icon (там окно уже найдено) — не зависим от версии pywebview.
        win = webview.create_window(title, url, width=1500, height=920, min_size=(900, 600), background_color="#15131D",
                                    js_api=Api())

        def on_start():
            set_icon()
            threading.Thread(target=guard, args=(win, url), daemon=True).start()
        webview.start(on_start, gui="edgechromium", private_mode=False, storage_path=str(prof))
        return True
    except Exception:
        return False


def _note(msg: str):
    try:
        with open(BASE / "office.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%d.%m %H:%M:%S')}  окно офиса: {msg}\n")
    except Exception:
        pass


RAF_JS = ("(function(){if(!window.__aioRaf){window.__aioRaf={n:0};(function f(){window.__aioRaf.n++;"
          "requestAnimationFrame(f)})();}return [document.readyState, window.__aioRaf.n, document.hidden?1:0,"
          "(window.__aioReady?1:0)].join('|')})()")


def guard(win, url: str):
    """Окно офиса иногда «чернеет»: падает процесс отрисовки/видеокарты WebView2 (сон ПК, драйвер, смена мониторов).
    Такой чёрный экран перезагрузкой страницы НЕ лечится — помогает только пересоздать окно, что мы и делаем сами.
    Следим за тремя признаками: WebView2 сообщил о падении процесса; страница не отвечает; страница отвечает, но
    перестала рисоваться (кадры стоят при видимом окне). При любом — пересоздаём окно. Офис и агенты работают дальше.
    (С версии, где окно снято с видеокарты, этот сторож — подстраховка: чернеть окну почти неоткуда.)"""
    import webview                         # модуль окна импортирован только внутри native_window — без этого NameError
    time.sleep(30)                         # окно и WebView2 успевают подняться
    failed = {"why": ""}
    try:                                   # падение процесса WebView2 → флаг; перезагрузку делаем из этого потока
        core = win.native.webview.CoreWebView2

        def on_fail(s, a):
            try:
                failed["why"] = str(a.ProcessFailedKind)
            except Exception:
                failed["why"] = "процесс WebView2 упал"
        core.ProcessFailed += on_fail
    except Exception:
        pass
    def respawn(why: str):
        # Чёрный экран от потери видеокарты перезагрузкой страницы НЕ лечится (её процесс уже мёртв) — только
        # заново пересоздать окно. Делаем это сами: для пользователя — как полный перезапуск, но автоматически.
        _note(f"{why} — пересоздаю окно офиса")
        try:
            subprocess.Popen([sys.executable, str(BASE / "launcher.pyw"), "--reopen"], cwd=str(BASE))
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            os._exit(0)

    bad, last_n, still, reloaded, noapp = 0, -1, 0, False, 0
    while win in webview.windows:
        time.sleep(10)
        if failed["why"]:                      # упал процесс отрисовки/видеокарты — страницу перезагружать бесполезно
            return respawn(f"WebView2: {failed['why']}")
        box = {}

        def ping(box=box):                 # своя коробка: зависший прошлый ping не допишет ответ в новую
            try:
                box["v"] = win.evaluate_js(RAF_JS)
            except Exception as e:
                box["e"] = e
        t = threading.Thread(target=ping, daemon=True)
        t.start()
        t.join(10)
        parts = str(box.get("v") or "").split("|")
        ok = len(parts) >= 3 and parts[0] in ("complete", "interactive")
        if ok:
            n, hidden = int(parts[1] or 0), parts[2] == "1"
            app = len(parts) >= 4 and parts[3] == "1"
            bad = 0
            if not app and not hidden:         # страница отвечает, но это НЕ офис (экран «Out of Memory»/пустая) — пересоздаём
                noapp += 1
                if noapp >= 2:
                    return respawn("окно офиса не загрузилось (мало памяти?)")
                continue
            noapp = 0
            if hidden or n != last_n:          # свёрнуто — кадры и не должны идти; кадры идут — всё хорошо
                still = 0 if not hidden or n != last_n else still
                last_n = n
                continue
            still += 1                         # страница жива, а кадры стоят ~30 с при видимом окне — чёрный экран
            if still < 3:
                continue
            return respawn("окно перестало рисоваться (чёрный экран)")
        bad += 1                               # страница не отвечает: один раз пробуем перезагрузить (вдруг завис скрипт)
        if bad < 2:
            continue
        if not reloaded:
            reloaded = True
            bad, last_n, still = 0, -1, 0
            _note("страница не отвечает — перезагружаю")
            try:
                win.load_url(url)
            except Exception:
                pass
            time.sleep(20)
            continue
        return respawn("перезагрузка не помогла")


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
      "ИИ-офис — запускается…": "ШІ-офіс — запускається…", "ИИ-офис не запускается — открой ярлык «ИИ-офис»": "ШІ-офіс не запускається — відкрий ярлик «ИИ-офис»",
      "Выключить ИИ-офис?\n\nАгенты и цеха остановятся. Включить снова — этот значок, ярлык «ИИ-офис» или телефон.":
      "Вимкнути ШІ-офіс?\n\nАгенти та цехи зупиняться. Увімкнути знову — цей значок, ярлик «ИИ-офис» або телефон.",
      "Закрыть ИИ-офис вместе со значком?\n\nС телефона его уже не включить — только ярлыком «ИИ-офис» на этом ПК.":
      "Закрити ШІ-офіс разом зі значком?\n\nЗ телефону його вже не ввімкнути — лише ярликом «ИИ-офис» на цьому ПК.",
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
                @staticmethod
                def pid_alive(pid):
                    if os.name != "nt":
                        try:
                            os.kill(int(pid), 0)
                            return True
                        except OSError:
                            return False
                    import ctypes
                    k = ctypes.windll.kernel32
                    h = k.OpenProcess(0x1000, False, int(pid))
                    if h:
                        k.CloseHandle(h)
                    return bool(h)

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

    def step(self):
        up = alive(self.p)
        now_ = time.time()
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
                    self.title("ИИ-офис не запускается — открой ярлык «ИИ-офис»")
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
                    self.title("ИИ-офис не запускается — открой ярлык «ИИ-офис»")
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
    k32 = ctypes.windll.kernel32
    for _ in range(20 if "--again" in sys.argv else 1):       # после обновления ждём, пока закроется прежний значок
        h = k32.CreateMutexW(None, False, f"AIOffice_tray_{p}")
        if k32.GetLastError() != 183:
            break
        k32.CloseHandle(h)
        time.sleep(0.5)
    else:                                                     # значок уже есть
        return
    (BASE / "runtime" / "tray.ver").write_text("2", encoding="utf-8")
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
        subprocess.Popen([pyw(), str(BASE / "launcher.pyw")], cwd=str(BASE), creationflags=NOWIN)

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
    icon = g.icon = pystray.Icon("AIOffice", Image.open(BASE / "office.ico"), tr("ИИ-офис"), menu=pystray.Menu(
        pystray.MenuItem(lambda i: tr("Открыть ИИ-офис"), do_open, default=True),
        pystray.MenuItem(lambda i: tr("Включить офис"), lambda ic, it: g.want.set(), visible=lambda i: g.state in ("off", "fail")),
        pystray.MenuItem(lambda i: tr("Выключить офис"), lambda ic, it: ask(
            "Выключить ИИ-офис?\n\nАгенты и цеха остановятся. Включить снова — этот значок, ярлык «ИИ-офис» или телефон.", shut), visible=run),
        pystray.MenuItem(lambda i: tr("Закрыть совсем"), lambda ic, it: ask(
            "Закрыть ИИ-офис вместе со значком?\n\nС телефона его уже не включить — только ярлыком «ИИ-офис» на этом ПК.", quit_all))))
    threading.Thread(target=g.run, args=("--boot" in sys.argv,), daemon=True).start()
    icon.run()


_window_lock = None


def first_window() -> bool:
    """Одно окно офиса на ПК: второй двойной щелчок по ярлыку не запускает ещё одну копию."""
    global _window_lock
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.CreateMutexW(None, False, "AIOffice_window")
        if k.GetLastError() == 183:          # уже есть окно офиса — свой дескриптор отпускаем, чтобы не держать замок
            k.CloseHandle(h)
            return False
        _window_lock = h
        return True
    except Exception:
        return True


def already_open_note():
    try:
        import ctypes
        # MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND | MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(None, tr("ИИ-офис уже запущен.\n\nОкно офиса открыто (или открывается) — второй раз запускать не нужно. "
                                                  "Если окна не видно, найди его на панели задач или открой через значок у часов."),
                                         tr("ИИ-офис"), 0x40 | 0x10000 | 0x40000)
    except Exception:
        pass


def ensure_pin():
    """Один раз проставляем ярлыку «ИИ-офис» нашу иконку и AppUserModelID, чтобы при закреплении на панели
    задач показывались иконка и имя офиса, а не Python. Фоново, с защитой — на запуск офиса не влияет."""
    try:
        if os.name != "nt":
            return
        marker = BASE / "runtime" / ".pinfix"
        want = "v1"
        if marker.exists() and marker.read_text(encoding="utf-8", errors="replace").strip() == want:
            return
        ps1 = BASE / "fix_pin.ps1"
        if not ps1.exists():
            return
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                       cwd=str(BASE), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=NOWIN, timeout=60)
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(want, encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass


def main():
    threading.Thread(target=ensure_pin, daemon=True).start()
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
