"""Проверка собранного установщика на настоящей Windows (GitHub Actions).

python .github/smoke_setup.py AIOffice-Setup-vX.exe [--full]
Тихо ставит офис, проверяет Python и окно программы, ярлыки (картинка, номер приложения, чужие не тронуты), запуск офиса, удаляет.
--full: снимок окна установщика и установка инструментов через winget."""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EXE, FULL, DIST = Path(sys.argv[1]), "--full" in sys.argv, Path("dist").resolve()
APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "AIOffice"
PY = APP / "runtime" / "venv" / "Scripts" / "python.exe"
BAD = []


def check(ok, name: str, info=""):
    print("PASS" if ok else "FAIL", name, info, flush=True)
    if not ok:
        BAD.append(name)


# ярлыки: запускается Python-ом установленного офиса
LINKS = r'''
import ctypes, hashlib, json, os, sys
from pathlib import Path
import winicon as w
P, W, I, U = w.P, w.W, w.I, w.U
ole = ctypes.windll.ole32; ole.CoInitialize(None)
def new():
    l = P(); ole.CoCreateInstance(ctypes.byref(w.GUID("00021401-0000-0000-C000-000000000046")), None, 1, ctypes.byref(w.GUID("000214F9-0000-0000-C000-000000000046")), ctypes.byref(l)); return l
def mk(f, target, args, icon):
    f.parent.mkdir(parents=True, exist_ok=True); l = new()
    w._call(l, 20, target, types=(W,)); w._call(l, 11, args, types=(W,)); w._call(l, 17, icon, 0, types=(W, I))
    d = w._ask(l, "0000010b-0000-0000-C000-000000000046"); w._call(d, 6, str(f), 1, types=(W, I)); w._call(d, 2); w._call(l, 2)
def rd(f):
    l = new(); d = w._ask(l, "0000010b-0000-0000-C000-000000000046"); w._call(d, 5, str(f), 0, types=(W, U))
    b = ctypes.create_unicode_buffer(2048); n = I(); out = []
    w._call(l, 10, b, 2048, types=(P, I)); out.append(b.value)
    w._call(l, 16, b, 2048, ctypes.byref(n), types=(P, I, P)); out.append(b.value)
    s = w._ask(l, "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"); v = w.PVar()
    k = w.PKey(w.GUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5); w._call(s, 5, ctypes.byref(k), ctypes.byref(v), types=(P, P))
    out.append(ctypes.wstring_at(v.p) if v.vt == 31 and v.p else None)
    for o in (s, d, l): w._call(o, 2)
    return out
A = w.BASE; desk = w._folder(0x10); pins = Path(os.environ["APPDATA"]) / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
pyw, la, old, pad = str(A / "runtime/venv/Scripts/pythonw.exe"), str(A / "launcher.pyw"), str(A / "office.ico"), r"C:\Windows\notepad.exe"
R = {"ярлык на рабочем столе от установщика": (desk / "ИИ-офис.lnk").exists(), "ярлык в «Пуске» от установщика": (w._folder(0x02) / "ИИ-офис.lnk").exists()}
T = {"рабочий стол": (desk / "ИИ-офис.lnk", pyw, f'"{la}"', old, 1), "панель задач": (pins / "ИИ-офис.lnk", pyw, f'"{la}"', old, 1),
     "панель задач, голый pythonw": (pins / "Python.lnk", pyw, "", "", 1), "чужой МойОфис не тронут": (desk / "МойОфис.lnk", pad, "", pad, 0),
     "чужой launcher не тронут": (desk / "Мой офис.lnk", pad, r'"C:\other\launcher.pyw"', pad, 0)}
sha = lambda f: hashlib.sha1(f.read_bytes()).hexdigest()
for f, t, a, i, _ in T.values(): mk(f, t, a, i)
was = {k: sha(v[0]) for k, v in T.items()}
w.MARK.unlink(missing_ok=True); n = w.refresh_links(); R["второй раз ничего не делает"] = n >= 3 and w.refresh_links() == 0
for k, (f, t, a, i, ours) in T.items():
    r = rd(f); ch = sha(f) != was[k]
    R[k] = (ch and r[1].lower() == str(w.icon_copy()).lower() and la.lower() in r[0].lower() and r[2] == w.APP_ID) if ours else not ch
for k in list(T)[2:]: T[k][0].unlink()
T["панель задач"][0].unlink()
u = ctypes.windll.user32; u.CreateWindowExW.restype = P
h = u.CreateWindowExW(0, "STATIC", w.TITLE, 0x10CF0000, 0, 0, 300, 200, None, None, None, None)
R["значок открытого окна"] = bool(h) and w.window() == h and w.set_window_icon(h)
print("RES" + json.dumps(R))
'''


def install(*extra) -> float:
    t = time.time()
    p = subprocess.run([str(EXE), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/LANG=uk", f"/LOG={DIST / 'smoke_inno.log'}", *extra], timeout=1500)
    check(p.returncode == 0, "установка", f"код {p.returncode}, {time.time() - t:.0f} с")
    return time.time() - t


def picture():
    from PIL import ImageGrab
    p = subprocess.Popen([str(EXE), "/LANG=ru", "/CURRENTUSER", "/nodeps=1"])
    t = time.time()
    try:
        while time.time() - t < 40 and len(ImageGrab.grab().getcolors(1 << 24) or []) < 5000:
            time.sleep(.1)
        time.sleep(2)
        ImageGrab.grab().save(DIST / "smoke_setup.png")
    finally:
        subprocess.run(["taskkill", "/f", "/t", "/pid", str(p.pid)], capture_output=True)
        subprocess.run(["taskkill", "/f", "/im", EXE.stem + ".tmp"], capture_output=True)
        time.sleep(1)


if FULL:
    try:
        picture()
    except Exception as e:
        print("снимок окна не вышел:", type(e).__name__, str(e)[:200], flush=True)

install(*([] if FULL else ["/NODEPS=1"]))
log = APP / "runtime" / "setup.log"
print(log.read_text(encoding="utf-8", errors="replace")[-1500:] if log.exists() else "нет setup.log", flush=True)
if FULL:
    d = APP / "runtime" / "deps.log"
    print("--- winget ---\n" + (d.read_text(encoding="utf-8", errors="replace")[-1500:] if d.exists() else "winget не запускался"), flush=True)
r = subprocess.run([str(PY), "-c", "import webview, pystray, PIL; print('ok')"], capture_output=True, text=True, cwd=APP) if PY.exists() else None
check(r and "ok" in r.stdout, "Python и окно программы", (r.stderr[-300:] if r else "нет Python"))
check((APP / "runtime" / "install_lang.txt").read_text() == "uk", "язык офиса как у установщика")

r = subprocess.run([str(PY), "-X", "utf8", "-c", LINKS], capture_output=True, text=True, encoding="utf-8", cwd=APP)
res = next((json.loads(x[3:]) for x in r.stdout.splitlines() if x.startswith("RES")), None)
check(res, "проверка ярлыков запустилась", "" if res else r.stderr[-600:])
for k, v in (res or {}).items():
    check(v, k)

# офис запускается (защищённая сборка). Сервер лицензий подменяем: сборщик не должен отмечаться там как новый ПК
(APP / "license_server.txt").write_text("http://127.0.0.1:9", encoding="utf-8")
out = open(DIST / "smoke_office.log", "wb")
p = subprocess.Popen([str(PY), "-X", "utf8", "office.py", "--no-browser"], cwd=APP, stdout=out, stderr=out)
got = None
for _ in range(90):
    try:
        got = urllib.request.urlopen("http://127.0.0.1:8765/api/whoami", timeout=2).status
        break
    except urllib.error.HTTPError as e:
        got = e.code
        break
    except Exception:
        time.sleep(1)
        if p.poll() is not None:
            break
check(got, "офис запустился", got or f"код выхода {p.poll()}")
if not got:
    out.flush()
    print((DIST / "smoke_office.log").read_text(encoding="utf-8", errors="replace")[-1500:], flush=True)
subprocess.run(["taskkill", "/f", "/t", "/pid", str(p.pid)], capture_output=True)
out.close()
time.sleep(2)

un = APP / "unins000.exe"
subprocess.run([str(un), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
for _ in range(40):                                          # удаление дорабатывает своей копией в фоне
    if not un.exists() and not (APP / "runtime").exists():
        break
    time.sleep(1)
desk = Path(subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"], capture_output=True, text=True).stdout.strip())
check(not un.exists() and not (APP / "runtime").exists() and not (APP / "office.py").exists(), "удаление", [x.name for x in APP.iterdir()][:12] if APP.exists() else "")
check(not (desk / "ИИ-офис.lnk").exists(), "ярлык после удаления убран")

print("ОШИБОК:", len(BAD), BAD, flush=True)
sys.exit(1 if BAD else 0)
