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
    # процесс отрисовки — окно ест заметно меньше памяти. Видеокарту НЕ отключаем: на ней 3D-сцена держит свои буферы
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


def tray():
    """Значок офиса у часов Windows: открыть / выключить. Один на офис; сам закрывается, когда офис выключен."""
    import ctypes
    import threading
    p = port()
    ctypes.windll.kernel32.CreateMutexW(None, False, f"AIOffice_tray_{p}")
    if ctypes.windll.kernel32.GetLastError() == 183:          # уже есть значок
        return
    try:
        import pystray
        from PIL import Image
    except Exception:
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AIOffice.App")
    except Exception:
        pass

    def do_open(icon=None, item=None):
        subprocess.Popen([pyw(), str(BASE / "launcher.pyw")], cwd=str(BASE), creationflags=NOWIN)

    def do_stop(icon, item=None):
        # Диалог показываем в отдельном потоке: иначе он рисуется поверх ещё открытого
        # меню трея (у него свой модальный цикл) и не получает фокус — кнопки не нажимаются.
        def worker():
            # MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND | MB_TOPMOST
            r = ctypes.windll.user32.MessageBoxW(None, "Выключить ИИ-офис?\n\nАгенты и цеха остановятся. Включить снова — ярлык «ИИ-офис».",
                                                 "ИИ-офис", 0x4 | 0x20 | 0x10000 | 0x40000)
            if r != 6:
                return
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{p}/api/shutdown", data=b"{}", method="POST",
                                                              headers={"Content-Type": "application/json"}), timeout=10).read()
            except Exception:
                pass
            icon.stop()
        threading.Thread(target=worker, daemon=True).start()

    icon = pystray.Icon("AIOffice", Image.open(BASE / "office.ico"), "ИИ-офис — работает",
                        menu=pystray.Menu(pystray.MenuItem("Открыть ИИ-офис", do_open, default=True),
                                          pystray.MenuItem("Выключить офис", do_stop)))

    stop_flag = BASE / "runtime" / "stopped.flag"

    def start_office():
        _note("офис не отвечает и не поднялся сам — запускаю его заново (значок у часов)")
        subprocess.Popen([pyw(), str(BASE / "office.py"), "--no-browser"], cwd=str(BASE), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | NOWIN)

    def watch():
        """Значок — сторож офиса. Выключили кнопкой — значок уходит. Офис пропал сам (вылет, завис, обновление
        не поднялось) — ждём до 1,5 мин (обычный перезапуск после обновления ~30 с), потом поднимаем его сами."""
        down, restarts = 0.0, []
        while True:
            time.sleep(3)
            if alive(p):
                if down:
                    icon.title = "ИИ-офис — работает"
                down = 0.0
                continue
            if stop_flag.exists():             # выключили по кнопке
                icon.stop()
                return
            if not down:
                down = time.time()
                icon.title = "ИИ-офис — перезапускается…"
            if time.time() - down < 90:
                continue
            restarts = [t for t in restarts if time.time() - t < 900]
            if len(restarts) >= 3:             # 3 раза за 15 минут не поднялся — дальше не долбим
                icon.title = "ИИ-офис не запускается — открой ярлык «ИИ-офис»"
                time.sleep(60)
                continue
            restarts.append(time.time())
            start_office()
            down = time.time() - 30            # следующая попытка не раньше чем через минуту
    threading.Thread(target=watch, daemon=True).start()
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
        ctypes.windll.user32.MessageBoxW(None, "ИИ-офис уже запущен.\n\nОкно офиса открыто (или открывается) — второй раз запускать не нужно. "
                                         "Если окна не видно, найди его на панели задач или открой через значок у часов.",
                                         "ИИ-офис", 0x40 | 0x10000 | 0x40000)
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
    if alive(p):
        start_tray()
    open_window(f"http://localhost:{p}/")


if __name__ == "__main__":
    if "--tray" in sys.argv:
        tray()
    else:
        main()
