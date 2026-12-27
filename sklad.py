"""Склад: установка, проверка и подключение инструментов цехов.

Все установки идут одной очередью в фоне. После каждой инструмент проверяется настоящим коротким прогоном: прошёл — цеха начинают
им пользоваться сами (studio_ws.tools_text), не прошёл — карточка показывает причину и кнопку «Починить», а цехам он не предлагается."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import pcload
import studio_ws as W

NT = os.name == "nt"
BASE, TOOLS, NOWIN = W.BASE, W.TOOLS, W.NOWIN
DB = TOOLS / "sklad.json"
OWN = BASE / "tools"                                  # сюда ставим программы: систему не трогаем, права администратора не нужны
JOBS: dict[str, dict] = {}                            # id → {"state": "queue|work|ok|bad", "msg", "at"}
QUEUE: list[tuple[str, bool]] = []
LOCK = threading.RLock()
RUN = {"on": False}


class Fail(Exception):
    """Понятная владельцу причина"""


def db() -> dict:
    return W.rj(DB, {}) or {}


def db_set(tid: str, **kw):
    with LOCK:
        d = db(); d[tid] = {**d.get(tid, {}), **kw}; W.wj(DB, d)


# ─────────────────────────────────────────── общие кирпичики

def add_path(p: Path):
    s = str(p)
    if p.exists() and s.lower() not in [x.lower() for x in os.environ.get("PATH", "").split(os.pathsep)]:
        os.environ["PATH"] = s + os.pathsep + os.environ.get("PATH", "")


def own_paths():
    """Программы склада видны офису и всем его сотрудникам сразу и после перезапуска"""
    for d in (OWN / "ffmpeg" / "bin", OWN / "node", OWN / "node" / "bin", Path(r"C:\Program Files\nodejs") if NT else OWN / "_"):
        add_path(d)


def shell_exe() -> Path | None:
    """Браузер для рендера, который скачал Remotion"""
    n = "chrome-headless-shell.exe" if NT else "chrome-headless-shell"
    return next((p for p in (W.remotion_dir() / "node_modules" / ".remotion").rglob(n) if p.is_file()), None)


def own_browser():
    """Нет своего браузера — Remotion рендерит в Chrome или Edge этого ПК"""
    if shell_exe():
        os.environ.pop("REMOTION_BROWSER", None)
        return
    pf = [Path(os.environ.get(k) or "_") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    c = [d / x for x in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe") for d in pf] if NT else [Path(shutil.which(x) or "_") for x in ("google-chrome", "chromium", "chromium-browser")]
    b = next((p for p in c if p.is_file()), None)
    if b:
        os.environ["REMOTION_BROWSER"] = str(b)


def refresh_path():
    """После установщиков Windows новый PATH лежит в реестре, а запущенный офис его не видит"""
    if not NT:
        return
    try:
        import winreg
        for root, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"), (winreg.HKEY_CURRENT_USER, "Environment")):
            with winreg.OpenKey(root, key) as k:
                for p in os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]).split(";"):
                    if p.strip():
                        q = p.strip()
                        if q.lower() not in [x.lower() for x in os.environ.get("PATH", "").split(";")]:
                            os.environ["PATH"] = os.environ.get("PATH", "") + ";" + q
    except OSError:
        pass


class Job:
    """Одна установка: сообщения на карточку и журнал tools/<id>_install.log"""

    def __init__(self, tid):
        self.id = tid; self.log = OWN / f"{tid}_install.log"; self.log.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.log, "a", encoding="utf-8")                    # noqa: SIM115 — закрываем в done()

    def say(self, m, state="work"):
        JOBS[self.id] = {"state": state, "msg": m, "at": time.time()}
        W.STATE["install"] = ("⏳ " if state == "work" else "") + f"{name_of(self.id)}: {m}"
        if "%" not in m:
            self.fh.write(time.strftime("%d.%m %H:%M:%S  ") + m + "\n"); self.fh.flush()

    def sh(self, cmd, cwd=None, env=None, timeout=1800, ok=False) -> int:
        cmd = [str(c) for c in cmd]
        if NT and (cmd[0].lower() in ("npm", "npx") or cmd[0].lower().endswith((".cmd", ".bat"))):
            cmd = ["cmd", "/c", *cmd]
        self.fh.write("$ " + " ".join(cmd) + "\n"); self.fh.flush()
        try:
            r = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, stdout=self.fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=timeout, creationflags=NOWIN).returncode
        except FileNotFoundError:
            r = 127
        except subprocess.TimeoutExpired:
            r = 124
        if ok and r:
            raise Fail("не поставилось: " + self.tail())
        return r

    def tail(self):
        try:
            ls = [x.strip() for x in self.log.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip() and not x.startswith("$ ")]
            bad = [x for x in ls[-40:] if re.search(r"error|ошибк|failed|denied|not found|unable|ENOTFOUND|ETIMEDOUT", x, re.I)]
            net = [x for x in bad if re.search(r"ENOTFOUND|ETIMEDOUT|ECONNRE|getaddrinfo|dns error", x)]
            if net:
                h = re.search(r"(?:ENOTFOUND|ETIMEDOUT|ECONNREFUSED|hostname:)\s+'?([\w.-]+\.\w+)", " ".join(net + ls[-12:]))
                return "нет связи с сервером" + (f" {h[1]}" if h else "") + ". Включи VPN или попробуй позже"
            return (bad or ls or ["подробности в журнале"])[-1][:220]
        except OSError:
            return "подробности в журнале"

    def get(self, urls, dst: Path, what: str, min_size=1000):
        """Скачать файл: несколько адресов, повтор, процент на карточке"""
        dst.parent.mkdir(parents=True, exist_ok=True); err = ""
        for url in [urls] if isinstance(urls, str) else urls:
            for _ in range(2):
                tmp = dst.with_name(dst.name + ".part")
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ai-office"}), timeout=60) as r, open(tmp, "wb") as f:
                        total, got = int(r.headers.get("Content-Length") or 0), 0
                        while ch := r.read(1 << 18):
                            f.write(ch); got += len(ch)
                            pcload.pace(len(ch))
                            if total:
                                self.say(f"скачиваю {what}: {got * 100 // total}% ({got >> 20} из {total >> 20} МБ)")
                    if total and got != total or got < min_size:
                        raise OSError("файл пришёл не целиком")
                    tmp.replace(dst)
                    return dst
                except Exception as e:
                    err = str(e)[:140]; tmp.unlink(missing_ok=True); self.fh.write(f"{url}: {err}\n")
        raise Fail(f"не скачалось: {what} — {err}. Проверь интернет и нажми ещё раз")

    def pip(self, *pkgs):
        """Пакеты в Python студии"""
        if not W._py_works(W.studio_py()):
            self.say("готовлю Python студии…")
            if W.STATE["setup"].startswith("⏳"):
                t0 = time.time()
                while W.STATE["setup"].startswith("⏳") and time.time() - t0 < 2400:
                    time.sleep(3)
            if not W._py_works(W.studio_py()):
                shutil.rmtree(TOOLS / "venv", ignore_errors=True); W._setup_venv()
            if not W._py_works(W.studio_py()):
                raise Fail("Python студии не поставился — см. workshops/_tools/setup.log")
        if pkgs and W._pip_studio(list(pkgs), self.fh):
            raise Fail("пакеты не поставились: " + self.tail())

    def winget(self, pid):
        if not NT:
            return
        for verb in ("install", "upgrade"):
            self.sh(["winget", verb, "--id", pid, "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements"])
        refresh_path()

    def done(self):
        self.fh.close()


def py(code: str, exe=None, timeout=300, env=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe or W.studio_py()), "-X", "utf8", "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=NOWIN, cwd=str(TOOLS), env=env)


def must(r: subprocess.CompletedProcess, what="проверка"):
    if r.returncode:
        ls = [x for x in ((r.stderr or "") + "\n" + (r.stdout or "")).strip().splitlines() if x.strip()]
        raise Fail(f"{what}: {(ls or ['нет ответа'])[-1][:220]}")
    return r


def imports(*mods):
    must(py("import " + ", ".join(mods)), "не загружается")


def unzip_top(src: Path, dst: Path):
    """Архив с одной папкой внутри → содержимое в dst"""
    tmp = dst.with_name(dst.name + "_unz"); shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
    if src.suffix == ".zip":
        with zipfile.ZipFile(src) as z:
            z.extractall(tmp)
    else:
        with tarfile.open(src) as z:
            try:
                z.extractall(tmp, filter="data")
            except TypeError:                              # Python без фильтров распаковки
                z.extractall(tmp)
    kids = list(tmp.iterdir()); top = kids[0] if len(kids) == 1 and kids[0].is_dir() else tmp
    shutil.rmtree(dst, ignore_errors=True); dst.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(top), str(dst)); shutil.rmtree(tmp, ignore_errors=True); src.unlink(missing_ok=True)


def node_ver(exe=None) -> tuple:
    exe = exe or shutil.which("node")
    try:
        v = subprocess.run([str(exe), "-v"], capture_output=True, text=True, timeout=20, creationflags=NOWIN).stdout.strip().lstrip("v")
        return tuple(int(x) for x in v.split(".")[:2])
    except Exception:
        return (0, 0)


def need_node(j: Job, need=(20, 0)):
    """Свежий Node.js в папке склада: без установщика и прав администратора"""
    own_paths()
    if node_ver() >= need:
        return
    j.say(f"ставлю Node.js (нужен {need[0]}+)…"); ver = "v24.11.0"
    try:
        ver = next(x["version"] for x in json.loads(urllib.request.urlopen(urllib.request.Request("https://nodejs.org/dist/index.json", headers={"User-Agent": "ai-office"}), timeout=40).read()) if x.get("lts"))
    except Exception:
        pass
    kind = "win-x64.zip" if NT else "linux-x64.tar.gz"; f = OWN / ("node.zip" if NT else "node.tar.gz")
    try:
        j.get(f"https://nodejs.org/dist/{ver}/node-{ver}-{kind}", f, "Node.js"); unzip_top(f, OWN / "node")
    except Fail:
        j.winget("OpenJS.NodeJS.LTS")
    own = [str(OWN / "node"), str(OWN / "node" / "bin")]                  # свежий — впереди старого системного
    os.environ["PATH"] = os.pathsep.join([p for p in own if Path(p).exists()] + [x for x in os.environ.get("PATH", "").split(os.pathsep) if x not in own])
    if node_ver() < need:
        raise Fail(f"Node.js {need[0]}+ не поставился (сейчас {'.'.join(map(str, node_ver()))}). Проверь интернет и нажми ещё раз")


def need_ffmpeg(j: Job):
    own_paths(); refresh_path()
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return
    j.say("ставлю ffmpeg…"); f = OWN / "ffmpeg.zip"; urls = ["https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"]
    try:
        rel = json.loads(urllib.request.urlopen(urllib.request.Request("https://api.github.com/repos/GyanD/codexffmpeg/releases/latest", headers={"User-Agent": "ai-office"}), timeout=40).read())
        urls.insert(0, next(a["browser_download_url"] for a in rel["assets"] if a["name"].endswith("essentials_build.zip")))
    except Exception:
        pass
    if NT:
        try:
            j.get(urls, f, "ffmpeg"); unzip_top(f, OWN / "ffmpeg")
        except Fail:
            j.winget("Gyan.FFmpeg")
    own_paths()
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        raise Fail("ffmpeg не поставился — проверь интернет и нажми ещё раз")


def uv_exe(j: Job) -> Path:
    n = "uv.exe" if NT else "uv"
    for p in [BASE / "runtime" / "uv" / n, *(BASE / "tts" / "uvpkg").rglob(n)]:
        if p.is_file():
            return p
    if shutil.which("uv"):
        return Path(shutil.which("uv"))
    j.sh([sys.executable, "-m", "pip", "install", "-q", "--upgrade", "--target", BASE / "tts" / "uvpkg", "uv"], timeout=900)
    p = next((x for x in (BASE / "tts" / "uvpkg").rglob(n) if x.is_file()), None)
    if not p:
        raise Fail("не поставился uv (менеджер Python): " + j.tail())
    return p


def uv_env():
    return dict(os.environ, UV_PYTHON_INSTALL_DIR=str(BASE / "tts" / "python"), UV_CACHE_DIR=str(BASE / "tts" / "uv_cache"))


def venv_py(d: Path) -> Path:
    return d / ("Scripts/python.exe" if NT else "bin/python")


def repo(j: Job, owner: str, name: str, dst: Path, only=None):
    """Проект с GitHub (git или архив); only — нужные папки, остальное (демо, тесты) не занимает место"""
    tmp = dst.with_name(dst.name + "_new"); shutil.rmtree(tmp, ignore_errors=True); url = f"https://github.com/{owner}/{name}"; git = shutil.which("git")
    j.say(f"скачиваю {name} с GitHub…")
    if git:
        if j.sh([git, "clone", "-q", "--depth", "1", *(["--filter=blob:none", "--sparse"] if only else []), url + ".git", tmp]) == 0 and only:
            j.sh([git, "-C", tmp, "sparse-checkout", "set", *only])
        if not any(tmp.glob("*")):
            shutil.rmtree(tmp, ignore_errors=True)
    if not tmp.exists():
        f = OWN / f"{name}.zip"; j.get(f"{url}/archive/HEAD.zip", f, name); unzip_top(f, tmp)
    shutil.rmtree(tmp / ".git", ignore_errors=True)
    if only:
        for x in list(tmp.iterdir()):
            if x.is_dir() and x.name not in only:
                shutil.rmtree(x, ignore_errors=True)
    shutil.rmtree(dst, ignore_errors=True); dst.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(tmp), str(dst))


# ─────────────────────────────────────────── рецепты: как поставить и как проверить

def t_dir() -> Path:
    d = TOOLS / "tests"; d.mkdir(parents=True, exist_ok=True)
    return d


def in_ffmpeg(j):
    need_ffmpeg(j)


def ck_ffmpeg():
    f = t_dir() / "ffmpeg.mp4"
    must(subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(f)], capture_output=True, text=True, timeout=120, creationflags=NOWIN), "ffmpeg не кодирует")
    must(subprocess.run(["ffprobe", "-v", "error", str(f)], capture_output=True, text=True, timeout=60, creationflags=NOWIN), "ffprobe")
    return "видео кодируется"


def in_python(j):
    j.pip(*W.PIP)


def ck_python():
    imports("PIL", "numpy", "moviepy", "requests")
    return "все библиотеки на месте"


def in_toon(j):
    W.copy_engines(); j.pip("skia-python", "numpy", "opencv-python-headless"); need_ffmpeg(j)


def ck_toon():
    W.copy_engines(); d = t_dir(); m = d / "toon.json"; f = d / "toon.png"; f.unlink(missing_ok=True)
    m.write_text(json.dumps({"chars": {"Кот": {"kind": "cat"}}, "scenes": [{"bg": "park", "actors": [{"who": "Кот", "emotion": "happy"}], "dur": 2}]}, ensure_ascii=False), encoding="utf-8")
    must(subprocess.run([str(W.studio_py()), str(TOOLS / "toon.py"), "still", str(m), "--t", "1", "--out", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, creationflags=NOWIN), "движок не рисует")
    if not f.exists() or f.stat().st_size < 20000:
        raise Fail("движок нарисовал пустой кадр")
    return "тестовый кадр нарисован"


ST_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/sherpa-onnx-supertonic-3-tts-int8-2026-05-11.tar.bz2"
SF_URL = ["https://raw.githubusercontent.com/mrbumpy409/GeneralUser-GS/main/GeneralUser-GS.sf2", "https://github.com/mrbumpy409/GeneralUser-GS/raw/HEAD/GeneralUser-GS.sf2"]
ST_DIR, SF2 = TOOLS / "voices" / "supertonic3", TOOLS / "sounds" / "GeneralUser-GS.sf2"


def in_voice(j):
    W.copy_engines(); need_ffmpeg(j); j.pip("edge-tts", "sherpa-onnx", "numpy")
    if not (ST_DIR / "voice.bin").exists():
        f = OWN / "voices.tar.bz2"; j.get(ST_URL, f, "студийные голоса", 50_000_000); j.say("распаковываю голоса…"); unzip_top(f, ST_DIR)


EAR_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-transducer-giga-am-v3-russian-2025-12-16.tar.bz2"


def in_ear(j):
    """Слух и ударения: ими озвучка проверяет себя"""
    W.copy_engines(); need_ffmpeg(j); j.pip("sherpa-onnx", "numpy"); d = TOOLS / "voices" / "ear"
    if not (d / "encoder.int8.onnx").exists():
        f = OWN / "ear.tar.bz2"; j.get(EAR_URL, f, "модель слуха", 100_000_000); j.say("распаковываю…"); unzip_top(f, d)
    j.say("качаю словарь ударений…"); j.sh([W.studio_py(), TOOLS / "stress.py", "get"], ok=True)


def ck_ear():
    d = t_dir(); f = d / "ear.mp3"; f.unlink(missing_ok=True); t = "На двери висит замок"; env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if not (TOOLS / "voices" / "supertonic3" / "voice.bin").exists():
        must(py("import sherpa_onnx, sys; sys.path.insert(0, r'%s'); import ear; ear.engine()" % TOOLS), "слух не запускается"); return "модель на месте"
    must(subprocess.run([str(W.studio_py()), str(TOOLS / "tts.py"), "--text", t, "--voice", "st_6", "--out", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, creationflags=W.NOWIN, env=env), "фраза не озвучилась")
    r = subprocess.run([str(W.studio_py()), str(TOOLS / "ear.py"), "check", str(f), "--text", t], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, creationflags=W.NOWIN, env=env)
    must(r, "слух не разобрал фразу")
    return "фразу услышал верно"


def ck_voice():
    f = t_dir() / "voice.mp3"; f.unlink(missing_ok=True)
    r = must(subprocess.run([str(W.studio_py()), str(TOOLS / "tts.py"), "--text", "Привет! Это проверка голоса.", "--voice", "st_6", "--out", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, creationflags=NOWIN), "голос молчит")
    if not f.exists() or f.stat().st_size < 8000:
        raise Fail("голос не записался")
    if "⚠" in (r.stdout or ""):
        raise Fail("студийные голоса не запустились: " + r.stdout.strip().splitlines()[0][:200])
    return "фраза озвучена"


def in_sound(j):
    W.copy_engines(); need_ffmpeg(j); j.pip("numpy"); j.say("ставлю банк инструментов…")
    uv = next((p for p in [BASE / "runtime" / "uv" / ("uv.exe" if NT else "uv"), *(BASE / "tts" / "uvpkg").rglob("uv.exe" if NT else "uv")] if p.is_file()), None)    # без pyaudio: он нужен только для игры в колонки
    if not uv or j.sh([uv, "pip", "install", "--python", W.studio_py(), "--no-deps", "tinysoundfont"], env=uv_env()):
        j.sh([W.studio_py(), "-m", "pip", "install", "--no-deps", "tinysoundfont"], ok=True)
    if not SF2.exists():
        j.get(SF_URL, SF2, "живые инструменты", 20_000_000)


def ck_sound():
    f = t_dir() / "music.mp3"; f.unlink(missing_ok=True)
    r = must(subprocess.run([str(W.studio_py()), str(TOOLS / "sound.py"), "music", "fun", "6", str(f)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, creationflags=NOWIN), "музыка не играет")
    if not f.exists() or "простой синтез" in (r.stdout or ""):
        raise Fail("банк инструментов не подключился — играет простой синтез")
    return "музыка сыграна живыми инструментами"


def in_clone(j):
    if not W.gpu_info().get("nvidia"):
        raise Fail("нужна видеокарта NVIDIA")
    j.say("ставлю PyTorch и модель (~6 ГБ, 20–60 минут)…"); W.O["_tts_setup"]()
    if not W.tts_py().exists():
        raise Fail("не поставилось — см. tts/setup.log")


def ck_clone():
    must(py("import torch, chatterbox.mtl_tts", W.tts_py(), 600), "Chatterbox не загружается")
    return "модель на месте"


def hf_env():
    return dict(os.environ, HF_HOME=str(BASE / "tts" / "hf"), PYTHONIOENCODING="utf-8")


def in_subs(j):
    W.copy_engines(); j.pip("faster-whisper"); j.say("скачиваю модель распознавания (~480 МБ)…"); code = "from faster_whisper import download_model; print(download_model('small'))"
    for env in (hf_env(), {**hf_env(), "HF_ENDPOINT": "https://hf-mirror.com"}):
        r = py(code, timeout=2400, env=env); j.fh.write((r.stdout or "") + (r.stderr or "")[-2000:] + "\n")
        if not r.returncode:
            return
    raise Fail("модель распознавания не скачалась: " + ((r.stderr or "").strip().splitlines() or [""])[-1][:180])


def ck_subs():
    f = t_dir() / "voice.mp3"
    if not f.exists():
        imports("faster_whisper"); return "библиотека на месте"
    o = t_dir() / "subs.json"; o.unlink(missing_ok=True)
    must(subprocess.run([str(W.studio_py()), str(TOOLS / "transcribe.py"), str(f), "--out", str(o), "--lang", "ru"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, env=hf_env(), creationflags=NOWIN), "не распознаёт")
    return "речь распознаётся"


def in_remotion(j):
    need_node(j); d = W.remotion_dir()
    if not (d / "package.json").exists():
        raise Fail(f"нет папки проекта {d} — переустанови офис")
    j.say("ставлю Remotion (3–10 минут)…"); j.sh(["npm", "install", "--no-audit", "--no-fund"], d, ok=True); j.say("скачиваю браузер для рендера…"); j.sh(["npx", "remotion", "browser", "ensure"], d, timeout=900); own_browser()


def ck_remotion():
    d = W.remotion_dir()
    if not (d / "node_modules" / "@remotion" / "cli").exists():
        raise Fail("пакеты не установлены")
    npx = shutil.which("npx.cmd" if NT else "npx") or "npx"
    own_browser()
    if not shell_exe() and not os.environ.get("REMOTION_BROWSER"):
        raise Fail("нет браузера для рендера: он не скачался, а Chrome и Edge на ПК не найдены")
    must(subprocess.run((["cmd", "/c"] if NT else []) + [npx, "remotion", "compositions", "src/index.ts", "--log=error"], cwd=str(d), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=400, creationflags=NOWIN), "Remotion не собирает проект")
    return "проект собирается" + ("" if shell_exe() else ", рендер через браузер этого ПК")


def in_sculta(j):
    need_node(j, (18, 0)); d = W.sculta_dir(); d.mkdir(parents=True, exist_ok=True); j.say("ставлю 3D-движок…")
    j.sh(["npm", "install", "sculta-3d", "--no-fund", "--no-audit", "--loglevel=error"], d, ok=True)


def ck_sculta():
    d = t_dir(); s = d / "t.sculta"; f = d / "sculta.png"; f.unlink(missing_ok=True); s.write_text("part = box(1,1,0.6) | bevel(all,0.08,2) | color(0.2,0.6,1)\n", encoding="utf-8")
    must(subprocess.run((["cmd", "/c"] if NT else []) + [str(W.sculta_bin()), "eval", "--out", str(d / "t.glb"), "--render", str(f), "--size", "256", str(s)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, creationflags=NOWIN), "модель не собралась")
    return "тестовая модель собрана"


def ck_stock():
    n = len(W.O["pixabay_search"]("cat"))
    if not n:
        raise Fail("Pixabay не отвечает: " + (W.O["PIXABAY"]["last_error"] or "пустой ответ"))
    return "ключ работает"


def in_download(j):
    j.pip("yt-dlp")


def ck_download():
    r = must(py("import yt_dlp; print(yt_dlp.version.__version__)"), "yt-dlp")
    return "yt-dlp " + r.stdout.strip()


def in_stream(j):
    W.copy_engines(); need_ffmpeg(j); j.pip("yt-dlp", "numpy", "pillow")


def ck_stream():
    """Настоящий короткий прогон: вертикальный ролик из трёх секунд тестовой картинки"""
    W.copy_engines(); d = t_dir() / "stream"; d.mkdir(parents=True, exist_ok=True); o = d / "out.mp4"; o.unlink(missing_ok=True)
    must(subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=3", "-f", "lavfi", "-i", "sine=440:d=3", "-shortest", "-pix_fmt", "yuv420p", "clip_1.mp4"],
                        cwd=str(d), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, creationflags=NOWIN), "FFmpeg")
    must(subprocess.run([str(W.studio_py()), str(TOOLS / "stream.py"), "vert", "clip_1.mp4", "--cam", "940,30,300,180", "--subs", "none", "--label", "test", "--out", "out.mp4"], cwd=str(d),
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, env=dict(os.environ, PYTHONIOENCODING="utf-8"), creationflags=NOWIN), "Нарезка")
    if not o.exists():
        raise Fail("тестовый ролик не собрался")
    return ck_download() + ", тестовый ролик собран"


def in_p5(j):
    need_node(j, (18, 0)); j.say("ставлю кисти…"); j.sh(["npm", "install", "--no-audit", "--no-fund"], W.P5B, ok=True)


def ck_p5():
    f = t_dir() / "p5brush.png"; f.unlink(missing_ok=True)
    must(subprocess.run([shutil.which("node") or "node", str(W.P5B / "render.mjs"), str(W.P5B / "examples" / "watercolor_sun.js"), str(f), "--w", "540", "--h", "960"], cwd=str(W.P5B), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=400, creationflags=NOWIN), "рисунок не получился")
    if not f.exists():
        raise Fail("рисунок не получился")
    return "тестовый рисунок готов"


def in_hyper(j):
    need_node(j, (22, 19)); need_ffmpeg(j); j.say("ставлю навыки HyperFrames…"); j.sh(["npx", "--yes", "hyperframes@latest", "skills", "update"], ok=True)


def in_rskills(j):
    need_node(j, (22, 0)); j.say("ставлю инструкции Remotion…"); j.sh(["npx", "--yes", "skills", "add", "remotion-dev/skills", "-g", "-a", "claude-code", "-y"], ok=True)


def ck_skill(prefix):
    def go():
        if not any(x.startswith(prefix) for x in W._skills()):
            raise Fail("навык не найден в папке навыков")
        return "инструкции на месте"
    return go


def in_effects(j):
    need_ffmpeg(j); repo(j, "Vibha-Ramprakash", "claude-video-effects", W.VFX); uv = uv_exe(j); v = W.VFX / ".venv"
    j.say("готовлю отдельный Python…"); j.sh([uv, "venv", "--python", "3.12", v], env=uv_env(), ok=True)       # mediapipe есть не для всех версий Python
    j.say("ставлю поиск лица и вырезание фона — 3–10 минут…"); j.sh([uv, "pip", "install", "--python", venv_py(v), "-r", W.VFX / "requirements.txt", "faster-whisper"], env=uv_env(), timeout=3600, ok=True)


def ck_effects():
    must(py("import numpy, cv2, PIL, mediapipe", venv_py(W.VFX / ".venv"), 300), "не загружается")
    return "поиск лица работает"


FF_KEEP = ["scripts", "references", "assets", "templates", "bin"]


def in_ffskill(j):
    need_ffmpeg(j); repo(j, "kajisho5", "ffmpeg-skill", W.FFSKILL, FF_KEEP)


def ck_ffskill():
    f = W.FFSKILL / "scripts" / "_contract.py"
    if not (W.FFSKILL / "SKILL.md").exists():
        raise Fail("навык не скачан")
    if f.exists():
        must(subprocess.run([str(W.studio_py()), str(f), "doctor"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180, creationflags=NOWIN), "проверка навыка")
    return "навык готов"


def in_find(j):
    d = W.SKILLS_DIR / "find-skills"; pre = "skills/find-skills/"; fs = W.PACK.names(pre)
    if not fs:
        raise Fail("навык не найден в пакете — переустанови офис")
    for f in fs:
        t = d / f[len(pre):]; t.parent.mkdir(parents=True, exist_ok=True); t.write_bytes(W.PACK.get(f))


BL = OWN / "blender"
BL_WRAP = r'''"""Blender из пакета bpy: понимает те же ключи, что и обычная программа (-b, -P, --python-expr, -o, -f, -a, файл.blend)"""
import runpy
import sys

import bpy

a, own = sys.argv[1:], []
if "--" in a:
    i = a.index("--"); a, own = a[:i], a[i:]
sys.argv = ["blender", *a, *own]
bpy.ops.wm.read_factory_settings(use_empty=False)
i = 0
while i < len(a):
    k = a[i]; v = a[i + 1] if i + 1 < len(a) else ""
    if k in ("-P", "--python"):
        runpy.run_path(v, run_name="__main__"); i += 1
    elif k == "--python-expr":
        exec(v, {"__name__": "__main__", "bpy": bpy}); i += 1
    elif k in ("-o", "--render-output"):
        bpy.context.scene.render.filepath = v; i += 1
    elif k in ("-E", "--engine"):
        bpy.context.scene.render.engine = v; i += 1
    elif k in ("-s", "--frame-start"):
        bpy.context.scene.frame_start = int(v); i += 1
    elif k in ("-e", "--frame-end"):
        bpy.context.scene.frame_end = int(v); i += 1
    elif k in ("-f", "--render-frame"):
        for n in v.split(","):
            lo, _, hi = n.partition(".."); s = bpy.context.scene; base = s.render.filepath
            for f in range(int(lo), int(hi or lo) + 1):
                s.frame_set(f); s.render.filepath = base.replace("####", f"{f:04d}") if "#" in base else f"{base}{f:04d}"; bpy.ops.render.render(write_still=True)
            s.render.filepath = base
        i += 1
    elif k in ("-a", "--render-anim"):
        bpy.ops.render.render(animation=True)
    elif k.endswith(".blend"):
        bpy.ops.wm.open_mainfile(filepath=k)
    i += 1
'''


def bl_py(j):
    """Запасной путь: Blender как пакет Python (сайт blender.org открывается не у всех)"""
    j.say("blender.org не отвечает — ставлю Blender из PyPI (~350 МБ)…"); uv = uv_exe(j); v = BL / "py"; shutil.rmtree(v, ignore_errors=True)
    j.sh([uv, "venv", "--python", "3.11", v], env=uv_env(), ok=True); j.sh([uv, "pip", "install", "--python", venv_py(v), "bpy==4.5.*"], env=uv_env(), timeout=3600, ok=True)
    (BL / "bl.py").write_text(BL_WRAP, encoding="utf-8")
    if NT:
        (BL / "blender.cmd").write_text('@echo off\r\n"%~dp0py\\Scripts\\python.exe" -X utf8 "%~dp0bl.py" %*\r\n', encoding="ascii")
    else:
        f = BL / "blender.sh"; f.write_text('#!/bin/sh\nd=$(dirname "$(readlink -f "$0")")\nexec "$d/py/bin/python" -X utf8 "$d/bl.py" "$@"\n', encoding="utf-8"); f.chmod(0o755)


def in_blender(j):
    W.copy_engines(); BL.mkdir(parents=True, exist_ok=True)
    if W.blender_exe():
        W.copy_engines()
        return
    if NT:
        ver = "4.5.11"; hosts = ["https://download.blender.org/release", "https://mirrors.dotsrc.org/blender/release", "https://ftp.nluug.nl/pub/graphics/blender/release", "https://mirror.clarkson.edu/blender/release"]
        for h in hosts:
            try:
                ns = re.findall(r"blender-4\.5\.(\d+)-windows-x64\.zip", urllib.request.urlopen(urllib.request.Request(f"{h}/Blender4.5/", headers={"User-Agent": "ai-office"}), timeout=25).read().decode("utf-8", "replace"))
                if ns:
                    ver = f"4.5.{max(map(int, ns))}"; hosts = [h, *[x for x in hosts if x != h]]
                    break
            except Exception:
                continue
        try:
            f = BL / "blender.zip"; j.get([f"{h}/Blender4.5/blender-{ver}-windows-x64.zip" for h in hosts], f, f"Blender {ver}", 100_000_000); j.say("распаковываю Blender…")
            with zipfile.ZipFile(f) as z:
                z.extractall(BL)
            f.unlink(missing_ok=True)
        except (Fail, zipfile.BadZipFile):
            pass
    if not W.blender_exe():
        bl_py(j)
    if not W.blender_exe():
        raise Fail("Blender не поставился — проверь интернет и нажми ещё раз")
    W.copy_engines()


def ck_blender():
    W.copy_engines(); e = W.blender_exe(); f = t_dir() / "blender.png"; f.unlink(missing_ok=True); s = t_dir() / "bl_test.py"
    s.write_text(f"import bpy\nexec(open(r'{TOOLS / 'blender_gpu.py'}', encoding='utf-8').read())\nk = setup_gpu()\ns = bpy.context.scene\ns.render.engine = 'CYCLES'\ns.cycles.device = 'GPU' if k else 'CPU'\ns.cycles.samples = 4\n"
                 f"s.render.resolution_x = s.render.resolution_y = 96\ns.render.filepath = r'{f}'\nbpy.ops.render.render(write_still=True)\nprint('GPU_KIND', k)\n", encoding="utf-8")
    r = must(subprocess.run((["cmd", "/c"] if str(e).endswith(".cmd") else []) + [str(e), "-b", "--factory-startup", "-P", str(s)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, creationflags=NOWIN), "Blender не запускается")
    if not f.exists():
        raise Fail("тестовый кадр не отрендерился: " + ((r.stdout or "").strip().splitlines() or [""])[-1][:160])
    k = (re.search(r"GPU_KIND (\w+)", r.stdout or "") or [None, "None"])[1]
    return f"рендер на видеокарте ({k})" if k != "None" else "рендер на процессоре — работает, но медленно (видеокарта не найдена)"


def in_content(j):
    need_node(j, (22, 0)); need_ffmpeg(j); d = W.CSK
    if not (d / "package.json").exists():
        repo(j, "blotato", "contentskills", d)
    env = dict(os.environ, PATH=os.pathsep.join([str(uv_exe(j).parent), os.environ.get("PATH", "")]))
    # config.json голоса лежит на huggingface.co — у части провайдеров Node до него не достаёт. Качаем сами, с запасными адресами;
    # setup.mjs увидит файл с верной суммой и пропустит загрузку.
    import hashlib
    f = d / ".tools" / "voice-models" / "config.json"; want = "bc333efa5ce4ceff433c8c8e5d027a1eca0166001e4e4a62bea2d26ff7a46890"
    if not (f.exists() and hashlib.sha256(f.read_bytes()).hexdigest() == want):
        f.parent.mkdir(parents=True, exist_ok=True)
        for url in ("https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh/resolve/main/config.json", "https://hf-mirror.com/hexgrad/Kokoro-82M-v1.1-zh/resolve/main/config.json",
                    "https://raw.githubusercontent.com/XinchaoGou/Sonus/HEAD/models/kokoro-v1.1-zh-config.json", "https://raw.githubusercontent.com/x-x-gpu/g1-voice-assistant/HEAD/models/kokoro-v1.1-zh/config.json"):
            try:
                x = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ai-office"}), timeout=60).read()
                if hashlib.sha256(x).hexdigest() == want:
                    f.write_bytes(x)
                    break
            except Exception as e:
                j.fh.write(f"{url}: {e}\n")
    has = shell_exe(); to = d / ".tools" / "browser" / "remotion"
    if has and not to.exists():                     # тот же браузер уже скачан для Remotion — второй раз не качаем
        shutil.copytree(has.parent, to)
    j.say("настраиваю: голос, эффекты, браузер, примеры (≈1.5 ГБ, 10–30 минут)…"); j.sh([shutil.which("node"), d / "pipeline" / "setup.mjs"], d, env, 7200, ok=True)


def ck_content():
    if not ((W.CSK / ".tools").exists() and (W.CSK / "package.json").exists()):
        raise Fail("проект не настроен")
    return "проект настроен"


SDC = "https://github.com/leejet/stable-diffusion.cpp/releases/download/master-1248-c48ce01/"
MOTION = [("sd.zip", SDC + "sd-master-c48ce01-bin-win-cuda12-x64.zip", "программа", "67370b8a2b784de229973e43e4409afd08329ad57927781206512078ab3936b4"),
          ("cudart.zip", SDC + "cudart-sd-bin-win-cu12-x64.zip", "библиотеки NVIDIA", "fe20366827d357c00797eebb58244dddab7fd9a348d70090c3871004c320f38d"),
          ("Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf", "liaqateagle/Wan2.2-TI2V-5B-Turbo-GGUF/resolve/main/Wan2_2-TI2V-5B-Turbo-Q4_K_M.gguf", "модель движения", ""),
          ("umt5-xxl-encoder-Q4_K_M.gguf", "city96/umt5-xxl-encoder-gguf/resolve/main/umt5-xxl-encoder-Q4_K_M.gguf", "понимание текста", ""),
          ("Wan2.2_VAE.safetensors", "QuantStack/Wan2.2-TI2V-5B-GGUF/resolve/main/VAE/Wan2.2_VAE.safetensors", "сборка картинки", "")]


def in_motion(j):
    """Клипы на видеокарте: программа stable-diffusion.cpp и модель Wan 2.2 5B (Apache 2.0)"""
    import hashlib
    if not NT:
        raise Fail("пока работает только на Windows")
    g = W.gpu_info()
    if (g.get("vram_gb") or 0) < 5.5:
        raise Fail("нужна видеокарта NVIDIA с 6 ГБ памяти. Без неё мини-сериал тоже получится: кадры оживит сам офис")
    d = TOOLS / "motion"; d.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(d).free < 14 * 2 ** 30:
        raise Fail("нужно 14 ГБ свободного места на диске с офисом")
    for name, url, what, sha in MOTION:
        f = d / name; done = d / (name + ".ok")
        if done.exists():
            continue
        j.get(url if url.startswith("https") else ["https://huggingface.co/" + url, "https://hf-mirror.com/" + url], f, what, 100_000_000)
        if sha:
            h = hashlib.sha256()
            with open(f, "rb") as r:
                while ch := r.read(1 << 20):
                    h.update(ch)
            if h.hexdigest() != sha:
                f.unlink(missing_ok=True); raise Fail(f"{what}: файл пришёл повреждённым — нажми ещё раз")
            j.say(f"распаковываю: {what}…")
            with zipfile.ZipFile(f) as z:
                z.extractall(d / "bin")
            f.unlink(missing_ok=True)
        done.write_text("1")
    exe = next((d / "bin").rglob("sd-cli.exe"), None)
    if not exe:
        for x in d.glob("*.zip.ok"):
            x.unlink()
        raise Fail("в архиве нет программы sd-cli.exe — нажми ещё раз")
    for x in list((d / "bin").rglob("*.dll")):              # библиотеки NVIDIA ищутся только рядом с программой
        if x.parent != exe.parent and not (exe.parent / x.name).exists():
            shutil.move(str(x), str(exe.parent / x.name))
    W.copy_engines()


def ck_motion():
    e = next((TOOLS / "motion").rglob("sd-cli.exe" if NT else "sd-cli"), None)
    if not e or not W.motion_ready():
        raise Fail("установлено не полностью")
    r = subprocess.run([str(e), "--help"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, cwd=str(e.parent), creationflags=NOWIN)
    if "vid_gen" not in (r.stdout or "") + (r.stderr or ""):
        raise Fail("программа не запускается: обнови драйвер NVIDIA")
    return "программа и модель на месте"


# id: (установка, проверка, сколько места/времени)
RECIPES = {
    "ffmpeg": (in_ffmpeg, ck_ffmpeg, "~100 МБ"), "python_media": (in_python, ck_python, "~300 МБ"), "toon": (in_toon, ck_toon, "~20 МБ"), "real3d": (in_blender, ck_blender, "~400 МБ"),
    "voice": (in_voice, ck_voice, "~150 МБ"), "ear": (in_ear, ck_ear, "~210 МБ"), "sound": (in_sound, ck_sound, "~35 МБ"), "voice_clone": (in_clone, ck_clone, "~6 ГБ, видеокарта NVIDIA"), "subs": (in_subs, ck_subs, "~500 МБ"),
    "remotion": (in_remotion, ck_remotion, "~400 МБ"), "sculta": (in_sculta, ck_sculta, "~60 МБ"), "stock": (None, ck_stock, "нужен бесплатный ключ"), "download": (in_download, ck_download, "~5 МБ"), "stream": (in_stream, ck_stream, "~5 МБ"),
    "p5brush": (in_p5, ck_p5, "~50 МБ"), "hyperframes": (in_hyper, ck_skill("hyperframes"), "~100 МБ"), "remotion_skills": (in_rskills, ck_skill("remotion"), "~5 МБ"), "video_effects": (in_effects, ck_effects, "~700 МБ"),
    "ffmpeg_skill": (in_ffskill, ck_ffskill, "~5 МБ"), "skills": (in_find, ck_skill("find-skills"), "мгновенно"), "contentskills": (in_content, ck_content, "~1.5 ГБ, 10–30 минут"), "blender": (in_blender, ck_blender, "~400 МБ"),
    "motion": (in_motion, ck_motion, "~10 ГБ, видеокарта NVIDIA"),
}
BASIC = ("ffmpeg", "python_media", "toon", "voice", "ear", "sound", "download", "stream", "skills")          # без них цеха не работают — офис ставит сам
GOOD = (*BASIC, "subs", "sculta", "remotion", "remotion_skills", "p5brush", "ffmpeg_skill", "blender")      # кнопка «Установить всё нужное»


def name_of(tid):
    return next((t["name"].split(" (")[0].split(" — ")[0] for t in W.builtin_tools() if t["id"] == tid), tid)


def room(tid: str):
    """Хватит ли места: переполненный диск остановил бы весь офис"""
    m = re.search(r"([\d.]+)\s*(ГБ|МБ)", RECIPES[tid][2])
    try:
        need, free = (float(m[1]) * (1024 if m[2] == "ГБ" else 1) * 1.3 + 500 if m else 0), shutil.disk_usage(W.TOOLS if W.TOOLS.exists() else Path.home()).free / 1048576
    except OSError:
        return
    if m and free < need:
        raise Fail(f"мало места на диске: нужно {need / 1024:.1f} ГБ, свободно {free / 1024:.1f} ГБ")


def work():
    """Очередь: по одной установке, чтобы они не мешали друг другу; после каждой — проверка"""
    while True:
        with LOCK:
            if not QUEUE:
                RUN["on"] = False
                return
            tid, only_check = QUEUE.pop(0)
        inst, chk, _ = RECIPES[tid]; j = Job(tid)
        try:
            if inst and not only_check:
                room(tid); j.say("начинаю установку…"); inst(j)
            j.say("проверяю в работе…"); m = chk(); db_set(tid, ok=True, msg=m, at=W.now()); j.say(m, "ok")
            if tid in ("blender", "real3d"):
                for t in ("blender", "real3d"):
                    db_set(t, ok=True, msg=m, at=W.now())
            W.log(f"склад: {name_of(tid)} — {m}")
        except Exception as e:
            m = str(e)[:300] if isinstance(e, Fail) else f"{type(e).__name__}: {str(e)[:240]}"
            tell(tid, m)
            db_set(tid, ok=False, msg=m, at=W.now()); j.say(m, "bad"); W.STATE["install"] = f"⚠️ {name_of(tid)}: {m}"; W.log(f"склад: ⚠️ {name_of(tid)} — {m}")
        finally:
            j.done()


def put(tids, only_check=False) -> str:
    n = 0
    with LOCK:
        for t in tids:
            if t not in RECIPES or any(q == t for q, _ in QUEUE) or JOBS.get(t, {}).get("state") == "work":
                continue
            QUEUE.append((t, only_check)); JOBS[t] = {"state": "queue", "msg": "в очереди", "at": time.time()}; n += 1
        if QUEUE and not RUN["on"]:
            RUN["on"] = True; threading.Thread(target=work, daemon=True).start()
    if not n:
        return "Уже в очереди — ход видно на карточке"
    return (("Проверяю" if only_check else "Ставлю") + f" «{name_of(tids[0])}» — ход видно на карточке") if n == 1 else f"В очереди {n}: ставлю по одному, офис работает как обычно"


def install(tid: str) -> str:
    if tid == "all":
        ok = {t["id"] for t in W.tools_all() if t.get("ok") and t.get("state") != "bad"}; todo = [t for t in GOOD if t not in ok]
        return put(todo) if todo else "Всё нужное уже установлено"
    if tid == "stock":
        return "Впиши ключ Pixabay на карточке — он бесплатный"
    return put([tid]) if tid in RECIPES else "Для этого инструмента установки нет"


def check(tid: str) -> str:
    return put([tid], True) if tid in RECIPES else "Для этого инструмента проверки нет"


def busy() -> bool:
    return RUN["on"]


def decorate(t: dict, d: dict):
    """Состояние карточки: ставится / готов / сломан / не установлен"""
    tid = t["id"]; r = RECIPES.get(tid); c = d.get(tid) or {}; j = JOBS.get(tid) or {}
    if tid in ("real3d", "blender") and j.get("state") not in ("queue", "work"):       # ставятся вместе
        j = next((x for x in (JOBS.get("blender"), JOBS.get("real3d")) if x and x["state"] in ("queue", "work")), j)
    lack = tid == "voice_clone" and not W.gpu_info().get("nvidia")          # без видеокарты ставить бессмысленно
    t["size"] = r[2] if r else ""; t["install"] = bool(r and r[0] and not lack); t["test"] = bool(r and t.get("ok")); t["check_at"] = c.get("at", "")
    if j.get("state") in ("queue", "work"):
        t["state"], t["msg"] = j["state"], j["msg"]
    elif c.get("ok") is False and (t.get("ok") or j.get("state") == "bad") and not (lack and not t.get("ok")):
        t["state"], t["msg"] = "bad", c.get("msg", "")
    elif t.get("ok"):
        t["state"], t["msg"] = "ok", c.get("msg", "") if c.get("ok") else ""
    else:
        t["state"], t["msg"] = "none", "нужна видеокарта NVIDIA; живые голоса есть и без неё — карточка «Озвучка»" if lack else ""


# ─────────────────────────────────────────── что нужно конкретному цеху
# инструмент → слова в этапах цеха, по которым видно, что он понадобится
NEED_RX = {
    "voice": r"tts\.py|озвуч|диктор|закадров", "sound": r"sound\.py|музык|звуков\w+ эффект|\bзвуки\b", "subs": r"transcribe|whisper|субтитр|распозна\w* реч|расшифр", "download": r"yt.?dlp|скача\w+ видео|завантаж",
    "remotion": r"remotion", "remotion_skills": r"remotion", "p5brush": r"p5\.?brush|акварел", "hyperframes": r"hyperframes", "sculta": r"sculta", "video_effects": r"video.?effects",
    "contentskills": r"contentskills", "ffmpeg_skill": r"ffmpeg.?skill", "voice_clone": r"chatterbox|клон\w* голос", "stock": r"pixabay|\bсток", "blender": r"\bblender\b",
}


def needs(w: dict) -> list[str]:
    """Что со склада понадобится этому цеху: названное архитектором, движок стиля и то, о чём говорят этапы"""
    import streams
    ai = [s for s in w.get("stages") or [] if s.get("type", "ai") == "ai"]
    t = " ".join([w.get("style") or ""] + [f"{s.get('name')} {s.get('do')}" for s in ai])
    out = {"ffmpeg", "python_media"} | {x for x in w.get("tools") or [] if x in RECIPES} | {k for k, rx in NEED_RX.items() if re.search(rx, t, re.I)}
    inp = w.get("inputs") or {}
    if inp.get("links") or inp.get("watch") or w.get("watch") or w.get("sources"):
        out |= {"download", "subs"}
    if streams.is_stream(w):
        out |= {"stream", "download", "subs"}
    eng = W.style_engine(w)
    if eng in ("toon", "real", "live"):
        out |= {"toon", "sound"}
    if eng in ("real", "blender"):
        out.add("blender")
    out.discard("real3d")                                             # ставится вместе с Blender
    out -= set(w.get("tools_off") or []) - {"ffmpeg", "python_media"}      # отключил владелец — не ставим и не ждём
    order = list(dict.fromkeys((*BASIC, *GOOD, *RECIPES)))
    return [t for t in order if t in out]


def lack(w: dict, tools: list[dict] | None = None) -> list[dict]:
    """Чего из нужного ещё нет: {id, name, emoji, size, state, msg, auto}. auto — офис поставит сам, без участия владельца"""
    T, out = {t["id"]: t for t in tools or W.tools_all()}, []
    for tid in needs(w):
        t = T.get(tid)
        if not t:
            continue
        if t["state"] == "ok":
            continue
        out.append({"id": tid, "name": t["name"].split(" (")[0], "emoji": t["emoji"], "size": t["size"], "state": t["state"], "msg": t["msg"], "auto": bool(t["install"])})
    return out


def for_shop(w: dict, had=()) -> list[str]:
    """Цех создан или изменён: недостающее — в начало очереди установки, не дожидаясь первого ролика.
    Список запоминаем в цехе (kit): ждут установку и повторяют её только такие цеха, а работавшие до этого идут как шли.
    had — что цеху было нужно до правки: без этого он уже работал, из-за сохранения настроек не ставим."""
    d = db()                                                          # сломанное чиним не чаще раза в час: настройки цеха сохраняют часто
    todo = [x["id"] for x in lack(w) if x["auto"] and x["id"] not in had and (x["state"] == "none" or x["state"] == "bad" and (d.get(x["id"]) or {}).get("try", 0) < time.time() - 3600)]
    if todo:
        with W.LOCK:
            cur = W.ws_get(w["id"]) or w
            w["kit"] = cur["kit"] = list(dict.fromkeys([*(cur.get("kit") or []), *todo])); w["kit_at"] = cur["kit_at"] = int(time.time()); W.ws_save(cur)
        for t in todo:
            db_set(t, **{"try": time.time()})
        W.log(f"склад: цеху «{w.get('name')}» ставлю — " + ", ".join(name_of(t) for t in todo))
        put(todo)
        with LOCK:                                                    # сначала то, чего ждёт цех, потом остальное из очереди
            QUEUE.sort(key=lambda q: todo.index(q[0]) if q[0] in todo else 99)
    return todo


def wait(w: dict, s: dict) -> bool:
    """Этапу нового цеха нужен инструмент, который прямо сейчас ставится. Не поставился или ставится дольше часа — цех не держим, работаем без него."""
    going = {t for t in w.get("kit") or [] if (JOBS.get(t) or {}).get("state") in ("queue", "work") and (t, True) not in QUEUE}
    if not going or w.get("kit_at", 0) < time.time() - 3600 or s.get("type", "ai") != "ai":
        return False
    ok = {t["id"] for t in W.builtin_tools() if t["ok"]}               # переустановка рабочего инструмента цех не держит
    kind = W.stage_kind(s)
    return any(not kind or not W.ROUTE.get(t, ("",))[0] or kind in W.ROUTE[t][0].split() for t in going - ok)


def tell(tid: str, why: str):
    """Инструмент, которого ждал цех, не поставился — говорим владельцу один раз в сутки"""
    if (db().get(tid) or {}).get("told", 0) > time.time() - 86400:
        return
    ws = [w["name"] for w in W.ws_list() if w.get("active", True) and tid in needs(w)]
    if ws:
        db_set(tid, told=time.time())
        W._notify(f"📦 «{name_of(tid)}» не поставился: {why[:160]}. Цех «{ws[0]}» пока работает без него. Настройки → Склад → «Починить».")


def more_text() -> str:
    """Архитектору: чего на складе ещё нет, но офис поставит сам при создании цеха"""
    d, out = db(), []
    for t in W.builtin_tools():
        decorate(t, d)
        if t["state"] != "ok" and t["install"] and t["id"] != "real3d":
            out.append(f'- "{t["id"]}" {t["name"]} ({t["size"]}): {t["what"][:170]}')
    return "\n".join(out)


def auto():
    """Раз в сутки сами доставляем то, без чего цеха не работают, и то, что не встало при создании цеха"""
    if RUN["on"] or W.STATE["setup"].startswith("⏳") or not W.studio_py().exists() or RUN.get("auto_at", 0) > time.time() - 600:
        return
    RUN["auto_at"] = time.time(); d = db(); fresh = time.time() - 86400; T = {t["id"]: t for t in W.builtin_tools()}; need = [t for t in BASIC if not T[t]["ok"]]
    shops = [w for w in W.ws_list() if w.get("active", True)]
    if not T["blender"]["ok"] and any(W.style_engine(w) in ("blender", "real") or W._blender_stages(w) for w in shops):
        need.append("blender")
    need += [t for w in shops for t in w.get("kit") or [] if t in T and not T[t]["ok"] and t not in need and RECIPES.get(t, (None,))[0]]      # не встало при создании цеха — пробуем ещё
    need = list(dict.fromkeys(need))
    need = [t for t in need if (d.get(t) or {}).get("try", 0) < fresh]
    for t in need:
        db_set(t, **{"try": time.time()})
    if need:
        W.log("склад: ставлю сам — " + ", ".join(name_of(t) for t in need)); put(need)


refresh_path(); own_paths(); own_browser()
