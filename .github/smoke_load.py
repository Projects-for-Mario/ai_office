"""«Нагрузка ПК» на настоящей Windows: лимиты процессора, памяти и отдачи, счётчики, закрытие процессов. Запускается Python-ом установленного офиса.

python .github/smoke_load.py <папка офиса>"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

APP = Path(sys.argv[1])
sys.path.insert(0, str(APP))
import pcload as L  # noqa: E402

PY, RES, OWN = str(APP / "runtime/venv/Scripts/python.exe"), {}, []
L.CONF, L.SUSP = Path(tempfile.gettempdir()) / "pcload_smoke.json", Path(tempfile.gettempdir()) / "pcload_paused.json"
PY_REAL = getattr(sys, "_base_executable", "") or sys.executable                                   # настоящий python.exe, не заглушка окружения
L.ROOTS = Path(tempfile.gettempdir()) / "pcload_roots.json"
L.ROOTS.unlink(missing_ok=True)
L.CONF.unlink(missing_ok=True)


def check(name, ok, info=""):
    RES[name] = bool(ok)
    print("PASS" if ok else "FAIL", name, info, flush=True)


def go(code, n=1, plain=False):
    ps = [(L._Popen if plain else L.Popen)([PY, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(n)]
    OWN.extend(ps)
    return ps


def stop(ps):
    for p in ps:
        L.kill_tree(p.pid)
        p.wait(10)


def part(f):
    try:
        f()
    except Exception:
        check(f.__name__, False, traceback.format_exc()[-700:])


def cpu():
    L.apply()
    ps = go("while 1: pass", L.NCPU)
    time.sleep(2)
    L.sample(True)
    time.sleep(3)
    a = L.sample(True)["cpu"]
    check("процессор без лимита занят почти весь", a > 60, f"{a}%")
    msg = L.put({"cpu": 30})
    time.sleep(1)
    L.sample(True)
    time.sleep(4)
    n = L.sample(True)
    check("процессор: лимит 30% держится", 12 <= n["cpu"] <= 38, f"{n['cpu']}% офис, {n['cpu_pc']}% весь ПК; {msg}; ошибки {L.S['err']}")
    kids = set(p.pid for p in ps)
    check("процессы попали в группу", kids <= L.job_pids() or len(L.tree(kids, L.snap()) & L.job_pids()) >= L.NCPU, f"{len(L.job_pids())} в группе")
    L.put({"mode": "full"})
    stop(ps)


def pause():
    p = go("while 1: pass")[0]
    time.sleep(1)
    t = max(L.tree([p.pid], L.snap()), key=lambda x: L.usage(x)[0])             # python.exe окружения запускает настоящий Python своим ребёнком
    a = L.usage(t)[0]
    t0 = time.time()
    L.pause([t], .8)
    b = L.usage(t)[0]
    time.sleep(1)
    c = L.usage(t)[0]
    check("пауза для видеокарты: процесс стоит, потом работает дальше", b - a < .3 and c - b > .4, f"за паузу {b - a:.2f} с, после неё {c - b:.2f} с, всего {time.time() - t0:.1f}")
    stop([p])


def memory():
    eat = "import time; b=bytearray(int(2.6*2**30)); b[::4096]=b'1'*len(b[::4096]); time.sleep(60)"
    L.put({"ram": 2, "hard": 1})
    p = go(eat)[0]
    try:
        code = p.wait(25)
    except subprocess.TimeoutExpired:
        code = None
    check("память «Жёстко»: взять больше лимита нельзя", code not in (None, 0), f"код {code}")
    check("подсказка, почему этап упал", "Жёстко" in L.crash_hint(), L.crash_hint()[:120])
    L.put({"ram": 2, "hard": 0})
    p = go(eat)[0]
    for _ in range(30):
        time.sleep(1)
        if L.sample(True)["ram"] > 2.5:
            break
    r = L.sample(True)["ram"]
    check("память без «Жёстко»: процесс работает", p.poll() is None and r > 2.5, f"{r} ГБ")
    check("новый этап ждёт", "следующий этап" in L.hold(1), L.hold(1))
    L.guard(1)
    time.sleep(1)
    r2 = L.sample(True)["ram"]
    check("лишнее ушло из оперативной памяти", r2 < r - 1, f"{r} → {r2} ГБ")
    L.put({"mode": "full"})
    stop([p])


def net():
    a = L._net_bytes()
    check("счётчики интернета", a[0] > 0 and a[1] > 0, str(a))
    # пакеты в учебную сеть 192.0.2.0/24: дальше первого маршрутизатора они не уходят
    send = ("import socket,time\ns=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); b=b'0'*1200; t=time.time(); n=0\n"
            "while time.time()-t<12:\n s.sendto(b,('192.0.2.1',9)); n+=1\n time.sleep(max(0,n*1200*8/24e6-(time.time()-t)))")
    p = go(send)[0]
    time.sleep(1.5)
    L.sample(True)
    time.sleep(3)
    free = L.sample(True)["up"]
    L.put({"up": 2})
    time.sleep(1)
    L.sample(True)
    time.sleep(3)
    old = L.sample(True)["up"]
    p.wait(20)
    p = go(send)[0]                                       # процесс, который начал отдавать уже при лимите: так офис и публикует ролики
    time.sleep(2)
    L.sample(True)
    time.sleep(4)
    lim = L.sample(True)["up"]
    kids = L.tree([p.pid], L.snap())
    n = L._Net()
    q = L.K.QueryInformationJobObject(L.job(), 32, L.ctypes.byref(n), L.ctypes.sizeof(n), None)
    print("отдача:", {"без лимита": free, "уже отдававший": old, "новый": lim, "в группе": len(kids & L.job_pids()), "из": len(kids), "лимит в Windows": [q, n.max, n.flags]}, flush=True)
    check("скорость считается верно", 15 < free < 33, f"{free} Мбит/с при отдаче 24")
    check("отдача: лимит 2 Мбит/с держится", lim < 4, f"{free} → {lim} Мбит/с; ошибки {L.S['err']}")
    L.put({"mode": "full"})
    stop([p])


def tree():
    par = go(f"import subprocess,time; subprocess.Popen([r'{PY}','-c','import time; time.sleep(60)']); time.sleep(60)", plain=True)[0]
    fake = go("import time; time.sleep(60)", plain=True)[0]
    time.sleep(3)
    kids = L.tree([par.pid], L.snap())
    n = L.kill_tree(par.pid)
    time.sleep(1)
    left = [p for p in kids if p in L.snap()]
    check("задача закрыта вместе с потомками", n >= 3 and not left, f"закрыто {n}, осталось {left}")
    check("чужой процесс цел", fake.poll() is None)
    stop([fake])


def detached():
    """ИИ запускает программы через Git Bash «в фоне» — они обязаны остаться в группе, а программы из папки офиса — в показаниях."""
    bash = next((b for b in (r"C:\Program Files\Git\bin\bash.exe",) if os.path.exists(b)), "")
    if bash:
        L.apply()
        p = L.Popen([bash, "-c", "sleep 1; nohup /c/Windows/System32/ping.exe -n 25 127.0.0.1 >/dev/null 2>&1 & sleep 2"], creationflags=L.NOWIN)
        p.wait(20)
        time.sleep(1)
        ids = [q for q, x in L.snap().items() if x["exe"].lower() == "ping.exe"]
        check("запущенное «в фоне» осталось в группе", ids and set(ids) <= L.job_pids(), f"{ids}")
        for q in ids:
            L.kill_tree(q)
    d = APP / "tools" / "smoke_stray"
    d.mkdir(parents=True, exist_ok=True)
    exe = d / "stray.exe"
    shutil.copy(r"C:\Windows\System32\PING.EXE", exe)
    p = L._Popen(["cmd", "/c", "start", "/b", "", str(exe), "-n", "25", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=L.NOWIN)
    p.wait(20)
    time.sleep(1)
    L.sample(True)
    ids = [q for q, x in L.S["ps"].items() if x["exe"].lower() == "stray.exe"]
    check("программа из папки офиса видна в показаниях", ids and all(q in L.S["per"] for q in ids), f"{ids}")
    L.sample(True)
    check("и вернулась под лимиты", ids and set(ids) <= L.job_pids(), f"{L.S['err']}")
    for q in ids:
        L.kill_tree(q)
    time.sleep(1)
    shutil.rmtree(d, ignore_errors=True)


def unreal():
    """Unreal для офиса (в группе или с ключом -AIOffice) виден и под лимитами, открытый человеком — нет."""
    d = Path(tempfile.mkdtemp())                              # вне папки офиса: Unreal ставится отдельно
    exe = d / "UnrealEditor.exe"
    shutil.copy(PY_REAL, exe)
    for f in Path(PY_REAL).parent.glob("*.dll"):
        shutil.copy(f, d)
    env = dict(os.environ, PYTHONHOME=str(Path(PY_REAL).parent))
    code = "import time; time.sleep(40)"
    L.put({"cpu": 50})
    # «открытый человеком» — не потомок офиса: запускаем через cmd start, который сразу закрывается
    L._Popen(["cmd", "/c", "start", "/b", "", str(exe), "-c", "import time;time.sleep(41)"], env=env, creationflags=L.NOWIN, stdout=subprocess.DEVNULL).wait(20)
    mark = L._Popen([str(exe), "-c", code, "-AIOffice"], env=env, creationflags=L.NOWIN)
    job = L.Popen([str(exe), "-c", code], env=env, creationflags=L.NOWIN)
    OWN.extend([mark, job])
    time.sleep(2)
    own = next((q for q, x in L.snap().items() if x["exe"] == "UnrealEditor.exe" and "sleep(41)" in L._cmd(q)), 0)
    L.sample(True)
    L.sample(True)
    check("пробные Unreal запущены", own and all(p.poll() is None for p in (mark, job)), f"{own} {L._cmd(mark.pid)[-60:]}")
    check("Unreal с ключом -AIOffice в показаниях и под лимитами", mark.pid in L.S["per"] and mark.pid in L.job_pids(), str(L.S["err"]))
    check("Unreal, запущенный офисом, в показаниях", job.pid in L.S["per"] and job.pid in L.job_pids())
    check("Unreal, открытый человеком, не тронут", own not in L.S["per"] and own not in L.job_pids() and own not in L.S["soft"])
    names = [x["name"] for x in L.who()]
    check("строка «Unreal Engine» в списке одна", names.count("Unreal Engine") == 1, str(names))
    m, k = L.ctypes.c_size_t(), L.ctypes.c_size_t()

    def cores():
        h = L._open(own, 0x1000)
        L.K.GetProcessAffinityMask(L.wt.HANDLE(h), L.ctypes.byref(m), L.ctypes.byref(k))
        L.K.CloseHandle(h)
        return bin(m.value).count("1")
    L._soft({own})                                       # вне группы: лимит числом ядер, снятие лимита возвращает все
    a = cores()
    L.put({"mode": "full"})
    L._soft({own})
    check("вне группы процессор ограничен ядрами и отпускается", a == max(1, round(L.NCPU / 2)) and cores() == L.NCPU, f"{a} → {cores()} из {L.NCPU}")
    L.kill_tree(own)
    stop([mark, job])
    time.sleep(1)
    shutil.rmtree(d, ignore_errors=True)


def info():
    t = time.time()
    L.sample(True)
    d = time.time() - t
    check("замер быстрый", d < 1.5, f"{d:.2f} с")
    h, r = L.hw(), L.rec()
    print("ПК:", json.dumps(h, ensure_ascii=False), json.dumps(r, ensure_ascii=False)[:900], flush=True)
    check("ПК распознан, совет есть", h["cpu"] and h["ram"] >= 2 and 2 <= r["ram"] < h["ram"] and r["why"]["cpu"])
    L.S["debt"], keep = 0.0, L.eff
    L.eff = lambda: {**L.DEF, "gpu": 60}
    for _ in range(6):
        L._debt(90, 1.5)
    over = L.S["debt"]
    for _ in range(4):
        L._debt(0, 1.5)
    L.eff = keep
    check("перебор видеокарты копится и гасится паузой", over > L.DEBT and L.S["debt"] <= 0, f"{over:.0f} → {L.S['debt']:.0f}")
    L.S["debt"] = 0.0
    check("счётчик видеокарты не падает", isinstance(L.S["gpu"].read() if L.S.get("gpu") else None, dict), str(L.S.get("gpu")))
    check("игра не мерещится", L._is_game() is False)
    v = L.view()
    check("страница собирается", v["win"] and v["lim"]["mode"] == "full" and v["who"], json.dumps(v["who"], ensure_ascii=False)[:200])


def ytconf():
    """Файл лимита для yt-dlp: читается в любой кодировке Windows, старый файл с кириллицей заменяется, чужой цел."""
    v = Path(tempfile.mkdtemp())
    sp = v / "Lib/site-packages"
    (sp / "yt_dlp").mkdir(parents=True)
    f, keep = sp / "yt-dlp.conf", L.O.get("venvs")
    L.O["venvs"] = lambda: [v]
    try:
        f.write_text("# пишет ИИ-офис: Нагрузка ПК\n--limit-rate 1K\n", encoding="utf-8")
        f.chmod(0o444)
        L._ytconf(100)
        t = f.read_bytes()
        check("лимит yt-dlp записан латиницей", t.isascii() and b"--limit-rate 12207K" in t, str(t))
        L._ytconf(0)
        check("лимит yt-dlp снимается", not f.exists())
        f.write_text("--proxy x\n", encoding="utf-8")
        L._ytconf(100)
        L._ytconf(0)
        check("свой yt-dlp.conf человека цел", f.exists() and f.read_text(encoding="utf-8") == "--proxy x\n")
    finally:
        L.O.pop("venvs", None)
        if keep:
            L.O["venvs"] = keep
        shutil.rmtree(v, ignore_errors=True)


for f in (info, ytconf, cpu, pause, memory, net, tree, detached, unreal):
    part(f)
for p in OWN:
    if p.poll() is None:
        p.kill()
print("RES" + json.dumps(RES), flush=True)
os._exit(0)
