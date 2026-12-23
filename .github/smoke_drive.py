"""Полный экран на настоящей Windows. Запускает AI-Office.exe: AI-Office.exe .github/smoke_drive.py <папка офиса> <куда писать результат>."""
import ctypes
import importlib.machinery
import importlib.util
import json
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes as wt

APP, OUT = sys.argv[1], sys.argv[2]
sys.path.insert(0, APP)
ld = importlib.machinery.SourceFileLoader("launcher", os.path.join(APP, "launcher.pyw"))
L = importlib.util.module_from_spec(importlib.util.spec_from_loader("launcher", ld))
ld.exec_module(L)
R = {}


def run():
    try:
        import webview
        import winicon
        u = ctypes.windll.user32
        for _ in range(120):
            if webview.windows and winicon.window():
                break
            time.sleep(.5)
        time.sleep(6)
        w, h = webview.windows[0], ctypes.c_void_p(winicon.window())
        api = w._js_api

        def size():
            r = wt.RECT()
            u.GetWindowRect(h, ctypes.byref(r))
            return [r.right - r.left, r.bottom - r.top]
        scr = [u.GetSystemMetrics(0), u.GetSystemMetrics(1)]
        R["окно развёрнуто при запуске"] = bool(u.IsZoomed(h))
        a = api.full(True)
        time.sleep(2)
        R["полный экран включается"] = bool(a and api.is_full() and size() == scr and L.window_state().get("full") is True)
        b = api.full(False)
        time.sleep(2)
        R["полный экран выключается"] = bool(not b and not api.is_full() and u.IsZoomed(h) and L.window_state().get("full") is False)
        R["_"] = f"экран {scr}, окно {size()}, процесс {sys.executable}"
        u.PostMessageW(h, 0x10, None, None)
        time.sleep(4)
        R["закрыли крестиком — это запомнено"] = L.window_state().get("state") == "closed"
    except Exception:
        R["ошибка"] = traceback.format_exc()[-900:]
    open(OUT, "w", encoding="utf-8").write(json.dumps(R, ensure_ascii=False))
    os._exit(0)


threading.Thread(target=run, daemon=True).start()
if not L.native_window(f"http://127.0.0.1:{L.port()}/"):
    R["ошибка"] = "своё окно не открылось (office.log)"
time.sleep(20)
