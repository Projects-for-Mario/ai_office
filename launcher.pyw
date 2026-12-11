"""Ярлык «ИИ-офис»: запускает офис (если ещё не запущен) и открывает его отдельным окном, как программу."""
import json
import os
import re
import urllib.error
import subprocess
import sys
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
                    big = u.LoadImageW(None, ico, 1, 256, 256, 0x10)
                    small = u.LoadImageW(None, ico, 1, 32, 32, 0x10)
                    u.SendMessageW(h, 0x80, 1, big)
                    u.SendMessageW(h, 0x80, 0, small)
                    return
                time.sleep(0.2)
        except Exception:
            pass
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
        webview.create_window(title, url, width=1500, height=920, min_size=(900, 600), background_color="#15131D", js_api=Api(),
                              fullscreen=True)
        webview.start(set_icon, gui="edgechromium", private_mode=False, storage_path=str(prof))
        return True
    except Exception:
        return False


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

    def watch():
        miss = 0
        while True:
            time.sleep(2)
            miss = 0 if alive(p) else miss + 1
            if miss >= 2:                      # офис не отвечает ~4 сек — убираем значок из трея сами
                icon.stop()
                return
    threading.Thread(target=watch, daemon=True).start()
    icon.run()


_window_lock = None


def first_window() -> bool:
    """Одно окно офиса на ПК: второй двойной щелчок по ярлыку не запускает ещё одну копию."""
    global _window_lock
    try:
        import ctypes
        _window_lock = ctypes.windll.kernel32.CreateMutexW(None, False, "AIOffice_window")
        return ctypes.windll.kernel32.GetLastError() != 183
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


def main():
    if not first_window():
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
