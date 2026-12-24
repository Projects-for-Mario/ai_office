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
HERE = Path(__file__).resolve().parent
# полная проверка ставит в папку с русским именем и пробелом: у многих так названа папка пользователя
APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / ("Мой офис" if FULL else "AIOffice")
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
    w._call(l, 3, b, 2048, None, 4, types=(P, I, P, U)); out.append(b.value)
    for o in (s, d, l): w._call(o, 2)
    return out
A = w.BASE; desk = w._folder(0x10); pins = Path(os.environ["APPDATA"]) / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar"
pyw, la, old, pad = str(A / "runtime/venv/Scripts/pythonw.exe"), str(A / "launcher.pyw"), str(A / "office.ico"), r"C:\Windows\notepad.exe"
exe, up = str(A / "AI-Office.exe"), w._folder(0x02)
R = {"ярлык на рабочем столе от установщика": (desk / "AI-Office.lnk").exists() and rd(desk / "AI-Office.lnk")[3].lower() == exe.lower(), "ярлык в «Пуске» от установщика": (up / "AI-Office.lnk").exists(),
     "AI-Office.exe запускает Python офиса": w.exe_ok(), "в папке офиса нет второго значка": not list(A.glob("*.lnk"))}
(desk / "AI-Office.lnk").unlink(missing_ok=True)
T = {"рабочий стол: старое имя меняется": (desk / "ИИ-офис.lnk", pyw, f'"{la}"', old, 1), "панель задач": (pins / "ИИ-офис.lnk", pyw, f'"{la}"', old, 1),
     "панель задач, голый pythonw": (pins / "Python.lnk", pyw, "", "", 1), "чужой МойОфис не тронут": (desk / "МойОфис.lnk", pad, "", pad, 0),
     "чужой launcher не тронут": (desk / "Мой офис.lnk", pad, r'"C:\other\launcher.pyw"', pad, 0)}
sha = lambda f: hashlib.sha1(f.read_bytes()).hexdigest()
for f, t, a, i, _ in T.values(): mk(f, t, a, i)
was = {k: sha(v[0]) for k, v in T.items()}
w.MARK.unlink(missing_ok=True); n = w.refresh_links(); R["второй раз ничего не делает"] = n >= 3 and w.refresh_links() == 0
R["старого ярлыка больше нет"] = not (desk / "ИИ-офис.lnk").exists()
for k, (f, t, a, i, ours) in T.items():
    if f.parent == desk and ours: f = desk / "AI-Office.lnk"
    r = rd(f); ch = sha(f) != was[k]
    R[k] = (ch and r[1].lower() == str(w.icon_copy()).lower() and la.lower() in r[0].lower() and r[2] == w.APP_ID and r[3].lower() == exe.lower()) if ours else not ch
for k in list(T)[2:]: T[k][0].unlink()
T["панель задач"][0].unlink()
u = ctypes.windll.user32; u.CreateWindowExW.restype = P
h = u.CreateWindowExW(0, "STATIC", w.TITLE, 0x10CF0000, 0, 0, 300, 200, None, None, None, None)
R["значок открытого окна"] = bool(h) and w.window() == h and w.set_window_icon(h)
print("RES" + json.dumps(R))
'''


def install(*extra) -> float:
    t = time.time()
    p = subprocess.run([str(EXE), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER", "/LANG=uk", f"/DIR={APP}", f"/LOG={DIST / 'smoke_inno.log'}", *extra], timeout=1500)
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


def procs(name: str) -> dict:
    """Процессы офиса с таким именем: номер → командная строка."""
    q = f"Get-CimInstance Win32_Process -Filter \"Name='{name}'\" | ForEach-Object {{ \"$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.CommandLine)\" }}"
    r = subprocess.run(["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + q], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    return {int(a): (int(b), c) for a, b, c in (x.split("\t", 2) for x in r.splitlines() if x.count("\t") >= 2)}


def state() -> dict:
    try:
        return json.loads((APP / "runtime" / "window.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def wait(f, sec: float):
    t = time.time()
    while time.time() - t < sec:
        if v := f():
            return v
        time.sleep(1)
    return None


def shot(name: str):
    try:
        from PIL import ImageGrab
        ImageGrab.grab().save(DIST / name)
    except Exception as e:
        print("снимок не вышел:", type(e).__name__, flush=True)


def sub(name: str, cmd: list, sec: int):
    """Отдельная проверка со своими PASS/FAIL и строкой RES в конце."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=APP, timeout=sec)
        t = r.stdout + r.stderr
    except subprocess.TimeoutExpired as e:
        t = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else str(e.stdout or "")
    print(f"--- {name} ---\n" + "\n".join(x for x in t.splitlines() if not x.startswith("RES"))[-6000:], flush=True)
    d = next((json.loads(x[3:]) for x in t.splitlines() if x.startswith("RES")), None)
    check(d, f"{name}: проверка дошла до конца")
    BAD.extend(k for k, v in (d or {}).items() if not v)


def window_test():
    """Окно офиса через AI-Office.exe: открылось, пережило падение браузера и собственную гибель, полный экран."""
    exe = APP / "AI-Office.exe"
    subprocess.Popen([str(exe)], cwd=APP)
    was = wait(lambda: state().get("state") == "open" and state(), 90) or {}
    a = procs("AI-Office.exe")
    check(was.get("pid") in a and "launcher.pyw" in a.get(was.get("pid"), (0, ""))[1], "окно открыто программой AI-Office.exe", f"{was} {a}")
    time.sleep(14)
    shot("smoke_window.png")
    subprocess.Popen([str(exe)], cwd=APP)                             # второй щелчок по ярлыку
    time.sleep(8)
    b = procs("AI-Office.exe")
    check(len(b) == 1, "второе окно не открывается", str(b))
    time.sleep(20)                                                   # сторож окна начинает смотреть через 30 секунд
    log = APP / "office.log"
    txt = lambda: log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""      # noqa: E731
    check("не отслеживаются" not in txt(), "окно узнаёт о сбоях браузера")
    pid = was.get("pid")
    kids = {p: c for p, (pp, c) in procs("msedgewebview2.exe").items() if pp == pid}
    for p in kids:
        subprocess.run(["taskkill", "/f", "/pid", str(p)], capture_output=True)
    n = wait(lambda: state().get("pid") not in (pid, None) and state().get("state") == "open" and state(), 90) or {}
    check(kids and n.get("pid") in procs("AI-Office.exe"), "браузер окна упал — окно открылось заново само", f"{kids and 'закрыт'} {n}")
    check(wait(lambda: pid not in procs("AI-Office.exe"), 25), "прежнее окно закрылось")
    tray = {p: c for p, (_, c) in procs("pythonw.exe").items() if "--tray" in c}
    print("значок у часов:", tray, flush=True)
    if tray:
        time.sleep(8)                                                # значок замечает живое окно раз в 3 секунды
        pid = state().get("pid")
        subprocess.run(["taskkill", "/f", "/pid", str(pid)], capture_output=True)
        n = wait(lambda: state().get("pid") not in (pid, None) and state().get("state") == "open" and state(), 60) or {}
        check(n.get("pid") in procs("AI-Office.exe"), "окно погибло — значок у часов открыл его снова", str(n))
    else:
        check(False, "значок у часов работает")
    for p in procs("AI-Office.exe"):
        subprocess.run(["taskkill", "/f", "/pid", str(p)], capture_output=True)
    for p in tray:
        subprocess.run(["taskkill", "/f", "/pid", str(p)], capture_output=True)
    time.sleep(3)
    res = DIST / "smoke_drive.json"
    subprocess.Popen([str(exe), str(HERE / "smoke_drive.py"), str(APP), str(res)], cwd=APP)
    d = json.loads(wait(lambda: res.exists() and res.stat().st_size and res.read_text(encoding="utf-8"), 90) or "{}")
    print("окно:", d.pop("_", ""), flush=True)
    check(d and "ошибка" not in d, "проверка полного экрана дошла до конца", d.pop("ошибка", ""))
    for k, v in d.items():
        check(v, k)
    print("--- office.log ---\n" + "\n".join(x for x in txt().splitlines() if "окно офиса" in x)[-2500:], flush=True)


if FULL and got:
    try:
        window_test()
    except Exception as e:
        import traceback
        traceback.print_exc()
        check(False, "проверка окна", f"{type(e).__name__}: {e}")
    for x in ("runtime/window_crash.log",):
        if (APP / x).exists():
            print(f"--- {x} ---\n" + (APP / x).read_text(encoding="utf-8", errors="replace")[-1200:], flush=True)
for q in [p.pid, *procs("AI-Office.exe"), *(k for k, (_, c) in procs("pythonw.exe").items() if str(APP) in c)]:
    subprocess.run(["taskkill", "/f", "/t", "/pid", str(q)], capture_output=True)
out.close()
time.sleep(2)
if FULL:
    sub("нагрузка ПК", [str(PY), "-X", "utf8", str(HERE / "smoke_load.py"), str(APP)], 240)

un = APP / "unins000.exe"
subprocess.run([str(un), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=300)
for _ in range(40):                                          # удаление дорабатывает своей копией в фоне
    if not un.exists() and not (APP / "runtime").exists():
        break
    time.sleep(1)
desk = Path(subprocess.run(["powershell", "-NoProfile", "-Command", "[Environment]::GetFolderPath('Desktop')"], capture_output=True, text=True).stdout.strip())
check(not un.exists() and not (APP / "runtime").exists() and not (APP / "office.py").exists(), "удаление", [x.name for x in APP.iterdir()][:12] if APP.exists() else "")
check(not (desk / "AI-Office.lnk").exists() and not (desk / "ИИ-офис.lnk").exists(), "ярлык после удаления убран")

print("ОШИБОК:", len(BAD), BAD, flush=True)
sys.exit(1 if BAD else 0)
