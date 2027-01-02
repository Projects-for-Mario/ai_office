"""Нагрузка ПК: сколько памяти, процессора, видеокарты и интернета можно брать офису.

Как это работает (Windows):
  • тяжёлые процессы офиса (монтаж, ИИ, озвучка, скачивание, каналы) сидят в одной группе Windows — «объекте задания».
    Процессор и отдачу в интернет ограничивает сама Windows, поэтому лимит нельзя «обойти»;
  • память: пока занято больше разрешённого, новые этапы не начинаются, а лишнее вытесняется из оперативной памяти.
    «Жёсткое» ограничение — Windows не даст группе взять больше ни байта;
  • видеокарта: готового ограничителя в Windows нет — офис измеряет загрузку и ставит задачи на паузу на несколько секунд, чтобы среднее
    не превышало лимит; 0 % — видеокарта не используется совсем;
  • программы, которые ИИ запускает сам (Blender, ffmpeg…), остаются в группе, даже если их запустили «в фоне» и они пережили
    того, кто их запустил. Кто всё же оказался вне группы (работал до перезапуска офиса) — добираем по списку и по папке офиса;
  • Unreal Engine, запущенный офисом или его сотрудником, в группе с самого начала. Запущенный для офиса из консоли узнаём по ключу
    -AIOffice в командной строке. Unreal, который человек открыл сам, не считаем и не трогаем;
  • скачивание: скорость передаётся загрузчикам (yt-dlp и свои загрузки).
Сервер, окно офиса, значок у часов и связь с телефоном в группу не входят — офис остаётся отзывчивым.
На Linux (проверки) вместо группы — приоритет и паузы."""
import collections
import ctypes
import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
CONF = BASE / "pcload.json"
IS_WIN = os.name == "nt"
NOWIN = 0x08000000 if IS_WIN else 0
GB = 1024 ** 3
NCPU = os.cpu_count() or 2
O = {"log": print, "names": lambda: {}, "gpu": lambda: {}}          # офис подставляет свои функции
_lock = threading.RLock()
S = {"now": {}, "at": 0.0, "hist": collections.deque(maxlen=90), "prev": {}, "labels": {}, "game": False, "game_n": 0, "note": "", "debt": 0.0,
     "trim": {}, "err": {}, "over": 0.0, "peak": {}}

DEF = {"mode": "full", "ram": 0, "hard": 0, "cpu": 100, "gpu": 100, "down": 0, "up": 0, "game": 0}      # 0 ГБ и 0 Мбит/с — без ограничения


# ----------------------------------------------------------------- настройки
def conf() -> dict:
    try:
        d = json.loads(CONF.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    return {**DEF, **{k: d[k] for k in DEF if k in d}}


def _save(**kw):
    try:
        d = json.loads(CONF.read_text(encoding="utf-8"))
    except Exception:
        d = {}
    d.update(kw)
    t = CONF.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    t.replace(CONF)


def eff() -> dict:
    """Действующие ограничения: в игре — тише, чем выбрано."""
    c = conf()
    if S["game"]:
        c.update(cpu=min(c["cpu"], 25), gpu=min(c["gpu"], 10), down=min(c["down"] or 99999, 10), up=min(c["up"] or 99999, 3))
    return c


# ----------------------------------------------------------------- Windows
if IS_WIN:
    from ctypes import wintypes as wt
    K = ctypes.WinDLL("kernel32", use_last_error=True)
    SZ, U64, UP = ctypes.c_size_t, ctypes.c_ulonglong, ctypes.c_void_p

    class _Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_longlong), ("b", ctypes.c_longlong), ("LimitFlags", wt.DWORD), ("mn", SZ), ("mx", SZ), ("act", wt.DWORD), ("aff", SZ),
                    ("PriorityClass", wt.DWORD), ("sch", wt.DWORD)]

    class _Ext(ctypes.Structure):
        _fields_ = [("B", _Basic), ("io", U64 * 6), ("proc", SZ), ("JobMemoryLimit", SZ), ("peakp", SZ), ("PeakJob", SZ)]

    class _Cpu(ctypes.Structure):
        _fields_ = [("flags", wt.DWORD), ("rate", wt.DWORD)]

    class _Net(ctypes.Structure):
        _fields_ = [("max", U64), ("flags", wt.DWORD), ("dscp", ctypes.c_ubyte)]

    class _Pids(ctypes.Structure):
        _fields_ = [("n", wt.DWORD), ("got", wt.DWORD), ("ids", SZ * 1024)]

    class _PE(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("u", wt.DWORD), ("pid", wt.DWORD), ("heap", SZ), ("mod", wt.DWORD), ("thr", wt.DWORD), ("ppid", wt.DWORD),
                    ("pri", ctypes.c_long), ("fl", wt.DWORD), ("exe", ctypes.c_wchar * 260)]

    class _Mem(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("pf", wt.DWORD), ("peak", SZ), ("ws", SZ), ("q", SZ * 6), ("priv", SZ)]

    class _MS(ctypes.Structure):
        _fields_ = [("len", wt.DWORD), ("load", wt.DWORD), ("total", U64), ("avail", U64), ("x", U64 * 5)]

    class _Pow(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("bat", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("sys", ctypes.c_ubyte), ("a", wt.DWORD), ("b", wt.DWORD)]

    for _f, _r, _a in (("OpenProcess", wt.HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD]), ("CloseHandle", wt.BOOL, [wt.HANDLE]),
                       ("CreateJobObjectW", wt.HANDLE, [UP, wt.LPCWSTR]), ("AssignProcessToJobObject", wt.BOOL, [wt.HANDLE, wt.HANDLE]),
                       ("SetInformationJobObject", wt.BOOL, [wt.HANDLE, ctypes.c_int, UP, wt.DWORD]),
                       ("QueryInformationJobObject", wt.BOOL, [wt.HANDLE, ctypes.c_int, UP, wt.DWORD, UP]),
                       ("CreateToolhelp32Snapshot", wt.HANDLE, [wt.DWORD, wt.DWORD]), ("Process32FirstW", wt.BOOL, [wt.HANDLE, UP]),
                       ("Process32NextW", wt.BOOL, [wt.HANDLE, UP]), ("GetProcessTimes", wt.BOOL, [wt.HANDLE, UP, UP, UP, UP]),
                       ("GetSystemTimes", wt.BOOL, [UP, UP, UP]), ("K32GetProcessMemoryInfo", wt.BOOL, [wt.HANDLE, UP, wt.DWORD]),
                       ("K32EmptyWorkingSet", wt.BOOL, [wt.HANDLE]), ("TerminateProcess", wt.BOOL, [wt.HANDLE, wt.UINT]),
                       ("DuplicateHandle", wt.BOOL, [wt.HANDLE, wt.HANDLE, wt.HANDLE, UP, wt.DWORD, wt.BOOL, wt.DWORD]), ("GetCurrentProcess", wt.HANDLE, []),
                       ("QueryFullProcessImageNameW", wt.BOOL, [wt.HANDLE, wt.DWORD, wt.LPWSTR, UP]), ("GlobalMemoryStatusEx", wt.BOOL, [UP]), ("GetSystemPowerStatus", wt.BOOL, [UP]),
                       ("SetProcessAffinityMask", wt.BOOL, [wt.HANDLE, SZ])):
        getattr(K, _f).restype, getattr(K, _f).argtypes = _r, _a
    NT = ctypes.WinDLL("ntdll")
    NT.NtQueryInformationProcess.argtypes = [wt.HANDLE, ctypes.c_int, UP, wt.ULONG, UP]
    NT.NtSuspendProcess.argtypes = NT.NtResumeProcess.argtypes = [wt.HANDLE]


def _open(pid: int, rights: int):
    return K.OpenProcess(rights, False, int(pid)) if IS_WIN else None


def job():
    """Группа тяжёлых процессов. Имя постоянное: после перезапуска офиса та же группа находится снова — пока её держит открытой
    хоть один процесс, поэтому каждый запущенный офисом процесс получает свою ссылку на группу (adopt)."""
    if not IS_WIN:
        return None
    if "job" not in S:
        import hashlib
        name = "Local\\AIOffice_load_" + hashlib.sha1(str(BASE).lower().encode()).hexdigest()[:12]
        S["job"] = K.CreateJobObjectW(None, name) or None
        if not S["job"]:
            S["err"]["job"] = ctypes.get_last_error()
    return S["job"]


def _job_set(kind: int, st) -> bool:
    ok = bool(job() and K.SetInformationJobObject(job(), kind, ctypes.byref(st), ctypes.sizeof(st)))
    S["err"]["set%d" % kind] = 0 if ok else ctypes.get_last_error()
    return ok


def job_pids() -> set:
    if not IS_WIN:
        return {p for p in S.get("lin", set()) if os.path.exists(f"/proc/{p}")}
    b = _Pids()
    if not job() or not K.QueryInformationJobObject(job(), 3, ctypes.byref(b), ctypes.sizeof(b), None):
        return set()
    return {int(b.ids[i]) for i in range(min(b.got, 1024))}


# ----------------------------------------------------------------- применить ограничения
def apply():
    """Передать лимиты Windows и загрузчикам. Зовём при старте, при смене настроек и при начале/конце игры."""
    c = eff()
    with _lock:
        os.environ["AIO_CPUS"] = str(max(1, round(NCPU * c["cpu"] / 100)))                # сколько потоков брать рендеру
        os.environ["AIO_RAM_MB"] = str(int((c["ram"] or 0) * 1024))
        if c["gpu"] <= 0 and not S["game"]:
            os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
        elif os.environ.get("CUDA_VISIBLE_DEVICES") == "-1":
            os.environ.pop("CUDA_VISIBLE_DEVICES")
        if IS_WIN and job():
            x = _Ext()
            # приоритет ниже обычного. Выход из группы (0x800) не разрешаем: Git Bash, через который ИИ запускает программы, выводит из неё
            # всё подряд, и рендер в Blender шёл мимо лимитов и мимо показаний
            x.B.LimitFlags, x.B.PriorityClass = 0x20, 0x4000
            if c["ram"] and c["hard"]:
                x.B.LimitFlags |= 0x200
                x.JobMemoryLimit = int(max(1.0, c["ram"] - 0.4) * GB)                    # 0,4 ГБ — самому офису и окну
            _job_set(9, x)
            on = c["cpu"] < 100
            _job_set(15, _Cpu(0x1 | 0x4 if on else 0, int(c["cpu"] * 100) if on else 0))
            n = _Net(int(c["up"] * 125000), 0x1 | 0x2, 0) if c["up"] else _Net(0, 0, 0)
            _job_set(32, n)
        _ytconf(c["down"])


def _ytconf(mbit: float):
    """Лимит скачивания для yt-dlp в наших окружениях: его читает и загрузчик офиса, и сотрудник-ИИ, который запускает yt-dlp сам.

    Пишем только латиницей: yt-dlp читает файл в кодировке Windows и от буквы «И» в UTF-8 не запускается вовсе."""
    for v in O["venvs"]() if "venvs" in O else []:
        for sp in list(Path(v).glob("Lib/site-packages")) + list(Path(v).glob("lib/python*/site-packages")):
            f = sp / "yt-dlp.conf"
            try:
                if f.exists():
                    if not any(m in f.read_text(encoding="utf-8", errors="replace") for m in ("AI-Office", "ИИ-офис")):
                        continue                             # файл человека не трогаем
                    f.chmod(0o666)                           # защищённый от записи тоже наш: так правили файл руками 27.12
                if mbit and (sp / "yt_dlp").exists():
                    f.write_text(f"# AI-Office: PC load\n--limit-rate {rate_arg(mbit)}\n", encoding="ascii")
                elif f.exists():
                    f.unlink()
            except OSError:
                pass


def rate_arg(mbit: float) -> str:
    return f"{max(8, int(mbit * 125000 / 1024))}K"


PACE = {"t": 0.0}


def pace(n: int):
    """Свои загрузки офиса: скачали n байт — подождать, чтобы держать скорость."""
    c = eff()
    if not c["down"]:
        return
    with _lock:
        t = PACE["t"] = max(PACE["t"], time.time() - 0.5) + n / (c["down"] * 125000)
    d = t - time.time()
    if d > 0:
        time.sleep(min(d, 5))


# ----------------------------------------------------------------- новые процессы — сразу в группу
OUT_RX = re.compile(r"launcher\.pyw|[\\/ ]office\.py|cloudflared|migrate_helper|setup.*\.exe|\.msi\b|explorer(\.exe)?\b", re.I)          # окно, значок, сам офис, связь, установщик
TINY = {"taskkill", "tasklist", "wmic", "powershell", "reg", "schtasks", "netsh", "nvidia-smi", "explorer", "attrib", "icacls", "git", "ffprobe", "where", "start"}
_Popen = subprocess.Popen


def _cmdline(a) -> str:
    return a if isinstance(a, str) else " ".join(str(x) for x in a or [])


def heavy(a) -> bool:
    s = _cmdline(a)
    first = Path(str(a[0] if isinstance(a, (list, tuple)) and a else s.split(" ")[0].strip('"')).replace("\\", "/")).stem.lower()
    return bool(s) and first not in TINY and not OUT_RX.search(s) and "--version" not in s


class Popen(_Popen):
    def __init__(self, args, *a, **k):
        super().__init__(args, *a, **k)
        try:
            if heavy(args):
                adopt(self.pid, guess(_cmdline(args)), True)
        except Exception:
            pass                                             # учёт нагрузки никогда не мешает работе


def install():
    """Все процессы, которые запускает офис, проходят через учёт нагрузки."""
    subprocess.Popen = Popen


ROOTS = BASE / "runtime" / "load_roots.json"                   # что запустил офис: [pid, время создания, имя] — чтобы узнать своих после перезапуска


def _roots() -> dict:
    """pid → [время создания, имя]; только те, кто ещё работает."""
    if "roots" not in S:
        try:
            S["roots"] = {int(p): [c, str(n)] for p, c, n in json.loads(ROOTS.read_text(encoding="utf-8"))}
        except (OSError, ValueError, TypeError):
            S["roots"] = {}
    for p, (c, _n) in list(S["roots"].items()):
        if usage(p)[2] != c:                                   # закрылся, а номер мог достаться чужой программе
            S["roots"].pop(p, None)
    return S["roots"]


def _remember(pid: int, name: str):
    with _lock:
        c = usage(pid)[2]
        if not c:
            return
        d = _roots()
        d[pid] = [c, name or d.get(pid, [0, ""])[1]]
        try:
            ROOTS.parent.mkdir(exist_ok=True)
            t = ROOTS.with_suffix(".tmp")
            t.write_text(json.dumps([[p, *x] for p, x in d.items()], ensure_ascii=False), encoding="utf-8")
            t.replace(ROOTS)
        except OSError:
            pass


def adopt(pid: int, label: str = "", root: bool = False):
    with _lock:
        if label:
            S["labels"][pid] = label
        if len(S["labels"]) > 600:
            for p in list(S["labels"])[:300]:
                S["labels"].pop(p, None)
    if root:
        _remember(pid, label)
    if IS_WIN:
        h = _open(pid, 0x0100 | 0x0001 | 0x0040 | 0x1000) or _open(pid, 0x0100 | 0x0001 | 0x1000)
        if h:
            if not K.AssignProcessToJobObject(job(), h):
                S["err"]["assign"] = ctypes.get_last_error()
            elif root:                                       # ссылка на группу: офис перезапустится, а группа с лимитами останется
                t = wt.HANDLE()
                K.DuplicateHandle(K.GetCurrentProcess(), job(), h, ctypes.byref(t), 0x0004, False, 0)
            K.CloseHandle(h)
    else:
        S.setdefault("lin", set()).add(pid)
        try:
            os.setpriority(os.PRIO_PROCESS, pid, 5)
        except OSError:
            pass


def kill_tree(pid: int, only_kids: bool = False) -> int:
    """Закрыть процесс и всех его потомков. taskkill /T верит только номеру «родителя», а Windows номера раздаёт повторно: вместе с
    задачей он мог закрыть окно офиса и значок у часов. Здесь потомок — только тот, кто родился ПОЗЖЕ родителя, а окно, значок,
    связь с телефоном и сам офис не трогаем никогда."""
    pid = int(pid or 0)
    if pid <= 4 or pid == os.getpid():
        return 0
    ps = snap()
    keep = _window_pids(ps) | {os.getpid()} | tree([w for w in (_tray_pid(),) if w], {p: x for p, x in ps.items() if p != os.getpid()})
    born, out, st = {}, [], [pid] if pid in ps else []
    kids: dict = {}
    for p, x in ps.items():
        kids.setdefault(x["pp"], []).append(p)
    while st:
        p = st.pop()
        if p in out or p in keep and p != pid or ps[p]["exe"].lower().startswith("cloudflared"):
            continue
        out.append(p)
        born[p] = usage(p)[2]
        st += [c for c in kids.get(p, []) if c not in out and usage(c)[2] >= born[p]]
    n = 0
    for p in out[1:] if only_kids else out:
        if IS_WIN:
            h = _open(p, 0x0001)
            if h:
                n += bool(K.TerminateProcess(h, 1))
                K.CloseHandle(h)
        else:
            try:
                os.kill(p, signal.SIGKILL)
                n += 1
            except OSError:
                pass
    return n


def _alive_since(pid: int, f: Path) -> int:
    """Номер процесса из файла — только если это тот самый процесс: Windows отдаёт номера закрытых программ новым.
    Свой процесс родился раньше, чем записал о себе файл."""
    if not pid or not IS_WIN:
        return pid
    born = usage(pid)[2]
    return pid if born and born - 11644473600 <= f.stat().st_mtime + 2 else 0


def _tray_pid() -> int:
    f = BASE / "runtime" / "tray.pid"
    try:
        return _alive_since(int(f.read_text()), f)
    except (OSError, ValueError):
        return 0


def label(pid: int, text: str):
    S["labels"][pid] = text
    _remember(pid, text)


NAMES = (("yt_dlp", "Скачивание видео"), ("yt-dlp", "Скачивание видео"), ("stream.py", "Нарезка трансляции"), ("ffmpeg", "Обработка видео"), ("blender", "3D-рендер"), ("unreal", "Unreal Engine"),
         ("whisper", "Расшифровка речи"), ("claude", "ИИ: Claude"), ("codex", "ИИ: ChatGPT"), ("gemini", "ИИ: Gemini"), ("qwen", "ИИ: Qwen"), ("tts", "Озвучка"),
         ("pip", "Установка со склада"), ("npm", "Установка со склада"), ("chrome", "Браузер для публикации"), ("playwright", "Браузер для публикации"), ("runner.py", "Сотрудник цеха"),
         ("youtube", "Публикация в YouTube"), ("tiktok", "Публикация в TikTok"), ("insta", "Публикация в Instagram"), ("facebook", "Публикация в Facebook"), ("node", "Рендер"))


def guess(cmd: str) -> str:
    c = cmd.lower()
    return next((n for k, n in NAMES if k in c), "Задача офиса")


# ----------------------------------------------------------------- измерения
def _ft(x) -> int:
    return (x.dwHighDateTime << 32) | x.dwLowDateTime


def snap(want=None) -> dict:
    """Процессы ПК: pid → {pp, exe}; для нужных — ещё время процессора (сек) и память (байт)."""
    out = {}
    if IS_WIN:
        h = K.CreateToolhelp32Snapshot(2, 0)
        e = _PE()
        e.dwSize = ctypes.sizeof(_PE)
        ok = K.Process32FirstW(h, ctypes.byref(e))
        while ok:
            out[int(e.pid)] = {"pp": int(e.ppid), "exe": e.exe}
            ok = K.Process32NextW(h, ctypes.byref(e))
        K.CloseHandle(h)
        return out
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                s = open(f"/proc/{d}/stat").read()
                r = s[s.rindex(")") + 2:].split()
                out[int(d)] = {"pp": int(r[1]), "exe": s[s.index("(") + 1:s.rindex(")")]}
            except (OSError, ValueError):
                pass
    return out


def usage(pid: int) -> tuple[float, int, float]:
    """(секунды процессора, байты памяти, время создания). Процесса нет — (0, 0, 0)."""
    if IS_WIN:
        h = _open(pid, 0x1000 | 0x0010) or _open(pid, 0x1000)
        if not h:
            return 0.0, 0, 0.0
        try:
            c, x, k, u = (wt.FILETIME() for _ in range(4))
            K.GetProcessTimes(h, *(ctypes.byref(y) for y in (c, x, k, u)))
            m = _Mem()
            m.cb = ctypes.sizeof(m)
            K.K32GetProcessMemoryInfo(h, ctypes.byref(m), m.cb)
            return (_ft(k) + _ft(u)) / 1e7, int(m.ws), _ft(c) / 1e7
        finally:
            K.CloseHandle(h)
    try:
        s = open(f"/proc/{pid}/stat").read()
        r = s[s.rindex(")") + 2:].split()
        return (int(r[11]) + int(r[12])) / os.sysconf("SC_CLK_TCK"), int(r[21]) * os.sysconf("SC_PAGE_SIZE"), float(r[19])
    except (OSError, ValueError, IndexError):
        return 0.0, 0, 0.0


def _sys_cpu() -> tuple[float, float]:
    """(занято, всего) в секундах процессора."""
    if IS_WIN:
        i, k, u = (wt.FILETIME() for _ in range(3))
        K.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        t = (_ft(k) + _ft(u)) / 1e7
        return t - _ft(i) / 1e7, t
    r = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
    return (sum(r) - r[3] - r[4]) / 100, sum(r) / 100


def memory() -> tuple[int, int]:
    """(всего, свободно) байт."""
    if IS_WIN:
        m = _MS()
        m.len = ctypes.sizeof(m)
        K.GlobalMemoryStatusEx(ctypes.byref(m))
        return int(m.total), int(m.avail)
    d = {x.split(":")[0]: int(x.split()[1]) * 1024 for x in open("/proc/meminfo") if x.split()[1].isdigit()}
    return d.get("MemTotal", 0), d.get("MemAvailable", 0)


def _net_bytes() -> tuple[int, int]:
    """Счётчики всего ПК: (скачано, отдано). Виртуальные и петлевые интерфейсы не считаем."""
    if not IS_WIN:
        a = b = 0
        for x in open("/proc/net/dev").read().splitlines()[2:]:
            n, r = x.split(":")
            if n.strip() != "lo":
                a, b = a + int(r.split()[0]), b + int(r.split()[8])
        return a, b
    if "ip" not in S:
        S["ip"] = ctypes.WinDLL("iphlpapi")
    p = ctypes.c_void_p()
    if S["ip"].GetIfTable2(ctypes.byref(p)):
        return 0, 0
    try:                                                  # MIB_IF_ROW2 — 1352 байта; смещения из netioapi.h
        n, got = ctypes.c_ulong.from_address(p.value).value, {}
        for i in range(n):
            r = p.value + 8 + i * 1352
            typ, oper = ctypes.c_ulong.from_address(r + 1128).value, ctypes.c_int.from_address(r + 1156).value
            hw = ctypes.c_ubyte.from_address(r + 1152).value & 1
            if oper == 1 and typ in (6, 71, 243, 244) and hw:
                k = ctypes.string_at(r + 1060, min(32, ctypes.c_ulong.from_address(r + 1056).value)) or i
                x, y = got.get(k, (0, 0))                 # один адаптер бывает виден дважды (быстрый путь виртуальной сети) — берём его один раз
                got[k] = max(x, U64.from_address(r + 1208).value), max(y, U64.from_address(r + 1280).value)
        return sum(x[0] for x in got.values()), sum(x[1] for x in got.values())
    finally:
        S["ip"].FreeMibTable(p)


class Gpu:
    """Загрузка видеокарты по процессам — те же счётчики, что в диспетчере задач (любая видеокарта: NVIDIA, AMD, Intel)."""
    def __init__(self):
        self.q = self.c = None
        if not IS_WIN:
            return
        self.d = d = ctypes.WinDLL("pdh")
        q, c = wt.HANDLE(), wt.HANDLE()
        if d.PdhOpenQueryW(None, 0, ctypes.byref(q)) == 0 and d.PdhAddEnglishCounterW(q, "\\GPU Engine(*)\\Utilization Percentage", 0, ctypes.byref(c)) == 0:
            self.q, self.c = q, c
            d.PdhCollectQueryData(q)

    def read(self) -> dict:
        """{pid: {движок: %}}"""
        if not self.q:
            return {}

        class V(ctypes.Structure):
            _fields_ = [("name", wt.LPWSTR), ("st", wt.DWORD), ("val", ctypes.c_double)]
        if self.d.PdhCollectQueryData(self.q):
            return {}
        n, cnt = wt.DWORD(0), wt.DWORD(0)
        self.d.PdhGetFormattedCounterArrayW(self.c, 0x200, ctypes.byref(n), ctypes.byref(cnt), None)
        if not n.value:
            return {}
        buf = ctypes.create_string_buffer(n.value)
        if self.d.PdhGetFormattedCounterArrayW(self.c, 0x200, ctypes.byref(n), ctypes.byref(cnt), buf):
            return {}
        out = {}
        for v in (V * cnt.value).from_buffer(buf):
            m = re.match(r"pid_(\d+)_(luid.*)", v.name or "")
            if m and v.val > 0.05:
                out.setdefault(int(m[1]), {})[m[2]] = v.val
        return out


def tree(roots, ps: dict) -> set:
    """Все потомки процессов."""
    kids, out, st = {}, set(), [r for r in roots if r in ps]
    for p, x in ps.items():
        kids.setdefault(x["pp"], []).append(p)
    while st:
        p = st.pop()
        if p not in out:
            out.add(p)
            st += kids.get(p, [])
    return out


def _window_pids(ps: dict) -> set:
    try:
        f = BASE / "runtime" / "window.json"
        w = _alive_since(int(json.loads(f.read_text(encoding="utf-8")).get("pid") or 0), f)
        return tree([w], ps) - {os.getpid()} if w else set()
    except Exception:
        return set()


OURS = ("conhost.exe", "ai-office.exe", "msedgewebview2.exe")      # окно и служебное: лимиты их не касаются


def _path(pid: int, x: dict) -> str:
    """Откуда запущена программа. Путь не меняется — спрашиваем один раз."""
    c, k = S.setdefault("paths", {}), (pid, x["pp"], x["exe"])
    if k not in c:
        if len(c) > 3000:
            c.clear()
        c[k] = ""
        h = _open(pid, 0x1000)
        if h:
            b, n = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
            if K.QueryFullProcessImageNameW(h, 0, b, ctypes.byref(n)):
                c[k] = b.value
            K.CloseHandle(h)
    return c[k]


def _is_unreal(exe: str) -> bool:
    return exe.lower().startswith(("unrealeditor", "ue4editor"))


def _cmd(pid: int) -> str:
    """Командная строка чужого процесса ('' — не дали прочитать)."""
    h = _open(pid, 0x1000)
    if not h:
        return ""
    try:
        b, n = ctypes.create_string_buffer(70000), wt.ULONG(0)
        if NT.NtQueryInformationProcess(h, 60, b, len(b), ctypes.byref(n)):
            return ""
        size = ctypes.c_ushort.from_buffer(b).value              # UNICODE_STRING: длина в байтах, указатель, дальше сам текст
        at = UP.from_buffer(b, ctypes.sizeof(UP)).value
        return ctypes.string_at(at, size).decode("utf-16-le", "replace") if at and size else ""
    finally:
        K.CloseHandle(h)


def _for_office(pid: int, x: dict) -> bool:
    """Unreal с ключом -AIOffice работает на офис. Строка не меняется — читаем один раз."""
    c, k = S.setdefault("cmds", {}), (pid, x["pp"], x["exe"], usage(pid)[2])
    if k not in c:
        if len(c) > 200:
            c.clear()
        c[k] = bool(re.search(r"(^|\s)-AIOffice(\s|$)", _cmd(pid), re.I))
    return c[k]


def _soft(lost: set):
    """Кого Windows не пустила в группу (сидит в чужой), тем лимит процессора — числом ядер."""
    c, done = eff()["cpu"], S.setdefault("soft", {})
    n = max(1, round(NCPU * c / 100))
    for p in set(done) - lost:
        del done[p]
    if not IS_WIN or NCPU > 64:
        return
    for p in lost:
        if done.get(p) != n:
            h = _open(p, 0x0200 | 0x1000)
            if h:
                K.SetProcessAffinityMask(h, (1 << n) - 1)
                K.CloseHandle(h)
            done[p] = n


def _strays(ps: dict, skip: set) -> set:
    """Свои процессы вне группы: потомки того, что запустил офис, и программы из папки офиса (Blender со склада и другие).
    Python из папки офиса сам по себе не признак: на нём работают и окно, и значок у часов, и переезд офиса."""
    out, kids = set(), {}
    for p, x in ps.items():
        kids.setdefault(x["pp"], []).append(p)
    st = [(p, c) for p, (c, _n) in _roots().items() if p in ps]
    if IS_WIN:
        base = str(BASE).lower().rstrip("\\") + "\\"
        for p, x in ps.items():
            e = x["exe"].lower()
            if p not in skip and _is_unreal(e) and _for_office(p, x):
                st.append((p, usage(p)[2]))
            elif p not in skip and not e.startswith(("python", "cloudflared")) and e not in OURS and e.split(".")[0] not in TINY \
                    and (w := _path(p, x)).lower().startswith(base) and not re.search(r"setup|unins", w[len(base):], re.I):      # установщик запускает новый офис: ему в группу нельзя
                st.append((p, usage(p)[2]))
    while st:
        p, c = st.pop()
        if p in out:
            continue
        out.add(p)
        st += [(k, u) for k in kids.get(p, []) if k not in out and (u := usage(k)[2]) >= c]      # младше родителя — не потомок, а чужой с тем же номером
    return {p for p in out - skip if not ps[p]["exe"].lower().startswith("cloudflared")}


def sample(force: bool = False) -> dict:
    """Свежие цифры (не чаще раза в 1,5 с)."""
    with _lock:
        t = time.time()
        if not force and t - S["at"] < 1.5:
            return S["now"]
        ps, me = snap(), os.getpid()
        jp = job_pids()
        win = _window_pids(ps) - jp
        kids = tree([me], ps)
        out = {p for p in kids if ps[p]["exe"].lower().startswith("cloudflared")}
        if IS_WIN:                                           # родился внук раньше, чем процесс попал в группу, — добираем
            for p in kids - jp - {me} - win - out:
                x = ps[p]["exe"].lower()
                if x.split(".")[0] not in TINY and x not in OURS and x != "pythonw.exe":
                    adopt(p)
        else:
            jp |= tree(jp, ps)
            S["lin"] = set(jp)
        lost = _strays(ps, jp | {me} | win | out)
        tried = S.setdefault("tried", {})
        for p in lost:                                       # вернуть в группу; не вышло (сидит в прежней) — всё равно считаем своим
            if tried.get(p) != ps[p]["exe"]:
                tried[p] = ps[p]["exe"]
                adopt(p)
        for p in set(tried) - set(ps):
            del tried[p]
        _soft(lost - job_pids() if lost else lost)
        jp = jp | lost
        mine = jp | {me} | win | out
        prev, cur, per = S["prev"], {}, {}
        dt = max(0.001, t - prev.get("t", t - 1))
        for p in mine:
            c, m, cr = usage(p)
            cur[p] = (c, cr)
            o = prev.get("p", {}).get(p)
            per[p] = [max(0.0, (c - o[0]) / dt / NCPU * 100) if o and o[1] == cr else 0.0, m, 0.0]
        busy, tot = _sys_cpu()
        cpu_pc = 100 * (busy - prev["sys"][0]) / max(0.001, tot - prev["sys"][1]) if "sys" in prev else 0.0
        dn, up = _net_bytes()
        nd = [max(0.0, (a - b) * 8 / 1e6 / dt) if b else 0.0 for a, b in zip((dn, up), prev.get("net", (0, 0)))]
        eng, off = {}, {}
        if "gpu" not in S:
            try:
                S["gpu"] = Gpu()
            except Exception:
                S["gpu"] = None
        for p, e in (S["gpu"].read() if S["gpu"] else {}).items():
            for k, v in e.items():
                eng[k] = eng.get(k, 0) + v
                if p in per:
                    off[k] = off.get(k, 0) + v
                    per[p][2] = max(per[p][2], v)
        total, avail = memory()
        S["prev"] = {"t": t, "p": cur, "sys": (busy, tot), "net": (dn, up)}
        S["per"], S["ps"], S["jobp"], S["winp"] = per, ps, jp, win
        S["now"] = {"cpu": round(min(100, sum(x[0] for x in per.values()))), "cpu_pc": round(max(0, min(100, cpu_pc))),
                    "ram": round(sum(x[1] for x in per.values()) / GB, 2), "ram_pc": round((total - avail) / GB, 2), "ram_all": round(total / GB, 2),
                    "gpu": round(min(100, max(off.values(), default=0))), "gpu_pc": round(min(100, max(eng.values(), default=0))),
                    "down": round(nd[0], 1), "up": round(nd[1], 1)}
        S["at"] = t
        if "sys" in prev:
            _debt(S["now"]["gpu"], dt)
        S["hist"].append([round(t), *(S["now"][k] for k in ("cpu", "cpu_pc", "ram", "ram_pc", "gpu", "gpu_pc", "down", "up"))])
        for k, v in (("down", nd[0]), ("up", nd[1])):          # лучшая скорость, которую офис видел, — основа совета по интернету
            pk = S["peak"].setdefault(k, _peak().get(k, 0))
            if "net" in prev and dt < 30 and v > pk * 1.1 and v > 1:
                S["peak"][k] = round(v, 1)
                _save(peak=S["peak"])
        return S["now"]


def _peak() -> dict:
    try:
        return json.loads(CONF.read_text(encoding="utf-8")).get("peak") or {}
    except Exception:
        return {}


# ----------------------------------------------------------------- что стоит в этом ПК и что посоветовать
def hw() -> dict:
    if "hw" in S:
        return S["hw"]
    name, gpus, lap = "", [], False
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                name = str(winreg.QueryValueEx(k, "ProcessorNameString")[0])
        except OSError:
            pass
        for i in range(8):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\%04d" % i) as k:
                    n = str(winreg.QueryValueEx(k, "DriverDesc")[0])
                    try:
                        v = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")[0]
                        v = int.from_bytes(v, "little") if isinstance(v, bytes) else int(v)
                    except (OSError, ValueError):
                        v = 0
                    if not re.search(r"basic|remote|virtual|parsec|mirror|hyper-v", n, re.I):
                        gpus.append((v, n))
            except OSError:
                pass
        p = _Pow()
        lap = bool(K.GetSystemPowerStatus(ctypes.byref(p))) and p.bat not in (128, 255)
    else:
        try:
            name = next(x.split(":")[1] for x in open("/proc/cpuinfo") if x.startswith("model name"))
        except (OSError, StopIteration):
            pass
    g = max(gpus, default=(0, ""))
    try:
        nv = O["gpu"]() or {}
        if nv.get("nvidia"):
            g = (int(nv.get("vram_gb", 0) * GB), nv.get("name") or g[1])
    except Exception:
        pass
    name = re.sub(r"\((R|TM|tm|C)\)|\bCPU\b|\s@.*|with Radeon.*|\d+-Core Processor|Processor", "", name)
    S["hw"] = {"cpu": re.sub(r"\s+", " ", name).strip(), "threads": NCPU, "ram": round(memory()[0] / GB), "gpu": g[1], "vram": round(g[0] / GB), "laptop": lap}
    return S["hw"]


def weak() -> bool:
    h = hw()
    return h["ram"] <= 8 or h["threads"] <= 4


def rec() -> dict:
    """Совет для этого ПК: значения и почему именно такие."""
    h, pk = hw(), S["peak"] or _peak()
    T, n = max(2, h["ram"]), h["threads"]
    ram = max(2, round(T - min(max(4, T * 0.35), T - 2)))
    cpu = (60 if n <= 4 else 70 if n <= 8 else 80 if n <= 12 else 85) - (10 if h["laptop"] else 0)
    gpu = 100 if not h["gpu"] else (50 if h["vram"] < 4 else 70 if h["vram"] < 8 else 85) - (10 if h["laptop"] else 0)
    nice = lambda v: round(v) if v >= 10 else round(v * 2) / 2                                                                                                  # noqa: E731
    up = max(1, nice(pk["up"] * 0.7)) if pk.get("up", 0) >= 2 else 0
    down = max(5, nice(pk["down"] * 0.8)) if pk.get("down", 0) >= 10 else 0
    lap = " У ноутбука оставлен запас, чтобы он меньше грелся." if h["laptop"] else ""
    return {"ram": ram, "cpu": cpu, "gpu": gpu, "down": down, "up": up, "parallel": 1 if ram < 8 or n <= 8 else 2 if ram < 20 or n <= 16 else 3, "why": {
        "ram": f"На ПК {T} ГБ. Офису {ram} ГБ, остальные {T - ram} ГБ останутся Windows, браузеру и твоим программам." + (" Этого хватит на один ролик за раз." if ram < 8 else ""),
        "cpu": f"Потоков у процессора: {n}. При {cpu}% Windows и другие программы не подтормаживают." + lap,
        "gpu": (f"{h['gpu']}{', ' + str(h['vram']) + ' ГБ' if h['vram'] else ''}: {gpu}% хватает для быстрого рендера, а экран остаётся плавным." + lap) if h["gpu"] else
        "Отдельной видеокарты не видно — офис считает на процессоре.",
        "down": f"Лучшая скорость, которую видел офис: {nice(pk['down'])} Мбит/с. Пятую часть лучше оставить видео и играм." if down else
        "Скорость скачивания ещё не измерена: появится сама, когда офис что-нибудь скачает. Пока ограничение не нужно.",
        "up": f"Лучшая скорость отдачи: {nice(pk['up'])} Мбит/с. Если отдать её всю, начнут лагать звонки и игры." if up else
        "Скорость отдачи ещё не измерена: появится после первой публикации. Если во время публикаций лагают звонки, поставь 5 Мбит/с."}}


PRESETS = {"quiet": "Тихо", "normal": "Обычно", "full": "На полную", "own": "Своё"}


def preset(m: str) -> dict:
    r, h = rec(), hw()
    if m == "quiet":
        return {"ram": max(2, round(r["ram"] * 0.6)), "hard": 0, "cpu": 35, "gpu": 30 if h["gpu"] else 100, "down": min(r["down"] or 20, 20), "up": min(r["up"] or 5, 5)}
    if m == "normal":
        return {"ram": r["ram"], "hard": 0, "cpu": r["cpu"], "gpu": r["gpu"], "down": r["down"], "up": r["up"]}
    return {k: DEF[k] for k in ("ram", "hard", "cpu", "gpu", "down", "up")}


def put(d: dict) -> str:
    """Изменить настройку со страницы. Свои значения проверяем и держим в разумных границах."""
    c, T = conf(), max(2, hw()["ram"])
    if d.get("mode") in ("quiet", "normal", "full"):
        _save(mode=d["mode"], **preset(d["mode"]))
        apply()
        return {"quiet": "Режим «Тихо»: офис работает медленнее, но почти незаметно", "normal": "Режим «Обычно»: ограничения под твой ПК", "full": "Режим «На полную»: без ограничений"}[d["mode"]]
    new = {}
    try:
        for k, lo, hi in (("ram", 2, T), ("cpu", 10, 100), ("gpu", 0, 100), ("down", 1, 10000), ("up", 0.5, 10000)):
            if k in d:
                v = float(d[k] or 0)
                off = k in ("ram", "down", "up") and v <= 0
                v = 0 if off else max(lo, min(hi, v))
                new[k] = 0 if k == "ram" and v >= T else round(v, 1) if v % 1 else int(v)
    except (TypeError, ValueError):
        return "Нужно число"
    for k in ("hard", "game"):
        if k in d:
            new[k] = 1 if d[k] in (1, True, "1") else 0
    if not new:
        return "Нечего менять"
    if set(new) - {"game"}:
        new["mode"] = "own"
        if new.get("ram", c["ram"]) == 0:
            new["hard"] = 0
    _save(**new)
    apply()
    return "Сохранено — уже действует"


# ----------------------------------------------------------------- можно ли начинать новый этап
NEED = 1.5                                                     # ГБ — столько обычно просит ещё один этап


def hold(working: int) -> str:
    """Почему новый этап пока не начинаем ('' — можно). Когда ничего не идёт, один этап начинается всегда: иначе офис встал бы навсегда."""
    if S["game"]:
        return "Идёт игра — новые этапы начнутся после неё"
    c = conf()
    if not c["ram"] or not working:
        return ""
    r = sample().get("ram", 0)
    return f"Занято {r:.1f} из {c['ram']} ГБ, выделенных офису, — следующий этап начнётся, когда память освободится" if r + NEED > c["ram"] else ""


def crash_hint() -> str:
    """Этап упал при жёстком ограничении памяти? Подсказываем настоящую причину."""
    c = conf()
    if not (IS_WIN and c["ram"] and c["hard"] and job()):
        return ""
    x = _Ext()
    if K.QueryInformationJobObject(job(), 9, ctypes.byref(x), ctypes.sizeof(x), None) and x.JobMemoryLimit and x.PeakJob >= x.JobMemoryLimit * 0.97:
        return f"Этапу не хватило памяти: офису выделено {c['ram']} ГБ и включено жёсткое ограничение. Увеличь лимит или выключи «Жёстко» в «Нагрузка ПК»."
    return ""


# ----------------------------------------------------------------- охранник: память, видеокарта, игра
def _freeze(pids, on: bool):
    for p in pids:
        if IS_WIN:
            h = _open(p, 0x0800)
            if h:
                (NT.NtSuspendProcess if on else NT.NtResumeProcess)(h)
                K.CloseHandle(h)
        else:
            try:
                os.kill(p, signal.SIGSTOP if on else signal.SIGCONT)
            except OSError:
                pass


SUSP = BASE / "runtime" / "paused.json"                        # кого поставили на паузу: если офис погаснет в этот миг, следующий запуск их разбудит


def rescue():
    try:
        for p, cr in json.loads(SUSP.read_text(encoding="utf-8")):
            if usage(p)[2] == cr:
                _freeze([p], False)
        SUSP.unlink()
    except (OSError, ValueError):
        pass


REST = 20.0                                                    # самая длинная пауза, сек
DEBT = 150.0                                                   # сколько можно перебрать сверх лимита до паузы: «проценты × секунды»


def pause(pids: list, sec: float, more=None):
    """more() — кого ещё поставить на паузу по ходу дела; вернёт None — пора продолжать."""
    if not pids or sec <= 0:
        return
    held = []

    def hold_(new) -> bool:
        try:
            SUSP.parent.mkdir(exist_ok=True)
            SUSP.write_text(json.dumps([[p, usage(p)[2]] for p in held + new]), encoding="utf-8")
        except OSError:
            return False                                     # не смогли записать, кого будить, — паузу не делаем
        held.extend(new)
        _freeze(new, True)
        return True
    try:
        end = time.time() + min(sec, REST)
        ok = hold_(list(pids))
        while ok and (left := end - time.time()) > 0:
            time.sleep(min(left, 0.5) if more else left)
            if more:
                m = more()
                if m is None:
                    break
                if new := [p for p in m if p not in held]:
                    hold_(new)
    finally:
        _freeze(held, False)
        SUSP.unlink(missing_ok=True)


def _debt(used: float, dt: float):
    """Перебор видеокарты сверх лимита копится, недобор его гасит. Долю времени заранее не угадать: на паузе видеокарта ещё секунду-две
    досчитывает то, что ей уже отдали, поэтому считаем по факту. Запас за простой ограничен, чтобы потом не работать подолгу без пауз."""
    lim = eff()["gpu"]
    S["debt"] = max(-DEBT, min(DEBT * 4, S["debt"] + (used - lim) * min(dt, 5))) if 0 < lim < 100 else 0.0


NO_PAUSE = ("chrome.exe", "msedge.exe", "msedgewebview2.exe", "cloudflared.exe")                 # публикации и браузеры — без пауз


def _gpu_tasks() -> list:
    """Свои задачи, которые занимали видеокарту в последние полминуты: между кадрами рендер на миг её отпускает."""
    t, on, jp = time.time(), S.setdefault("gpu_on", {}), S.get("jobp") or set()
    for p in jp:
        if S["per"].get(p, [0, 0, 0])[2] > 3:
            on[p] = t
    for p in [p for p, a in on.items() if t - a > 30 or p not in jp]:
        del on[p]
    return [p for p in on if S["ps"].get(p, {}).get("exe", "").lower() not in NO_PAUSE]


def guard(tick: int):
    """Раз в секунду, пока есть что ограничивать."""
    c = eff()
    if c["game"] or S["game"]:
        if tick % 3 == 0:
            _game(c)
    n = sample()
    if 0 < c["gpu"] < 100 and S.get("jobp"):
        busy = _gpu_tasks()
        if S["debt"] > DEBT:
            pause(busy, REST, lambda: _gpu_tasks() if sample() and S["debt"] > 0 else None)
    else:
        S["debt"] = 0.0
    if c["ram"] and n["ram"] > c["ram"]:
        S["over"] = S["over"] or time.time()
        trim(n["ram"] - c["ram"])
    else:
        S["over"] = 0.0


def trim(extra_gb: float):
    """Вытеснить лишнее из оперативной памяти, начиная с самых крупных процессов (каждый — не чаще раза в 20 с)."""
    left = extra_gb * GB
    for p in sorted(S.get("jobp") or [], key=lambda p: -S["per"].get(p, [0, 0, 0])[1]):
        if left <= 0:
            break
        if time.time() - S["trim"].get(p, 0) < 20:
            continue
        S["trim"][p] = time.time()
        left -= S["per"].get(p, [0, 0, 0])[1] * 0.5
        if IS_WIN:
            h = _open(p, 0x0100 | 0x1000)
            if h:
                K.K32EmptyWorkingSet(h)
                K.CloseHandle(h)


PLAYERS = re.compile(r"chrome|msedge|firefox|opera|browser|vlc|mpc|potplayer|movies|video\.ui|powerpnt|launcher|python|ai-office|webview", re.I)


def _is_game() -> bool:
    if not IS_WIN:
        return bool(S.get("fake_game"))
    st = ctypes.c_int(0)
    if ctypes.WinDLL("shell32").SHQueryUserNotificationState(ctypes.byref(st)):
        return False
    if st.value == 3:                                          # игра в полноэкранном Direct3D
        return True
    if st.value != 2:
        return False
    u = ctypes.WinDLL("user32")                                # окно на весь экран: игра «без рамки» — если это не видео и не браузер, а видеокарта занята
    u.GetForegroundWindow.restype = wt.HWND
    pid = wt.DWORD(0)
    u.GetWindowThreadProcessId(wt.HWND(u.GetForegroundWindow()), ctypes.byref(pid))
    if pid.value in (S.get("jobp") or ()):                      # своё окно на весь экран (Unreal, Blender) — не игра
        return False
    return not PLAYERS.search(S.get("ps", {}).get(pid.value, {}).get("exe", "explorer browser")) and S["now"].get("gpu_pc", 0) - S["now"].get("gpu", 0) > 30


def _game(c: dict):
    g = bool(conf()["game"]) and _is_game()
    S["game_n"] = min(3, S["game_n"] + 1) if g else max(0, S["game_n"] - 1)      # два замера подряд: сворачивание игры не дёргает лимиты
    on = S["game_n"] >= 2 if not S["game"] else S["game_n"] > 0
    if on != S["game"]:
        S["game"] = on
        apply()
        O["log"]("Нагрузка ПК: идёт игра — офис притих" if on else "Нагрузка ПК: игра закончилась — обычный режим")


def busy_guard() -> bool:
    c = conf()
    return bool(c["game"] or c["ram"] or c["gpu"] < 100 or S["game"])


def _known():
    """Этапы и каналы, которые работали ещё до запуска офиса: вернуть их в учёт."""
    for p, name in (O["names"]() or {}).items():
        adopt(p, name, True)


def loop():
    n = 0
    try:
        _known()
    except Exception as e:
        S["err"]["known"] = str(e)[:200]
    while True:
        n += 1
        try:
            if busy_guard():
                guard(n)
                time.sleep(1)
            else:
                sample(True)                                   # редкий обход: внуки попадают в группу с пониженным приоритетом
                time.sleep(15)
        except Exception as e:
            S["err"]["loop"] = str(e)[:200]
            time.sleep(10)


def start():
    rescue()
    install()
    apply()
    threading.Thread(target=loop, daemon=True, name="pcload").start()


# ----------------------------------------------------------------- страница
def who() -> list[dict]:
    """Что сейчас нагружает ПК: понятные имена, крупные — сверху."""
    per, ps, jp = S.get("per") or {}, S.get("ps") or {}, S.get("jobp") or set()
    names = {**{p: n for p, (_c, n) in _roots().items() if n}, **S["labels"], **(O["names"]() or {})}
    rows = {}

    def add(n, p):
        r = rows.setdefault(n, [0.0, 0, 0.0])
        for i in (0, 1):
            r[i] += per[p][i]
        r[2] = max(r[2], per[p][2])
    for p in per:
        if p in jp:
            q, name, seen = p, "", set()
            while q and q in ps and q not in seen and q != os.getpid():          # имя даёт самый верхний известный предок: «Цех · Монтаж», а не «ffmpeg»
                seen.add(q)
                name = names.get(q) or name
                if _is_unreal(ps[q]["exe"]):                                     # Unreal со своими помощниками — отдельной строкой
                    name = "Unreal Engine"
                    break
                q = ps[q]["pp"]
            add(name or guess(ps.get(p, {}).get("exe", "")), p)
        else:
            add("Окно офиса" if p in (S.get("winp") or ()) else "Связь с телефоном" if ps.get(p, {}).get("exe", "").lower().startswith("cloudflared") else "Сам офис", p)
    out = [{"name": n, "cpu": round(v[0], 1), "ram": round(v[1] / GB, 2), "gpu": round(v[2])} for n, v in rows.items()]
    return sorted(out, key=lambda x: -(x["cpu"] + x["ram"] * 8 + x["gpu"]))[:12]


def view() -> dict:
    n = dict(sample())
    c = conf()
    note = ""
    if S["game"]:
        note = "Идёт игра: офис временно взял меньше ресурсов, новые этапы начнутся после неё."
    elif S["over"] and time.time() - S["over"] > 20:
        note = f"Офис занимает {n.get('ram', 0):.1f} ГБ при лимите {c['ram']} ГБ. Новые этапы ждут, лишнее уходит из оперативной памяти — ролик делается медленнее."
    return {"pc": hw(), "lim": c, "eff": eff(), "rec": rec(), "now": n, "hist": list(S["hist"])[-60:], "who": who(), "game": S["game"], "note": note, "weak": weak(),
            "ok": {"cpu": not S["err"].get("set15"), "up": not S["err"].get("set32")}, "win": IS_WIN}
