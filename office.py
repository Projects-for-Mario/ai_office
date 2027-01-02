"""
ИИ-офис — пульт управления агентами (Рехаб, СМЕХОТЕРАПИЯ и будущие).

  python office.py          запустить офис: откроется http://localhost:8765 + Telegram-бот (если задан токен)

Что умеет:
  • показывает каждого агента «за столом»: чем занят сейчас, сколько вышло сегодня, запас, ошибки;
  • запуск / остановка / перезапуск агентов, разовые команды (анализ, идеи, подборка, перемонтаж…);
  • готовые ролики: посмотреть и удалить ДО публикации;
  • окна публикаций и лимиты — без открытия settings.txt (ключи и пароли офис не показывает и не трогает);
  • доска задач;
  • Telegram-бот: уведомления о публикациях и ошибках + управление командами с телефона.

Работает только на этом ПК (адрес 127.0.0.1) — снаружи к офису доступа нет.
Телефон (по желанию, выключено по умолчанию) ходит не сюда, а на отдельный сервер phone_link.py: только цеха, только привязанные телефоны.
Только стандартный Python, ничего ставить не нужно.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zlib
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

import pcload  # noqa: E402  — ограничения нагрузки и учёт процессов
import presence  # noqa: E402  — статус в Discord
import secure  # noqa: E402  — шифрование секретов (Windows DPAPI)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
PORT = 8765
try:     # второй офис на том же ПК (например, тестовый) — свой порт: OFFICE_PORT=8766 в его settings.txt
    _m = re.search(r"(?m)^\s*OFFICE_PORT\s*=\s*(\d{4,5})", (Path(__file__).resolve().parent / "settings.txt").read_text(encoding="utf-8-sig", errors="replace"))
    PORT = int(_m.group(1)) if _m else PORT
except Exception:
    pass
AGENTS_FILE = BASE / "agents.json"
SETTINGS = BASE / "settings.txt"
IS_WIN = os.name == "nt"

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def log(msg: str):
    line = f"{dt.datetime.now():%d.%m %H:%M:%S}  {msg}"
    print(line, flush=True)
    try:
        with open(BASE / "office.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def read_settings(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip()
                out[k.strip()] = secure.dec(v) if v.startswith(secure.PREFIX) else v
    return out


# ключи, которые офис хранит зашифрованными (DPAPI): токены, пароли, API-ключи
SECRET_STORE_RE = re.compile(r"TOKEN|PASS|SECRET|HASH|SESSION|API_ID|(^|_)KEY$|API_KEY", re.I)


def encrypt_office_secrets() -> int:
    """Один раз при запуске: открытые секреты в settings.txt офиса → зашифрованные (dpapi:…). Агентские файлы не трогаем."""
    if not SETTINGS.exists() or not secure.IS_WIN:
        return 0
    lines, n = SETTINGS.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 0
    for i, line in enumerate(lines):
        st = line.strip()
        if st and not st.startswith("#") and "=" in st:
            k, v = st.split("=", 1)
            k, v = k.strip(), v.strip()
            if v and SECRET_STORE_RE.search(k) and not v.startswith(secure.PREFIX):
                lines[i] = f"{k}={secure.enc(v)}"
                n += 1
    if n:
        SETTINGS.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return n


SECRET_RE = re.compile(r"PASS|KEY|HASH|TOKEN|SESSION|SECRET|PHONE|API_ID", re.I)

# ---------------------------------------------------------------- агенты

DEFAULT_AGENTS = [
    {"id": "rehab", "name": "Рехаб", "type": "rehab", "folder": str(BASE / "agents" / "rehab"),
     "script": "agent.py", "args": ["--new-only"], "log": r"data\agent.log", "db": r"data\state.db",
     "instagram": "rehab_centr_live", "color": "#6c5ce7",
     "commands": {"Анализ канала": ["--analyze"], "Статус": ["--status"], "Перемонтаж готовых": ["--remake"]}},
    {"id": "comedy", "name": "СМЕХОТЕРАПИЯ", "type": "comedy", "folder": str(BASE / "agents" / "comedy"),
     "script": "comedy.py", "args": [], "log": r"data\comedy.log", "db": r"data\state.db",
     "instagram": "smehterapiya", "color": "#00b894",
     "commands": {"Анализ канала": ["--analyze"], "Идеи для съёмки": ["--ideas"], "Собрать Топ-5": ["--compilation"],
                  "Найти ролики": ["--find"], "Перемонтаж готовых": ["--remake"], "Переписать подписи": ["--recaption"],
                  "Статус": ["--status"]}},
]

# Кто «сидит» в отделе агента и по каким строкам лога понять, кто сейчас работает
ROLES = {
    "comedy": [("Разведчик", r"Поиск на YouTube|ищу|тренд"), ("Монтажёр", r"готовлю|монтирую|подборк|✔ готово"),
               ("Публикатор", r"публикую|✅|история|закрепил|TikTok"), ("Аналитик", r"📊|📈|⏳|анализ|💡")],
    "rehab": [("Разведчик", r"в очередь добавлено|Слежу за|канал"), ("Монтажёр", r"готовлю|кружок|обычное видео|✔ готово"),
              ("Публикатор", r"публикую|✅|закрепил"), ("Аналитик", r"📊|Итог|архив Instagram|анализ")],
}
DEFAULT_ROLES = [("Разведчик", r"поиск|найден"), ("Монтажёр", r"готов|монтаж"), ("Публикатор", r"публику|✅"),
                 ("Аналитик", r"📊|анализ")]


def changelog_for_users(cl: list[dict]) -> list[dict]:
    """Новости для пользователя: только новое и фиксы внутри офиса. Пункты с 'dev': true
    (сборка установщика, нумерация версий, распространение) и ставшие пустыми записи убираем."""
    out = []
    for e in cl:
        items = [it for it in e.get("items", []) if not it.get("dev")]
        if items or e.get("parts"):
            out.append(dict(e, items=items))
    return out


def changelog() -> list[dict]:
    try:
        return changelog_for_users(json.loads((BASE / "changelog.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return []


def load_agents() -> list[dict]:
    # стандартный список — только агенты, чьи папки реально есть (у владельца). У нового человека — пусто,
    # чтобы в его офисе никогда не всплывали чужие каналы.
    defaults = [a for a in DEFAULT_AGENTS if Path(a["folder"]).exists()]
    if not AGENTS_FILE.exists():
        AGENTS_FILE.write_text(json.dumps(defaults, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        return json.loads(AGENTS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log(f"agents.json не читается ({e}) — беру стандартный список")
        return defaults


def save_agents(agents: list[dict]):
    AGENTS_FILE.write_text(json.dumps(agents, ensure_ascii=False, indent=2), encoding="utf-8")


def agent_by_id(aid: str) -> dict | None:
    return next((a for a in load_agents() if a["id"] == aid), None)


def apath(a: dict, rel: str) -> Path:
    return Path(a["folder"]) / rel


def python_for(a: dict) -> str:
    if a.get("python") and Path(a["python"]).exists():
        return a["python"]
    for cand in (apath(a, r"venv\Scripts\python.exe"), apath(a, "venv/bin/python")):
        if cand.exists():
            return str(cand)
    return sys.executable


# ---------------------------------------------------------------- процессы

_proc_cache = {"t": 0.0, "list": []}


_proc_lock = threading.Lock()


def python_processes() -> list[dict]:
    """Все запущенные python-процессы с командной строкой.
    Опрос Windows (PowerShell + CIM) занимает несколько секунд, поэтому кнопки офиса его не ждут: список обновляется
    в фоне, а отдаётся последний готовый. Ждём только при первом запросе и сразу после запуска/остановки агента
    (тогда кэш сброшен: _proc_cache["t"] = 0) — чтобы не запустить агента второй раз."""
    age = time.time() - _proc_cache["t"]
    if _proc_cache["t"] == 0:
        with _proc_lock:          # всегда свежий опрос: фоновый мог начаться до запуска/остановки агента
            _proc_refresh()
        return _proc_cache["list"]
    if age > 3 and not _proc_cache.get("busy"):
        _proc_cache["busy"] = True

        def bg():
            try:
                with _proc_lock:
                    _proc_refresh()
            finally:
                _proc_cache["busy"] = False
        threading.Thread(target=bg, daemon=True).start()
    return _proc_cache["list"]


def _proc_refresh() -> list[dict]:
    out = []
    try:
        if IS_WIN:
            ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
                  "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                               timeout=45, creationflags=0x08000000)
            data = json.loads(r.stdout or "[]")
            if isinstance(data, dict):
                data = [data]
            out = [{"pid": d["ProcessId"], "cmd": d.get("CommandLine") or ""} for d in data]
        else:
            r = subprocess.run(["ps", "-eo", "pid,args"], capture_output=True, text=True, timeout=10)
            for line in r.stdout.splitlines()[1:]:
                pid, _, cmd = line.strip().partition(" ")
                if "python" in cmd:
                    out.append({"pid": int(pid), "cmd": cmd})
    except Exception as e:
        # ПК занят (монтаж) и список не получен — считаем, что всё как было: иначе офис решит, что агенты
        # выключились, и запустит их второй раз
        if time.time() - _proc_cache.get("warn", 0) > 600:
            _proc_cache["warn"] = time.time()
            log(f"не смог получить список процессов (ПК занят) — считаю, что агенты работают как раньше: {str(e)[:60]}")
        _proc_cache["t"] = time.time()
        return _proc_cache["list"]
    _proc_cache.update(t=time.time(), list=out)
    return out


def agent_pids(a: dict, main_only: bool = True) -> list[int]:
    """PID'ы агента: python-процесс, запущенный из его папки с его скриптом (основной режим — без разовых команд)."""
    folder = str(Path(a["folder"])).lower()
    script = a["script"].lower()
    pids = []
    for p in python_processes():
        c = p["cmd"].lower().replace("/", "\\") if IS_WIN else p["cmd"].lower()
        # «python comedy.py» из своей папки или полный путь к скрипту / venv агента
        if script not in c:
            continue
        if folder not in c and len([x for x in load_agents() if x["script"].lower() == script]) > 1:
            continue   # одинаковые имена скриптов у разных агентов — различаем только по папке
        one_off = any(arg.lower() in c for cmd in a.get("commands", {}).values() for arg in cmd)
        if main_only and one_off:
            continue
        pids.append(p["pid"])
    return pids


def agent_held(a: dict) -> bool:
    """Telegram-сессию агента сейчас держит сборка длинного ролика (флаг-файл виден всем копиям офиса)."""
    try:
        f = Path(a["folder"]) / "data" / "office_hold.flag"
        return f.exists() and time.time() - f.stat().st_mtime < 2 * 3600
    except Exception:
        return False


def ensure_wal(a: dict) -> None:
    """Переводим базу агента в режим WAL, пока агент не запущен (режим хранится в самом файле и остаётся навсегда).
    В WAL читатели и писатели — агент, офис, воркеры нарезки — не блокируют друг друга, и уходит «database is locked»."""
    try:
        p = apath(a, a.get("db", r"data\state.db"))
        if not os.path.exists(p):
            return
        con = sqlite3.connect(p, timeout=30)
        try:
            con.execute("PRAGMA busy_timeout=30000")
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def start_agent(a: dict, extra: list[str] | None = None) -> str:
    args = extra if extra is not None else a.get("args", [])
    if extra is None and agent_pids(a):
        return f"{a['name']}: уже работает"
    if MIGRATE["on"]:
        return f"{a['name']}: идёт переезд папок — запущу сам через минуту"
    if extra is None and agent_held(a):
        return f"{a['name']}: подожду — Telegram занят сборкой длинного ролика, запущу сразу после"
    if extra is None:
        ensure_wal(a)                       # база агента свободна (ещё не запущен) — фиксируем WAL один раз
    try:
        mode = read_settings(SETTINGS).get("AGENT_WINDOWS", "hidden").lower()
        if IS_WIN and extra is None and mode == "hidden":
            # без окна: всё, что агент пишет, и так идёт в его журнал (виден в офисе); падение — в office_stderr.log
            err = open(Path(a["folder"]) / "data" / "office_stderr.log", "ab")
            env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
            subprocess.Popen([python_for(a), a["script"], *args], cwd=a["folder"], env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                             creationflags=0x08000000)   # CREATE_NO_WINDOW
        elif IS_WIN:
            # отдельное окно (свёрнутое, если AGENT_WINDOWS=minimized); разовые команды — всегда в окне, там их отчёт
            title = f"{a['name']}" + (f" {' '.join(args)}" if extra is not None else "")
            si = None
            if extra is None and mode == "minimized":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = 7   # SW_SHOWMINNOACTIVE — свёрнуто в панель задач
            line = (f'cmd /s /k "chcp 65001 >nul & title {title} & "{python_for(a)}" {a["script"]} '
                    f'{" ".join(args)}"')
            subprocess.Popen(line, cwd=a["folder"], creationflags=0x00000010, startupinfo=si)   # CREATE_NEW_CONSOLE
        else:
            subprocess.Popen([python_for(a), a["script"], *args], cwd=a["folder"])
    except Exception as e:
        return f"{a['name']}: не запустился — {e}"
    _proc_cache["t"] = 0
    if extra is None:
        ometa(f"want:{a['id']}", "1")
    what = " ".join(args) or "основной режим"
    log(f"запущен {a['name']}: {what}")
    return f"{a['name']}: запущен ({what})"


# ---------------------------------------------------------------- разовые команды (без окон, результат — в офисе)

JOBS_DIR = BASE / "jobs"
JOBS_DIR.mkdir(exist_ok=True)
JOBS: dict[str, dict] = {}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def run_job(a: dict, name: str, on_done=None) -> dict:
    args = a.get("commands", {}).get(name)
    if not args:
        return {"error": "Нет такой команды"}
    if "--login" in args:   # тут нужно вводить коды — только в обычном окне
        return {"error": start_agent(a, args) + " — открылось окно, введи там код, если Instagram попросит"}
    for j in JOBS.values():
        if j["agent"] == a["id"] and j["name"] == name and j["rc"] is None:
            return j   # уже выполняется — не плодим копии
    jid = f"{int(time.time() * 1000)}"
    out = JOBS_DIR / f"{jid}.txt"
    fh = open(out, "wb")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1")
    try:
        p = subprocess.Popen([python_for(a), a["script"], *args], cwd=a["folder"], env=env, stdin=subprocess.DEVNULL,
                             stdout=fh, stderr=subprocess.STDOUT, creationflags=0x08000000 if IS_WIN else 0)
    except Exception as e:
        fh.close()
        return {"error": f"не запустилось: {e}"}
    job = {"id": jid, "agent": a["id"], "agent_name": a["name"], "name": name, "started": f"{dt.datetime.now():%H:%M:%S}",
           "rc": None, "file": str(out)}
    JOBS[jid] = job
    log(f"{a['name']}: команда «{name}»")

    def wait():
        rc = p.wait()
        fh.close()
        job["rc"] = rc
        job["finished"] = f"{dt.datetime.now():%H:%M:%S}"
        if on_done:
            try:
                on_done(job)
            except Exception:
                pass
    bg(wait)
    for old in sorted(JOBS_DIR.glob("*.txt"))[:-40]:   # храним последние 40 результатов
        old.unlink(missing_ok=True)
    return job


def job_output(jid: str) -> str:
    j = JOBS.get(jid)
    f = Path(j["file"]) if j else JOBS_DIR / f"{jid}.txt"
    if not re.fullmatch(r"\d+", jid) or not f.exists():
        return ""
    txt = f.read_bytes()[-200000:].decode("utf-8", errors="replace")
    txt = ANSI.sub("", txt)
    noise = re.compile(r"Processing audio with duration|VAD filter removed|Analyzing (CLIP|video) file")
    return "\n".join(l for l in txt.splitlines() if not noise.search(l))


def stop_agent(a: dict, keep_want: bool = False) -> str:
    """keep_want=True — останов вместе с офисом: при следующем запуске офиса агент снова включится.
    Обычный останов (кнопка «Стоп») — агент остаётся выключенным, пока его не включат."""
    if not keep_want:
        ometa(f"want:{a['id']}", "0")
    pids = agent_pids(a)
    if not pids:
        return f"{a['name']}: и так не работает"
    for pid in pids:
        try:
            if IS_WIN:
                pcload.kill_tree(pid)
            else:
                os.kill(pid, 15)
        except Exception as e:
            return f"{a['name']}: не смог остановить ({e})"
    _proc_cache["t"] = 0
    log(f"остановлен {a['name']}")
    return f"{a['name']}: остановлен"


def restart_agent(a: dict) -> str:
    if ometa(f"want:{a['id']}") == "0" and not agent_pids(a):
        return f"{a['name']}: выключен владельцем — не перезапускаю"
    stop_agent(a, keep_want=True)
    time.sleep(2)
    _proc_cache["t"] = 0
    return start_agent(a)


# ---------------------------------------------------------------- состояние агента

def tail(path: Path, max_bytes: int = 60000) -> list[str]:
    if not path.exists():
        return []
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - max_bytes))
        data = f.read().decode("utf-8", errors="replace")
    lines = [l for l in data.splitlines() if l.strip()]
    noise = re.compile(r"Processing audio with duration|VAD filter removed|Analyzing (CLIP|video) file|"
                       r"Server closed the connection|Generating thumbnail")
    return [l for l in lines if not noise.search(l)]


def day_key(t: dt.datetime | None = None) -> str:
    return ((t or dt.datetime.now()) - dt.timedelta(hours=5)).date().isoformat()


def db_query(a: dict, sql: str, args=(), strict: bool = False) -> list:
    p = apath(a, a.get("db", r"data\state.db"))
    if not p.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=15)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA busy_timeout=15000")
        except Exception:
            pass
        rows = con.execute(sql, args).fetchall()
        con.close()
        return rows
    except Exception:
        if strict:                                       # «не прочитал» нельзя принять за «пусто»
            raise
        return []


def stats_for(a: dict) -> dict:
    t = a.get("type")
    s = {"today": None, "ready": None, "queue": None, "last_post": None, "posts_total": None}
    if t == "comedy":
        pub = db_query(a, "SELECT published_at, ig_code FROM clips WHERE status='published' ORDER BY published_at")
        s["today"] = sum(1 for r in pub if r["published_at"] and day_key(dt.datetime.fromisoformat(r["published_at"])) == day_key())
        s["posts_total"] = len(pub)
        if pub:
            s["last_post"] = {"at": pub[-1]["published_at"], "url": f"https://www.instagram.com/reel/{pub[-1]['ig_code']}/"}
        r = db_query(a, "SELECT COUNT(*) AS n FROM clips WHERE status='ready'")
        s["ready"] = r[0]["n"] if r else None
        r = db_query(a, "SELECT COUNT(*) AS n FROM sources WHERE status='new'")
        s["queue"] = r[0]["n"] if r else None
    elif t == "rehab":
        pub = db_query(a, "SELECT published_at, ig_code FROM prepared WHERE status='published' ORDER BY published_at")
        s["today"] = sum(1 for r in pub if r["published_at"] and day_key(dt.datetime.fromisoformat(r["published_at"])) == day_key())
        s["posts_total"] = len(pub)
        if pub:
            s["last_post"] = {"at": pub[-1]["published_at"], "url": f"https://www.instagram.com/reel/{pub[-1]['ig_code']}/"}
        r = db_query(a, "SELECT COUNT(*) AS n FROM prepared WHERE status='ready'")
        s["ready"] = r[0]["n"] if r else None
        r = db_query(a, "SELECT COUNT(*) AS n FROM videos WHERE status='pending' AND IFNULL(backlog,0)=0")
        s["queue"] = r[0]["n"] if r else None
    return s


ERR_RE = re.compile(r"ошибк|error|traceback|не удалось|не скачалось|❌|ограничил|подождать", re.I)
TS_RE = re.compile(r"^(\d\d)\.(\d\d) (\d\d):(\d\d):(\d\d)\s+(.*)$")


def parse_ts(line: str) -> tuple[dt.datetime | None, str]:
    m = TS_RE.match(line)
    if not m:
        return None, line
    d, mo, h, mi, se, rest = m.groups()
    now = dt.datetime.now()
    try:
        t = dt.datetime(now.year, int(mo), int(d), int(h), int(mi), int(se))
        if t > now + dt.timedelta(days=1):
            t = t.replace(year=now.year - 1)
        return t, rest
    except ValueError:
        return None, rest


def state_of(a: dict) -> dict:
    pids = agent_pids(a)
    lines = tail(apath(a, a.get("log", r"data\agent.log")))
    last_t, last_text = (None, "")
    for l in reversed(lines):
        t, txt = parse_ts(l)
        if t:
            last_t, last_text = t, txt.strip()
            break
    roles = ROLES.get(a.get("type"), DEFAULT_ROLES)
    active = None
    idle_rx = r"не время публикаций|^Жду|План на сегодня|Лимит кружков|Нет готовых|жду новые"
    if pids and last_t and (dt.datetime.now() - last_t).total_seconds() < 600 and not re.search(idle_rx, last_text):
        for name, rx in roles:
            if re.search(rx, last_text, re.I):
                active = name
                break
    errors = []
    for l in lines[-300:]:
        t, txt = parse_ts(l)
        if t and (dt.datetime.now() - t).total_seconds() < 6 * 3600 and ERR_RE.search(txt):
            errors.append(f"{t:%H:%M} {txt.strip()}"[:200])
    errf = Path(a["folder"]) / "data" / "office_stderr.log"
    if not pids and errf.exists() and time.time() - errf.stat().st_mtime < 6 * 3600 and errf.stat().st_size:
        tb = [l for l in tail(errf, 4000) if l.strip()]
        if tb and ("Error" in tb[-1] or "Exception" in tb[-1]):
            errors.append(f"упал: {tb[-1].strip()}"[:200])
    status = "off" if not pids else ("error" if errors and errors[-1][:5] == f"{last_t:%H:%M}" else
                                     "busy" if active else "idle")
    return {"id": a["id"], "name": a["name"], "type": a.get("type"), "color": a.get("color", "#888"),
            "instagram": a.get("instagram"), "running": bool(pids), "pids": pids, "status": status,
            "activity": last_text[:180], "activity_at": f"{last_t:%H:%M}" if last_t else "",
            "active_role": active, "roles": [r[0] for r in roles] + ["Оптимизатор", "Контролёр"],
            "staff_busy": [n for n, k in (("Оптимизатор", f"opt:{a['id']}"), ("Контролёр", f"qa:{a['id']}"))
                           if staff_busy(k)],
            "qa": STAFF.get(f"qa:{a['id']}", {}).get("issues", []),
            "proposals": len(STAFF.get(f"opt:{a['id']}", {}).get("proposals", [])), "errors": errors[-5:],
            "stats": stats_for(a), "commands": list(a.get("commands", {}).keys())}


# ---------------------------------------------------------------- готовые ролики и настройки

READY_TABLE = {"comedy": "clips", "rehab": "prepared"}

ROLE_INFO = {
    "Разведчик": ("Ищет новый материал: у юмор-канала — свежие ролики со свободной лицензией на YouTube, "
                  "у перезалива из Telegram — новые посты в каналах-источниках.", ["Найти ролики"]),
    "Монтажёр": ("Монтирует ролики: вертикальный формат, субтитры, плашки, «подпишись» в конце. Держит запас готовых.",
                 ["Перемонтаж готовых", "Переписать подписи", "Собрать Топ-5"]),
    "Публикатор": ("Выкладывает ролики в Instagram по окнам публикаций и паузам, закрепляет вопрос, делает истории.", []),
    "Аналитик": ("Собирает статистику Instagram: просмотры, лайки, подписчики. Решает, когда выложить больше, а когда подождать.",
                 ["Анализ канала", "Идеи для съёмки"]),
}


def role_view(a: dict, role: str) -> dict:
    roles = dict(ROLES.get(a.get("type"), DEFAULT_ROLES))
    rx = roles.get(role)
    lines = []
    if rx:
        for l in tail(apath(a, a.get("log", "")), 200000):
            t, txt = parse_ts(l)
            if t and re.search(rx, txt, re.I) and not re.search(
                    r"не время публикаций|^Жду|План на сегодня|Лимит кружков|Нет готовых|жду новые|^Юмор-канал:|^Режим роста", txt.strip()):
                lines.append(f"{t:%d.%m %H:%M}  {txt.strip()}")
    about, cmds = ROLE_INFO.get(role, ("", []))
    out = {"role": role, "about": about, "lines": lines[-60:],
           "commands": [c for c in cmds if c in a.get("commands", {})], "stats": stats_for(a), "items": []}
    t = READY_TABLE.get(a.get("type"))
    if role == "Публикатор" and t:
        out["items"] = [{"at": (r["published_at"] or "").replace("T", " "), "url": f"https://www.instagram.com/reel/{r['ig_code']}/",
                         "caption": (r["caption"] or "").split("\n")[0][:90]}
                        for r in db_query(a, f"SELECT published_at, ig_code, caption FROM {t} WHERE status='published' "
                                             "ORDER BY published_at DESC LIMIT 15")]
    if role == "Разведчик" and a.get("type") == "comedy":
        out["items"] = [{"at": f"{r['views']} просм.", "url": f"https://youtu.be/{r['yt_id']}",
                         "caption": f"{r['channel']} — {r['title'][:80]}"}
                        for r in db_query(a, "SELECT yt_id, title, channel, views FROM sources WHERE status='new' "
                                             "ORDER BY score DESC LIMIT 15")]
    if role == "Аналитик":
        out["items"] = [{"at": f"{r['plays']} просм. · {r['likes']} ❤", "url": f"https://www.instagram.com/p/{r['code']}/",
                         "caption": (r["taken_at"] or "")[:16].replace("T", " ")}
                        for r in db_query(a, "SELECT code, plays, likes, taken_at FROM ig_stats ORDER BY plays DESC LIMIT 10")]
    return out


def db_write(a: dict, sql: str, args=()) -> int:
    last = None
    for _attempt in range(4):                        # при «database is locked» ждём и повторяем, а не падаем
        con = sqlite3.connect(apath(a, a.get("db", r"data\state.db")), timeout=30)
        try:
            con.execute("PRAGMA busy_timeout=30000")
            try:
                con.execute("PRAGMA journal_mode=WAL")   # читатели не блокируют писателей
            except Exception:
                pass
            cur = con.execute(sql, args)
            con.commit()
            return cur.rowcount
        except sqlite3.OperationalError as e:
            last = e
            if "locked" not in str(e).lower():
                raise
        finally:
            con.close()
        time.sleep(0.4 * (_attempt + 1))
    raise last


def ready_row(a: dict, name: str):
    t = READY_TABLE.get(a.get("type"))
    if not t:
        return None
    rows = db_query(a, f"SELECT id, caption, status, dur FROM {t} WHERE status='ready' AND file LIKE ?", (f"%{name}",))
    return rows[0] if rows else None


def prepared_list(a: dict) -> list[dict]:
    folder = (Path(a["folder"]) / "data" / "prepared")
    if not folder.exists():
        return []
    out = []
    for f in sorted(folder.glob("*.mp4"), key=lambda p: p.stat().st_mtime):
        row = ready_row(a, f.name)
        if READY_TABLE.get(a.get("type")) and row is None:
            continue   # файл не в очереди (служебный или уже обработан)
        txt = f.with_suffix(".txt")
        caption = row["caption"] if row and row["caption"] else (
            txt.read_text(encoding="utf-8", errors="replace") if txt.exists() else "")
        out.append({"name": f.name, "id": row["id"] if row else None, "size_mb": round(f.stat().st_size / 1048576, 1),
                    "made": dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%d.%m %H:%M"),
                    "dur": round(row["dur"] or 0) if row else None, "caption": caption})
    return out


def caption_save(a: dict, name: str, caption: str) -> str:
    row = ready_row(a, name)
    if not row:
        return "Ролик не найден в очереди"
    caption = caption.replace("\r\n", "\n").strip()[:2200]
    db_write(a, f"UPDATE {READY_TABLE[a['type']]} SET caption=? WHERE id=?", (caption, row["id"]))
    txt = (Path(a["folder"]) / "data" / "prepared" / name).with_suffix(".txt")
    if txt.exists() or a.get("type") == "comedy":
        txt.write_text(caption, encoding="utf-8")
    if a.get("type") == "rehab":
        ometa(f"igcap:{a['id']}:{row['id']}", "1")          # подпись владельца ИИ больше не меняет
    log(f"{a['name']}: подпись изменена ({name})")
    return "Подпись сохранена"


def publish_now(a: dict, name: str) -> str:
    row = ready_row(a, name)
    if not row:
        return "Ролик не найден в очереди"
    if not agent_pids(a):
        return f"{a['name']} остановлен — сначала запусти агента"
    if rulecheck.on(a) and not rulecheck.known(a, row["id"]):
        def _later(pid=row["id"]):
            if rulecheck.cleared(a, pid):
                db_write(a, "INSERT OR REPLACE INTO meta(key, value) VALUES('publish_now', ?)", (str(pid),))
        bg(_later)
        return "Сначала проверю ролик по правилам TikTok и Instagram (пара минут). Если всё в порядке, он выйдет сразу"
    db_write(a, "INSERT OR REPLACE INTO meta(key, value) VALUES('publish_now', ?)", (str(row["id"]),))
    log(f"{a['name']}: опубликовать сейчас [{row['id']}]")
    return f"Агент опубликует этот ролик в течение минуты (окна и лимиты не учитываются)"


VIDEO_DIRS = ("prepared", "ready", "tiktok")
VIDEO_STATUS = {"ready": "⏳ ждёт публикации", "hold": "⏸ отложен", "published": "✅ опубликован", "ext": "✅ опубликован",
                "yt_only": "▶ только для YouTube", "yt_done": "✅ опубликован на YouTube", "failed": "⚠️ не опубликовался",
                "done": "✅ опубликован", "scheduled": "🗓 запланирован в TikTok", "skipped": "⏭ пропущен", "blocked": "🛡 не прошёл по правилам"}


def video_path(a: dict, raw: str) -> Path | None:
    """Файл ролика по записи в базе. Папку агента могли перенести на другой диск, а готовый ролик — переложить:
    путь из базы не подошёл — ищем по имени в папках готового."""
    if not raw:
        return None
    base, name = Path(a["folder"]) / "data", re.split(r"[\\/]", str(raw))[-1]
    p = Path(raw)
    for f in [p if p.is_absolute() else Path(a["folder"]) / raw] + [base / d / name for d in VIDEO_DIRS]:
        if f.is_file():
            return f
    return None


def videos_all(a: dict, limit: int = 60) -> dict:
    """Все смонтированные ролики канала: ждут публикации, отложенные, опубликованные и нарезки кампаний."""
    out, seen, t = [], set(), READY_TABLE.get(a.get("type"))
    queue = {x["name"] for x in prepared_list(a)}

    def add(f: Path, **kw):
        if f.name in seen:
            return
        seen.add(f.name)
        st = f.stat()
        out.append(dict({"name": f.name, "size_mb": round(st.st_size / 1048576, 1), "ts": st.st_mtime,
                         "made": dt.datetime.fromtimestamp(st.st_mtime).strftime("%d.%m %H:%M"), "dur": None, "caption": "",
                         "status": "", "label": "🎞 готов", "queue": f.name in queue, "link": ""}, **kw))

    if t:
        for r in db_query(a, f"SELECT * FROM {t} WHERE file IS NOT NULL AND file<>'' AND status<>'removed' ORDER BY id DESC LIMIT 500"):
            f = video_path(a, r["file"])
            if f:
                code = r["ig_code"] if "ig_code" in r.keys() else ""
                add(f, id=r["id"], dur=round(r["dur"] or 0), caption=r["caption"] or "", status=r["status"],
                    label=VIDEO_STATUS.get(r["status"], "🎞 готов"), link=f"https://www.instagram.com/reel/{code}/" if code else "")
    with olock:
        camp = [dict(r) for r in odb.execute(
            "SELECT k.*, p.status AS tt FROM camp_clips k JOIN campaigns c ON c.id=k.campaign LEFT JOIN tiktok_posts p ON p.agent=c.agent "
            "AND p.clip_id=-k.id WHERE c.agent=? AND k.file IS NOT NULL AND k.status<>'removed' ORDER BY k.id DESC LIMIT 200", (a["id"],))]
    for r in camp:
        f = video_path(a, r["file"])
        if f:
            add(f, name=f"camp:{r['id']}", caption=r["caption"] or r["title"] or "", dur=round((r["end"] or 0) - (r["start"] or 0)),
                status=r["tt"] or r["status"], queue=False, label="🎬 нарезка · " + VIDEO_STATUS.get(r["tt"] or r["status"], "готова"))
    for d in VIDEO_DIRS:                              # ролики, которых нет в базе (старая версия агента, свои файлы)
        for f in (Path(a["folder"]) / "data" / d).glob("*.mp4"):
            add(f)
    out.sort(key=lambda x: (not x["queue"], -x["ts"]))
    return {"items": out[:limit], "total": len(out), "ready": sum(x["queue"] for x in out)}


def prepared_file(a: dict, name: str) -> Path | None:
    if re.fullmatch(r"camp:\d+", name):
        with olock:
            r = odb.execute("SELECT k.file FROM camp_clips k JOIN campaigns c ON c.id=k.campaign WHERE k.id=? AND c.agent=?",
                            (int(name[5:]), a["id"])).fetchone()
        return video_path(a, r[0]) if r else None
    if not re.fullmatch(r"[\w\-. ()\[\]]+\.mp4", name):
        return None
    f = next((p for p in (Path(a["folder"]) / "data" / d / name for d in VIDEO_DIRS) if p.is_file()), None)
    if f:
        return f
    t = READY_TABLE.get(a.get("type"))               # файл лежит в другой папке — путь есть только в базе агента
    rows = db_query(a, f"SELECT file FROM {t} WHERE file LIKE ?", (f"%{name}",)) if t else []
    return next((p for p in (video_path(a, r["file"]) for r in rows) if p and p.name == name), None)


def video_thumb(a: dict, name: str) -> Path | None:
    if re.fullmatch(r"src:\d+", name):                # обложка видео, которое режем
        return clipq.poster(int(name[4:]))
    f = prepared_file(a, name)
    if not f:
        return None
    if name.startswith("camp:"):
        return clipq.clip_thumb(f)
    t = READY_TABLE.get(a.get("type"))
    rows = db_query(a, f"SELECT thumb FROM {t} WHERE file LIKE ? AND thumb IS NOT NULL", (f"%{f.name}",)) if t and ":" not in name else []
    for r in rows:
        p = Path(r["thumb"]) if Path(r["thumb"]).is_absolute() else Path(a["folder"]) / r["thumb"]
        if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            return p
    return next((p for p in (f.with_suffix(e) for e in (".jpg", ".png")) if p.is_file()), None)


EDITABLE = {
    "RENDERER": "Монтаж: remotion — студия Remotion, ffmpeg — как раньше",
    "CAPTION_STYLE": "Стиль субтитров Remotion: pop, karaoke или box",
    "MANUAL_PUBLISH": "Публикую сам через телефон (Edits): 1 — да, 0 — агент публикует сам",
    "PUBLISH_WINDOWS": "Окна публикаций (будни)", "PUBLISH_WINDOWS_SAT": "Окна в субботу",
    "PUBLISH_WINDOWS_SUN": "Окна в воскресенье", "PUBLISH_WINDOWS_DATES": "Особые даты (ГГГГ-ММ-ДД=окна; ...)",
    "DAILY_POSTS": "Роликов в день", "ROUND_POSTS_PER_DAY": "Кружков в день", "DAILY_MAX": "Максимум роликов в день",
    "WARMUP_START": "Прогрев: роликов в первый день", "GAP_MIN": "Пауза от (мин)", "GAP_MAX": "Пауза до (мин)",
    "PREPARE_AHEAD": "Запас готовых роликов", "CAROUSEL_EVERY": "Карусель: каждый N-й пост (0 — выкл.)",
    "COMPILATION_EVERY_DAYS": "Топ-5: раз в N дней (0 — выкл.)", "PACE_GOOD_VIEWS": "«Зашёл» от N просмотров",
    "PACE_LOW_VIEWS": "«Не идёт» меньше N просмотров", "HASHTAGS": "Хэштеги",
}


def settings_view(a: dict) -> list[dict]:
    s = read_settings(apath(a, "settings.txt"))
    return [{"key": k, "label": lbl, "value": s.get(k, "")} for k, lbl in EDITABLE.items()
            if k in s or k in ("PUBLISH_WINDOWS", "PUBLISH_WINDOWS_DATES")]


def settings_update(a: dict, key: str, value: str) -> str:
    if key not in EDITABLE or SECRET_RE.search(key):
        return "Эту настройку менять из офиса нельзя"
    value = value.replace("\n", " ").strip()
    p = apath(a, "settings.txt")
    raw = p.read_bytes() if p.exists() else b""
    text = raw.decode("utf-8-sig", errors="replace")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    done = False
    for i, l in enumerate(lines):
        if re.match(rf"\s*{re.escape(key)}\s*=", l):
            lines[i] = f"{key}={value}"
            done = True
            break
    if not done:
        while lines and lines[-1] == "":
            lines.pop()
        lines += [f"{key}={value}", ""]
    out = nl.join(lines)
    p.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + out.encode("utf-8"))
    log(f"{a['name']}: {key}={value}")
    return f"Сохранено. Чтобы агент подхватил — перезапусти его."


# ---------------------------------------------------------------- Telegram-каналы, откуда агент берёт видео (Рехаб)
def _write_agent_setting(a: dict, key: str, value: str):
    p = apath(a, "settings.txt")
    raw = p.read_bytes() if p.exists() else b""
    text = raw.decode("utf-8-sig", errors="replace")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)
    for i, l in enumerate(lines):
        if re.match(rf"\s*{re.escape(key)}\s*=", l):
            lines[i] = f"{key}={value}"
            break
    else:
        while lines and lines[-1] == "":
            lines.pop()
        lines += [f"{key}={value}", ""]
    p.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + nl.join(lines).encode("utf-8"))


def channels_list(a: dict) -> list[str]:
    return [x.strip() for x in read_settings(apath(a, "settings.txt")).get("TG_CHANNELS", "").split(",") if x.strip()]


def channel_norm(v: str) -> tuple[str, str]:
    """Ссылка/@имя/номер → как вписать в TG_CHANNELS. Возвращает (значение, ошибка)."""
    v = (v or "").strip()
    if re.match(r"^(https?://)?t\.me/(\+|joinchat/)", v):
        return "", ("Это ссылка-приглашение в приватный канал — по ней агент канал не найдёт. Подпишись на канал "
                    "с того же Telegram-аккаунта, что у агента, и впиши номер канала (вида -100…).")
    m = re.match(r"^(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][\w]{3,31})/?(?:\d+)?$", v) or \
        re.match(r"^@?([A-Za-z][\w]{3,31})$", v)
    if m:
        return f"https://t.me/{m.group(1)}", ""
    if re.match(r"^-100\d{6,}$", v):
        return v, ""
    return "", "Не похоже на канал: впиши ссылку t.me/имя, @имя или номер вида -100…"


def channels_status(a: dict) -> list[dict]:
    """По журналу агента: какие каналы он нашёл при последнем запуске, какие нет."""
    lines = tail(apath(a, a.get("log", r"data\agent.log")), 300000)
    missing, follow = set(), []
    start = max((i for i, l in enumerate(lines) if "Слежу за каналом" in l), default=-1)
    if start >= 0:   # начало последнего запуска — первый «Слежу…/Не нашёл…» подряд перед ним
        i = start
        while i > 0 and ("Слежу за каналом" in lines[i - 1] or "Не нашёл канал" in lines[i - 1]):
            i -= 1
        block = lines[i:start + 1]
        while start + 1 < len(lines) and ("Слежу за каналом" in lines[start + 1] or "Не нашёл канал" in lines[start + 1]):
            start += 1
            block.append(lines[start])
        for l in block:
            m = re.search(r"Не нашёл канал «([^»]+)»", l)
            if m:
                missing.add(m.group(1))
            m = re.search(r"Слежу за каналом «([^»]+)»", l)
            if m:
                follow.append(m.group(1))
    out, k = [], 0
    for raw in channels_list(a):
        if raw in missing:
            out.append({"raw": raw, "status": "missing", "title": ""})
        else:
            title = follow[k] if k < len(follow) else ""
            k += 1
            out.append({"raw": raw, "status": "ok" if title else "unknown", "title": title})
    return out


def channels_change(a: dict, action: str, value: str) -> str:
    cur = channels_list(a)
    if action == "add":
        v, err = channel_norm(value)
        if err:
            return err
        if v.lower() in (x.lower() for x in cur):
            return "Этот канал уже есть"
        cur.append(v)
    elif action == "remove":
        if value not in cur:
            return "Нет такого канала"
        if len(cur) == 1:
            return "Нельзя удалить последний канал — агенту неоткуда будет брать видео"
        cur.remove(value)
    else:
        return "?"
    _write_agent_setting(a, "TG_CHANNELS", ",".join(cur))
    log(f"{a['name']}: каналы-источники → {', '.join(cur)}")
    if agent_pids(a):
        bg(restart_agent, a)
        return "Сохранено — перезапускаю агента, через минуту проверю, нашёл ли он канал"
    return "Сохранено — запусти агента, и он начнёт следить за каналом"


# ---------------------------------------------------------------- задачи

odb = sqlite3.connect(BASE / "office.db", check_same_thread=False, timeout=30)
odb.row_factory = sqlite3.Row
for _pragma in ("journal_mode=WAL", "busy_timeout=30000", "synchronous=NORMAL"):   # меньше блокировок при параллельной работе
    try:
        odb.execute(f"PRAGMA {_pragma}")
    except Exception:
        pass
odb.executescript("""
CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, agent TEXT,
    status TEXT DEFAULT 'todo', created TEXT, done_at TEXT);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
""")
for _col in ("result", "backup"):
    try:
        odb.execute(f"ALTER TABLE tasks ADD COLUMN {_col} TEXT")
    except sqlite3.OperationalError:
        pass
olock = threading.Lock()
def _onetime_keys() -> list[str]:
    """Ключи разовых правок владельца. В исходнике — читаем сами себя; в скомпилированной поставке исходника нет,
    поэтому сборка кладёт рядом office_onetime.txt со списком (иначе эти правки запустились бы у чужих людей)."""
    me = Path(__file__)
    if me.suffix == ".py" and me.exists():
        try:
            return re.findall(r'(?m)^if ometa\("([^"]+)"\) != "done"', me.read_text(encoding="utf-8"))
        except Exception:
            pass
    f = BASE / "office_onetime.txt"
    return f.read_text(encoding="utf-8").split() if f.exists() else []


# Разовые правки ниже («if ometa(…) != "done"») — под каналы владельца. В копиях офиса у других людей (и в новом
# офисе с пустой базой) они не нужны и не должны запускаться — помечаем их выполненными до того, как дойдёт очередь.
try:
    _st = (BASE / "settings.txt").read_text(encoding="utf-8-sig", errors="replace") if (BASE / "settings.txt").exists() else ""
    OWNER_OFFICE = (BASE / "license_private.key").exists() or bool(re.search(r"(?m)^\s*UPDATE_SOURCE\s*=\s*self", _st))
    if not OWNER_OFFICE or not odb.execute("SELECT 1 FROM meta LIMIT 1").fetchone():
        for _k in _onetime_keys():
            odb.execute("INSERT OR IGNORE INTO meta(key, value) VALUES(?, 'done')", (_k,))
        odb.commit()
except Exception:
    OWNER_OFFICE = False


def ometa(k, v=None):
    with olock:
        if v is None:
            r = odb.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
            return r["value"] if r else None
        odb.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v))); odb.commit()


def tasks_list() -> list[dict]:
    with olock:
        return [dict(r) for r in odb.execute("SELECT * FROM tasks ORDER BY status='done', id DESC LIMIT 200")]


def task_add(title: str, agent: str = "") -> int:
    with olock:
        cur = odb.execute("INSERT INTO tasks(title,agent,created) VALUES(?,?,?)",
                          (title.strip()[:300], agent, dt.datetime.now().isoformat(timespec="minutes")))
        odb.commit()
        return cur.lastrowid


def _task_core(title: str) -> str:
    """Суть задачи без «💡 Имя:» и мелочей — для поиска повторов."""
    t = re.sub(r"^💡\s*[^:]{2,40}:\s*", "", title or "")
    t = re.sub(r"«|»|\(.*?\)|[^\w\s]", " ", t.lower())
    return " ".join(w[:5] for w in t.split() if len(w) > 3)[:160]     # «основы» слов: проверить/проверьте → прове


TASK_TOPICS = [("огран",), ("типы", "очере"), ("адрес", "клиен")]   # частые темы — один вопрос, как ни сформулируй


def _similar(a: str, b: str) -> float:
    import difflib
    for keys in TASK_TOPICS:
        if all(k in a for k in keys) and all(k in b for k in keys):
            return 1.0
    wa, wb = set(a.split()), set(b.split())
    jac = len(wa & wb) / max(1, len(wa | wb))
    return max(jac, difflib.SequenceMatcher(None, a, b).ratio() * 0.9)


def owner_task_add(title: str) -> int | None:
    """Задача владельцу от сотрудника: без повторов (такую же уже поставил кто-то другой или он уже ответил)
    и не больше OWNER_TASKS_MAX открытых, чтобы доска не превращалась в свалку."""
    core = _task_core(title)
    with olock:
        rows = odb.execute("SELECT id, title, status FROM tasks WHERE title LIKE '💡%' ORDER BY id DESC LIMIT 300").fetchall()
    for r in rows:
        if _similar(core, _task_core(r["title"])) >= 0.45:
            return None
    if sum(1 for r in rows if r["status"] != "done") >= int(read_settings(SETTINGS).get("OWNER_TASKS_MAX", "5") or 5):
        return None
    return task_add(title)


def owner_answers(limit: int = 12) -> str:
    with olock:
        rows = odb.execute("SELECT title, result, status FROM tasks WHERE title LIKE '💡%' ORDER BY id DESC LIMIT 60").fetchall()
    out = []
    for r in rows:
        core = re.sub(r"^💡\s*[^:]{2,40}:\s*", "", r["title"])[:140]
        if r["status"] == "done" and (r["result"] or "").startswith(("повтор задачи", "тот же вопрос")):
            continue
        if r["status"] == "done" and r["result"]:
            out.append(f"- «{core}» → владелец ответил: {r['result'][:200]}")
        elif r["status"] != "done":
            out.append(f"- «{core}» → уже на доске, ждёт владельца (НЕ ставь повторно)")
    return "\n".join(out[:limit])


def task_answer(tid: int, answer: str) -> str:
    """Ответ владельца на задачу: закрываем её и запоминаем ответ — сотрудники увидят и не спросят снова."""
    answer = answer.strip()[:500]
    with olock:
        r = odb.execute("SELECT title FROM tasks WHERE id=?", (tid,)).fetchone()
        if not r:
            return "Нет такой задачи"
        odb.execute("UPDATE tasks SET status='done', result=?, done_at=? WHERE id=?",
                    (answer, dt.datetime.now().isoformat(timespec="minutes"), tid))
        # те же вопросы от других сотрудников закрываем этим же ответом
        core = _task_core(r["title"])
        for o in odb.execute("SELECT id, title FROM tasks WHERE status!='done' AND title LIKE '💡%'").fetchall():
            if _similar(core, _task_core(o["title"])) >= 0.45:
                odb.execute("UPDATE tasks SET status='done', result=?, done_at=? WHERE id=?",
                            (f"тот же вопрос — ответ в задаче #{tid}: {answer}", dt.datetime.now().isoformat(timespec="minutes"), o["id"]))
        odb.commit()
    q_ = re.sub(r"^💡\s*[^:]{2,40}:\s*", "", r["title"])[:160]
    with open(KNOWLEDGE, "a", encoding="utf-8") as f:
        f.write(f"\n### {dt.datetime.now():%d.%m.%Y} — ответ владельца\n- На «{q_}»: {answer}\n")
    log(f"ответ владельца на задачу #{tid}: {answer[:80]}")
    return "Ответ записан — сотрудники его учтут и больше не спросят"


def task_set(tid: int, status: str):
    with olock:
        if status == "delete":
            odb.execute("DELETE FROM tasks WHERE id=?", (tid,))
        else:
            odb.execute("UPDATE tasks SET status=?, done_at=? WHERE id=?",
                        (status, dt.datetime.now().isoformat(timespec="minutes") if status == "done" else None, tid))
        odb.commit()


# ---------------------------------------------------------------- Telegram-бот

class Bot:
    """Уведомления + управление с телефона. Отвечает только владельцу (тому, кто первым написал /start)."""

    def __init__(self, token: str):
        self.token = token
        self.offset = 0
        self.owner = ometa("tg_owner")
        self.log_pos: dict[str, int] = {}

    def api(self, method: str, **params):
        for k in ("text",):
            if params.get(k):
                params[k] = i18n.tg(params[k])[:4000]
        if isinstance(params.get("reply_markup"), dict) and params["reply_markup"].get("inline_keyboard"):
            params["reply_markup"] = {"inline_keyboard": i18n.tg_buttons(params["reply_markup"]["inline_keyboard"])}
        data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
                                       for k, v in params.items()}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/{method}", data=data)
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode())

    def send(self, text: str, buttons: list | None = None):
        if not self.owner:
            return
        params = {"chat_id": self.owner, "text": text[:4000], "disable_web_page_preview": "true"}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        try:
            self.api("sendMessage", **params)
        except Exception as e:
            log(f"Telegram: не отправилось ({e})")

    def agents_buttons(self, action: str):
        return [[{"text": a["name"], "callback_data": f"{action}:{a['id']}"} for a in load_agents()]]

    def status_text(self) -> str:
        out = ["🏢 ИИ-офис"]
        for a in load_agents():
            st = state_of(a)
            s = st["stats"]
            icon = {"busy": "🟢", "idle": "🟡", "error": "🔴", "off": "⚫"}[st["status"]]
            out.append(f"\n{icon} {st['name']} — {'работает' if st['running'] else 'остановлен'}")
            if s["today"] is not None:
                out.append(f"   сегодня вышло: {s['today']} · готово впрок: {s['ready']} · в очереди: {s['queue']}")
            if st["activity"]:
                out.append(f"   {st['activity_at']} {st['activity'][:120]}")
            for e in st["errors"][-2:]:
                out.append(f"   ⚠️ {e[:120]}")
        todo = [t for t in tasks_list() if t["status"] != "done"]
        if todo:
            out.append(f"\n📋 Задач в работе: {len(todo)}")
        return "\n".join(out)

    def handle(self, text: str, chat_id: str):
        text = text.strip()
        cmd, _, rest = text.partition(" ")
        cmd = cmd.lower().split("@")[0]
        if cmd == "/start":
            if not self.owner:
                self.owner = str(chat_id)
                ometa("tg_owner", self.owner)
                log(f"Telegram: владелец привязан ({chat_id})")
            self.send("Привет! Я пульт ИИ-офиса.\n\n/status — что делают агенты\n/run — запустить агента\n"
                      "/stop — остановить\n/restart — перезапустить\n/do — разовая команда (анализ, идеи, Топ-5…)\n"
                      "/report — сводка от Директора\n/task текст — добавить задачу\n/tasks — список задач\n/done N — задача выполнена\n\n"
                      "Публикации, итоги и ошибки буду присылать сам.")
            return
        if str(chat_id) != str(self.owner):
            return
        if cmd == "/status":
            self.send(self.status_text())
        elif cmd in ("/run", "/stop", "/restart"):
            self.send({"/run": "Кого запустить?", "/stop": "Кого остановить?", "/restart": "Кого перезапустить?"}[cmd],
                      self.agents_buttons(cmd[1:]))
        elif cmd == "/do":
            rows = []
            for a in load_agents():
                for i, name in enumerate(a.get("commands", {})):
                    rows.append([{"text": f"{a['name']}: {name}", "callback_data": f"do:{a['id']}:{i}"}])
            self.send("Какую команду выполнить?", rows)
        elif cmd == "/report":
            self.send(director_report())
        elif cmd == "/task" and rest:
            tid = task_add(rest)
            self.send(f"📋 Задача #{tid} добавлена: {rest}")
        elif cmd == "/tasks":
            ts = [t for t in tasks_list() if t["status"] != "done"]
            self.send("📋 Задачи:\n" + "\n".join(f"#{t['id']} {'▶️' if t['status'] == 'doing' else '•'} {t['title']}"
                                               for t in ts) if ts else "Задач нет 🎉")
        elif cmd == "/done" and rest.strip().lstrip("#").isdigit():
            task_set(int(rest.strip().lstrip("#")), "done")
            self.send("✅ Отмечено")
        else:
            self.send("Не понял. Команды: /status /run /stop /restart /do /task /tasks /done")

    def handle_callback(self, data: str, chat_id: str, cq_id: str):
        try:
            self.api("answerCallbackQuery", callback_query_id=cq_id)
        except Exception:
            pass
        if str(chat_id) != str(self.owner):
            return
        parts = data.split(":", 2)
        a = agent_by_id(parts[1]) if len(parts) > 1 else None
        if not a:
            return
        if parts[0] == "run":
            self.send(start_agent(a))
        elif parts[0] == "stop":
            self.send(stop_agent(a))
        elif parts[0] == "restart":
            self.send(restart_agent(a))
        elif parts[0] == "do" and len(parts) == 3:
            cmds = list(a.get("commands", {}).values())
            args = cmds[int(parts[2])] if parts[2].isdigit() and int(parts[2]) < len(cmds) else None
            if args:
                name = list(a.get("commands", {}).keys())[int(parts[2])]

                def done(job):
                    out = job_output(job["id"]).strip() or "(пусто)"
                    self.send(f"{'✅' if job['rc'] == 0 else '⚠️'} {a['name']}: «{name}»\n\n{out[-3500:]}")
                job = run_job(a, name, on_done=done)
                self.send(f"⏳ {a['name']}: «{name}» выполняется — пришлю результат" if "error" not in job else job["error"])

    NOTIFY = re.compile(r"✅|📊|🏆|💡|🗑|🎬 свой|📈|ограничил|ошибк|Traceback|не удалось войти|challenge", re.I)

    def watch_logs(self):
        for a in load_agents():
            p = apath(a, a.get("log", ""))
            if not p.exists():
                continue
            size = p.stat().st_size
            pos = self.log_pos.get(a["id"])
            if pos is None or size < pos:
                self.log_pos[a["id"]] = size
                continue
            if size == pos:
                continue
            with open(p, "rb") as f:
                f.seek(pos)
                chunk = f.read(200000).decode("utf-8", errors="replace")
            self.log_pos[a["id"]] = pos + len(chunk.encode("utf-8"))
            for line in chunk.splitlines():
                _, txt = parse_ts(line)
                if self.NOTIFY.search(txt):
                    self.send(f"{a['name']}: {txt.strip()[:500]}")

    def watch_processes(self):
        for a in load_agents():
            running = bool(agent_pids(a))
            key = f"running:{a['id']}"
            was = ometa(key)
            if was == "1" and not running:
                self.send(f"⚠️ {a['name']} остановился.", [[{"text": "▶️ Запустить снова", "callback_data": f"run:{a['id']}"}]])
            ometa(key, "1" if running else "0")

    def loop(self):
        log("Telegram-бот запущен" + ("" if self.owner else " — напиши ему /start, чтобы привязать"))
        last_watch = 0.0
        while True:
            try:
                r = self.api("getUpdates", offset=self.offset, timeout=25)
                for u in r.get("result", []):
                    self.offset = u["update_id"] + 1
                    if "message" in u and "text" in u["message"]:
                        m = u["message"]
                        self.handle(m["text"], m["chat"]["id"])
                    elif "callback_query" in u:
                        cq = u["callback_query"]
                        self.handle_callback(cq.get("data", ""), cq["message"]["chat"]["id"], cq["id"])
            except Exception as e:
                log(f"Telegram: {str(e)[:120]}")
                time.sleep(10)
            if time.time() - last_watch > 20:
                last_watch = time.time()
                try:
                    self.watch_logs()
                    self.watch_processes()
                except Exception as e:
                    log(f"Telegram (наблюдение): {e}")


# ---------------------------------------------------------------- Боты каналов: публикация через телефон (Edits)
# У каждого канала свой Telegram-бот. Когда офис работает, бот присылает готовые ролики (без вшитых субтитров),
# время публикации и подпись. Ты ставишь ролик в очередь в Edits и жмёшь «✅ Поставил в очередь» —
# офис отмечает его в базе агента как опубликованный на это время, и агент его сам уже не выложит.
TG_API = "https://api.telegram.org"
PHONE_DEFAULT_TIMES = {"comedy": "08:40,11:10,13:40,16:10,18:40,20:40,22:10",
                       "rehab": "09:10,12:40,16:20,19:10,21:40"}
with olock:
    odb.execute("""CREATE TABLE IF NOT EXISTS phone_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT,
        clip_id INTEGER, slot TEXT, status TEXT, sent_at TEXT, msg_ids TEXT, caption TEXT, done_at TEXT)""")
    odb.commit()
CHANNEL_BOTS: dict[str, "ChannelBot"] = {}


def phone_mode(a: dict) -> bool:
    return read_settings(apath(a, "settings.txt")).get("MANUAL_PUBLISH", "0") == "1"


def phone_rows(aid: str, statuses=("sent", "scheduled")) -> list[dict]:
    with olock:
        q = f"SELECT * FROM phone_posts WHERE agent=? AND status IN ({','.join('?' * len(statuses))}) ORDER BY slot"
        return [dict(r) for r in odb.execute(q, (aid, *statuses))]


def phone_set(pid: int, **kw):
    with olock:
        odb.execute(f"UPDATE phone_posts SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), pid))
        odb.commit()


def phone_slots(a: dict, need: int) -> list[dt.datetime]:
    """Свободные времена публикаций на ближайшие PHONE_HOURS часов (по умолчанию сутки)."""
    cfg = read_settings(SETTINGS)
    times = cfg.get(f"PHONE_TIMES_{a['id'].upper()}") or PHONE_DEFAULT_TIMES.get(a.get("type"), "10:00,14:00,18:00,21:00")
    hours = int(cfg.get("PHONE_HOURS", "24") or 24)
    now = dt.datetime.now()
    busy = {r["slot"][:16] for r in phone_rows(a["id"])}
    out = []
    for d in range(0, 3):
        day = (now + dt.timedelta(days=d)).date()
        for t in times.split(","):
            try:
                hh, mm = map(int, t.strip().split(":"))
            except ValueError:
                continue
            slot = dt.datetime.combine(day, dt.time(hh % 24, mm))
            if now + dt.timedelta(minutes=20) <= slot <= now + dt.timedelta(hours=hours) \
                    and slot.isoformat(timespec="minutes") not in busy:
                out.append(slot)
    return sorted(out)[:need]


def phone_ready_clips(a: dict) -> list:
    t = READY_TABLE.get(a.get("type"))
    if t == "clips":
        return db_query(a, "SELECT id, file, caption, dur, note FROM clips WHERE status='ready' ORDER BY score DESC, id")
    if t == "prepared":
        return db_query(a, "SELECT id, file, caption, dur, kind AS note FROM prepared WHERE status='ready' "
                           "ORDER BY is_new DESC, score DESC, id")
    return []


def _multipart(fields: dict, file_field: str, path: Path) -> tuple[bytes, str]:
    b = "----office" + str(int(time.time() * 1000))
    parts = []
    for k, v in fields.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{file_field}"; filename="video.mp4"\r\n'
                 f'Content-Type: video/mp4\r\n\r\n'.encode() + path.read_bytes() + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={b}"


class ChannelBot:
    """Бот одного канала: присылает ролики на телефон и принимает подтверждения."""

    def __init__(self, aid: str, token: str):
        self.aid, self.token = aid, token
        self.owner = ometa(f"tg_owner:{aid}")
        self.offset = int(ometa(f"tg_offset:{aid}") or 0)
        self.lock = threading.Lock()
        self.last_batch = 0.0

    @property
    def a(self):
        return agent_by_id(self.aid)

    def api(self, method: str, http_timeout: int = 40, **params):
        data = urllib.parse.urlencode({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                                       for k, v in params.items()}).encode()
        return self._post(method, data, {}, http_timeout)

    def _post(self, method: str, data: bytes, headers: dict, http_timeout: int):
        """Мобильный интернет часто рвёт соединение — повторяем до 5 раз с паузой."""
        last = None
        for i in range(5 if method != "getUpdates" else 1):
            try:
                req = urllib.request.Request(f"{TG_API}/bot{self.token}/{method}", data=data, headers=headers)
                with urllib.request.urlopen(req, timeout=http_timeout) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                if e.code in (400, 401, 403, 404):
                    raise
                last = e
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
                last = e
            time.sleep(2 * (i + 1))
        raise last

    def say(self, text: str, buttons=None, html=False):
        if not self.owner:
            return None
        p = {"chat_id": self.owner, "text": text[:4000], "disable_web_page_preview": "true"}
        if html:
            p["parse_mode"] = "HTML"
        if buttons:
            p["reply_markup"] = {"inline_keyboard": buttons}
        try:
            return self.api("sendMessage", **p).get("result", {}).get("message_id")
        except Exception as e:
            log(f"бот {self.aid}: не отправилось ({str(e)[:100]})")
            return None

    def send_video(self, path: Path, caption: str):
        body, ctype = _multipart({"chat_id": self.owner, "caption": caption[:1000], "supports_streaming": "true"},
                                 "video", path)
        return self._post("sendVideo", body, {"Content-Type": ctype}, 300).get("result", {}).get("message_id")

    # ---- пачка роликов на телефон
    def send_batch(self, manual: bool = False) -> str:
        a = self.a
        if not a or not self.owner:
            return "бот ещё не привязан — напиши ему /start"
        if not phone_mode(a):
            if manual:
                self.say(f"«{a['name']}» сейчас публикует сам. Включить публикацию через телефон?",
                         [[{"text": "📱 Включить", "callback_data": "mode:1"}]])
            return "канал публикует сам (режим через телефон выключен)"
        with self.lock:
            self.last_batch = time.time()
            self.expire_old()
            cfg = read_settings(SETTINGS)
            need = int(cfg.get("PHONE_BATCH", "6") or 6) - len(phone_rows(self.aid, ("sent",)))
            slots = phone_slots(a, max(0, need))
            since = (dt.datetime.now() - dt.timedelta(hours=12)).isoformat(timespec="minutes")
            with olock:
                rest = {r[0] for r in odb.execute("SELECT clip_id FROM phone_posts WHERE agent=? AND status='skipped' "
                                                  "AND done_at>=?", (self.aid, since))}
            clips = [dict(c) for c in phone_ready_clips(a) if c["id"] not in rest and c["file"] and Path(c["file"]).exists()
                     and Path(c["file"]).stat().st_size < 49 * 1048576]
            clips = [dict(c, caption=rulecheck.caption(a, c["caption"] or "")) for c in rulecheck.passed(a, clips)]
            if not slots:
                if manual:
                    self.say("На ближайшие сутки все времена уже заняты ✅. Новые ролики пришлю, когда освободится время.")
                return "все времена на сутки заняты"
            if not clips:
                if manual:
                    self.say("Готовых роликов пока нет — агент монтирует. Пришлю, как будут.")
                return "нет готовых роликов"
            t = READY_TABLE[a["type"]]
            sent = 0
            if manual or len(slots) > 1:
                self.say(f"🎬 {a['name']}: присылаю {min(len(slots), len(clips))} ролик(ов). Для каждого: сохрани видео → "
                         "открой в Edits → «Субтитры» → вставь подпись → поставь в очередь на указанное время → "
                         "нажми «✅ Поставил в очередь».")
            for slot, c in zip(slots, clips):
                if db_write(a, f"UPDATE {t} SET status='phone' WHERE id=? AND status='ready'", (c["id"],)) != 1:
                    continue
                when = slot.strftime("%d.%m в %H:%M")
                day = "сегодня" if slot.date() == dt.date.today() else "завтра" if \
                    slot.date() == dt.date.today() + dt.timedelta(days=1) else slot.strftime("%A")
                try:
                    vid = self.send_video(Path(c["file"]), f"📅 Поставь на {day}, {when}\n⏱ {round(c['dur'] or 0)} сек")
                except Exception as e:
                    db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (c["id"],))
                    log(f"бот {self.aid}: видео не отправилось ({str(e)[:120]})")
                    continue
                with olock:
                    cur = odb.execute("INSERT INTO phone_posts(agent, clip_id, slot, status, sent_at, caption) "
                                      "VALUES(?,?,?,'sent',?,?)", (self.aid, c["id"], slot.isoformat(timespec="minutes"),
                                                                   dt.datetime.now().isoformat(timespec="minutes"),
                                                                   c["caption"] or ""))
                    odb.commit()
                    pid = cur.lastrowid
                cap = html_escape(c["caption"] or "")
                mid = self.say(f"✍️ Подпись (нажми на текст — скопируется):\n\n<code>{cap}</code>\n\n📅 <b>{day}, {when}</b>",
                               [[{"text": "✅ Поставил в очередь", "callback_data": f"ok:{pid}"}],
                                [{"text": "⏭ Не сейчас", "callback_data": f"skip:{pid}"},
                                 {"text": "🗑 Плохой ролик", "callback_data": f"del:{pid}"}]], html=True)
                phone_set(pid, msg_ids=json.dumps([vid, mid]))
                sent += 1
                time.sleep(1.5)
            if sent:
                log(f"бот {self.aid}: отправил на телефон {sent} ролик(ов)")
                staff_set("manager", f"{a['name']}: {sent} ролик(ов) отправлено на телефон", 30)
            return f"отправлено роликов: {sent}"

    def expire_old(self):
        """Ролик так и не поставили в очередь, а его время прошло больше часа назад — возвращаем его агенту."""
        a = self.a
        t = READY_TABLE[a["type"]]
        lim = (dt.datetime.now() - dt.timedelta(hours=1)).isoformat(timespec="minutes")
        for r in phone_rows(self.aid, ("sent",)):
            if r["slot"] < lim:
                db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (r["clip_id"],))
                phone_set(r["id"], status="expired", done_at=dt.datetime.now().isoformat(timespec="minutes"))

    # ---- кнопки
    def confirm(self, pid: int, action: str) -> str:
        with olock:
            r = odb.execute("SELECT * FROM phone_posts WHERE id=? AND agent=?", (pid, self.aid)).fetchone()
        if not r:
            return "Не нашёл этот ролик"
        r = dict(r)
        a = self.a
        t = READY_TABLE[a["type"]]
        now = dt.datetime.now().isoformat(timespec="minutes")
        if r["status"] != "sent":
            return {"scheduled": "Уже отмечен как стоящий в очереди", "skipped": "Уже возвращён агенту",
                    "deleted": "Уже удалён"}.get(r["status"], "Время этого ролика прошло — он вернулся агенту")
        if action == "ok":
            db_write(a, f"UPDATE {t} SET status='published', published_at=? WHERE id=? AND status IN ('phone','ready')",
                     (r["slot"] + ":00", r["clip_id"]))
            if t == "prepared":   # исходники из Telegram — тоже отмечаем, чтобы не было повторов
                for row in db_query(a, "SELECT video_ids FROM prepared WHERE id=?", (r["clip_id"],)):
                    for vid in json.loads(row["video_ids"] or "[]"):
                        db_write(a, "UPDATE videos SET status='uploaded', publish_at=? WHERE id=?", (r["slot"], vid))
            phone_set(pid, status="scheduled", done_at=now)
            log(f"{a['name']}: ролик [{r['clip_id']}] поставлен в очередь Edits на {r['slot'].replace('T', ' ')}")
            return f"✅ Отмечено: выйдет {r['slot'][8:10]}.{r['slot'][5:7]} в {r['slot'][11:16]}"
        if action == "skip":
            db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (r["clip_id"],))
            phone_set(pid, status="skipped", done_at=now)
            return "⏭ Вернул ролик агенту — пришлю его в другой раз"
        if action == "del":
            new = "rejected" if t == "clips" else "failed"
            db_write(a, f"UPDATE {t} SET status=?, note='удалён в боте' WHERE id=?", (new, r["clip_id"]))
            phone_set(pid, status="deleted", done_at=now)
            return "🗑 Удалил — этот ролик не выйдет"
        return "?"

    def mark_message(self, pid: int, text: str):
        with olock:
            r = odb.execute("SELECT msg_ids FROM phone_posts WHERE id=?", (pid,)).fetchone()
        ids = json.loads(r["msg_ids"] or "[]") if r else []
        if len(ids) > 1 and ids[1]:
            try:
                self.api("editMessageReplyMarkup", chat_id=self.owner, message_id=ids[1], reply_markup={"inline_keyboard": []})
                self.api("sendMessage", chat_id=self.owner, text=text, reply_to_message_id=ids[1])
            except Exception:
                self.say(text)

    def queue_text(self) -> str:
        rows = phone_rows(self.aid)
        if not rows:
            return "Очередь пуста. /more — прислать ролики."
        out = [f"📅 {self.a['name']} — очередь:"]
        for r in rows:
            icon = "✅" if r["status"] == "scheduled" else "⏳ ждёт подтверждения"
            out.append(f"{r['slot'][8:10]}.{r['slot'][5:7]} {r['slot'][11:16]} — {icon} · {(r['caption'] or '').split(chr(10))[0][:50]}")
        return "\n".join(out)

    def handle(self, text: str, chat_id):
        cmd = text.strip().split()[0].lower().split("@")[0] if text.strip() else ""
        a = self.a
        if cmd == "/start":
            if not self.owner:
                self.owner = str(chat_id)
                ometa(f"tg_owner:{self.aid}", self.owner)
                log(f"бот {self.aid}: владелец привязан")
            if str(chat_id) != str(self.owner):
                return
            self.say(f"Привет! Я бот канала «{a['name']}».\n\nКогда офис работает, я присылаю готовые ролики с временем и "
                     "подписью. Ты ставишь их в очередь в Edits и нажимаешь «✅ Поставил в очередь».\n\n"
                     "/more — прислать ролики сейчас\n/queue — что стоит в очереди\n/status — статистика канала\n"
                     "/auto — канал снова публикует сам\n/phone — публикую я через телефон")
            return
        if str(chat_id) != str(self.owner):
            return
        if cmd == "/more":
            res = self.send_batch(manual=True)
            if res.startswith("отправлено роликов: 0"):
                self.say("Новых роликов нет — все уже у тебя или агент ещё монтирует.")
        elif cmd == "/queue":
            self.say(self.queue_text())
        elif cmd == "/status":
            st = state_of(a)
            s = st["stats"]
            self.say(f"📊 {a['name']}\nвышло сегодня: {s['today']}\nготово впрок: {s['ready']}\nв очереди на поиск: {s['queue']}\n"
                     f"режим: {'📱 через телефон' if phone_mode(a) else '🤖 агент публикует сам'}\n"
                     f"агент: {'работает' if st['running'] else 'остановлен'}\n{st['activity_at'] or ''} {st['activity'] or ''}")
        elif cmd in ("/auto", "/phone"):
            self.say(self.set_mode(cmd == "/phone"))
        elif cmd == "/tiktok":
            if not tiktok_on(a):
                self.say("TikTok для этого канала выключен. Включить: в settings.txt офиса " f"TIKTOK_{a['id'].upper()}=1")
            elif not tiktok_send(self, force=1):
                self.say("Для TikTok пока нечего прислать — все готовые ролики уже у тебя.")
        else:
            self.say("Команды: /more /queue /status /tiktok /auto /phone")

    def set_mode(self, on: bool) -> str:
        a = self.a
        settings_update(a, "MANUAL_PUBLISH", "1" if on else "0")
        if agent_pids(a):
            restart_agent(a)
        if on:
            threading.Timer(20, self.send_batch).start()
            return ("📱 Включил: публикуешь ты через Edits. Агент перезапущен — он готовит ролики без вшитых субтитров. "
                    "Ролики, смонтированные раньше, ещё с субтитрами — их можно перемонтировать в офисе "
                    "(Команда → «Перемонтаж готовых»).")
        n = phone_cancel(a)
        return "🤖 Выключил: агент снова публикует сам." + (
            f" {n} ролик(ов), что я присылал, вернул агенту — он выложит их сам, в Edits ставить не нужно." if n else "")

    def loop(self):
        log(f"бот канала {self.aid} запущен" + ("" if self.owner else " — напиши ему /start"))
        while True:
            try:
                r = self.api("getUpdates", http_timeout=40, offset=self.offset, timeout=25)
                for u in r.get("result", []):
                    self.offset = u["update_id"] + 1
                    ometa(f"tg_offset:{self.aid}", self.offset)
                    if "message" in u and "text" in u["message"]:
                        self.handle(u["message"]["text"], u["message"]["chat"]["id"])
                    elif ("message" in u and str(u["message"]["chat"]["id"]) == str(self.owner)
                          and (u["message"].get("photo") or u["message"].get("document"))):
                        res = long_cover_from_tg(self, u["message"])
                        if res and res != "ok":
                            self.say(res)
                        elif not res:
                            self.say("Сейчас нет собранного длинного ролика, который ждёт обложку.")
                    elif "callback_query" in u:
                        cq = u["callback_query"]
                        if str(cq["message"]["chat"]["id"]) != str(self.owner):
                            continue
                        act, _, arg = cq.get("data", "").partition(":")
                        if act == "lpub":
                            it_ = next((x for x in long_list(self.aid) if x["id"] == arg), None)
                            if not it_ or it_.get("status") != "built":
                                msg = "Этот ролик уже загружается или загружен"
                            else:
                                bg(long_publish, self.a, arg)
                                t_ = read_settings(SETTINGS).get("YT_LONG_TIME", "").strip()
                                msg = "⬆ Загружаю на YouTube" + (f", выйдет в {t_}" if t_ else "") + " — напишу, когда готово"
                            try:
                                self.api("answerCallbackQuery", callback_query_id=cq["id"], text=msg[:190])
                                self.api("editMessageReplyMarkup", chat_id=self.owner,
                                         message_id=cq["message"]["message_id"], reply_markup={"inline_keyboard": []})
                            except Exception:
                                pass
                            self.say(msg)
                            continue
                        if act == "mode":
                            msg = self.set_mode(arg == "1")
                        elif act in ("ttok", "ttskip"):
                            msg = tiktok_confirm(self, int(arg or 0), act)
                        else:
                            msg = self.confirm(int(arg or 0), act)
                        try:
                            self.api("answerCallbackQuery", callback_query_id=cq["id"], text=msg[:190])
                        except Exception:
                            pass
                        if act in ("ttok", "ttskip"):
                            tiktok_mark(self, int(arg or 0), msg)
                        elif act != "mode":
                            self.mark_message(int(arg or 0), msg)
                        else:
                            self.say(msg)
            except Exception as e:
                # одиночные обрывы (WinError 10054) — норма для долгого ожидания; пишем только про долгое отсутствие связи
                self.errs = getattr(self, "errs", 0) + 1
                self.down_since = getattr(self, "down_since", 0) or time.time()
                if time.time() - self.down_since > 600 and not getattr(self, "down_said", False):
                    self.down_said = True
                    log(f"бот {self.aid}: нет связи с Telegram уже 10 минут ({str(e)[:90]}) — продолжаю пробовать")
                time.sleep(3)
                continue
            if getattr(self, "down_said", False):
                log(f"бот {self.aid}: связь с Telegram восстановлена")
            self.errs, self.down_since, self.down_said = 0, 0, False
            if self.owner and time.time() - getattr(self, "last_tt", 0) > 3600:
                self.last_tt = time.time()
                try:
                    tiktok_send(self)
                except Exception as e:
                    log(f"бот {self.aid}: TikTok — {str(e)[:120]}")
            # пока офис работает — раз в час дозаполняем очередь на сутки вперёд
            if self.owner and time.time() - self.last_batch > 3600:
                try:
                    self.send_batch()
                except Exception as e:
                    log(f"бот {self.aid}: пачка не отправилась ({str(e)[:120]})")
                    self.last_batch = time.time()


# ---------------------------------------------------------------- TikTok через бота канала
# У TikTok нет безопасной автозагрузки (сторонние загрузчики с логином — риск бана), поэтому так:
# бот канала каждый день присылает TIKTOK_PER_DAY готовых роликов с подписью и хэштегами для TikTok,
# ты выкладываешь их из приложения TikTok (можно запланировать в TikTok Studio) и жмёшь «✅ Выложил в TikTok».
with olock:
    odb.execute("""CREATE TABLE IF NOT EXISTS tiktok_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, clip_id INTEGER,
        status TEXT DEFAULT 'sent', sent_at TEXT, done_at TEXT, caption TEXT, msg_ids TEXT)""")
    odb.commit()
for _col in ("slot TEXT", "note TEXT", "tt_id TEXT", "views INTEGER", "likes INTEGER", "stats_at TEXT"):
    try:
        with olock:
            odb.execute(f"ALTER TABLE tiktok_posts ADD COLUMN {_col}"); odb.commit()
    except sqlite3.OperationalError:
        pass
TT_DIR = BASE / "tiktok"
TT_STATE = {"installing": False, "msg": "", "login": {}, "busy": False, "fails": {}, "pause_until": {}, "live": {}}
TT_LOCK = threading.Lock()
TT_TAGS = {"rehab": "#лайфрехаб #рехаб #liferehab #реалити #рекомендации",
           "comedy": "#юмор #приколы #смешно #рекомендации"}
TT_TIMES = ["18:00", "21:00", "13:00", "16:00", "11:00"]   # когда в TikTok больше всего зрителей


def tiktok_on(a: dict) -> bool:
    return read_settings(SETTINGS).get(f"TIKTOK_{a['id'].upper()}", "1" if a.get("type") == "rehab" else "0") == "1"


def _credit(caption: str) -> str:
    """Строка с автором ролика (у юмор-канала — ролики по лицензии Creative Commons: автора указывать обязательно)."""
    m = re.search(r"(?m)^\s*(🎬[^\n]*|©[^\n]*)$", caption or "")
    return m.group(1).strip() if m else ""


def tiktok_caption(a: dict, caption: str) -> str:
    """Подпись Instagram → TikTok: без инстаграмных хэштегов, свои хэштеги TikTok в конце."""
    cfg = read_settings(SETTINGS)
    tags = cfg.get(f"TIKTOK_TAGS_{a['id'].upper()}", TT_TAGS.get(a.get("type"), "#рекомендации"))
    cr = _credit(caption)
    caption = "\n".join(l for l in (caption or "").split("\n") if l.strip() != cr) if cr else caption
    text = re.sub(r"(?:^|\s)#[\w\d_]+", "", caption or "").strip()
    # упоминания из Instagram (@centr_life и т.п.) в TikTok не нужны — убираем строку с ними целиком
    text = "\n".join(l for l in text.split("\n") if not re.search(r"@[\w.]{3,}", l)).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    return (text + ("\n" + cr if cr else "") + "\n\n" + tags).strip()[:2000]


def _tt_restore():
    """После обновления офиса на ходу не начинаем заново ломиться в TikTok: помним паузу и режим «публикую сам»."""
    try:
        with olock:
            rows = odb.execute("SELECT key, value FROM meta WHERE key LIKE 'tt_live:%' OR key LIKE 'tt_pause:%'").fetchall()
        for k, v in rows:
            kind, aid = k.split(":", 1)
            if kind == "tt_pause":
                TT_STATE["pause_until"][aid] = float(v or 0)
    except Exception:
        pass


_tt_restore()
if ometa("owner_tasks_dedup1") != "done":   # 54 повтора одних и тех же 3 вопросов → оставляем по одному
    ometa("owner_tasks_dedup1", "done")
    with olock:
        _rows = odb.execute("SELECT id, title FROM tasks WHERE status!='done' AND title LIKE '💡%' ORDER BY id").fetchall()
        _keep = []
        for _r in _rows:
            _c = _task_core(_r["title"])
            _dup = next((k for k in _keep if _similar(_c, k[1]) >= 0.45), None)
            if _dup:
                odb.execute("UPDATE tasks SET status='done', result=?, done_at=? WHERE id=?",
                            (f"повтор задачи #{_dup[0]}", dt.datetime.now().isoformat(timespec="minutes"), _r["id"]))
            else:
                _keep.append((_r["id"], _c))
        odb.commit()
if ometa("tt_series_fix2") != "done":     # серия «На тренировке» целиком заново: 1/4 → 2/4 → 3/4 → 4/4
    with olock:
        odb.execute("UPDATE tiktok_posts SET status='failed', note='серия заново по порядку' "
                    "WHERE agent='rehab' AND clip_id IN (71, 72, 73, 74) AND status IN ('scheduled','done','check')")
        odb.execute("CREATE TABLE IF NOT EXISTS tiktok_caps (agent TEXT, clip_id INTEGER, caption TEXT, speech TEXT, "
                    "created TEXT, PRIMARY KEY(agent, clip_id))")
        odb.execute("DELETE FROM tiktok_caps WHERE agent='rehab' AND clip_id IN (71, 72, 73, 74)")
        odb.commit()
    ometa("tt_series_fix1", "done")
    ometa("tt_series_fix2", "done")
    ometa("tt_pause:rehab", str(int(time.time() + 45 * 60)))
    TT_STATE["pause_until"]["rehab"] = time.time() + 45 * 60
if ometa("tt_series_fix1") != "done":      # «На тренировке» 3/4 и 4/4 ушли раньше 2/4 — перезальём по порядку
    with olock:
        odb.execute("UPDATE tiktok_posts SET status='failed', note='серия не по порядку — перезалить' "
                    "WHERE agent='rehab' AND clip_id IN (73, 74) AND status IN ('scheduled','done')")
        odb.execute("CREATE TABLE IF NOT EXISTS tiktok_caps (agent TEXT, clip_id INTEGER, caption TEXT, speech TEXT, "
                    "created TEXT, PRIMARY KEY(agent, clip_id))")
        odb.execute("DELETE FROM tiktok_caps WHERE agent='rehab' AND clip_id IN (72, 73, 74)")   # подписи — с номером части
        odb.commit()
    ometa("tt_series_fix1", "done")
if ometa("tt_bot_cleanup") != "done":     # ролики, что ушли в бота вручную, снова отдаём автозагрузке
    with olock:
        odb.execute("UPDATE tiktok_posts SET status='failed', note='вернул в автозагрузку' WHERE status='sent'")
        odb.commit()
    ometa("tt_bot_cleanup", "done")


def tt_python() -> Path:
    return TT_DIR / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")


def tt_ready() -> bool:
    return tt_python().exists() and (TT_DIR / "installed.ok").exists()


def tt_logged(aid: str) -> bool:
    f = TT_DIR / aid / "cookies.txt"
    return f.exists() and "sessionid" in f.read_text(encoding="utf-8", errors="ignore")


def login_status(platform: str, aid: str) -> tuple[bool, str]:
    """Статус входа для страницы: (вход сохранён?, текст). Текст сначала из идущего/последнего входа в этом запуске офиса,
    иначе — с диска (сессия переживает перезапуск и обновление офиса, а сообщения в памяти — нет)."""
    if platform == "tiktok":
        ok, mem = tt_logged(aid), TT_STATE["login"].get(aid, "")
        f = TT_DIR / aid / "cookies.txt"
    else:
        yl = yt_logged(aid)
        ok, mem = bool(yl), YT_STATE["login"].get(aid, "")
        f = YT_DIR / aid / "login.json"
    if mem and not (mem.startswith("✅") and ok):
        return ok, mem                       # вход идёт сейчас или последний вход не удался — это важнее
    if not ok:
        return False, "ещё не входил"
    try:
        when = dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
    except Exception:
        when = ""
    if platform == "tiktok":
        return True, f"✅ вход сохранён{' · ' + when if when else ''}"
    yl = yt_logged(aid)
    who = yl.get("name") or yl.get("channel") or ""
    return True, f"✅ вход сохранён{': ' + who if who else ''}{' · ' + when if when else ''}"


# ---------------------------------------------------------------- вход в Instagram (данные — только на ПК пользователя)
IG_LOGIN_MSG: dict[str, str] = {}


def ig_logged(a: dict) -> bool:
    return (Path(a["folder"]) / "data" / "instagram_session.json").exists()


def _ig_last_login(a: dict) -> tuple[str, str]:
    """Настоящий результат последнего входа в Instagram из журнала агента: ('ok'|'fail'|'unknown', строка)."""
    logn = a.get("log") or (r"data\comedy.log" if a.get("script") == "comedy.py" else r"data\agent.log")
    try:
        lines = tail(apath(a, logn), 120000)
    except Exception:
        return ("unknown", "")
    ok_rx = ("вход выполнен", "вошёл по сохранённой сессии", "вход по сохранённой сессии")
    bad_rx = ("login_required", "сессия больше не действует", "не пускает в аккаунт",
              "сессия instagram истекла", "challenge", "checkpoint", "clientunauthorized", "два фактор", "2fa")
    for ln in reversed(lines):
        low = ln.lower()
        if "instagram" in low or "сесси" in low or "login" in low:
            if any(x in ln for x in ok_rx):
                return ("ok", ln.strip()[-200:])
            if any(x in low for x in bad_rx):
                return ("fail", ln.strip()[-200:])
    return ("unknown", "")


def ig_status(a: dict) -> dict:
    s = read_settings(apath(a, "settings.txt"))
    state, note = _ig_last_login(a)
    logged = (state == "ok") if state != "unknown" else ig_logged(a)
    return {"id": a["id"], "name": a["name"], "logged": logged, "state": state, "note": note,
            "user": a.get("instagram") or s.get("IG_USERNAME", ""),
            "has_creds": bool(s.get("IG_PASSWORD") or s.get("IG_SESSIONID")),
            "login": IG_LOGIN_MSG.get(a["id"], "")}


def ig_set_creds(a: dict, username: str, password: str, sessionid: str = ""):
    """Пишет логин/пароль Instagram в settings.txt агента (на ПК пользователя), пароль и сессия — шифрованные (DPAPI).
    Никуда не отправляется и в журнал не пишется."""
    p = apath(a, "settings.txt")
    text = p.read_text(encoding="utf-8-sig", errors="replace") if p.exists() else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(nl)

    def setk(key: str, val: str, secret: bool):
        v = secure.enc(val) if (secret and val and secure.IS_WIN) else val
        for i, l in enumerate(lines):
            if re.match(rf"\s*{re.escape(key)}\s*=", l):
                lines[i] = f"{key}={v}"
                return
        while lines and lines[-1] == "":
            lines.pop()
        lines.append(f"{key}={v}")

    if username:
        setk("IG_USERNAME", username, False)
    if password:
        setk("IG_PASSWORD", password, True)
    if sessionid:
        setk("IG_SESSIONID", sessionid, True)
    if not lines or lines[-1] != "":
        lines.append("")
    p.write_text(nl.join(lines), encoding="utf-8")


def ig_login(aid: str, username: str = "", password: str = "", sessionid: str = "") -> str:
    a = agent_by_id(aid)
    if not a:
        return "Нет такого канала"
    if username or password or sessionid:
        try:
            ig_set_creds(a, (username or "").strip(), password or "", (sessionid or "").strip())
        except Exception as e:
            return f"Не удалось сохранить данные входа: {e}"
    IG_LOGIN_MSG[aid] = ("🔑 Открыл окно входа в Instagram на этом ПК. Если Instagram попросит код — он придёт в приложение "
                         "или по SMS, введи его прямо в этом окне. Когда окно напишет, что вход выполнен — закрой его.")
    start_agent(a, ["--login"])
    log(f"{a['name']}: открыт вход в Instagram")
    threading.Thread(target=_relaunch_after_login, args=(a,), daemon=True).start()
    return IG_LOGIN_MSG[aid]


def _relaunch_after_login(a: dict):
    """После окна входа в Instagram агент сам возвращается к работе — не нужно жать «Запустить» вручную."""
    time.sleep(8)
    t0 = time.time()
    while time.time() - t0 < 30 * 60 and agent_pids(a, main_only=False):
        if agent_pids(a):            # основной режим уже работает (например, его запустили вручную)
            return
        time.sleep(4)
    if not agent_pids(a):
        log(f"{a['name']}: вход в Instagram закрыт — снова запускаю агента")
        start_agent(a)


def tt_auto(a: dict) -> bool:
    """Офис сам загружает в TikTok Studio (если установлен загрузчик и выполнен вход). Иначе — через бота."""
    mode = read_settings(SETTINGS).get(f"TIKTOK_MODE_{a['id'].upper()}", "auto")
    return mode == "auto" and tt_ready() and tt_logged(a["id"])


def tiktok_install() -> bool:
    """Модуль соцсетей (вход и публикация через браузер): один на TikTok, YouTube и Instagram. Ставится сам при первом входе."""
    if TT_STATE["installing"]:
        return False
    TT_STATE.update(installing=True, msg="⏳ Ставлю модуль соцсетей: готовлю Python…")
    TT_DIR.mkdir(exist_ok=True)
    lg = TT_DIR / "install.log"
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(BASE / "tts" / "python"), UV_CACHE_DIR=str(BASE / "tts" / "uv_cache"), UV_HTTP_TIMEOUT="60", PYTHONIOENCODING="utf-8")
    kw = dict(stdin=subprocess.DEVNULL, creationflags=0x08000000 if IS_WIN else 0, env=env)
    n = "uv.exe" if IS_WIN else "uv"
    uv = next((p for p in [BASE / "runtime" / "uv" / n, *(BASE / "tts" / "uvpkg").rglob(n)] if p.is_file()), None) or shutil.which("uv")
    try:
        with open(lg, "w", encoding="utf-8") as lf:
            def run(cmd, timeout, what=""):
                lf.write(f"{dt.datetime.now():%H:%M:%S} $ " + " ".join(map(str, cmd)) + "\n")
                lf.flush()
                t0 = time.time()
                try:
                    p = subprocess.Popen([str(c) for c in cmd], stdout=lf, stderr=lf, **kw)
                except OSError as e:
                    lf.write(f"{e}\n")
                    return False
                while p.poll() is None:
                    n = int(time.time() - t0)
                    if what:                         # видно, что работа идёт, а не застряла
                        TT_STATE["msg"] = f"⏳ Ставлю модуль соцсетей: {what} · {n // 60}:{n % 60:02d}"
                    if n > timeout:
                        lf.write(f"дольше {timeout} с — прерываю\n")
                        studio_ws.kill_tree(p.pid)
                        return False
                    time.sleep(0.5)
                return p.returncode == 0

            def works():
                return tt_python().exists() and run([tt_python(), "-c", "import sys"], 60)
            pkgs, get = ["tiktok-uploader", "instagrapi", "pillow"], "скачиваю (~100 МБ)"
            base = next((x for x in (Path(sys.base_prefix) / ("python.exe" if IS_WIN else "bin/python3"), office_python()) if x.is_file()), office_python())
            if not works():
                ok = False
                # сначала uv с Python самого офиса — секунды и без интернета; дальше запасные способы: на части ПК один из них даёт нерабочий Python
                for cmd, lim in ([([uv, "venv", "--python", base, TT_DIR / "venv"], 120)] if uv else []) + [([office_python(), "-m", "venv", TT_DIR / "venv"], 420)] \
                        + ([([uv, "venv", "--seed", "--python", "3.11", TT_DIR / "venv"], 600)] if uv else []):
                    shutil.rmtree(TT_DIR / "venv", ignore_errors=True)
                    if ok := run(cmd, lim, "готовлю Python") and works():
                        break
                if not ok:
                    raise RuntimeError("не получилось подготовить Python для модуля")
            ok = bool(uv) and run([uv, "pip", "install", "--python", tt_python(), "--upgrade", "pip", *pkgs], 900, get)
            if not ok:
                run([tt_python(), "-m", "ensurepip"], 180, get)
                ok = run([tt_python(), "-m", "pip", "install", "--upgrade", *pkgs], 1500, get)
            if not ok or not run([tt_python(), "-c", "import playwright.sync_api, tiktok_uploader"], 180, "проверяю"):
                raise RuntimeError("модуль не скачался — проверь интернет (или включи VPN) и нажми ещё раз")
        (TT_DIR / "installed.ok").write_text(dt.datetime.now().isoformat(timespec="minutes"), encoding="utf-8")
        TT_STATE["msg"] = "✅ модуль соцсетей установлен"
        log("Соцсети: модуль установлен")
        return True
    except Exception as e:
        TT_STATE["msg"] = f"⚠️ Модуль соцсетей не поставился: {str(e)[:200]}. Подробности: {lg}"
        log(f"Соцсети, установка модуля: {e}")
        return False
    finally:
        TT_STATE["installing"] = False


def soc_prepare(w: dict):
    """Цех создан и публикует в соцсети — модуль ставим сразу, тогда «Подключить» открывает окно без ожидания."""
    p = w.get("publish") or {}
    if any(p.get(k) for k in SOC_NAMES) and not tt_ready() and not TT_STATE["installing"] and browser_found():
        log("Соцсети: готовлю модуль заранее, чтобы вход открылся сразу")
        bg(tiktok_install)


SOC_NAMES = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}
SOC_BUSY: set[str] = set()                      # «платформа:id», для которых вход идёт прямо сейчас


def browser_found() -> str:
    """Chrome или Edge на этом ПК: в нём владелец входит в соцсети и через него офис публикует."""
    if not IS_WIN:
        return next((x for x in ("google-chrome", "chrome", "chromium") if shutil.which(x)), "")
    roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    for nm, rel in (("Chrome", r"Google\Chrome\Application\chrome.exe"), ("Edge", r"Microsoft\Edge\Application\msedge.exe")):
        if any(r and (Path(r) / rel).is_file() for r in roots) or (nm == "Chrome" and shutil.which("chrome")):
            return nm
    return ""


def soc_msg(platform: str, aid: str, msg: str):
    if platform == "instagram":
        IG_LOGIN_MSG[("ws:" + aid) if studio_ws.ws_get(aid) else aid] = msg
    else:
        (TT_STATE if platform == "tiktok" else YT_STATE)["login"][aid] = msg


def soc_human(msg: str) -> str:
    """Ответ браузера — человеческими словами, без простыни журналов."""
    if re.search(r"has been closed|Target (page|closed)|existing browser session|launch_persistent_context", str(msg)):
        return "браузер закрылся раньше времени. Закрой все окна входа, подожди 10 секунд и нажми «Ещё раз»"
    if re.search(r"ERR_(INTERNET|NAME|CONNECTION|TIMED|PROXY)|Timeout \d+ms", str(msg)):
        return "страница не открылась — проверь интернет (или VPN) и нажми «Ещё раз»"
    return (str(msg).strip().splitlines() or ["не получилось"])[0][:260]


def social_login(platform: str, aid: str, fn) -> str:
    """Вход одной кнопкой: нет модуля — ставим сами и сразу открываем окно входа. Ход и причина отказа видны в карточке."""
    key, name = f"{platform}:{aid}", SOC_NAMES[platform]
    if key in SOC_BUSY:
        return f"Вход в {name} уже идёт — смотри открытое окно браузера (оно могло оказаться за окном офиса)"
    if not browser_found():
        soc_msg(platform, aid, "⚠️ На этом ПК нет Google Chrome и Microsoft Edge. Установи Chrome (google.com/chrome) и нажми «Войти» ещё раз")
        return "Нужен браузер Google Chrome — установи его и нажми ещё раз"
    SOC_BUSY.add(key)
    first = not tt_ready()
    soc_msg(platform, aid, "⏳ Ставлю модуль соцсетей (один раз)…" if first else "⏳ Открываю окно браузера…")

    def go():
        try:
            if first:
                if not TT_STATE["installing"]:
                    tiktok_install()
                t0 = time.time()
                while TT_STATE["installing"] and time.time() - t0 < 2700:   # уже ставит другой вход — ждём его
                    time.sleep(1)
                if not tt_ready():
                    soc_msg(platform, aid, TT_STATE["msg"] if TT_STATE["msg"].startswith("⚠️") else "⚠️ Модуль соцсетей не поставился — нажми ещё раз")
                    return
            fn(aid)
        except Exception as e:
            soc_msg(platform, aid, f"⚠️ вход не получился: {str(e)[:200]}")
            log(f"{name} вход ({aid}): {e}")
        finally:
            SOC_BUSY.discard(key)
    bg(go)
    return ("Сначала сам поставлю модуль соцсетей (1–5 минут), потом открою окно " + name + ". Ход видно в карточке"
            if first else f"Открываю окно {name} — войди в аккаунт")


def social_state(aid: str) -> dict:
    """Карточка «Соцсети»: по каждой сети — подключена ли, что происходит сейчас и что делать."""
    out, w_ = [], studio_ws.ws_get(aid)
    for p, name in SOC_NAMES.items():
        busy = f"{p}:{aid}" in SOC_BUSY
        if p == "instagram":
            ok = bool(w_ and ws_ig_sessionid(aid))
            msg = IG_LOGIN_MSG.get("ws:" + aid, "") or ("✅ аккаунт подключён" if ok else "")
        else:
            ok, msg = login_status(p, aid)
        if busy and TT_STATE["installing"]:
            msg = TT_STATE["msg"]
        elif busy and p != "youtube" and msg == "⏳ Открываю окно браузера…" and (TT_DIR / (aid if p == "tiktok" else f"ig_ws_{aid}") / "stage.txt").exists():
            msg = f"🔑 Окно {name} открыто — войди в аккаунт, оно закроется само (до 15 минут). Не видно окна — оно за окном офиса"
        elif busy and p == "youtube":
            try:
                if (YT_DIR / aid / "stage.txt").read_text(encoding="utf-8").strip() == "check":
                    msg = "🔎 Окно закрыто — проверяю вход (до минуты)…"
            except OSError:
                pass
        out.append({"id": p, "name": name, "ok": ok, "busy": busy, "msg": "" if msg == "ещё не входил" else msg,
                    "bad": not busy and msg.startswith("⚠️")})
    return {"nets": out, "module": tt_ready(), "browser": browser_found()}


def tt_run(args: list[str], timeout: int, cover: str = "", allow: bool = False, first: bool = False) -> dict:
    """first — обложка уже первым кадром ролика: окно обложки TikTok не поддалось — публикуем всё равно, обложкой станет он."""
    cfg = read_settings(SETTINGS)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", TIKTOK_WINDOW=cfg.get("TIKTOK_WINDOW", "hidden"),
               TIKTOK_ALLOW_SCHEDULE="1" if allow else cfg.get("TIKTOK_ALLOW_SCHEDULE", "0"),
               TIKTOK_USER=cfg.get(f"TIKTOK_USER_{args[1].upper()}", "") if len(args) > 1 else "")
    if len(args) > 1:       # одна обложка канала на все ролики TikTok (TT_COVER_<КАНАЛ>=путь к картинке)
        cov = (cfg.get(f"TT_COVER_{args[1].upper()}") or "").strip()
        if cov:
            env["TIKTOK_COVER"] = str(Path(cov) if Path(cov).is_absolute() else BASE / cov)
        # метка места в TikTok: по умолчанию БЕЗ метки (с «Москвой» просмотров не прибавилось — стало хуже).
        # Нужна метка конкретному каналу — TT_LOCATION_<КАНАЛ>=город в settings.txt.
        env["TIKTOK_LOCATION"] = cfg.get(f"TT_LOCATION_{args[1].upper()}", "")
    if cover and Path(cover).is_file():      # обложка конкретного ролика (цех) — важнее общей обложки канала
        env["TIKTOK_COVER"] = cover
    if first:
        env["TIKTOK_COVER_REQUIRED"] = "0"
    st = BASE / "tiktok" / (args[1] if len(args) > 1 else "x") / "upload_state.json"
    if args[0] == "upload":
        st.unlink(missing_ok=True)
        timeout = max(timeout, 1800)           # слабый интернет: ролик грузится долго, обрывать его на середине нельзя
    try:
        return run_worker([str(tt_python()), str(BASE / "tiktok_worker.py")] + args, timeout, env)
    except subprocess.TimeoutExpired:
        if args[0] != "upload":
            raise
        d = studio_ws.rj(st, {})
        return {"ok": False, "maybe_posted": bool(d.get("clicked")),
                "msg": "кнопку «Опубликовать» нажал, но ответа не дождался — проверь TikTok Studio" if d.get("clicked") else
                f"TikTok не ответил за {timeout // 60} минут (шаг: {d.get('step') or 'запуск браузера'}) — ролик не вышел"}


def run_worker(cmd: list[str], timeout: int, env: dict) -> dict:
    """Загрузчик в отдельном процессе. Не уложился — закрываем вместе с его браузером: иначе окно держало профиль канала,
    а офис ждал его вывод вечно, и вся очередь публикаций стояла."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
                         stdin=subprocess.DEVNULL, creationflags=0x08000000 if IS_WIN else 0, start_new_session=not IS_WIN)
    try:
        so, se = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        studio_ws.kill_tree(p.pid)
        try:
            p.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        raise
    for line in reversed((so or "").strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"ok": False, "msg": ((se or so or "нет ответа").strip().splitlines() or ["?"])[-1][:300]}


def soc_first_login(platform: str, aid: str, was: bool, ok: bool):
    """Первый вход цеха в соцсеть — сразу включаем туда публикацию: иначе «подключено, но ничего не выходит».
    Ролики, которые ждали только входа, публикуются сами."""
    w_ = studio_ws.ws_get(aid)
    if not ok or not w_:
        return
    if not was and not (w_.get("publish") or {}).get(platform):
        studio_ws.ws_update(aid, {"publish": {platform: True}})
    for it in studio_ws.items(aid):
        if it.get("status") == "needs_login" and f"{platform}:" in str(it.get("error", "")):
            it.update(status="pub_wait", pub_at=dt.datetime.now().isoformat(timespec="minutes"), tries=0, error="")
            studio_ws.item_save(aid, it)
    repost.login_ok(aid, platform)
    ahead.login_ok(aid, platform)


IG_PY_LOCK = threading.Lock()


def ig_python() -> Path | None:
    """Python с instagrapi для публикации Reels: из модуля соцсетей; нет — доставляем туда (раньше брали только у агентов,
    и у нового пользователя без агентов Instagram не работал вовсе)."""
    with IG_PY_LOCK:
        flags = 0x08000000 if IS_WIN else 0

        def has(py):
            try:
                return py.exists() and subprocess.run([str(py), "-c", "import instagrapi"], capture_output=True, timeout=90, creationflags=flags).returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                return False
        for a in load_agents():
            py = Path(a["folder"]) / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
            if has(py):
                return py
        if not tt_ready() or has(tt_python()):
            return tt_python() if tt_ready() else None
        with open(TT_DIR / "install.log", "a", encoding="utf-8") as lf:
            subprocess.run([str(tt_python()), "-m", "pip", "install", "instagrapi", "pillow"], stdout=lf, stderr=lf, stdin=subprocess.DEVNULL,
                           timeout=900, creationflags=flags)
        return tt_python() if has(tt_python()) else None


def tiktok_login(aid: str):
    """Открывает окно браузера с TikTok — владелец сам вводит логин, пароль, код. Офис только сохраняет сессию."""
    was = tt_logged(aid)
    if TT_LOCK.locked():
        TT_STATE["login"][aid] = "⏳ браузер сейчас занят загрузкой или другим входом — открою окно сразу после…"
    with TT_LOCK:      # один профиль браузера — вход и загрузка не могут идти одновременно
        (TT_DIR / aid / "stage.txt").unlink(missing_ok=True)
        TT_STATE["login"][aid] = "⏳ Открываю окно браузера…"
        try:
            res = tt_run(["login", aid], 1000)
        except Exception as e:
            res = {"ok": False, "msg": str(e)[:200]}
    TT_STATE["login"][aid] = ("✅ " if res["ok"] else "⚠️ ") + soc_human(res["msg"])
    soc_first_login("tiktok", aid, was, bool(res["ok"]))
    TT_STATE["fails"][aid] = 0
    TT_STATE["pause_until"][aid] = 0
    log(f"TikTok вход ({aid}): {res['msg']}")


def ws_ig_login(wid: str):
    """Свой Instagram-аккаунт цеха: окно браузера, владелец сам входит; сессия (sessionid) — шифрованно в папке цеха."""
    f = studio_ws.ws_dir(wid) / "ig_settings.txt"
    if not f.exists():
        f.write_text("IG_SESSIONID=\n", encoding="utf-8")
    IG_LOGIN_MSG["ws:" + wid] = "⏳ браузер сейчас занят загрузкой или другим входом — открою окно сразу после…" if TT_LOCK.locked() else "⏳ Открываю окно браузера…"
    with TT_LOCK:
        (TT_DIR / f"ig_ws_{wid}" / "stage.txt").unlink(missing_ok=True)
        IG_LOGIN_MSG["ws:" + wid] = "⏳ Открываю окно браузера…"
        try:
            subprocess.run([str(tt_python()), str(BASE / "ig_login.py"), str(f), "ws_" + wid], cwd=str(BASE), timeout=1000,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=0x08000000 if IS_WIN else 0)
        except Exception as e:
            log(f"Instagram цеха {wid}: {e}")
    sid = read_settings(f).get("IG_SESSIONID", "")
    if sid and not sid.startswith(secure.PREFIX):
        f.write_text(f"IG_SESSIONID={secure.enc(sid)}\n", encoding="utf-8")
        (studio_ws.ws_dir(wid) / "instagram_session.json").unlink(missing_ok=True)   # новая сессия — старую забываем
    if sid:                    # вошёл — сразу включаем публикацию Reels в этот аккаунт
        w_ = studio_ws.ws_get(wid)
        if w_ and (w_.get("publish") or {}).get("instagram_agent", "") in ("", "self"):
            studio_ws.ws_update(wid, {"publish": {"instagram": True, "instagram_agent": "self"}})
    IG_LOGIN_MSG["ws:" + wid] = "✅ вход в Instagram выполнен — цех публикует Reels в этот аккаунт" if sid else "⚠️ вход не выполнен — попробуй ещё раз"
    log(f"Instagram цеха {wid}: {'вход выполнен' if sid else 'вход не выполнен'}")
    if sid:
        soc_first_login("instagram", wid, True, True)
        ig_python()                                    # заранее готовим публикацию, чтобы первый ролик не ждал


def ws_ig_sessionid(wid: str) -> str:
    try:
        return secure.dec(read_settings(studio_ws.ws_dir(wid) / "ig_settings.txt").get("IG_SESSIONID", ""))
    except Exception:
        return ""


def tt_slots(a: dict, camp: bool = False) -> list[dt.datetime]:
    cfg = read_settings(SETTINGS)
    per_day = int(cfg.get("TIKTOK_PER_DAY", "2") or 0)
    ahead = int(cfg.get("TIKTOK_AHEAD_DAYS", "2") or 2)
    times = sorted(cfg.get(f"TIKTOK_TIMES_{a['id'].upper()}", ",".join(TT_TIMES[:per_day])).replace(" ", "").split(",")[:per_day])
    if camp:   # нарезки кампаний — своё расписание между обычными роликами, чтобы выходили сразу, а не через 2 дня
        times = sorted(cfg.get(f"TIKTOK_CAMP_TIMES_{a['id'].upper()}",
                               ",".join(f"{h:02d}:00" for h in range(1, 24, 2))).replace(" ", "").split(","))
        per_day = len(times)
    with olock:
        taken = {r[0][:16] for r in odb.execute("SELECT slot FROM tiktok_posts WHERE agent=? AND slot IS NOT NULL "
                                                "AND status IN ('scheduled','done','check')", (a["id"],))}
    soon = dt.datetime.now() + dt.timedelta(minutes=30)
    out = []
    if TT_STATE["live"].get(a["id"]):
        # отложенная публикация в TikTok Studio не получилась — публикуем сами, когда подошло время (если ПК включён)
        now = dt.datetime.now()
        for t in times:
            try:
                slot = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(t.zfill(5)))
            except ValueError:
                continue
            if slot <= now <= slot + dt.timedelta(minutes=90) and slot.isoformat(timespec="minutes") not in taken:
                out.append(slot)
        return out
    for d in range(ahead + 1):
        day = dt.date.today() + dt.timedelta(days=d)
        extra = [] if camp else [x for x in (ometa(f"tt_extra:{a['id']}:{day.isoformat()}") or "").split(",") if x]
        for t in list(times) + extra:       # extra — разовые доп. слоты на конкретный день (владелец просил заполнить)
            try:
                slot = dt.datetime.combine(day, dt.time.fromisoformat(t.zfill(5)))
            except ValueError:
                continue
            if slot > soon and slot.isoformat(timespec="minutes") not in taken:
                out.append(slot)
    return sorted(set(out))


def part_no(r) -> int:
    """Номер части серии («1/4» → 1), 0 — не серия."""
    m = re.match(r"\s*(\d+)\s*/\s*(\d+)", str(r.get("part") or "")) or \
        re.search(r"[Чч]асть\s*(\d+)\s*/\s*(\d+)", r.get("caption") or "")
    return int(m.group(1)) if m else 0


def tt_recover_series(a: dict):
    """Рехаб: если часть серии уже вышла в Instagram и её файл удалён, а остальные части ещё ждут TikTok —
    скачиваем НАШ же ролик из Instagram (через сессию агента), чтобы серия ушла в TikTok целиком."""
    if a.get("type") != "rehab":
        return
    with olock:
        on_tt = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN "
                                           "('scheduled','done','check')", (a["id"],))}
    since = (dt.datetime.now() - dt.timedelta(days=4)).isoformat(timespec="minutes")
    rows = [dict(r) for r in db_query(a, "SELECT id, video_ids, part, caption, file, status, ig_code, published_at "
                                         "FROM prepared WHERE part IS NOT NULL AND part<>'' AND created_at>=?", (since,))]
    series = {}
    for r in rows:
        series.setdefault(r["video_ids"], []).append(r)
    folder = Path(a["folder"])
    py = folder / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
    sess = folder / "data" / "instagram_session.json"
    if not py.exists() or not sess.exists():
        return
    for parts in series.values():
        if all(x["id"] in on_tt for x in parts):
            continue
        for x in parts:
            if x["id"] in on_tt or x["status"] != "published" or not x["ig_code"] or Path(x["file"]).exists():
                continue
            if ometa(f"tt_recover:{x['id']}") == "tried":
                continue
            ometa(f"tt_recover:{x['id']}", "tried")
            tmp = TT_DIR / a["id"] / "recover"
            tmp.mkdir(parents=True, exist_ok=True)
            code = ("import sys,time; from instagrapi import Client; cl=Client(); cl.load_settings(sys.argv[1]); "
                    "cl.delay_range=[2,5]; pk=cl.media_pk_from_code(sys.argv[2]); time.sleep(3); "
                    "p=cl.video_download(int(pk), sys.argv[3]); print('@@'+str(p))")
            try:
                r = subprocess.run([str(py), "-c", code, str(sess), x["ig_code"], str(tmp)], capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=300,
                                   creationflags=0x08000000 if IS_WIN else 0)
                got = next((l[2:].strip() for l in r.stdout.splitlines() if l.startswith("@@")), "")
                if got and Path(got).exists() and Path(got).stat().st_size > 50000:
                    Path(x["file"]).parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(got, x["file"])
                    log(f"{a['name']}: часть {x['part']} серии [{x['id']}] вернул из Instagram — пойдёт в TikTok по порядку")
                else:
                    log(f"{a['name']}: часть {x['part']} [{x['id']}] не скачалась из Instagram ({(r.stderr or '')[-150:]})")
            except Exception as e:
                log(f"{a['name']}: часть {x['part']} [{x['id']}] не скачалась — {str(e)[:120]}")


def tt_cleanup_files(a: dict):
    """Рехаб держит файлы после Instagram ради TikTok (TIKTOK_KEEP=1). Ушёл в TikTok — или прошло 3 дня — удаляем."""
    if a.get("type") != "rehab":
        return
    with olock:
        on_tt = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN "
                                           "('scheduled','done','check')", (a["id"],))}
    if yt_on(a):        # YouTube Shorts тоже берёт эти файлы — удаляем, когда ушёл и туда (или ролик не для YouTube)
        with olock:
            on_yt = {r[0] for r in odb.execute("SELECT clip_id FROM yt_posts WHERE agent=? AND status IN "
                                               "('scheduled','done','skipped')", (a["id"],))}
        kinds = {r["id"]: (r["kind"], str(r["note"] or "")) for r in db_query(a, "SELECT id, kind, note FROM prepared")}
        on_tt = {i for i in on_tt if i in on_yt or kinds.get(i, ("x", ""))[0] not in ("round", "regular", "clip")
                 or kinds.get(i, ("", ""))[1].startswith("campclip:")}
    old = (dt.datetime.now() - dt.timedelta(days=3)).isoformat(timespec="minutes")
    for r in db_query(a, "SELECT id, file, thumb, published_at FROM prepared WHERE status='published' AND file IS NOT NULL"):
        if Path(r["file"]).exists() and (r["id"] in on_tt or (r["published_at"] or "9") < old):
            Path(r["file"]).unlink(missing_ok=True)
            if r["thumb"]:
                Path(r["thumb"]).unlink(missing_ok=True)


def tt_series_bounds(a: dict) -> dict:
    """Для уже стоящих в TikTok частей серий: {(серия, часть): время выхода} — чтобы новые части встали между ними по порядку."""
    t = READY_TABLE.get(a.get("type"))
    with olock:
        rows = odb.execute("SELECT clip_id, slot FROM tiktok_posts WHERE agent=? AND status IN ('scheduled','done','check') "
                           "AND slot IS NOT NULL", (a["id"],)).fetchall()
    if not rows:
        return {}
    slot_by = {r[0]: r[1] for r in rows}
    try:
        info = db_query(a, f"SELECT id, video_ids, part, caption FROM {t} WHERE id IN ({','.join('?' * len(slot_by))})",
                        tuple(slot_by))
    except Exception:
        return {}
    return {(r["video_ids"], part_no(dict(r))): slot_by[r["id"]] for r in info if part_no(dict(r))}


# ---------------------------------------------------------------- Кампании нарезок (Prime Oracles и т.п.)
# Берём исходное видео с YouTube, находим самые яркие моменты, режем вертикальные клипы БЕЗ знака нашего канала
# и ставим их в TikTok-очередь канала первыми. Правила кампании (хэштег, упоминание, «не показывать финал») — в подписи
# и в отборе моментов. Ссылки на вышедшие ролики видны в окне TikTok — их подаёшь в кампанию сам.
with olock:
    odb.execute("""CREATE TABLE IF NOT EXISTS campaigns (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, url TEXT, title TEXT,
        name TEXT, rules TEXT, tags TEXT, mention TEXT, count INTEGER, status TEXT, note TEXT, created TEXT, ends TEXT)""")
    odb.execute("""CREATE TABLE IF NOT EXISTS camp_clips (id INTEGER PRIMARY KEY AUTOINCREMENT, campaign INTEGER, start REAL,
        end REAL, title TEXT, caption TEXT, file TEXT, status TEXT, created TEXT)""")
    for _col in ("series TEXT", "part INTEGER"):       # длинный момент из нескольких частей — выходят строго по порядку
        try:
            odb.execute(f"ALTER TABLE camp_clips ADD COLUMN {_col}")
        except sqlite3.OperationalError:
            pass
    odb.commit()
CAMP = {"running": None, "msg": "", "run": None}
import clipq  # noqa: E402
clipq.bind(globals())
import rulecheck  # noqa: E402
rulecheck.bind(globals())
SPOILER_RE = re.compile(r"вылет|выбыва|выбыл|покида[ею]т|уходит из шоу|победител|побеждает|выигра[лв]|финал|"
                        r"забира[ею]т (?:приз|деньги)|главный приз", re.I)


def _agent_py(a: dict) -> Path:
    py = Path(a["folder"]) / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
    return py if py.exists() else office_python()


def _ytdlp_py() -> Path:
    """Питон, в котором точно есть yt_dlp: сначала venv смехотерапии, потом остальные агенты, потом офис."""
    cands = []
    for _id in ("comedy", "rehab"):
        _a = agent_by_id(_id)
        if _a:
            cands.append(_agent_py(_a))
    cands += [p for p in (studio_ws.studio_py(),) if p.exists()]
    cands.append(Path(sys.executable))
    for py in cands:
        try:
            if subprocess.run([str(py), "-c", "import yt_dlp"], capture_output=True, timeout=60,
                              creationflags=0x08000000 if IS_WIN else 0).returncode == 0:
                return py
        except Exception:
            pass
    return cands[0]


def _vtt_segments(path: Path) -> list[tuple[float, float, str]]:
    """Автосубтитры YouTube (vtt) → [(начало, конец, текст)] без повторов «бегущей строки»."""
    def ts(x):
        h, m, s_ = x.replace(",", ".").split(":") if x.count(":") == 2 else ("0",) + tuple(x.split(":"))
        return int(h) * 3600 + int(m) * 60 + float(s_)
    out, last = [], ""
    for block in path.read_text(encoding="utf-8", errors="replace").split("\n\n"):
        m = re.search(r"([\d:.]+) --> ([\d:.]+)", block)
        if not m:
            continue
        text = " ".join(re.sub(r"<[^>]+>", "", l).strip() for l in block.split("\n")[1:] if l.strip() and "-->" not in l)
        text = re.sub(r"\s+", " ", text).strip()
        if not text or text == last:
            continue
        if last and text.startswith(last):
            text = text[len(last):].strip()
        last = re.sub(r"<[^>]+>", "", block.split("\n")[-1]).strip() or text
        if text:
            out.append((ts(m.group(1)), ts(m.group(2)), text))
    return out


def _vtt_words(path: Path) -> list[tuple[float, str]]:
    """Время каждого слова из автосубтитров YouTube (теги <00:00:01.234><c> слово</c>) — без распознавания речи."""
    def ts(x):
        h, m, s_ = x.split(":")
        return int(h) * 3600 + int(m) * 60 + float(s_)
    words = []
    for block in path.read_text(encoding="utf-8", errors="replace").split("\n\n"):
        m = re.search(r"([\d:.]+) --> ", block)
        if not m or "<c>" not in block:
            continue
        line = next((l for l in block.split("\n") if "<c>" in l), "")
        first = re.split(r"<", line, 1)[0].strip()
        if first:
            words.append((ts(m.group(1)), first))
        for t_, w in re.findall(r"<([\d:.]+)><c>([^<]*)</c>", line):
            if w.strip():
                words.append((ts(t_), w.strip()))
    import html as _h
    return [(t, _h.unescape(w)) for t, w in words if not w.startswith("[")]


def _ass_time(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _camp_ass(words: list[tuple[float, float, str]], hook: str, total: float, path: Path):
    """Субтитры .ass: крючок сверху на всё время + слова по 3, активное слово жёлтое."""
    head = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,Arial Black,74,&H00141414,&H00141414,&H0028CDFF,&H0028CDFF,1,0,0,0,100,100,0,-2,3,20,0,2,70,70,1490,204
Style: Cap,Arial Black,72,&H00FFFFFF,&H0000D7FF,&H00000000,&H64000000,1,0,0,0,100,100,0,0,1,7,3,8,60,60,1545,204

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"      # шрифт с кириллицей: иначе вместо букв «?»
    font = next((nm for nm, f in (("Arial Black", "ariblk.ttf"), ("Impact", "impact.ttf"), ("Arial", "arialbd.ttf"),
                                  ("Segoe UI", "segoeuib.ttf")) if (fonts / f).exists()), "Arial")
    head = head.replace("Arial Black", font)
    ev = []
    hook = re.sub(r"[^\u0000-\uFFFF\u2600-\u27BF]", "", hook or "").strip()   # эмодзи в шрифте нет — убираем с экрана
    if hook:
        ev.append(f"Dialogue: 1,{_ass_time(0)},{_ass_time(total)},Hook,,0,0,0,,{hook.upper()}")
    for i in range(0, len(words), 3):
        grp = words[i:i + 3]
        for k, (ws, we, _) in enumerate(grp):
            end = grp[k + 1][0] if k + 1 < len(grp) else min(we + 0.35, (words[i + 3][0] if i + 3 < len(words) else we + 0.35))
            txt = " ".join(("{\\c&H0000D7FF&}" + w.upper() + "{\\c&H00FFFFFF&}") if j == k else w.upper()
                           for j, (_, _, w) in enumerate(grp))
            ev.append(f"Dialogue: 0,{_ass_time(ws)},{_ass_time(end)},Cap,,0,0,0,,{txt}")
    path.write_text(head + "\n".join(ev) + "\n", encoding="utf-8")


def _camp_render(src: Path, segments: list[tuple[float, float]], hook: str, all_words: list[tuple[float, str]],
                 work: Path, out: Path, nw: int) -> bool:
    """Быстрая сборка клипа ffmpeg: куски (можно не по порядку) → вертикаль с размытым фоном → субтитры и крючок."""
    parts, words, shift = [], [], 0.0
    for n, (a, b) in enumerate(segments):
        part = work / f"_part{n}.mp4"
        clipq.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{a:.2f}", "-to", f"{b:.2f}", "-i", str(src),
                        "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=30",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "-ac", "2",
                        "-b:a", "160k", str(part)], timeout=900, creationflags=nw)
        if not part.exists():
            return False
        parts.append(part)
        seg_words = [(t, w) for t, w in all_words if a <= t < b]
        for k, (t, w) in enumerate(seg_words):
            nxt = seg_words[k + 1][0] if k + 1 < len(seg_words) else min(t + 0.6, b)
            words.append((t - a + shift, nxt - a + shift, w))
        shift += b - a
    lst = work / "_parts.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    joined = work / "_joined.mp4"
    clipq.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst.name, "-c", "copy",
                    joined.name], cwd=str(work), timeout=600, creationflags=nw)
    if read_settings(SETTINGS).get("CAMP_SUBS", "1") != "1":   # CAMP_SUBS=0 — без наших субтитров (только крючок)
        words = []
    words = [(t0, t1, re.sub(r"[^0-9A-Za-zА-Яа-яЁё%$€№.,!?:\-]", "", w)) for t0, t1, w in words]   # только буквы и цифры
    words = [x for x in words if x[2]]
    _camp_ass(words, hook, shift, work / "_subs.ass")
    # крупный план: берём середину кадра (CAMP_ZOOM % ширины) — картинка занимает ~половину экрана, а не треть
    try:
        zoom = min(100, max(40, int(read_settings(SETTINGS).get("CAMP_ZOOM", "64") or 64))) / 100
    except ValueError:
        zoom = 0.64
    vf = ("[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:2,eq=brightness=-0.08[bg];"
          f"[0:v]crop=trunc(iw*{zoom:.2f}/2)*2:ih,scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2+40,ass=_subs.ass[v]")
    r_ = clipq.run(["ffmpeg", "-y", "-loglevel", "error", "-i", joined.name, "-filter_complex", vf, "-map", "[v]", "-map",
                         "0:a", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
                         "-movflags", "+faststart", str(out.resolve())], cwd=str(work), timeout=1800, creationflags=nw,
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    for p_ in parts + [joined, lst]:
        p_.unlink(missing_ok=True)
    ok_ = out.exists() and out.stat().st_size > 100000
    if not ok_:
        why_ = (r_.stderr or "").strip().splitlines()
        log(f"нарезка: ffmpeg не собрал клип — {why_[-1][:240] if why_ else 'без сообщения (нет исходного куска?)'}")
    return ok_


def campaign_add(agent: str, url: str, name: str, rules: str, tags: str, mention: str, count: int = 12, ends: str = "") -> int:
    with olock:
        cur = odb.execute("INSERT INTO campaigns(agent,url,name,rules,tags,mention,count,status,created,ends) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?)", (agent, url.strip(), name, rules, tags, mention, count, "new",
                                                          dt.datetime.now().isoformat(timespec="minutes"), ends))
        odb.commit()
        return cur.lastrowid


with olock:
    odb.execute("""CREATE TABLE IF NOT EXISTS watch_channels(id INTEGER PRIMARY KEY, agent TEXT, url TEXT, name TEXT,
        seen TEXT, rules TEXT, tags TEXT, count INTEGER, active INTEGER DEFAULT 1, added TEXT, checked TEXT, note TEXT)""")
    odb.commit()

REHAB_RULES = ("Канал о жизни в реабилитационном центре для зависимых. Бери самые сильные моменты: честные истории, "
               "юмор ребят, неожиданные повороты, эмоции, живые разговоры. Каждый клип понятен без контекста. "
               "Без насмешек над людьми, без медицинских обещаний.")
DEF_RULES = "Самые яркие, смешные, неожиданные моменты и эмоции. Не показывать финал и сильные спойлеры."


def agent_camp_defaults(aid: str) -> tuple[str, str]:
    """Правила отбора и хэштеги по умолчанию для канала."""
    lg = cap_lang(aid)
    if aid == "rehab":
        return REHAB_RULES, read_settings(SETTINGS).get("TIKTOK_TAGS_REHAB", "#рехаб #реабилитация #трезвость #жизнь #рекомендации")
    return DEF_RULES, LANG_TAGS.get(lg, "#шоу #рекомендации #fyp")


def _yt_list(url: str, n: int = 5) -> list[dict]:
    """Последние видео канала (без Shorts и трансляций): [{id, title}], новые первыми."""
    u = url.strip().split("?")[0].rstrip("/")
    if not re.search(r"/(videos|streams|shorts)$", u):
        u += "/videos"
    py = str(_ytdlp_py())
    r = subprocess.run([py, "-m", "yt_dlp", "--flat-playlist", "--playlist-items", f"1:{n}", "-J", u],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                       creationflags=0x08000000 if IS_WIN else 0)
    try:
        j = json.loads(r.stdout or "{}") or {}
    except ValueError:
        j = {}
    return [{"id": e.get("id"), "title": e.get("title") or ""} for e in (j.get("entries") or []) if e and e.get("id")]


def watch_add(agent: str, url: str) -> str:
    vids = _yt_list(url)
    if not vids:
        return "Не получилось открыть канал на YouTube — проверь ссылку"
    with olock:
        if odb.execute("SELECT 1 FROM watch_channels WHERE agent=? AND url=?", (agent, url.strip())).fetchone():
            return "Этот канал уже под наблюдением"
        rules, tags = agent_camp_defaults(agent)
        odb.execute("INSERT INTO watch_channels(agent,url,name,seen,rules,tags,count,active,added,checked) VALUES(?,?,?,?,?,?,?,1,?,?)",
                    (agent, url.strip(), "", json.dumps([v["id"] for v in vids]), rules, tags, 8,
                     dt.datetime.now().isoformat(timespec="minutes"), dt.datetime.now().isoformat(timespec="minutes")))
        odb.commit()
    log(f"слежу за каналом {url.strip()} — новые выпуски пойдут в нарезки ({agent})")
    return "Слежу за каналом: каждый новый выпуск офис сам нарежет и поставит в TikTok"


def watch_check() -> int:
    """Раз в несколько часов: новые выпуски наблюдаемых каналов → новая кампания нарезок."""
    with olock:
        rows = [dict(r) for r in odb.execute("SELECT * FROM watch_channels WHERE active=1")]
    made = 0
    for w in rows:
        try:
            vids = _yt_list(w["url"])
        except Exception as e:
            log(f"наблюдение {w['url']}: {str(e)[:100]}")
            continue
        seen = set(json.loads(w["seen"] or "[]"))
        new = [v for v in vids if v["id"] not in seen]
        for v in reversed(new[:2]):            # не больше двух выпусков за раз — старые не догоняем
            vurl = f"https://www.youtube.com/watch?v={v['id']}"
            with olock:
                if odb.execute("SELECT 1 FROM campaigns WHERE url LIKE ?", (f"%{v['id']}%",)).fetchone():
                    continue
            campaign_add(w["agent"], vurl, "auto", w["rules"] or DEF_RULES, w["tags"] or "", "auto", int(w["count"] or 8), "")
            log(f"наблюдение: новый выпуск «{v['title'][:60]}» — ставлю в нарезки ({w['agent']})")
            made += 1
        with olock:
            odb.execute("UPDATE watch_channels SET seen=?, checked=? WHERE id=?",
                        (json.dumps(list(seen | {v["id"] for v in vids}))[-4000:], dt.datetime.now().isoformat(timespec="minutes"), w["id"]))
            odb.commit()
    return made


def _camp_set(cid: int, status: str, note: str = ""):
    clipq.set_status(cid, status, note)
    CAMP["msg"] = note
    log(f"кампания #{cid}: {note}")


def cap_lang(agent_id: str) -> str:
    """Язык подписей канала: CAPTION_LANG_<КАНАЛ>=ja|en|ru (по умолчанию русский)."""
    return (read_settings(SETTINGS).get(f"CAPTION_LANG_{agent_id.upper()}", "ru") or "ru").strip().lower()


LANG_NAME = {"ja": "ЯПОНСКОМ (естественный разговорный японский, как пишут японские блогеры)", "en": "АНГЛИЙСКОМ"}
LANG_TAGS = {"ja": "#お笑い #おもしろ動画 #爆笑 #おすすめ", "en": "#funny #comedy #fyp"}


def _clip_rules() -> str:
    """Свежие правила с планёрок (монтажёр, стратег, аналитик) — чтобы их выводы реально влияли на нарезки."""
    try:
        f = BASE / "brain" / "knowledge.md"
        return f.read_text(encoding="utf-8", errors="replace")[-1800:].strip() if f.exists() else ""
    except OSError:
        return ""


def campaign_run(cid: int, bot=None):
    """Скачать → расшифровка → отбор моментов (Claude) → нарезка без логотипа → в очередь TikTok."""
    with olock:
        c = odb.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    run_ = clipq.begin(cid) if c else None
    if not run_:
        return
    c = dict(c)
    work = BASE / "campaigns" / str(cid)
    work.mkdir(parents=True, exist_ok=True)
    py, nw = _ytdlp_py(), 0x08000000 if IS_WIN else 0
    lock = work / "run.lock"     # один запуск на кампанию, даже если офис на секунду запущен дважды (обновление)
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 150:
            CAMP.update(running=None, run=None)
            CAMP.setdefault("tried", set()).discard(cid)     # попробуем снова, когда старый запуск точно закончится
            return
        lock.write_text(str(os.getpid()))
    except OSError:
        pass
    def _touch():
        while clipq.current(run_):
            try:
                lock.touch()
            except OSError:
                pass
            time.sleep(60)
    threading.Thread(target=_touch, daemon=True).start()
    try:
        # 1. сведения о видео + субтитры YouTube (быстро), потом само видео
        _camp_set(cid, "download", "скачиваю исходное видео с YouTube…")
        info = {}
        r = clipq.run([str(py), "-m", "yt_dlp", "-J", "--skip-download", c["url"]], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, creationflags=nw)
        ck = []
        if r.returncode != 0 and _needs_login(r.stderr):      # YouTube просит войти — берём вход из профиля канала
            ck = yt_cookie_args()
            if ck:
                r = clipq.run([str(py), "-m", "yt_dlp", "-J", "--skip-download"] + ck + [c["url"]],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                                   creationflags=nw)
        try:
            info = json.loads(r.stdout) or {}
        except ValueError:
            info = {}
        if not isinstance(info, dict):
            info = {}
        dur = float(info.get("duration") or 0)
        with olock:
            odb.execute("UPDATE campaigns SET title=? WHERE id=?", (info.get("title", ""), cid)); odb.commit()
        ch_name = str(info.get("channel") or info.get("uploader") or "").strip()
        if c.get("mention") == "auto" or c.get("name") == "auto":     # ссылку дали без названия — берём с YouTube
            _lg = (ometa(f"camp_lang:{cid}") or cap_lang(c["agent"]))
            c["mention"] = ((f"フル動画はYouTubeチャンネル「{ch_name}」で" if _lg == "ja" else
                             f"Full episode on YouTube: {ch_name}" if _lg == "en" else
                             f"Полный выпуск — на YouTube-канале {ch_name}") if ch_name else "")
            if c.get("name") == "auto":
                c["name"] = (f"{ch_name} — " if ch_name else "") + str(info.get("title") or "выпуск")[:70]
            if ch_name and "#рекомендации" in (c.get("tags") or "") and len(c["tags"].split()) <= 3:
                c["tags"] = "#" + re.sub(r"[^0-9a-zа-яё]", "", ch_name.lower()) + " " + c["tags"]
            with olock:
                odb.execute("UPDATE campaigns SET name=?, mention=?, tags=? WHERE id=?", (c["name"], c["mention"], c["tags"], cid))
                odb.commit()
        src = next(iter(sorted(work.glob("source.mp4"))), None)
        if not src:
            if not ck:
                ck = yt_cookie_args() if _needs_login(r.stderr) else []
            r = clipq.run([str(py), "-m", "yt_dlp", "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080]/b",
                                "--merge-output-format", "mp4", "-o", str(work / "source.%(ext)s"), "--write-auto-subs",
                                "--write-subs", "--sub-langs", "ru.*,ru", "--sub-format", "vtt", "--no-playlist"] + ck +
                               [c["url"]],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=7200,
                               creationflags=nw)
            # берём только склеенный файл (видео + звук). Куски вида source.f616.mp4 — это одна дорожка без звука:
            # из них клип не собрать (так кампания #28 не собрала ни одного клипа)
            src = work / "source.mp4" if (work / "source.mp4").exists() else None
            if not src:
                if any(work.glob("source.f*")):
                    raise RuntimeError("видео скачалось не полностью: звук не докачался (обрыв связи) — "
                                       "нажми «Попробовать снова», докачаю")
                raise RuntimeError("видео не скачалось: " + (r.stderr or r.stdout)[-300:])
        if not dur:
            dur = float(clipq.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                        str(src)], capture_output=True, text=True, creationflags=nw).stdout.strip() or 0)
        # 2. расшифровка: субтитры YouTube, а если их нет — распознаём речь сами (дольше)
        _camp_set(cid, "transcribe", "читаю, что говорят в выпуске…")
        segs = []
        for v in sorted(work.glob("*.vtt")):
            segs = _vtt_segments(v)
            if segs:
                break
        if not segs:
            wav = work / "audio.wav"
            clipq.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000", str(wav)],
                           timeout=1800, creationflags=nw)
            words = transcribe_words(wav)
            cur_seg = []
            for w in words:
                cur_seg.append(w)
                if len(cur_seg) >= 14 or w["word"].strip().endswith((".", "?", "!")):
                    segs.append((cur_seg[0]["start"], cur_seg[-1]["end"], " ".join(x["word"].strip() for x in cur_seg)))
                    cur_seg = []
        if not segs:
            raise RuntimeError("не получилось расшифровать речь")
        # 3. отбор моментов — один запрос к Claude
        _camp_set(cid, "pick", f"выбираю лучшие моменты ({len(segs)} фраз, {dur/60:.0f} мин)…")
        limit_end = dur * 0.75 if dur else max(s[1] for s in segs) * 0.75     # финал не показываем
        lines = [f"[{int(s0)//60:02d}:{int(s0)%60:02d}] {t}" for s0, _, t in segs if s0 < limit_end]
        transcript = "\n".join(lines)[:120000]
        _lg = (ometa(f"camp_lang:{cid}") or cap_lang(c["agent"]))
        _text_lang = f"; text пиши на {LANG_NAME[_lg]} языке, title — по-русски" if _lg in LANG_NAME else ""
        c["count"] = clipq.count(cid)                  # владелец мог поменять число, пока видео качалось
        prompt = f"""Ты — монтажёр вирусных нарезок для TikTok (аудитория СНГ). Выпуск: «{info.get('title', c['name'])}».
Задача кампании: {c['rules']}

Ниже расшифровка выпуска с таймкодами [мм:сс] (финал уже вырезан — дальше {int(limit_end)//60} мин не бери).
Выбери {c['count']} самых сильных моментов для отдельных клипов:
- яркие, страшные, смешные, неожиданные моменты, эмоции и реакции ведущего;
- каждый клип 25–60 секунд, начинается с цепкой фразы/действия (без раскачки), заканчивается на панчлайне/реакции;
- клип понятен без контекста; моменты не пересекаются;
- ЗАПРЕЩЕНО: кто вылетает/выбывает/побеждает, итоги, финал и любые сильные спойлеры.
Для каждого: точные start/end в секундах, title — крючок-плашка на экране (до 40 символов, ЗАГЛАВНЫМИ не надо),
text — подпись TikTok 1–2 предложения: интрига + вопрос зрителю, 1 эмодзи, без хэштегов{_text_lang}.

Правила офиса от монтажёра и стратега (учти при отборе, если не противоречат задаче кампании):
{_clip_rules() or "пока нет"}

Расшифровка:
{transcript}

Ещё сделай 3–5 клипов-перемонтажей: сначала самая яркая фраза/результат (5–15 с, из более поздней части),
потом «как всё начиналось» — 1–2 куска до неё. Для них вместо start/end дай "segments": [[с,по],[с,по],...] в порядке показа,
общая длина 40–85 с. Результат промежуточной игры показывать можно, финал шоу и кто вылетает — нельзя.

Если сильный момент длиннее 60 секунд — не обрезай, а раздели на 2–3 части по 30–60 с, идущие подряд: у каждой части
одинаковое поле "series" (короткое название) и "part": 1, 2, 3. Каждая часть обрывается на интриге.

Ответ — ТОЛЬКО JSON: {{"clips":[{{"start":123.0,"end":170.0,"title":"...","text":"..."}},
  {{"segments":[[2050.0,2062.0],[1930.0,1965.0]],"title":"...","text":"..."}}]}}"""
        pf = work / "picks.json"      # готовый список моментов (если Claude недоступен) — берём его
        uf = work / "used.json"       # какие отрезки выпуска уже ушли в клипы — чтобы «ещё нарезки» не повторялись
        try:
            used = [tuple(x) for x in json.loads(uf.read_text(encoding="utf-8"))] if uf.exists() else []
        except (ValueError, OSError):
            used = []
        if not used and pf.exists():
            try:
                for x in json.loads(pf.read_text(encoding="utf-8")).get("clips", []):
                    used += [tuple(map(float, sg)) for sg in (x.get("segments") or [[x["start"], x["end"]]])]
            except Exception:
                pass
        more = int(ometa(f"camp_more:{cid}") or 0)     # владелец попросил ещё N нарезок из того же выпуска
        batch = int(ometa(f"camp_batch:{cid}") or 0)
        if more:
            batch += 1
            ometa(f"camp_batch:{cid}", str(batch))
            ometa(f"camp_more:{cid}", "0")
            spans = ", ".join(f"{int(a0)//60}:{int(a0)%60:02d}–{int(b0)//60}:{int(b0)%60:02d}" for a0, b0 in sorted(used))
            prompt = prompt.replace(f"Выбери {c['count']} самых сильных", f"Выбери {more} самых сильных") + \
                f"\n\nВАЖНО: из этого выпуска уже сделаны клипы — эти отрезки НЕ бери и не пересекайся с ними: {spans}.\n" \
                f"Нужны НОВЫЕ моменты. Клипов-перемонтажей в этот раз 2–3, остальные обычные."
        clipq.plan(more or c["count"], bool(more))
        if more or not pf.exists():
            res = _json_from(clipq.ask(brain_ask, prompt, timeout=900, light=False))
        else:
            res = json.loads(pf.read_text(encoding="utf-8"))
        picks = []
        manual = pf.exists() and not more   # моменты, выбранные вручную, уже проверены — не отсеиваем по словам
        for n_, x in enumerate(res.get("clips", []), 1):
            try:
                segs_ = [(float(a0), float(b0)) for a0, b0 in x["segments"]] if x.get("segments") else \
                        [(float(x["start"]), float(x["end"]))]
            except (KeyError, TypeError, ValueError):
                continue
            total = sum(b0 - a0 for a0, b0 in segs_)
            if not (20 <= total <= 95) or max(b0 for _, b0 in segs_) > limit_end:
                continue
            if more:      # новый клип больше чем наполовину из уже показанного — не берём
                dup = sum(max(0.0, min(b0, b1) - max(a0, a1)) for a0, b0 in segs_ for a1, b1 in used)
                if dup > total * 0.25:
                    continue
            said = " ".join(t for a1, b1, t in segs for a0, b0 in segs_ if b1 > a0 and a1 < b0)
            if not manual and (SPOILER_RE.search(said) or SPOILER_RE.search(str(x.get("title", "")) + str(x.get("text", "")))):
                continue
            try:
                part_ = int(x.get("part") or 0) if x.get("series") else 0
            except (TypeError, ValueError):
                part_ = 0
            picks.append({"segments": [(max(0, a0 - 0.2), b0 + 0.4) for a0, b0 in segs_],
                          "key": f"b{batch}_{n_:02d}" if more else x.get("key", n_),
                          "title": str(x.get("title", ""))[:60], "text": str(x.get("text", "")).strip(), "raw": segs_,
                          "series": str(x.get("series") or "")[:60] if part_ else "", "part": part_})
        # части одной серии — подряд и по возрастанию (в таком порядке они и выйдут)
        first_at = {}
        for i_, p_ in enumerate(picks):
            if p_["series"]:
                first_at.setdefault(p_["series"], i_)
        picks = [p_ for _, p_ in sorted(enumerate(picks), key=lambda t_: (first_at.get(t_[1]["series"], t_[0]) if t_[1]["series"]
                                                                          else t_[0], t_[1]["part"], t_[0]))]
        if not manual:                # Claude иногда даёт больше, чем просили, — берём только заказанное число
            picks = picks[:max(1, clipq.want())]
            clipq.got(len(picks))
        if not picks:
            raise RuntimeError("Claude не нашёл подходящих моментов")
        # 4. нарезка (быстро, ffmpeg): вертикально, субтитры по словам из YouTube, крючок сверху, БЕЗ знака канала
        vtt = next(iter(sorted(work.glob("*.vtt"))), None)
        all_words = _vtt_words(vtt) if vtt else []
        with olock:
            have = {r[0] for r in odb.execute("SELECT file FROM camp_clips WHERE campaign=?", (cid,))}
        made = 0
        for i, p in enumerate(picks, 1):
            out = work / f"clip_{p.get('key', i):02d}.mp4" if isinstance(p.get("key"), int) else work / f"clip_{p.get('key', i)}.mp4"
            if str(out) in have:
                continue
            if not manual and i > clipq.want():        # владелец убавил число, пока режем
                break
            run_["out"] = out
            _camp_set(cid, "cut", f"режу клип {i} из {len(picks)}…")
            ok = _camp_render(src, p["segments"], p["title"] + (f" · часть {p['part']}" if p.get("part") else ""),
                              all_words, work, out, nw)
            if not ok:
                log(f"кампания #{cid}: клип {i} не собрался")
                continue
            clipq.clip_thumb(out)
            part_txt = ((f"（パート{p['part']}）" if (ometa(f"camp_lang:{cid}") or cap_lang(c["agent"])) == "ja" else f" (part {p['part']})"
                         if (ometa(f"camp_lang:{cid}") or cap_lang(c["agent"])) == "en" else f" (часть {p['part']})") if p.get("part") else "")
            cap = f"{p['text']}{part_txt}\n{c['mention']}\n{c['tags']}".strip()
            with clipq.LOCK, olock:
                clipq.check()
                odb.execute("INSERT INTO camp_clips(campaign,start,end,title,caption,file,status,created,series,part) "
                            "VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (cid, p["segments"][0][0], p["segments"][0][0] + sum(b - a for a, b in p["segments"]), p["title"],
                             cap, str(out), "ready", dt.datetime.now().isoformat(timespec="minutes"),
                             p.get("series") or None, p.get("part") or None))
                odb.commit()
                run_["out"] = None
            made += 1
            used += [tuple(sg) for sg in p.get("raw", [])]
            try:
                uf.write_text(json.dumps(sorted(set(used))), encoding="utf-8")
            except OSError:
                pass
            a_ = agent_by_id(c["agent"])          # готовый клип сразу в TikTok, не дожидаясь остальных
            if a_ and tt_auto(a_):
                bg(tiktok_auto_plan, a_, CHANNEL_BOTS.get(a_["id"]))
        rest = 0 if manual else clipq.rest()
        if rest:                       # прибавили клипов, когда моменты уже были выбраны, — доделаю следующим заходом
            ometa(f"camp_more:{cid}", str(rest))
            CAMP.setdefault("tried", set()).discard(cid)
            _camp_set(cid, "new", f"готово клипов: {made}, делаю ещё {rest}")
        else:
            _camp_set(cid, "ready", f"готово клипов: {made} — встают в очередь TikTok первыми")
        if bot:
            bot.say(f"🎬 Кампания «{c['name']}»: нарезал {made} клипов, они встают в очередь TikTok первыми.")
        a_ = agent_by_id(c["agent"])
        if a_ and tt_auto(a_):
            bg(tiktok_auto_plan, a_, CHANNEL_BOTS.get(a_["id"]))
    except clipq.Stop:
        clipq.stopped(run_)
    except Exception as e:
        import traceback
        log("кампания: " + traceback.format_exc()[-600:].replace("\n", " | "))
        if run_["more"] and clipq.current(run_):       # «ещё N» не вышло — «Попробовать снова» продолжит с тем же числом
            ometa(f"camp_more:{cid}", str(run_["want"]))
        try:
            _camp_set(cid, "failed", f"не получилось: {str(e)[:250]}")
        except clipq.Stop:             # отменили как раз в этот момент
            clipq.stopped(run_)
    finally:
        clipq.end(run_)


def camp_candidates(a: dict, done_ids: set) -> list[dict]:
    with olock:
        rows = [dict(r) for r in odb.execute(
            "SELECT k.*, MAX(COALESCE(k.prio,0), COALESCE(c.prio,0)) AS top FROM camp_clips k JOIN campaigns c ON c.id=k.campaign WHERE c.agent=? AND k.status='ready' "
            "AND (c.ends IS NULL OR c.ends='' OR c.ends>=?) ORDER BY k.campaign, k.id",
            (a["id"], dt.date.today().isoformat()))]
    rows = [r for r in rows if -r["id"] not in done_ids and Path(r["file"]).exists()]
    fast = sorted((r for r in rows if r["top"]), key=lambda r: (-r["top"], r["id"]))      # владелец поставил первыми — последний нажатый впереди
    rows = [r for r in rows if not r["top"]]
    # вперемешку: по одному клипу из каждого выпуска по кругу, чтобы лента не была однотипной. Внутри выпуска порядок
    # сохраняется, части одной серии идут подряд.
    groups: dict = {}
    for r in rows:
        units = groups.setdefault(r["campaign"], [])
        if r.get("series") and units and units[-1][0].get("series") == r["series"]:
            units[-1].append(r)
        else:
            units.append([r])
    order = sorted(groups)
    with olock:
        last = odb.execute("SELECT k.campaign FROM tiktok_posts p JOIN camp_clips k ON k.id=-p.clip_id WHERE p.agent=? AND "
                           "p.clip_id<0 AND p.status IN ('scheduled','done','check') ORDER BY p.slot DESC LIMIT 1",
                           (a["id"],)).fetchone()
    if last and len(order) > 1 and last[0] in order:      # начинаем с выпуска, который идёт после последнего поставленного
        i = order.index(last[0]) + 1
        order = order[i:] + order[:i]
    elif last and len(order) > 1:
        order = [x for x in order if x > last[0]] + [x for x in order if x < last[0]]
    mixed = []
    while any(groups[k] for k in order):
        for k in order:
            if groups[k]:
                mixed += groups[k].pop(0)
    return [{"id": -r["id"], "file": r["file"], "caption": r["caption"], "dur": r["end"] - r["start"], "status": "ready",
             "video_ids": None, "part": None, "campaign": True, "cid": r["campaign"], "series": r.get("series"), "n": r.get("part"),
             "prio": bool(r["top"])} for r in fast + mixed]


if ometa("camp_gorod_krys2") != "done":
    ometa("camp_gorod_krys2", "done")
    _cid = campaign_add("comedy", "https://www.youtube.com/watch?v=s6a8vvmw_ug", "Город Крыс 2 (Prime Oracles)",
                        "Нарезки шоу Димы Масленникова «Город Крыс» 2 часть: самые яркие, страшные и смешные моменты, эмоции и "
                        "реакции Димы, неожиданные повороты, динамичное начало. Нельзя показывать финал и сильные спойлеры "
                        "(кто вылетает и т.п.). Клип от 20 секунд.",
                        "#городкрыс #димамасленников #шоу #реалити #рекомендации",
                        "Полный выпуск — на YouTube-канале Дима Масленников", 14, "2026-11-15")


if ometa("camp_queue_hUN1BG4ScSY") != "done":     # 26.11: «Чтобы выжить» Димы Масленникова для СМЕХОТЕРАПИИ (Prime Oracles)
    ometa("camp_queue_hUN1BG4ScSY", "done")
    _cid_vyzh = campaign_add("comedy", "https://www.youtube.com/watch?v=hUN1BG4ScSY", "Чтобы выжить — Дима Масленников (Prime Oracles)",
                 "Нарезки шоу Димы Масленникова «Чтобы выжить»: самые яркие, страшные и смешные моменты, эмоции и реакции "
                 "Димы, неожиданные ситуации и повороты, динамичный монтаж с цепким началом. Каждый клип — законченный "
                 "момент, понятный без контекста. Клип строго от 20 секунд. Не показывать финал и сильные спойлеры.",
                 "#ВыживаниеДимаМасленников #димамасленников #чтобывыжить #шоу #рекомендации",
                 "Полный выпуск — на YouTube-канале Дима Масленников", 12, "")
    ometa(f"camp_lang:{_cid_vyzh}", "ru")      # кампания для СНГ — подписи по-русски (канал по умолчанию на японском)


if ometa("camp_lang_hUN1BG4ScSY") != "done":     # если кампания уже добавлена прошлой версией — тоже по-русски
    ometa("camp_lang_hUN1BG4ScSY", "done")
    with olock:
        _ids = [r_[0] for r_ in odb.execute("SELECT id FROM campaigns WHERE url LIKE '%hUN1BG4ScSY%'").fetchall()]
    for _c in _ids:
        ometa(f"camp_lang:{_c}", "ru")


if ometa("long_relink_init_0212") != "done":     # 02.12: уже вышедшие длинные ролики — шортсы на них уже указывают
    ometa("long_relink_init_0212", "done")

    def _relink_init():
        _now = dt.datetime.now().isoformat(timespec="minutes")
        for _it in long_list("rehab"):
            _sl = _it.get("slot") or ""
            if _it.get("video_id") and not (_it.get("status") == "scheduled" and _sl[:2] == "20" and _sl > _now):
                ometa(f"long_relinked:{_it['video_id']}", "1")
    threading.Thread(target=lambda: (time.sleep(5), _relink_init()), daemon=True).start()


if ometa("ig_location_0212") != "done":     # 02.12: метка «Москва» в Instagram — перезапуск агентов с новым кодом
    ometa("ig_location_0212", "done")

    def _restart_both():
        time.sleep(30)
        for _aid in ("rehab", "comedy"):
            a_ = agent_by_id(_aid)
            if a_ and agent_pids(a_) and ometa(f"want:{_aid}") != "0" and not agent_held(a_):
                restart_agent(a_)
                time.sleep(20)
    threading.Thread(target=_restart_both, daemon=True).start()


if ometa("tts_setup_0212c") != "done":     # 02.12 04:00: модель скачалась, не загрузился водяной знак — повтор
    ometa("tts_setup_0212c", "done")
    ometa("tts_setup_0212", "")


if ometa("tts_setup_0212b") != "done":     # 02.12 03:15: модель не скачалась из-за обрыва связи — повтор с докачкой
    ometa("tts_setup_0212b", "done")
    ometa("tts_setup_0212", "")


if ometa("ig_probe_0212") != "done":     # 02.12: пробные Reels — узнать тип аккаунта и число подписчиков (только чтение)
    ometa("ig_probe_0212", "done")

    def _ig_probe():
        time.sleep(60)
        a_ = agent_by_id("rehab")
        py_ = Path(a_["folder"]) / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
        try:
            subprocess.run([str(py_), str(BASE / "ig_probe.py"), a_["folder"], str(BASE / "ig_probe.json")],
                           timeout=180, stdin=subprocess.DEVNULL, capture_output=True,
                           creationflags=0x08000000 if IS_WIN else 0)
            log("Рехаб: Instagram аккаунт — " + (BASE / "ig_probe.json").read_text(encoding="utf-8")[:200])
        except Exception as e:
            log(f"Рехаб: проверка аккаунта Instagram — {str(e)[:150]}")
    threading.Thread(target=_ig_probe, daemon=True).start()


TTS_SETUP = {"busy": False}


def eleven_env():
    """Ключ ElevenLabs — в окружение офиса (его наследуют озвучка цехов), из settings.txt, расшифрованный."""
    try:
        k = secure.dec(read_settings(SETTINGS).get("ELEVENLABS_KEY", ""))
    except Exception:
        k = ""
    if k:
        os.environ["ELEVENLABS_API_KEY"] = k
    else:
        os.environ.pop("ELEVENLABS_API_KEY", None)
    try:                                     # ключ OpenAI для озвучки (голоса OpenAI TTS) — так же, зашифрованным
        ko = secure.dec(read_settings(SETTINGS).get("OPENAI_TTS_KEY", ""))
    except Exception:
        ko = ""
    if ko:
        os.environ["OPENAI_TTS_KEY"] = ko
    else:
        os.environ.pop("OPENAI_TTS_KEY", None)
    try:                                     # ключ Gemini: голоса, которые играют реплику по указанию
        kg = secure.dec(read_settings(SETTINGS).get("GEMINI_TTS_KEY", ""))
    except Exception:
        kg = ""
    if kg:
        os.environ["GEMINI_TTS_KEY"] = kg
    else:
        os.environ.pop("GEMINI_TTS_KEY", None)
    return bool(k)


def tts_setup_run():
    """Живая озвучка Chatterbox на видеокарте (PyTorch + модель, ~6 ГБ) — склад «🧬 Клон голоса» или сама, если есть NVIDIA."""
    if TTS_SETUP["busy"]:
        return "Озвучка Chatterbox уже ставится — ход в tts/setup.log"
    TTS_SETUP["busy"] = True

    def go():
        try:
            _tts_setup()
        finally:
            TTS_SETUP["busy"] = False
    threading.Thread(target=go, daemon=True).start()
    return "Ставлю живую озвучку Chatterbox (~6 ГБ, 20–60 минут) — в фоне, офис работает"


if ometa("tts_setup_0212") != "done":     # 02.12: озвучка Chatterbox (MIT) — установка в фоне, без окон
    ometa("tts_setup_0212", "done")
    threading.Timer(20, tts_setup_run).start()


def _tts_setup():
    if True:
        log("Озвучка: начинаю установку Chatterbox (PyTorch + модель, ~6 ГБ) — в фоне, окна не открываются")
        try:
            subprocess.run([str(office_python()), str(BASE / "tts_setup.py")], cwd=str(BASE), timeout=4 * 3600,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=0x08000000 if IS_WIN else 0)
        except Exception as e:
            log(f"Озвучка: установка прервалась — {str(e)[:150]}")
        try:
            st = json.loads((BASE / "tts" / "status.json").read_text(encoding="utf-8"))
            log(f"Озвучка: {st.get('state')} — {st.get('step')}")
        except Exception:
            pass


if ometa("camp_queue_0112") != "done":     # 01.12: 7 видео в нарезку СМЕХОТЕРАПИИ (русские — подписи по-русски)
    ometa("camp_queue_0112", "done")
    for _u in ("Dm6QBto4ejM", "7_3zHitkd0M", "PfCf4KBsIcw", "QR4HP2Ju96c", "Mp8zjN7XMvE", "-L1G1Ly0zY0", "caP6VDPVTck"):
        with olock:
            _have = odb.execute("SELECT 1 FROM campaigns WHERE url LIKE ?", (f"%{_u}%",)).fetchone()
        if _have:
            continue
        _c = campaign_add("comedy", f"https://www.youtube.com/watch?v={_u}", "auto",
                          "Самые смешные, неожиданные и эмоциональные моменты: реакции, розыгрыши, повороты. Каждый клип — "
                          "законченный момент, понятный без контекста, с цепким началом. Клип строго от 20 секунд.",
                          "", "auto", 8, "")
        ometa(f"camp_lang:{_c}", "ru")


if ometa("watch_tags_3011") != "done":     # 30.11: нарезки с канала LIFE REHAB — те же хэштеги, что у остальных роликов Рехаба
    ometa("watch_tags_3011", "done")
    with olock:
        odb.execute("UPDATE watch_channels SET tags=? WHERE url LIKE '%@life_rehab%'",
                    ("#лайфрехаб #рехаб #liferehab #реалити #рекомендации",))
        odb.commit()


if ometa("rehab_restart_3011") != "done":     # 30.11: Instagram — отложенная публикация наперёд (новый growth.py)
    ometa("rehab_restart_3011", "done")
    threading.Thread(target=lambda: (time.sleep(30), agent_pids(agent_by_id("rehab")) and ometa("want:rehab") != "0"
                                      and not agent_held(agent_by_id("rehab"))
                                      and restart_agent(agent_by_id("rehab"))), daemon=True).start()


if ometa("yt_related_2911") != "done":     # 29.11: у шортсов сегодня и в очереди — «Видео по теме» на новый длинный ролик
    ometa("yt_related_2911", "done")

    def _yt_rel_2911():
        time.sleep(30)
        a_ = agent_by_id("rehab")
        with olock:
            ids_ = tuple(r[0] for r in odb.execute(
                "SELECT clip_id FROM yt_posts WHERE agent='rehab' AND status='scheduled' AND video_id!='' "
                "AND slot>='2026-11-29'"))
        if not ids_:
            return
        try:
            log(f"Рехаб: YouTube — «Видео по теме» → новый полный ролик у {len(ids_)} шортсов: "
                + str(yt_retitle_scheduled(a_, False, True, ids_)))
        except Exception as e:
            log(f"Рехаб: YouTube «Видео по теме» — {str(e)[:150]}")
    threading.Thread(target=_yt_rel_2911, daemon=True).start()


if ometa("tt_fill2_2911") != "done":     # 29.11 12:00: ролики на сегодня 13:00–19:00, поставленные 27.11, в TikTok пропали
    ometa("tt_fill2_2911", "done")
    with olock:
        odb.execute("UPDATE tiktok_posts SET status='failed', note='пропал из очереди TikTok — слот освобождён' "
                    "WHERE agent='rehab' AND status='done' AND slot>='2026-11-29T12:30' AND slot<='2026-11-29T19:00' "
                    "AND sent_at<'2026-11-28'")
        odb.commit()
    ometa("tt_extra:rehab:2026-11-29", "10:50,11:00,12:15,13:45,15:00,16:45,18:15,14:00,17:00,18:45")
    threading.Thread(target=lambda: (time.sleep(45), tiktok_auto_plan(agent_by_id("rehab"), CHANNEL_BOTS.get("rehab"))),
                     daemon=True).start()


if ometa("tt_fill_2911") != "done":     # 29.11: в TikTok Рехаба днём пусто — доп. слоты сегодня между обычными
    ometa("tt_fill_2911", "done")
    ometa("tt_extra:rehab:2026-11-29", "10:50,11:00,12:15,13:45,15:00,16:45,18:15")
    threading.Thread(target=lambda: (time.sleep(60), tiktok_auto_plan(agent_by_id("rehab"), CHANNEL_BOTS.get("rehab"))),
                     daemon=True).start()


if ometa("yt_fix_2911") != "done":     # 29.11: обложка шортсу без неё + недогруженные из-за обрыва интернета части серии
    ometa("yt_fix_2911", "done")

    def _yt_fix_2911():
        time.sleep(40)
        a_ = agent_by_id("rehab")
        try:
            log("Рехаб: YouTube — ставлю обложку шортсу без неё: " + str(yt_retitle_scheduled(a_, False, True, (133,))))
        except Exception as e:
            log(f"Рехаб: YouTube обложка — {str(e)[:120]}")
        for ids_ in ([270], [272], [232]):        # часть 1/4 и 3/4 серии из Трубы, потом «подъём уже прошёл…»
            ometa("rush_yt:rehab", json.dumps(ids_))
            try:
                log(f"Рехаб: YouTube догружаю [{ids_[0]}]: {youtube_auto_plan(a_)}")
            except Exception as e:
                log(f"Рехаб: YouTube догрузка [{ids_[0]}] — {str(e)[:120]}")
            finally:
                ometa("rush_yt:rehab", "")
    threading.Thread(target=_yt_fix_2911, daemon=True).start()


if ometa("camp_queue_eSJVYX293eQ") != "done":     # 28.11: влог «Просто Масло» (Дима Масленников) — нарезка для СМЕХОТЕРАПИИ
    ometa("camp_queue_eSJVYX293eQ", "done")
    _cid_maslo = campaign_add("comedy", "https://www.youtube.com/watch?v=eSJVYX293eQ", "Просто Масло — влог #15",
                              "Нарезки влога Димы Масленникова: самые смешные, неожиданные и эмоциональные моменты, "
                              "реакции Димы и друзей, розыгрыши и повороты. Каждый клип — законченный момент, понятный "
                              "без контекста, с цепким началом. Клип строго от 20 секунд.",
                              "#димамасленников #простомасло #масленников #влог #рекомендации",
                              "Полное видео — на YouTube-канале «Просто Масло»", 12, "")
    ometa(f"camp_lang:{_cid_maslo}", "ru")      # видео на русском — подписи по-русски


if ometa("truba_rush2_2711") != "done":     # 27.11 23:40: части выкладываем по мере готовности, без ожидания всех 4
    ometa("truba_rush2_2711", "done")
    threading.Thread(target=lambda: (time.sleep(20), truba_rush2("rehab", 3767576903, 1227, 4)), daemon=True).start()


if ometa("truba_rush_fix_2711") != "done":     # 27.11 22:55: часть 1 обрезалась до 1 секунды — переделать целиком
    ometa("truba_rush_fix_2711", "done")

    def _rush_fix():
        time.sleep(15)
        a_ = agent_by_id("rehab")
        stop_agent(a_, keep_want=True)
        time.sleep(5)
        for r_ in db_query(a_, "SELECT id, file, thumb, video_ids FROM prepared WHERE status='ready' "
                               "AND video_ids IN ('[5900]','[5901]','[5902]','[5903]')"):
            for f_ in (r_["file"], r_["thumb"]):
                if f_:
                    Path(f_).unlink(missing_ok=True)
            db_write(a_, "DELETE FROM prepared WHERE id=?", (r_["id"],))
        db_write(a_, "UPDATE videos SET status='pending' WHERE id IN (5900,5901,5902,5903) AND status='prepared'")
        log("Рехаб: часть серии из Трубы обрезалась при монтаже — переделываю целиком, без обрезки")
        start_agent(a_)
        truba_rush("rehab", 3767576903, 1227, 4, 5895)      # офис перезапустился — ожидание серии заново
    threading.Thread(target=_rush_fix, daemon=True).start()


if ometa("truba_rush_2711") != "done":     # 27.11: 4 части из Трубы — выпустить сейчас везде, по порядку
    ometa("truba_rush_2711", "done")
    threading.Thread(target=lambda: (time.sleep(20), truba_rush("rehab", 3767576903, 1227, 4, 5895)), daemon=True).start()
    threading.Thread(target=lambda: (time.sleep(90), agent_pids(agent_by_id("rehab")) and ometa("want:rehab") != "0"
                                      and not agent_held(agent_by_id("rehab"))
                                      and restart_agent(agent_by_id("rehab"))), daemon=True).start()


if ometa("camp_lang_back_2611") != "done":     # 26.11: на время нарезки «Чтобы выжить» подписи СМЕХОТЕРАПИИ были по-русски
    ometa("camp_lang_back_2611", "done")

    def _lang_back():
        for _ in range(720):        # до 12 часов ждём, пока нарезка закончится, и возвращаем японский
            time.sleep(60)
            with olock:
                r_ = odb.execute("SELECT status FROM campaigns WHERE url LIKE '%hUN1BG4ScSY%' ORDER BY id DESC").fetchone()
            if not r_ or r_[0] in ("ready", "failed"):
                break
        settings_set_office("CAPTION_LANG_COMEDY", "ja")
        log("СМЕХОТЕРАПИЯ: нарезка «Чтобы выжить» готова (подписи по-русски) — остальные подписи снова на японском")
    threading.Thread(target=_lang_back, daemon=True).start()


if ometa("camp_queue_DUZvWpjeZgo") != "done":     # 11.11: второе видео от владельца — в очередь за Комиссаренко
    ometa("camp_queue_DUZvWpjeZgo", "done")
    campaign_add("comedy", "https://www.youtube.com/watch?v=DUZvWpjeZgo", "auto",
                 "Самые смешные, яркие и неожиданные моменты и эмоции. Каждый клип — законченный момент с понятным началом. "
                 "Без мата в первых секундах.", "#юмор #рекомендации", "auto", 12, "")


if ometa("camp_queue_N4hH3PFH4s8") != "done":     # 17.11: новый выпуск от владельца для СМЕХОТЕРАПИИ
    ometa("camp_queue_N4hH3PFH4s8", "done")
    campaign_add("comedy", "https://www.youtube.com/watch?v=N4hH3PFH4s8", "auto",
                 "Самые смешные, яркие и неожиданные моменты и эмоции. Каждый клип — законченный момент с понятным началом. "
                 "Без мата в первых секундах.", "#юмор #рекомендации", "auto", 12, "")
    log("СМЕХОТЕРАПИЯ: выпуск N4hH3PFH4s8 поставлен в нарезки")


if ometa("starlink_dl_1811") != "done":     # 18.11: владелец разрешил скачать материалы кампании Starlink VPN (баннер для TikTok Рехаба)
    ometa("starlink_dl_1811", "done")
    def _starlink_dl():
        try:
            _d = BASE / "banners" / "starlink"
            _r = subprocess.run([sys.executable, str(BASE / "banner_dl.py"), "10Vra44tk0qH91Ph350D9w83YhIRPzotK", str(_d)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                                creationflags=0x08000000 if IS_WIN else 0)
            (_d / "_dl.log").write_text((_r.stdout or "") + "\n" + (_r.stderr or "")[-2000:], encoding="utf-8")
            log("Starlink: материалы кампании скачаны в banners\\starlink" if _r.returncode == 0 else "Starlink: не скачалось — см. banners\\starlink\\_dl.log")
        except Exception as _e:
            log(f"Starlink: ошибка скачивания: {_e}")
    threading.Thread(target=_starlink_dl, daemon=True).start()


if ometa("tt_banner_rehab_1811") != "done":     # 18.11: баннер Starlink VPN в TikTok Рехаба (только TikTok)
    ometa("tt_banner_rehab_1811", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8") if SETTINGS.exists() else ""
        if "TT_BANNER_REHAB=" not in _st:
            with open(SETTINGS, "a", encoding="utf-8") as _f:
                _f.write(("" if _st.endswith("\n") or not _st else "\n") +
                         "# реклама: баннер поверх роликов только в TikTok Рехаба (пусто — без баннера)\n"
                         "TT_BANNER_REHAB=banners\\starlink\\starlink.mp4\nTT_BANNER_MIN_SEC=36\n")
        log("Рехаб: баннер Starlink включён для TikTok (ролики от 36 сек)")
    except Exception as _e:
        log(f"Рехаб: не удалось включить баннер — {_e}")


if ometa("rehab_yt_1811") != "done":     # 18.11: ещё три выпуска для нарезок Рехаба + контроль бюджета баннера
    ometa("rehab_yt_1811", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8") if SETTINGS.exists() else ""
        if "TT_BANNER_CAMP_REHAB=" not in _st:
            with open(SETTINGS, "a", encoding="utf-8") as _f:
                _f.write(("" if _st.endswith("\n") or not _st else "\n") +
                         "# кампания баннера: офис следит за остатком бюджета и выключает баннер, когда денег нет\n"
                         "TT_BANNER_CAMP_REHAB=https://www.primeoracles.com/rewards/ce76253e-9d41-479a-bbab-193555ecfdb4\n"
                         "TT_BANNER_MIN_BUDGET=10\n")
        _r, _t = agent_camp_defaults("rehab")
        for _v in ("52KfhFp_nhM", "ZUg2zTM-yxI", "-b4dPQ0HW8Y"):
            campaign_add("rehab", f"https://www.youtube.com/watch?v={_v}", "auto", _r, _t, "auto", 10, "")
        log("Рехаб: 3 выпуска с YouTube поставлены в нарезки; бюджет баннера под контролем")
    except Exception as _e:
        log(f"Рехаб: выпуски 18.11 — {_e}")


if ometa("comedy_q_nKcLtjYjw2g") != "done":     # 18.11: «Чтобы Выжить» 1 серия (Дима Масленников) — нарезки как для «Города Крыс»
    ometa("comedy_q_nKcLtjYjw2g", "done")
    campaign_add("comedy", "https://www.youtube.com/watch?v=nKcLtjYjw2g", "auto",
                 "Нарезки шоу Димы Масленникова «Чтобы Выжить» (1 серия): самые яркие, страшные и смешные моменты, "
                 "эмоции и реакции Димы, неожиданные ситуации и повороты, цепкое начало. Клип от 20 секунд. "
                 "Нельзя показывать финал и сильные спойлеры (кто вылетает и подобное).",
                 "#чтобывыжить #димамасленников #шоу #реалити", "auto", 12, "")
    log("СМЕХОТЕРАПИЯ: «Чтобы Выжить» 1 серия поставлена в нарезки")


if ometa("yt_rehab_1911") != "done":     # 19.11: YouTube Shorts для Рехаба — кружки (3:4) и видео из Telegram
    ometa("yt_rehab_1911", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8") if SETTINGS.exists() else ""
        if "YT_REHAB=" not in _st:
            with open(SETTINGS, "a", encoding="utf-8") as _f:
                _f.write(("" if _st.endswith("\n") or not _st else "\n") +
                         "# YouTube Shorts Рехаба: кружки (в 3:4 на весь кадр) и видео из Telegram, без нарезок выпусков\n"
                         "YT_REHAB=1\nYT_TIMES_REHAB=09:00,13:00,17:00,21:00\nYT_TAGS_REHAB=#shorts #рехаб #реабилитация\n")
    except Exception as _e:
        log(f"YouTube: настройки — {_e}")


if ometa("yt_check_1911c") != "done":     # 19.11: повторная проверка входа в YouTube (после закрытия окна)
    ometa("yt_check_1911c", "done")
    def _ytc():
        time.sleep(20)
        with TT_LOCK:
            r = yt_run(["check", "rehab"], 300)
        YT_STATE["login"]["rehab"] = ("✅ " if r["ok"] else "⚠️ ") + str(r.get("msg"))
        log(f"YouTube проверка входа (rehab): {r.get('msg')}")
    threading.Thread(target=_ytc, daemon=True).start()


if ometa("yt_first_1911") != "done":     # 19.11: первая загрузка в YouTube Shorts сразу после входа
    ometa("yt_first_1911", "done")
    def _ytf():
        time.sleep(30)
        a_ = agent_by_id("rehab")
        if a_:
            log("YouTube (rehab): " + youtube_auto_plan(a_))
    threading.Thread(target=_ytf, daemon=True).start()


if ometa("yt_stop_1911") != "done":     # 19.11: YouTube оставлял ролики черновиками — пауза до исправления загрузчика
    ometa("yt_stop_1911", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8")
        SETTINGS.write_text(_st.replace("YT_REHAB=1", "YT_REHAB=0"), encoding="utf-8")
        with olock:
            odb.execute("UPDATE yt_posts SET status='draft', note='осталось черновиком в YouTube Studio' "
                        "WHERE agent='rehab' AND status='scheduled'")
            odb.commit()
        log("YouTube (rehab): автозагрузка на паузе — ролики оставались черновиками, чиню загрузчик")
    except Exception as _e:
        log(f"YouTube пауза: {_e}")


if ometa("yt_test_1911") != "done":     # 19.11: пробная загрузка одного ролика исправленным загрузчиком (со снимками шагов)
    ometa("yt_test_1911", "done")
    def _ytt():
        time.sleep(40)
        a_ = agent_by_id("rehab")
        if a_:
            log("YouTube тест (rehab): " + youtube_auto_plan(a_, force=True, limit=1))
    threading.Thread(target=_ytt, daemon=True).start()


if ometa("yt_test_1911b") != "done":     # 19.11: черновики удалены владельцем — возвращаем в очередь и пробуем один ролик
    ometa("yt_test_1911b", "done")
    with olock:
        odb.execute("DELETE FROM yt_posts WHERE agent='rehab' AND status='draft'")
        odb.commit()
    def _ytt2():
        time.sleep(40)
        a_ = agent_by_id("rehab")
        if a_:
            log("YouTube тест (rehab): " + youtube_auto_plan(a_, force=True, limit=1))
    threading.Thread(target=_ytt2, daemon=True).start()


if ometa("yt_fix132_1911") != "done":     # 19.11: пробный ролик [132] на самом деле запланирован (21:00) — отмечаем; включаем YouTube
    ometa("yt_fix132_1911", "done")
    with olock:
        odb.execute("UPDATE yt_posts SET status='scheduled', video_id='a_1XiwDOJec', note='запланирован' "
                    "WHERE id=(SELECT MAX(id) FROM yt_posts WHERE agent='rehab' AND clip_id=132)")
        odb.commit()
    try:
        _st = SETTINGS.read_text(encoding="utf-8")
        SETTINGS.write_text(_st.replace("YT_REHAB=0", "YT_REHAB=1"), encoding="utf-8")
        log("YouTube (rehab): загрузчик исправлен, автозагрузка снова включена")
    except Exception as _e:
        log(f"YouTube включение: {_e}")


if ometa("yt_fix134_1911") != "done":     # 19.11: [133] и [134] на самом деле запланированы — не загружать повторно
    ometa("yt_fix134_1911", "done")
    with olock:
        for _cid in (133, 134):
            odb.execute("UPDATE yt_posts SET status='scheduled', note='запланирован (проверено по снимку)' "
                        "WHERE id=(SELECT MAX(id) FROM yt_posts WHERE agent='rehab' AND clip_id=?)", (_cid,))
        odb.commit()
    log("YouTube (rehab): ролики [133] и [134] отмечены как запланированные")


if ometa("rehab_rm_134_135") != "done":     # 19.11: владелец удалил кружки [134] и [135] — нигде не публикуем
    ometa("rehab_rm_134_135", "done")
    try:
        _a = agent_by_id("rehab")
        _now = dt.datetime.now().isoformat(timespec="seconds")
        db_write(_a, "UPDATE prepared SET status='removed', note='удалено владельцем' WHERE id IN (134, 135)")
        db_write(_a, "UPDATE videos SET status='skipped', note='удалено владельцем', updated_at=? WHERE id IN (5784, 5785)",
                 (_now,))
        with olock:
            odb.execute("UPDATE yt_posts SET status='removed', note='удалено владельцем' "
                        "WHERE agent='rehab' AND clip_id IN (134, 135)")
            odb.commit()
        log("Рехаб: кружки [134] и [135] убраны из всех очередей (удалены владельцем)")
    except Exception as _e:
        log(f"Рехаб: удаление [134]/[135] — {_e}")


if ometa("tt_diag_1911b") != "done":     # 19.11: почему TikTok Рехаба ничего не ставит — пишем в журнал состояние очереди
    ometa("tt_diag_1911b", "done")
    def _ttd():
        time.sleep(25)
        try:
            a_ = agent_by_id("rehab")
            with olock:
                done_ids = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN "
                                                      "('scheduled','done','check')", ("rehab",))}
            cc = camp_candidates(a_, done_ids)
            log(f"TikTok диагностика (rehab): on={tiktok_on(a_)} auto={tt_auto(a_)} lock={TT_LOCK.locked()} "
                f"pause={TT_STATE['pause_until'].get('rehab', 0) > time.time()} live={TT_STATE['live'].get('rehab')} | "
                f"слоты={[x.strftime('%d.%m %H:%M') for x in tt_slots(a_)[:4]]} "
                f"слоты_нарезок={[x.strftime('%d.%m %H:%M') for x in tt_slots(a_, camp=True)[:4]]} | "
                f"кандидаты={[c['id'] for c in tt_candidates(a_, 8)]} нарезки={[c['id'] for c in cc[:8]]}")
        except Exception as _e:
            import traceback
            log("TikTok диагностика: " + traceback.format_exc()[-500:].replace("\n", " | "))
    threading.Thread(target=_ttd, daemon=True).start()


if ometa("yt_backfill_1911") != "done":     # 19.11: владелец попросил в YouTube ещё пару кружков за 16–17.11
    ometa("yt_backfill_1911", "done")
    def _ytb():
        time.sleep(20)
        try:
            a_ = agent_by_id("rehab")
            (Path(a_["folder"]) / "data" / "yt_backfill.json").write_text(
                json.dumps({"ids": [5780, 5779, 5778, 5777]}), encoding="utf-8")
            log("Рехаб: " + restart_agent(a_) + " — заново скачает 4 кружка за 16–17.11 только для YouTube")
        except Exception as _e:
            log(f"Рехаб: заказ кружков для YouTube — {_e}")
    threading.Thread(target=_ytb, daemon=True).start()


if ometa("camp9_retry_1911") != "done":     # 19.11: «Чтобы Выжить» не скачался (YouTube просил вход) — повтор с куками канала
    ometa("camp9_retry_1911", "done")
    with olock:
        odb.execute("UPDATE campaigns SET status='new', note='повтор: скачиваю с входом в YouTube' WHERE id=9"); odb.commit()
    CAMP.setdefault("tried", set()).discard(9)


if ometa("agents_247_2111") != "done":     # 21.11: публикация круглосуточно (без окон) — перезапуск агентов
    ometa("agents_247_2111", "done")
    def _r247():
        time.sleep(20)
        for _id in ("rehab", "comedy"):
            a_ = agent_by_id(_id)
            if a_:
                log(f"{a_['name']}: публикация круглосуточно — " + restart_agent(a_))
    threading.Thread(target=_r247, daemon=True).start()


if ometa("want_reset_2111") != "done":     # 21.11: раньше выключение офиса помечало агентов «выключены» — сбрасываем
    ometa("want_reset_2111", "done")
    for _id in ("rehab", "comedy"):
        ometa(f"want:{_id}", "1")


if ometa("want_on_2111b") != "done":     # 21.11 13:47: владелец запустил офис и ждёт, что агенты работают
    ometa("want_on_2111b", "done")
    for _id in ("rehab", "comedy"):
        ometa(f"want:{_id}", "1")


if ometa("cover_rehab_2111") != "done":     # 21.11: одна обложка «REHAB FAN LIVE» на все ролики Рехаба (TikTok + Instagram)
    ometa("cover_rehab_2111", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8") if SETTINGS.exists() else ""
        if "TT_COVER_REHAB=" not in _st:
            with open(SETTINGS, "a", encoding="utf-8") as _f:
                _f.write(("" if _st.endswith("\n") or not _st else "\n") +
                         "# обложка на все ролики Рехаба в TikTok (пусто — без своей обложки)\n"
                         "TT_COVER_REHAB=covers\\rehab_cover.jpg\n")
        _a = agent_by_id("rehab")
        _rs = Path(_a["folder"]) / "settings.txt"
        _t = _rs.read_text(encoding="utf-8-sig")
        if "COVER_IMAGE=" not in _t:
            _nl = "\r\n" if "\r\n" in _t else "\n"
            _rs.write_text(_t.rstrip() + _nl + "# одна обложка на все Reels (пусто — кадр из ролика)" + _nl +
                           "COVER_IMAGE=" + str(BASE / "covers" / "rehab_cover.jpg") + _nl, encoding="utf-8")
        threading.Thread(target=lambda: (time.sleep(25), log("Рехаб: обложка канала включена для TikTok и Instagram — "
                                                             + restart_agent(agent_by_id("rehab")))), daemon=True).start()
    except Exception as _e:
        log(f"Рехаб: обложка — {_e}")


if ometa("truba_relay_2211") != "done":     # 22.11: канал-пересылка из Труба подключён к Рехабу — перезапуск агента
    ometa("truba_relay_2211", "done")
    threading.Thread(target=lambda: (time.sleep(20), log("Рехаб: подключён канал из Труба — "
                                                         + restart_agent(agent_by_id("rehab")))), daemon=True).start()


if ometa("ext_rm_2211") != "done":     # 22.11: три Reels скачались вопреки «стоп» владельца — убираем из очередей
    ometa("ext_rm_2211", "done")
    try:
        _a = agent_by_id("rehab")
        db_write(_a, "UPDATE prepared SET status='removed', note=note || ' · снято: владелец просил не загружать' "
                     "WHERE note LIKE 'ext:%'")
        log("Рехаб: 3 Reels (ext) убраны из очередей TikTok/YouTube")
    except Exception as _e:
        log(f"Рехаб: снятие Reels — {_e}")


if ometa("banner_off_2211") != "done":     # 22.11: баннер Starlink выключен до 1000 подписчиков в TikTok Рехаба
    ometa("banner_off_2211", "done")
    try:
        _st = SETTINGS.read_text(encoding="utf-8")
        _new = re.sub(r"(?m)^TT_BANNER_REHAB=.*$", "TT_BANNER_REHAB=", _st)
        if _new != _st:
            SETTINGS.write_text(_new, encoding="utf-8")
        log("Рехаб: баннер в TikTok выключен (включим после 1000 подписчиков)")
    except Exception as _e:
        log(f"Рехаб: выключение баннера — {_e}")


if ometa("rehabks_2211") != "done":     # 22.11: подключён канал REHABKS (с 22.11, без повторов) — перезапуск агента
    ometa("rehabks_2211", "done")
    threading.Thread(target=lambda: (time.sleep(20), log("Рехаб: подключён канал REHABKS — "
                                                         + restart_agent(agent_by_id("rehab")))), daemon=True).start()


if ometa("long_first_2211") != "done":     # 22.11: первый длинный ролик-сборник для YouTube — собрать сегодня
    ometa("long_first_2211", "done")
    threading.Thread(target=lambda: (time.sleep(240), bg(long_build, agent_by_id("rehab"))), daemon=True).start()


if ometa("long_frames_2211") != "done":     # 22.11: первому длинному ролику — кадры и промт для своей обложки
    ometa("long_frames_2211", "done")

    def _long_frames():
        time.sleep(60)
        a_ = agent_by_id("rehab")
        for it in long_list("rehab"):
            w_ = long_dir("rehab") / it["id"]
            if it.get("status") != "built" or it.get("prompt") or not (w_ / "segments.json").exists():
                continue
            segs_ = json.loads((w_ / "segments.json").read_text(encoding="utf-8"))
            pick = [segs_[int(len(segs_) * p)]["i"] for p in (0.3, 0.55, 0.8)]
            meta_ = {"title": it.get("title", ""), "thumb": (it.get("title", "").split("|")[0]).strip()[:40]}
            th_ = _longvid(a_, ["thumb", str(w_), meta_["thumb"], str(segs_[0]["i"]), ",".join(map(str, pick))], 900, w_)
            long_update("rehab", it["id"], frames=int(th_.get("frames") or 0), prompt=long_cover_prompt(meta_))
            log(f"Рехаб: длинный ролик {it['id']} — кадры для обложки: {th_.get('frames')}")
    threading.Thread(target=_long_frames, daemon=True).start()


if ometa("long_retitle_2211b") != "done":     # 22.11: у первого длинного ролика ИИ не успел (лимит) — название и таймкоды заново
    ometa("long_retitle_2211", "done")

    def _long_retitle():
        time.sleep(45)
        a_ = agent_by_id("rehab")
        for it in long_list("rehab"):
            w_ = long_dir("rehab") / it["id"]
            if it.get("status") != "built" or not str(it.get("title", "")).startswith("ЛУЧШИЕ МОМЕНТЫ НЕДЕЛИ"):
                continue
            segs_ = json.loads((w_ / "segments.json").read_text(encoding="utf-8"))
            meta_ = long_ai_meta(a_, segs_)
            if meta_["title"].startswith("ЛУЧШИЕ МОМЕНТЫ НЕДЕЛИ"):
                log("Рехаб: длинный ролик — ИИ пока недоступен, название оставляю")
                continue
            m_ = json.loads((w_ / "meta.json").read_text(encoding="utf-8"))
            m_.update(title=meta_["title"], description=long_description(meta_, segs_))
            (w_ / "meta.json").write_text(json.dumps(m_, ensure_ascii=False, indent=1), encoding="utf-8")
            long_update("rehab", it["id"], title=meta_["title"], prompt=long_cover_prompt(meta_),
                        msg="готов — название и таймкоды обновлены, проверь и нажми «Опубликовать»")
            log(f"Рехаб: длинный ролик — новое название «{meta_['title']}»")
    threading.Thread(target=_long_retitle, daemon=True).start()


if ometa("ext_DgCkqMCNB0m_b") != "done":     # 22.11: владелец прислал Reels для TikTok + YouTube Shorts (+ длинный ролик)
    ometa("ext_DgCkqMCNB0m", "done")
    threading.Thread(target=lambda: (time.sleep(30), bg(ext_reel_add, agent_by_id("rehab"), "DgCkqMCNB0m")),
                     daemon=True).start()


if ometa("yt_limit_2211") != "done":     # 22.11 12:48: YouTube показал «Загрузка недоступна… через 24 часа»
    ometa("yt_limit_2211", "done")
    ometa("yt_limit:rehab", str(dt.datetime(2026, 11, 23, 13, 0).timestamp()))
    log("Рехаб: YouTube — дневной лимит загрузок, Shorts и длинный ролик продолжу 23.11 после 13:00")


if ometa("yt_verify_2211") != "done":     # 22.11: владелец хочет подтвердить канал по телефону — открыть окно проверки
    ometa("yt_verify_2211", "done")
    threading.Thread(target=lambda: (time.sleep(15), bg(youtube_login, "rehab", "https://www.youtube.com/verify")),
                     daemon=True).start()


if ometa("yt_verified_2211b") != "done":     # 22.11 12:52: канал подтверждён по телефону — лимит выше, паузу снимаем
    ometa("yt_verified_2211b", "done")
    ometa("yt_limit:rehab", "0")

    def _long_unlimit():
        time.sleep(20)          # функции длинных роликов объявлены ниже — ждём, пока офис загрузится
        for _it in long_list("rehab"):
            if _it.get("status") == "built":
                long_update("rehab", _it["id"], msg="канал подтверждён — можно нажать «Опубликовать»")
        log("Рехаб: канал YouTube подтверждён по телефону — загрузки возобновлены")
    threading.Thread(target=_long_unlimit, daemon=True).start()


if ometa("long_sched_2211") != "done":     # 22.11 вечер: длинный ролик выкладывает агент сам, с отложенной публикацией
    ometa("long_sched_2211", "done")

    def _long_fix_desc():
        time.sleep(20)
        w_ = long_dir("rehab") / "20261122_1129"
        try:
            m_ = json.loads((w_ / "meta.json").read_text(encoding="utf-8"))
            d_ = m_.get("description", "")
            d_ = d_.replace("5:17 Пауза без речи", "5:17 Немая сцена").replace("6:46 Пауза без речи", "6:46 Без слов")
            m_["description"] = d_
            (w_ / "meta.json").write_text(json.dumps(m_, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception as e:
            log(f"длинный ролик: описание — {e}")
    threading.Thread(target=_long_fix_desc, daemon=True).start()


if ometa("long_vid_2311") != "done":     # 23.11: id первого длинного ролика (для «Видео по теме» у Shorts)
    ometa("long_vid_2311", "done")
    threading.Thread(target=lambda: (time.sleep(20), long_update("rehab", "20261122_1129", video_id="ZUPtZ4tZRic",
                                                                status="published", msg="опубликован 23.11 в 09:00")),
                     daemon=True).start()


if ometa("yt_retitle_2311") != "done":     # 23.11: новые названия у шортсов, что уже стоят с таймером
    ometa("yt_retitle_2311", "done")
    threading.Thread(target=lambda: (time.sleep(60), bg(yt_retitle_scheduled, agent_by_id("rehab"))), daemon=True).start()


if ometa("yt_redesc_2311b") != "done":     # 23.11: описания без повтора названия + теги (названия оставляем)
    ometa("yt_redesc_2311b", "done")
    threading.Thread(target=lambda: (time.sleep(90), bg(yt_retitle_scheduled, agent_by_id("rehab"), False)),
                     daemon=True).start()


if ometa("yt_all_2311") != "done":     # 23.11: привести в порядок ВСЕ загруженные видео (и вышедшие), не только очередь
    ometa("yt_all_2311", "done")
    threading.Thread(target=lambda: (time.sleep(120), bg(yt_retitle_scheduled, agent_by_id("rehab"), False, True)),
                     daemon=True).start()


if ometa("ig_nopin_2311") != "done":     # 23.11: вопрос уже в подписи — комментарий с тем же вопросом не нужен
    ometa("ig_nopin_2311", "done")

    def _ig_nopin():
        time.sleep(30)
        a_ = agent_by_id("rehab")
        if a_ and agent_pids(a_) and ometa("want:rehab") != "0":
            log("Рехаб: перезапуск — без дубля вопроса в комментарии Instagram")
            restart_agent(a_)
    threading.Thread(target=_ig_nopin, daemon=True).start()


if ometa("yt_fix133_2311") != "done":     # 23.11: у шорта [133] не был записан id — дописываем и приводим в порядок
    ometa("yt_fix133_2311", "done")
    with olock:
        odb.execute("UPDATE yt_posts SET video_id='JjW9ao5IhDc' WHERE agent='rehab' AND id=6 AND clip_id=133")
        odb.commit()
    threading.Thread(target=lambda: (time.sleep(60), bg(yt_retitle_scheduled, agent_by_id("rehab"), False, True, (133,))),
                     daemon=True).start()


if ometa("long_remix_2311") != "done":     # 23.11: длинный ролик — перемонтаж «с вау-эффектом», новое название, заново на YouTube
    ometa("long_remix_2311", "done")
    threading.Thread(target=lambda: (time.sleep(45), bg(long_remix, agent_by_id("rehab"), "20261122_1129",
                     "ТАЙНЫЙ ПОКЛОННИК В РЕХАБЕ?! 🍫 СПОР ИЗ-ЗА КУРТКИ И ЛЕТИМ В МОСКВУ ✈️ | ЛАЙФ РЕХАБ")),
                     daemon=True).start()


if ometa("long_autopub_2311") != "done":     # 23.11: перемонтированный ролик — публиковать сразу, без кнопки
    ometa("long_autopub_2311", "done")

    def _long_autopub():
        time.sleep(30)
        a_ = agent_by_id("rehab")
        it_ = next((x for x in long_list("rehab") if x["id"] == "20261122_1129"), None)
        if it_ and it_.get("status") == "built" and it_.get("publish_now"):
            long_update("rehab", "20261122_1129", want_cover=True)
            long_publish(a_, "20261122_1129", "now")
    threading.Thread(target=_long_autopub, daemon=True).start()


if ometa("long_retry_2411") != "done":     # 24.11: перемонтированный ролик — загрузить снова (выход 24.11 в 16:00)
    ometa("long_retry_2411", "done")

    def _long_retry():
        time.sleep(40)
        it_ = next((x for x in long_list("rehab") if x["id"] == "20261122_1129"), None)
        if it_ and it_.get("status") == "built":
            bg(long_publish, agent_by_id("rehab"), "20261122_1129", "now")   # время берётся из schedule_at.txt (16:00)
    threading.Thread(target=_long_retry, daemon=True).start()


if ometa("tt_rehab_fix_2411") != "done":     # 24.11: обычные ролики Рехаба снова в TikTok; новые подписи; перезапуск агента
    ometa("tt_rehab_fix_2411", "done")
    with olock:      # подписи TikTok для ещё не вышедших роликов Рехаба — придумать заново по новым правилам
        odb.execute("DELETE FROM tiktok_caps WHERE agent='rehab' AND clip_id NOT IN (SELECT clip_id FROM tiktok_posts "
                    "WHERE agent='rehab' AND status IN ('scheduled','done','check'))")
        odb.commit()

    def _rehab_restart_2411():
        time.sleep(30)
        a_ = agent_by_id("rehab")
        if a_ and agent_pids(a_) and ometa("want:rehab") != "0":
            log("Рехаб: перезапуск — «продолжение в Трубе», подготовка впрок 30 роликов")
            restart_agent(a_)
    threading.Thread(target=_rehab_restart_2411, daemon=True).start()


if ometa("rehab_restart_2411b") != "done":     # 24.11: склейка с продолжением — и для кружков
    ometa("rehab_restart_2411b", "done")
    threading.Thread(target=lambda: (time.sleep(30), agent_pids(agent_by_id("rehab")) and ometa("want:rehab") != "0"
                                      and restart_agent(agent_by_id("rehab"))), daemon=True).start()


if ometa("cont_5864_2411") != "done":     # 24.11: кружок LIFE REHAB 09:38 [5864] — продолжение владелец переслал из Трубы
    ometa("cont_5864_2411", "done")

    def _cont_5864():
        time.sleep(15)
        a_ = agent_by_id("rehab")
        until = (dt.datetime.now() + dt.timedelta(hours=12)).isoformat(timespec="minutes")
        db_write(a_, "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", ("cont_wait:5864", until))
        for _ in range(40):                 # ждём, пока агент увидит пересланное видео в канале-пересылке
            rows = db_query(a_, "SELECT id FROM videos WHERE channel='Рехаб · из Трубы' AND posted_at>='2026-11-24T18' "
                                "AND status='pending' ORDER BY msg_id")
            got = db_query(a_, "SELECT value FROM meta WHERE key='cont_partner:5864'")
            if got:
                log(f"Рехаб: [5864] связан с продолжением из Трубы [{got[0][0]}]")
                return
            if rows:
                pid = rows[0][0]
                db_write(a_, "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", ("cont_partner:5864", str(pid)))
                db_write(a_, "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (f"cont_of:{pid}", "5864"))
                log(f"Рехаб: кружок [5864] (09:38) + продолжение из Трубы [{pid}] — склею в одну историю")
                return
            time.sleep(60)
        log("Рехаб: продолжение из Трубы для [5864] так и не появилось в канале-пересылке")
    threading.Thread(target=_cont_5864, daemon=True).start()


if ometa("rehab_restart_2511") != "done":     # 25.11: склейки с Трубой — в подготовку первыми
    ometa("rehab_restart_2511", "done")
    threading.Thread(target=lambda: (time.sleep(30), agent_pids(agent_by_id("rehab")) and ometa("want:rehab") != "0"
                                      and restart_agent(agent_by_id("rehab"))), daemon=True).start()


if ometa("rehab_restart_2611") != "done":     # 26.11: агент Рехаба не падает при обрыве связи с Telegram
    ometa("rehab_restart_2611", "done")
    threading.Thread(target=lambda: (time.sleep(30), agent_pids(agent_by_id("rehab")) and ometa("want:rehab") != "0"
                                      and not agent_held(agent_by_id("rehab"))
                                      and restart_agent(agent_by_id("rehab"))), daemon=True).start()


if ometa("clips_format_v2") != "done":     # 11.11: канал СМЕХОТЕРАПИЯ — только нарезки по ссылкам владельца
    ometa("clips_format_v2", "done")
    try:
        with olock:
            # владелец очистил очередь в TikTok Studio — у себя тоже снимаем всё, что ещё не вышло
            _q = odb.execute("SELECT id, clip_id FROM tiktok_posts WHERE agent='comedy' AND status='scheduled' "
                             "AND slot>'2026-11-11T01:15'").fetchall()
            for _r in _q:
                odb.execute("UPDATE tiktok_posts SET status='failed', note='снят: очередь очищена, новый формат' WHERE id=?",
                            (_r[0],))
            _redo = [-_r[1] for _r in _q if _r[1] < 0]          # не вышедшие клипы кампании — пересоберём в новом виде
            for _k in _redo:
                odb.execute("DELETE FROM camp_clips WHERE id=?", (_k,))
            if _redo:
                odb.execute("UPDATE campaigns SET status='new', note='пересборка в новом формате' WHERE id=1")
            odb.commit()
        log(f"новый формат СМЕХОТЕРАПИИ: только нарезки; снято из очереди TikTok {len(_q)}, пересоберу клипов {len(_redo)}")
    except Exception as _e:
        log(f"новый формат: {_e}")
if ometa("comedy_old_stock_off") != "done":     # 11.11: старые готовые ролики (не нарезки) убираем из «Готовых»; файлы целы
    ometa("comedy_old_stock_off", "done")
    try:
        _a = agent_by_id("comedy")
        _n = db_write(_a, "UPDATE clips SET status='rejected', note='старый формат — снят 11.11' WHERE status='ready' "
                          "AND IFNULL(note,'') NOT LIKE 'campclip:%'") if _a else 0
        log(f"СМЕХОТЕРАПИЯ: старые готовые ролики убраны из очереди — {_n} шт. (файлы на диске не тронуты)")
    except Exception as _e:
        log(f"старые готовые ролики: {_e}")
if ometa("office_slim_1111") != "done":     # 11.11: видеостудия по сценариям больше не работает — план очищаем
    ometa("office_slim_1111", "done")
    try:
        with olock:
            _n = odb.execute("UPDATE studio_plan SET status='cancelled' WHERE status='planned'").rowcount
            odb.commit()
        log(f"офис: план видеостудии очищен ({_n} сценариев) — канал из нарезок, сценарии не нужны")
    except Exception as _e:
        log(f"очистка плана студии: {_e}")
if ometa("camp1_more_1111") != "done":     # 11.11: владелец попросил нарезок на сутки вперёд по «Городу Крыс 2»
    ometa("camp1_more_1111", "done")
    ometa("camp_more:1", "12")
    with olock:
        odb.execute("UPDATE campaigns SET status='new', note='ещё 12 нарезок — выбираю новые моменты' WHERE id=1")
        odb.commit()
if ometa("gta_pilot_2") != "done":     # 17.11: пробный GTA-ролик — трейлеры Rockstar + бесплатный голос (gta\gta_pilot.py)
    ometa("gta_pilot_2", "done")
    def _gta_pilot():
        try:
            time.sleep(20)            # даём офису подняться
            _a = agent_by_id("comedy")
            _y = str(_agent_py(_a)) if _a else sys.executable
            subprocess.run([str(tt_python() if tt_python().exists() else sys.executable), str(BASE / "gta" / "gta_pilot.py"), _y],
                           timeout=7200, creationflags=0x08000000 if IS_WIN else 0)
            log("GTA: пробные материалы готовы (трейлеры и голос) — gta\\pilot")
        except Exception as _e:
            log(f"GTA: пробные материалы — ошибка {_e}")
    threading.Thread(target=_gta_pilot, daemon=True).start()
if ometa("gta_voice_1") != "done":     # 17.11: голос для пробного GTA-ролика (gta\gta_voice.py)
    ometa("gta_voice_1", "done")
    def _gta_voice():
        try:
            time.sleep(15)
            subprocess.run([str(tt_python() if tt_python().exists() else sys.executable), str(BASE / "gta" / "gta_voice.py")],
                           timeout=1800, creationflags=0x08000000 if IS_WIN else 0)
            log("GTA: голос для пробного ролика готов")
        except Exception as _e:
            log(f"GTA: голос — ошибка {_e}")
    threading.Thread(target=_gta_voice, daemon=True).start()
if ometa("comedy_ja_queue_2") != "done":     # 17.11: подписи СМЕХОТЕРАПИИ на японском — переводим очередь Instagram (1-я попытка прервалась перезапуском)
    ometa("comedy_ja_queue_2", "done")
    def _ja_queue():
        try:
            time.sleep(40)
            a = agent_by_id("comedy")
            if not a or cap_lang("comedy") != "ja" or not ai_ok():
                return
            rows = [r for r in db_query(a, "SELECT id, caption FROM clips WHERE status='ready' AND note LIKE 'campclip:%'")
                    if not re.search(r"[\u3040-\u30ff]", r["caption"] or "")]
            if not rows:
                return
            done = 0
            for i in range(0, len(rows), 15):
                part = rows[i:i + 15]
                items = [{"id": r["id"], "caption": r["caption"]} for r in part]
                res = _json_from(brain_ask(
                    "Переведи подписи к коротким юмористическим роликам на естественный разговорный японский, как пишут "
                    "японские блогеры. Сохрани смысл, вопрос к зрителю и эмодзи. Строку «Полный выпуск — на YouTube-канале X» "
                    "переведи как «フル動画はYouTubeチャンネル「X」で». Хэштеги замени на японские по теме "
                    "(4–5 штук, всегда #お笑い #おもしろ動画), хэштег с именем автора оставь как есть. Ничего не выдумывай.\n"
                    'Ответ — ТОЛЬКО JSON: {"items":[{"id":1,"caption":"..."}]}\n\n' + json.dumps({"items": items}, ensure_ascii=False),
                    timeout=600, light=True)) or {}
                for x in (res.get("items") or []):
                    cap = str(x.get("caption") or "").strip()
                    if cap and re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", cap):
                        db_write(a, "UPDATE clips SET caption=?, tiktok_caption=?, comment='' WHERE id=?", (cap, cap, int(x["id"])))
                        done += 1
            log(f"СМЕХОТЕРАПИЯ: подписи очереди Instagram переведены на японский — {done} из {len(rows)}")
        except Exception as _e:
            log(f"перевод подписей на японский: {str(_e)[:150]}")
    threading.Thread(target=_ja_queue, daemon=True).start()
if ometa("rehab_yt_1711") != "done":     # 17.11: нарезки для Рехаба из выпуска LIFE REHAB + наблюдение за их каналом
    ometa("rehab_yt_1711", "done")
    def _rehab_yt():
        try:
            time.sleep(30)
            _r, _t = agent_camp_defaults("rehab")
            campaign_add("rehab", "https://www.youtube.com/watch?v=5yXJJxv4jQk", "auto", _r, _t, "auto", 10, "")
            log("Рехаб: выпуск с YouTube поставлен в нарезки")
            log(watch_add("rehab", "https://www.youtube.com/@life_rehab"))
        except Exception as _e:
            log(f"Рехаб YouTube: {str(_e)[:150]}")
    threading.Thread(target=_rehab_yt, daemon=True).start()
if ometa("camp_now_once") != "done":
    ometa("camp_now_once", "done")
    ometa("camp_now:comedy", "1")
if ometa("camp1_retry2") != "done":
    ometa("camp1_retry2", "done")
    with olock:
        odb.execute("UPDATE campaigns SET status='new', note='повтор после исправления' WHERE id=1 AND status='failed'")
        odb.commit()
if ometa("camp1_redo_clip1") != "done":     # первый клип был с нашими субтитрами (Remotion) — пересобираем
    ometa("camp1_redo_clip1", "done")
    with olock:
        _old = odb.execute("SELECT id, file FROM camp_clips WHERE campaign=1").fetchall()
        for _r in _old:
            odb.execute("UPDATE tiktok_posts SET status='failed', note='пересобран без наших субтитров' "
                        "WHERE agent='comedy' AND clip_id=? AND status IN ('scheduled','done','check')", (-_r["id"],))
            odb.execute("DELETE FROM camp_clips WHERE id=?", (_r["id"],))
            Path(_r["file"]).unlink(missing_ok=True)
        odb.execute("UPDATE campaigns SET status='new', note='пересобираю без наших субтитров' WHERE id=1")
        odb.commit()
    ometa("camp_now:comedy", "0")       # первый новый клип встанет на ближайший час, а не «сразу»
if ometa("camp1_retry") != "done" and (BASE / "campaigns" / "1" / "picks.json").exists():
    ometa("camp1_retry", "done")
    with olock:
        odb.execute("UPDATE campaigns SET status='new', note='моменты выбраны вручную — режу' WHERE id=1 AND status='failed'")
        odb.commit()
def clips_only(a: dict) -> bool:
    """Канал только из нарезок по ссылкам владельца (CLIPS_ONLY_<КАНАЛ>=1): найденные раньше ролики в TikTok не идут."""
    return read_settings(SETTINGS).get(f"CLIPS_ONLY_{a['id'].upper()}", "0") == "1"


if ometa("camp4_retry_1711") != "done":     # 17.11: кампания #4 (рехаб) упала из-за yt_dlp в venv рехаба — повторяем
    ometa("camp4_retry_1711", "done")
    try:
        with olock:
            odb.execute("UPDATE campaigns SET status='new', note='повтор после исправления yt-dlp' WHERE id=4 AND agent='rehab'"); odb.commit()
        CAMP.setdefault("tried", set()).discard(4)
        log("кампания #4: повторяю — yt-dlp теперь берётся из venv, где он установлен")
    except Exception as _e:
        log(f"кампания #4: не удалось перезапустить: {_e}")


RU_MON = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7, "августа": 8,
          "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}


def banner_budget_check(aid: str) -> dict:
    """Проверяет остаток бюджета рекламной кампании (TT_BANNER_CAMP_<КАНАЛ> — ссылка на кампанию Prime Oracles).
    Баннер ставится, только пока осталось не меньше TT_BANNER_MIN_BUDGET долларов и кампания не закончилась."""
    cfg = read_settings(SETTINGS)
    url = (cfg.get(f"TT_BANNER_CAMP_{aid.upper()}") or "").strip()
    if not url:
        return {}
    try:
        min_b = float(cfg.get("TT_BANNER_MIN_BUDGET", "10") or 10)
    except ValueError:
        min_b = 10.0
    try:
        r = subprocess.run([str(tt_python()), str(BASE / "budget_check.py"), url], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=240, creationflags=0x08000000 if IS_WIN else 0)
        res = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception as e:
        res = {"ok": False, "err": str(e)[:200]}
    prev = json.loads(ometa(f"banner_budget:{aid}") or "{}")
    if not res.get("ok"):
        log(f"бюджет баннера ({aid}): не удалось проверить — {str(res.get('err'))[:120]}")
        return prev
    ended = False
    m = re.match(r"(\d{1,2})\s+([а-я]+)\s+(\d{4})", (res.get("end") or "").lower())
    if m and m.group(2) in RU_MON:
        try:
            ended = dt.date.today() > dt.date(int(m.group(3)), RU_MON[m.group(2)], int(m.group(1)))
        except ValueError:
            pass
    ok = (res["left"] >= min_b) and not res.get("closed") and not ended
    st = {"ok": ok, "left": res["left"], "budget": res.get("budget"), "end": res.get("end"), "at": time.time(),
          "why": "" if ok else ("кампания закончилась" if ended or res.get("closed") else f"осталось меньше ${min_b:g}")}
    ometa(f"banner_budget:{aid}", json.dumps(st, ensure_ascii=False))
    if prev.get("ok") != ok or not prev:
        log(f"бюджет баннера ({aid}): осталось ${res['left']:g}" + ("" if ok else f" — {st['why']}, баннер выключен"))
    return st


def banner_allowed(aid: str) -> bool:
    """Баннер можно ставить: кампания не задана (без контроля) или последняя проверка (не старше 48 ч) — бюджет есть."""
    if not (read_settings(SETTINGS).get(f"TT_BANNER_CAMP_{aid.upper()}") or "").strip():
        return True
    st = json.loads(ometa(f"banner_budget:{aid}") or "{}")
    return bool(st.get("ok")) and time.time() - float(st.get("at") or 0) < 48 * 3600    # обрывы интернета — до 2 суток


def tt_cover_first(a: dict, src: str) -> str:
    """Обложка канала первым кадром ролика (0.1 с). TikTok иногда теряет загруженную обложку и ставит первый
    кадр видео — тогда первым кадром и будет наша обложка. Не получилось — отдаём исходный файл."""
    cfg = read_settings(SETTINGS)
    cov = (cfg.get(f"TT_COVER_{a['id'].upper()}") or "").strip()
    if not cov or cfg.get("TT_COVER_FIRST_FRAME", "1") != "1":
        return src
    cov_p = Path(cov) if Path(cov).is_absolute() else BASE / cov
    if not cov_p.exists():
        return src
    out = TT_DIR / a["id"] / "cover_first" / f"{Path(src).stem}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    for old in out.parent.glob("*.mp4"):
        old.unlink(missing_ok=True)
    return cover_first(str(cov_p), src, out, a["name"]) or src


def cover_first(cov: str, src: str, out: Path, who: str) -> str:
    """Копия ролика, где первые 0.1 с — обложка. Не вышло — пустая строка."""
    try:
        pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate",
                             "-of", "csv=p=0:s=x", src], capture_output=True, text=True, timeout=60,
                            creationflags=0x08000000 if IS_WIN else 0).stdout.strip().split("x")
        w, h = int(pr[0]) // 2 * 2, int(pr[1]) // 2 * 2
        a_, _, b_ = pr[2].partition("/")
        fps = min(60, max(15, round(int(a_) / int(b_ or 1), 3))) if int(b_ or 1) else 30
        has_a = bool(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                                     "-of", "csv=p=0", src], capture_output=True, text=True, timeout=60,
                                    creationflags=0x08000000 if IS_WIN else 0).stdout.strip())
        fc = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps},format=yuv420p[c];"
              f"[1:v]scale={w}:{h},setsar=1,fps={fps},format=yuv420p[v];"
              "[2:a]aformat=sample_rates=44100:channel_layouts=stereo[sa];")
        if has_a:
            fc += "[1:a]aresample=44100,aformat=sample_rates=44100:channel_layouts=stereo[ma];[c][sa][v][ma]concat=n=2:v=1:a=1[ov][oa]"
        else:
            fc += "[c][v]concat=n=2:v=1:a=0[ov];[sa]anull[oa]"
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-t", "0.1", "-i", cov, "-i", src,
                            "-f", "lavfi", "-t", "0.1", "-i", "anullsrc=r=44100:cl=stereo", "-filter_complex", fc,
                            "-map", "[ov]", "-map", "[oa]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
                            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)],
                           capture_output=True, text=True, timeout=600, creationflags=0x08000000 if IS_WIN else 0)
        if r.returncode == 0 and out.exists() and out.stat().st_size > 10000:
            return str(out)
        log(f"{who}: обложка первым кадром — ffmpeg: {(r.stderr or '')[-150:]}")
    except Exception as e:
        log(f"{who}: обложка первым кадром — {str(e)[:150]}")
    return ""


def tt_banner(a: dict, c: dict) -> Path | None:
    """Рекламный баннер поверх ролика только для TikTok (TT_BANNER_<КАНАЛ>=путь к видео баннера на зелёном фоне).
    Баннер зациклен с первого до последнего кадра, в верхней трети под шапкой TikTok; у нарезок из выпусков
    крючок сверху размывается, чтобы баннер не налезал на текст. Ролики короче TT_BANNER_MIN_SEC — без баннера."""
    cfg = read_settings(SETTINGS)
    rel = (cfg.get(f"TT_BANNER_{a['id'].upper()}") or "").strip()
    if not rel:
        return None
    if not banner_allowed(a["id"]):
        if ometa(f"banner_budget:{a['id']}") and ometa(f"banner_off_note:{a['id']}") != dt.date.today().isoformat():
            ometa(f"banner_off_note:{a['id']}", dt.date.today().isoformat())
            log(f"{a['name']}: бюджет рекламной кампании закончился или не проверен — ролики идут в TikTok без баннера")
        return None
    bn = Path(rel) if Path(rel).is_absolute() else BASE / rel
    src = Path(str(c.get("file") or ""))
    if not bn.exists() or not src.exists():
        return None
    nw = 0x08000000 if IS_WIN else 0
    try:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                                   capture_output=True, text=True, timeout=60, creationflags=nw).stdout.strip() or 0)
    except Exception:
        dur = 0
    try:
        min_sec = float(cfg.get("TT_BANNER_MIN_SEC", "36") or 36)
    except ValueError:
        min_sec = 36
    if dur < min_sec:
        return None
    out_dir = TT_DIR / a["id"] / "banner"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.mp4"):          # старые версии с баннером храним 3 дня
        if time.time() - old.stat().st_mtime > 3 * 86400:
            old.unlink(missing_ok=True)
    try:
        bw = min(1000, max(360, int(cfg.get("TT_BANNER_WIDTH", "520") or 520))) // 2 * 2
    except ValueError:
        bw = 520
    out = out_dir / f"{zlib.crc32((str(src) + bn.name + str(bw)).encode()):08x}.mp4"
    if out.exists() and out.stat().st_size > 100000:
        return out
    key = cfg.get("TT_BANNER_KEY", "0x00FE00")
    bnf = "[1:v]crop=iw-48:ih-48:24:24,colorkey=" + key + ":0.30:0.08,scale=" + str(bw) + ":-2:flags=lanczos,format=yuva420p[bn];"
    if c.get("campaign"):    # нарезка из выпуска: сверху размытый фон с крючком — убираем крючок под баннером
        vf = "[0:v]split[m][t];[t]crop=1080:520:0:0,boxblur=40:4[tb];[m][tb]overlay=0:0[w];" + bnf + \
             "[w][bn]overlay=(W-w)/2:335-h/2:shortest=1[v]"
    else:
        vf = "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2[w];" + bnf + \
             "[w][bn]overlay=(W-w)/2:335-h/2:shortest=1[v]"
    tmp = out.with_suffix(".part.mp4")
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-stream_loop", "-1", "-i", str(bn),
                        "-filter_complex", vf, "-map", "[v]", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
                        "-crf", "20", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(tmp)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, creationflags=nw)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 100000:
        log(f"{a['name']}: баннер не наложился — {(r.stderr or '')[-160:]}")
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(out)
    return out


def tt_candidates(a: dict, limit: int = 10) -> list[dict]:
    t = READY_TABLE.get(a.get("type"))
    with olock:
        done_ids = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN ('scheduled','done','check','skipped')", (a["id"],))}
    if clips_only(a):
        return tt_drop_stuck(a, rulecheck.passed(a, camp_candidates(a, done_ids)))[:limit]
    rows = db_query(a, f"SELECT * FROM {t} WHERE status IN ('ready','published','phone','ext') "
                       "AND file IS NOT NULL ORDER BY id DESC LIMIT 120")
    rows = [dict(r) for r in rows]
    rows = [r for r in rows if r["id"] not in done_ids and Path(r["file"]).exists()
            and not str(r.get("note") or "").startswith("campclip:")      # нарезки из выпусков уже были в TikTok
            and "campaigns" not in Path(str(r.get("file") or "")).parts
            and r.get("status") != "removed"]
    # серии «Часть 1/4, 2/4…» — строго по порядку и подряд; между сериями: сначала уже вышедшие в Instagram, потом свежие
    groups = {}
    for r in rows:
        key = ("s", r.get("video_ids")) if part_no(r) else ("one", r["id"])
        groups.setdefault(key, []).append(r)
    order = sorted(groups.values(), key=lambda g: (0 if any(x["status"] == "published" for x in g) else 1,
                                                    -max(x["id"] for x in g)))
    out = [x for g in order for x in sorted(g, key=part_no)]
    # нарезки кампаний и обычные ролики — у каждых свои времена; раньше нарезки занимали всю пачку,
    # и обычные ролики Рехаба с 17.11 в TikTok не попадали
    return (tt_drop_stuck(a, rulecheck.passed(a, camp_candidates(a, done_ids)))[:limit]
            + tt_drop_stuck(a, rulecheck.passed(a, out))[:limit])


TT_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
TT_MAX_FAILS = 6        # столько неудач по вине самого ролика за 2 суток — и он больше не держит очередь


def tt_drop_stuck(a: dict, cands: list[dict]) -> list[dict]:
    """Убирает из очереди TikTok ролики, которые её держат:
    • подпись или текст на японском, а канал уже на русском (японский текст вшит в само видео);
    • ролик раз за разом не принимает TikTok. Сбои браузера (не открылся, файл занят) и даты или времени,
      которые офис не смог выставить, — не вина ролика, их не считаем."""
    if not cands:
        return cands
    aid, lang = a["id"], cap_lang(a["id"])
    since = (dt.datetime.now() - dt.timedelta(days=2)).isoformat(timespec="minutes")
    with olock:
        fails = dict(odb.execute(
            "SELECT clip_id, count(*) FROM tiktok_posts WHERE agent=? AND status='failed' AND sent_at>=? "
            "AND note NOT LIKE '%TargetClosed%' AND note NOT LIKE '%WinError 32%' AND note NOT LIKE '%launch_persistent%' "
            "AND note NOT LIKE '%Войти заново%' AND note NOT LIKE '%выставляю время%' AND note NOT LIKE '%TikTok не открылся%' "
            "GROUP BY clip_id", (aid, since)).fetchall())
    keep, now = [], dt.datetime.now().isoformat(timespec="minutes")
    for c in cands:
        why = ""
        if lang != "ja" and TT_CJK.search(str(c.get("caption") or "") + str(c.get("hook") or "") + str(c.get("title") or "")):
            why = "подпись и текст на японском, а канал на русском — пропущен"
        elif fails.get(c["id"], 0) >= TT_MAX_FAILS:
            why = f"TikTok не принял его {fails[c['id']]} раз подряд — пропущен, чтобы не держать очередь"
        if not why:
            keep.append(c)
            continue
        with olock:
            odb.execute("INSERT INTO tiktok_posts(agent, clip_id, status, sent_at, done_at, caption, slot, note) "
                        "VALUES(?,?,?,?,?,?,?,?)", (aid, c["id"], "skipped", now, now, str(c.get("caption") or "")[:500], "", why))
            if c["id"] < 0:
                odb.execute("UPDATE camp_clips SET status='skipped' WHERE id=?", (-c["id"],))
            odb.commit()
        log(f"{a['name']}: TikTok — ролик [{c['id']}] {why}")
    return keep


def tiktok_auto_plan(a: dict, bot=None) -> str:
    """Загружает ролики в TikTok Studio на свободные времена на TIKTOK_AHEAD_DAYS дней вперёд (отложенная публикация)."""
    aid = a["id"]
    if TT_STATE["pause_until"].get(aid, 0) > time.time():
        return "пауза после ошибок"
    # браузер для TikTok — один на все каналы (бережём память): второй канал ждёт своей очереди, а не пропускается
    if TT_STATE.setdefault("queued", {}).get(aid):
        return "уже в очереди"
    TT_STATE["queued"][aid] = True
    try:
        if not TT_LOCK.acquire(timeout=3 * 3600):
            return "очередь TikTok занята слишком долго"
    finally:
        TT_STATE["queued"][aid] = False
    done = 0
    try:
        TT_STATE["busy"] = True
        if a.get("type") == "comedy":       # всё, что уже стоит в TikTok, отмечаем у агента (без ожидания статистики)
            try:
                tt_agent_columns(a)
                with olock:
                    done_rows = odb.execute("SELECT clip_id, COALESCE(slot, sent_at) FROM tiktok_posts WHERE agent=? "
                                            "AND status IN ('scheduled','done','check')", (aid,)).fetchall()
                for cid, when in done_rows:
                    db_write(a, "UPDATE clips SET tt_posted_at=COALESCE(tt_posted_at, ?) WHERE id=?", (when, cid))
            except Exception as e:
                log(f"{a['name']}: отметка TikTok-роликов — {str(e)[:80]}")
            try:
                camp_sync_instagram(a)
            except Exception as e:
                log(f"{a['name']}: нарезки → Instagram: {str(e)[:120]}")
        if a.get("type") == "rehab":
            try:
                camp_sync_rehab(a)
            except Exception as e:
                log(f"{a['name']}: нарезки → Instagram: {str(e)[:120]}")
        try:
            tt_recover_series(a)
        except Exception as e:
            log(f"{a['name']}: восстановление частей серии — {str(e)[:100]}")
        batch = int(read_settings(SETTINGS).get("TIKTOK_BATCH", "6") or 6)
        TT_STATE.setdefault("replan", {}).pop(aid, None)
        slots, cands = tt_slots(a)[:batch], tt_candidates(a, batch)
        camp_slots = tt_slots(a, camp=True)
        # часть серии ставим только ПОСЛЕ уже стоящих предыдущих частей и ДО следующих; не влезает — ждёт
        bounds, pairs, free = tt_series_bounds(a), [], list(slots)
        rush = json.loads(ometa(f"rush_tt:{aid}") or "[]")
        if rush:            # срочная серия из Трубы: все части сейчас, строго по порядку, остальное — в следующий заход
            with olock:
                on_tt = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=? AND status IN "
                                                   "('scheduled','done','check')", (aid,))}
            t_ = READY_TABLE.get(a.get("type"))
            rows_ = {r["id"]: dict(r) for r in db_query(a, f"SELECT * FROM {t_} WHERE id IN ({','.join('?' * len(rush))})",
                                                         tuple(rush))}
            nowm = dt.datetime.now().replace(second=0, microsecond=0)
            cands = []
            for k_, i_ in enumerate(rush):
                if i_ in on_tt or i_ not in rows_ or not Path(str(rows_[i_]["file"])).exists():
                    continue
                if rulecheck.on(a) and rulecheck.check(a, rows_[i_]) != "ok":
                    continue
                pairs.append((nowm + dt.timedelta(seconds=k_), dict(rows_[i_], publish_now=True, rush=True)))
            if not pairs:
                ometa(f"rush_tt:{aid}", "")
        camp = [c for c in cands if c.get("campaign")]
        if camp and ometa(f"camp_now:{aid}") == "1":     # владелец попросил первый клип выложить сразу, без очереди
            ometa(f"camp_now:{aid}", "0")
            pairs.append((dt.datetime.now().replace(second=0, microsecond=0), dict(camp.pop(0), publish_now=True)))
        pairs += clipq.assign(a, camp, camp_slots)
        for c in cands:
            if c.get("campaign"):
                continue
            n = part_no(c)
            lo = max((v for (k, p), v in bounds.items() if k == c.get("video_ids") and p < n), default="") if n else ""
            hi = min((v for (k, p), v in bounds.items() if k == c.get("video_ids") and p > n), default="9") if n else "9"
            if hi != "9" and hi < dt.datetime.now().isoformat(timespec="minutes"):
                hi = "9"         # следующая часть уже вышла раньше — порядок не восстановить, ставим в любое свободное время
            pick = next((x for x in free if lo < x.isoformat(timespec="minutes") < hi), None)
            if pick is None:
                if n and free:       # свободные места есть, но не между частями; нет мест вообще — просто очередь
                    log(f"{a['name']}: часть {n} серии [{c['id']}] не встаёт по порядку между уже запланированными — жду")
                continue
            free.remove(pick)
            pairs.append((pick, c))
            if n:
                bounds[(c.get("video_ids"), n)] = pick.isoformat(timespec="minutes")
        pairs.sort(key=lambda x: x[0])
        smart = tiktok_smart_captions(a, [c for _, c in pairs if not c.get("campaign")]) if pairs else {}
        for slot, c in pairs:
            if c.get("campaign") and not clipq.alive(-c["id"]):       # владелец убрал клип, пока шла загрузка остальных
                continue
            if TT_STATE["replan"].get(aid) and not c.get("rush"):     # порядок поменяли — следующий заход соберёт новый
                break
            TT_STATE["up"] = c["id"]
            cap = c["caption"] if c.get("campaign") else (smart.get(c["id"]) or tiktok_caption(a, c["caption"]))
            cap = rulecheck.caption(a, cap)
            cf = TT_DIR / aid / "caption.txt"
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(cap, encoding="utf-8")
            utc = "now" if TT_STATE["live"].get(aid) or c.get("publish_now") else \
                slot.astimezone(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="minutes")
            staff_set(f"ag_{aid}_publisher", f"TikTok: загружаю ролик на {slot:%d.%m %H:%M}…", 600)
            try:
                up = str(c["file"])
                try:
                    bfile = tt_banner(a, c)
                except Exception as _be:
                    bfile = None
                    log(f"{a['name']}: баннер — {str(_be)[:120]}")
                if bfile:
                    up = str(bfile)
                src, up = up, tt_cover_first(a, up)
                res = tt_run(["upload", aid, up, str(cf), utc], 900, first=up != src)
                if bfile:
                    res["msg"] = "🏷 баннер · " + str(res.get("msg") or "")
            except Exception as e:
                res = {"ok": False, "msg": str(e)[:200]}
            now = dt.datetime.now().isoformat(timespec="minutes")
            with olock:
                st_ = ("scheduled" if res.get("scheduled") else "done") if res["ok"] else "check" if res.get("maybe_posted") else "failed"
                odb.execute("INSERT INTO tiktok_posts(agent, clip_id, status, sent_at, done_at, caption, slot, note) "
                            "VALUES(?,?,?,?,?,?,?,?)", (aid, c["id"], st_, now,
                                                        now if res["ok"] else None, cap,
                                                        slot.isoformat(timespec="minutes"), res["msg"][:300]))
                odb.commit()
            if res.get("maybe_posted"):
                log(f"{a['name']}: TikTok — ролик [{c['id']}] возможно ушёл, но без подтверждения; повторять не буду")
                continue
            if not res["ok"]:
                # не вышло (медленный интернет, всплывающее окно, TikTok тормозит) — ролик вернётся в очередь
                # и попробуем снова в следующий заход; после 3 неудач подряд — пауза 20 минут
                TT_STATE["fails"][aid] = TT_STATE["fails"].get(aid, 0) + 1
                log(f"{a['name']}: TikTok не загрузил ролик [{c['id']}] — {res['msg'][:160]} (повторю позже)")
                if "Войти заново" in res["msg"]:
                    TT_STATE["pause_until"][aid] = time.time() + 6 * 3600
                    ometa(f"tt_pause:{aid}", str(int(TT_STATE["pause_until"][aid])))
                    if bot and ometa(f"tt_auth_warn:{aid}") != dt.date.today().isoformat():
                        ometa(f"tt_auth_warn:{aid}", dt.date.today().isoformat())
                        bot.say(f"⚠️ {a['name']}: TikTok просит войти заново — офис → цех → «🎵 TikTok» → «Войти заново».")
                    break
                if TT_STATE["fails"][aid] >= 3:
                    TT_STATE["pause_until"][aid] = time.time() + 20 * 60
                    ometa(f"tt_pause:{aid}", str(int(TT_STATE["pause_until"][aid])))
                    TT_STATE["fails"][aid] = 0
                    break
                if c.get("campaign") or c.get("rush"):     # строго по порядку: следующую не ставим, пока не встала эта
                    break
                continue
            TT_STATE["fails"][aid] = 0
            done += 1
            if a.get("type") == "comedy":       # юмор-агент ждёт оценку TikTok, прежде чем брать ролик в Instagram
                try:
                    tt_agent_columns(a)
                    db_write(a, "UPDATE clips SET tt_posted_at=? WHERE id=?", (slot.isoformat(timespec="minutes"), c["id"]))
                except Exception as e:
                    log(f"{a['name']}: не отметил ролик для TikTok-оценки ({str(e)[:80]})")
            when = "опубликован" if not res.get("scheduled") else f"запланирован на {slot:%d.%m в %H:%M}"
            log(f"{a['name']}: ролик [{c['id']}] в TikTok {when}")
            staff_set(f"ag_{aid}_publisher", f"TikTok: ролик {when}", 60)
    finally:
        TT_STATE["busy"] = False
        TT_STATE["up"] = None
        TT_LOCK.release()
        try:
            tt_cleanup_files(a)
        except Exception:
            pass
    return f"загружено в TikTok: {done}"


# ---------------------------------------------------------------- YouTube Shorts (Рехаб: кружки и видео из Telegram)
YT_DIR = BASE / "youtube"
YT_STATE = {"login": {}, "fails": {}, "pause_until": {}}
with olock:
    odb.execute("CREATE TABLE IF NOT EXISTS yt_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, clip_id INTEGER, "
                "status TEXT, sent_at TEXT, slot TEXT, title TEXT, video_id TEXT, note TEXT)")
    odb.commit()


def yt_on(a: dict) -> bool:
    return read_settings(SETTINGS).get(f"YT_{a['id'].upper()}", "0") == "1"


def yt_logged(aid: str) -> dict:
    f = YT_DIR / aid / "login.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except Exception:
        return {}


def yt_run(args: list[str], timeout: int) -> dict:
    cfg = read_settings(SETTINGS)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", YT_WINDOW=cfg.get("YT_WINDOW", "hidden"))
    return run_worker([str(tt_python()), str(BASE / "youtube_worker.py")] + args, timeout, env)


def youtube_login(aid: str, url: str = ""):
    """Обычное окно Chrome с профилем канала: владелец сам входит в Google и закрывает окно — офис проверяет вход."""
    was = bool(yt_logged(aid))
    if TT_LOCK.locked():
        YT_STATE["login"][aid] = "⏳ браузер сейчас занят загрузкой или другим входом — открою окно сразу после…"
    with TT_LOCK:
        YT_STATE["login"][aid] = ("📱 открыл окно Chrome с проверкой канала — подтверди по телефону и закрой окно (до 25 минут)…"
                                  if url else "🔑 Окно открыто: 1) войди в Google, 2) дождись страницы YouTube Studio своего "
                                  "канала, 3) закрой это окно — офис сам проверит вход. Не видно окна — оно за окном офиса")
        try:
            res = yt_run(["login", aid] + ([url] if url else []), 1700)
        except Exception as e:
            res = {"ok": False, "msg": str(e)[:200]}
    YT_STATE["login"][aid] = ("✅ " if res["ok"] else "⚠️ ") + soc_human(res["msg"])
    if res["ok"]:
        try:
            chan_stats.put_studio(aid, res)
        except Exception as e:
            log(f"статистика YouTube после входа: {str(e)[:120]}")
    soc_first_login("youtube", aid, was, bool(res["ok"]))
    YT_STATE["fails"][aid] = 0
    YT_STATE["pause_until"][aid] = 0
    log(f"YouTube вход ({aid}): {res['msg']}")


def yt_slots(a: dict) -> list[dt.datetime]:
    cfg = read_settings(SETTINGS)
    ahead = int(cfg.get("YT_AHEAD_DAYS", "2") or 2)
    times = sorted(cfg.get(f"YT_TIMES_{a['id'].upper()}", "09:00,13:00,17:00,21:00").replace(" ", "").split(","))
    with olock:
        taken = {r[0][:16] for r in odb.execute("SELECT slot FROM yt_posts WHERE agent=? AND slot IS NOT NULL "
                                                "AND status IN ('scheduled','done','check')", (a["id"],))}
    soon, out = dt.datetime.now() + dt.timedelta(minutes=30), []
    for d in range(ahead + 1):
        for t in times:
            try:
                slot = dt.datetime.combine(dt.date.today() + dt.timedelta(days=d), dt.time.fromisoformat(t.zfill(5)))
            except ValueError:
                continue
            if slot > soon and slot.isoformat(timespec="minutes") not in taken:
                out.append(slot)
    return out


def yt_candidates(a: dict) -> list[dict]:
    """Кружки и видео из Telegram (не нарезки YouTube-выпусков), свежие — за последние YT_FRESH_DAYS дней, по порядку."""
    fresh = int(read_settings(SETTINGS).get("YT_FRESH_DAYS", "3") or 3)
    since = (dt.datetime.now() - dt.timedelta(days=fresh)).isoformat(timespec="seconds")
    with olock:
        done = {r[0] for r in odb.execute("SELECT clip_id FROM yt_posts WHERE agent=? AND status IN "
                                          "('scheduled','done','skipped','draft','check')", (a["id"],))}
    rows = db_query(a, "SELECT * FROM prepared WHERE status IN ('ready','published','yt_only','ext') AND file IS NOT NULL "
                       "AND created_at>=? ORDER BY id", (since,))
    rows = [dict(r) for r in rows if r["kind"] in ("round", "regular", "clip")
            and not str(r["note"] or "").startswith("campclip:")           # «clip» — части длинного видео из Telegram
            and "campaigns" not in Path(str(r["file"])).parts]             # нарезки YouTube-выпусков в YouTube не идут
    out, have = [], {(r["video_ids"], part_no(r)) for r in rows if r["id"] in done}
    have |= {(r["video_ids"], part_no(r)) for r in db_query(a, "SELECT * FROM prepared WHERE status='blocked'")}
    for r in rows:
        if r["id"] in done or not Path(r["file"]).exists():
            continue
        if rulecheck.on(a) and rulecheck.verdict(a, r) != "ok":       # запрещённая часть серию не держит, непроверенная — держит
            if rulecheck.verdict(a, r) == "block":
                have.add((r["video_ids"], part_no(r)))
            continue
        n = part_no(r)
        if n > 1 and (r["video_ids"], n - 1) not in have:
            continue                 # части строго по порядку: следующая — только после предыдущей
        have.add((r["video_ids"], n))
        out.append(r)
    return out


def yt_file(a: dict, c: dict) -> Path | None:
    f = _yt_file_base(a, c)
    if f is None or read_settings(SETTINGS).get("YT_HOOK", "1") != "1":
        return f
    return yt_hook(a, c, f)


def yt_hook(a: dict, c: dict, f: Path) -> Path:
    """Крупная надпись-крючок сверху в первые ~3 секунды Shorts (текст придумывает ИИ по ролику). Не вышло — как есть."""
    hook = (yt_ai_meta(a, c) or {}).get("hook", "")
    hook = re.sub(r"\s+", " ", re.sub(r"[^\w\s!?.,…:%-]", "", hook)).strip()     # эмодзи шрифт не рисует — убираем
    if not hook:
        return f
    out = YT_DIR / a["id"] / "files" / f"{c['id']}_hook.mp4"
    if out.exists() and out.stat().st_size > 10000:
        return out
    nw = 0x08000000 if IS_WIN else 0
    try:
        pr = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                             "-of", "csv=p=0", str(f)], capture_output=True, text=True, timeout=60, creationflags=nw)
        w, h = [int(x) for x in pr.stdout.strip().split(",")[:2]]
    except Exception:
        return f
    fs = max(40, int(w * 0.085))
    ass = out.with_suffix(".ass")
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
        "MarginV, Encoding\n"
        # жёлтая плашка, чёрный жирный текст — как у популярных нарезок
        f"Style: Hook,Arial Black,{fs},&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,0,0,3,{max(10, fs // 4)},0,8,60,60,{int(h * 0.13)},204\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.00,0:00:03.20,Hook,,0,0,0,,{{\\fad(0,250)\\t(0,180,\\fscx108\\fscy108)\\t(180,320,\\fscx100\\fscy100)}}{hook}\n",
        encoding="utf-8")
    tmp = out.with_suffix(".part.mp4")
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-vf", f"ass={ass.name}", "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", "20", "-c:a", "copy", "-movflags", "+faststart", tmp.name],
                       cwd=str(out.parent), capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=1800, creationflags=nw)
    ass.unlink(missing_ok=True)
    if r.returncode != 0 or not tmp.exists():
        log(f"{a['name']}: YouTube — надпись-крючок не наложилась: {(r.stderr or '')[-150:]}")
        tmp.unlink(missing_ok=True)
        return f
    tmp.replace(out)
    return out


def _yt_file_base(a: dict, c: dict) -> Path | None:
    """Кружок — в 3:4 на весь кадр (вырезаем окно кружка из готового ролика, субтитры — полосой снизу).
    Обычное видео — как есть. Длиннее 3 минут — не Shorts, пропускаем."""
    src = Path(c["file"])
    nw = 0x08000000 if IS_WIN else 0
    try:
        dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                    str(src)], capture_output=True, text=True, timeout=60, creationflags=nw).stdout.strip() or 0)
    except Exception:
        dur = 0
    if dur > 179:
        return None
    if c.get("kind") != "round" or read_settings(SETTINGS).get("YT_ROUND_34", "1") != "1":
        return yt_bleep(a, c, src)
    out = YT_DIR / a["id"] / "files" / f"{c['id']}_34.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.stat().st_size > 100000:
        return yt_bleep(a, c, out)
    vf = ("[0:v]split[a][b];[a]crop=588:784:246:508,scale=1080:1440:flags=lanczos,unsharp=5:5:0.6[v0];"
          "[b]crop=900:120:90:1410,scale=1080:144:flags=lanczos[s];[v0][s]overlay=0:H-h-70,setsar=1[v]")
    tmp = out.with_suffix(".part.mp4")
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", vf, "-map", "[v]",
                        "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy",
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800, creationflags=nw)
    if r.returncode != 0 or not tmp.exists():
        log(f"{a['name']}: YouTube — кружок не перевёлся в 3:4: {(r.stderr or '')[-150:]}")
        tmp.unlink(missing_ok=True)
        return None
    tmp.replace(out)
    return yt_bleep(a, c, out)


def yt_bleep(a: dict, c: dict, f: Path) -> Path:
    """Для YouTube мат запикиваем (YT_BLEEP_<КАНАЛ>=1, по умолчанию да). Не вышло — отдаём как есть."""
    if read_settings(SETTINGS).get(f"YT_BLEEP_{a['id'].upper()}", "1") != "1":
        return f
    out = YT_DIR / a["id"] / "files" / f"{c['id']}_clean.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and out.stat().st_size > 10000:
        return out
    try:
        r = subprocess.run([str(_agent_py(a)), str(BASE / "bleep.py"), str(f), str(out), str(a["folder"])],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200,
                           creationflags=0x08000000 if IS_WIN else 0)
        line = next((l for l in reversed((r.stdout or "").splitlines()) if l.startswith("{")), "{}")
        res = json.loads(line)
    except Exception as e:
        res = {"ok": False, "err": str(e)[:150]}
    if res.get("ok") and res.get("bleeped"):
        log(f"{a['name']}: YouTube — запикал мат в ролике [{c['id']}] ({res['words']} слов)")
        if f != Path(c["file"]):
            f.unlink(missing_ok=True)
        return out
    if not res.get("ok"):
        log(f"{a['name']}: YouTube — не получилось проверить мат в [{c['id']}]: {str(res.get('err'))[:120]}")
    return f


def yt_transcript(a: dict, f: Path) -> str:
    """Речь ролика текстом (faster-whisper из окружения агента Рехаба) — для названия на YouTube."""
    code = ("import sys, json; sys.path.insert(0, sys.argv[2]); from pathlib import Path; import subtitles as st; "
            "w = st.transcribe(Path(sys.argv[1]), 'small'); "
            "print(json.dumps(' '.join(x['word'].strip() for x in w)))")
    try:
        r = subprocess.run([str(_agent_py(a)), "-c", code, str(f), str(a["folder"])], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900, creationflags=0x08000000 if IS_WIN else 0)
        line = next((l for l in reversed((r.stdout or "").splitlines()) if l.startswith('"')), '""')
        return json.loads(line)
    except Exception:
        return ""


def yt_ai_meta(a: dict, c: dict) -> dict:
    """Название и хэштеги для Shorts по тому, что реально говорят в ролике (кэш на диске)."""
    t = rulecheck.texts(a, c)
    if t:
        return {"title": t["title"], "hashtags": t["tags"], "hook": t["cover"].upper()[:30], "about": t["about"], "question": t["question"]}
    cache = YT_DIR / a["id"] / "meta_cache"
    cache.mkdir(parents=True, exist_ok=True)
    cf = cache / f"{c['id']}.json"
    if cf.exists():
        try:
            return json.loads(cf.read_text(encoding="utf-8"))
        except Exception:
            pass
    text = yt_transcript(a, Path(c["file"]))
    if len(text) < 20:
        return {}
    prompt = ("Это YouTube Shorts для фан-канала про жизнь в реабилитационном центре (рехаб) — кружок/видео из "
              "Telegram-канала рехаба. Вот что говорят в ролике (распознанная речь, могут быть ошибки):\n\n"
              f"{text[:2500]}\n\n"
              "Придумай: 1) название на русском до 70 символов в стиле популярных фан-нарезок LIFE REHAB: "
              "интрига/эмоция в начале, по имени героя, если имя звучит в ролике (Саша, Костя, Валерич и т.д.), "
              "можно КАПСОМ главное слово; конкретно о том, что происходит, без обмана и без выдуманных фактов; "
              "без кавычек и хэштегов, одно эмодзи в конце; обязательно слово «рехаб»; "
              "2) 3 хэштега на русском по сюжету ролика: имя героя (если точно звучит) и понятные слова о ситуации; "
              "только обычные существующие слова — если слово в распознанной речи выглядит странно или с ошибкой, "
              "не используй его; не про зависимость/лечение, без #shorts; "
              "3) hook — 2–4 слова КАПСОМ для крупной надписи в первые секунды ролика, чтобы зритель не листал "
              "(интрига, без спойлера, по сути ролика, можно одно эмодзи), до 26 символов.\n"
              'Ответ строго JSON без пояснений: {"title": "...", "hashtags": ["#...", "#..."], "hook": "..."}')
    try:
        raw = brain_ask(prompt, timeout=300)
        m = re.search(r"\{.*\}", raw, re.S)
        meta = json.loads(m.group(0)) if m else {}
        meta = {"title": re.sub(r"[<>#]", "", str(meta.get("title", ""))).strip()[:90],
                "hashtags": [h if h.startswith("#") else "#" + h for h in meta.get("hashtags", []) if h][:5],
                "hook": re.sub(r"[<>#{}\\]", "", str(meta.get("hook", ""))).strip().upper()[:30]}
        if meta["title"]:
            cf.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            return meta
    except Exception as e:
        log(f"{a['name']}: YouTube — название не придумалось: {str(e)[:120]}")
    return {}


def yt_meta(a: dict, c: dict) -> dict:
    cap = re.sub(r"(?m)^\s*@\S+\s*$", "", c.get("caption") or "").strip()
    first = next((l.strip() for l in cap.splitlines() if l.strip() and not l.strip().startswith("#")), "")
    title = re.sub(r"[<>]", "", first)[:85].strip() or a["name"]
    m = re.match(r"\s*(\d+)\s*/\s*(\d+)", str(c.get("part") or ""))
    if m and "асть" not in title:
        title = f"{title[:78]} (часть {m.group(1)}/{m.group(2)})"
    tags = read_settings(SETTINGS).get(f"YT_TAGS_{a['id'].upper()}", "#shorts #рехаб #реабилитация")
    ai = yt_ai_meta(a, c) if read_settings(SETTINGS).get("YT_AI_TITLES", "1") == "1" else {}
    question = first if first and first != title else first
    if ai.get("title"):
        title = ai["title"]
        if m:
            title = f"{title[:78]} (часть {m.group(1)}/{m.group(2)})"
    # в описании — без ссылок на Instagram (@…) и служебных хэштегов Instagram
    body = "\n".join(l for l in cap.splitlines() if not re.match(r"\s*(👉\s*)?@", l) and "#rehablive" not in l).strip()
    # название в описании не повторяем
    body = "\n".join(l for l in body.splitlines()
                     if l.strip() != title.strip() and not (first and l.strip() == first and title.startswith(first))).strip()
    if ai.get("about") and not str(c.get("note") or "").startswith("campclip:"):
        body = "\n\n".join(x for x in (ai["about"], ai.get("question", "")) if x)
    # без #зависимость/#трезвость/#реабилитация: это тема «здоровье», а наш контент — развлекательный (реалити)
    drop = {"#зависимость", "#трезвость", "#реабилитация", "#реабилитационныйцентр"}
    hashtags = " ".join(h for h in dict.fromkeys(tags.split() + ["#лайфрехаб", "#liferehab"] + ai.get("hashtags", []))
                        if h.lower() not in drop)
    rel = long_latest(a["id"])
    full = (f"🎬 Полное видео недели: {rel['title']}\nyoutu.be/{rel['video_id']}\n\n" if rel else "")
    desc = (f"{body}\n\n{full}Лайф Рехаб — фан-канал: лучшие моменты и кружки из жизни рехаба. "
            f"Канал не является официальным.\n\n{hashtags}")
    cfg = read_settings(SETTINGS)
    cov = (cfg.get(f"YT_COVER_{a['id'].upper()}") or cfg.get(f"TT_COVER_{a['id'].upper()}") or "").strip()
    covp = (BASE / cov) if cov and not Path(cov).is_absolute() else Path(cov) if cov else None
    return {"title": title, "description": desc.strip(), "related": rel["title"] if rel else "",
            "tags": yt_tags(a, ai.get("hashtags", [])),
            "thumb": str(covp) if covp and covp.exists() else ""}


def yt_tags(a: dict, extra: list | None = None) -> list:
    """Теги YouTube: то, что люди ищут (с опечатками тоже), + теги по сюжету от ИИ."""
    base = read_settings(SETTINGS).get(f"YT_KEYWORDS_{a['id'].upper()}", "") or (
        "лайф рехаб, life rehab, рехаб, лайфрехаб, liferehab, лайф рехаб нарезка, рехаб нарезки, рехаб приколы, "
        "реалити рехаб, рехаб шоу, лайф рехаб саша, лайф рехаб костя, лайф рехаб валерич, life rehab нарезка")
    tags = [t.strip() for t in base.split(",") if t.strip()]
    tags += [str(h).lstrip("#").strip() for h in (extra or []) if str(h).strip()]
    return list(dict.fromkeys(t for t in tags if 1 < len(t) <= 60))


def long_latest(aid: str) -> dict:
    """Последний наш длинный ролик, который УЖЕ ВЫШЕЛ (виден всем) — для «Видео по теме» у Shorts.
    Запланированный YouTube в «Видео по теме» выбрать не даёт, поэтому его берём только после выхода."""
    now = dt.datetime.now().isoformat(timespec="minutes")
    for it in long_list(aid):
        if not (it.get("status") in ("published", "scheduled") and it.get("video_id") and it.get("title")):
            continue
        sl = it.get("slot") or ""
        if it.get("status") == "scheduled" and sl[:2] == "20" and sl > now:
            continue
        return it
    return {}


def long_relink_check(a: dict) -> None:
    """Длинный ролик вышел по расписанию → у шортсов (вышедших за 4 дня и в очереди) меняем «Видео по теме»
    и ссылку в описании на него. Один раз на каждый длинный ролик."""
    aid = a["id"]
    now = dt.datetime.now().isoformat(timespec="minutes")
    for it in long_list(aid):
        vid = it.get("video_id")
        if not vid or it.get("status") not in ("published", "scheduled") or ometa(f"long_relinked:{vid}") == "1":
            continue
        slot = it.get("slot") or ""
        if slot[:2] != "20":
            slot = it.get("published") or ""
        if not slot or slot > (dt.datetime.now() - dt.timedelta(minutes=15)).isoformat(timespec="minutes"):
            continue
        ometa(f"long_relinked:{vid}", "1")
        since = (dt.datetime.now() - dt.timedelta(days=4)).isoformat(timespec="minutes")
        with olock:
            ids = tuple(r[0] for r in odb.execute(
                "SELECT clip_id FROM yt_posts WHERE agent=? AND status IN ('scheduled','done') AND video_id!='' "
                "AND slot>=?", (aid, since)))
        if ids:
            log(f"{a['name']}: длинный ролик «{(it.get('title') or '')[:50]}» вышел — меняю «Видео по теме» у "
                f"{len(ids)} шортсов")
            bg(yt_retitle_scheduled, a, False, True, ids)
        return


def yt_retitle_scheduled(a: dict, fresh: bool = True, everything: bool = False, only: tuple = ()) -> str:
    """Шортсы в YouTube — новые названия/описания/теги/значок по новым правилам + «Видео по теме».
    everything=True — все загруженные (и уже вышедшие), название придумываем заново только у тех, где оно старое."""
    aid = a["id"]
    now = dt.datetime.now().isoformat(timespec="minutes")
    with olock:
        rows = [dict(r) for r in odb.execute(
            "SELECT * FROM yt_posts WHERE agent=? AND status='scheduled' AND video_id!='' "
            + ("" if everything else "AND slot>? ") + "ORDER BY slot", (aid,) if everything else (aid, now)).fetchall()]
    jobs = []
    new_rules = dt.datetime(2026, 11, 23, 19, 50).timestamp()
    for r in rows:
        if only and r["clip_id"] not in only:
            continue
        cl = db_query(a, "SELECT * FROM prepared WHERE id=?", (r["clip_id"],))
        if not cl:
            continue
        c = dict(cl[0])
        if str(c.get("note") or "").startswith("ext:Df9") or c.get("status") == "removed":
            continue                      # то, что владелец просил не выкладывать, не трогаем (он удаляет сам)
        cf_ = YT_DIR / aid / "meta_cache" / f"{c['id']}.json"
        if fresh or (everything and (not cf_.exists() or cf_.stat().st_mtime < new_rules)):
            cf_.unlink(missing_ok=True)    # придумать заново
        m = yt_meta(a, c)
        jobs.append({"vid": r["video_id"], "title": m["title"], "description": m["description"],
                     "related": m.get("related", ""), "tags": m.get("tags", []), "thumb": m.get("thumb", ""),
                     "row": r["id"]})
    if everything and not only:          # длинные ролики: описание без повтора названия + теги
        for it in long_list(aid):
            if it.get("video_id") and it.get("status") in ("published", "scheduled"):
                try:
                    m_ = json.loads((long_dir(aid) / it["id"] / "meta.json").read_text(encoding="utf-8"))
                except Exception:
                    continue
                d_ = m_.get("description", "")
                if d_.startswith(m_.get("title", "")):
                    d_ = d_[len(m_.get("title", "")):].lstrip()
                jobs.append({"vid": it["video_id"], "title": m_.get("title", it.get("title", "")), "description": d_,
                             "tags": yt_tags(a, []) + ["лучшие моменты недели", "рехаб сборник", "медиабаскет"],
                             "row": 0})
    if not jobs:
        return "нет шортсов в очереди с таймером"
    jf = YT_DIR / aid / "edit_jobs.json"
    jf.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    if not TT_LOCK.acquire(timeout=3 * 3600):
        return "браузер занят"
    try:
        res = yt_run(["edit", aid, str(jf)], 600 + 240 * len(jobs))
    finally:
        TT_LOCK.release()
    ok = 0
    for j, rr in zip(jobs, res.get("results", [])):
        if rr.get("ok") and j.get("row"):
            ok += 1
            with olock:
                odb.execute("UPDATE yt_posts SET title=? WHERE id=?", (j["title"], j["row"]))
                odb.commit()
    log(f"{a['name']}: YouTube — переписал названия у {ok} из {len(jobs)} шортсов в очереди"
        + ("" if res.get("ok") else f" ({str(res.get('msg'))[:120]})"))
    return f"{ok}/{len(jobs)}"

def youtube_auto_plan(a: dict, force: bool = False, limit: int = 0) -> str:
    """Загружает в YouTube Studio с отложенной публикацией на свободные времена (браузер общий с TikTok — по очереди)."""
    aid = a["id"]
    if not (yt_on(a) or force) or not tt_ready() or not yt_logged(aid):
        return "выключено или нет входа"
    if YT_STATE["pause_until"].get(aid, 0) > time.time():
        return "пауза после ошибок"
    if float(ometa(f"yt_limit:{aid}") or 0) > time.time():
        return "дневной лимит загрузок YouTube — жду"
    if not TT_LOCK.acquire(timeout=3 * 3600):
        return "браузер занят"
    done = 0
    try:
        slots, cands = yt_slots(a), yt_candidates(a)
        limit = limit or int(read_settings(SETTINGS).get("YT_BATCH", "2") or 2)
        rush = json.loads(ometa(f"rush_yt:{aid}") or "[]")
        if rush:             # срочная серия: публикуем сразу (время в прошлом → YouTube выкладывает открыто сейчас)
            pos = {i_: k_ for k_, i_ in enumerate(rush)}
            cands = sorted([c for c in cands if c["id"] in pos], key=lambda c: pos[c["id"]])
            slots = [dt.datetime.now().replace(second=0, microsecond=0)] * len(cands)
            limit = len(cands)
            if not cands:
                ometa(f"rush_yt:{aid}", "")
        for slot, c in list(zip(slots, cands[:len(slots)]))[:limit]:
            f = yt_file(a, c)
            now = dt.datetime.now().isoformat(timespec="minutes")
            if f is None:
                with olock:
                    odb.execute("INSERT INTO yt_posts(agent, clip_id, status, sent_at, note) VALUES(?,?,?,?,?)",
                                (aid, c["id"], "skipped", now, "длиннее 3 минут или не смонтировался"))
                    odb.commit()
                continue
            meta = yt_meta(a, c)
            mf = YT_DIR / aid / "meta.json"
            mf.parent.mkdir(parents=True, exist_ok=True)
            mf.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            staff_set(f"ag_{aid}_publisher", f"YouTube: загружаю ролик на {slot:%d.%m %H:%M}…", 900)
            try:
                res = yt_run(["upload", aid, str(f), str(mf), slot.isoformat(timespec="minutes")], 2400)
            except Exception as e:
                res = {"ok": False, "msg": str(e)[:200]}
            with olock:
                odb.execute("INSERT INTO yt_posts(agent, clip_id, status, sent_at, slot, title, video_id, note) "
                            "VALUES(?,?,?,?,?,?,?,?)",
                            (aid, c["id"], ("scheduled" if res.get("scheduled") else "done") if res["ok"]
                             else "check" if res.get("maybe_posted") else "failed", now, slot.isoformat(timespec="minutes"), meta["title"], res.get("video_id", ""),
                             str(res.get("msg"))[:300]))
                odb.commit()
            if not res["ok"] and res.get("limit"):
                ometa(f"yt_limit:{aid}", str(time.time() + 24 * 3600 + 600))
                log(f"{a['name']}: YouTube — дневной лимит загрузок канала, следующие Shorts через 24 часа")
                with olock:
                    odb.execute("DELETE FROM yt_posts WHERE agent=? AND clip_id=? AND status='failed' AND sent_at=?",
                                (aid, c["id"], now))
                    odb.commit()
                break
            if res.get("maybe_posted"):          # ролик уже на канале: вторая загрузка дала бы дубль
                log(f"{a['name']}: YouTube — ролик [{c['id']}] загружен, но без подтверждения; повторять не буду, проверь его в YouTube Studio")
                break
            if not res["ok"]:
                log(f"{a['name']}: YouTube не загрузил ролик [{c['id']}] — {str(res.get('msg'))[:160]} (повторю позже)")
                YT_STATE["fails"][aid] = YT_STATE["fails"].get(aid, 0) + 1
                if "заново" in str(res.get("msg")):
                    YT_STATE["pause_until"][aid] = time.time() + 6 * 3600
                    break
                if YT_STATE["fails"][aid] >= 2:
                    YT_STATE["pause_until"][aid] = time.time() + 60 * 60
                    YT_STATE["fails"][aid] = 0
                    break
                if part_no(c):       # часть серии не встала — следующие части не ставим, чтобы не нарушить порядок
                    break
                continue
            YT_STATE["fails"][aid] = 0
            done += 1
            if f != Path(c["file"]):
                f.unlink(missing_ok=True)
            if c.get("status") == "yt_only":       # подготовлен только для YouTube — больше не нужен
                Path(c["file"]).unlink(missing_ok=True)
                if c.get("thumb"):
                    Path(c["thumb"]).unlink(missing_ok=True)
                db_write(a, "UPDATE prepared SET status='yt_done' WHERE id=?", (c["id"],))
            log(f"{a['name']}: ролик [{c['id']}] в YouTube Shorts запланирован на {slot:%d.%m в %H:%M}")
    finally:
        TT_LOCK.release()
    return f"загружено в YouTube: {done}"


def yt_cookie_args() -> list[str]:
    """--cookies для yt-dlp из профиля YouTube-канала (вход владельца). Свежие — не старше 12 часов."""
    for aid in ("rehab", "comedy"):
        if not yt_logged(aid):
            continue
        f = YT_DIR / aid / "yt_cookies.txt"
        if not f.exists() or time.time() - f.stat().st_mtime > 12 * 3600:
            try:
                with TT_LOCK:
                    r = yt_run(["cookies", aid, str(f)], 300)
                if not r.get("ok"):
                    log(f"yt-dlp: куки YouTube не получились — {str(r.get('msg'))[:100]}")
                    continue
            except Exception as e:
                log(f"yt-dlp: куки YouTube — {str(e)[:100]}")
                continue
        return ["--cookies", str(f)]
    return []


def _needs_login(text: str) -> bool:
    return bool(re.search(r"Sign in to confirm|--cookies|not a bot|cookies-from-browser", text or "", re.I))


def youtube_info(aid: str) -> dict:
    a = agent_by_id(aid) or {"id": aid, "name": aid}
    with olock:
        posts = [dict(zip(("status", "slot", "sent_at", "title", "video_id", "note"), r)) for r in odb.execute(
            "SELECT status, slot, sent_at, title, video_id, note FROM yt_posts WHERE agent=? ORDER BY id DESC LIMIT 15",
            (aid,))]
        st = dict(odb.execute("SELECT status, COUNT(*) FROM yt_posts WHERE agent=? GROUP BY status", (aid,)).fetchall())
    return {"on": yt_on(a), "login": YT_STATE["login"].get(aid, ""), "logged": yt_logged(aid),
            "next": [x.isoformat(timespec="minutes") for x in yt_slots(a)[:6]], "posts": posts, "stats": st,
            "pause": YT_STATE["pause_until"].get(aid, 0) > time.time(), "ready": tt_ready(), "long": long_info(aid)}


# ---------------------------------------------------------------- длинные ролики YouTube (сборник, ~2 в неделю)
# Агент сам: отбирает свежие видео (Telegram / Труба / REHABKS) → монтаж 16:9 с нашим знаком, субтитрами и пиком мата
# (longvid.py, питон агента) → название, таймкоды, обложка → после «Опубликовать» (или сам, YT_LONG_AUTO=1) — в YouTube.

LONG = {"busy": False}
LONG_DESC_TOP = ("ЛАЙФ РЕХАБ - t.me/centr_life\n\n"
                 "▼Все слова и действия, сказанные и представленные в видео, являются частью шоу. Автор не хотел "
                 "кого-либо обидеть или оскорбить. Все участники видео совершеннолетние.")


def long_dir(aid: str) -> Path:
    return YT_DIR / aid / "long"


def long_list(aid: str) -> list[dict]:
    f = long_dir(aid) / "list.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    except Exception:
        return []


def long_save(aid: str, items: list[dict]):
    d = long_dir(aid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "list.json").write_text(json.dumps(items[:30], ensure_ascii=False, indent=1), encoding="utf-8")


def long_update(aid: str, bid: str, **kw):
    items = long_list(aid)
    for it in items:
        if it["id"] == bid:
            it.update(kw)
    long_save(aid, items)


for _aid in ("rehab",):          # сборка, прерванная выключением офиса, — не висит «в работе»
    _it = long_list(_aid)
    if any(x.get("status") in ("building", "uploading") for x in _it):
        for x in _it:
            if x.get("status") == "building":
                x.update(status="failed", msg="прервано: офис выключался во время сборки")
            elif x.get("status") == "uploading":
                x.update(status="built", msg="загрузка прервалась — нажми «Опубликовать» ещё раз")
        long_save(_aid, _it)


def _longvid(a: dict, args: list[str], timeout: int, work: Path) -> dict:
    env = dict(os.environ, PYTHONIOENCODING="utf-8",
               LONG_MARK=read_settings(SETTINGS).get("YT_LONG_MARK", "REHAB FAN LIVE"))
    r = subprocess.run([str(_agent_py(a)), str(BASE / "longvid.py")] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env, cwd=str(BASE),
                       stdin=subprocess.DEVNULL, creationflags=0x08000000 if IS_WIN else 0)
    try:
        with open(work / "log.txt", "a", encoding="utf-8") as fh:
            fh.write(f"\n=== {args[0]} {dt.datetime.now():%d.%m %H:%M}\n{r.stdout or ''}\n{(r.stderr or '')[-4000:]}\n")
    except Exception:
        pass
    for line in reversed((r.stdout or "").strip().splitlines()):
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                break
    return {"ok": False, "err": ((r.stderr or r.stdout or "нет ответа").strip().splitlines() or ["?"])[-1][:250]}


def _hms(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def long_ai_meta(a: dict, segs: list[dict]) -> dict:
    lst = "\n".join(f"{s['i']}) [{_hms(s['start'])}, {s['dur']:.0f} с] {(s['text'] or '(без речи)')[:380]}" for s in segs)
    prompt = (
        "Это длинный YouTube-ролик для фан-канала про реалити «LIFE REHAB» (жизнь в реабилитационном центре): "
        "сборник отрывков за неделю. Вот отрывки по порядку с распознанной речью (могут быть ошибки):\n\n"
        f"{lst[:14000]}\n\n"
        "Сделай:\n"
        "1) title — название в стиле популярных фан-нарезок: КАПСОМ, до 95 символов, главное событие ролика "
        "+ эмодзи, затем « | » и вторая часть (например «РЖАЧ ДО СЛЁЗ В РЕХАБЕ»). Только то, что реально есть "
        "в отрывках — без выдуманных фактов и обмана;\n"
        "2) thumb — текст для обложки: 2–4 слова капсом, до 28 символов, про то же событие;\n"
        "3) cover — номер отрывка, кадр из которого лучше всего подойдёт для обложки (про главное событие);\n"
        "4) chapters — для КАЖДОГО отрывка короткое живое название главы до 40 символов, без эмодзи "
        "(если в отрывке нет речи — назови по смыслу, например «Немая сцена», не пиши «без речи»);\n"
        "5) tags — 6 хэштегов на русском по теме;\n"
        "6) frames — ещё 3 номера отрывков с самыми яркими эмоциональными моментами (кадры для обложки).\n"
        'Ответ строго JSON без пояснений: {"title": "...", "thumb": "...", "cover": 1, "frames": [2, 5, 9], '
        '"chapters": [{"i": 1, "t": "..."}], "tags": ["#...", "..."]}')
    meta = {}
    try:
        raw = brain_ask(prompt, timeout=600)
        m = re.search(r"\{.*\}", raw or "", re.S)
        meta = json.loads(m.group(0)) if m else {}
    except Exception as e:
        log(f"{a['name']}: длинный ролик — название не придумалось: {str(e)[:120]}")
    title = re.sub(r"[<>]", "", str(meta.get("title") or "")).strip()[:100] or \
        f"ЛУЧШИЕ МОМЕНТЫ НЕДЕЛИ В РЕХАБЕ 😂 | {dt.date.today():%d.%m}"
    chap = {int(c.get("i", 0)): str(c.get("t", "")).strip()[:60] for c in meta.get("chapters", []) if isinstance(c, dict)}
    try:
        cover = int(meta.get("cover") or segs[0]["i"])
    except (TypeError, ValueError):
        cover = segs[0]["i"]
    tags = [t if str(t).startswith("#") else "#" + str(t) for t in meta.get("tags", []) if t][:6]
    frames = [int(x) for x in meta.get("frames", []) if str(x).isdigit()][:3] if isinstance(meta.get("frames"), list) else []
    return {"title": title, "thumb": (str(meta.get("thumb") or "").strip() or title.split("|")[0])[:40],
            "cover": cover, "chapters": chap, "tags": tags, "frames": frames}


def long_cover_prompt(meta: dict) -> str:
    """Промт для ChatGPT/другой нейросети: владелец прикладывает кадры frame_1..4 и просит обложку."""
    return ("Сделай обложку для YouTube-видео 1280×720 (16:9) по приложенным кадрам. Люди на обложке — те же, что на "
            "кадрах, лица узнаваемые и без искажений.\n"
            "Стиль: яркая обложка фан-нарезки реалити-шоу про рехаб — крупные эмоциональные лица 1–2 героев "
            "(можно вырезать из кадров), насыщенные цвета, контрастный немного размытый фон.\n"
            f"Крупный текст капсом, жёлтый и белый с толстой чёрной обводкой: «{meta['thumb'].upper()}».\n"
            "Без дат и чисел. Больше эмоций: крупные лица крупным планом, яркий контраст, можно стрелки/обводку "
            "вокруг главного героя, эффект «вау».\n"
            "В левом верхнем углу маленькая красная плашка «ФАН-КАНАЛ».\n"
            f"Тема ролика: {meta['title']}.\n"
            "Без логотипов YouTube, водяных знаков и другого лишнего текста. Важные лица и текст — не у самых краёв.")


def long_description(meta: dict, segs: list[dict]) -> str:
    # таймкоды: каждая глава ≥ 10 с (короткие отрывки присоединяем к предыдущей), первая — 0:00
    rows, last_t = [], -999.0
    for s in segs:
        if rows and s["start"] - last_t < 10:
            continue
        name = meta["chapters"].get(s["i"]) or f"Момент {len(rows) + 1}"
        rows.append(f"{_hms(0 if not rows else s['start'])} {name}")
        last_t = 0 if len(rows) == 1 else s["start"]
    top = read_settings(SETTINGS).get("YT_LONG_DESC_TOP", "").replace("\\n", "\n") or LONG_DESC_TOP
    tags = " ".join(dict.fromkeys(["#рехаб", "#лайфрехаб", "#liferehab"] + meta["tags"]))
    text = (f"{top}\n\n" + ("Таймкоды:\n" + "\n".join(rows) + "\n\n" if len(rows) >= 3 else "")
            + "Фан-канал: лучшие моменты недели одним роликом. Канал не является официальным.\n\n" + tags)
    return text[:4900]


def long_build(a: dict) -> str:
    aid = a["id"]
    if LONG["busy"]:
        return "уже собираю ролик"
    old_ = (dt.datetime.now() - dt.timedelta(days=2)).strftime("%Y%m%d")
    if any(x.get("status") == "uploading" or (x.get("status") == "built" and x["id"][:8] > old_) for x in long_list(aid)):
        return "есть свежий собранный, но ещё не опубликованный ролик — сначала его"
    LONG["busy"] = True
    cfg = read_settings(SETTINGS)
    bid = dt.datetime.now().strftime("%Y%m%d_%H%M")
    work = long_dir(aid) / bid
    work.mkdir(parents=True, exist_ok=True)
    items = long_list(aid)
    items.insert(0, {"id": bid, "status": "building", "created": dt.datetime.now().isoformat(timespec="minutes"),
                     "msg": "отбираю и скачиваю свежие видео"})
    long_save(aid, items)
    staff_set(f"ag_{aid}_publisher", "YouTube: собираю длинный ролик недели…", 1800)
    log(f"{a['name']}: собираю длинный ролик для YouTube ({bid})")
    try:
        target = float(cfg.get("YT_LONG_MIN", "25") or 25) * 60
        mx = float(cfg.get("YT_LONG_MAX", "32") or 32) * 60
        days = int(cfg.get("YT_LONG_DAYS_BACK", "7") or 7)
        # Telegram-сессия одна на агента — на время скачивания агента ставим на паузу (охранник его не трогает)
        was = bool(agent_pids(a))
        AGENT_HOLD.add(aid)
        hold = Path(a["folder"]) / "data" / "office_hold.flag"
        try:
            hold.write_text(bid, encoding="utf-8")
        except Exception:
            pass
        try:
            if was:
                stop_agent(a, keep_want=True)
                time.sleep(4)
            res = _longvid(a, ["fetch", str(a["folder"]), str(work), str(days), str(target), str(mx),
                               str(long_dir(aid) / "used.json")], 5400, work)
        finally:
            AGENT_HOLD.discard(aid)
            hold.unlink(missing_ok=True)
            if was and ometa(f"want:{aid}") != "0":
                _proc_cache["t"] = 0
                log(f"{a['name']}: " + start_agent(a) + " (после скачивания для длинного ролика)")
        if not res.get("ok"):
            raise RuntimeError(res.get("err") or "не скачалось")
        if res.get("total", 0) < float(cfg.get("YT_LONG_MIN_OK", "12") or 12) * 60:
            raise RuntimeError(f"мало свежих видео: {res.get('total', 0) // 60} мин — соберу в следующий раз")
        long_update(aid, bid, msg=f"монтирую {res['clips']} видео (~{res['total'] // 60} мин): субтитры, пик мата, знак")
        res = _longvid(a, ["build", str(a["folder"]), str(work)], 5 * 3600, work)
        if not res.get("ok"):
            raise RuntimeError(res.get("err") or "монтаж не удался")
        segs = json.loads((work / "segments.json").read_text(encoding="utf-8"))
        long_update(aid, bid, msg="придумываю название, таймкоды и обложку")
        meta = long_ai_meta(a, segs)
        th = _longvid(a, ["thumb", str(work), meta["thumb"], str(meta["cover"]),
                          ",".join(str(x) for x in meta["frames"])], 900, work)
        (work / "cover_prompt.txt").write_text(long_cover_prompt(meta), encoding="utf-8")
        up = {"title": meta["title"], "description": long_description(meta, segs),
              "tags": yt_tags(a, meta.get("tags", [])) + ["лучшие моменты недели", "рехаб сборник"],
              "thumb": th.get("thumb", "") if th.get("ok") else "", "wait": 3 * 3600}
        (work / "meta.json").write_text(json.dumps(up, ensure_ascii=False, indent=1), encoding="utf-8")
        for f in work.glob("seg_*.mp4"):               # отрывки больше не нужны — место на диске
            f.unlink(missing_ok=True)
        long_update(aid, bid, status="built", title=meta["title"], total=res["total"], segments=res["segments"],
                    frames=int(th.get("frames") or 0), prompt=long_cover_prompt(meta),
                    msg="готов — проверь и нажми «Опубликовать»")
        log(f"{a['name']}: длинный ролик собран — «{meta['title']}», {res['total'] // 60} мин, {res['segments']} отрывков")
        (long_dir(aid) / "pin.json").unlink(missing_ok=True)       # «начать с этих видео» — использовано
        if cfg.get("YT_LONG_REMIX", "1") == "1":                  # вау-эффект: тизер, карточка с названием, главы
            try:
                long_remix(a, bid, publish=False)
            except Exception as e:
                log(f"{a['name']}: вау-монтаж не удался — {str(e)[:150]}, оставляю обычный")
                long_update(aid, bid, status="built")
        staff_set(f"ag_{aid}_publisher", f"YouTube: длинный ролик готов — «{meta['title'][:60]}»", 600)
        bg(long_notify, a, bid)
        if cfg.get("YT_LONG_AUTO", "0") == "1":
            bg(long_publish, a, bid)
        return "собран"
    except Exception as e:
        long_update(aid, bid, status="failed", msg=str(e)[:250])
        log(f"{a['name']}: длинный ролик не собрался — {str(e)[:200]}")
        return str(e)[:200]
    finally:
        LONG["busy"] = False


def long_publish(a: dict, bid: str, when: str = "") -> str:
    aid = a["id"]
    it = next((x for x in long_list(aid) if x["id"] == bid), None)
    work = long_dir(aid) / bid
    if not it or it.get("status") not in ("built",) or not (work / "video.mp4").exists():
        return "нет готового ролика"
    if not yt_logged(aid):
        return "нет входа в YouTube"
    cfg = read_settings(SETTINGS)
    if not when and it.get("publish_now"):
        when = "now"
    if not when:          # время публикации: YT_LONG_TIME (по умолчанию сразу)
        t = cfg.get("YT_LONG_TIME", "").strip()
        when = "now"
        if t:
            try:
                slot = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(t.zfill(5)))
                if slot < dt.datetime.now() + dt.timedelta(minutes=40):
                    slot += dt.timedelta(days=1)
                when = slot.isoformat(timespec="minutes")
            except ValueError:
                pass
    long_update(aid, bid, status="uploading", msg="жду браузер (общий с TikTok и Shorts)…")
    if not TT_LOCK.acquire(timeout=3 * 3600):
        long_update(aid, bid, status="built", msg="браузер занят — нажми «Опубликовать» ещё раз")
        return "браузер занят"
    try:
        long_update(aid, bid, msg="загружаю в YouTube (большой файл — может занять долго)…")
        staff_set(f"ag_{aid}_publisher", "YouTube: загружаю длинный ролик…", 3600)
        res = yt_run(["upload", aid, str(work / "video.mp4"), str(work / "meta.json"), when], 4 * 3600)
    except Exception as e:
        res = {"ok": False, "msg": str(e)[:200]}
    finally:
        TT_LOCK.release()
    if not res.get("ok") and res.get("limit"):
        ometa(f"yt_limit:{aid}", str(time.time() + 24 * 3600 + 600))
        until = dt.datetime.now() + dt.timedelta(hours=24, minutes=10)
        long_update(aid, bid, status="built", msg=f"⏳ дневной лимит загрузок YouTube — нажми «Опубликовать» после {until:%d.%m %H:%M}")
        return "лимит"
    if not res.get("ok"):
        long_update(aid, bid, status="built", msg="⚠️ " + str(res.get("msg"))[:200] + ("" if res.get("maybe_posted") else " — можно нажать ещё раз"))
        bot = CHANNEL_BOTS.get(aid)
        if bot and bot.owner:
            bot.say("⚠️ Длинный ролик не загрузился: " + str(res.get("msg"))[:300], buttons=_long_pub_button(bid)["inline_keyboard"])
        log(f"{a['name']}: длинный ролик не загрузился — {str(res.get('msg'))[:160]}")
        return str(res.get("msg"))
    used_f = long_dir(aid) / "used.json"
    try:
        used = set(json.loads(used_f.read_text(encoding="utf-8"))) if used_f.exists() else set()
        used |= {s["key"] for s in json.loads((work / "segments.json").read_text(encoding="utf-8"))}
        used_f.write_text(json.dumps(sorted(used)), encoding="utf-8")
    except Exception as e:
        log(f"длинный ролик: список использованных видео — {e}")
    import shutil as _sh
    _sh.rmtree(work / "src", ignore_errors=True)
    long_update(aid, bid, status="scheduled" if res.get("scheduled") else "published", video_id=res.get("video_id", ""),
                published=dt.datetime.now().isoformat(timespec="minutes"), slot=when,
                msg=("запланирован на " + when.replace("T", " ") if res.get("scheduled") else "опубликован")
                + ("" if res.get("thumb") is not False else " · обложка не встала (нужно подтвердить канал по телефону)"))
    log(f"{a['name']}: длинный ролик загружен в YouTube — {res.get('msg')} {res.get('video_id', '')}")
    if res.get("video_id") and not res.get("scheduled"):   # вышел сразу → шортсы на него; запланированный — после выхода
        ometa(f"long_relinked:{res.get('video_id')}", "1")
        bg(yt_retitle_scheduled, a, False, True)
    bot = CHANNEL_BOTS.get(aid)
    if it.get("want_cover") and bot and bot.owner:
        try:
            it2 = dict(it, title=it.get("title"), prompt=long_cover_prompt(
                {"title": it.get("title", ""), "thumb": (it.get("title", "").split("|")[0]).split("?!")[0].strip()[:40]}))
            long_update(aid, bid, prompt=it2["prompt"])
            bot.say("🖼 Хочешь обложку поярче и без даты? Ниже кадры и новый промт для ChatGPT. Пришли готовую картинку "
                    "сюда — я сам поставлю её на уже опубликованное видео.")
            for n in range(1, 5):
                f_ = long_dir(aid) / bid / f"frame_{n}.jpg"
                if f_.exists():
                    _tg_file(bot, f_, caption=f"Кадр {n}")
            bot.api("sendMessage", chat_id=bot.owner, text="<code>" + html_escape(it2["prompt"]) + "</code>", parse_mode="HTML")
        except Exception as e:
            log(f"{a['name']}: кадры для новой обложки не отправились — {str(e)[:120]}")
    bot = CHANNEL_BOTS.get(aid)
    if bot and bot.owner:
        bot.say(f"✅ Длинный ролик загружен на YouTube: «{it.get('title', '')}»\n"
                + (f"выйдет {when.replace('T', ' ')}" if res.get("scheduled") else "уже опубликован")
                + (f"\nhttps://youtu.be/{res.get('video_id')}" if res.get("video_id") else ""))
    return "загружен"


def truba_rush(aid: str, chan: int, after_msg: int, want: int, hold_id: int = 0):
    """Серия из Трубы, которую владелец залил в канал-пересылку: готовим вне очереди, нумеруем «Часть i/N»
    и сразу публикуем в Instagram, TikTok и YouTube Shorts — строго по порядку частей."""
    a = agent_by_id(aid)
    if not a:
        return
    def mget(k):
        r = db_query(a, "SELECT value FROM meta WHERE key=?", (k,))
        return r[0]["value"] if r else None
    def mset(k, v):
        db_write(a, "INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (k, str(v)))
    def mdel(k):
        db_write(a, "DELETE FROM meta WHERE key=?", (k,))
    t0, ids, front, said = time.time(), [], {}, set()
    log(f"{a['name']}: 🚀 жду серию из Трубы ({want} части) в канале-пересылке — выпущу сразу везде по порядку")
    while time.time() - t0 < 4 * 3600:
        try:
            rows = [r for r in db_query(a, "SELECT id, msg_id, status FROM videos WHERE channel_id=? AND msg_id>? "
                                           "ORDER BY msg_id", (chan, after_msg))][:want]
            ids = [r["id"] for r in rows]
            for i_ in ids:
                if i_ not in said:
                    said.add(i_)
                    mset(f"rush:{i_}", "1")
                    log(f"{a['name']}: часть {len(said)} серии из Трубы найдена [{i_}] — готовлю вне очереди")
            # видео из Telegram, к которому эта серия — «продолжение в Трубе»
            if hold_id:
                p_ = mget(f"cont_partner:{hold_id}")
                st_ = (db_query(a, "SELECT status FROM videos WHERE id=?", (hold_id,)) or [{"status": ""}])[0]["status"]
                if p_ and int(p_) in ids:
                    front[hold_id] = int(p_)       # уже склеено с 1-й частью — это и будет начало серии
                    if st_ == "pending":
                        mset(f"rush:{hold_id}", "1")
                elif st_ == "pending":
                    # не склеиваем и не выпускаем отдельно: в Трубе, скорее всего, та же история целиком
                    db_write(a, "UPDATE videos SET status='held', note='ждёт решения владельца: начало серии из Трубы' "
                                "WHERE id=? AND status='pending'", (hold_id,))
                    mdel(f"cont_wait:{hold_id}")
                    log(f"{a['name']}: видео [{hold_id}] из Telegram придержал — его продолжение пришло серией из Трубы")
            st = {r["id"]: r["status"] for r in rows}
            src = set(ids) | set(front)
            pending = [i_ for i_ in src if (st.get(i_) or (db_query(a, "SELECT status FROM videos WHERE id=?", (i_,))
                                                         or [{"status": ""}])[0]["status"]) in ("pending", "downloading")]
            if ids and (len(ids) >= want or time.time() - t0 > 2 * 3600) and not pending:
                break
        except Exception as e:
            log(f"{a['name']}: серия из Трубы — {str(e)[:120]}")
        time.sleep(30)
    else:
        log(f"{a['name']}: серия из Трубы не пришла за 4 часа — отменяю срочную публикацию")
        return
    order = {i_: k_ for k_, i_ in enumerate(ids)}
    for w_, p_ in front.items():
        order[w_] = order.get(p_, 0) - 0.5
    prepared = []
    for r in db_query(a, "SELECT id, video_ids, part, caption, status FROM prepared WHERE status='ready'"):
        try:
            v = json.loads(r["video_ids"] or "[]")
        except Exception:
            continue
        hit = [order[x] for x in v if x in order]
        if hit:
            m_ = re.match(r"\s*(\d+)", str(r["part"] or ""))
            prepared.append((min(hit), int(m_.group(1)) if m_ else 0, r["id"], dict(r)))
    prepared.sort()
    if not prepared:
        log(f"{a['name']}: серия из Трубы — части не смонтировались, публиковать нечего")
        return
    n = len(prepared)
    vids = json.dumps(sorted(order))
    out = []
    for k_, (_, _, pid, r) in enumerate(prepared, 1):
        cap = re.sub(r"\s*·?\s*[Чч]асть\s*\d+(\s*/\s*\d+)?", "", r["caption"] or "").strip()
        cap = (cap + f"\n\nЧасть {k_}/{n}").strip() if n > 1 else cap
        db_write(a, "UPDATE prepared SET caption=?, part=?, kind=?, video_ids=?, score=1000 WHERE id=?",
                 (cap, f"{k_}/{n}" if n > 1 else "", "clip" if n > 1 else "regular", vids, pid))
        out.append(pid)
    out = [pid for pid in out if rulecheck.cleared(a, pid)]
    if not out:
        log(f"{a['name']}: серия из Трубы — ни одна часть не прошла проверку по правилам")
        return
    log(f"{a['name']}: серия из Трубы готова — {n} част(и), публикую сейчас: Instagram, TikTok, YouTube Shorts")
    try:
        ig_smart_captions(a, limit=len(out), ids=out)
    except Exception as e:
        log(f"{a['name']}: подписи серии — {str(e)[:100]}")
    bot = CHANNEL_BOTS.get(aid)
    def _ig():
        for pid in out:
            mset("publish_now", pid)
            for _ in range(80):           # до 20 минут на часть
                time.sleep(15)
                r = db_query(a, "SELECT status FROM prepared WHERE id=?", (pid,))
                if not r or r[0]["status"] != "ready":
                    break
            r = db_query(a, "SELECT status, ig_code FROM prepared WHERE id=?", (pid,))
            if not r or r[0]["status"] != "published":
                log(f"{a['name']}: Instagram — часть [{pid}] не вышла ({r[0]['status'] if r else '?'}), дальше не публикую, "
                    f"чтобы не сбить порядок")
                return
            time.sleep(60)
        log(f"{a['name']}: серия из Трубы вышла в Instagram — {len(out)} част(и)")
    threading.Thread(target=_ig, daemon=True).start()
    ometa(f"rush_tt:{aid}", json.dumps(out))
    ometa(f"rush_yt:{aid}", json.dumps(out))
    try:
        log(f"{a['name']}: серия из Трубы → TikTok: {tiktok_auto_plan(a, bot)}")
    except Exception as e:
        log(f"{a['name']}: серия из Трубы → TikTok: {str(e)[:120]}")
    ometa(f"rush_tt:{aid}", "")
    try:
        log(f"{a['name']}: серия из Трубы → YouTube: {youtube_auto_plan(a)}")
    except Exception as e:
        log(f"{a['name']}: серия из Трубы → YouTube: {str(e)[:120]}")
    ometa(f"rush_yt:{aid}", "")
    if bot:
        try:
            bot.say(f"🚀 Серия из Трубы ({n} част.) отправлена: Instagram по очереди, TikTok и YouTube Shorts — сейчас.")
        except Exception:
            pass


def truba_rush2(aid: str, chan: int, after_msg: int, want: int):
    """Серия из Трубы: каждая часть — сразу как готова, строго по порядку: Instagram → TikTok → YouTube Shorts.
    Готовые части держим (status 'hold'), чтобы обычная очередь не выложила их вразнобой и без «Часть N/M»."""
    a = agent_by_id(aid)
    if not a:
        return
    bot = CHANNEL_BOTS.get(aid)
    def mset(k, v):
        db_write(a, "INSERT OR REPLACE INTO meta(key, value) VALUES(?,?)", (k, str(v)))
    t0, k, said = time.time(), 0, set()
    first_ids = None
    log(f"{a['name']}: 🚀 серия из Трубы — выкладываю части по мере готовности, по порядку ({want} шт.)")
    while k < want and time.time() - t0 < 8 * 3600:
        try:
            vids = [r for r in db_query(a, "SELECT id, status FROM videos WHERE channel_id=? AND msg_id>? ORDER BY msg_id",
                                        (chan, after_msg))][:want]
            for v in vids:
                if v["id"] not in said:
                    said.add(v["id"])
                    mset(f"rush:{v['id']}", "1")
            if first_ids is None and len(vids) >= min(3, want):
                first_ids = json.dumps([v["id"] for v in vids])
            try:
                (long_dir(aid) / "pin.json").write_text(json.dumps([v["id"] for v in vids]), encoding="utf-8")
            except Exception:
                pass
            # готовые части — придержать от обычной очереди
            rows = {}
            for r in db_query(a, "SELECT * FROM prepared WHERE status IN ('ready','hold','published')"):
                try:
                    vv = json.loads(r["video_ids"] or "[]")
                except Exception:
                    continue
                nt = str(r["note"] or "")
                if nt.startswith("rush:"):
                    if nt[5:].isdigit():
                        rows[int(nt[5:])] = dict(r)
                    continue
                for v in vids:
                    if v["id"] in vv:
                        rows.setdefault(v["id"], dict(r))
            for vid_, r in rows.items():
                if r["status"] == "ready" and str(r["note"] or "") != f"rush:{vid_}":
                    db_write(a, "UPDATE prepared SET status='hold' WHERE id=? AND status='ready'", (r["id"],))
                    r["status"] = "hold"
            if k >= len(vids) or vids[k]["id"] not in rows:
                time.sleep(30)
                continue
            vid_, r = vids[k]["id"], rows[vids[k]["id"]]
            pid, n_ = r["id"], k + 1
            if str(r["note"] or "") != f"rush:{vid_}":
                cap = re.sub(r"\s*·?\s*[Чч]асть\s*\d+(\s*/\s*\d+)?", "", r["caption"] or "").strip()
                lines = cap.split("\n")
                lines[0] = f"{lines[0]} · Часть {n_}/{want}" if lines and lines[0] else f"Часть {n_}/{want}"
                db_write(a, "UPDATE prepared SET caption=?, part=?, kind='clip', video_ids=?, note=? WHERE id=?",
                         ("\n".join(lines), f"{n_}/{want}", first_ids or r["video_ids"], f"rush:{vid_}", pid))
            # Instagram
            st = (db_query(a, "SELECT status FROM prepared WHERE id=?", (pid,)) or [{"status": ""}])[0]["status"]
            if not rulecheck.cleared(a, pid):
                if rulecheck.blocked(a, pid):
                    k += 1                         # нарушает правила — серия идёт дальше без этой части
                else:
                    time.sleep(120)
                continue
            if st != "published":
                db_write(a, "UPDATE prepared SET status='ready' WHERE id=?", (pid,))
                mset("publish_now", pid)
                for _ in range(80):
                    time.sleep(15)
                    st = (db_query(a, "SELECT status FROM prepared WHERE id=?", (pid,)) or [{"status": ""}])[0]["status"]
                    if st != "ready":
                        break
                log(f"{a['name']}: серия из Трубы — часть {n_}/{want} в Instagram: "
                    f"{'вышла' if st == 'published' else 'не вышла (' + st + ')'}")
            # TikTok и YouTube Shorts — сразу
            ometa(f"rush_tt:{aid}", json.dumps([pid]))
            try:
                log(f"{a['name']}: часть {n_}/{want} → TikTok: {tiktok_auto_plan(a, bot)}")
            finally:
                ometa(f"rush_tt:{aid}", "")
            if st == "published":
                ometa(f"rush_yt:{aid}", json.dumps([pid]))
                try:
                    log(f"{a['name']}: часть {n_}/{want} → YouTube: {youtube_auto_plan(a)}")
                finally:
                    ometa(f"rush_yt:{aid}", "")
            k += 1
        except Exception as e:
            log(f"{a['name']}: серия из Трубы — {str(e)[:150]}")
            time.sleep(60)
    if bot and k:
        try:
            bot.say(f"🚀 Серия из Трубы: выложено частей {k}/{want} — Instagram, TikTok, YouTube Shorts. "
                    f"Следующий длинный ролик начнётся с них.")
        except Exception:
            pass


def ext_reel_add(a: dict, code: str) -> str:
    """Reels из Instagram по ссылке владельца → TikTok + YouTube Shorts Рехаба (не Instagram) + в будущий длинный ролик."""
    if any(str(r["note"] or "").startswith(f"ext:{code}") and r["status"] != "removed"
           for r in db_query(a, "SELECT note, status FROM prepared WHERE note LIKE ?", (f"ext:{code}%",))):
        return "уже добавлен"
    extra_dir = long_dir(a["id"]) / "extra"
    try:
        r = subprocess.run([str(_agent_py(a)), str(BASE / "ext_prep.py"), code, str(a["folder"]), str(extra_dir)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, cwd=str(BASE),
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=0x08000000 if IS_WIN else 0)
        line = next((l for l in reversed((r.stdout or "").splitlines()) if l.startswith("{")), "")
        res = json.loads(line) if line else {"ok": False, "err": (r.stderr or "нет ответа")[-200:]}
    except Exception as e:
        res = {"ok": False, "err": str(e)[:200]}
    if not res.get("ok"):
        log(f"{a['name']}: Reels {code} не подготовился — {str(res.get('err'))[:200]}")
        return "ошибка: " + str(res.get("err"))[:150]
    cap = "\n".join(l for l in (res.get("caption") or "").splitlines() if not re.match(r"\s*@", l)).strip()
    cap = re.sub(r"(?<!\w)@[\w.]+", "", cap).strip()
    now = dt.datetime.now().isoformat(timespec="seconds")
    db_write(a, "INSERT INTO prepared(video_ids, part, kind, is_new, score, file, thumb, caption, comment, dur, status, "
                "created_at, note) VALUES('[]','','regular',1,0,?,?,?,'',?,'ext',?,?)",
             (res["file"], res["thumb"], cap[:1000], res["dur"], now,
              f"ext:{code} · Reels по ссылке владельца" + (" · свои субтитры" if res.get("burned") else " · наши субтитры")))
    ex_f = long_dir(a["id"]) / "extra.json"
    try:
        ex = json.loads(ex_f.read_text(encoding="utf-8")) if ex_f.exists() else []
    except Exception:
        ex = []
    ex = [e for e in ex if e.get("key") != f"ext:{code}"] + [
        {"key": f"ext:{code}", "file": res["raw"], "dur": res["dur"], "posted": now}]
    ex_f.parent.mkdir(parents=True, exist_ok=True)
    ex_f.write_text(json.dumps(ex, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"{a['name']}: Reels {code} добавлен в очередь TikTok и YouTube Shorts и в следующий длинный ролик"
        + (" (в видео свои субтитры — наши не добавлял)" if res.get("burned") else " (добавил наши субтитры)"))
    return "добавлен"

def long_set_cover(a: dict, bid: str, raw: bytes) -> str:
    """Своя обложка владельца (из панели или из Telegram) → JPEG 1280×720 до 2 МБ, в meta.json ролика."""
    w = long_dir(a["id"]) / bid
    if not (w / "meta.json").exists():
        return "Ролик не найден"
    if len(raw) < 1000 or len(raw) > 25 * 1048576:
        return "Картинка пустая или слишком большая"
    tmp = w / "thumb_upload.bin"
    tmp.write_bytes(raw)
    code = ("import sys; from PIL import Image, ImageOps; im = ImageOps.fit(Image.open(sys.argv[1]).convert('RGB'), "
            "(1280, 720)); q = 92\n"
            "while True:\n im.save(sys.argv[2], quality=q)\n import os\n "
            "if os.path.getsize(sys.argv[2]) < 2000000 or q < 50: break\n q -= 8")
    r = subprocess.run([str(_agent_py(a)), "-c", code, str(tmp), str(w / "thumb_own.jpg")], capture_output=True,
                       text=True, timeout=120, creationflags=0x08000000 if IS_WIN else 0)
    tmp.unlink(missing_ok=True)
    if r.returncode != 0 or not (w / "thumb_own.jpg").exists():
        return "Не получилось обработать картинку: " + (r.stderr or "")[-150:]
    m = json.loads((w / "meta.json").read_text(encoding="utf-8"))
    m["thumb"] = str(w / "thumb_own.jpg")
    (w / "meta.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    long_update(a["id"], bid, own_cover=True)
    log(f"{a['name']}: для длинного ролика {bid} — своя обложка владельца")
    return "Обложка заменена на твою"


def _tg_file(bot, path: Path, method: str = "sendDocument", field: str = "document", caption: str = "",
             mime: str = "image/jpeg", markup: dict | None = None):
    b = "----office" + str(int(time.time() * 1000))
    fields = {"chat_id": bot.owner, "caption": caption[:1000]}
    if markup:
        fields["reply_markup"] = json.dumps(markup, ensure_ascii=False)
    parts = [f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()]
    parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'
                 f'Content-Type: {mime}\r\n\r\n'.encode() + path.read_bytes() + b"\r\n")
    parts.append(f"--{b}--\r\n".encode())
    return bot._post(method, b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={b}"}, 120)


def _long_pub_button(bid: str) -> dict:
    t = read_settings(SETTINGS).get("YT_LONG_TIME", "").strip()
    if any(x["id"] == bid and x.get("publish_now") for x in long_list("rehab")):
        t = ""
    return {"inline_keyboard": [[{"text": "⬆ Опубликовать" + (f" (выйдет в {t})" if t else " сейчас"),
                                  "callback_data": f"lpub:{bid}"}]]}


def long_notify(a: dict, bid: str):
    """Ролик собран → в Telegram владельцу: кадры (файлами, без сжатия) и промт для ChatGPT."""
    bot = CHANNEL_BOTS.get(a["id"])
    it = next((x for x in long_list(a["id"]) if x["id"] == bid), None)
    if not bot or not bot.owner or not it:
        return
    w = long_dir(a["id"]) / bid
    try:
        bot.say(f"🎬 Готов новый длинный ролик для YouTube\n«{it.get('title', '')}»\n"
                f"{round((it.get('total') or 0) / 60)} мин, отрывков: {it.get('segments', '?')}\n\n"
                "Ниже кадры и промт для обложки. Сделай обложку в ChatGPT и пришли её сюда картинкой — я поставлю её "
                "на ролик. Потом нажми «Опубликовать».")
        for n in range(1, 5):
            f = w / f"frame_{n}.jpg"
            if f.exists():
                _tg_file(bot, f, caption=f"Кадр {n}")
        bot.api("sendMessage", chat_id=bot.owner, text="<code>" + html_escape(it.get("prompt", "")) + "</code>",
                parse_mode="HTML")
        th = w / "thumb.jpg"
        if th.exists():
            _tg_file(bot, th, "sendPhoto", "photo", "Обложка от агента — если свою не пришлёшь, будет эта",
                     markup=_long_pub_button(bid))
        else:
            bot.say("Можно публиковать и с обложкой от агента:", buttons=_long_pub_button(bid)["inline_keyboard"])
        log(f"{a['name']}: кадры и промт для обложки отправлены в Telegram")
    except Exception as e:
        log(f"{a['name']}: не отправил кадры в Telegram — {str(e)[:150]}")


def long_cover_from_tg(bot, msg: dict) -> str:
    """Владелец прислал боту картинку → обложка для последнего собранного длинного ролика."""
    a = bot.a
    it = next((x for x in long_list(a["id"]) if x.get("status") == "built"), None)
    published = None
    if not it:                          # готового к публикации нет — ставим на последний опубликованный длинный ролик
        published = next((x for x in long_list(a["id"]) if x.get("video_id") and x.get("status") in ("published", "scheduled")), None)
        it = published
    if not it:
        return ""
    fid = (msg["photo"][-1]["file_id"] if msg.get("photo") else
           msg["document"]["file_id"] if str(msg.get("document", {}).get("mime_type", "")).startswith("image/") else "")
    if not fid:
        return ""
    try:
        fp = bot.api("getFile", file_id=fid)["result"]["file_path"]
        with urllib.request.urlopen(f"{TG_API}/file/bot{bot.token}/{fp}", timeout=120) as r:
            raw = r.read()
    except Exception as e:
        return f"Не скачал картинку из Telegram: {str(e)[:100]}"
    res = long_set_cover(a, it["id"], raw)
    if res.startswith("Обложка") and published:
        bot.say("🖼 Ставлю новую обложку на опубликованное видео…")
        bg(long_cover_apply, a, it["id"])
        return "ok"
    if res.startswith("Обложка"):
        try:
            _tg_file(bot, long_dir(a["id"]) / it["id"] / "thumb_own.jpg", "sendPhoto", "photo",
                     "🖼 Обложка поставлена на «" + it.get("title", "")[:80] + "»", markup=_long_pub_button(it["id"]))
            return "ok"
        except Exception:
            pass
    return res

def long_remix(a: dict, bid: str, new_title: str = "", publish: bool = True) -> str:
    """Перемонтаж готового длинного ролика: тизер 20–25 с из ярких моментов (ИИ выбирает), карточка с названием,
    всплывающие названия глав. Потом — новое название/описание, статус «готов» и кнопка «Опубликовать» (в панели и в Telegram)."""
    aid = a["id"]
    w = long_dir(aid) / bid
    try:
        segs = json.loads((w / "segments.json").read_text(encoding="utf-8"))
        m = json.loads((w / "meta.json").read_text(encoding="utf-8"))
    except Exception as e:
        return f"нет данных ролика: {e}"
    # если прямо сейчас идёт загрузка этого ролика (без перемонтажа) — ждём её; загрузилась — второй раз не выкладываем
    for _ in range(240):
        busy = any("youtube_worker.py" in p["cmd"] and " upload " in f" {p['cmd']} " for p in python_processes())
        if not busy:
            break
        time.sleep(30)
    cur = next((x for x in long_list(aid) if x["id"] == bid), {})
    if cur.get("video_id") and cur.get("status") in ("published", "scheduled") and cur.get("video_id") != cur.get("old_video_id"):
        log(f"{a['name']}: перемонтаж отменён — ролик уже перезалит без него ({cur.get('video_id')})")
        return "уже загружен"
    long_update(aid, bid, status="building", msg="перемонтирую: тизер, карточка с названием, главы…")
    lst = "\n".join(f"{x['i']}) старт {x['start']:.0f} с, длина {x['dur']:.0f} с: {(x['text'] or '(без речи)')[:300]}" for x in segs)
    prompt = ("Это длинный ролик-сборник фан-канала про реалити LIFE REHAB. Отрывки с временем начала и речью:\n\n"
              f"{lst[:12000]}\n\nВыбери 5 самых ярких, смешных или скандальных моментов для тизера в начале ролика "
              "(чтобы зритель захотел досмотреть). Для каждого: t — секунда начала момента внутри ролика (внутри отрывка, "
              "где звучит самая острая фраза), d — длина 4–5 секунд, text — подпись 2–4 слова капсом-интригой без спойлера. "
              "Также chapters — для каждого отрывка короткое живое название главы до 35 символов. "
              'Ответ строго JSON: {"teaser": [{"t": 123.0, "d": 4.5, "text": "..."}], "chapters": [{"i": 1, "name": "..."}]}')
    plan = {}
    try:
        raw = brain_ask(prompt, timeout=600)
        mm = re.search(r"\{.*\}", raw or "", re.S)
        plan = json.loads(mm.group(0)) if mm else {}
    except Exception as e:
        log(f"{a['name']}: перемонтаж — ИИ не ответил: {str(e)[:120]}")
    total = sum(x["dur"] for x in segs)
    teaser = []
    for t in plan.get("teaser", [])[:6]:
        try:
            tt, dd = float(t["t"]), min(5.5, max(3.0, float(t.get("d", 4.5))))
            if 0 <= tt < total - dd:
                teaser.append({"t": tt, "d": dd, "text": str(t.get("text", ""))[:30]})
        except Exception:
            continue
    if len(teaser) < 3:                 # ИИ не помог — берём середины отрывков подлиннее
        teaser = [{"t": x["start"] + x["dur"] * 0.4, "d": 4.5, "text": ""}
                  for x in sorted(segs, key=lambda x: -x["dur"])[:5]]
        teaser.sort(key=lambda x: x["t"])
    names = {int(c.get("i", 0)): str(c.get("name", ""))[:40] for c in plan.get("chapters", []) if isinstance(c, dict)}
    old_rows = re.findall(r"(?m)^(\d+:\d{2}(?::\d{2})?) (.+)$", m.get("description", ""))
    chapters = [{"t": x["start"], "name": names.get(x["i"]) or (old_rows[k][1] if k < len(old_rows) else "")}
                for k, x in enumerate(segs)]
    title = new_title or m.get("title", "")
    pf = w / "remix_plan.json"
    pf.write_text(json.dumps({"teaser": teaser, "card": title.split("|")[0].strip(), "card_from": teaser[0]["t"],
                              "chapters": chapters}, ensure_ascii=False), encoding="utf-8")
    res = _longvid(a, ["remix", str(w), str(pf)], 5 * 3600, w)
    if not res.get("ok"):
        long_update(aid, bid, status="built", msg="⚠️ перемонтаж не удался: " + str(res.get("err"))[:200])
        log(f"{a['name']}: перемонтаж не удался — {str(res.get('err'))[:200]}")
        return "ошибка"
    (w / "video.mp4").replace(w / "video_v1.mp4")
    (w / "video_v2.mp4").replace(w / "video.mp4")
    lead = float(res.get("lead") or 0)
    rows, last = [f"0:00 Самое яркое за неделю"], 0.0
    for k, x in enumerate(segs):
        st = x["start"] + lead
        if st - last < 10 or not chapters[k]["name"]:
            continue
        rows.append(f"{_hms(st)} {chapters[k]['name']}")
        last = st
    top = read_settings(SETTINGS).get("YT_LONG_DESC_TOP", "").replace("\\n", "\n") or LONG_DESC_TOP
    desc = (f"{top}\n\nТаймкоды:\n" + "\n".join(rows) + "\n\nФан-канал: лучшие моменты недели одним роликом. "
            "Канал не является официальным.\n\n#рехаб #лайфрехаб #liferehab #реалити #нарезка #смешныемоменты")
    m.update(title=title, description=desc[:4900],
             tags=list(dict.fromkeys((m.get("tags") or yt_tags(a, [])) + ["лучшие моменты недели", "рехаб сборник"])))
    (w / "meta.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    if not publish:          # новый ролик недели: вау-монтаж сразу при сборке, дальше — как обычно (обложка → «Опубликовать»)
        long_update(aid, bid, status="built", title=title, total=res.get("total"),
                    msg="готов (тизер + карточка + главы) — проверь и нажми «Опубликовать»")
        log(f"{a['name']}: длинный ролик — вау-монтаж готов, тизер {lead:.0f} с")
        return "перемонтирован"
    cur = next((x for x in long_list(aid) if x["id"] == bid), {})
    old = cur.get("old_video_id") or cur.get("video_id") or ""
    long_update(aid, bid, status="built", title=title, video_id="", old_video_id=old, total=res.get("total"), publish_now=True,
                msg="перемонтирован (тизер + главы) — загружаю на YouTube сразу")
    log(f"{a['name']}: длинный ролик перемонтирован — «{title}», тизер {lead:.0f} с")
    long_update(aid, bid, want_cover=True)
    return long_publish(a, bid, "now")          # владелец попросил публиковать сразу, без кнопки

def long_cover_apply(a: dict, bid: str) -> str:
    """Новая обложка на уже загруженный длинный ролик (страница «Сведения» в Студии)."""
    aid = a["id"]
    it = next((x for x in long_list(aid) if x["id"] == bid), None)
    w = long_dir(aid) / bid
    if not it or not it.get("video_id") or not (w / "thumb_own.jpg").exists():
        return "нет ролика или обложки"
    m = json.loads((w / "meta.json").read_text(encoding="utf-8"))
    jf = YT_DIR / aid / "edit_jobs.json"
    jf.write_text(json.dumps([{"vid": it["video_id"], "title": m.get("title", it.get("title", "")),
                               "description": m.get("description", ""), "thumb": str(w / "thumb_own.jpg"), "row": 0}],
                             ensure_ascii=False), encoding="utf-8")
    if not TT_LOCK.acquire(timeout=3 * 3600):
        return "браузер занят"
    try:
        res = yt_run(["edit", aid, str(jf)], 900)
    finally:
        TT_LOCK.release()
    ok = bool(res.get("ok") and (res.get("results") or [{}])[0].get("ok"))
    bot = CHANNEL_BOTS.get(aid)
    if bot and bot.owner:
        bot.say("✅ Новая обложка стоит на видео" if ok else "⚠️ Обложку поставить не получилось: " + str(res.get("msg"))[:200])
    log(f"{a['name']}: новая обложка длинного ролика — {'поставлена' if ok else 'не встала'}")
    return "ok" if ok else "ошибка"

def long_info(aid: str) -> dict:
    cfg = read_settings(SETTINGS)
    return {"on": cfg.get(f"YT_LONG_{aid.upper()}", "0") == "1", "busy": LONG["busy"],
            "auto": cfg.get("YT_LONG_AUTO", "0") == "1", "days": cfg.get("YT_LONG_DAYS", "2,5"),
            "items": long_list(aid)[:8]}


with olock:
    odb.execute("CREATE TABLE IF NOT EXISTS tiktok_caps (agent TEXT, clip_id INTEGER, caption TEXT, speech TEXT, "
                "created TEXT, PRIMARY KEY(agent, clip_id))")
    odb.commit()


def clip_speech(file: Path) -> str:
    """Что говорят в ролике (faster-whisper из окружения юмор-агента, там он установлен)."""
    sub_dir = next((Path(x["folder"]) for x in load_agents() if (Path(x["folder"]) / "subtitles.py").exists()), None)
    if not sub_dir:
        return ""
    py = sub_dir / "venv" / ("Scripts/python.exe" if IS_WIN else "bin/python")
    py = py if py.exists() else office_python()
    code = ("import sys,json; sys.path.insert(0, sys.argv[1]); import subtitles as st; from pathlib import Path; "
            "w=st.transcribe(Path(sys.argv[2]), 'small'); print('@@'+' '.join(x['word'].strip() for x in w))")
    try:
        r = subprocess.run([str(py), "-c", code, str(sub_dir), str(file)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600, creationflags=0x08000000 if IS_WIN else 0)
        line = next((l for l in r.stdout.splitlines() if l.startswith("@@")), "")
        return line[2:].strip()[:700]
    except Exception:
        return ""


def tiktok_smart_captions(a: dict, clips: list[dict]) -> dict:
    """Подписи под TikTok по содержанию ролика: слушаем речь (локально) и одним запросом к Claude (лёгкая модель)
    пишем подписи сразу для всей пачки. Готовые подписи запоминаем — повторно не тратим лимиты."""
    if read_settings(SETTINGS).get("TIKTOK_SMART_CAPTIONS", "1") != "1" or not ai_ok():
        return {}
    with olock:
        have = {r[0]: r[1] for r in odb.execute("SELECT clip_id, caption FROM tiktok_caps WHERE agent=?", (a["id"],))}
    todo = [c for c in clips if c["id"] not in have]
    if todo:
        items, ready = [], []
        for c in todo:
            t = rulecheck.texts(a, c)          # Рехаб: тексты по кадрам и речи
            if t:
                wide = [x for x in read_settings(SETTINGS).get(f"TIKTOK_TAGS_{a['id'].upper()}", TT_TAGS.get(a.get("type"), "")).split()
                        if x.startswith("#")][:2]
                ready.append({"id": c["id"], "speech": t.get("about", ""), "caption": "\n".join(
                    x for x in (t["tiktok"] or t["hook"], t["question"], " ".join(dict.fromkeys(t["tags"] + wide))) if x)})
                continue
            sp = clip_speech(Path(c["file"]))
            items.append({"id": c["id"], "sec": round(c["dur"] or 0), "speech": sp or "(речи нет — только видео/музыка)",
                          "old_caption": re.sub(r"(?:^|\s)[#@][\w.]+", "", c["caption"] or "").strip()[:200]})
        tags = read_settings(SETTINGS).get(f"TIKTOK_TAGS_{a['id'].upper()}", TT_TAGS.get(a.get("type"), ""))
        about = {"rehab": "Фан-канал реалити-шоу LIFE REHAB (Лайф Рехаб): смешные и острые моменты из жизни героев шоу "
                          "(Саша, Костя, Валерич и др.) — конфликты, приколы, романы, поездки. Тон — живой, интригующий, "
                          "как у популярных нарезок; имя героя в крючке, если оно звучит в речи; без тем лечения/зависимости.",
                 "comedy": "СМЕХОТЕРАПИЯ — юмор-канал: смешные ролики, жизненные ситуации, приколы на дорогах и в быту. "
                           "Тон — лёгкий, с иронией, без пошлости и оскорблений."}.get(a["id"]) or f"«{a['name']}» — канал коротких смешных роликов. Тон — лёгкий, с иронией, без пошлости и оскорблений."
        prompt = f"""Ты — SMM-специалист TikTok. Напиши подписи к роликам канала. {about}

Правила TikTok-подписи:
- 1-я строка — цепляющий крючок по СОДЕРЖАНИЮ ролика (что говорят/происходит), до 70 символов, 1 эмодзи максимум;
- 2-я строка — короткий вопрос зрителю, чтобы отвечали в комментариях (про себя/своё мнение), без «подпишись/лайк»;
- 3-я строка — 4–5 хэштегов: 2–3 по теме ролика + 1–2 широких из списка: {tags};
- без @упоминаний, ссылок, медицинских обещаний и диагнозов, без мата; не выдумывай фактов, которых нет в речи;
- если речь пустая или непонятная — пиши общее, но не шаблонное («Будни центра», атмосфера), без выдуманных деталей;
- каждая подпись разная, не начинай все одинаково.
Учти опыт команды:
{team_notes(["tiktok_strategist", "instagram_curator", "humorist", "video_optimizer", "brain_writer"], 400, 1800) or "пока нет"}

Ролики (JSON): {json.dumps(items, ensure_ascii=False)}

Ответ — ТОЛЬКО JSON: {{"captions":[{{"id":<id>,"caption":"строка1\nстрока2\nхэштеги"}}]}}"""
        try:
            try:
                res = _json_from(brain_ask(prompt, timeout=300, light=True)) if items else {"captions": []}
            except Exception:
                if not ready:
                    raise
                res = {"captions": []}
            res = {"captions": ready + list(res.get("captions", []))}
            credits = {c["id"]: _credit(c["caption"]) for c in todo}
            now = dt.datetime.now().isoformat(timespec="minutes")
            sp_by = {i["id"]: i["speech"] for i in items + ready}
            for x in res.get("captions", []):
                cid, cap = int(x.get("id", 0)), str(x.get("caption", "")).strip()
                cap = "\n".join(re.sub(r"\s*@[\w.]{3,}", "", l).rstrip() for l in cap.split("\n")).strip()
                pm = re.search(r"[Чч]асть\s*\d+\s*/\s*\d+", next((c["caption"] or "" for c in todo if c["id"] == cid), ""))
                if pm and pm.group(0).replace(" ", "") not in cap.replace(" ", ""):
                    cap = f"{pm.group(0)} · " + cap          # номер части серии — в начало, чтобы зритель понял порядок
                cr = credits.get(cid, "")
                if cr and cr not in cap:          # автора ролика оставляем всегда — перед хэштегами
                    lines = cap.split("\n")
                    k = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].lstrip().startswith("#")), len(lines))
                    lines.insert(k, cr)
                    cap = "\n".join(lines)
                if a.get("type") == "rehab":          # главные хэштеги канала — всегда
                    for must in ("#лайфрехаб", "#рехаб"):
                        if must not in cap:
                            cap = cap.rstrip() + " " + must
                if cid in sp_by and 10 < len(cap) < 600:
                    have[cid] = cap
                    with olock:
                        odb.execute("INSERT OR REPLACE INTO tiktok_caps VALUES(?,?,?,?,?)", (a["id"], cid, cap, sp_by[cid], now))
                        odb.commit()
            log(f"{a['name']}: TikTok — новые подписи по содержанию для {len(res.get('captions', []))} ролик(ов)")
        except Exception as e:
            log(f"{a['name']}: TikTok — умные подписи не получились ({str(e)[:100]}), беру обычные")
    return {c["id"]: have[c["id"]] for c in clips if c["id"] in have}


def ig_put(a: dict, c: dict, t: dict) -> bool:
    """Рехаб: подпись Instagram по содержанию. Часть серии, отметку @ и автора сохраняем; свою подпись владельца и нарезки
    кампаний (там текст задан условиями) не трогаем."""
    if not t or c["id"] < 0 or str(c.get("note") or "").startswith("campclip:") or ometa(f"igcap:{a['id']}:{c['id']}") \
            or read_settings(SETTINGS).get("IG_SMART_CAPTIONS", "1") != "1":
        return False
    st = Path(a["folder"]) / "settings.txt"
    mention = read_settings(st).get("CAPTION_MENTION", "@centr_life") if st.exists() else "@centr_life"
    pm = re.search(r"[Чч]асть\s*\d+\s*/\s*\d+", c["caption"] or "")
    tags = " ".join(dict.fromkeys(["#rehablive", "#лайфрехаб", "#рехаб"] + t["tags"][:3]))
    parts = [t["hook"] + (f" · {pm.group(0)}" if pm else ""), t.get("about", ""), t.get("question", ""),
             f"👉 {mention}" if mention else "", _credit(c["caption"]), tags]
    if db_write(a, "UPDATE prepared SET caption=? WHERE id=? AND status='ready'", ("\n\n".join(p for p in parts if p)[:2000], c["id"])) != 1:
        return False
    ometa(f"igcap:{a['id']}:{c['id']}", "1")
    return True


def ig_smart_captions(a: dict, limit: int = 8, ids: list | None = None) -> str:
    """Рехаб: подписи Instagram у готовых (ещё не вышедших) роликов — по содержанию, цепляющие, с вопросом.
    Часть серии, отметку @ и автора ролика сохраняем."""
    if a.get("type") != "rehab" or read_settings(SETTINGS).get("IG_SMART_CAPTIONS", "1") != "1" or not ai_ok():
        return "выкл"
    rows = [dict(r) for r in db_query(a, "SELECT * FROM prepared WHERE status='ready' AND file IS NOT NULL "
                                         "ORDER BY score DESC, id LIMIT 40")]
    if ids:
        rows = [r for r in rows if r["id"] in ids]
    rows = [r for r in rows if not ometa(f"igcap:{a['id']}:{r['id']}") and Path(r["file"]).exists()]
    if rulecheck.on(a):                 # непроверенным подпись напишет сама проверка
        rows = rulecheck.passed(a, rows)
    left = []
    for r in rows[:limit]:
        t = rulecheck.texts(a, r)
        if t:
            ig_put(a, r, t)
        else:
            left.append(r)
    rows = left
    if not rows:
        return "нечего"
    items = []
    for c in rows:
        sp = clip_speech(Path(c["file"]))
        items.append({"id": c["id"], "sec": round(c["dur"] or 0), "speech": sp or "(речи нет)",
                      "old": re.sub(r"(?:^|\s)[#@][\w.]+", "", c["caption"] or "").strip()[:200]})
    prompt = f"""Ты — SMM фан-аккаунта Instagram реалити-шоу LIFE REHAB (Лайф Рехаб): смешные и острые моменты героев шоу.
Напиши к каждому ролику:
- hook — 1 строка до 80 символов: интрига/эмоция по СОДЕРЖАНИЮ речи, имя героя если звучит, 1 эмодзи; без выдумок;
- question — короткий вопрос зрителю, чтобы спорили в комментариях (кто прав / что бы ты сделал), 1 эмодзи;
- tags — 2 хэштега по сюжету (имя героя, ситуация), без тем лечения/зависимости.
Каждый ролик по-своему, не начинай одинаково. Если речи нет — опиши атмосферу общо, без выдуманных деталей.
Ролики (JSON): {json.dumps(items, ensure_ascii=False)}
Ответ — ТОЛЬКО JSON: {{"captions":[{{"id":<id>,"hook":"...","question":"...","tags":["#...","#..."]}}]}}"""
    try:
        res = _json_from(brain_ask(prompt, timeout=300, light=True))
    except Exception as e:
        return f"ИИ не ответил: {str(e)[:80]}"
    mention = read_settings(Path(a["folder"]) / "settings.txt").get("CAPTION_MENTION", "@centr_life") \
        if (Path(a["folder"]) / "settings.txt").exists() else "@centr_life"
    n = 0
    by = {r["id"]: r for r in rows}
    for x in res.get("captions", []):
        try:
            cid = int(x.get("id", 0))
        except (TypeError, ValueError):
            continue
        c = by.get(cid)
        hook = re.sub(r"[#@]\S+", "", str(x.get("hook", ""))).strip()[:120]
        if not c or not hook:
            continue
        pm = re.search(r"[Чч]асть\s*\d+\s*/\s*\d+", c["caption"] or "")
        cr = _credit(c["caption"])
        tags = " ".join(dict.fromkeys(["#rehablive", "#лайфрехаб", "#рехаб"] +
                                      [t if str(t).startswith("#") else "#" + str(t) for t in x.get("tags", [])[:2] if t]))
        parts = [hook + (f" · {pm.group(0)}" if pm else ""), str(x.get("question", "")).strip(),
                 f"👉 {mention}" if mention else "", cr or "", tags]
        cap = "\n\n".join(p for p in parts if p)
        db_write(a, "UPDATE prepared SET caption=? WHERE id=? AND status='ready'", (cap[:2000], cid))
        ometa(f"igcap:{a['id']}:{cid}", "1")
        n += 1
    if n:
        log(f"{a['name']}: Instagram — новые подписи по содержанию для {n} ролик(ов)")
    return f"{n}"

def tt_agent_columns(a: dict):
    for col in ("tt_posted_at TEXT", "tt_views INTEGER"):
        try:
            db_write(a, f"ALTER TABLE clips ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass


def _norm(t: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", "", (t or "").lower())


def tiktok_collect_stats(a: dict) -> str:
    """Читаем просмотры своих роликов в TikTok и привязываем их к нашим загрузкам (по тексту подписи)."""
    aid = a["id"]
    with TT_LOCK:
        try:
            res = tt_run(["stats", aid], 400)
        except Exception as e:
            res = {"ok": False, "msg": str(e)[:200]}
    ometa(f"tt_err:{aid}", "" if res.get("ok") else str(res.get("msg") or "TikTok не ответил")[:160])
    if not res.get("ok"):
        ometa(f"tt_stats_at:{aid}", str(time.time() - float(read_settings(SETTINGS).get("TIKTOK_STATS_EVERY_H", "24") or 24) * 3600 + 5 * 3600))      # не ждать сутки
        log(f"{a['name']}: статистика TikTok — {res.get('msg', '')[:150]}")
        return res.get("msg", "")
    if res.get("user") and not read_settings(SETTINGS).get(f"TIKTOK_USER_{aid.upper()}"):
        settings_set_office(f"TIKTOK_USER_{aid.upper()}", res["user"])
    if res.get("followers") not in (None, ""):
        ometa(f"tt_fol:{aid}", int(res["followers"]))
        ometa(f"tt_fol_at:{aid}", dt.datetime.now().isoformat(timespec="minutes"))
    items = res.get("items", [])
    try:   # для разбора: что TikTok показал (без cookies)
        (TT_DIR / aid / "last_stats.json").write_text(json.dumps(items[:60], ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    for it in items:   # время публикации зашито в сам номер ролика TikTok (старшие 32 бита — секунды Unix)
        if not it.get("created") and str(it.get("id", "")).isdigit():
            it["created"] = int(it["id"]) >> 32
    try:
        chan_stats.put_tiktok(aid, res)
    except Exception as e:
        log(f"{a['name']}: просмотры TikTok в карточку — {str(e)[:120]}")
    with olock:
        posts = [dict(r) for r in odb.execute("SELECT id, clip_id, caption, tt_id, slot, sent_at FROM tiktok_posts WHERE agent=? "
                                              "AND status IN ('scheduled','done','check') ORDER BY id DESC LIMIT 400", (aid,))]
    by_id = {p["tt_id"]: p for p in posts if p["tt_id"]}
    if a.get("type") == "comedy":       # ролики, загруженные в TikTok раньше, тоже отмечаем для оценки
        try:
            tt_agent_columns(a)
            for q in posts:
                db_write(a, "UPDATE clips SET tt_posted_at=COALESCE(tt_posted_at, ?) WHERE id=?",
                         (q["slot"] or q["sent_at"], q["clip_id"]))
        except Exception:
            pass
    matched, now = 0, dt.datetime.now().isoformat(timespec="minutes")
    for it in items:
        p = by_id.get(it["id"])
        if not p and it.get("created"):    # отложенные публикации выходят ровно в своё время — сверяем по времени
            for q in posts:
                if q["tt_id"] is None and q["slot"]:
                    try:
                        ts = dt.datetime.fromisoformat(q["slot"]).timestamp()
                    except ValueError:
                        continue
                    if abs(it["created"] - ts) <= 15 * 60:
                        p = q
                        break
        if not p:
            d = _norm(it.get("desc", ""))
            for q in posts:
                first = _norm((q["caption"] or "").split("\n")[0])[:28]
                if q["tt_id"] is None and len(first) >= 8 and (d.startswith(first) or first in d[:80]):
                    p = q
                    break
        if not p:
            continue
        p["tt_id"] = it["id"]
        with olock:
            odb.execute("UPDATE tiktok_posts SET tt_id=?, views=?, likes=?, stats_at=?, status='done' WHERE id=?",
                        (it["id"], it["views"], it.get("likes", 0), now, p["id"]))
            odb.commit()
        if a.get("type") == "comedy":
            try:
                tt_agent_columns(a)
                db_write(a, "UPDATE clips SET tt_views=? WHERE id=?", (it["views"], p["clip_id"]))
            except Exception:
                pass
        matched += 1
    try:
        camp_sync_instagram(a)
    except Exception as e:
        log(f"{a['name']}: нарезки → Instagram: {str(e)[:120]}")
    msg = f"просмотры TikTok: роликов на странице {len(items)}, привязал {matched}"
    log(f"{a['name']}: {msg}")
    return msg


def camp_sync_rehab(a: dict) -> int:
    """Нарезки из выпусков YouTube, уже вышедшие в TikTok Рехаба, передаём агенту Рехаба — он выложит их в Instagram
    (без баннера: в Instagram идёт исходный файл нарезки). В его базе это ролики kind='clip' с note='campclip:<id>'."""
    if a.get("type") != "rehab" or read_settings(SETTINGS).get("CAMP_TO_IG_REHAB", "1") != "1":
        return 0
    now = dt.datetime.now().isoformat(timespec="minutes")
    with olock:
        rows = [dict(r) for r in odb.execute(
            "SELECT k.*, p.slot AS p_slot FROM camp_clips k JOIN campaigns c ON c.id=k.campaign "
            "JOIN tiktok_posts p ON p.clip_id=-k.id AND p.agent=c.agent "
            "WHERE c.agent=? AND p.status IN ('scheduled','done') ORDER BY k.id", (a["id"],))]
    have = {r["note"] for r in db_query(a, "SELECT note FROM prepared WHERE note LIKE 'campclip:%'", strict=True)}
    n = 0
    for r in rows:
        key = f"campclip:{r['id']}"
        if key in have or (r["p_slot"] or "9") > now or not Path(r["file"]).exists():
            continue
        thumb = Path(r["file"]).with_suffix(".ig.jpg")
        if not thumb.exists():
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", str(r["file"]), "-frames:v", "1",
                            "-q:v", "3", str(thumb)], timeout=120, creationflags=0x08000000 if IS_WIN else 0)
        if not thumb.exists():
            continue
        dur = (r.get("end") or 0) - (r.get("start") or 0)
        db_write(a, "INSERT INTO prepared(video_ids, part, kind, is_new, score, file, thumb, caption, comment, dur, "
                    "status, created_at, note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 ("[]", "", "clip", 1, 330, str(r["file"]), str(thumb), r["caption"], "", dur, "ready",
                  dt.datetime.now().isoformat(timespec="seconds"), key))
        have.add(key)
        n += 1
    if n:
        log(f"{a['name']}: {n} нарезок из выпусков переданы в Instagram (после выхода в TikTok)")
    return n


def camp_sync_instagram(a: dict) -> int:
    """Нарезки, вышедшие в TikTok, передаём юмор-агенту: он выложит в Instagram те, что набрали больше просмотров.
    В его базе это обычные ролики с yt_id='camp<N>' (серии — 'camp<N>:<серия>', part='2/3')."""
    if a.get("type") != "comedy":
        return 0
    tt_agent_columns(a)
    now = dt.datetime.now().isoformat(timespec="minutes")
    with olock:
        rows = [dict(r) for r in odb.execute(
            "SELECT k.*, p.slot AS p_slot, p.views AS p_views, p.status AS p_status FROM camp_clips k "
            "JOIN campaigns c ON c.id=k.campaign JOIN tiktok_posts p ON p.clip_id=-k.id AND p.agent=c.agent "
            "WHERE c.agent=? AND p.status IN ('scheduled','done') ORDER BY k.id", (a["id"],))]
        totals = {}
        for r in odb.execute("SELECT campaign, series, MAX(part) FROM camp_clips WHERE series IS NOT NULL GROUP BY 1, 2"):
            totals[(r[0], r[1])] = r[2]
    old = db_query(a, "SELECT id, note, tt_views, file, tt_posted_at FROM clips", strict=True)
    have = {r["note"]: r for r in old if str(r["note"] or "").startswith("campclip:")}
    seen = {(r["file"], r["tt_posted_at"]) for r in old}      # метку агент мог затереть ошибкой: второй раз такой ролик не отдаём
    n = 0
    for r in rows:
        if (r["p_slot"] or "9") > now or not Path(r["file"]).exists() and f"campclip:{r['id']}" not in have:
            continue                  # ещё не вышел в TikTok
        key = f"campclip:{r['id']}"
        if key not in have:
            if (r["file"], r["p_slot"]) in seen:
                continue
            yt = f"camp{r['campaign']}" + (f":{r['series']}" if r.get("series") else "")
            part = f"{r['part']}/{totals.get((r['campaign'], r['series']), r['part'])}" if r.get("part") else ""
            db_write(a, "INSERT INTO clips(yt_id, part, file, thumb, caption, comment, tiktok_caption, dur, score, status, "
                        "created_at, note, tt_posted_at, tt_views) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (yt, part, r["file"], None, r["caption"], "", r["caption"], (r["end"] or 0) - (r["start"] or 0), 0,
                      "ready", now, key, r["p_slot"], r["p_views"]))
            n += 1
        elif r["p_views"] is not None and r["p_views"] != have[key]["tt_views"]:
            db_write(a, "UPDATE clips SET tt_views=? WHERE id=?", (r["p_views"], have[key]["id"]))
    if n:
        log(f"{a['name']}: {n} нарезок переданы на отбор в Instagram (пойдут лучшие по просмотрам TikTok)")
    return n


def tiktok_send(bot, force: int = 0, manual_fallback: bool = False) -> int:
    a = bot.a
    if not a or not bot.owner or not tiktok_on(a):
        return 0
    if tt_auto(a) and not force and not manual_fallback:
        return 0      # офис сам загружает в TikTok Studio
    t = READY_TABLE.get(a.get("type"))
    per_day = int(read_settings(SETTINGS).get("TIKTOK_PER_DAY", "2") or 0)
    today = dt.date.today().isoformat()
    with olock:
        done_ids = {r[0] for r in odb.execute("SELECT clip_id FROM tiktok_posts WHERE agent=?", (a["id"],))}
        sent_today = odb.execute("SELECT COUNT(*) FROM tiktok_posts WHERE agent=? AND sent_at>=?", (a["id"], today)).fetchone()[0]
    need = force or max(0, per_day - sent_today)
    if not need:
        return 0
    # сначала уже вышедшие в Instagram (проверены), потом готовые; самые свежие — первыми
    rows = db_query(a, f"SELECT id, file, caption, dur, status FROM {t} WHERE status IN ('ready','published','phone') "
                       "AND file IS NOT NULL ORDER BY CASE status WHEN 'published' THEN 0 ELSE 1 END, id DESC LIMIT 60")
    cands = [r for r in rows if r["id"] not in done_ids and Path(r["file"]).exists()
             and Path(r["file"]).stat().st_size < 49 * 1048576]
    cands = rulecheck.passed(a, [dict(r) for r in cands])
    sent = 0
    smart = tiktok_smart_captions(a, cands[:need])
    for i, c in enumerate(cands[:need]):
        cap = rulecheck.caption(a, c["caption"] if c.get("campaign") else (smart.get(c["id"]) or tiktok_caption(a, c["caption"])))
        when = TT_TIMES[(sent_today + i) % len(TT_TIMES)]
        try:
            vid = bot.send_video(Path(c["file"]), f"🎵 Для TikTok · лучше выложить в {when}\n⏱ {round(c['dur'] or 0)} сек")
        except Exception as e:
            log(f"бот {a['id']}: видео для TikTok не отправилось ({str(e)[:100]})")
            continue
        with olock:
            cur = odb.execute("INSERT INTO tiktok_posts(agent, clip_id, sent_at, caption) VALUES(?,?,?,?)",
                              (a["id"], c["id"], dt.datetime.now().isoformat(timespec="minutes"), cap))
            odb.commit()
            pid = cur.lastrowid
        mid = bot.say(f"🎵 <b>TikTok</b>: сохрани видео → TikTok → «+» → загрузить → вставь подпись "
                      f"(нажми на текст — скопируется). Можно запланировать на {when} в TikTok Studio.\n\n<code>{html_escape(cap)}</code>",
                      [[{"text": "✅ Выложил в TikTok", "callback_data": f"ttok:{pid}"},
                        {"text": "⏭ Пропустить", "callback_data": f"ttskip:{pid}"}]], html=True)
        with olock:
            odb.execute("UPDATE tiktok_posts SET msg_ids=? WHERE id=?", (json.dumps([vid, mid]), pid)); odb.commit()
        sent += 1
        time.sleep(1.5)
    if sent:
        log(f"{a['name']}: {sent} ролик(ов) для TikTok отправлено в бота")
    return sent


def tiktok_confirm(bot, pid: int, act: str) -> str:
    with olock:
        r = odb.execute("SELECT status FROM tiktok_posts WHERE id=? AND agent=?", (pid, bot.aid)).fetchone()
        if not r:
            return "Не нашёл этот ролик"
        if r["status"] != "sent":
            return "Уже отмечено"
        odb.execute("UPDATE tiktok_posts SET status=?, done_at=? WHERE id=?",
                    ("done" if act == "ttok" else "skipped", dt.datetime.now().isoformat(timespec="minutes"), pid))
        odb.commit()
    return "✅ Отмечено: вышел в TikTok" if act == "ttok" else "⏭ Пропустил — этот ролик в TikTok больше не пришлю"


def tiktok_mark(bot, pid: int, text: str):
    with olock:
        r = odb.execute("SELECT msg_ids FROM tiktok_posts WHERE id=?", (pid,)).fetchone()
    ids = json.loads(r["msg_ids"] or "[]") if r else []
    if len(ids) > 1 and ids[1]:
        try:
            bot.api("editMessageReplyMarkup", chat_id=bot.owner, message_id=ids[1], reply_markup={"inline_keyboard": []})
            bot.api("sendMessage", chat_id=bot.owner, text=text, reply_to_message_id=ids[1])
            return
        except Exception:
            pass
    bot.say(text)


def tiktok_stats(aid: str) -> dict:
    with olock:
        rows = odb.execute("SELECT status, COUNT(*) FROM tiktok_posts WHERE agent=? GROUP BY status", (aid,)).fetchall()
    return {r[0]: r[1] for r in rows}


def chan_of(x: dict, agent: bool = False) -> dict | None:
    """Подписчики и просмотры для карточки цеха или канала; сеть не трогает — читает собранное в фоне."""
    try:
        return (chan_stats.of_agent if agent else chan_stats.of_ws)(x) if chan_stats.O else None
    except Exception:
        return None


def html_escape(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def phone_cancel(a: dict) -> int:
    """Режим «через телефон» выключен — всё, что ушло в Telegram и не подтверждено, возвращаем агенту:
    он опубликует эти ролики сам."""
    t = READY_TABLE.get(a.get("type"))
    if not t:
        return 0
    n = 0
    for r in phone_rows(a["id"], ("sent",)):
        db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (r["clip_id"],))
        phone_set(r["id"], status="cancelled", done_at=dt.datetime.now().isoformat(timespec="minutes"))
        n += 1
    for r in db_query(a, f"SELECT id FROM {t} WHERE status='phone'"):
        db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (r["id"],))
        n += 1
    if n:
        log(f"{a['name']}: {n} ролик(ов) из Telegram вернул агенту — опубликует сам")
    return n


def phone_repair():
    """Если офис перезапустился посреди отправки, ролик мог остаться «на телефоне» без сообщения — возвращаем агенту.
    А если режим «через телефон» выключен — возвращаем агенту все неподтверждённые ролики."""
    for a in load_agents():
        t = READY_TABLE.get(a.get("type"))
        if not t:
            continue
        if not phone_mode(a):
            phone_cancel(a)
            continue
        known = {r["clip_id"] for r in phone_rows(a["id"], ("sent", "scheduled"))}
        for r in db_query(a, f"SELECT id FROM {t} WHERE status='phone'"):
            if r["id"] not in known:
                db_write(a, f"UPDATE {t} SET status='ready' WHERE id=? AND status='phone'", (r["id"],))


def start_channel_bots():
    try:
        phone_repair()
    except Exception as e:
        log(f"проверка роликов на телефоне: {e}")
    cfg = read_settings(SETTINGS)
    for a in load_agents():
        tok = cfg.get(f"TG_BOT_{a['id'].upper()}", "").strip()
        if tok and a.get("type") in READY_TABLE and a["id"] not in CHANNEL_BOTS:
            b = ChannelBot(a["id"], tok)
            b.last_batch = time.time() - 3600 + 40      # первая пачка — через ~40 сек после запуска офиса
            CHANNEL_BOTS[a["id"]] = b
            threading.Thread(target=b.loop, daemon=True).start()


def phone_info(a: dict) -> dict:
    b = CHANNEL_BOTS.get(a["id"])
    rows = phone_rows(a["id"])
    return {"mode": phone_mode(a), "bot": bool(b), "owner": bool(b and b.owner),
            "waiting": sum(1 for r in rows if r["status"] == "sent"),
            "scheduled": sum(1 for r in rows if r["status"] == "scheduled" and r["slot"] >= dt.datetime.now().isoformat(timespec="minutes")),
            "next": next((r["slot"] for r in rows if r["status"] == "scheduled"
                          and r["slot"] >= dt.datetime.now().isoformat(timespec="minutes")), None)}


# ---------------------------------------------------------------- веб-сервер

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n).decode() or "{}")
        except Exception:
            return {}

    _ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", ""}

    def _host_ok(self) -> bool:
        h = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return h in self._ALLOWED_HOSTS

    def _origin_ok(self) -> bool:
        o = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if not o:
            return True                       # родное окно офиса шлёт запрос без Origin
        try:
            host = (urllib.parse.urlparse(o).hostname or "").lower()
        except Exception:
            return False
        return host in self._ALLOWED_HOSTS

    def _guard(self, post: bool) -> bool:
        # Офис доступен только на этом ПК. Но браузер пользователя может открыть сторонний сайт,
        # который попробует обратиться к 127.0.0.1 — через подмену DNS (чужое имя в Host) или
        # отправив POST вслепую (CSRF). Отсекаем и то, и другое: чужой Host или чужой Origin — отказ.
        if not self._host_ok():
            self._json({"msg": "forbidden"}, 403)
            return False
        if post and not self._origin_ok():
            self._json({"msg": "forbidden"}, 403)
            return False
        return True

    def do_GET(self):
        if not self._guard(False):
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path in ("/logo.png", "/favicon.ico"):
            f_ = BASE / ("office_icon.png" if u.path == "/logo.png" else "office.ico")
            if f_.exists():
                body = f_.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png" if u.path == "/logo.png" else "image/x-icon")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(body)
                return
        if u.path == "/api/whoami":            # ярлык проверяет, что на порту именно этот офис
            return self._json({"base": str(BASE), "version": office_dist.version().get("version", 0)})
        if u.path == "/api/license":
            st_ = office_license.status()
            if office_license.has_private():
                st_["issued"] = office_license.issued()[-100:]
                st_["contacts"] = office_license.contacts()
                try:
                    import license_deploy
                    st_["server"] = license_deploy.info()
                except Exception as e:
                    st_["server"] = {"error": str(e)}
            return self._json(st_)
        if not license_ok():               # копия без ключа — только экран активации
            if u.path == "/i18n.js":
                return self._js(i18n.js(i18n.ui_lang()))
            if u.path.startswith("/api/"):
                return self._json({"locked": True, "msg": "офис не активирован"}, 403)
            body = (BASE / "activate.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if u.path in ("/jarvis.js", "/qrcode.js", "/ui.js", "/pcload.js"):
            return self._js((BASE / u.path[1:]).read_bytes())
        if u.path == "/ui.css":
            body = (BASE / "ui.css").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/css; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if u.path == "/api/ui":
            UI_SEEN["at"] = time.time()
            return self._json(ui_state())
        if u.path == "/admin" and not admin_panel.can():      # вкладка есть только у владельца; права всё равно проверяет сервер
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path == "/api/load":
            return self._json(pcload.view())
        if u.path == "/i18n.js":
            return self._js(i18n.js(i18n.ui_lang()))
        if u.path in ("/classic", "/index.html"):           # панель каналов — внутри студии (?embed=1)
            body = (BASE / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path in ("/3d", "/office3d.html"):            # 3D-офиса больше нет — старые закладки ведут на главную
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif u.path in ("/", "/home", "/home.html", "/studio", "/studio.html", "/admin", "/license"):
            body = (BASE / ("activate.html" if u.path == "/license" else "admin.html" if u.path == "/admin" else "studio.html" if u.path.startswith("/studio") else "home.html")).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/ai":
            self._json(AI.status())
        elif u.path == "/api/prompts":
            self._json({"prompts": [{"id": k, "name": v[0], "ask": v[1]} for k, v in VIDEO_PROMPTS.items()]})
        elif u.path == "/api/changelog":
            cl = changelog()                  # пользователю — только новое/фиксы в офисе, без «dev»-пунктов разработки
            seen = ometa("changelog_seen") or ""
            try:
                import office_license as _ol
                ct = _ol.contacts() if hasattr(_ol, "contacts") else {}
            except Exception:
                ct = {}
            self._json({"new": [e for e in cl if e.get("id", "") > seen], "all": cl[::-1][:30], "contacts": ct or {},
                        "first_run": ometa("help_seen") != "1",
                        "version": office_dist.version().get("display")})
        elif u.path == "/api/jarvis/state":
            self._json(jarvis.state())
        elif u.path == "/api/jarvis/report":
            self._json(jarvis_report(int((q.get("days") or ["7"])[0] or 7), (q.get("agent") or [""])[0]))
        elif u.path == "/api/remote":     # доступ с телефона: состояние для «Настроек»
            self._json(phone_link.state())
        elif u.path == "/api/office_opts":
            self._json({"opts": office_opts()})
        elif u.path == "/api/ws":
            self._json(studio_ws.summary())
        elif u.path == "/api/ws/items":
            self._json({"items": studio_ws.ws_items_view(q.get("ws", [""])[0]), "next": studio_ws.ws_next(q.get("ws", [""])[0])})
        elif u.path == "/api/ws/item":
            w_, i_ = q.get("ws", [""])[0], q.get("id", [""])[0]
            it_ = studio_ws.item_get(w_, i_)
            if it_:
                it_["format"] = studio_ws.fmt(studio_ws.ws_get(w_) or {}, it_)
                import ahead
                it_["nets"] = ahead.plan(studio_ws.ws_get(w_) or {}, it_)
                it_["views"] = chan_stats.clip_views(w_).get(i_) or {}
            self._json({"item": it_, "files": studio_ws.files_of(w_, i_) if it_ else []})
        elif u.path == "/api/ws/style":   # кадры эталона
            wid_, f_ = q.get("ws", [""])[0], q.get("f", [""])[0]
            fp = studio_ws.style_dir(wid_) / f_ if studio_ws.ws_get(wid_) and re.fullmatch(r"ref_\d+\.jpg", f_) else None
            if fp and fp.exists():
                return self._send_file(fp)
            self.send_error(404)
        elif u.path == "/api/ws/vt":      # пробы голосов
            wid_, f_ = q.get("ws", [""])[0], q.get("f", [""])[0]
            fp = studio_ws.vt_dir(wid_) / f"{f_}.mp3" if studio_ws.ws_get(wid_) and re.fullmatch(r"[\w\-]+", f_) else None
            if fp and fp.exists():
                return self._send_file(fp)
            self.send_error(404)
        elif u.path == "/api/ws/hero":    # картинки главного персонажа цеха
            wid_, f_, st_ = q.get("ws", [""])[0], q.get("f", [""])[0], q.get("style", [""])[0]
            if studio_ws.ws_get(wid_) and re.fullmatch(r"[\w\-. ]+", f_) and f_ in studio_ws.hero_files(wid_, st_):
                return self._send_file(studio_ws.hero_dir(wid_, st_) / f_)
            self.send_error(404)
        elif u.path == "/api/ws/learn":   # обучение ИИ: ролики, уроки, общая база
            self._json(learn.view())
        elif u.path == "/api/ws/learn_file":
            f_ = learn.file(q.get("id", [""])[0], q.get("f", [""])[0])
            if f_:
                return self._send_file(f_)
            self.send_error(404)
        elif u.path == "/api/ws/ex":      # кадр примера до создания цеха
            f_ = next((f for f in examples.frames(q.get("ex", [""])[0]) if f.name == q.get("f", [""])[0]), None)
            if f_:
                return self._send_file(f_)
            self.send_error(404)
        elif u.path == "/api/ws/banner":
            f_ = banners.file(q.get("ws", [""])[0], q.get("f", [""])[0])
            if f_:
                return self._send_file(f_)
            self.send_error(404)
        elif u.path == "/api/ws/file":
            f_ = studio_ws.file_path(q.get("ws", [""])[0], q.get("id", [""])[0], q.get("f", [""])[0])
            if f_:
                return self._send_file(f_)
            self.send_error(404)
        elif u.path == "/api/news":
            self._json({"items": news_items(),
                        "version": office_dist.version().get("display") or office_dist.ver_str(office_dist.version().get("version", 0))})
        elif u.path == "/api/dist":
            mlog = MIGRATE["log"][-15:]
            try:
                mlog += json.loads((BASE / "migrate_log.json").read_text(encoding="utf-8"))[-20:]
            except Exception:
                pass
            self._json(dict(office_dist.info(), migrate=mlog))
        elif u.path == "/api/social":
            self._json(social_state(q.get("id", [""])[0]))
        elif u.path == "/api/ws/design":
            self._json(studio_ws.design_status(q.get("job", [""])[0]))
        elif u.path == "/api/ws/workshop":
            w_ = studio_ws.ws_get(q.get("ws", [""])[0])
            self._json({"ws": w_, "bible": studio_ws.bible(w_["id"]) if w_ else "", "lessons": studio_ws.lessons(w_["id"]) if w_ else "",
                        "hero": studio_ws.hero_state(w_) if w_ else {}, "cartoon": studio_ws._is_cartoon(w_) if w_ else False,
                        "style": studio_ws.style_preset_of(w_)["id"] if w_ else "",
                        "lack": sklad.lack(w_) if w_ else [], "payout": payouts.view(w_) if w_ else {}, "best": besttime.view(w_) if w_ else {},
                        "ideas": studio_ws.ideas(w_["id"]) if w_ else [],
                        "tt": login_status("tiktok", w_["id"])[1] if w_ else "",
                        "tt_ok": login_status("tiktok", w_["id"])[0] if w_ else False,
                        "ig": IG_LOGIN_MSG.get("ws:" + w_["id"], "") if w_ else "",
                        "ig_own": bool(ws_ig_sessionid(w_["id"])) if w_ else False,
                        "yt": login_status("youtube", w_["id"])[1] if w_ else "",
                        "yt_ok": login_status("youtube", w_["id"])[0] if w_ else False})
        elif u.path == "/api/state":
            self._json({"agents": [dict(state_of(a), phone=phone_info(a), chan=chan_of(a, True)) for a in load_agents()], "tasks": tasks_list(),
                        "time": f"{dt.datetime.now():%H:%M:%S}", "bot": bool(read_settings(SETTINGS).get("TG_BOT_TOKEN")),
                        "bot_owner": bool(ometa("tg_owner")),
                        "windows": read_settings(SETTINGS).get("AGENT_WINDOWS", "hidden"),
                        "roles": [dict(id=r["id"], name=r["name"], title=r["title"], dept=r.get("dept", ""), color=r.get("color", 0),
                                       level=1 + int((r.get("xp", 0) / 3) ** 0.6), busy=staff_busy(f"role:{r['id']}"),
                                       last=STAFF.get(f"role:{r['id']}", {}).get("last", "")) for r in roles_load()],
                        "staff": {k: {"busy": staff_busy(k), "last": STAFF.get(k, {}).get("last", "")}
                                  for k in STAFF_KEYS},
                        "ws": [dict(w_, chan=chan_of(w_)) for w_ in studio_ws.state_lite()],
                        "net": {"off": NET["off"], "since": NET["since"], "stopped": NET["stopped"]},
                        "ver": int((BASE / "index.html").stat().st_mtime), "reload": RELOAD, "work": WORK["n"],
                        "learners": [{"id": r["id"], "name": r["name"], "group": r["group"], "life": r["life"]}
                                     for r in builtin_roles()],
                        "xp": {k: STAFF.get(k, {}).get("level", 1 + int((int(ometa(f"xp:{k}") or 0) / 5) ** 0.6))
                               for k in STAFF_KEYS}})
        elif u.path == "/api/staff":
            key = q.get("key", [""])[0]
            st = STAFF.get(key, {})
            self._json({"key": key, "last": st.get("last", ""), "reports": st.get("reports", []),
                        "issues": st.get("issues", []), "notes": st.get("notes", []),
                        "proposals": st.get("proposals", []), "text": st.get("text", ""),
                        "level": st.get("level", 1), "xp": st.get("xp", int(ometa(f"xp:{key}") or 0)),
                        "niches": list(NICHES.keys()),
                        "autorestart": read_settings(SETTINGS).get("AUTORESTART_AGENTS", "1") == "1"})
        elif u.path == "/api/role":
            a = agent_by_id(q.get("agent", [""])[0])
            self._json(role_view(a, q.get("role", [""])[0]) if a else {})
        elif u.path == "/api/brain":
            hist = json.loads(MEETINGS.read_text(encoding="utf-8")) if MEETINGS.exists() else []
            self._json({"found": ai_ok(), "busy": MEETING["running"], "last": STAFF.get("brain", {}).get("last", ""),
                        "meetings": hist[:5], "knowledge": knowledge()[-6000:],
                        "meeting_at": read_settings(SETTINGS).get("BRAIN_MEETING_AT", "10:00")})
        elif u.path == "/api/youtube":
            return self._json(youtube_info(q.get("agent", ["rehab"])[0]))
        elif u.path == "/api/youtube/long/file":
            aid_, bid_ = q.get("agent", ["rehab"])[0], q.get("id", [""])[0]
            kind_ = q.get("f", ["thumb"])[0]
            w_ = long_dir(aid_) / bid_
            f_ = (w_ / "video.mp4" if kind_ == "video" else w_ / f"frame_{kind_[-1]}.jpg"
                  if re.fullmatch(r"frame[1-4]", kind_) else
                  (w_ / "thumb_own.jpg" if (w_ / "thumb_own.jpg").exists() else w_ / "thumb.jpg"))
            if re.fullmatch(r"\w+", aid_) and re.fullmatch(r"\d{8}_\d{4}", bid_) and f_.exists():
                return self._send_file(f_)
            self.send_error(404)
            return
        elif u.path == "/api/instagram":
            aid = q.get("agent", [""])[0]
            a = agent_by_id(aid)
            if a:
                self._json(ig_status(a))
            else:
                self._json({"agents": [ig_status(x) for x in load_agents() if x.get("instagram") is not None]})
            return
        elif u.path == "/api/tiktok":
            out = {"installed": tt_ready(), "installing": TT_STATE["installing"], "msg": TT_STATE["msg"], "busy": TT_STATE["busy"], "agents": []}
            for a in load_agents():
                if a.get("type") not in READY_TABLE:
                    continue
                with olock:
                    rows = [dict(x) for x in odb.execute("SELECT clip_id, status, slot, sent_at, note, caption, views FROM tiktok_posts "
                                                         "WHERE agent=? ORDER BY id DESC LIMIT 12", (a["id"],))]
                out["agents"].append({"id": a["id"], "name": a["name"], "on": tiktok_on(a), "logged": tt_logged(a["id"]),
                                      "rules": rulecheck.view(a),
                                      "auto": tt_auto(a), "mode": read_settings(SETTINGS).get(f"TIKTOK_MODE_{a['id'].upper()}", "auto"),
                                      "login": TT_STATE["login"].get(a["id"], ""), "stats": tiktok_stats(a["id"]),
                                      "pause": TT_STATE["pause_until"].get(a["id"], 0) > time.time(), "live": bool(TT_STATE["live"].get(a["id"])),
                                      "next": [x.isoformat(timespec="minutes") for x in tt_slots(a)[:4]], "posts": rows})
            self._json(out)
        elif u.path == "/api/campaigns":
            ag = (q.get("agent") or [""])[0]
            user = read_settings(SETTINGS).get(f"TIKTOK_USER_{ag.upper()}", "")
            with olock:
                ws = [dict(r) for r in odb.execute("SELECT id, url, checked FROM watch_channels WHERE agent=? AND active=1", (ag,))]
            self._json(dict(clipq.view(agent_by_id(ag)), user=user, watch=ws))
        elif u.path == "/api/marketing":
            with olock:
                plan = [dict(x) for x in odb.execute("SELECT id, author, data, status, created FROM studio_plan ORDER BY id DESC LIMIT 30")]
            for x in plan:
                x["title"] = json.loads(x.pop("data")).get("title", "")
            self._json({"history": json.loads(MKT_FILE.read_text(encoding="utf-8")) if MKT_FILE.exists() else [],
                        "plan": plan, "schedule": [{"day": d, "id": i} for d, i, _ in MARKETING]})
        elif u.path == "/api/studio/pixabay_test":
            hits = pixabay_search(q.get("q", ["funny cat"])[0])
            self._json({"hits": len(hits), "error": PIXABAY["last_error"], "key": bool(pixabay_key())})
        elif u.path == "/api/studio":
            self._json({"jobs": STUDIO, "remotion": remotion_info(),
                        "voice": studio_voice_info(), "pixabay": bool(pixabay_key()),
                        "channels": [{"id": a["id"], "name": a["name"]} for a in load_agents() if a.get("type") == "comedy"]})
        elif u.path == "/api/roles":
            rid = q.get("id", [""])[0]
            if rid:
                r = role_any(rid) or {}
                self._json(dict(r, knowledge=role_knowledge(r)[-8000:] if r else "",
                                busy=staff_busy(f"role:{rid}"), last=STAFF.get(f"role:{rid}", {}).get("last", ""),
                                workdirs=["workspace", "office"] + [a["id"] for a in load_agents()]))
            else:
                self._json({"roles": roles_load()})
        elif u.path == "/api/jobs":
            self._json({"jobs": sorted(JOBS.values(), key=lambda j: j["id"], reverse=True)[:20]})
        elif u.path == "/api/job":
            jid = q.get("id", [""])[0]
            self._json({"job": JOBS.get(jid), "output": job_output(jid)})
        elif u.path == "/api/log":
            a = agent_by_id(q.get("agent", [""])[0])
            self._json({"lines": tail(apath(a, a.get("log", "")))[-200:] if a else []})
        elif u.path == "/api/prepared":
            a = agent_by_id(q.get("agent", [""])[0])
            self._json(videos_all(a, min(500, int((q.get("limit") or ["60"])[0] or 60))) if a else {"items": [], "total": 0, "ready": 0})
        elif u.path == "/api/channels":
            a = agent_by_id(q.get("agent", [""])[0])
            self._json({"items": channels_status(a) if a and a.get("type") == "rehab" else [], "ok": bool(a and a.get("type") == "rehab")})
        elif u.path == "/api/settings":
            a = agent_by_id(q.get("agent", [""])[0])
            self._json({"items": settings_view(a) if a else []})
        elif u.path == "/video":
            a = agent_by_id(q.get("agent", [""])[0])
            f = (video_thumb if q.get("thumb") else prepared_file)(a, q.get("name", [""])[0]) if a else None
            if not f:
                return self._json({"error": "нет файла"}, 404)
            self._send_file(f)
        else:
            self._json({"error": "не найдено"}, 404)

    def _send_file(self, f: Path):
        size = f.stat().st_size
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a or 0)
            end = int(b) if b else min(size - 1, start + 4 * 1048576)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", mimetypes.guess_type(f.name)[0] or "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(f, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(262144, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionError, BrokenPipeError):
                    break
                left -= len(chunk)

    def _js(self, body: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self._guard(True):
            return
        u = urllib.parse.urlparse(self.path)
        if u.path.startswith("/api/license/"):
            r_ = license_api(u.path, self._body())
            return self._json(r_ if r_ is not None else {"msg": "?"})
        if u.path == "/api/ui_lang":
            lang_ = "uk" if self._body().get("lang") == "uk" else "ru"
            settings_set_office("UI_LANG", lang_)
            log(f"язык офиса: {'украинский' if lang_ == 'uk' else 'русский'}")
            return self._json({"ok": True, "lang": lang_})
        if not license_ok():
            return self._json({"locked": True, "msg": "офис не активирован"}, 403)
        if u.path.startswith("/api/admin/"):
            return self._json(admin_panel.call(u.path[11:], self._body()))
        if u.path == "/api/jarvis/listen":      # фраза с микрофона (WAV) → текст
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= 8_000_000:
                self.close_connection = True
                return self._json({"ok": False, "msg": "Слишком длинная запись"}, 400)
            return self._json(jarvis.listen(self.rfile.read(n)))
        if u.path == "/api/ws/style_upload":    # эталон качества цеха (видео или картинка) — потоком
            q = urllib.parse.parse_qs(u.query)
            n = int(self.headers.get("Content-Length") or 0)
            wid_ = q.get("ws", [""])[0]
            ext = Path(q.get("name", ["ref.mp4"])[0]).suffix.lower()
            if not studio_ws.ws_get(wid_) or n <= 0 or n > 1_500_000_000 or ext not in (".mp4", ".mov", ".webm", ".mkv", ".png", ".jpg", ".jpeg", ".webp"):
                self.close_connection = True
                return self._json({"ok": False, "msg": "Нужно видео (mp4/mov) или картинка до 1,5 ГБ"}, 400)
            d_ = studio_ws.style_dir(wid_)
            d_.mkdir(parents=True, exist_ok=True)
            dst = d_ / f"src_{int(time.time())}{ext}"
            left = n
            with open(dst, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(1048576, left))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            if left:
                dst.unlink(missing_ok=True)
                self.close_connection = True
                return self._json({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            threading.Thread(target=studio_ws.style_ref_process, args=(wid_, dst), daemon=True).start()
            return self._json({"ok": True, "msg": "Эталон загружен — арт-директор разбирает стиль (пара минут)"})
        if u.path == "/api/ws/ex_upload":       # пример «хочу похоже»: скриншот или ролик — потоком
            q = urllib.parse.parse_qs(u.query)
            n = int(self.headers.get("Content-Length") or 0)
            dst = examples.dst(q.get("ex", [""])[0], q.get("name", [""])[0]) if 0 < n <= 500_000_000 else None
            if not dst:
                self.close_connection = True
                return self._json({"ok": False, "msg": "Нужен скриншот (png, jpg, webp) или видео (mp4, mov) до 500 МБ"}, 400)
            left = n
            with open(dst, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(1048576, left))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            if left:
                dst.unlink(missing_ok=True)
                self.close_connection = True
                return self._json({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json(examples.uploaded(q.get("ex", [""])[0], dst))
        if u.path == "/api/ws/learn_upload":    # ролик, на котором учится агент, — потоком
            q = urllib.parse.parse_qs(u.query)
            n = int(self.headers.get("Content-Length") or 0)
            big = q.get("mine", [""])[0] == "1"        # исходник для монтажа: запись стрима весит гигабайты
            dst = learn.upload_path(q.get("name", [""])[0]) if 0 < n <= (6_000_000_000 if big else 700_000_000) else None
            if not dst:
                self.close_connection = True
                return self._json({"ok": False, "msg": "Нужно видео (mp4, mov, webm, mkv) до 6 ГБ" if big else "Нужно видео (mp4, mov, webm, mkv) до 700 МБ"}, 400)
            left = n
            with open(dst, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(1048576, left))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            if left:
                dst.unlink(missing_ok=True)
                self.close_connection = True
                return self._json({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json({"ok": True, "file": dst.name})
        if u.path == "/api/ws/banner_upload":   # картинка или видео баннера — потоком
            q = urllib.parse.parse_qs(u.query)
            n = int(self.headers.get("Content-Length") or 0)
            wid_, bid_ = q.get("ws", [""])[0], q.get("id", [""])[0]
            dst = banners.upload_path(wid_, bid_, q.get("name", [""])[0]) if 0 < n <= 500_000_000 else None
            if not dst:
                self.close_connection = True
                return self._json({"ok": False, "msg": "Нужна картинка (png, jpg, webp) или видео (mp4, mov, webm, gif) до 500 МБ"}, 400)
            left = n
            with open(dst, "wb") as fh:
                while left > 0:
                    chunk = self.rfile.read(min(1048576, left))
                    if not chunk:
                        break
                    fh.write(chunk)
                    left -= len(chunk)
            if left:
                dst.unlink(missing_ok=True)
                self.close_connection = True
                return self._json({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json({"ok": True, "msg": banners.uploaded(wid_, bid_, dst)})
        if u.path == "/api/ws/upload":          # своё видео в цех: тело запроса — сам файл (потоком, без JSON)
            q = urllib.parse.parse_qs(u.query)
            n = int(self.headers.get("Content-Length") or 0)
            dst = studio_ws.item_upload_path(q.get("ws", [""])[0], q.get("id", [""])[0], q.get("name", ["file.bin"])[0])
            if not dst or n <= 0:
                self.close_connection = True      # тело не читали — соединение дальше не используем
                return self._json({"ok": False, "msg": "Некуда сохранить файл (ролик удалён?)"}, 400)
            left = n
            try:
                with open(dst, "wb") as fh:
                    while left > 0:
                        chunk = self.rfile.read(min(1048576, left))
                        if not chunk:
                            break
                        fh.write(chunk)
                        left -= len(chunk)
            except OSError as e:
                self.close_connection = True
                dst.unlink(missing_ok=True)
                return self._json({"ok": False, "msg": f"Не удалось записать на диск: {e}"}, 500)
            if left:                              # обрыв посреди файла — огрызок не оставляем, браузер повторит
                dst.unlink(missing_ok=True)
                self.close_connection = True
                return self._json({"ok": False, "msg": "Загрузка оборвалась"}, 400)
            return self._json({"ok": True, "name": dst.name, "size": n})
        b = self._body()
        a = agent_by_id(b.get("agent", "")) if b.get("agent") else None
        if u.path == "/api/news/read":
            office_dist.news_read(b.get("id"))
            if b.get("id"):
                return self._json({"ok": True})
            wf = BASE / "whatsnew.json"
            if wf.exists():
                wn = json.loads(wf.read_text(encoding="utf-8"))
                wn["shown"] = True
                wf.write_text(json.dumps(wn, ensure_ascii=False), encoding="utf-8")
            return self._json({"ok": True})
        if u.path.startswith("/api/remote/"):
            return self._json(phone_link.post(u.path[12:], b))
        if u.path == "/api/load":
            msg_ = pcload.put(b)
            return self._json({"msg": msg_, "view": pcload.view()})
        if u.path == "/api/office_opts":
            return self._json({"msg": office_opt_set(str(b.get("key", "")), b.get("value")), "opts": office_opts()})
        if u.path.startswith("/api/ws/"):
            return self._json(ws_post(u.path[8:], b))
        if u.path == "/api/action" and a:
            act = b.get("action")
            if act == "start":
                return self._json({"msg": start_agent(a)})
            if act == "stop":
                return self._json({"msg": stop_agent(a)})
            if act == "restart":
                return self._json({"msg": restart_agent(a)})
            if act == "command":
                job = run_job(a, b.get("command", ""))
                return self._json(job if "error" in job else {"job": job, "msg": f"{a['name']}: «{job['name']}» выполняется…"})
        if u.path == "/api/prepared/delete" and a:
            f = prepared_file(a, b.get("name", ""))
            if not f:
                return self._json({"msg": "Файл не найден"})
            try:
                f.unlink()
                log(f"{a['name']}: удалён готовый ролик {f.name}")
                return self._json({"msg": f"Удалён {f.name} — агент не опубликует его и подготовит замену"})
            except OSError as e:
                return self._json({"msg": f"Не удалось удалить (открыт в плеере?): {e}"})
        if u.path == "/api/prepared/caption" and a:
            return self._json({"msg": caption_save(a, b.get("name", ""), b.get("caption", ""))})
        if u.path == "/api/prepared/publish" and a:
            return self._json({"msg": publish_now(a, b.get("name", ""))})
        if u.path == "/api/channels" and a and a.get("type") == "rehab":
            return self._json({"msg": channels_change(a, b.get("action", ""), b.get("value", ""))})
        if u.path == "/api/settings" and a:
            return self._json({"msg": settings_update(a, b.get("key", ""), b.get("value", ""))})
        if u.path == "/api/tasks/answer":
            return self._json({"msg": task_answer(int(b.get("id") or 0), b.get("answer", ""))})
        if u.path == "/api/tasks":
            if b.get("title"):
                return self._json({"id": task_add(b["title"], b.get("agent_name", ""))})
            if b.get("id"):
                task_set(int(b["id"]), b.get("status", "done"))
                return self._json({"ok": True})
        if u.path == "/api/brain/meeting":
            if not ai_ok():
                return self._json({"msg": "ИИ не подключён — подключи его в «Настройки → Подключение ИИ»"})
            if MEETING["running"]:
                return self._json({"msg": "Совещание уже идёт"})
            bg(brain_meeting)
            return self._json({"msg": "Совещание началось — займёт 1–3 минуты"})
        if u.path == "/api/brain/caption" and a:
            try:
                return self._json({"caption": brain_caption(a, b.get("name", ""), b.get("caption", ""))})
            except Exception as e:
                return self._json({"msg": f"Не получилось: {str(e)[:200]}"})
        if u.path == "/api/studio/make":
            old = next((j for j in STUDIO if j["id"] == b.get("retry") and j.get("data")), None)
            if old:
                bg(studio_job, old["agent_id"], "", "", BOT.get("bot"), old["data"])
                return self._json({"msg": "🔁 Повторяю сборку по тому же сценарию"})
            if not ai_ok():
                return self._json({"msg": "ИИ не подключён — подключи его в «Настройки → Подключение ИИ»"})
            bg(studio_job, b.get("agent", ""), b.get("topic", ""), b.get("script", ""), BOT.get("bot"))
            return self._json({"msg": "🎬 Видеостудия взялась за ролик — 3–10 минут"})
        if u.path == "/api/phone/send":
            b2 = CHANNEL_BOTS.get(b.get("agent", ""))
            if not b2:
                return self._json({"msg": "У канала нет бота — впиши токен в settings.txt офиса (TG_BOT_" + b.get("agent", "").upper() + "=…)"})
            if not b2.owner:
                return self._json({"msg": "Бот ещё не привязан — открой его в Telegram и нажми Start"})
            bg(b2.send_batch, True)
            return self._json({"msg": "📱 Отправляю ролики в Telegram…"})
        if u.path == "/api/phone/mode":
            a2 = agent_by_id(b.get("agent", ""))
            if not a2:
                return self._json({"msg": "нет такого агента"})
            b2 = CHANNEL_BOTS.get(a2["id"])
            if b2:
                return self._json({"msg": b2.set_mode(bool(b.get("on")))})
            settings_update(a2, "MANUAL_PUBLISH", "1" if b.get("on") else "0")
            if agent_pids(a2):
                restart_agent(a2)
            return self._json({"msg": "Режим переключён, агент перезапущен"})
        if u.path == "/api/instagram/login":
            # логин/пароль пишутся только в settings.txt на этом ПК (шифрованно) и в журнал не попадают
            return self._json({"msg": ig_login(b.get("agent", ""), b.get("username", ""), b.get("password", ""),
                                                b.get("sessionid", ""))})
        if u.path == "/api/tiktok/install":
            bg(tiktok_install)
            return self._json({"msg": "Ставлю загрузчик TikTok (~100 МБ, несколько минут)"})
        if u.path == "/api/youtube/login":
            a = agent_by_id(b.get("agent", ""))
            if a:
                return self._json({"msg": social_login("youtube", a["id"], youtube_login)})
            return self._json({"msg": "Открываю окно Chrome — войди в Google и открой YouTube Studio канала, потом закрой окно"})
        if u.path == "/api/youtube/verify":
            a = agent_by_id(b.get("agent", ""))
            if a:
                bg(youtube_login, a["id"], "https://www.youtube.com/verify")
            return self._json({"msg": "Открываю окно Chrome с проверкой канала по телефону — подтверди и закрой окно"
                               + (" (сначала дождусь, пока закончится текущая загрузка)" if TT_LOCK.locked() else "")})
        if u.path == "/api/youtube/run":
            a = agent_by_id(b.get("agent", ""))
            if a:
                bg(youtube_auto_plan, a)
            return self._json({"msg": "Загружаю в YouTube на свободные времена…"})
        if u.path == "/api/youtube/long/build":
            a = agent_by_id(b.get("agent", ""))
            if not a:
                return self._json({"msg": "нет агента"})
            if LONG["busy"]:
                return self._json({"msg": "Ролик уже собирается"})
            bg(long_build, a)
            return self._json({"msg": "Собираю длинный ролик: скачать, смонтировать, название и обложка — 30–90 минут"})
        if u.path == "/api/youtube/long/cover":
            a = agent_by_id(b.get("agent", ""))
            bid = str(b.get("id", ""))
            w = long_dir(a["id"]) / bid if a and re.fullmatch(r"\d{8}_\d{4}", bid) else None
            if not w or not (w / "meta.json").exists():
                return self._json({"msg": "Ролик не найден"})
            try:
                raw = base64.b64decode(str(b.get("data", "")).split(",", 1)[-1])
            except Exception:
                return self._json({"msg": "Не смог прочитать картинку"})
            if len(raw) < 1000 or len(raw) > 25 * 1048576:
                return self._json({"msg": "Картинка пустая или слишком большая"})
            return self._json({"msg": long_set_cover(a, bid, raw)})
        if u.path == "/api/youtube/long/publish":
            a = agent_by_id(b.get("agent", ""))
            if a:
                bg(long_publish, a, str(b.get("id", "")), str(b.get("when", "")))
            t_ = read_settings(SETTINGS).get("YT_LONG_TIME", "").strip()
            return self._json({"msg": "Загружаю длинный ролик в YouTube" + (f" — выйдет в {t_}" if t_ else " — выйдет сразу")})
        if u.path == "/api/youtube/set":
            a = agent_by_id(b.get("agent", ""))
            if a and "on" in b:
                settings_set_office(f"YT_{a['id'].upper()}", "1" if b["on"] else "0")
            return self._json({"msg": "сохранено"})
        if u.path == "/api/tiktok/login":
            a = agent_by_id(b.get("agent", ""))
            return self._json({"msg": social_login("tiktok", a["id"], tiktok_login) if a else "Канал не найден"})
        if u.path == "/api/tiktok/run":
            a = agent_by_id(b.get("agent", ""))
            if not a or not tt_auto(a):
                return self._json({"msg": "Нужно установить загрузчик и войти в TikTok"})
            TT_STATE["pause_until"][a["id"]] = 0
            TT_STATE["fails"][a["id"]] = 0
            TT_STATE["live"][a["id"]] = False
            ometa(f"tt_live:{a['id']}", "0")
            ometa(f"tt_pause:{a['id']}", "0")
            busy = TT_LOCK.locked()
            bg(tiktok_auto_plan, a, CHANNEL_BOTS.get(a["id"]))
            return self._json({"msg": "Сейчас загружаются ролики другого канала — этот канал пойдёт следующим" if busy
                               else "Загружаю ролики в TikTok Studio на ближайшие часы"})
        if u.path == "/api/campaign/start":
            a = agent_by_id(b.get("agent", ""))
            if not a or not b.get("url"):
                return self._json({"msg": "Нужна ссылка на видео YouTube"})
            if not re.match(r"^https?://(www\.|m\.)?(youtube\.com/(watch\?|shorts/|live/)|youtu\.be/)", b["url"].strip()):
                return self._json({"msg": "Нужна ссылка на одно видео YouTube (youtube.com/watch?v=… или youtu.be/…). Ссылку на канал добавляй в «Слежу за каналами»"})
            if not ai_ok():
                return self._json({"msg": "Для выбора моментов нужен Claude Code на ПК — войди в него (claude → /login)"})
            _rules0, _tags0 = agent_camp_defaults(a["id"])
            tags = b.get("tags", "").strip() or _tags0
            if "#" not in tags:
                tags = " ".join("#" + t.lstrip("#") for t in tags.split())
            cid = campaign_add(a["id"], b["url"].strip(), b.get("name") or "auto",
                               b.get("rules", "").strip() or _rules0, tags, b.get("mention", "").strip() or "auto",
                               int(b.get("count") or 12), b.get("ends", ""))
            bg(clipq.meta, cid)
            if CAMP["running"]:       # уже режется другое видео — это встанет в очередь и начнётся следом
                return self._json({"msg": "Добавил в очередь: начну, как только закончу текущую нарезку"})
            clipq.kick()
            return self._json({"msg": "Начал: скачиваю видео и выбираю моменты — это 20–60 минут"})
        if u.path == "/api/watch/add":
            a = agent_by_id(b.get("agent", ""))
            url = (b.get("url") or "").strip()
            if not a or not re.match(r"^https?://(www\.|m\.)?youtube\.com/(@|channel/|c/|user/)", url):
                return self._json({"msg": "Нужна ссылка на канал YouTube (youtube.com/@…)"})
            return self._json({"msg": watch_add(a["id"], url)})
        if u.path == "/api/watch/del":
            with olock:
                odb.execute("UPDATE watch_channels SET active=0 WHERE id=?", (int(b.get("id") or 0),))
                odb.commit()
            return self._json({"msg": "Больше не слежу за этим каналом"})
        if u.path == "/api/campaign/act":       # отмена, количество, приоритет, ещё клипы — всё из галереи нарезок
            return self._json(clipq.act(b))
        if u.path in ("/api/campaign/more", "/api/campaign/retry"):      # кнопки старой панели
            return self._json(clipq.act(dict(b, op=u.path.rsplit("/", 1)[1])))
        if u.path == "/api/tiktok/stats":
            a = agent_by_id(b.get("agent", ""))
            if not a or not tt_auto(a):
                return self._json({"msg": "Нужно установить загрузчик и войти в TikTok"})
            bg(tiktok_collect_stats, a)
            return self._json({"msg": "Смотрю просмотры в TikTok — через пару минут появятся в списке"})
        if u.path == "/api/tiktok/reset":
            a = agent_by_id(b.get("agent", ""))
            if not a:
                return self._json({"msg": "?"})
            with olock:
                n = odb.execute("DELETE FROM tiktok_posts WHERE agent=?", (a["id"],)).rowcount
                odb.commit()
            TT_STATE["fails"][a["id"]] = 0
            TT_STATE["live"][a["id"]] = False                          # снова пробуем отложенную публикацию
            ometa(f"tt_live:{a['id']}", "0")
            TT_STATE["pause_until"][a["id"]] = time.time() + 1800     # полчаса тишины, пока удаляешь старое
            ometa(f"tt_pause:{a['id']}", str(int(TT_STATE["pause_until"][a["id"]])))
            log(f"{a['name']}: TikTok — история очищена ({n}), начну заново через 30 минут")
            return self._json({"msg": f"Очистил историю TikTok ({n}). Загрузки начнутся заново через 30 минут или по «Загрузить сейчас»"})
        if u.path == "/api/rules/allow":
            a = agent_by_id(b.get("agent", ""))
            return self._json({"msg": rulecheck.allow(a, int(b.get("id") or 0)) if a else "?"})
        if u.path == "/api/tiktok/set":
            a = agent_by_id(b.get("agent", ""))
            if not a:
                return self._json({"msg": "?"})
            for k, v in (("on", f"TIKTOK_{a['id'].upper()}"), ("mode", f"TIKTOK_MODE_{a['id'].upper()}")):
                if k in b:
                    settings_set_office(v, ("1" if b[k] else "0") if k == "on" else str(b[k]))
            return self._json({"msg": "Сохранено"})
        if u.path == "/api/marketing/run":
            if not ai_ok():
                return self._json({"msg": "ИИ не подключён — подключи его в «Настройки → Подключение ИИ»"})
            bg(marketing_run, b.get("id", ""), BOT.get("bot"))
            return self._json({"msg": "Планёрка началась — результат появится в окне сотрудника и на доске задач"})
        if u.path == "/api/remotion/install":
            if not remotion():
                return self._json({"msg": f"Нет студии Remotion в {remotion_dir()}"})
            return self._json({"msg": studio_ws.tool_install("remotion")})
        if u.path == "/api/remotion/set":
            a2 = agent_by_id(b.get("agent", ""))
            if not a2:
                return self._json({"msg": "нет такого агента"})
            if "on" in b:
                settings_update(a2, "RENDERER", "remotion" if b["on"] else "ffmpeg")
            if b.get("style") in ("pop", "karaoke", "box"):
                settings_update(a2, "CAPTION_STYLE", b["style"])
            if agent_pids(a2):
                restart_agent(a2)
            return self._json({"msg": f"{a2['name']}: сохранено, агент перезапущен"})
        if u.path == "/api/studio/voice":
            return self._json({"msg": studio_ws.tool_install("voice")})
        if u.path == "/api/roles/hire":
            if not ai_ok():
                return self._json({"msg": "ИИ не подключён — подключи его в «Настройки → Подключение ИИ»"})
            req = (b.get("request") or "").strip()
            if len(req) < 3:
                return self._json({"msg": "Опиши, кто нужен"})
            bg(role_hire, req)
            return self._json({"msg": "HR ищет сотрудника — через 1–2 минуты он появится в офисе и сразу пойдёт на обучение"})
        if u.path == "/api/roles/train":
            bg(role_train, b.get("id", ""), b.get("topic", ""))
            return self._json({"msg": "Отправлен на обучение — займёт несколько минут"})
        if u.path == "/api/roles/update":
            roles = roles_load()
            for x in roles:
                if x["id"] == b.get("id"):
                    for k in ("instructions", "allow_bash", "web", "workdir"):
                        if k in b:
                            x[k] = b[k]
            roles_save(roles)
            return self._json({"msg": "Сохранено"})
        if u.path == "/api/roles/fire":
            roles_save([x for x in roles_load() if x["id"] != b.get("id")])
            return self._json({"msg": "Сотрудник уволен (его конспекты остались в brain\\roles)"})
        if u.path == "/api/tasks/assign":
            task_update(int(b.get("id", 0)), agent=b.get("agent", ""))
            return self._json({"ok": True})
        if u.path == "/api/office/restart":
            log("перезапуск офиса из браузера")
            respawn()
            return self._json({"msg": "Офис перезапускается — страница обновится через несколько секунд"})
        if u.path == "/api/tasks/run":
            t = task_get(int(b.get("id", 0)))
            if not t or not t.get("agent"):
                return self._json({"msg": "У задачи не выбран агент — выбери, для кого она"})
            if not ai_ok():
                return self._json({"msg": "ИИ не подключён — подключи его в «Настройки → Подключение ИИ»"})
            if role_any(t["agent"]):
                bg(run_role_task, t["id"], BOT.get("bot"))
                return self._json({"msg": f"👤 {role_any(t['agent'])['name']}: задача принята, займёт несколько минут"})
            bg(run_dev_task, t["id"], BOT.get("bot"))
            return self._json({"msg": "🤖 Программист взял задачу — займёт несколько минут"})
        if u.path == "/api/tasks/undo":
            t = task_get(int(b.get("id", 0)))
            a = (target_for(t["agent"]) or ({"folder": str(role_workdir(role_by(t["agent"])))} if role_by(t["agent"]) else None)) if t else None
            if not t or not a or not t.get("backup") or not Path(t["backup"]).exists():
                return self._json({"msg": "Нечего откатывать"})
            restore_backup(a, Path(t["backup"]))
            task_update(t["id"], result=(t.get("result") or "") + "\n\n↩ Изменения откачены.")
            return self._json({"msg": "Откатил. Перезапусти агента, чтобы вернулась прежняя версия."})
        if u.path == "/api/brain/idea_task":
            return self._json({"id": task_add(b.get("title", "")[:300], b.get("for", ""))})
        if u.path == "/api/staff/run":
            what = b.get("what")
            if what == "director":
                return self._json({"msg": "Сводка готова", "text": director_report()})
            if what == "deputy":
                return self._json({"msg": "Итоги готовы", "text": deputy_report()})
            if what in ("manager", "accountant", "lawyer", "secretary", "cleaner"):
                {"manager": manager_check, "accountant": accountant, "lawyer": lawyer, "secretary": secretary_text,
                 "cleaner": cleaner}[what]()
                return self._json({"msg": "Готово"})
            if what in ("qa", "opt") and a:
                (qa_check if what == "qa" else optimize)(a)
                return self._json({"msg": "Готово"})
            if what == "apply" and a:
                return self._json({"msg": settings_update(a, b.get("key", ""), b.get("value", ""))})
            if what == "autorestart":
                settings_set_office("AUTORESTART_AGENTS", "1" if b.get("on") else "0")
                return self._json({"msg": "Охранник " + ("на посту" if b.get("on") else "отдыхает")})
            if what == "hire":
                return self._json({"msg": hire_clone(b.get("name", ""), b.get("id", ""), b.get("niche", ""),
                                                     b.get("queries", ""), b.get("channel", ""))})
        if u.path == "/api/windows":
            mode = b.get("mode", "hidden")
            if mode in ("hidden", "minimized", "normal"):
                settings_set_office("AGENT_WINDOWS", mode)
                return self._json({"msg": "Сохранено — применится при следующем запуске/перезапуске агента"})
        if u.path.startswith("/api/ai/"):
            op_, eid_ = u.path[8:], str(b.get("id", ""))
            if op_ == "install":
                return self._json({"msg": AI.install(eid_)})
            if op_ == "login":
                return self._json({"msg": AI.login(eid_)})
            if op_ == "logout":
                return self._json({"msg": AI.logout(eid_)})
            if op_ == "uninstall":
                return self._json({"msg": AI.uninstall(eid_)})
            if op_ == "key":
                msg = AI.set_key(eid_, str(b.get("key", "")))
                if msg == "ok":
                    AI.STATE["msg"][eid_] = "⏳ проверяю ключ…"
                    bg(AI.test, eid_, BASE / "data" / "ai_test")
                    return self._json({"msg": "Ключ сохранён на этом ПК. Проверяю…"})
                return self._json({"msg": msg})
            if op_ == "test":
                AI.STATE["msg"][eid_ or "api"] = "⏳ проверяю (до минуты)…"
                bg(AI.test, eid_ or "api", BASE / "data" / "ai_test")
                return self._json({"msg": "Проверяю…"})
            if op_ == "use":
                if eid_ not in AI.ENGINES or not AI.exe_of(eid_):
                    return self._json({"msg": "Сначала установи и проверь этот ИИ"})
                settings_set_office("AI_ENGINE", eid_)
                log(f"🧠 основной ИИ офиса: {AI.ENGINES[eid_]['name']}")
                return self._json({"msg": f"Основной ИИ офиса — {AI.ENGINES[eid_]['name']}"})
            if op_ == "model":
                eid_ = str(b.get("id", ""))
                m_ = str(b.get("model", "")).strip()
                if eid_ not in AI.ENGINES:
                    return self._json({"msg": "Не знаю такой ИИ"})
                if not re.fullmatch(r"[A-Za-z0-9._:/\-]*", m_):
                    return self._json({"msg": "Модель: только латиница, цифры и . _ : / -"})
                settings_set_office(f"AI_MODEL_{eid_}", m_)
                return self._json({"msg": f"Модель: {m_ or 'по умолчанию'}"})
            if op_ == "team":                    # кто из подключённых ИИ что делает
                import ai_team
                return self._json(ai_team.put(str(b.get("role", "")), str(b.get("engine", ""))))
            if op_ == "effort":
                e_ = str(b.get("effort", ""))
                if e_ not in AI.EFFORTS:
                    return self._json({"msg": "Не знаю такой уровень"})
                settings_set_office("AI_EFFORT", e_)
                return self._json({"msg": f"Качество работы ИИ: {AI.EFFORTS[e_].lower()}"})
            if op_ == "text":
                settings_set_office("AI_TEXT", "api" if b.get("mode") == "api" else "agent")
                return self._json({"msg": "Сохранено"})
            if op_ == "api":
                prov_ = str(b.get("provider", ""))
                if prov_ not in AI.API_PROVIDERS:
                    return self._json({"msg": "Выбери провайдера"})
                settings_set_office("AI_API_PROVIDER", prov_)
                settings_set_office("AI_API_BASE", str(b.get("base", "")).strip() or AI.API_PROVIDERS[prov_]["base"])
                m_api = str(b.get("model", "")).strip() or AI.API_PROVIDERS[prov_]["model"]
                if not re.fullmatch(r"[A-Za-z0-9._:/\-]+", m_api):
                    return self._json({"msg": "Модель: только латиница, цифры и . _ : / -"})
                settings_set_office("AI_API_MODEL", m_api)
                settings_set_office(f"AI_API_MODEL_{prov_}", m_api)
                if str(b.get("key", "")).strip():
                    settings_set_office("AI_API_KEY", str(b["key"]).strip())      # шифруется (DPAPI)
                    settings_set_office(f"AI_API_KEY_{prov_}", str(b["key"]).strip())   # ключ этого провайдера — для цепочки
                if not read_settings(SETTINGS).get("AI_TEXT"):
                    settings_set_office("AI_TEXT", "api")                          # экономия токенов: тексты сразу через бесплатный API
                AI.STATE["msg"]["api"] = "⏳ проверяю ключ…"
                bg(AI.test, "api", BASE / "data" / "ai_test")
                return self._json({"msg": "Сохранено (ключ зашифрован). Проверяю…"})
            return self._json({"msg": "?"})
        if u.path == "/api/prompt":
            kind, topic = str(b.get("kind", "")), str(b.get("topic", ""))
            if kind not in VIDEO_PROMPTS:
                return self._json({"error": "неизвестный промпт"})
            try:
                return self._json({"text": run_video_prompt(kind, topic)})
            except Exception as e:
                return self._json({"error": str(e)[:300]})
        if u.path == "/api/changelog/seen":
            if b.get("id"):
                ometa("changelog_seen", str(b["id"])[:40])
            if b.get("help"):
                ometa("help_seen", "1")
            return self._json({"ok": True})
        if u.path == "/api/open_url":          # только ссылки поддержки — открыть в обычном браузере
            url_ = str(b.get("url", ""))
            if re.match(r"^https://(t\.me|telegram\.me|discord\.com|discord\.gg)/[\w@/+\-.]+$", url_) or re.match(r"^mailto:[\w.+\-]+@[\w.\-]+$", url_):
                webbrowser.open(url_)
                return self._json({"ok": True})
            return self._json({"ok": False, "msg": "Эту ссылку не открываю"})
        if u.path == "/api/jarvis/ask":
            return self._json(jarvis.ask(b.get("text", ""), b.get("history"), b.get("page", "")))
        if u.path == "/api/jarvis/voice":
            v_ = str(b.get("voice", ""))
            if v_ not in [x[0] for x in jarvis.VOICES]:
                return self._json({"ok": False})
            settings_set_office("JARVIS_VOICE", v_)
            return self._json({"ok": True})
        if u.path == "/api/jarvis/lang":
            v_ = str(b.get("lang", ""))
            if v_ in jarvis.LANGS:
                settings_set_office("JARVIS_LANG", v_)
            return self._json({"ok": v_ in jarvis.LANGS})
        if u.path == "/api/jarvis/job":
            return self._json(jarvis.job(str(b.get("id", ""))))
        if u.path == "/api/jarvis/say":
            mp3 = jarvis.speak(b.get("text", ""), str(b.get("lang", "")))
            if not mp3:                        # нет интернета или голоса — страница прочитает голосом Windows
                return self._json({"ok": False})
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3)))
            self.end_headers()
            self.wfile.write(mp3)
            return
        if u.path == "/api/shutdown":
            log("выключаю офис по кнопке — останавливаю агентов, загрузки, цеха и их браузеры")
            threading.Thread(target=office_shutdown, daemon=True).start()
            return self._json({"msg": "Офис выключается"})
        if u.path == "/api/agents/add":
            agents = load_agents()
            aid = re.sub(r"[^a-z0-9_]", "", (b.get("id") or "").lower()) or f"agent{len(agents) + 1}"
            if any(x["id"] == aid for x in agents):
                return self._json({"msg": "Агент с таким id уже есть"})
            folder, script = (b.get("folder") or "").strip(), (b.get("script") or "").strip()
            if not folder or not script:
                return self._json({"msg": "Нужны папка и скрипт"})
            agents.append({"id": aid, "name": b.get("name") or aid, "type": b.get("type") or "custom",
                           "folder": folder, "script": script,
                           "args": [x for x in (b.get("args") or "").split() if x],
                           "log": b.get("log") or r"data\agent.log", "db": b.get("db") or r"data\state.db",
                           "instagram": b.get("instagram") or "", "color": b.get("color") or "#e17055",
                           "commands": {}})
            save_agents(agents)
            log(f"нанят агент {aid}")
            return self._json({"msg": f"Агент «{b.get('name') or aid}» добавлен в офис"})
        self._json({"error": "неизвестный запрос"}, 400)


# ---------------------------------------------------------------- сотрудники офиса
# Директор (утренний отчёт), HR (найм новых агентов), Охранник (поднимает упавших агентов),
# и в каждом отделе — Оптимизатор (что улучшить по цифрам) и Контролёр качества (проверка готовых роликов).

STAFF: dict[str, dict] = {}
WORK = {"n": 0, "lock": threading.Lock()}   # сколько долгих дел идёт прямо сейчас (обновление ждёт их окончания)


def bg(fn, *args):
    """Запускает долгое дело в фоне и считает его — офис не перезапустится посреди работы."""
    def run():
        with WORK["lock"]:
            WORK["n"] += 1
        try:
            fn(*args)
        finally:
            with WORK["lock"]:
                WORK["n"] -= 1
    threading.Thread(target=run, daemon=True).start()
STAFF_KEYS = ("director", "deputy", "manager", "accountant", "lawyer", "hr", "secretary", "guard", "cleaner", "brain", "studio")
NICHES = {
    "Животные": "коты приколы|собаки смешно|смешные животные|котики|питомцы приколы|попугай смешно|животные фейлы",
    "Авто-приколы": "авто приколы|смешно на дороге|водители приколы|автомобильные фейлы|гаражные приколы|приколы с машинами",
    "Дети": "смешные дети|дети приколы|малыши смешно|дети говорят|детские фейлы",
    "Пранки": "пранк|розыгрыш|пранк над другом|скрытая камера|прикол над",
    "Спорт и фейлы": "фейлы|неудачи смешно|спорт приколы|фейлы недели|смешные падения",
}


def staff_set(key: str, msg: str, busy_sec: int = 90, **extra):
    st = STAFF.setdefault(key, {"reports": []})
    xp = int(ometa(f"xp:{key}") or 0) + 1          # опыт копится между запусками офиса
    ometa(f"xp:{key}", xp)
    st["xp"], st["level"] = xp, 1 + int((xp / 5) ** 0.6)
    st["busy_until"] = time.time() + busy_sec
    st["last"] = msg
    st["reports"] = ([f"{dt.datetime.now():%d.%m %H:%M} {msg}"] + st["reports"])[:30]
    st.update(extra)


def staff_busy(key: str) -> bool:
    return STAFF.get(key, {}).get("busy_until", 0) > time.time()


AGENT_HOLD: set = set()        # агенты, которых охранник временно не поднимает (например, Telegram занят сборкой)


# ======================================================================= нет интернета — агенты на паузе
NET = {"off": False, "since": 0.0, "stopped": [], "bad": 0, "good": 0}


def net_online() -> bool:
    for url in ("http://www.msftconnecttest.com/connecttest.txt", "https://www.google.com/generate_204", "https://1.1.1.1"):
        try:
            urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ai-office"}), timeout=6).read(64)
            return True
        except Exception:
            continue
    return False


def net_watch():
    """Интернет пропал (2 проверки подряд, ~1 мин) — останавливаю работающих агентов и ставлю цеха на паузу.
    Появился (2 проверки подряд) — запускаю ровно тех, кто работал. Сам офис не выключается — иначе некому включить агентов обратно."""
    time.sleep(60)
    while True:
        try:
            if read_settings(SETTINGS).get("NET_WATCH", "1") == "1":
                ok = net_online()
                NET["good"], NET["bad"] = (NET["good"] + 1, 0) if ok else (0, NET["bad"] + 1)
                if not NET["off"] and NET["bad"] >= 2:
                    NET.update(off=True, since=time.time())
                    stopped = []
                    for a in load_agents():
                        if agent_pids(a):
                            stop_agent(a, keep_want=True)
                            stopped.append(a["id"])
                    NET["stopped"] = stopped
                    ometa("net_stopped", ",".join(stopped))
                    studio_ws.OFFLINE = True
                    log(f"нет интернета — агенты на паузе ({', '.join(stopped) or 'никто не работал'}), цеха ждут")
                    staff_set("guard", "Пропал интернет — поставил агентов и цеха на паузу. Включу сам, когда сеть вернётся", 600)
                elif NET["off"] and NET["good"] >= 2:
                    mins = int((time.time() - NET["since"]) / 60)
                    NET["off"] = False
                    studio_ws.OFFLINE = False
                    ids = NET["stopped"] or [x for x in (ometa("net_stopped") or "").split(",") if x]
                    msgs = [start_agent(a) for a in load_agents() if a["id"] in ids and ometa(f"want:{a['id']}") != "0"]
                    NET["stopped"] = []
                    ometa("net_stopped", "")
                    log(f"интернет вернулся (не было {mins} мин) — " + ("; ".join(msgs) or "агентов включать не нужно"))
                    staff_set("guard", f"Интернет вернулся — агенты и цеха снова работают (сети не было {mins} мин)", 300)
                    bot = BOT.get("bot")
                    if bot:
                        try:
                            bot.send(f"🌐 Интернета не было {mins} мин — агенты были на паузе. Сеть вернулась, всё снова работает.")
                        except Exception:
                            pass
            else:
                if NET["off"]:
                    NET["off"] = False
                    studio_ws.OFFLINE = False
        except Exception as e:
            log(f"проверка интернета: {e}")
        time.sleep(30)


def kill_office_procs() -> int:
    """Все процессы, запущенные из папки офиса и папок агентов (агенты, загрузчики, цеха, их браузеры) — кроме самого офиса."""
    if not IS_WIN:
        return 0
    roots = {str(BASE).lower()}
    try:
        for a in load_agents():
            if a.get("folder"):
                roots.add(str(Path(a["folder"]).resolve()).lower())
    except Exception:
        pass
    ps = ("Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)`t$($_.ExecutablePath) $($_.CommandLine)\" }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=60, creationflags=0x08000000).stdout
    except Exception as e:
        log(f"выключение: не смог получить список процессов ({e})")
        return 0
    me, n = os.getpid(), 0
    rows, parent = [], {}
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0].strip()), int(parts[1].strip() or 0)
        except ValueError:
            continue
        parent[pid] = ppid
        rows.append((pid, parts[2]))
    mine, p_ = set(), me                     # сам офис и цепочка его «родителей» — не трогаем (иначе офис выключит себя раньше времени)
    while p_ and p_ not in mine:
        mine.add(p_)
        p_ = parent.get(p_, 0)
    for pid, cmd in rows:
        c = cmd.lower()
        if not c.strip() or pid in mine or "launcher.pyw" in c or "cloudflared" in c or "app_window" in c or "\\data\\window" in c or not any(r in c for r in roots):
            continue
        pcload.kill_tree(pid)                    # вместе с детьми (ffmpeg, claude, браузер), но без окна и значка
        n += 1
    return n


def _kill_tray(windows: bool = False):
    """Закрыть значок офиса у часов (отдельный процесс launcher.pyw --tray). kill_office_procs его намеренно пропускает."""
    if not IS_WIN:
        return
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*launcher.pyw*' -and "
          "$_.CommandLine -like '*--tray*' } | ForEach-Object { $_.ProcessId }")
    if windows:
        try:                # окно закрывает сам офис — сторож у часов не должен открывать его снова
            f_ = BASE / "runtime" / "window.json"
            f_.write_text(json.dumps({**json.loads(f_.read_text(encoding="utf-8")), "state": "closed"}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    if windows:             # выключение: закрываем окно офиса (launcher.pyw + его WebView2); значок остаётся — через него и с телефона офис включают
        ps = ("Get-CimInstance Win32_Process | Where-Object { ($_.CommandLine -like '*launcher.pyw*' -and $_.CommandLine -notlike '*--tray*') -or "
              "$_.CommandLine -like '*app_window*' } | ForEach-Object { $_.ProcessId }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30, creationflags=0x08000000).stdout
        for line in out.splitlines():
            pid = line.strip()
            if pid.isdigit():
                subprocess.run(["taskkill", "/PID", pid, "/F"], capture_output=True, creationflags=0x08000000)     # без /T: его «дети» — офис и значок
    except Exception as e:
        log(f"выключение значка: {e}")


def office_shutdown():
    """Кнопка 🔌 / значок у часов: выключить всё — агенты, загрузки TikTok/YouTube, задания цехов, браузеры — и сам офис.
    Агенты запомнены как «работали» — при следующем открытии ярлыком они включатся снова."""
    try:                       # выключение по кнопке — значок у часов не будет поднимать офис заново
        STOP_FLAG.parent.mkdir(exist_ok=True)
        STOP_FLAG.write_text(dt.datetime.now().isoformat(timespec="seconds"), encoding="utf-8")
    except Exception:
        pass
    try:
        for a in load_agents():
            if agent_pids(a):
                ometa(f"want:{a['id']}", "1")
        studio_ws.OFFLINE = True               # новые этапы цехов не начинаем
        n = kill_office_procs()
        time.sleep(1)
        n += kill_office_procs()               # то, что успело запуститься, пока закрывали первое (повторы загрузок, ffmpeg)
        log(f"офис выключен: остановлено процессов — {n}")
        _kill_tray(windows=True)               # значок у часов и окно офиса — отдельные процессы, закрываем в самом конце
    except Exception as e:
        log(f"выключение: {e}")
    finally:
        threading.Timer(0.5, lambda: os._exit(0)).start()


def jarvis_report(days: int = 7, agent: str = "") -> dict:
    """Сводка для голосового помощника Джарвис: агенты, ролики и просмотры по площадкам, цеха, задачи."""
    days = max(1, min(int(days or 7), 90))
    since = (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="minutes")
    out = {"period_days": days, "now": dt.datetime.now().isoformat(timespec="minutes"), "agents": []}
    for a in load_agents():
        if agent and agent.lower() not in (a["id"].lower(), a["name"].lower()):
            continue
        r = {"id": a["id"], "name": a["name"], "running": bool(agent_pids(a)), "instagram": a.get("instagram", "")}
        try:
            fol = db_query(a, "SELECT key, value FROM meta WHERE key IN ('followers','growth_followers')")
            r["followers"] = {x["key"]: x["value"] for x in fol}
        except Exception:
            pass
        try:
            ig = db_query(a, "SELECT code, plays, likes, taken_at FROM ig_stats WHERE taken_at>=? ORDER BY plays DESC", (since,))
            r["instagram_reels"] = {"count": len(ig), "views": sum(int(x["plays"] or 0) for x in ig),
                                    "likes": sum(int(x["likes"] or 0) for x in ig),
                                    "top": [dict(x, url=f"https://www.instagram.com/reel/{x['code']}/") for x in ig[:8]]}
        except Exception:
            r["instagram_reels"] = None
        with olock:
            tt = [dict(x) for x in odb.execute(
                "SELECT caption, status, slot, sent_at, done_at, views, likes, stats_at, tt_id FROM tiktok_posts "
                "WHERE agent=? AND COALESCE(done_at, sent_at, slot, '')>=? ORDER BY id DESC", (a["id"], since))]
        for x in tt:
            x["caption"] = (x.get("caption") or "")[:90]
        done = [x for x in tt if x["status"] == "done"]
        r["tiktok"] = {"posted": len(done), "scheduled": sum(1 for x in tt if x["status"] == "scheduled"),
                       "failed_or_waiting": sum(1 for x in tt if x["status"] not in ("done", "scheduled")),
                       "views": sum(int(x["views"] or 0) for x in done), "likes": sum(int(x["likes"] or 0) for x in done),
                       "top": sorted(done, key=lambda x: -(x["views"] or 0))[:8],
                       "stats_updated": max((x["stats_at"] or "" for x in done), default=""),
                       "followers": (int(ometa(f"tt_fol:{a['id']}")) if ometa(f"tt_fol:{a['id']}") else None),
                       "followers_at": ometa(f"tt_fol_at:{a['id']}")}
        try:
            yi = youtube_info(a["id"])
            r["youtube"] = {"on": yi.get("on"), "counts": yi.get("stats"),
                            "subs": (yi.get("logged") or {}).get("subs"), "subs_at": (yi.get("logged") or {}).get("at"),
                            "recent": [{k: p.get(k) for k in ("status", "slot", "title", "video_id")} for p in yi.get("posts", [])[:8]],
                            "note": "просмотры YouTube офис пока не собирает — только что и когда опубликовано"}
        except Exception:
            r["youtube"] = None
        out["agents"].append(r)
    try:
        out["workshops"] = studio_ws.state_lite()
    except Exception:
        out["workshops"] = []
    try:
        out["tasks_open"] = [{"id": t["id"], "title": t["title"][:120], "status": t.get("status")} for t in tasks_list()
                             if t.get("status") not in ("done",)][:15]
    except Exception:
        out["tasks_open"] = []
    out["internet"] = "нет — агенты на паузе" if NET["off"] else "есть"
    return out


def guard_check(bot=None):
    """Охранник: агент должен работать (его запускали), а процесса нет — перезапускаю. Не больше 3 раз в час."""
    if read_settings(SETTINGS).get("AUTORESTART_AGENTS", "1") != "1" or NET["off"]:
        return
    for a in load_agents():
        if ometa(f"want:{a['id']}") != "1" or a["id"] in AGENT_HOLD or agent_held(a) or agent_pids(a):
            continue
        hist = [float(x) for x in (ometa(f"restarts:{a['id']}") or "").split(",") if x]
        hist = [t for t in hist if time.time() - t < 3600]
        if len(hist) >= 3:
            if ometa(f"guard_gave_up:{a['id']}") != "1":
                ometa(f"guard_gave_up:{a['id']}", "1")
                staff_set("guard", f"{a['name']} падает снова и снова — больше не поднимаю, нужна твоя помощь", 120)
                if bot:
                    bot.send(f"🛡 {a['name']} упал 3 раза за час — перестал перезапускать. Открой офис → 📜 Журнал.")
            continue
        ometa(f"guard_gave_up:{a['id']}", "0")
        msg = start_agent(a)
        hist.append(time.time())
        ometa(f"restarts:{a['id']}", ",".join(str(int(t)) for t in hist))
        staff_set("guard", f"{a['name']} остановился — перезапустил", 120)
        if bot:
            bot.send(f"🛡 {a['name']} остановился — Охранник перезапустил его. {msg}")


MAT_RE = re.compile(r"\b\w*\*\w*\b|х[уy]й|п[иi]зд|еба|бля", re.I)


def qa_check(a: dict):
    """Контролёр качества: смотрит готовые ролики до публикации и пишет замечания."""
    issues = []
    items = prepared_list(a)
    seen = {}
    for v in items:
        cap = (v.get("caption") or "").strip()
        first = cap.split("\n")[0] if cap else ""
        probs = []
        if not cap:
            probs.append("нет подписи")
        if MAT_RE.search(cap):
            probs.append("мат в подписи — Instagram может урезать показы")
        if re.search(r"https?://|t\.me/", cap):
            probs.append("ссылка в подписи — Instagram её не любит")
        if v.get("dur") is not None and v["dur"] and v["dur"] < 6:
            probs.append(f"слишком короткий ({v['dur']} сек)")
        if v.get("size_mb", 1) < 0.3:
            probs.append("подозрительно маленький файл — возможно, битый")
        if first and len(first.strip(" 😂🤣💀🔥😅🙈👀😭")) < 3:
            probs.append("пустая первая строка подписи")
        if first and first in seen:
            probs.append(f"такая же первая строка, как у {seen[first]}")
        seen.setdefault(first, v["name"])
        if probs:
            issues.append({"name": v["name"], "problems": probs})
    staff_set(f"qa:{a['id']}", f"проверил {len(items)} готовых роликов — замечаний: {len(issues)}", 60, issues=issues)


def _median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


def optimize(a: dict):
    """Оптимизатор: по статистике Instagram ищет, что работает, и предлагает поменять настройки."""
    t = a.get("type")
    rows = []
    if t == "comedy":
        rows = db_query(a, "SELECT g.plays, g.taken_at, c.dur, g.kind FROM ig_stats g JOIN clips c ON c.ig_pk=g.pk "
                           "WHERE g.taken_at IS NOT NULL")
    elif t == "rehab":
        rows = db_query(a, "SELECT g.plays, g.taken_at, p.dur, p.kind FROM ig_stats g JOIN prepared p ON p.ig_code=g.code "
                           "WHERE g.taken_at IS NOT NULL")
    rows = [r for r in rows if r["taken_at"] and r["taken_at"][:16] <= (dt.datetime.now() - dt.timedelta(hours=12)).isoformat()[:16]]
    notes, proposals = [], []
    need = 12
    if len(rows) < need:
        staff_set(f"opt:{a['id']}", f"мало данных: {len(rows)} постов со статистикой, для выводов нужно {need}", 60,
                  notes=[f"Пока рано делать выводы — постов со статистикой {len(rows)} из {need}. Вернусь позже."],
                  proposals=[])
        return
    allm = _median([r["plays"] for r in rows])
    notes.append(f"Постов в разборе: {len(rows)}, медиана просмотров {allm}.")

    def hour(r):
        try:
            return int(r["taken_at"][11:13])
        except Exception:
            return -1
    buckets = {"утро 5–11": (5, 11), "день 11–17": (11, 17), "вечер 17–21": (17, 21), "ночь 21–5": (21, 29)}
    bm = {}
    for name, (x, y) in buckets.items():
        ps = [r["plays"] for r in rows if x <= (hour(r) + (24 if 0 <= hour(r) < 5 else 0)) < y]
        if len(ps) >= 3:
            bm[name] = _median(ps)
    if bm:
        best = max(bm, key=bm.get)
        worst = min(bm, key=bm.get)
        notes.append("Время: " + ", ".join(f"{k} — {v}" for k, v in bm.items()))
        if bm[worst] and bm[best] >= 2 * bm[worst]:
            notes.append(f"→ «{best}» заходит в {bm[best] / max(1, bm[worst]):.1f} раза лучше, чем «{worst}». "
                         f"Имеет смысл чаще публиковать в {best.split()[0]}.")
    lb = {}
    for name, (x, y) in {"до 20 сек": (0, 20), "20–40 сек": (20, 40), "40–60 сек": (40, 60), "60+ сек": (60, 999)}.items():
        ps = [r["plays"] for r in rows if r["dur"] is not None and x <= r["dur"] < y]
        if len(ps) >= 3:
            lb[name] = _median(ps)
    if lb:
        notes.append("Длина: " + ", ".join(f"{k} — {v}" for k, v in lb.items()))
    cur = read_settings(apath(a, "settings.txt"))
    if t == "rehab":
        rnd = [r["plays"] for r in rows if r["kind"] == "round"]
        reg = [r["plays"] for r in rows if r["kind"] != "round"]
        if len(rnd) >= 5 and len(reg) >= 5:
            notes.append(f"Кружки — медиана {_median(rnd)}, обычные видео — {_median(reg)}.")
            cur_r = int(cur.get("ROUND_POSTS_PER_DAY", "3") or 3)
            if _median(rnd) * 3 < _median(reg) and cur_r > 2:
                proposals.append({"key": "ROUND_POSTS_PER_DAY", "value": str(max(2, cur_r - 2)),
                                  "why": f"кружки набирают в {_median(reg) / max(1, _median(rnd)):.0f} раз меньше обычных видео"})
            elif _median(rnd) >= _median(reg) and cur_r < 8:
                proposals.append({"key": "ROUND_POSTS_PER_DAY", "value": str(min(8, cur_r + 2)),
                                  "why": "кружки заходят не хуже обычных видео — можно выпускать больше"})
    if t == "comedy":
        kinds = {}
        for r in rows:
            kinds.setdefault(r["kind"] or "?", []).append(r["plays"])
        if "карусель" in kinds and "reels" in kinds and len(kinds["карусель"]) >= 3 and len(kinds["reels"]) >= 3:
            if _median(kinds["карусель"]) * 2 < _median(kinds["reels"]) and cur.get("CAROUSEL_EVERY", "0") != "0":
                proposals.append({"key": "CAROUSEL_EVERY", "value": "0", "why": "карусели набирают вдвое меньше Reels"})
        good = int(cur.get("PACE_GOOD_VIEWS", "60") or 60)
        if allm > good * 2:
            proposals.append({"key": "PACE_GOOD_VIEWS", "value": str(int(allm * 1.2)),
                              "why": f"обычный ролик уже набирает {allm} — порог «зашёл» стоит поднять"})
        daily = int(cur.get("DAILY_MAX", "10") or 10)
        if allm >= 300 and daily < 14:
            proposals.append({"key": "DAILY_MAX", "value": str(daily + 2),
                              "why": f"медиана {allm} просмотров — аудитория принимает, можно выпускать больше"})
    staff_set(f"opt:{a['id']}", f"разобрал {len(rows)} постов — предложений: {len(proposals)}", 90,
              notes=notes, proposals=proposals)


def director_report() -> str:
    """Директор: короткая сводка по всем отделам."""
    out = [f"🏢 Сводка ИИ-офиса — {dt.date.today():%d.%m.%Y}"]
    for a in load_agents():
        st = state_of(a)
        s = st["stats"]
        out.append(f"\n{a['name']}: {'работает' if st['running'] else '⚠️ остановлен'}")
        if s.get("posts_total") is not None:
            out.append(f"  постов всего {s['posts_total']}, сегодня {s['today']}, готово впрок {s['ready']}, в очереди {s['queue']}")
        qa = STAFF.get(f"qa:{a['id']}", {}).get("issues", [])
        if qa:
            out.append(f"  🔍 Контролёр: замечаний к готовым роликам — {len(qa)}")
        pr = STAFF.get(f"opt:{a['id']}", {}).get("proposals", [])
        if pr:
            out.append(f"  📈 Оптимизатор предлагает: " + "; ".join(f"{p['key']}={p['value']} ({p['why']})" for p in pr))
        for e in st["errors"][-1:]:
            out.append(f"  ⚠️ {e[:150]}")
    todo = [t for t in tasks_list() if t["status"] != "done"]
    if todo:
        out.append(f"\n📋 Открытых задач: {len(todo)} — " + "; ".join(t["title"][:40] for t in todo[:5]))
    text = "\n".join(out)
    staff_set("director", "подготовил сводку", 60, text=text)
    return text


def hire_clone(name: str, aid: str, niche: str, queries: str, channel_name: str) -> str:
    """HR: «нанимает» нового агента — копия юмор-агента под другую нишу, со своей папкой и настройками."""
    import shutil
    src = next((x for x in load_agents() if x.get("type") == "comedy"), None)
    if not src and (BASE / "templates" / "comedy" / "comedy.py").exists():      # чистый офис: шаблон из поставки
        src = {"folder": str(BASE / "templates" / "comedy"), "commands": DEFAULT_AGENTS[1]["commands"]}
    if not src:
        return "Нет юмор-агента, с которого можно сделать копию"
    aid = re.sub(r"[^a-z0-9_]", "", aid.lower())
    if not aid or any(x["id"] == aid for x in load_agents()):
        return "Нужен уникальный id латиницей"
    srcdir = Path(src["folder"])
    dst = BASE / "agents" / aid
    if dst.exists():
        return f"Папка {dst} уже есть"
    dst.mkdir(parents=True)
    for f in srcdir.iterdir():
        if f.is_file() and (f.suffix.lower() in (".py", ".pyc", ".onnx", ".bat", ".txt", ".jpg", ".png")) and f.name != "settings.txt":
            shutil.copy2(f, dst / f.name)
    base = (srcdir / "settings.txt").read_text(encoding="utf-8-sig", errors="replace")
    keep = []
    for line in base.splitlines():
        k = line.split("=", 1)[0].strip()
        if k in ("IG_USERNAME", "IG_PASSWORD", "IG_SESSIONID", "TG_API_ID", "TG_API_HASH", "TG_PHONE"):
            line = f"{k}="
        elif k == "SEARCH_QUERIES":
            line = f"SEARCH_QUERIES={queries or NICHES.get(niche, '')}"
        elif k == "CHANNEL_NAME":
            line = f"CHANNEL_NAME={channel_name or name}"
        keep.append(line)
    txt = "\n".join(keep)
    if "SEARCH_QUERIES=" not in txt:
        txt += f"\nSEARCH_QUERIES={queries or NICHES.get(niche, '')}"
    (dst / "settings.txt").write_text(txt + "\n", encoding="utf-8")
    agents = load_agents()
    agents.append({"id": aid, "name": name, "type": "comedy", "folder": str(dst), "script": "comedy.py", "args": [],
                   "log": r"data\comedy.log", "db": r"data\state.db", "instagram": "", "color": "#e17055",
                   "python": python_for(src), "commands": dict(src.get("commands", {}),
                                                                **{"Первый вход в Instagram": ["--login"]})})
    save_agents(agents)
    staff_set("hr", f"нанял «{name}» ({niche or 'своя ниша'}) → {dst}", 120)
    return (f"Агент «{name}» нанят: папка {dst}. Дальше: впиши логин/пароль нового Instagram в {dst}\\settings.txt "
            f"(IG_USERNAME, IG_PASSWORD), затем ⚡ Команда → «Первый вход в Instagram», потом ▶ Запустить. "
            f"Свои заставки (начало и концовка подборок, слайды карусели) закажи у сотрудников офиса — "
            f"например, задача «сделай заставки для канала {name}»; пока их нет, агент ставит простую карточку с названием канала.")


def manager_check():
    """Менеджер по работе агентов: следит, чтобы конвейер не вставал (запас, очередь, зависания, тишина)."""
    issues = []
    for a in load_agents():
        st = state_of(a)
        s = st["stats"]
        if not st["running"]:
            issues.append(f"{a['name']}: остановлен")
            continue
        if s.get("ready") == 0 and s.get("queue") == 0:
            issues.append(f"{a['name']}: нет ни готовых роликов, ни очереди — нечего публиковать")
        elif s.get("ready") is not None and s["ready"] <= 1:
            issues.append(f"{a['name']}: запас почти кончился ({s['ready']})")
        t, _ = parse_ts(next((l for l in reversed(tail(apath(a, a.get('log', '')))) if TS_RE.match(l)), ""))
        if t and (dt.datetime.now() - t).total_seconds() > 45 * 60:
            issues.append(f"{a['name']}: молчит {int((dt.datetime.now() - t).total_seconds() // 60)} мин — возможно, завис")
        lp = s.get("last_post")
        if lp and 9 <= dt.datetime.now().hour <= 23 and s.get("ready"):
            hrs = (dt.datetime.now() - dt.datetime.fromisoformat(lp["at"])).total_seconds() / 3600
            if hrs > 4:
                issues.append(f"{a['name']}: {hrs:.0f} ч без публикаций, хотя готово {s['ready']} — проверь окна и лимиты")
    staff_set("manager", "всё идёт по плану" if not issues else f"замечаний: {len(issues)}", 45, issues=issues)
    return issues


def _dir_size(p: Path) -> int:
    total = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def accountant():
    """Бухгалтер: считает публикации, просмотры, подписчиков и место на диске."""
    lines = []
    week = (dt.datetime.now() - dt.timedelta(days=7)).isoformat(timespec="minutes")
    for a in load_agents():
        t = READY_TABLE.get(a.get("type"))
        posts7 = db_query(a, f"SELECT COUNT(*) AS n FROM {t} WHERE status='published' AND published_at>=?", (week,)) if t else []
        views = db_query(a, "SELECT SUM(plays) AS v, COUNT(*) AS n FROM ig_stats WHERE taken_at>=?", (week,))
        fol = db_query(a, "SELECT value FROM meta WHERE key IN ('followers','growth_followers')")
        size = _dir_size(Path(a["folder"]) / "data") / 1048576 if Path(a["folder"]).exists() else 0
        lines.append(f"{a['name']}: за 7 дней постов {posts7[0]['n'] if posts7 else '—'}, "
                     f"просмотров {(views[0]['v'] or 0) if views else '—'}"
                     + (f", подписчиков {fol[0]['value']}" if fol and fol[0]['value'] not in (None, 'None') else "")
                     + f"; папка data занимает {size:,.0f} МБ".replace(",", " "))
    try:
        import shutil
        free = shutil.disk_usage(Path(load_agents()[0]["folder"]).anchor or "/").free / 1073741824
        lines.append(f"Свободно на диске: {free:.0f} ГБ" + (" ⚠️ мало!" if free < 10 else ""))
    except Exception:
        pass
    lines.append("Расходы: 0 € — всё работает на бесплатных сервисах и твоём ПК.")
    staff_set("accountant", "посчитал неделю", 45, notes=lines)
    return lines


def lawyer():
    """Юрист: следит за лицензиями и подписями — чтобы не прилетели страйки."""
    issues = []
    for a in load_agents():
        if a.get("type") == "comedy":
            rows = db_query(a, "SELECT c.file, c.caption, c.note, s.license, s.channel, s.title FROM clips c "
                               "LEFT JOIN sources s ON s.yt_id=c.yt_id WHERE c.status='ready'")
            for r in rows:
                name = Path(r["file"] or "").name
                if r["note"] in ("own", "compilation"):
                    continue
                if r["license"] and r["license"] != "creativeCommon":
                    issues.append(f"{a['name']} · {name}: у исходника нет свободной лицензии — публиковать нельзя")
                if "Автор" not in (r["caption"] or "") and "🎬" not in (r["caption"] or ""):
                    issues.append(f"{a['name']} · {name}: нет указания автора — лицензия CC BY требует его")
                if re.search(r"tiktok|тикток|@\w{3,}", (r["title"] or "") + " " + (r["caption"] or ""), re.I):
                    issues.append(f"{a['name']} · {name}: в названии/подписи чужой ник или TikTok — похоже на перезалив")
        elif a.get("type") == "rehab":
            rows = db_query(a, "SELECT file, caption FROM prepared WHERE status='ready'")
            for r in rows:
                if re.search(r"промокод|реклам|https?://|t\.me/", r["caption"] or "", re.I):
                    issues.append(f"{a['name']} · {Path(r['file'] or '').name}: реклама или ссылка в подписи")
    staff_set("lawyer", "нарушений нет" if not issues else f"нашёл рисков: {len(issues)}", 45, issues=issues)
    return issues


def cleaner():
    """Уборщик: убирает только временные файлы агентов (data\\work старше 2 дней, data\\ready старше 7 дней).
    Готовые ролики, библиотеку, TikTok-папку, базы и настройки не трогает."""
    freed, count = 0, 0
    for a in load_agents():
        for sub, days in (("work", 2), ("ready", 7)):
            d = Path(a["folder"]) / "data" / sub
            if not d.exists():
                continue
            for f in d.rglob("*"):
                try:
                    # обложки роликов из очереди (c_*.jpg) не трогаем — без них ролик не опубликовать
                    if sub == "work" and f.suffix.lower() == ".jpg" and f.name.startswith("c_"):
                        continue
                    if f.is_file() and time.time() - f.stat().st_mtime > days * 86400:
                        freed += f.stat().st_size
                        f.unlink()
                        count += 1
                except OSError:
                    pass
    msg = f"убрал {count} временных файлов, освободил {freed / 1048576:.0f} МБ" if count else "чисто, убирать нечего"
    staff_set("cleaner", msg, 40)
    return msg


def deputy_report() -> str:
    """Зам директора: итоги дня вечером и готовность на завтра."""
    out = [f"🌙 Итоги дня — {dt.date.today():%d.%m.%Y}"]
    for a in load_agents():
        s = stats_for(a)
        best = db_query(a, "SELECT code, plays FROM ig_stats WHERE taken_at>=? ORDER BY plays DESC LIMIT 1",
                        (dt.date.today().isoformat(),))
        out.append(f"\n{a['name']}: вышло {s.get('today')}, на завтра готово {s.get('ready')}, в очереди {s.get('queue')}"
                   + (f"\n  лучший сегодня: {best[0]['plays']} просм. instagram.com/p/{best[0]['code']}" if best else ""))
    text = "\n".join(out)
    staff_set("deputy", "подвёл итоги дня", 60, text=text)
    return text


def secretary_text() -> str:
    todo = [t for t in tasks_list() if t["status"] != "done"]
    text = ("📋 Открытые задачи:\n" + "\n".join(f"#{t['id']} {'▶️' if t['status'] == 'doing' else '•'} {t['title']}"
                                              for t in todo)) if todo else "📋 Открытых задач нет"
    staff_set("secretary", f"открытых задач: {len(todo)}", 30, text=text)
    return text


# ---------------------------------------------------------------- «мозг»: Claude Code на этом ПК (подписка Claude, без API-ключа)
# Офис вызывает установленный Claude Code в режиме «один запрос» (claude -p). Расходует лимиты твоей подписки,
# поэтому зовём его редко: совещание раз в день и улучшение подписи по кнопке.

BRAIN_DIR = BASE / "brain"
PROMPT_DIR = BASE / "data" / "prompts"

VIDEO_PROMPTS = {
    "hook": ("🎣 Цепляющий хук", "тема ролика",
             "Напиши хук на 30 секунд для видео о «{t}». Начни с шокирующего или неожиданного факта, о котором мало кто знает. "
             "Затем задай вопрос, после которого зрителю покажется, что он вот-вот узнает что-то, что изменит его взгляд на тему. "
             "Не больше 80 слов. Тон: разговорный, немного тревожный, без воды. Ответь только текстом хука."),
    "titles": ("🔤 10 названий (высокий CTR)", "тема ролика",
               "Придумай 10 вариантов названия для видео о «{t}». Включи: 2 с интригой, 2 со списком и цифрой, 2 в формате «как сделать», "
               "2 спорных, 2 эмоциональных или с историей. Каждое — до 60 символов. НЕ используй кликбейт: каждое название должно честно "
               "отражать содержание. Выведи нумерованным списком."),
    "thumbs": ("🖼 5 обложек", "название ролика",
               "Придумай 5 концепций обложки для видео с названием «{t}». Для каждой опиши: фон или сцену; текст на обложке из 3–5 слов; "
               "цвет и стиль текста; визуальный акцент. Канал без лица — без лиц людей. Сделай концепции разными, упор на контраст и читаемость."),
    "script": ("📝 Сценарий-урок", "задача/цель ролика",
               "Напиши пошаговый сценарий видео о том, как {t}, для полных новичков, которые никогда этого не делали и немного сомневаются, "
               "что у них получится. Структура: хук с итоговым результатом и почему это важно; обзор всех шагов в 2 предложениях; каждый шаг "
               "простым языком с примером; самая частая ошибка на шаге и как её избежать; короткий мотивирующий финал. 900–1100 слов, без жаргона."),
    "ideas": ("💡 30 вирусных идей", "ниша канала",
              "Придумай 30 идей для видео в нише «{t}» для канала без лица. Каждая идея на проверенных вирусных механиках (интрига, спорность, "
              "авторитет, тренды или ломка шаблона). Для каждой дай: цепляющее рабочее название, главный хук одним предложением и основной "
              "эмоциональный триггер. Форматы — быстрые в производстве и с хорошим удержанием. Без общих идей. Выведи нумерованным списком."),
}


def run_video_prompt(kind: str, topic: str) -> str:
    tpl = VIDEO_PROMPTS.get(kind)
    if not tpl:
        return "Неизвестный промпт"
    PROMPT_DIR.mkdir(parents=True, exist_ok=True)
    return AI.text(tpl[2].format(t=(topic.strip() or "выбранная тема")), PROMPT_DIR, 300)
BRAIN_DIR.mkdir(exist_ok=True)
KNOWLEDGE = BRAIN_DIR / "knowledge.md"
MEETINGS = BRAIN_DIR / "meetings.json"
_brain_lock = threading.Lock()
MEETING = {"running": False}
BOT: dict = {}


def claude_exe() -> str | None:
    import shutil
    cand = read_settings(SETTINGS).get("CLAUDE_PATH") or shutil.which("claude")
    if not cand:
        home = Path.home()
        for c in (home / ".local" / "bin" / "claude.exe", home / "AppData" / "Roaming" / "npm" / "claude.cmd"):
            if c.exists():
                cand = str(c)
                break
    return cand if cand and Path(cand).exists() else None


def brain_model(light: bool = False) -> str:
    """Рутина (совещания, обучение, подписи, сценарии) — на экономной модели; правки кода — на основной."""
    cfg = read_settings(SETTINGS)
    return (cfg.get("BRAIN_MODEL_LIGHT", "haiku") if light else "") or cfg.get("BRAIN_MODEL", "")


def ai_ok() -> bool:
    """Подключён ли хоть какой-то ИИ (агент или API-ключ) — мастер 🧠."""
    try:
        return AI.ready()
    except Exception:
        return bool(claude_exe())


def brain_ask(prompt: str, web: bool = False, timeout: int = 600, light: bool = True) -> str:
    """Один текстовый запрос к ИИ офиса (Claude / ChatGPT / Gemini / Qwen / API-ключ — что выбрано в мастере 🧠).
    Текст задания идёт через stdin (длинные тексты в командную строку не влезают)."""
    if not ai_ok():
        raise RuntimeError("ИИ не подключён — подключи его в «Настройки → Подключение ИИ»")
    BRAIN_DIR.mkdir(parents=True, exist_ok=True)
    with _brain_lock:
        return AI.text(prompt, BRAIN_DIR, timeout, web=web, model=brain_model(light), role="text" if light else "script")


def _json_from(text: str):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RuntimeError("ИИ ответил не в том формате")
    return json.loads(m.group(0))


def knowledge() -> str:
    return KNOWLEDGE.read_text(encoding="utf-8") if KNOWLEDGE.exists() else ""


def meeting_context() -> str:
    parts = []
    for a in load_agents():
        s = stats_for(a)
        t = READY_TABLE.get(a.get("type"))
        top = db_query(a, "SELECT plays, likes, taken_at, code FROM ig_stats ORDER BY plays DESC LIMIT 5")
        low = db_query(a, "SELECT plays, likes, taken_at, code FROM ig_stats WHERE taken_at<=? ORDER BY plays ASC LIMIT 3",
                       ((dt.datetime.now() - dt.timedelta(hours=12)).isoformat(timespec="minutes"),))
        caps = {}
        if t:
            for r in db_query(a, f"SELECT ig_code, caption FROM {t} WHERE status='published'"):
                caps[r["ig_code"]] = (r["caption"] or "").split("\n")[0][:100]
        parts.append(f"## Отдел «{a['name']}» (Instagram @{a.get('instagram')})\n"
                     f"Постов всего {s.get('posts_total')}, сегодня {s.get('today')}, готово {s.get('ready')}, очередь {s.get('queue')}\n"
                     "Лучшие: " + "; ".join(f"{r['plays']} просм. «{caps.get(r['code'], '')}»" for r in top) + "\n"
                     "Слабые: " + "; ".join(f"{r['plays']} просм. «{caps.get(r['code'], '')}»" for r in low))
        opt = STAFF.get(f"opt:{a['id']}", {}).get("notes", [])
        if opt:
            parts.append("Оптимизатор: " + " ".join(opt))
    ideas = (Path(next((x["folder"] for x in load_agents() if x.get("type") == "comedy"), ".")) / "data" / "ideas.txt")
    if ideas.exists():
        parts.append("## Тренды и идеи (из data/ideas.txt)\n" + ideas.read_text(encoding="utf-8", errors="replace")[:2500])
    todo = [t["title"] for t in tasks_list() if t["status"] != "done"]
    if todo:
        parts.append("## Открытые задачи владельца\n" + "\n".join(todo[:10]))
    return "\n\n".join(parts)


def brain_meeting() -> dict:
    """Совещание: сотрудники обсуждают цифры и тренды, спорят, выдают идеи и выводы. Выводы копятся в базе знаний."""
    staff_set("brain", "идёт совещание…", 900)
    MEETING["running"] = True
    web = read_settings(SETTINGS).get("BRAIN_WEB", "1") == "1"
    prompt = f"""Ты — команда ИИ-офиса, который ведёт Instagram-каналы владельца (он курьер в Германии, ведёт каналы в свободное время).
Каналы: «Рехаб» (видео из жизни реабилитационного центра, из Telegram) и «СМЕХОТЕРАПИЯ» (юмор, ролики со свободной лицензией CC BY с YouTube + свои ролики владельца).
Цель — рост подписчиков и заработок на рекламе.

Проведи короткое рабочее совещание. Участники: Директор, Аналитик, Сценарист, Исследователь трендов, Юрист, Наставник (отдел обучения).
{"Исследователь сначала ищет в интернете, что сейчас набирает в русскоязычных Reels/Shorts в юморе (2–3 поиска, коротко)." if web else ""}
Участники опираются на цифры, спорят по делу (минимум одно несогласие), Юрист следит за авторскими правами.
Итог: 3 идеи контента, которые владелец может снять сам на телефон за 10–20 минут (без лиц третьих людей без согласия), или формат для агентов;
1–3 вывода в базу знаний (что работает/не работает и почему); до 3 задач владельцу.

# База знаний офиса (прошлые выводы)
{knowledge()[-4000:] or "пока пусто"}

# Конспекты обучения участников (используйте выученное в споре)
{team_notes(["staff_director", "staff_lawyer", "brain_researcher", "brain_writer", "brain_mentor", "growth_hacker", "instagram_curator", "analytics_reporter", "trend_researcher", "brand_designer"] + [f"ag_{a['id']}_analyst" for a in load_agents()]) or "пока нет"}

# Данные
{meeting_context()}

Ответ — ТОЛЬКО JSON без пояснений:
{{"discussion":[{{"who":"Аналитик","text":"..."}}],
  "ideas":[{{"title":"...","for":"СМЕХОТЕРАПИЯ","script":"сценарий по шагам, 3–6 строк","caption":"подпись под пост","why":"почему сработает"}}],
  "lessons":["..."], "tasks":["..."]}}"""
    try:
        res = _json_from(brain_ask(prompt, web=web))
    except Exception as e:
        staff_set("brain", f"совещание не состоялось: {str(e)[:120]}", 30)
        raise
    finally:
        MEETING["running"] = False
    res["at"] = f"{dt.datetime.now():%d.%m.%Y %H:%M}"
    hist = json.loads(MEETINGS.read_text(encoding="utf-8")) if MEETINGS.exists() else []
    hist = ([res] + hist)[:20]
    MEETINGS.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    if res.get("lessons"):
        with open(KNOWLEDGE, "a", encoding="utf-8") as f:
            f.write(f"\n### {res['at']}\n" + "\n".join(f"- {x}" for x in res["lessons"]) + "\n")
        txt = knowledge()
        if len(txt) > 12000:   # база знаний не разрастается бесконечно — храним свежее
            KNOWLEDGE.write_text(txt[-10000:], encoding="utf-8")
    staff_set("brain", f"совещание проведено: идей {len(res.get('ideas', []))}, выводов {len(res.get('lessons', []))}", 60)
    log("совещание проведено")
    return res


def brain_caption(a: dict, name: str, current: str) -> str:
    row = ready_row(a, name)
    title = ""
    if a.get("type") == "comedy" and row:
        r = db_query(a, "SELECT s.title, s.channel, c.note FROM clips c LEFT JOIN sources s ON s.yt_id=c.yt_id WHERE c.id=?",
                     (row["id"],))
        if r:
            title = f"Название исходника: {r[0]['title']}; автор: {r[0]['channel']}; тип: {r[0]['note'] or 'чужой ролик CC BY'}"
    prompt = f"""Если у тебя установлены навыки для Instagram (ig-caption, ig-human) — используй их.
Перепиши подпись к Reels для канала «{a['name']}» так, чтобы ролик досматривали, комментировали и подписывались.
Правила: по-русски, первая строка — цепляющая (до 70 символов, без мата и кликбейта-обмана), затем вопрос к зрителю,
призыв подписаться, {"строка «🎬 Автор: …» если она есть в исходной подписи — сохрани её дословно (это требование лицензии), " if a.get("type") == "comedy" else ""}
в конце 8–10 хэштегов (русские, по теме, без мусора). Без ссылок и рекламы. Учитывай базу знаний.
{title}
# База знаний
{knowledge()[-2000:] or "пока пусто"}
# Текущая подпись
{current}
{("Конспекты обучения Публикатора (применяй):" + chr(10) + pn) if (pn := team_notes([f"ag_{a['id']}_publisher", "brain_writer", "instagram_curator", "humorist"], 500, 2000)) else ""}
Ответ — ТОЛЬКО JSON: {{"caption":"..."}}"""
    out = _json_from(brain_ask(prompt, timeout=240)).get("caption", "").strip()
    staff_set("brain", "переписал подпись", 30)
    return out


# ---------------------------------------------------------------- «Программист»: правки агентов по задаче с доски

def task_get(tid: int):
    with olock:
        r = odb.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else None


def task_update(tid: int, **f):
    with olock:
        odb.execute("UPDATE tasks SET " + ", ".join(f"{k}=?" for k in f) + " WHERE id=?", (*f.values(), tid))
        odb.commit()


def backup_agent(a: dict) -> Path:
    import shutil
    dst = BASE / "backups" / f"{a['id']}_{dt.datetime.now():%Y%m%d_%H%M%S}"
    dst.mkdir(parents=True)
    for f in Path(a["folder"]).iterdir():
        if f.is_file() and f.suffix.lower() in (".py", ".txt", ".bat", ".json", ".md", ".html"):
            shutil.copy2(f, dst / f.name)
    return dst


def run_dev_task(tid: int, bot=None):
    """Программист (Claude Code) выполняет задачу в папке агента: сначала копия файлов, потом правка, потом отчёт.
    Ключи и пароли он не трогает; запускать команды не может — только читать и править файлы."""
    t = task_get(tid)
    a = target_for(t["agent"]) if t else None
    if not t or not a:
        return
    bk = backup_agent(a)
    task_update(tid, status="doing", backup=str(bk), result="🤖 Программист работает…")
    staff_set("brain", f"выполняю задачу #{tid} для «{a['name']}»", 900)
    if a["id"] == "office":
        intro = ("Перед тобой папка самого ИИ-офиса — пульта управления агентами. Сервер: office.py (Python, только стандартная "
                 "библиотека), интерфейс: index.html (одна страница: HTML+CSS+JS, пиксельный стиль, сотрудники — пиксельные "
                 "роботы, функция sprite()). Данные берутся из /api/state. Сохраняй работоспособность всех кнопок и API.")
    else:
        intro = (f"Перед тобой папка агента «{a['name']}» (Python-программа, которая ведёт Instagram-канал @{a.get('instagram')}). "
                 f"Главный файл: {a['script']}, настройки: settings.txt (часть настроек может быть в .env).")
    prompt = f"""Ты — программист ИИ-офиса. {intro}
Задача от владельца: «{t['title']}»

Правила:
- Сначала разберись в коде (Read/Grep), потом внеси минимальную правку, которая решает задачу.
- Если задачу можно решить настройкой в settings.txt — лучше настройкой, чем кодом.
- НЕ трогай и не выводи ключи, пароли, токены, сессии (IG_PASSWORD, *_KEY, *_HASH, TOKEN, .env, папку data).
- Не ломай работу агента: синтаксис Python должен остаться правильным.
- Если задача непонятна или опасна — ничего не меняй и объясни почему.
В конце ответь кратко по-русски: что именно изменил (файлы и суть) и нужно ли перезапустить {"офис" if a["id"] == "office" else "агента"}.
{("Конспекты обучения сотрудников этого цеха (учитывай):" + chr(10) + notes) if (notes := team_notes([f"ag_{a['id']}_{x}" for x in AGENT_ROLE_SLUG.values()], 600, 3000)) else ""}"""
    try:
        if not AI.agent_ready():
            raise RuntimeError("ИИ-агент не подключён — подключи его в «Настройки → Подключение ИИ»")
        with _brain_lock:
            out = AI.run_agent(prompt, ["Read", "Edit", "Write", "Glob", "Grep"], Path(a["folder"]), 1200, edit=True,
                               model=read_settings(SETTINGS).get("BRAIN_MODEL", ""))
        # проверка: не сломан ли Python после правки
        broken = []
        for f in Path(a["folder"]).glob("*.py"):
            try:
                compile(f.read_text(encoding="utf-8", errors="replace"), str(f), "exec")
            except SyntaxError as e:
                broken.append(f"{f.name}: {e}")
        if broken:
            restore_backup(a, bk)
            out += "\n\n⚠️ После правки код перестал запускаться — изменения откатил автоматически:\n" + "\n".join(broken)
        task_update(tid, status="done", result=out.strip()[:6000],
                    done_at=dt.datetime.now().isoformat(timespec="minutes"))
        staff_set("brain", f"задача #{tid} выполнена", 60)
        log(f"задача #{tid} выполнена программистом")
        if bot:
            bot.send(f"🤖 Задача #{tid} «{t['title'][:80]}» — готово:\n\n{out.strip()[:3000]}")
    except Exception as e:
        task_update(tid, status="todo", result=f"Не получилось: {str(e)[:500]}")
        staff_set("brain", f"задача #{tid}: ошибка", 30)


# ---------------------------------------------------------------- нанятые ИИ-сотрудники (любые должности)
# HR по твоему описанию придумывает сотрудника (должность, инструкция, инструменты), отправляет на обучение
# (сотрудник сам изучает тему в интернете и пишет конспект), дальше он берёт задачи с доски и учится на каждой.

ROLES_FILE = BASE / "staff_roles.json"
ROLES_DIR = BRAIN_DIR / "roles"
ROLES_DIR.mkdir(exist_ok=True)
WORKSPACE = BASE / "workspace"
SAFE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "WebSearch", "WebFetch"]


def roles_load() -> list[dict]:
    try:
        return json.loads(ROLES_FILE.read_text(encoding="utf-8")) if ROLES_FILE.exists() else []
    except Exception:
        return []


def roles_save(r: list[dict]):
    ROLES_FILE.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")


def role_by(key: str):
    key = (key or "").replace("👤 ", "").strip()
    return next((r for r in roles_load() if r["id"] == key or r["name"] == key or f"{r['name']} ({r['title']})" == key), None)


# ---- штатные сотрудники тоже учатся: у каждого свой конспект в brain/roles/<id>.md
BUILTIN_STAFF = [  # id, ключ на табло, имя, чем занят
    ("staff_director", "director", "Директор", "Директор ИИ-офиса: утренняя сводка, решения на совещаниях, стратегия роста подписчиков и дохода от рекламы."),
    ("staff_deputy", "deputy", "Зам директора", "Заместитель директора: итоги дня, готовность каналов на завтра, контроль выполнения решений."),
    ("staff_secretary", "secretary", "Секретарь", "Секретарь: ведёт доску задач владельца, напоминает об открытых задачах, формулирует задачи понятно."),
    ("staff_manager", "manager", "Менеджер агентов", "Менеджер: следит за конвейером агентов — запас роликов, очередь, зависания, ритм публикаций."),
    ("staff_guard", "guard", "Охранник", "Охранник: поднимает упавших агентов, следит за безопасностью аккаунтов и паролей."),
    ("staff_cleaner", "cleaner", "Уборщик", "Уборщик: чистит временные файлы и место на диске, не трогая нужное."),
    ("staff_accountant", "accountant", "Бухгалтер", "Бухгалтер: считает публикации, просмотры, подписчиков, расходы и доход от рекламы."),
    ("staff_lawyer", "lawyer", "Юрист", "Юрист: авторские права, лицензии CC BY, правила Instagram и рекламы, указание авторов."),
    ("staff_hr", "hr", "HR-менеджер", "HR-менеджер: подбирает новых ИИ-сотрудников под задачи офиса и составляет им инструкции."),
    ("brain_researcher", "brain", "Исследователь", "Исследователь трендов: ищет, что сейчас набирает в русскоязычных Reels и Shorts."),
    ("brain_writer", "brain", "Сценарист", "Сценарист: идеи и сценарии коротких роликов, хуки, панчлайны, подписи."),
    ("brain_mentor", "brain", "Наставник", "Наставник: отдел обучения — что команде изучить, чтобы каналы росли."),
    ("studio_director", "studio", "Режиссёр", "Режиссёр видеостудии: ИИ-ролики из стоковых видео и озвучки — структура, темп, удержание."),
    ("studio_editor", "studio", "Монтажёр", "Монтажёр видеостудии: подбор стоковых кадров, ключевые слова для поиска, ритм склеек."),
    ("studio_voice", "studio", "Диктор", "Диктор видеостудии: текст для озвучки — короткие фразы, интонация, скорость речи."),
]
AGENT_ROLE_SLUG = {"Разведчик": "scout", "Монтажёр": "editor", "Публикатор": "publisher",
                   "Аналитик": "analyst", "Оптимизатор": "optimizer", "Контролёр": "qa"}
AGENT_ROLE_ABOUT = {"Разведчик": "ищет исходные ролики для канала", "Монтажёр": "монтирует ролики: субтитры, хук, концовка",
                    "Публикатор": "публикует Reels и пишет подписи с хэштегами", "Аналитик": "разбирает статистику просмотров",
                    "Оптимизатор": "предлагает улучшения настроек канала", "Контролёр": "проверяет качество роликов перед выходом"}


def builtin_roles() -> list[dict]:
    out = [{"id": rid, "name": n, "title": n.lower(), "instructions": about, "builtin": True, "staff_key": k,
            "life": n, "web": True, "group": "Офис"} for rid, k, n, about in BUILTIN_STAFF]
    for a in load_agents():
        for rn, slug in AGENT_ROLE_SLUG.items():
            out.append({"id": f"ag_{a['id']}_{slug}", "name": f"{rn} ({a['name']})", "title": f"{rn.lower()} канала «{a['name']}»",
                        "instructions": f"{rn} канала «{a['name']}» (Instagram @{a.get('instagram')}): {AGENT_ROLE_ABOUT[rn]}.",
                        "builtin": True, "life": f"{a['id']}:{rn}", "web": True, "group": f"Цех «{a['name']}»"})
    return out


def role_any(key: str):
    return role_by(key) or next((r for r in builtin_roles() if r["id"] == key), None)


def team_notes(ids: list[str], per: int = 900, total: int = 3500) -> str:
    """Свежие конспекты обучения выбранных сотрудников — чтобы выученное шло в работу."""
    parts = []
    for rid in ids:
        f = ROLES_DIR / f"{rid}.md"
        if f.exists():
            name = next((x["name"] for x in builtin_roles() + roles_load() if x["id"] == rid), rid)
            parts.append(f"[{name}] " + f.read_text(encoding="utf-8", errors="replace")[-per:].strip())
    return "\n\n".join(parts)[-total:]


def role_knowledge(r: dict) -> str:
    f = ROLES_DIR / f"{r['id']}.md"
    return f.read_text(encoding="utf-8") if f.exists() else ""


def role_learn(r: dict, title: str, text: str):
    f = ROLES_DIR / f"{r['id']}.md"
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(f"\n### {dt.datetime.now():%d.%m.%Y} — {title}\n{text.strip()}\n")
    if f.stat().st_size > 30000:
        f.write_text(f.read_text(encoding="utf-8")[-25000:], encoding="utf-8")
    roles = roles_load()
    for x in roles:
        if x["id"] == r["id"]:
            x["xp"] = x.get("xp", 0) + 1
    roles_save(roles)


def role_workdir(r: dict) -> Path:
    w = r.get("workdir", "workspace")
    if w == "office":
        return BASE
    a = agent_by_id(w)
    if a:
        return Path(a["folder"])
    d = WORKSPACE / r["id"]
    d.mkdir(parents=True, exist_ok=True)
    return d


def _claude(prompt: str, tools: list[str], cwd: Path, timeout: int = 1200, light: bool = False) -> str:
    """Задание ИИ-сотруднику с инструментами (имя историческое — работает любой ИИ из мастера 🧠)."""
    edit = any(t in tools for t in ("Edit", "Write", "Bash"))
    if not AI.agent_ready():
        if not edit and AI.api_ready():
            return AI.api_chat(prompt, timeout)
        raise RuntimeError("ИИ-агент не подключён — подключи его в «Настройки → Подключение ИИ»")
    with _brain_lock:
        out = AI.run_agent(prompt, tools, cwd, timeout, edit=edit, model=brain_model(light), effort="" if light else AI.effort_default(),
                           role="" if edit else "text" if light else "script")
    # основной ИИ упёрся в лимит, а задача лёгкая (идея, описание, стиль — без правок файлов):
    # добираем запасным провайдером на ключе владельца, чтобы студия не вставала
    if not edit and not tools and AI._LIMIT_RX.search(out or "") and AI.api_ready():
        try:
            return AI.api_chat(prompt, timeout)
        except Exception:
            pass
    return out


def role_hire(request: str) -> dict:
    """HR придумывает сотрудника по описанию владельца."""
    staff_set("hr", f"ищу сотрудника: {request[:60]}", 300)
    existing = ", ".join(f"{r['name']} ({r['title']})" for r in roles_load()) or "нет"
    agents = ", ".join(f"{a['id']} — {a['name']}" for a in load_agents())
    prompt = f"""Ты — HR-директор ИИ-офиса. Офис ведёт Instagram-каналы владельца (Рехаб, СМЕХОТЕРАПИЯ), есть ИИ-программист,
совещания, база знаний. Владелец просит нанять сотрудника: «{request}»
Уже наняты: {existing}. Производственные агенты (папки): {agents}; «office» — папка самого офиса; «workspace» — отдельная рабочая папка.

Спроектируй ИИ-сотрудника. Он будет работать через Claude Code: получать задачи текстом, может читать/создавать файлы в своей
рабочей папке и искать в интернете. Подбери ему русское имя, должность, отдел, понятное описание, подробную рабочую инструкцию
(как Claude должен себя вести в этой роли: цели, стандарты качества, формат результата, запреты — не трогать ключи и пароли,
соблюдать авторские права), рабочую папку и 2–4 темы для первого обучения.
Ответ — ТОЛЬКО JSON:
{{"id":"латиница_без_пробелов","name":"Имя","title":"Должность","dept":"Отдел","about":"1–2 предложения, чем полезен",
 "instructions":"инструкция 8–15 строк","workdir":"workspace | office | id агента","web":true,"training":["тема 1","тема 2"]}}"""
    data = _json_from(_claude(prompt, ["WebSearch"], BRAIN_DIR, 300))
    rid = re.sub(r"[^a-z0-9_]", "", str(data.get("id", "")).lower()) or f"role{len(roles_load()) + 1}"
    roles = roles_load()
    while any(x["id"] == rid for x in roles):
        rid += "2"
    role = {"id": rid, "name": data.get("name", rid), "title": data.get("title", "Сотрудник"),
            "dept": data.get("dept", "Новые сотрудники"), "about": data.get("about", ""),
            "instructions": data.get("instructions", ""), "workdir": data.get("workdir", "workspace"),
            "web": bool(data.get("web", True)), "allow_bash": False, "training": data.get("training", [])[:4],
            "hired_at": f"{dt.datetime.now():%d.%m.%Y}", "xp": 0, "color": len(roles) % 12}
    roles.append(role)
    roles_save(roles)
    staff_set("hr", f"нанял: {role['name']} — {role['title']}", 60)
    log(f"нанят ИИ-сотрудник {role['name']} ({role['title']})")
    bg(role_train, role["id"])   # сразу на обучение
    return role


def role_train(rid: str, topic: str = "") -> str:
    """Обучение: сотрудник сам изучает тему в интернете и пишет конспект в свою базу знаний."""
    r = role_any(rid)
    if not r:
        return "Нет такого сотрудника"
    if topic == "self":   # саморазвитие: сотрудник сам выбирает, чему учиться дальше
        topics = ["сам выбери 1–2 темы, которые сильнее всего улучшат твою работу именно в этом офисе, "
                  "исходя из твоей инструкции, прошлых задач и пробелов в базе знаний; назови их в начале конспекта"]
    else:
        topics = [topic] if topic else (r.get("training") or [f"лучшие практики профессии «{r['title']}»"])
    key = r.get("staff_key") or f"role:{r['id']}"
    staff_set(key, f"{r['name']} на обучении: {', '.join(topics)[:70]}", 900)
    prompt = f"""Ты — {r['name']}, {r['title']} в ИИ-офисе. Твоя инструкция:
{r['instructions']}

Пройди обучение по темам: {'; '.join(topics)}.
Найди в интернете 3–6 качественных источников (свежих), изучи и составь КОНСПЕКТ для себя: конкретные правила, приёмы, чек-лист,
типичные ошибки, примеры. Только полезное для работы на русскоязычных Instagram-каналах владельца. 15–30 строк.
Уже знаешь (не повторяй):
{role_knowledge(r)[-3000:] or 'пока ничего'}
Ответ — только текст конспекта (в конце строка «Источники:» со ссылками)."""
    try:
        text = _claude(prompt, ["WebSearch", "WebFetch"] if r.get("web", True) else ["Read"], role_workdir(r), 900, light=True)
        role_learn(r, "Обучение: " + ", ".join(topics), text)
        staff_set(key, f"{r['name']} прошёл обучение", 60)
        return "Обучение пройдено"
    except Exception as e:
        staff_set(key, f"{r['name']}: обучение сорвалось: {str(e)[:70]}", 30)
        return f"Не получилось: {e}"


def run_role_task(tid: int, bot=None):
    t = task_get(tid)
    r = role_any(t["agent"]) if t else None
    if not t or not r:
        return
    r = dict(r)
    r.setdefault("dept", r.get("group", "Офис"))
    wd = role_workdir(r)
    bk = None
    if wd in (BASE,) or any(Path(a["folder"]) == wd for a in load_agents()):
        bk = backup_agent({"id": r["id"], "folder": str(wd)})
    task_update(tid, status="doing", backup=str(bk) if bk else None, result=f"🤖 {r['name']} работает…")
    key = r.get("staff_key") or (f"ag_{r['id'][3:].rsplit('_', 1)[0]}_{r['id'].rsplit('_', 1)[1]}" if r["id"].startswith("ag_") else f"role:{r['id']}")
    staff_set(key, f"задача #{tid}", 900)
    tools = SAFE_TOOLS[:] if r.get("web", True) else SAFE_TOOLS[:5]
    if r.get("allow_bash"):
        tools.append("Bash")
    prompt = f"""Ты — {r['name']}, {r['title']} (отдел «{r['dept']}») в ИИ-офисе владельца Instagram-каналов.
# Твоя инструкция
{r['instructions']}
# Твоя база знаний (чему научился)
{role_knowledge(r)[-6000:] or 'пока пусто'}
# Общая база знаний офиса
{knowledge()[-2000:] or 'пока пусто'}
# Рабочая папка
{wd} (результаты-файлы сохраняй сюда). Ключи, пароли, токены, .env и папку data не трогай и не выводи.

# Задача от владельца
{t['title']}

Если у тебя установлены подходящие навыки (например, для Instagram: ig-caption, ig-reel, ig-carousel, ig-audit, ig-profile,
ig-plan) — используй их. Сделай задачу. В конце ответа: кратко по-русски — что сделал и где результат.
Последней строкой напиши «УРОК: …» — один вывод, который пригодится тебе в будущих задачах."""
    try:
        out = _claude(prompt, tools, wd)
        m = re.search(r"УРОК:\s*(.+)$", out.strip(), re.M)
        if m:
            role_learn(r, f"Задача #{tid}", "- " + m.group(1).strip())
        if bk:
            broken = []
            for f in wd.glob("*.py"):
                try:
                    compile(f.read_text(encoding="utf-8", errors="replace"), str(f), "exec")
                except SyntaxError as e:
                    broken.append(f"{f.name}: {e}")
            if broken:
                restore_backup({"folder": str(wd)}, bk)
                out += "\n\n⚠️ Код перестал запускаться — изменения откачены автоматически."
        task_update(tid, status="done", result=out.strip()[:6000], done_at=dt.datetime.now().isoformat(timespec="minutes"))
        staff_set(key, f"выполнил задачу #{tid}", 60)
        if bot:
            bot.send(f"👤 {r['name']} ({r['title']}) — задача #{tid} готова:\n\n{out.strip()[:3000]}")
    except Exception as e:
        task_update(tid, status="todo", result=f"Не получилось: {str(e)[:500]}")
        staff_set(key, f"задача #{tid}: ошибка", 30)


OFFICE_TARGET = {"id": "office", "name": "ИИ-офис", "folder": str(BASE), "script": "office.py", "instagram": "—"}


def target_for(name: str):
    if name in ("ИИ-офис", "office"):
        return OFFICE_TARGET
    return next((x for x in load_agents() if x["name"] == name or x["id"] == name), None)


def restore_backup(a: dict, bk: Path):
    import shutil
    for f in Path(bk).iterdir():
        shutil.copy2(f, Path(a["folder"]) / f.name)


# ---------------------------------------------------------------- Видеостудия каналов
# Сценарист (ИИ) пишет сценарий и английские ключевые слова → диктор со склада озвучивает → кадры со стока Pixabay →
# Remotion монтирует ролик с субтитрами → ролик падает в «мои_ролики» канала, и тот выкладывает его вне очереди.

STUDIO: list[dict] = []
STUDIO_LOCK = threading.Lock()   # ролики собираются по одному — иначе озвучка и монтаж не справляются


def office_python() -> Path:
    p = Path(sys.executable)
    c = p.with_name("python.exe")
    return c if c.exists() else p


def studio_voice_info() -> dict:
    t = next((x for x in studio_ws.tools_all() if x["id"] == "voice"), {})
    return {"ready": bool(t.get("work")), "installing": t.get("state") in ("queue", "work"), "msg": t.get("msg", "")}


def studio_say(text: str, out: Path):
    """Закадровый голос ролика — озвучкой со склада (сама перейдёт на запасной голос, если выбранный не ответил)."""
    out.parent.mkdir(parents=True, exist_ok=True); f = out.with_suffix(".txt"); f.write_text(" ".join(text.split()), encoding="utf-8")
    r = subprocess.run([str(studio_ws.studio_py()), str(studio_ws.TOOLS / "tts.py"), "--text-file", str(f), "--voice", read_settings(SETTINGS).get("STUDIO_VOICE", "") or "st_7", "--out", str(out)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, creationflags=0x08000000 if IS_WIN else 0)
    if r.returncode or not out.exists():
        raise RuntimeError("озвучка не сработала: " + ((r.stderr or r.stdout or "").strip().splitlines() or ["нет ответа"])[-1][:200])


# ---- Remotion: свой монтаж (студия F:\remotion_studio) — субтитры, заставки, концовки, ролики с нуля
RMT = {"mod": None, "msg": ""}


def remotion_dir() -> Path:
    return Path(read_settings(SETTINGS).get("REMOTION_DIR") or BASE / "remotion_studio")


def remotion():
    """Модуль rstudio из папки студии (или None, если папки нет)."""
    if RMT["mod"] is None:
        p = remotion_dir() / "rstudio.py"
        if not p.exists():
            return None
        sys.path.insert(0, str(p.parent))
        try:
            import rstudio
            RMT["mod"] = rstudio
        except Exception as e:
            RMT["msg"] = f"не загрузился: {e}"
            return None
    return RMT["mod"]


def remotion_info() -> dict:
    rs = remotion()
    t = next((x for x in studio_ws.tools_all() if x["id"] == "remotion"), {})
    chans = []
    for a in load_agents():
        if a.get("type") in READY_TABLE:
            st = read_settings(apath(a, "settings.txt"))
            chans.append({"id": a["id"], "name": a["name"], "on": st.get("RENDERER", "ffmpeg") == "remotion",
                          "style": st.get("CAPTION_STYLE", "pop")})
    return {"found": bool(rs), "dir": str(remotion_dir()), "ready": bool(rs and rs.ready()), "node": True,
            "installing": t.get("state") in ("queue", "work"), "msg": RMT["msg"] or t.get("msg", ""), "channels": chans}


def pixabay_key() -> str:
    cfg = read_settings(SETTINGS)
    try:
        k = secure.dec(cfg.get("PIXABAY_KEY", ""))
    except Exception:
        k = ""
    if k:
        return k
    try:                                     # раньше ключ лежал в чужой программе — забираем его в офис
        m = re.search(r'pixabay_api_keys\s*=\s*\[\s*"([^"]+)"', (Path(cfg.get("MPT_DIR") or BASE / "tools" / "MPT") / "config.toml").read_text(encoding="utf-8"))
    except OSError:
        return ""
    if m:
        settings_set_office("PIXABAY_KEY", m.group(1))
    return m.group(1) if m else ""


UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/130.0 Safari/537.36", "Accept": "application/json,video/mp4,*/*"}
PIXABAY = {"last_error": ""}


def pixabay_search(term: str) -> list[dict]:
    """Поиск видео на Pixabay. Обычный браузерный заголовок: без него защита Pixabay отвечает 403."""
    key = pixabay_key()
    if not key:
        PIXABAY["last_error"] = "нет ключа Pixabay — впиши его на карточке «Сток» в Складе"
        return []
    url = "https://pixabay.com/api/videos/?" + urllib.parse.urlencode(
        {"key": key, "q": term[:90], "per_page": 20, "safesearch": "true", "video_type": "all"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                hits = json.loads(r.read().decode()).get("hits", [])
            PIXABAY["last_error"] = ""
            return hits
        except urllib.error.HTTPError as e:
            PIXABAY["last_error"] = f"Pixabay ответил {e.code}" + (" — неверный ключ" if e.code in (400, 401) else
                                                                    " — слишком много запросов" if e.code == 429 else "")
            if e.code in (400, 401, 403):
                break
        except Exception as e:
            PIXABAY["last_error"] = f"нет связи с Pixabay ({str(e)[:80]})"
        time.sleep(3 * (attempt + 1))
    return []


def pixabay_video(term: str, dst: Path) -> Path | None:
    """Стоковое видео с Pixabay по запросу (бесплатно, без указания автора). Предпочитаем вертикальные."""
    hits = pixabay_search(term)
    if not hits and " " in term:            # длинный запрос ничего не дал — пробуем покороче
        hits = pixabay_search(" ".join(term.split()[:2]))
    best = []
    for h in hits:
        v = h.get("videos", {})
        cand = v.get("medium") or v.get("small") or v.get("large")
        if not cand or not cand.get("url"):
            continue
        score = (2 if cand.get("height", 0) > cand.get("width", 1) else 0) + min(h.get("duration", 0), 20) / 20
        best.append((score, cand["url"]))
    for _, link in sorted(best, reverse=True)[:3]:
        for attempt in range(2):
            try:
                with urllib.request.urlopen(urllib.request.Request(link, headers=UA), timeout=120) as r, \
                        open(dst, "wb") as fh:
                    while chunk := r.read(1 << 18):
                        pcload.pace(len(chunk))
                        fh.write(chunk)
                if dst.stat().st_size > 50000:
                    return dst
            except Exception as e:
                PIXABAY["last_error"] = f"видео не скачалось ({str(e)[:80]})"
                time.sleep(3)
    return None


def transcribe_words(audio: Path) -> list[dict]:
    """Время каждого слова в озвучке — faster-whisper в отдельном процессе (модель берём у юмор-агента)."""
    sub_dir = next((Path(a["folder"]) for a in load_agents() if (Path(a["folder"]) / "subtitles.py").exists()), None)
    if not sub_dir:                          # своего распознавания у каналов нет — берём со склада
        o = audio.with_suffix(".subs.json")
        clipq.run([str(studio_ws.studio_py()), str(studio_ws.TOOLS / "transcribe.py"), str(audio), "--out", str(o), "--lang", "ru"], capture_output=True, timeout=1200,
                       env=dict(os.environ, HF_HOME=str(BASE / "tts" / "hf"), PYTHONIOENCODING="utf-8"), creationflags=0x08000000 if IS_WIN else 0)
        return [{"word": w["w"], "start": w["s"], "end": w["e"]} for g in (json.loads(o.read_text(encoding="utf-8"))["segments"] if o.exists() else []) for w in g["words"]]
    code = ("import sys,json; sys.path.insert(0, sys.argv[1]); import subtitles as st; from pathlib import Path; "
            "print('@@'+json.dumps(st.transcribe(Path(sys.argv[2]), 'small'), ensure_ascii=False))")
    r = clipq.run([str(office_python()), "-c", code, str(sub_dir), str(audio)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=900, creationflags=0x08000000 if IS_WIN else 0)
    line = next((l for l in r.stdout.splitlines() if l.startswith("@@")), "")
    return json.loads(line[2:]) if line else []


def _studio_remotion(a: dict, data: dict, job: dict, bot=None):
    """Ролик с нуля в Remotion: озвучка → время слов → сток Pixabay по сценам → Story."""
    import shutil
    rs = remotion()
    work = BASE / "studio_tmp" / f"r{job['id']}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        cfg = read_settings(SETTINGS)
        job.update(status="🎙 диктор озвучивает текст…", progress=10)
        wav = work / "voice.wav"
        studio_say(data["script"], wav)
        dur_ms = int(float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                           "csv=p=0", str(wav)], capture_output=True, text=True,
                                          creationflags=0x08000000 if IS_WIN else 0).stdout.strip() or 0) * 1000)
        if dur_ms < 3000:
            raise RuntimeError("озвучка не получилась (слишком короткая)")
        job.update(status="📝 расставляю субтитры по словам…", progress=20)
        words = rs.words_ms(transcribe_words(wav))
        terms = [t for t in (data.get("terms") or []) if t.strip()][:8] or [data.get("title", "funny")]
        job.update(status=f"🎞 подбираю кадры на Pixabay ({len(terms)} сцен)…", progress=30)
        files, clips = {"voice": wav}, []
        for i, t in enumerate(terms):
            got = pixabay_video(t, work / f"s{i}.mp4")
            if got:
                files[f"s{i}"] = got
                clips.append(f"@s{i}")
            job["progress"] = 30 + int(30 * (i + 1) / len(terms))
        if not clips:
            raise RuntimeError("не нашёл стоковых кадров на Pixabay: " + (PIXABAY["last_error"] or "по этим запросам пусто"))
        # сцены делят голос поровну, но не короче 2,5 сек
        n = max(1, min(len(clips), dur_ms // 2500))
        step = dur_ms / n
        scenes = [{"file": clips[i % len(clips)], "kind": "video", "startMs": int(i * step), "endMs": int((i + 1) * step)}
                  for i in range(n)]
        brand_key = "rehab" if a.get("type") == "rehab" else "comedy"
        props = {"title": data.get("title", "")[:60], "voice": "@voice", "voiceMs": dur_ms, "words": words,
                 "scenes": scenes, "music": "", "musicVolume": 0.1, "brand": rs.brand(brand_key, name=a["name"], handle=f"@{a['instagram']}" if a.get("instagram") else "", tagline="подпишись"),
                 "captions": cfg.get("STUDIO_CAPTIONS", "pop"), "outroText": ""}
        job.update(status="🎬 Remotion монтирует ролик (несколько минут)…", progress=65)
        own = Path(a["folder"]) / "мои_ролики"
        own.mkdir(exist_ok=True)
        name = re.sub(r"[^\w\-]+", "_", data.get("title", "rolik"))[:40] + f"_{job['id']}__final"
        out = rs.render("Story", props, files, work / "story.mp4")
        (own / f"{name}.txt").write_text(data.get("caption") or data.get("title", ""), encoding="utf-8")
        tmp = own / f"{name}.part"
        shutil.copy2(out, tmp)
        tmp.replace(own / f"{name}.mp4")
        job.update(status=f"✅ смонтирован в Remotion и передан в {a['name']} — появится в «🎞 Готовые» за пару минут",
                   progress=100, file=str(own / f"{name}.mp4"))
        staff_set("studio", f"ролик «{data.get('title', '')[:40]}» готов (Remotion)", 60)
        log(f"видеостудия (Remotion): ролик «{data.get('title')}» → {a['name']}")
        if bot:
            bot.send(f"🎬 Видеостудия: ролик «{data.get('title')}» готов и передан в {a['name']}.")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def studio_job(agent_id: str, topic: str = "", script: str = "", bot=None, ready: dict | None = None):
    a = agent_by_id(agent_id)
    job = {"id": int(time.time() * 1000), "agent": a["name"] if a else agent_id, "agent_id": agent_id,
           "topic": (ready or {}).get("title") or topic[:120] or "тему выберет сценарист",
           "status": "✍ сценарист пишет сценарий…" if not ready else "🔁 повтор по готовому сценарию…",
           "progress": 0, "at": f"{dt.datetime.now():%d.%m %H:%M}"}
    STUDIO.insert(0, job)
    del STUDIO[20:]
    staff_set("studio", job["status"], 600)
    try:
        if not a:
            raise RuntimeError("нет такого агента")
        prompt = f"""Ты — сценарист видеостудии ИИ-офиса. Канал: «{a['name']}» (Instagram @{a.get('instagram')}, русскоязычный).
Нужен вертикальный ролик 25–40 секунд, который соберут из СТОКОВЫХ видео (без людей в кадре в главной роли — сток общий)
и озвучит синтезированный голос. Пиши так, чтобы досматривали: сильный первый крючок за 2 секунды, короткие фразы,
неожиданная концовка/панчлайн, в конце призыв подписаться. 60–95 слов. Без мата. Тема:
{topic or "выбери сам самую сильную тему из базы знаний и идей ниже"}
{("Готовый сценарий/идея от владельца, доработай его: " + script) if script else ""}
# База знаний офиса
{knowledge()[-2500:] or "пока пусто"}
# Конспекты обучения студии (применяй)
{team_notes(["studio_director", "studio_editor", "studio_voice", "brain_writer", "content_creator", "tiktok_strategist", "scriptwriter", "humorist", "video_editor", "brand_designer"], 450, 3200) or "пока нет"}
Ответ — ТОЛЬКО JSON:
{{"title":"короткое название (до 50 символов)","script":"текст для озвучки","terms":["6–10 английских ключевых слов для поиска стоковых видео, по порядку сцен"],"caption":"первая строка подписи под постом"}}"""
        data = ready or _json_from(brain_ask(prompt, timeout=300))
        job["data"] = data
        job.update(topic=data.get("title", job["topic"]), status="🎬 собираю ролик…", progress=5)
        staff_set("studio", job["status"], 900)
        if not STUDIO_LOCK.acquire(blocking=False):
            job.update(status="⏳ в очереди — студия доделывает предыдущий ролик", progress=1)
            STUDIO_LOCK.acquire()
        try:
            _studio_build(a, data, job, bot)
        finally:
            STUDIO_LOCK.release()
    except Exception as e:
        job.update(status=f"⚠️ {str(e)[:200]}")
        staff_set("studio", "ошибка сборки", 30)


def _studio_build(a: dict, data: dict, job: dict, bot=None):
    if not studio_ws.studio_py().exists():
        raise RuntimeError("ещё ставится Python студии — ход виден в Складе, повтори через несколько минут")
    if not (remotion() and remotion().ready()):
        raise RuntimeError("не установлен Remotion — нажми «Установить» на его карточке в Складе и повтори")
    _studio_remotion(a, data, job, bot)


# ---------------------------------------------------------------- Маркетинг: сотрудники сами ведут каналы
# Раз в неделю каждый сотрудник маркетинга (по одному в день, Пн–Чт) смотрит статистику каналов и выдаёт результат,
# который сразу идёт в работу: сценарии — в план видеостудии (она делает STUDIO_PER_DAY роликов в день),
# выводы — в базы знаний (их учитывают сценарист, подписи и совещания), предложения владельцу — на доску задач.
MARKETING = [  # день недели (0=Пн), id, что делает на планёрке. Канал СМЕХОТЕРАПИЯ — нарезки из выпусков блогеров
    (0, "analytics_reporter", "Сделай недельный отчёт по цифрам обоих каналов (Instagram и TikTok): сколько вышло, лучшие и "
                              "худшие ролики, динамика. СМЕХОТЕРАПИЯ теперь выпускает только нарезки из свежих выпусков "
                              "блогеров: какие нарезки набрали больше всего и что у них общего (тема, длина, первая фраза). "
                              "3 главных вывода и что проверить на следующей неделе."),
    (2, "video_editor", "Разбери нарезки СМЕХОТЕРАПИИ по просмотрам в TikTok: какие моменты выпусков заходят (тема, эмоция, "
                        "длина, крючок на экране, есть ли перемонтаж «сначала результат — потом начало»). Дай до 5 коротких "
                        "правил отбора и монтажа моментов — их получит монтажёр при нарезке следующего выпуска."),
    (4, "tiktok_strategist", "Найди в интернете, какие нарезки шоу и блогеров сейчас набирают в русскоязычном TikTok: темы, "
                             "формат первых 2 секунд, длина, подписи и хэштеги. Дай до 5 правил для крючков и подписей "
                             "нарезок СМЕХОТЕРАПИИ и 2–3 идеи, выпуски каких блогеров стоит нарезать (владелец выбирает сам)."),
]
with olock:
    odb.execute("""CREATE TABLE IF NOT EXISTS studio_plan (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, data TEXT,
        author TEXT, created TEXT, status TEXT DEFAULT 'planned', ordered_at TEXT)""")
    odb.commit()


SCRIPT_ROLES = ()     # своих сценариев для видеостудии больше не пишем — канал из нарезок


def marketing_run(rid: str, bot=None) -> str:
    r = role_by(rid)
    if not r:
        return "нет такого сотрудника"
    duty = next((d for _, i, d in MARKETING if i == rid), "Посмотри статистику каналов и предложи улучшения.")
    comedy = next((a for a in load_agents() if a.get("type") == "comedy"), None)
    n_scripts = int(read_settings(SETTINGS).get("MARKETING_SCRIPTS", "7" if rid == "content_creator" else "5" if rid == "scriptwriter" else "3") or 3)
    key = f"role:{rid}"
    staff_set(key, "планёрка по каналам…", 900)
    prompt = f"""Ты — {r['name']}, {r['title']} в ИИ-офисе. {r['instructions']}

# Еженедельная планёрка по каналам — твоя задача
{duty}

# Данные каналов (из баз агентов)
{meeting_context()}

# Чему ты уже научился (не повторяй)
{role_knowledge(r)[-2500:] or "пока ничего"}
# База знаний офиса
{knowledge()[-1500:] or "пока пусто"}

# Вопросы и задачи владельцу (не повторяй их; на отвеченные — опирайся на ответ)
{owner_answers() or "пока нет"}

Ответ — ТОЛЬКО JSON:
{{"report":"5–10 строк: главное для владельца простыми словами",
  "rules":["конкретные правила, которые агенты и сценарист применят со следующего ролика (до 5)"],
  "scripts":[{{"title":"до 50 символов","script":"текст для озвучки 60–95 слов, крючок в первой фразе, без мата",
               "terms":["6–8 английских запросов для стока Pixabay по сценам"],"caption":"первая строка подписи"}}],
  "owner_tasks":["0–2 НОВЫЕ задачи владельцу, только если без него никак (снять ролик, принять решение); всё, что офис может сделать сам, не ставь"]}}
Сценариев: {n_scripts if comedy and rid in SCRIPT_ROLES else 0}. Не выдумывай цифры."""
    try:
        res = _json_from(_claude(prompt, ["Read", "WebSearch"] if rid in ("tiktok_strategist", "trend_researcher") else ["Read"],
                                 role_workdir(r), 900, light=True))
    except Exception as e:
        staff_set(key, f"планёрка сорвалась: {str(e)[:60]}", 30)
        return f"не получилось: {e}"
    rules = [x for x in res.get("rules", []) if isinstance(x, str)][:5]
    if rules:
        role_learn(r, "Планёрка по каналам", "\n".join(f"- {x}" for x in rules))
        with open(KNOWLEDGE, "a", encoding="utf-8") as f:
            f.write(f"\n### {dt.datetime.now():%d.%m.%Y} — {r['name']} ({r['title']})\n" + "\n".join(f"- {x}" for x in rules) + "\n")
    planned = 0
    for sc in (res.get("scripts", []) if rid in SCRIPT_ROLES else [])[:10]:
        if comedy and isinstance(sc, dict) and sc.get("script") and sc.get("terms"):
            with olock:
                odb.execute("INSERT INTO studio_plan(agent, data, author, created) VALUES(?,?,?,?)",
                            (comedy["id"], json.dumps(sc, ensure_ascii=False), r["name"], dt.datetime.now().isoformat(timespec="minutes")))
                odb.commit()
            planned += 1
    for t in res.get("owner_tasks", [])[:2]:
        if isinstance(t, str) and t.strip():
            owner_task_add(f"💡 {r['name']}: {t.strip()}"[:300])
    report = str(res.get("report", "")).strip()
    hist = json.loads(MKT_FILE.read_text(encoding="utf-8")) if MKT_FILE.exists() else []
    hist = ([{"at": f"{dt.datetime.now():%d.%m %H:%M}", "who": r["name"], "title": r["title"], "report": report,
              "rules": rules, "scripts": planned}] + hist)[:30]
    MKT_FILE.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    staff_set(key, f"планёрка: правил {len(rules)}, сценариев в план {planned}", 60)
    log(f"маркетинг: {r['name']} — правил {len(rules)}, сценариев {planned}")
    if bot and report:
        bot.send(f"📈 {r['name']} ({r['title']}):\n\n{report}" + (f"\n\n🎬 В план видеостудии: {planned}" if planned else ""))
    return f"готово: правил {len(rules)}, сценариев {planned}"


MKT_FILE = BRAIN_DIR / "marketing.json"
KICK = {"tried": False}


def studio_drip(bot=None):
    """Раз в день видеостудия делает STUDIO_PER_DAY роликов из плана маркетинга (по одному, в очереди)."""
    per_day = int(read_settings(SETTINGS).get("STUDIO_PER_DAY", "0") or 0)
    if per_day <= 0 or ometa("studio_drip_day") == dt.date.today().isoformat():
        return
    ometa("studio_drip_day", dt.date.today().isoformat())
    with olock:
        items = [dict(x) for x in odb.execute("SELECT * FROM studio_plan WHERE status='planned' ORDER BY id LIMIT ?", (per_day,))]
    for it in items:
        with olock:
            odb.execute("UPDATE studio_plan SET status='ordered', ordered_at=? WHERE id=?",
                        (dt.datetime.now().isoformat(timespec="minutes"), it["id"]))
            odb.commit()
        bg(studio_job, it["agent"], "", "", bot, json.loads(it["data"]))
    if items:
        log(f"видеостудия: заказано {len(items)} ролик(ов) из плана маркетинга")


def _in_slot(now_hm: str, at: str, hours: int = 3) -> bool:
    """Только в течение N часов после назначенного времени: включил офис вечером — утреннее совещание не догоняем."""
    try:
        h, m = map(int, at.split(":"))
        nh, nm = map(int, now_hm[:5].split(":"))
    except ValueError:
        return False
    d = (nh * 60 + nm) - (h * 60 + m)
    return 0 <= d < hours * 60


def staff_loop(bot_holder: dict):
    last = {"qa": 0.0, "opt": 0.0}
    while True:
        try:
            bot = bot_holder.get("bot")
            guard_check(bot)
            if time.time() - last.get("mgr", 0) > 300:
                last["mgr"] = time.time()
                iss = manager_check()
                key = "|".join(iss)
                if bot and iss and key != ometa("mgr_last"):
                    bot.send("🧑‍💼 Менеджер: " + "\n".join(iss))
                ometa("mgr_last", key)
            if time.time() - last.get("acc", 0) > 3 * 3600:
                last["acc"] = time.time()
                accountant()
            if time.time() - last.get("clean", 0) > 6 * 3600:
                last["clean"] = time.time()
                cleaner()
            if time.time() - last.get("law", 0) > 1800:
                last["law"] = time.time()
                lawyer()
            now_hm = f"{dt.datetime.now():%H:%M}"
            if now_hm >= read_settings(SETTINGS).get("DEPUTY_REPORT_AT", "21:30").zfill(5) and \
                    ometa("deputy_day") != dt.date.today().isoformat():
                ometa("deputy_day", dt.date.today().isoformat())
                t = deputy_report()
                if bot:
                    bot.send(t)
            cfg_b = read_settings(SETTINGS)
            mt = cfg_b.get("BRAIN_MEETING_AT", "10:00")
            every = max(1, int(cfg_b.get("BRAIN_MEETING_EVERY_DAYS", "3") or 3))
            last_m = ometa("meeting_day")
            due = not last_m or (dt.date.today() - dt.date.fromisoformat(last_m)).days >= every
            if mt and mt != "0" and due and _in_slot(now_hm, mt) and ai_ok():
                ometa("meeting_day", dt.date.today().isoformat())
                try:
                    res = brain_meeting()
                    if bot:
                        bot.send("🧠 Совещание офиса:\n\n" + "\n\n".join(
                            f"💡 {i.get('title')}\n{i.get('script', '')}" for i in res.get("ideas", [])))
                except Exception as e:
                    log(f"совещание: {e}")
            ss = cfg_b.get("ROLES_SELF_STUDY_AT", "14:00")
            ss_every = max(1, int(cfg_b.get("ROLES_SELF_STUDY_EVERY_DAYS", "7") or 7))
            last_s = ometa("selfstudy_day")
            ss_due = not last_s or (dt.date.today() - dt.date.fromisoformat(last_s)).days >= ss_every
            if ss and ss != "0" and ss_due and _in_slot(now_hm, ss) and ai_ok():
                ometa("selfstudy_day", dt.date.today().isoformat())
                rl = roles_load() + builtin_roles()
                i = int(ometa("selfstudy_idx") or 0) % len(rl)   # по одному сотруднику в день — бережём лимиты
                ometa("selfstudy_idx", i + 1)
                bg(role_train, rl[i]["id"], "self")
            if time.time() - last.get("bbudget", 0) > 2 * 3600:     # остаток бюджета рекламы под баннер — каждые 2 часа
                last["bbudget"] = time.time()
                for _aid in ("rehab", "comedy"):
                    if read_settings(SETTINGS).get(f"TT_BANNER_CAMP_{_aid.upper()}"):
                        bg(banner_budget_check, _aid)
            if time.time() - last.get("watch", 0) > 3 * 3600:
                last["watch"] = time.time()
                bg(watch_check)
            if not CAMP["running"]:   # новые кампании и прерванные перезапуском офиса — берём в работу
                clipq.kick()
            mk_at = cfg_b.get("MARKETING_AT", "11:00")
            if cfg_b.get("MARKETING_ON", "1") == "1" and not KICK["tried"] and ai_ok() and \
                    any(role_by(rid) and ometa(f"mkt_kick:{rid}") != "done" for _, rid, _ in MARKETING):
                # первая планёрка: все четверо по очереди; кто уже провёл — не повторяет (если офис перезапустили посреди)
                KICK["tried"] = True
                ometa("mkt_today", dt.date.today().isoformat())
                hist = json.loads(MKT_FILE.read_text(encoding="utf-8")) if MKT_FILE.exists() else []
                for _, rid, _ in MARKETING:
                    r0 = role_by(rid)
                    if r0 and any(h.get("who") == r0["name"] for h in hist):
                        ometa(f"mkt_kick:{rid}", "done")
                def _kickoff():
                    for _, rid, _ in MARKETING:
                        if role_by(rid) and ometa(f"mkt_kick:{rid}") != "done":
                            if marketing_run(rid, bot).startswith("готово"):
                                ometa(f"mkt_kick:{rid}", "done")
                bg(_kickoff)
            if cfg_b.get("MARKETING_ON", "1") == "1" and mk_at != "0" and now_hm >= mk_at.zfill(5) and ai_ok() \
                    and ometa("mkt_today") != dt.date.today().isoformat():
                # один сотрудник в день; кто давно не проводил планёрку (ПК был выключен в его день) — идёт первым
                today = dt.date.today()
                def _age(rid):
                    last = ometa(f"mkt_day:{rid}")
                    return (today - dt.date.fromisoformat(last)).days if last else 99
                due = [(day != today.weekday(), -_age(rid), rid) for day, rid, _ in MARKETING
                       if role_by(rid) and _age(rid) >= 6]
                ometa("mkt_today", today.isoformat())
                per_day = int(cfg_b.get("MARKETING_PER_DAY", "1") or 1)
                pick = [x[2] for x in sorted(due)[:per_day]]
                for rid in pick:
                    ometa(f"mkt_day:{rid}", today.isoformat())
                if pick:
                    bg(lambda ids=pick: [marketing_run(x, bot) for x in ids])
            if time.time() - last.get("tt", 0) > 1200:     # каждые 20 мин: дозаполнить очередь и повторить неудачные
                last["tt"] = time.time()
                for a_t in load_agents():
                    if a_t.get("type") == "rehab":
                        bg(ig_smart_captions, a_t)          # подписи Instagram по содержанию — до публикации
                        bg(rulecheck.sweep, a_t, 12, CHANNEL_BOTS.get(a_t["id"]))     # правила TikTok и Instagram
                    if a_t.get("type") in READY_TABLE and tiktok_on(a_t) and tt_auto(a_t):
                        bg(tiktok_auto_plan, a_t, CHANNEL_BOTS.get(a_t["id"]))
                        every = float(cfg_b.get("TIKTOK_STATS_EVERY_H", "24") or 24) * 3600   # реже — TikTok просит «я не робот»
                        if time.time() - float(ometa(f"tt_stats_at:{a_t['id']}") or 0) > every:
                            ometa(f"tt_stats_at:{a_t['id']}", str(time.time()))
                            bg(tiktok_collect_stats, a_t)
                for a_y in load_agents():          # YouTube Shorts — после TikTok, тем же браузером по очереди
                    if a_y.get("type") == "rehab" and yt_on(a_y) and yt_logged(a_y["id"]):
                        bg(youtube_auto_plan, a_y)
                for a_r in load_agents():          # вышедший по расписанию длинный ролик → «Видео по теме» у шортсов
                    if a_r.get("type") == "rehab" and yt_logged(a_r["id"]):
                        try:
                            long_relink_check(a_r)
                        except Exception as e:
                            log(f"«Видео по теме»: {str(e)[:120]}")
                for a_l in load_agents():          # длинный ролик-сборник: дни YT_LONG_DAYS (0=пн … 6=вс) после YT_LONG_HOUR
                    if (a_l.get("type") == "rehab" and cfg_b.get(f"YT_LONG_{a_l['id'].upper()}", "0") == "1"
                            and yt_logged(a_l["id"]) and not LONG["busy"]
                            and dt.date.today().weekday() in {int(x) for x in re.findall(r"\d", cfg_b.get("YT_LONG_DAYS", "2,5"))}
                            and now_hm >= cfg_b.get("YT_LONG_HOUR", "10:00")
                            and ometa(f"long_day:{a_l['id']}") != dt.date.today().isoformat()):
                        ometa(f"long_day:{a_l['id']}", dt.date.today().isoformat())
                        bg(long_build, a_l)
            if now_hm >= cfg_b.get("STUDIO_DRIP_AT", "09:00"):
                try:
                    studio_drip(bot)
                except Exception as e:
                    log(f"план видеостудии: {e}")
            if now_hm >= "19:00" and ometa("secretary_day") != dt.date.today().isoformat():
                ometa("secretary_day", dt.date.today().isoformat())
                t = secretary_text()
                if bot and "нет" not in t:
                    bot.send(t)
            if time.time() - last["qa"] > 600:
                last["qa"] = time.time()
                for a in load_agents():
                    qa_check(a)
            if time.time() - last["opt"] > 6 * 3600:
                last["opt"] = time.time()
                for a in load_agents():
                    optimize(a)
            hh = read_settings(SETTINGS).get("DIRECTOR_REPORT_AT", "8:00")
            if f"{dt.datetime.now():%H:%M}" >= hh.zfill(5) and ometa("director_day") != dt.date.today().isoformat():
                ometa("director_day", dt.date.today().isoformat())
                text = director_report()
                if bot_holder.get("bot"):
                    bot_holder["bot"].send(text)
        except Exception as e:
            log(f"сотрудники: {e}")
        time.sleep(60)


def settings_set_office(key: str, value: str):
    if value and SECRET_STORE_RE.search(key):
        value = secure.enc(value)
    text = SETTINGS.read_text(encoding="utf-8-sig", errors="replace") if SETTINGS.exists() else ""
    if re.search(rf"(?m)^\s*{key}\s*=.*$", text):
        text = re.sub(rf"(?m)^\s*{key}\s*=.*$", lambda _m: f"{key}={value}", text)
    else:
        text = text.rstrip("\r\n") + f"\n{key}={value}\n"
    SETTINGS.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- Обновление на ходу
# index.html читается с диска при каждом запросе — страница сама перезагрузится, когда файл изменится.
# office.py: офис раз в 5 сек смотрит, не поменялся ли файл. Если поменялся, проверяет, что в нём нет ошибок,
# ждёт, пока закончатся долгие дела (ролик, совещание, задача, обучение), и перезапускается сам. Агенты не трогаются.
SAVED = BASE / "office_state.json"
RELOAD = {"pending": False, "error": ""}


def save_runtime():
    try:
        SAVED.write_text(json.dumps({"studio": STUDIO, "staff": {k: {x: v for x, v in st.items() if x != "busy_until"}
                                                                 for k, st in STAFF.items()}},
                                    ensure_ascii=False, default=str), encoding="utf-8")
    except Exception as e:
        log(f"не сохранил состояние: {e}")


def load_runtime():
    try:
        d = json.loads(SAVED.read_text(encoding="utf-8"))
        STUDIO[:] = d.get("studio", [])
        for k, st in d.get("staff", {}).items():
            STAFF.setdefault(k, {}).update(st)
    except Exception:
        pass


def respawn():
    save_runtime()
    subprocess.Popen([sys.executable, str(BASE / "office.py"), "--no-browser"], cwd=str(BASE),
                     creationflags=0x08000000 if IS_WIN else 0)
    threading.Timer(0.5, lambda: os._exit(0)).start()


def code_watcher():
    me = BASE / "office.py"
    start = me.stat().st_mtime
    seen = start
    while True:
        time.sleep(5)
        try:
            m = me.stat().st_mtime
            if m == start:
                RELOAD.update(pending=False, error="")
                continue
            if m != seen:          # файл ещё пишут — ждём, пока перестанет меняться
                seen = m
                continue
            try:
                compile(me.read_text(encoding="utf-8"), str(me), "exec")
            except SyntaxError as e:
                if RELOAD["error"] != str(e):
                    log(f"office.py изменён, но в нём ошибка (строка {e.lineno}) — работаю на старой версии")
                RELOAD.update(pending=False, error=f"ошибка в office.py, строка {e.lineno}: {e.msg}")
                continue
            if WORK["n"] > 0 or MEETING.get("running"):
                RELOAD.setdefault("since", time.time())
                # долгие фоновые дела бывают почти всегда — через 20 минут ждём только конца загрузки в TikTok/YouTube
                if not (time.time() - RELOAD["since"] > 1200 and not TT_LOCK.locked() and not MEETING.get("running")):
                    RELOAD.update(pending=True, error="")
                    continue
            if studio_ws.UPLOADS or TT_LOCK.locked():      # ролик уходит в соцсеть: перезапуск начал бы загрузку заново. Но не ждём вечно
                RELOAD.setdefault("up_since", time.time())
                if time.time() - RELOAD["up_since"] < 1800:
                    RELOAD.update(pending=True, error="")
                    continue
            log("office.py обновлён — перезапускаюсь на новой версии (агенты продолжают работать)")
            respawn()
            return
        except Exception as e:
            log(f"наблюдатель за кодом: {e}")


class OfficeServer(ThreadingHTTPServer):
    """Только один офис на порту: на Windows обычный режим позволяет второму офису занять тот же порт,
    и тогда работают два офиса сразу (двойные боты, двойные отправки)."""
    allow_reuse_address = not IS_WIN

    def server_bind(self):
        import socket
        if IS_WIN and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


# ---------------------------------------------------------------- ИИ-студия (цеха-конвейеры) — studio_ws.py
import studio_ws  # noqa: E402
import ai_engines as AI  # noqa: E402
AI.CFG["read"] = lambda: read_settings(SETTINGS)
AI.CFG["write"] = settings_set_office
import office_dist  # noqa: E402
import office_license  # noqa: E402
import admin_panel  # noqa: E402
import i18n
import jarvis  # noqa: E402
import phone_link  # noqa: E402
import chan_stats  # noqa: E402
import winicon  # noqa: E402
import ahead  # noqa: E402
import repost  # noqa: E402
import adbanner as banners  # noqa: E402
import examples  # noqa: E402
import learn  # noqa: E402
import besttime  # noqa: E402
import cuts  # noqa: E402
import niche  # noqa: E402
import payouts  # noqa: E402
import sklad  # noqa: E402
import streams  # noqa: E402

LICENSE = {"ok": None}


def license_ok() -> bool:
    if LICENSE["ok"] is None:
        try:
            if OWNER_OFFICE:
                office_license.ensure_keys()
            LICENSE["ok"] = bool(office_license.status()["active"])
        except Exception:
            LICENSE["ok"] = False
    return LICENSE["ok"]


def license_api(path: str, b: dict) -> dict | None:
    L = office_license
    if path == "/api/license/online_start":
        try:
            r = L.online_start()
        except Exception as e:
            return {"ok": False, "msg": f"сервер лицензий недоступен: {e}"}
        if r.get("ok"):
            webbrowser.open(r["url"])          # вход в обычном браузере (почта или Google)
        return r
    if path == "/api/license/bot":
        bot = L.online_bot()
        if bot and b.get("open"):
            webbrowser.open(f"https://t.me/{bot}")
        return {"bot": bot}
    if path == "/api/license/online_poll":
        r = L.online_poll() if L._state().get("req") else L.online_poll_machine()
        if r.get("ok"):
            LICENSE["ok"] = True
            log("офис активирован через аккаунт — запускаю полностью")
            threading.Timer(3.0, respawn).start()
        return r
    if path == "/api/license/trial":
        r = L.trial_start()
        if r.get("ok"):
            LICENSE["ok"] = True
            log(f"первый запуск: включён пробный период до {r.get('until')}, запускаю полностью")
            threading.Timer(3.0, respawn).start()
        return r
    if path == "/api/license/plans":
        return L.plans()
    if path == "/api/license/renew":
        return L.renew(b)
    if path == "/api/license/renew_state":
        return L.renew_state()
    if path == "/api/license/activate":
        r = L.activate(b.get("key", ""))
        if r["ok"]:
            LICENSE["ok"] = True
            log("офис активирован ключом — запускаю полностью")
            threading.Timer(3.0, respawn).start()
        return r
    if not L.has_private():
        return {"msg": "Только в офисе владельца"}
    if path == "/api/license/server_deploy":
        import license_deploy
        if office_dist.srv_moved(license_deploy.conf()):
            return {"msg": office_dist.SRV_MOVED}
        return {"msg": license_deploy.start(b)}
    if path == "/api/license/issue":
        try:
            rec = L.issue(b.get("code", ""), b.get("name", ""), int(b.get("days") or 0))
            return {"msg": f"Ключ для «{rec['name']}» готов", "rec": rec}
        except Exception as e:
            return {"msg": f"Не получилось: {e}"}
    if path == "/api/license/revoke":
        ids = L.revoke(int(b.get("id") or 0))
        return {"msg": f"Ключ #{b.get('id')} отозван — у человека офис закроется после ближайшего обновления (выпусти обновление)",
                "revoked": ids}
    if path == "/api/license/contacts":
        L.save_contacts(b)
        return {"msg": "Контакты сохранены — попадут в следующую сборку/обновление"}
    return None


# ======================================================================= уведомления цехов в Telegram (общий бот)
# Цех с галочкой «Уведомлять в Telegram» присылает в @бот активации сообщение, когда ролик ждёт проверки, —
# с кнопками «Одобрить / Переделать». Нажатия сервер лицензий копит, офис забирает их раз в 20 секунд.
# Отдельно — одно закреплённое сообщение-сводка цехов, которое офис обновляет сам.
NOTIFY = {"last": "", "sum_at": 0.0, "warn": 0.0}
TG_SENT_FILE = BASE / "data" / "tg_review_sent.json"      # по каждому ролику: id сообщения в боте, было ли видео


def _tg_sent() -> dict:
    try:
        return json.loads(TG_SENT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _tg_sent_set(key: str, val: dict | None):
    d = _tg_sent()
    if val is None:
        d.pop(key, None)
    else:
        d[key] = val
    try:
        TG_SENT_FILE.parent.mkdir(parents=True, exist_ok=True)
        TG_SENT_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _h(t) -> str:
    return str(t if t is not None else "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def notify_call(path: str, body: dict | None = None, timeout: int = 20) -> dict:
    try:
        if not office_dist._lic().server():
            return {"ok": False, "msg": "нет сервера лицензий"}
        body = dict(body or {})
        if body.get("text"):
            body.update(text=i18n.tg(body["text"]), **({"buttons": i18n.tg_buttons(body["buttons"])} if body.get("buttons") else {}))
        return office_dist._srv_post(path, dict(office_dist._creds(), **body), timeout=timeout)
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": "ключ активации не действует" if e.code == 403 else f"сервер ответил {e.code}"}
    except Exception as e:
        return {"ok": False, "msg": f"сервер недоступен: {str(e)[:80]}"}


def _notify_on() -> list[dict]:
    return [w for w in studio_ws.ws_list() if w.get("tg_notify")]


def _review_video(w: dict, it: dict) -> Path | None:
    """Свежий ролик этапа: самый новый .mp4 в папке ролика, сохранённый за время этого этапа."""
    try:
        d = studio_ws.item_dir(w["id"], it["id"])
        h = (it.get("history") or [{}])[-1]
        since = time.time() - int(h.get("sec") or 0) - 900
        vids = [x for x in studio_ws.files_in(d) if x["f"].lower().endswith(".mp4") and x["t"] >= since and x["size"] > 50_000]
        return d / max(vids, key=lambda x: x["t"])["f"] if vids else None
    except Exception:
        return None


GPU_ENC = {"at": 0.0, "args": None}


def gpu_encode_args(cq: str = "20") -> list[str]:
    """Кодек видео: на NVIDIA — h264_nvenc (видеокарта, быстрее в разы), иначе libx264. Кэш 1 час."""
    if GPU_ENC["args"] is None or GPU_ENC["at"] < time.time() - 60:
        nv = False
        try:
            nv = bool(studio_ws.gpu_info().get("nvidia"))              # «видеокарту не использовать» тоже учитывается
        except Exception:
            pass
        GPU_ENC["args"] = ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", cq] if nv \
            else ["-c:v", "libx264", "-preset", "veryfast", "-crf", cq]
        GPU_ENC["at"] = time.time()
    return list(GPU_ENC["args"])


def _tg_preview(vid: Path) -> Path | None:
    """Лёгкая копия ролика для Telegram (540p, ~2–6 МБ): сервер бота не упирается в лимиты, телефон грузит быстро."""
    out = vid.parent / ".job" / "tg_preview.mp4"
    try:
        if out.exists() and out.stat().st_mtime >= vid.stat().st_mtime:
            return out
        out.parent.mkdir(exist_ok=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(vid), "-vf", "scale=-2:'min(960,ih)'",
                        *gpu_encode_args("28"), "-c:a", "aac", "-b:a", "96k",
                        "-movflags", "+faststart", str(out)], timeout=600, stdin=subprocess.DEVNULL,
                       capture_output=True, creationflags=0x08000000 if IS_WIN else 0)
        if out.exists() and 0 < out.stat().st_size <= 45 * 1024 * 1024:
            return out
    except Exception as e:
        log(f"превью для Telegram: {e}")
    return vid if vid.stat().st_size <= 45 * 1024 * 1024 else None


def _post_video(path: Path, fields: dict) -> dict:
    fields = dict(fields, text=i18n.tg(fields.get("text") or ""))
    """Видео на сервер лицензий (multipart) — он перешлёт его в Telegram с кнопками."""
    import uuid
    bd = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8"))
    parts.append(f'--{bd}\r\nContent-Disposition: form-data; name="file"; filename="video.mp4"\r\n'
                 f'Content-Type: video/mp4\r\n\r\n'.encode("utf-8") + path.read_bytes() + b"\r\n")
    parts.append(f"--{bd}--\r\n".encode())
    req = urllib.request.Request(office_dist._lic().server() + "/api/notify/video", data=b"".join(parts), method="POST",
                                 headers={"content-type": f"multipart/form-data; boundary={bd}", "User-Agent": "ai-office-updater"})
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": f"сервер ответил {e.code}"}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:120]}


def notify_fix(w: dict, it: dict, phase: str):
    """Путь замечания владельца: записано → сотрудник прочитал и исправляет → исправлено (что именно)."""
    if not w.get("tg_notify"):
        return
    cs = [c for c in it.get("comments", []) if c.get("state") == {"new": "new", "taken": "taken", "done": "done"}[phase]]
    if phase == "done":
        cs = [c for c in cs if c.get("done_at", "") >= (dt.datetime.now() - dt.timedelta(minutes=5)).isoformat(timespec="minutes")]
    if not cs:
        return
    t = _h(it.get("title") or "ролик")
    q = "\n".join(f"«{_h(c['text'][:300])}»" for c in cs)
    if phase == "new":
        txt = f"📥 <b>Замечание записано</b> · {_h(w['name'])}\n🎬 {t}\n{q}\nВ очереди на исправление — {_h(cs[-1].get('who') or 'сотрудник')} возьмётся в ближайшие минуты."
    elif phase == "taken":
        txt = f"🔧 <b>{_h(cs[-1].get('who') or 'Сотрудник')} прочитал замечание и исправляет</b>\n🎬 {t}\n{q}"
    else:
        txt = f"✅ <b>Исправлено по замечанию</b> · {_h(w['name'])}\n🎬 {t}\n{q}\n\n🛠 {_h(cs[-1].get('answer') or '')}"
    notify_call("/api/notify/send", {"text": txt})


def notify_hero(w: dict):
    """Эскиз главного персонажа готов — в Telegram картинку не шлём (бот принимает видео), только напоминание."""
    if w.get("tg_notify"):
        notify_call("/api/notify/send", {"text": f"🦸 <b>Эскиз главного персонажа готов</b>\n{_h(w.get('emoji') or '🏭')} {_h(w['name'])}\n"
                                                  f"Открой офис → цех → «Главный персонаж» и одобри или попроси исправить."})


def notify_ideas(w: dict, n: int):
    if w.get("tg_notify"):
        lst = [x for x in studio_ws.ideas(w["id"]) if x["status"] == "proposed"][-n:]
        body = "\n".join(f"• <b>{_h(x['title'])}</b> — {_h(x['pitch'][:160])}" for x in lst)
        notify_call("/api/notify/send", {"text": f"💡 <b>Новые идеи роликов</b> · {_h(w['name'])}\n{body}\n\nОдобри подходящие в офисе: цех → «Идеи»."})


def notify_review(w: dict, it: dict, s: dict):
    """Ролик ждёт проверки владельца — в Telegram сам ролик (если этап его сделал) и кнопки «Одобрить / Переделать»."""
    if not w.get("tg_notify"):
        return
    n, si = len(w["stages"]), it.get("stage", 0)
    did = re.sub(r"\s+", " ", ((it.get("history") or [{}])[-1].get("text") or "")).strip()
    vid = _review_video(w, it)
    video_stage = bool(re.search(r"монтаж|видео|анимац|рендер|ролик", s["name"], re.I))
    head = (f"✋ <b>Нужна твоя проверка</b>\n"
            f"{_h(w.get('emoji') or '🏭')} {_h(w['name'])} · этап {si + 1} из {n}: <b>{_h(s['name'])}</b>\n"
            f"🎬 <b>{_h(it.get('title') or 'новый ролик')}</b>\n"
            f"👤 Сделал: {_h(s.get('who') or 'сотрудник')}\n")
    if vid is None and video_stage:
        head += "\n⚠️ Этап отчитался, но готового видео в папке ролика нет — открой офис и посмотри, что получилось.\n"
    tail = "\n✅ — дальше по конвейеру · 🔁 — переделать: бот спросит, что исправить"
    btns = [{"act": "approve", "wid": w["id"], "iid": it["id"]}, {"act": "redo", "wid": w["id"], "iid": it["id"]}]
    key = f"{w['id']}/{it['id']}"

    if key in _TG_SENDING:                    # прошлая отправка ещё идёт — второй раз не шлём
        return
    _TG_SENDING.add(key)
    # сразу помечаем эту версию видео как отправленную: даже если видео не уйдёт и уйдёт текст,
    # повторно по кругу слать не будем — только когда цех сделает новую версию
    mark = {"video": str(vid) if vid is not None else "", "mt": int(vid.stat().st_mtime) if vid is not None else 0}

    def go():
      try:
        old = _tg_sent().get(key) or {}
        if old.get("msg"):                   # прежнее сообщение по этому ролику больше не нужно — убираем
            notify_call("/api/notify/delete", {"message_id": old["msg"]})
        r = {}
        small = _tg_preview(vid) if vid is not None else None
        if small is not None:
            cap = head + (f"\n📝 <i>{_h(did[:350])}</i>\n" if did else "") + tail
            r = _post_video(small, dict(office_dist._creds(), text=cap[:1000], wid=w["id"], iid=it["id"]))
            if r.get("ok"):
                _tg_sent_set(key, dict(mark, msg=r.get("message_id")))
                return
            log(f"{w['name']}: видео в Telegram не ушло ({r.get('msg', '')}) — шлю текстом")
        text = head + (f"\n📝 <i>{_h(did[:900])}</i>\n" if did else "") + \
            ("\n📹 Видео посмотреть можно в офисе.\n" if vid is not None else "") + tail
        r = notify_call("/api/notify/send", {"text": text, "buttons": btns})
        if r.get("ok"):
            _tg_sent_set(key, dict(mark, msg=r.get("message_id")))
        else:
            _tg_sent_set(key, dict(mark, msg=old.get("msg")))      # не ушло — не долбим по кругу, ждём новую версию
            log(f"{w['name']}: уведомление в Telegram не ушло — {r.get('msg', '')}")
      finally:
        _TG_SENDING.discard(key)
    threading.Thread(target=go, daemon=True).start()


_TG_SENDING: set[str] = set()


def notify_refresh_reviews():
    """Ролик ждёт проверки, а видео появилось или обновилось после уведомления (цех доделал) — шлём последнюю версию
    заново, старое сообщение удаляем. Ролики, которые уже не ждут проверки, из списка убираем."""
    sent, waiting = _tg_sent(), set()
    for w in _notify_on():
        for it in studio_ws.items(w["id"]):
            if it.get("status") != "review":
                continue
            key = f"{w['id']}/{it['id']}"
            waiting.add(key)
            si = it.get("stage", 0)
            if si >= len(w["stages"]):
                continue
            vid = _review_video(w, it)
            old = sent.get(key)
            if vid is None or (old and old.get("video") == str(vid) and old.get("mt") == int(vid.stat().st_mtime)):
                continue
            log(f"{w['name']}: «{it.get('title') or 'ролик'}» — в Telegram новая версия видео на проверку")
            notify_review(w, it, w["stages"][si])
    for key in [k for k in sent if k not in waiting]:
        _tg_sent_set(key, None)

def _ws_summary_text() -> str:
    lines = ["🏭 <b>Мои цеха</b>", "━━━━━━━━━━━━━━━"]
    for w in studio_ws.summary()["workshops"]:
        c = w["counts"]
        state = "▶ работает" if w.get("active") else "⏸ на паузе"
        lines.append(f"\n{_h(w.get('emoji') or '🏭')} <b>{_h(w['name'])}</b> — {state}")
        lines.append(f"   ⚙️ в работе {c['working']} · ✋ ждут тебя {c['review']} · ✅ готово {c['done']}"
                     + (f" · ⚠️ ошибок {c['failed']}" if c["failed"] else ""))
        for x in w.get("working", [])[:3]:
            st = w["stages"][x["stage"]] if x["stage"] < len(w["stages"]) else {}
            lines.append(f"   → «{_h((x.get('title') or 'ролик')[:60])}»: {_h(st.get('emoji', ''))} {_h(st.get('name', ''))}")
    return "\n".join(lines)


def notify_loop():
    while True:
        time.sleep(20)
        try:
            if not _notify_on():
                continue
            r = notify_call("/api/notify/poll")
            for x in r.get("actions") or []:
                act = "approve" if x.get("act") == "approve" else "redo"
                text = "" if act == "approve" else (x.get("text") or "Отправлено на переделку из Telegram")
                msg = studio_ws.action(x.get("wid", ""), x.get("iid", ""), act, text, "tg")
                log(f"Telegram: {'одобрено' if act == 'approve' else 'на переделку'} — {msg}")
            if not r.get("ok") and r.get("linked") is not False and time.time() - NOTIFY["warn"] > 3600:
                NOTIFY["warn"] = time.time()
                log(f"уведомления цехов в Telegram: {r.get('msg', '')}")
            if r.get("ok"):
                notify_refresh_reviews()
            body = _ws_summary_text()
            if body != NOTIFY["last"] and time.time() - NOTIFY["sum_at"] > 55 and r.get("ok"):
                rs = notify_call("/api/notify/summary", {"text": body + f"\n\n🕒 обновлено {dt.datetime.now():%d.%m %H:%M}"})
                if rs.get("ok"):
                    NOTIFY.update(last=body, sum_at=time.time())
        except Exception as e:
            if time.time() - NOTIFY["warn"] > 3600:
                NOTIFY["warn"] = time.time()
                log(f"уведомления цехов: {str(e)[:120]}")


# ---------------------------------------------------------------- переключатели офиса: «Настройки → Функции офиса» и голос (Джарвис)
OFFICE_OPTS = [
    # ключ, название, пояснение, вид, по умолчанию, раздел «Общих»: win — окно, work — работа офиса, ch — каналы-нарезчики
    ("UI_LITE", "Лёгкий режим", "без плавных переходов и с редким обновлением цифр: для слабого ПК. «Сам» — офис включает его там, где он нужен", "auto", "auto", "win"),
    ("WS_PAUSE_ALL", "Пауза для всех цехов", "новые этапы не начинаются; то, что уже делается, доработает", "bool", "0", "work"),
    ("WS_PARALLEL", "Роликов одновременно", "больше — быстрее, но сильнее нагружает ПК и лимиты ИИ", "1-3", "1", "work"),
    ("WS_CLEAN", "Автоочистка", "ролик опубликован — кадры, черновики и скачанные исходники удаляются; готовое видео, обложка, тексты и твои файлы остаются", "bool", "1", "work"),
    ("DISCORD_STATUS", "Статус в Discord", "пока окно офиса открыто, друзья видят в Discord, что ты в AI-Office. Названия цехов и роликов туда не попадают", "bool", "1", "work"),
    ("AUTOSTART_PC", "Запускать вместе с Windows", "офис сам включается в фоне после входа в Windows, без окна: открыть — значок у часов", "bool", "1", "work"),
    ("AUTOSTART_AGENTS", "Запускать каналы вместе с офисом", "каналы-нарезчики включаются сами при старте", "bool", "1", "ch"),
    ("AUTORESTART_AGENTS", "Поднимать упавшие каналы", "если канал неожиданно остановился, офис запустит его снова", "bool", "1", "ch"),
    ("TIKTOK_SMART_CAPTIONS", "Умные подписи TikTok", "ИИ пишет подпись по содержанию ролика", "bool", "1", "ch"),
    ("YT_AI_TITLES", "Умные названия YouTube", "ИИ придумывает название и описание", "bool", "1", "ch"),
]


def office_opts() -> list[dict]:
    cfg, out = read_settings(SETTINGS), []
    for k, name, hint, kind, d, g in OFFICE_OPTS:
        if g == "ch" and not load_agents():
            continue                                    # у кого нет каналов-нарезчиков, тому эти строки ни к чему
        if k == "DISCORD_STATUS" and not presence.app_id():
            continue
        v = str(cfg.get(k) or d)
        x = {"key": k, "name": name, "hint": hint, "kind": kind, "group": g, "value": v == "1" if kind == "bool" else int(v) if v.isdigit() and kind != "auto" else v if kind == "auto" else int(d)}
        if kind == "auto":
            x["names"] = [["auto", "Сам"], ["1", "Включён"], ["0", "Выключен"]]
        if k == "WS_PARALLEL":
            x["hint"] += f". Для этого ПК советуем: {pcload.rec()['parallel']}"
        out.append(x)
    return out


def office_opt_set(key: str, value) -> str:
    o = next((x for x in OFFICE_OPTS if x[0] == key), None)
    if not o:
        return "Нет такой настройки"
    if o[3] == "auto":
        v = str(value).lower() if str(value).lower() in ("auto", "0", "1") else "1" if value is True else "0" if value is False else "auto"
        settings_set_office(key, v)
        return f"{o[1]}: { {'auto': 'офис решает сам', '1': 'включён', '0': 'выключен'}[v]}"
    if o[3] == "bool":
        on = value in (True, 1, "1", "true", "on", "да", "вкл")
        settings_set_office(key, "1" if on else "0")
        return f"{o[1]}: {'включено' if on else 'выключено'}"
    lo, hi = map(int, o[3].split("-"))
    try:
        n = max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return f"{o[1]}: нужно число от {lo} до {hi}"
    settings_set_office(key, str(n))
    return f"{o[1]}: {n}"


def news_items() -> list:
    """Новости автора. «🆕 Версия …» раньше приходила вдобавок к «Что нового» — один и тот же текст дважды не показываем."""
    return [x for x in office_dist.news() if not str(x.get("text", "")).startswith("🆕 Версия")]


UI_C: dict = {}


def _kept(key: str, sec: float, f):
    """Значение, которое дорого считать на каждый запрос меню."""
    t, v = UI_C.get(key, (0, None))
    if time.time() - t > sec:
        try:
            v = f()
        except Exception:
            pass
        UI_C[key] = (time.time(), v)
    return v


def _news_n() -> int:
    seen = ometa("changelog_seen") or ""
    cl = changelog()
    return sum(1 for x in news_items() if not x.get("read")) + sum(1 for e in cl if e.get("id", "") > seen)


UI_SEEN = {"at": 0.0}


def ui_open() -> bool:
    return time.time() - UI_SEEN["at"] < 180


def _fail_info() -> list:
    try:
        return studio_ws.fail_info()
    except Exception:                                    # из-за справки об ошибках не должны пропасть остальные числа
        return []


def work_stat() -> dict:
    """Что офис сообщает автору программы вместе с проверкой обновлений: версия, числа и вид ошибки (слово из списка). Названий, текстов и файлов здесь нет."""
    ws, today = studio_ws.state_lite(), f"{dt.datetime.now():%Y-%m-%d}"
    its = [i for w in ws for i in studio_ws.items(w["id"]) if not i.get("draft")]
    ch = sum(1 for a in load_agents() if agent_pids(a))
    return {"v": office_dist.version().get("version", 0), "ws": len(ws), "work": sum(len(w["working"]) for w in ws), "queue": sum(w["queued"] for w in ws),
            "wait": sum(w["review"] for w in ws), "done": sum(w["done"] for w in ws), "fail": sum(1 for i in its if i.get("status") == "failed"),
            "day": sum(1 for i in its if i.get("status") == "done" and str(i.get("done_at") or "").startswith(today)), "ch": ch,
            "ui": int(time.time() - UI_SEEN["at"] < 900), "why": _fail_info()}


RUN_VER = office_dist.version().get("version", 0)      # версия, с которой запущен этот процесс: на диске новая появляется раньше перезапуска


def _lic_left() -> dict | None:
    """Для меню: пробный период идёт или оплаченный срок скоро закончится."""
    s = office_license.status()
    return {"trial": s["trial"], "left": s["left"]} if s.get("left") is not None and (s["trial"] or s["left"] <= 3) else None


def ui_state() -> dict:
    """Всё для бокового меню одним лёгким ответом: счётчики, версия, новости, ИИ, нагрузка."""
    ws, ag = studio_ws.state_lite(), load_agents()
    lite = str(read_settings(SETTINGS).get("UI_LITE") or "auto")
    v = office_dist.version()
    return {"ver": v.get("display") or office_dist.ver_str(v.get("version", 0)), "run": RUN_VER, "self": _kept("self", 60, lambda: bool(office_dist.info().get("self"))),
            "ai": _kept("ai", 20, AI.ready), "news": _news_n(), "dm": office_dist.dm_new(), "admin": admin_panel.can(), "adm": admin_panel.badge(),
            "n": {"wait": sum(w["review"] for w in ws), "work": sum(len(w["working"]) for w in ws), "queue": sum(w["queued"] for w in ws),
                  "done": sum(w["done"] for w in ws), "ch": _kept("ch", 10, lambda: sum(1 for a in ag if agent_pids(a))) if ag else 0},
            "lic": _kept("lic", 60, _lic_left), "chans": len(ag), "lite": lite == "1" or lite == "auto" and pcload.weak(), "cpu": pcload.sample().get("cpu")}


def load_names() -> dict:
    """pid → понятное имя для «Нагрузки ПК»: этапы цехов и каналы."""
    out = {}
    for w in studio_ws.ws_list():
        for i in studio_ws.items(w["id"]):
            if i.get("status") == "working" and i.get("pid"):
                out[int(i["pid"])] = f"{w['name']}: {w['stages'][i['stage']]['name']}"
    for a in load_agents():
        for p in agent_pids(a):
            out[p] = f"Канал {a['name']}"
    return out


def ws_post(path: str, b: dict) -> dict:
    W = studio_ws
    try:
        if path == "create":
            w = W.ws_create(b)
            return {"msg": f"Цех «{w['name']}» создан", "id": w["id"]}
        if path == "update":
            return {"msg": W.ws_update(b.get("ws", ""), b.get("patch") or {})}
        if path == "delete":
            return {"msg": W.ws_delete(b.get("ws", ""))}
        if path == "watch_add":
            return {"msg": W.ws_watch_add(b.get("ws", ""), b.get("url", ""))}
        if path == "watch_del":
            return {"msg": W.ws_watch_del(b.get("ws", ""), b.get("url", ""))}
        if path == "action":
            return {"msg": W.action(b.get("ws", ""), b.get("id", ""), b.get("action", ""), b.get("text", ""),
                                    ai=b.get("ai") if isinstance(b.get("ai"), dict) else None, style=b.get("style"), first=bool(b.get("first")), format=str(b.get("format") or ""))}
        if path == "voice_test":        # одна фраза всеми голосами — подбор на слух
            wid_ = b.get("ws", "")
            if not W.ws_get(wid_):
                return {"msg": "Нет цеха"}
            if (W.voice_test_state(wid_) or {}).get("busy"):
                return {"msg": "Голоса уже озвучиваются — подожди минуту"}
            txt = re.sub(r"\s+", " ", str(b.get("text") or "")).strip()[:400] or "Я включил пылесос в воскресенье. Через четыре секунды у меня появился враг!"
            threading.Thread(target=W.voice_test, args=(wid_, txt), daemon=True).start()
            return {"msg": "Озвучиваю фразу всеми голосами — примерно минута"}
        if path == "style_presets":
            return {"presets": [{k: v for k, v in x.items() if k not in ("prompt", "look")} for x in studio_ws.STYLE_PRESETS], "painter": studio_ws.painter(),
                    "current": studio_ws.style_preset_of(W.ws_get(b.get("ws", "")) or {})["id"]}
        if path == "style_state":
            return W.style_state(b.get("ws", ""))
        if path == "style_del":
            return {"msg": W.style_del(b.get("ws", ""))}
        if path == "eleven_key":        # ключ ElevenLabs вводит владелец; храним зашифрованным, назад не показываем
            k = re.sub(r"\s", "", str(b.get("key") or ""))
            if k and not re.fullmatch(r"(sk_)?[A-Za-z0-9]{20,80}", k):
                return {"msg": "Это не похоже на ключ ElevenLabs"}
            settings_set_office("ELEVENLABS_KEY", k)
            eleven_env()
            studio_ws.ELEVEN["at"] = 0
            return {"msg": "Ключ ElevenLabs сохранён — голоса ElevenLabs появятся в подборе" if k else "Ключ ElevenLabs удалён"}
        if path == "pixabay_key":       # бесплатный ключ стока; храним зашифрованным, сразу проверяем живым поиском
            k = re.sub(r"\s", "", str(b.get("key") or ""))
            if k and not re.fullmatch(r"\d{4,12}-[A-Za-z0-9]{15,60}", k):
                return {"msg": "Это не похоже на ключ Pixabay (он вида 12345678-abc…)"}
            settings_set_office("PIXABAY_KEY", k)
            if not k:
                return {"msg": "Ключ Pixabay удалён"}
            studio_ws.tool_test("stock")
            return {"msg": "Ключ Pixabay сохранён — проверяю его"}
        if path == "openai_tts_key":    # ключ OpenAI для озвучки; храним зашифрованным, назад не показываем
            k = re.sub(r"\s", "", str(b.get("key") or ""))
            if k and not re.fullmatch(r"sk-[A-Za-z0-9_\-]{20,200}", k):
                return {"msg": "Это не похоже на ключ OpenAI (начинается с sk-)"}
            settings_set_office("OPENAI_TTS_KEY", k)
            eleven_env()
            return {"msg": "Ключ OpenAI сохранён — голоса OpenAI появятся в подборе" if k else "Ключ OpenAI удалён"}
        if path == "gemini_tts_key":    # ключ Gemini для озвучки; храним зашифрованным, назад не показываем
            k = re.sub(r"\s", "", str(b.get("key") or ""))
            if k and not re.fullmatch(r"[A-Za-z0-9_\-.]{30,160}", k):
                return {"msg": "Это не похоже на ключ Gemini"}
            settings_set_office("GEMINI_TTS_KEY", k)
            eleven_env()
            return {"msg": "Ключ Gemini сохранён — голоса Gemini появятся в подборе" if k else "Ключ Gemini удалён"}
        if path == "voice_state":
            return W.voice_test_state(b.get("ws", ""))
        if path == "cover_upload":      # своя обложка ролика
            return {"msg": W.cover_upload(b.get("ws", ""), b.get("id", ""), b.get("img", ""))}
        if path == "cover_gen":         # агент рисует обложку по пожеланию владельца (до минуты)
            return {"msg": W.cover_generate(b.get("ws", ""), b.get("id", ""), str(b.get("hint") or "")[:500])}
        if path == "cover_reset":       # вернуть обложку, которую сделал агент
            return {"msg": W.cover_reset(b.get("ws", ""), b.get("id", ""))}
        if path == "more":              # допубликация: каких роликов нет в какой соцсети и что запланировано
            return repost.view(b.get("ws", ""))
        if path == "banners":
            w_ = W.ws_get(b.get("ws", ""))
            return {"list": banners.view(w_) if w_ else [], "test": (W.STATE.get("adtest") or {}).get(b.get("ws", "")) or {}}
        if path == "banners_set":
            return {"msg": banners.save(b.get("ws", ""), b.get("list"))}
        if path == "banner_del":
            return {"msg": banners.remove(b.get("ws", ""), str(b.get("id") or ""))}
        if path == "banner_test":
            return banners.test(b.get("ws", ""))
        if path == "banner_item":       # поставить баннеры в готовый ролик или убрать их из него
            return {"msg": banners.item_act(b.get("ws", ""), b.get("id", ""), str(b.get("act") or "on"))}
        if path == "more_plan":
            return {"msg": repost.plan(b.get("ws", ""), b.get("net", ""), [str(x) for x in b.get("ids") or []], b.get("per_day") or 2,
                                       b.get("times"), str(b.get("order") or "old"))}
        if path == "more_act":
            return {"msg": repost.act(b.get("ws", ""), b.get("id", ""), b.get("net", ""), b.get("act", ""), str(b.get("text") or ""))}
        if path == "pub_text":
            return dict(W.publish_text(b.get("ws", ""), b.get("id", "")), net_texts=W.nets_view(b.get("ws", ""), b.get("id", "")), titles=W.titles_of(b.get("ws", ""), b.get("id", "")))
        if path == "pub_titles":        # пять названий на выбор (до минуты)
            return W.titles_generate(b.get("ws", ""), b.get("id", ""), str(b.get("hint") or "")[:500])
        if path == "pub_title_set":
            return {"msg": W.title_set(b.get("ws", ""), b.get("id", ""), b.get("title", ""))}
        if path == "pub_text_set":
            return {"msg": W.publish_text_set(b.get("ws", ""), b.get("id", ""), b.get("data") or {})}
        if path == "pub_text_gen":      # SMM-агент пишет описание (до минуты) — отвечаем, когда готово
            return {"msg": W.desc_generate(b.get("ws", ""), b.get("id", ""), str(b.get("hint") or "")[:500])}
        if path == "hero_set":          # главный персонаж цеха: включить, имя, описание
            return {"msg": W.ws_update(b.get("ws", ""), {"hero": b.get("hero") or {}}) and "Сохранено"}
        if path == "hero_upload":       # картинка героя с ПК — образец для художника
            return {"msg": W.hero_upload(b.get("ws", ""), b.get("img", ""))}
        if path == "hero_sketch":       # художник рисует эскиз героя на одобрение
            wid_ = b.get("ws", "")
            w_ = W.ws_get(wid_)
            if not w_:
                return {"msg": "Нет такого цеха"}
            if W.hero_of(w_).get("busy"):
                return {"msg": "Художник уже рисует — подожди пару минут"}
            W.hero_set(wid_, on=True, busy=True, status="drawing")
            threading.Thread(target=W.hero_sketch, args=(wid_, str(b.get("comment") or "")[:1000]), daemon=True).start()
            return {"msg": "Художник рисует эскиз главного персонажа — пришлю, когда будет готово"}
        if path == "hero_approve":
            return {"msg": W.hero_approve(b.get("ws", ""), str(b.get("style") or ""))}
        if path == "hero_redraw":       # тот же герой в других стилях рисовки
            st = b.get("styles") if isinstance(b.get("styles"), list) else []
            return {"msg": W.hero_redraw(b.get("ws", ""), [str(x) for x in st], str(b.get("comment") or "")[:1000])}
        if path == "hero_look_del":
            return {"msg": W.hero_look_del(b.get("ws", ""), str(b.get("style") or ""))}
        if path == "idea_style":
            return {"msg": W.idea_style(b.get("ws", ""), b.get("id", ""), str(b.get("style") or ""))}
        if path == "hero_off":
            W.hero_set(b.get("ws", ""), on=False)
            return {"msg": "Главный персонаж отключён — цех придумывает героев сам"}
        if path == "hero_pin":          # закрепить героя по картинке из готового ролика
            return {"msg": W.hero_pin(b.get("ws", ""), b.get("id", ""), b.get("f", ""), b.get("name", ""))}
        if path == "ideas":
            w_ = W.ws_get(b.get("ws", ""))
            return {"ideas": W.ideas(w_["id"]) if w_ else [], "mode": (w_ or {}).get("ideas_mode") or "auto"}
        if path == "idea_add":          # идея владельца — сразу одобрена, цех возьмёт по очереди (или сразу, start=True)
            if not W.ws_get(b.get("ws", "")) or not str(b.get("title") or "").strip():
                return {"msg": "Напиши название ролика"}
            x = W.idea_add(b["ws"], str(b["title"]), str(b.get("pitch") or ""), "owner", "approved", str(b.get("style") or ""), str(b.get("format") or ""))
            if b.get("start"):
                return {"msg": W.idea_set(b["ws"], x["id"], "start")}
            return {"msg": "Идея добавлена — цех возьмёт её в работу по очереди"}
        if path == "idea_format":
            return {"msg": W.idea_format(b.get("ws", ""), b.get("id", ""), str(b.get("format") or ""))}
        if path == "idea_set":
            st = b.get("status", "")
            if st not in ("approved", "rejected", "delete", "start", "proposed", "first", "first_off"):
                return {"msg": "Неизвестное действие"}
            return {"msg": W.idea_set(b.get("ws", ""), b.get("id", ""), st)}
        if path == "ideas_gen":         # агенты придумывают идеи — фоном, владелец потом одобряет
            wid_ = b.get("ws", "")
            if not W.ws_get(wid_):
                return {"msg": "Нет такого цеха"}
            threading.Thread(target=W.ideas_generate, args=(wid_, max(1, min(10, int(b.get("n") or 5))), str(b.get("hint") or "")[:500]),
                             daemon=True).start()
            return {"msg": "Агенты придумывают идеи — через минуту появятся в списке"}
        if path == "tg_link":           # одноразовая ссылка: бот активации привяжет этот офис к Telegram владельца
            r = notify_call("/api/notify/link")
            if re.fullmatch(r"https://t\.me/\w+\?start=n_[a-z0-9]+", r.get("url", "")):
                webbrowser.open(r["url"])
            return {"msg": "Открываю Telegram — нажми там «Запустить» (Start)" if r.get("ok") else r.get("msg", "не получилось"),
                    "url": r.get("url", ""), "linked": r.get("linked", False)}
        if path == "tg_status":
            r = notify_call("/api/notify/status")
            return {"linked": bool(r.get("linked")), "msg": r.get("msg", "")}
        if path == "tg_test":
            r = notify_call("/api/notify/send", {"text": "🔔 <b>Проверка уведомлений</b>\nТак будут выглядеть сообщения цехов, когда нужна твоя проверка."})
            return {"msg": "Отправил проверочное сообщение в Telegram" if r.get("ok") else r.get("msg", "не получилось")}
        if path == "new_item":          # пустая карточка под загрузку файлов (запуск — action=start)
            wid_ = b.get("ws", "")
            if not W.ws_get(wid_):
                return {"msg": "Нет такого цеха"}
            try:                                 # брошенные черновики загрузки (окно закрыли, не нажав «В работу») — в корзину
                for old in W.items(wid_):
                    if old.get("draft") and old.get("status") == "paused" and time.time() - W.item_dir(wid_, old["id"]).stat().st_mtime > 86400:
                        W.action(wid_, old["id"], "delete")
            except Exception:
                pass
            it = W.item_new(wid_, b.get("text", ""), "upload", status="paused")   # сразу «пауза»: рабочий не схватит до «В работу»
            it["draft"] = True
            W.item_save(wid_, it)
            return {"id": it["id"]}
        if path in ("niche", "design") and (r := niche.post(path, b)) is not None:      # подбор ниши; «найди популярную нишу» — сначала цифры, потом цех
            return r
        if path == "design":
            return {"job": W.design(b.get("text", ""), b.get("base", ""), b.get("ws", ""), str(b.get("ex") or ""))}
        if path == "learn":             # обучение ИИ: всё, что делают кнопки страницы
            return learn.act(b)
        if path == "ex_drop":           # убрать кадр примера, пока цех ещё не создан
            return examples.drop(str(b.get("ex") or ""), str(b.get("name") or ""))
        if path == "stats_now":         # «Обновить» у просмотров цеха
            return {"msg": chan_stats.now_(b.get("ws", ""))}
        if path == "watch_last":        # «Нарезать последнюю»: не ждать новой трансляции
            return {"msg": streams.last(b.get("ws", ""), b.get("url", ""))}
        if path == "watch_air":         # резать прямо во время эфира
            return {"msg": streams.air_set(b.get("ws", ""), b.get("url", ""), bool(b.get("on")))}
        if path == "cuts":              # нарезанные стримы: ещё ролики / сколько с одного / убрать список
            return {"msg": cuts.act(b.get("ws", ""), b.get("act", ""), str(b.get("key") or ""), b.get("n"))}
        if path == "payout":            # выплаты за просмотры: забрал / вернуть / не следить
            return {"msg": payouts.act(b.get("ws", ""), str(b.get("k") or ""), b.get("act", ""))}
        if path == "template":
            t = W.TEMPLATES.get(b.get("key", ""))
            return {"data": W._with_plan(dict(t))} if t else {"msg": "Нет такого шаблона"}
        if path == "dist_build":
            bg(office_dist.dist_build, b.get("notes", ""))
            return {"msg": "Собираю чистую версию офиса (без паролей и личных данных)… статус — ниже через минуту"}
        if path == "dist_publish":
            bg(office_dist.publish, b.get("notes", ""))
            return {"msg": "Собираю и публикую обновление… статус — ниже через 1–3 минуты"}
        if path == "dist_installer":
            bg(office_dist.build_installer, b.get("notes", ""))
            return {"msg": "Собираю установщик (в первый раз ещё поставлю Inno Setup) — 2–5 минут, статус ниже"}
        if path == "news_add":
            return {"msg": office_dist.add_news(b.get("text", ""))}
        if path == "dist_test":
            bg(lambda: office_dist.STATE.update(msg=office_dist.dist_test()))
            return {"msg": "Собираю чистый офис и запускаю его рядом (порт 8766)… через минуту откроется новое окно браузера"}
        if path == "migrate_now":
            threading.Thread(target=layout_migrate, daemon=True).start()
            return {"msg": "Переезд запущен"}
        if path == "dist_check":
            return {"msg": json.dumps(office_dist.check(force=True), ensure_ascii=False)[:300]}
        if path == "dist_apply":
            bg(office_dist.apply)
            return {"msg": "Ставлю обновление — офис перезапустится сам"}
        if path == "shelf":                 # склад: полки, что в каком цехе работает; подключить, отключить, назначить специалиста
            import shelf
            if b.get("act") == "person":
                return shelf.person(b.get("ws", ""), int(b.get("stage") or 0), str(b.get("id") or ""))
            if b.get("act") in ("on", "off", "auto"):
                return shelf.put(b.get("ws", ""), str(b.get("id") or ""), b["act"], str(b.get("text") or ""))
            return shelf.view()
        if path == "tool_install":
            return {"msg": W.tool_install(b.get("id", "")), "state": W.STATE.get("install", "")}
        if path == "tool_test":
            return {"msg": W.tool_test(b.get("id", "")), "state": W.STATE.get("tooltest", "")}
        if path == "tool_github":
            return {"msg": W.tool_add_github(b.get("url", ""), b.get("note", ""))}
        if path == "login":
            wid = b.get("ws", "")
            if not W.ws_get(wid):
                return {"msg": "Нет такого цеха"}
            fn = {"tiktok": tiktok_login, "youtube": youtube_login, "instagram": ws_ig_login}.get(str(b.get("platform")))
            return {"msg": social_login(b["platform"], wid, fn)} if fn else {"msg": "Неизвестная соцсеть"}
        return {"msg": "?"}
    except Exception as e:
        return {"msg": f"Ошибка: {e}"}



# ---------------------------------------------------------------- переезд: всё офисное — в одну папку F:\ai_office
# агенты → agents\<id>, старая ai_office_patch → _old. Пути в базах, json и настройках
# переписываются; агенты на минуту останавливаются и сами запускаются снова. Неудачный перенос папки — она остаётся где была.
MIGRATE = {"on": False, "log": []}


def _mig(msg: str):
    MIGRATE["log"].append(f"{dt.datetime.now():%H:%M:%S} {msg}")
    log("📦 переезд: " + msg)


def layout_migrate():
    try:
        _layout_migrate()
    except Exception as e:
        import traceback
        _mig(f"ошибка: {type(e).__name__}: {e} | {traceback.format_exc()[-400:]}")
        MIGRATE["on"] = False


def _layout_migrate():
    """Готовит план и передаёт его migrate_helper.py: тот ждёт, пока офис закроется (офис может работать из папки
    агента), переносит папки, переписывает пути и запускает офис снова."""
    if MIGRATE["on"]:
        return
    agents = load_agents()
    moves, extra = [], []
    for a in agents:
        src, dst = Path(a["folder"]), BASE / "agents" / a["id"]
        try:
            src.resolve().relative_to(BASE.resolve())
            continue
        except ValueError:
            pass
        if src.exists():
            moves.append([str(src), str(dst)])
        elif dst.exists():
            extra.append([str(src), str(dst)])        # уже перенесена, а пути ещё старые
    old_dirs = [[str(BASE.parent / "ai_office_patch"), str(BASE / "_old" / "ai_office_patch")]] \
        if (BASE.parent / "ai_office_patch").exists() else []
    if not moves and not extra and not old_dirs:
        ometa("layout_v1", "done")
        return
    if any(agent_held(a) for a in agents) or WORK["n"] > 1:
        _mig("офис занят (длинный ролик или задача) — перенесу позже")
        threading.Timer(1800, layout_migrate).start()
        return
    MIGRATE["on"] = True
    if TT_LOCK.locked():
        _mig("жду, пока закончится загрузка в TikTok/YouTube…")
    if not TT_LOCK.acquire(timeout=1800):
        MIGRATE["on"] = False
        _mig("TikTok/YouTube заняты — попробую позже")
        threading.Timer(1800, layout_migrate).start()
        return
    for a in agents:
        if agent_pids(a):
            stop_agent(a, keep_want=True)
    plan = {"base": str(BASE), "office_pid": os.getpid(), "moves": moves, "extra": extra, "old_dirs": old_dirs}
    pf = BASE / "migrate_plan.json"
    pf.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    # питон для помощника — не из переносимых папок
    cands = [BASE / "tts" / "venv" / "Scripts" / "python.exe", Path(getattr(sys, "_base_executable", "") or sys.executable)]
    py = next((str(c) for c in cands if c.exists() and not any(str(c).lower().startswith(m[0].lower()) for m in moves)), None)
    if not py:
        TT_LOCK.release()
        MIGRATE["on"] = False
        _mig("нет подходящего Python для переезда — отменил")
        return
    _mig("план: " + "; ".join(f"{o} → {n}" for o, n in moves + old_dirs) + " — офис закроется на 1–3 минуты и запустится сам")
    subprocess.Popen([py, str(BASE / "migrate_helper.py"), str(pf)], cwd=str(BASE), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=(0x00000008 | 0x00000200 | 0x08000000) if IS_WIN else 0)
    save_runtime()
    threading.Timer(2.0, lambda: os._exit(0)).start()


def patch_agent_login():
    """Разовый безопасный патч ранее созданных агентов: вход в Instagram шёл только по sessionid и падал,
    когда сессия протухала. Добавляем вход по логину/паролю. Трогаем только этот участок кода — брендинг,
    настройки, данные и ролики не затрагиваются."""
    OLD = (
        '        if C.ig_sessionid:\n'
        '            cl.login_by_sessionid(C.ig_sessionid)\n'
        '        else:\n'
        '            if not (C.ig_username and C.ig_password):\n'
        '                sys.exit("Впиши IG_USERNAME и IG_PASSWORD нового аккаунта в settings.txt")\n'
        '            try:\n'
        '                cl.login(C.ig_username, C.ig_password)\n'
        '            except TwoFactorRequired:\n'
        '                cl.login(C.ig_username, C.ig_password, verification_code=input("Код 2FA: ").strip())\n'
    )
    NEW = (
        '        def by_password():\n'
        '            if not (C.ig_username and C.ig_password):\n'
        '                sys.exit("Сессия Instagram истекла. Впиши логин и пароль аккаунта в окне входа и нажми «Войти заново».")\n'
        '            try:\n'
        '                cl.login(C.ig_username, C.ig_password)\n'
        '            except TwoFactorRequired:\n'
        '                cl.login(C.ig_username, C.ig_password, verification_code=input("Код из приложения (2FA): ").strip())\n'
        '\n'
        '        if C.ig_sessionid:\n'
        '            try:\n'
        '                cl.login_by_sessionid(C.ig_sessionid)\n'
        '            except Exception as e:\n'
        '                log.info(f"Instagram: сохранённая сессия больше не действует ({type(e).__name__}); вхожу по логину и паролю")\n'
        '                by_password()\n'
        '        else:\n'
        '            by_password()\n'
    )
    for a in load_agents():
        for name in ("comedy.py", "agent.py"):
            p = Path(a["folder"]) / name
            try:
                if not p.exists():
                    continue
                s = p.read_text(encoding="utf-8", errors="replace")
                if OLD in s and NEW not in s:
                    p.write_text(s.replace(OLD, NEW), encoding="utf-8")
                    log(f"{a.get('name', '?')}: исправлен вход в Instagram ({name})")
            except Exception as e:
                log(f"патч входа {name} для {a.get('name', '?')}: {e}")


AGENT_SECRETS_BLOCK = (
    'def _office_secrets():\n'
    '    """Пароли и сессии, которые офис хранит зашифрованными (dpapi:…), — расшифровываем на этом ПК."""\n'
    '    try:\n'
    '        sys.path.append(str(Path(__file__).resolve().parents[2]))\n'
    '        import secure as _sec\n'
    '        for _k, _v in list(os.environ.items()):\n'
    '            if _v.startswith("dpapi:"):\n'
    '                os.environ[_k] = _sec.dec(_v)\n'
    '    except Exception as _e:\n'
    '        print(f"не удалось расшифровать настройки: {_e}")\n'
    '\n'
    '\n'
    '_office_secrets()\n'
    '\n'
    '\n'
)


def patch_agent_secrets():
    """Офис пишет пароль и sessionid Instagram в настройки агента зашифрованными (dpapi:…), а агенты читали их как есть —
    Instagram получал шифр вместо sessionid («Invalid sessionid»). Добавляем агенту расшифровку при запуске.
    Трогаем только место перед def env(…); настройки, данные и ролики не затрагиваются."""
    for a in load_agents():
        for name in ("comedy.py", "agent.py"):
            p = Path(a["folder"]) / name
            try:
                if not p.exists():
                    continue
                raw = p.read_bytes()
                crlf = b"\r\n" in raw
                s = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
                if "_office_secrets" in s or s.count("\ndef env(") != 1 or "from pathlib import Path" not in s:
                    continue
                s = s.replace("\ndef env(", "\n" + AGENT_SECRETS_BLOCK + "def env(", 1)
                p.write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))
                log(f"{a.get('name', '?')}: агент теперь читает зашифрованные пароли и sessionid ({name})")
            except Exception as e:
                log(f"патч расшифровки {name} для {a.get('name', '?')}: {e}")


STOP_FLAG = BASE / "runtime" / "stopped.flag"
CRASH: dict = {}


def crash_guard():
    """Офис не должен падать молча. Ошибка в любом потоке → в журнал и data/crash.log; падение самого Python
    (вылет) → стеки всех потоков в crash.log; завис (не отвечает дольше 1,5 мин) → стеки в crash.log и перезапуск."""
    import faulthandler, traceback
    try:
        (BASE / "data").mkdir(exist_ok=True)
        cf = BASE / "data" / "crash.log"
        if cf.exists() and cf.stat().st_size > 2_000_000:
            cf.replace(cf.with_suffix(".old.log"))
        f = open(cf, "a", encoding="utf-8")
        f.write(f"\n=== старт офиса {dt.datetime.now():%d.%m %H:%M:%S} pid {os.getpid()} ===\n")
        f.flush()
        faulthandler.enable(f, all_threads=True)
        CRASH["f"] = f
    except Exception:
        return

    def _dump(head: str, exc=None):
        try:
            f.write(f"\n--- {dt.datetime.now():%d.%m %H:%M:%S} {head}\n")
            if exc:
                traceback.print_exception(*exc, file=f)
            f.flush()
        except Exception:
            pass

    def _eh(t, v, tb):
        log(f"⚠️ сбой офиса: {t.__name__}: {str(v)[:200]} (подробности в data/crash.log)")
        _dump("необработанная ошибка", (t, v, tb))
    sys.excepthook = _eh

    def _teh(a):
        if a.exc_type is SystemExit:
            return
        log(f"⚠️ сбой в фоне ({a.thread.name if a.thread else '?'}): {a.exc_type.__name__}: {str(a.exc_value)[:200]}")
        _dump(f"ошибка в потоке {a.thread.name if a.thread else '?'}", (a.exc_type, a.exc_value, a.exc_traceback))
    threading.excepthook = _teh
    CRASH["dump"] = _dump


def hang_watch():
    """Сам себя проверяет: сервер офиса не отвечает ~1,5 минуты — записываем, где застряли потоки, и перезапускаемся."""
    import faulthandler
    time.sleep(60)
    miss = 0
    while True:
        time.sleep(15)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/whoami", timeout=15).read()
            miss = 0
        except Exception:
            miss += 1
        if miss >= 5:
            log("⚠️ офис завис (не отвечает больше минуты) — записываю причину в data/crash.log и перезапускаюсь")
            try:
                CRASH["dump"]("ЗАВИС — стеки всех потоков:")
                faulthandler.dump_traceback(CRASH["f"], all_threads=True)
                CRASH["f"].flush()
            except Exception:
                pass
            respawn()
            return


def ensure_tray():
    """После перезапуска офиса значок у часов должен быть на месте (если его нет — поднимаем; второй не появится)."""
    if not IS_WIN or not (BASE / "launcher.pyw").exists():
        return
    try:
        mark = BASE / "runtime" / "tray.ver"           # значок прошлой версии не умеет сторожить офис для телефона — меняем его
        if not mark.exists():
            _kill_tray()
            time.sleep(1)
        exe = Path(sys.executable)
        pw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
        subprocess.Popen([str(pw), str(BASE / "launcher.pyw"), "--tray"], cwd=str(BASE), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x00000008 | 0x08000000)
    except Exception as e:
        log(f"значок у часов: {e}")


def main():
    crash_guard()
    try:
        eleven_env()
        __import__("ai_team").load()
    except Exception:
        pass
    try:
        STOP_FLAG.unlink(missing_ok=True)
    except Exception:
        pass
    try:                       # язык, выбранный в установщике
        lf = BASE / "runtime" / "install_lang.txt"
        if lf.exists():
            settings_set_office("UI_LANG", "uk" if lf.read_text(encoding="utf-8-sig", errors="replace").strip() == "uk" else "ru")
            lf.unlink()
    except Exception as e:
        log(f"язык из установщика: {e}")
    try:
        patch_agent_login()
    except Exception as e:
        log(f"патч входа агентов: {e}")
    try:
        patch_agent_secrets()
    except Exception as e:
        log(f"патч расшифровки агентов: {e}")
    try:
        n_ = encrypt_office_secrets()
        if n_:
            log(f"🔒 зашифровал секреты в settings.txt офиса: {n_} шт. (Windows DPAPI — работают только на этом ПК)")
        office_license.protect_private()
    except Exception as e:
        log(f"шифрование секретов: {e}")
    load_agents()
    load_runtime()
    locked = not license_ok()
    # сначала порт, потом цеха: второй офис, запущенный рядом, раньше успевал начать публикацию и лишь потом замечал, что он второй
    srv = None
    for attempt in range(8 if "--no-browser" in sys.argv else 1):   # при перезапуске старый офис ещё закрывается
        try:
            srv = OfficeServer(("127.0.0.1", PORT), Handler)
            break
        except OSError:
            time.sleep(1)
    if srv is None:
        if "--no-browser" in sys.argv:
            return
        log("Офис уже открыт — показываю его в браузере (второй офис не запускаю)")
        webbrowser.open(f"http://localhost:{PORT}")
        return
    studio_ws.setup(globals())
    jarvis.O = globals()
    threading.Thread(target=jarvis.cleanup_old, args=(BASE,), daemon=True).start()
    if not locked:
        pcload.O.update(log=log, names=load_names, gpu=studio_ws.gpu_real, venvs=lambda: [studio_ws.TOOLS / "venv", *(Path(a["folder"]) / "venv" for a in load_agents())])
        pcload.start()
        studio_ws.start()
    office_dist.setup(globals())
    admin_panel.O.update(office_dist=office_dist, office_license=office_license)
    if ometa("dist_self") != "done":          # этот офис — источник обновлений, сам себя не обновляет
        ometa("dist_self", "done")
        if (BASE / "agents.json").exists() and any(a["id"] in ("rehab", "comedy") for a in load_agents()):
            settings_set_office("UPDATE_SOURCE", "self")
    office_dist.start()
    if ometa("layout_v1") not in ("done", "partial") and read_settings(SETTINGS).get("LAYOUT_MIGRATE", "1") != "0":
        threading.Thread(target=lambda: (time.sleep(90), layout_migrate()), daemon=True).start()
    log(f"ИИ-офис открыт: http://localhost:{PORT}  (закрыть — Ctrl+C)")
    if locked:      # не активирован: только экран активации (и проверка обновлений)
        log("офис не активирован — жду ключ")
        if "--no-browser" not in sys.argv:
            threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
        threading.Thread(target=code_watcher, daemon=True).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        return
    def _lic_watch():
        wait = min(600, office_license.next_check())
        while True:
            time.sleep(wait)
            wait = 12 * 3600
            try:
                office_license.online_check()
                if not office_license.status()["active"]:
                    log("лицензия больше не действует — офис переходит на экран активации")
                    LICENSE["ok"] = False
                    for a in load_agents():
                        if agent_pids(a):
                            stop_agent(a, keep_want=True)
                    respawn()
                    return
                wait = office_license.next_check()
            except Exception:
                pass
    threading.Thread(target=_lic_watch, daemon=True).start()
    threading.Thread(target=net_watch, daemon=True).start()
    if read_settings(SETTINGS).get("AUTOSTART_AGENTS", "1") == "1":
        fresh = "--no-browser" not in sys.argv     # start_office.bat (а не обновление офиса на лету)
        # базы агентов → WAL даже у уже работающих агентов (они переживают обновление офиса): в фоне, чтобы не держать старт.
        # В WAL офис, агент и воркеры нарезки не блокируют друг друга → уходит «database is locked».
        bg(lambda: [ensure_wal(a) for a in load_agents() if Path(a["folder"]).exists()])
        for a in load_agents():      # запуск офиса через start_office.bat = запуск всех агентов
            if not Path(a["folder"]).exists() or agent_pids(a):
                continue
            if fresh or ometa(f"want:{a['id']}") != "0":    # при обновлении — не трогаем выключенных «Стопом»
                log(start_agent(a))
    token = read_settings(SETTINGS).get("TG_BOT_TOKEN", "")
    holder = BOT
    if token:
        holder["bot"] = Bot(token)
        threading.Thread(target=holder["bot"].loop, daemon=True).start()
    else:
        log("Telegram-бот выключен — впиши TG_BOT_TOKEN в settings.txt, чтобы управлять с телефона")
    threading.Thread(target=staff_loop, args=(holder,), daemon=True).start()
    threading.Thread(target=notify_loop, daemon=True).start()
    threading.Thread(target=code_watcher, daemon=True).start()
    threading.Thread(target=hang_watch, daemon=True, name="hang_watch").start()
    threading.Timer(5, ensure_tray).start()
    threading.Timer(8, winicon.refresh, args=(log,)).start()       # новый знак — на ярлыки и открытое окно
    phone_link.start(globals())
    chan_stats.start(globals())
    start_channel_bots()
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log("Офис закрыт. Агенты продолжают работать в своих окнах.")
    except BaseException as e:            # сервер упал — не молча: записываем и поднимаемся заново
        log(f"⚠️ сервер офиса упал: {type(e).__name__}: {str(e)[:200]} — перезапускаюсь")
        try:
            CRASH["dump"]("сервер упал", sys.exc_info())
        except Exception:
            pass
        respawn()
        time.sleep(3)


if __name__ == "__main__":
    main()
# reload 03.12 01:05
# reload 04.12 18:40 changelog+help
