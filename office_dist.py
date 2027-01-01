"""Версия офиса для других людей и автообновления.

dist_build()  — собирает чистую копию офиса (без паролей, сессий, баз, роликов и личных настроек) в dist/ИИ-офис
                и архив dist/ai_office_<версия>.zip. Перед упаковкой проверяет, что ни в одном файле нет ключей.
publish()     — выкладывает сборку в GitHub-репозиторий (UPDATE_REPO=владелец/имя), откуда её берут копии офиса.
check()/apply — у получателей: раз в 6 часов смотрит version.json в репозитории; есть новее — скачивает и
                заменяет только файлы кода (их настройки, агенты, цеха и ролики не трогаются), офис перезапускается сам.
Подключается из office.py: office_dist.setup(globals())."""
import datetime as dt
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

O: dict = {}
BASE = Path(__file__).resolve().parent
DIST = BASE / "dist"
OUT = DIST / "ИИ-офис"
VERSION_FILE = BASE / "version.json"
STATE = {"busy": False, "msg": "", "update": None, "checked": 0}
NOWIN = 0x08000000 if os.name == "nt" else 0

# код офиса (только эти файлы приходят обновлением)
CODE = ["office.py", "studio_ws.py", "sklad.py", "office_dist.py", "home.html", "studio.html", "admin.html", "admin_panel.py", "index.html", "tiktok_worker.py",
        "youtube_worker.py", "longvid.py", "tts_setup.py", "ig_login.py", "ig_probe.py", "ig_fetch.py", "ig_publish.py", "facebook_worker.py", "banner_dl.py",
        "bleep.py", "budget_check.py", "ext_prep.py", "start_office.bat", "stop_office_force.bat", "office_license.py",
        "activate.html", "license_public.txt", "contacts.json", "revoked.json", "migrate_helper.py", "launcher.pyw",
        "AI-Office.exe", "office.ico", "logo.ico", "office_icon.png", "phone_icon.png", "winicon.py", "setup.ico", "wizard_small.bmp", "changelog.json", "ai_engines.py", "secure.py", "license_server.txt", "pack_loader.py", "pack_key.py", "jarvis.py", "jarvis.js",
        "phone_link.py", "phone.html", "qrcode.js", "chan_stats.py", "repost.py", "ahead.py", "adbanner.py", "streams.py", "payouts.py", "besttime.py", "cuts.py", "niche.py", "clipq.py", "examples.py", "learn.py", "shelf.py", "nextstep.py", "ai_team.py", "pcload.py", "pcload.js", "presence.py", "discord_app.txt", "ui.js", "ui.css", "i18n.py", "i18n.js", "uk.json"]
CODE_DIRS = ["design/setup_ui", "pk", "tools/g1", "tools/g3"]
# шаблоны агентов-нарезчиков: только код и нужные картинки, без settings/.env/data/venv
AGENT_TEMPLATE_EXT = (".py", ".onnx", ".txt", ".bat", ".jpg", ".png", ".md")
AGENT_SKIP = re.compile(r"^(settings\.txt|\.env.*|avatar_.*|.*session.*|.*\.db)$", re.I)
# какие настройки офиса можно отдать (без значений-секретов и личных каналов)
SAFE_SETTINGS = ["AGENT_WINDOWS", "BRAIN_MEETING_AT", "BRAIN_WEB", "BRAIN_MODEL", "BRAIN_MODEL_LIGHT",
                 "BRAIN_MEETING_EVERY_DAYS", "ROLES_SELF_STUDY_AT", "ROLES_SELF_STUDY_EVERY_DAYS", "STUDIO_ENGINE",
                 "TIKTOK_ALLOW_SCHEDULE", "TIKTOK_PER_DAY", "TIKTOK_AHEAD_DAYS", "TIKTOK_BATCH", "PHONE_HOURS", "PHONE_BATCH"]
SECRET_PATTERNS = [
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"), "токен Telegram-бота"),
    (re.compile(r"sk-(ant|proj)-[A-Za-z0-9_\-]{20,}"), "API-ключ"),
    (re.compile(r"(?m)^[ \t]*(IG_PASSWORD|IG_SESSIONID|TG_API_HASH|TG_BOT_TOKEN|TG_BOT_[A-Z]+|PIXABAY_KEY|ELEVENLABS_API_KEY)[ \t]*=[ \t]*\S{6,}"), "пароль/ключ в настройках"),
    (re.compile(r"sessionid[\"']?\s*[:=]\s*[\"']?\d{6,}%3A"), "сессия Instagram"),
]


def log(m):
    try:
        O["log"]("📦 " + m)
    except Exception:
        pass


def cfg() -> dict:
    try:
        return O["read_settings"](O["SETTINGS"])
    except Exception:
        return {}


def ver_str(n) -> str:
    """Внутренний счётчик сборок → профессиональный номер версии вида 1.0.N (1.0.18)."""
    try:
        n = int(n)
    except Exception:
        return str(n)
    return f"1.{n // 100}.{n % 100}"


def version() -> dict:
    try:
        d = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
        d["display"] = ver_str(d.get("version", 0))
        return d
    except Exception:
        return {"version": 0, "display": "1.0.0", "date": "", "notes": ""}


def setup(ns: dict):
    O.clear()
    O.update(ns)


# ======================================================================= сборка

def _copy(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


TEMPLATE_TYPES = {"comedy"}
# своё у человека — обновление их не трогает
USER_FILES = {"settings.txt", "agents.json", "staff_roles.json", "start_office.bat"}
# после перехода на защищённую поставку у человека удаляются старые открытые исходники ядра
OBSOLETE = ["office_license.py", "studio_ws.py", "ai_engines.py", "office_dist.py", "secure.py", "installer.iss"]
GONE = ["office3d.html", "office3d_theme.json", "fix_pin.ps1", "wizard_big.bmp"]          # убранные из офиса файлы — удаляются у всех


def _protect(out: Path) -> bool:
    """Защита кода (ядро → машинный код, остальное → байткод). Включается на сборщике: AIOFFICE_PROTECT=1."""
    if os.environ.get("AIOFFICE_PROTECT") != "1":
        return False
    import importlib.util
    spec = importlib.util.spec_from_file_location("aio_protect", BASE / "build" / "protect.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    rep = mod.protect(out)
    log(f"код защищён: ядро {len(rep['core'])} модулей, байткод {len(rep['bytecode'])} файлов")
    return True
# Хэштег канала владельца в коде шаблона → хэштег из названия канала самого пользователя (CHANNEL_NAME).
OWNER_TAG = '"#смехотерапия"'
BRAND_TAG_DEF = ('\n\ndef _brand_tag():\n'
                 '    """Хэштег своего канала из CHANNEL_NAME (для копий из шаблона ИИ-офиса)."""\n'
                 '    n = re.sub(r"[^\\w]", "", (C.channel_name or "").lower())\n'
                 '    return "#" + n if n else "#юмор"\n')


# Заставки (подборки, концовки, слайды карусели) — у каждого свои: заказывает у сотрудников офиса.
# В поставку их не кладём; номера-плашки comp_num_* — просто функционал, их оставляем.
OWNER_ASSETS = re.compile(r"^(comp_intro.*|comp_outro.*|slide_.*)\.(jpe?g|png)$", re.I)
COMP_CALL = """_render_compilation([LIB / f"{r['id']}.mp4" for r in order], BASE / f"comp_intro_{idx}.jpg",
                            BASE / "comp_outro.jpg", out)"""
COMP_CALL_NEW = """_render_compilation([LIB / f"{r['id']}.mp4" for r in order],
                            _ensure_card(BASE / f"comp_intro_{idx}.jpg", COMP_INTROS[idx - 1]),
                            _ensure_card(BASE / "comp_outro.jpg", "Подпишись на " + (C.channel_name or "канал")), out)"""
ENSURE_CARD_DEF = (
    '\n\ndef _ensure_card(p, text):\n'
    '    """Своей заставки ещё нет — простая карточка с названием СВОЕГО канала (пока не заказал у сотрудников)."""\n'
    '    if p.exists():\n'
    '        return p\n'
    '    try:\n'
    '        from PIL import Image, ImageDraw, ImageFont\n'
    '        im = Image.new("RGB", (1080, 1920), (24, 24, 32))\n'
    '        d = ImageDraw.Draw(im)\n'
    '        f = None\n'
    '        for fp in ("C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf"):\n'
    '            try:\n'
    '                f = ImageFont.truetype(fp, 90)\n'
    '                break\n'
    '            except Exception:\n'
    '                pass\n'
    '        f = f or ImageFont.load_default()\n'
    '        lines, cur = [], ""\n'
    '        for w in text.split():\n'
    '            t = (cur + " " + w).strip()\n'
    '            if cur and d.textlength(t, font=f) > 940:\n'
    '                lines.append(cur)\n'
    '                cur = w\n'
    '            else:\n'
    '                cur = t\n'
    '        lines.append(cur)\n'
    '        y = 960 - len(lines) * 60\n'
    '        for ln in lines:\n'
    '            d.text(((1080 - d.textlength(ln, font=f)) / 2, y), ln, font=f, fill=(255, 255, 255))\n'
    '            y += 120\n'
    '        out = WORK / p.name\n'
    '        im.save(out, quality=90)\n'
    '        return out\n'
    '    except Exception:\n'
    '        return p\n')


def _inject(s: str, code: str) -> str:
    i = s.find("\ndef ")          # до первой функции — чтобы было определено к моменту запуска
    return s[:i] + code + s[i:] if i > 0 else s + code


def _neutralize_remotion(root: Path):
    """В поставку Remotion-студии — без названий каналов владельца: бренд нейтральный, пользователь задаёт свой."""
    b = root / "src" / "brand.ts"
    if b.exists():
        t = b.read_text(encoding="utf-8")
        t = re.sub(r"export const BRANDS: Record<string, Brand> = \{.*?\n\};", """export const BRANDS: Record<string, Brand> = {
  comedy: {
    name: "МОЙ КАНАЛ",
    handle: "@my_channel",
    color: "#20C9B2",
    color2: "#0E808C",
    accent: "#FFCD28",
    avatar: "brand/channel.png",
    tagline: "подпишись",
  },
};""", t, flags=re.S)
        t = t.replace("// СМЕХОТЕРАПИЯ", "// название канала").replace("// @smehterapiya", "// @ник канала")
        b.write_text(t, encoding="utf-8")
    r = root / "README.md"
    if r.exists():
        t = r.read_text(encoding="utf-8")
        t = re.sub(r"\* Аватарки каналов:.*\n", "* Аватарка канала: `public/brand/channel.png` — замени своей (квадрат PNG).\n", t)
        r.write_text(t, encoding="utf-8")


def _neutralize_template(tdir: Path, t: str):
    """Шаблон агента — только функционал: без хэштега и заставок канала владельца."""
    for f in list(tdir.iterdir()):
        if f.is_file() and OWNER_ASSETS.match(f.name):
            f.unlink()
    for py in tdir.glob("*.py"):
        s = py.read_text(encoding="utf-8", errors="replace")
        ch = False
        if OWNER_TAG in s:
            s = _inject(s.replace(OWNER_TAG, "_brand_tag()"), BRAND_TAG_DEF)
            ch = True
        if COMP_CALL in s:
            s = _inject(s.replace(COMP_CALL, COMP_CALL_NEW), ENSURE_CARD_DEF)
            ch = True
        if ch:
            if "import re" not in s:
                s = "import re\n" + s
            py.write_text(s, encoding="utf-8")


def _settings_template() -> str:
    c = cfg()
    lines = ["# Настройки ИИ-офиса. Ключи и пароли вписывай сам — офис их никуда не отправляет.",
             "# Бот Telegram для уведомлений (необязательно): токен от @BotFather",
             "TG_BOT_TOKEN=",
             "AUTOSTART_AGENTS=",
             "# Обновления офиса: откуда брать новые версии и ставить ли их сами (1 — да, 0 — только сообщать)",
             f"UPDATE_REPO={c.get('UPDATE_REPO', '')}",
             "UPDATE_AUTO=1",
             "# Закрытый репозиторий: личный ключ GitHub только на чтение (Settings → Developer settings → Fine-grained tokens)",
             "UPDATE_TOKEN=",
             "# Порт офиса (если на ПК два офиса)",
             "OFFICE_PORT=8765"]
    for k in SAFE_SETTINGS:
        if c.get(k):
            lines.append(f"{k}={c[k]}")
    return "\r\n".join(lines) + "\r\n"


def _scan_secrets(root: Path) -> list[str]:
    bad = []
    for f in root.rglob("*"):
        if not f.is_file() or f.suffix.lower() not in (".py", ".txt", ".json", ".bat", ".md", ".html", ".toml", ".ps1", ".env", ".js", ".ts"):
            continue
        if f.stat().st_size > 3_000_000:
            continue
        t = f.read_text(encoding="utf-8", errors="replace")
        for rx, what in SECRET_PATTERNS:
            if rx.search(t):
                bad.append(f"{f.relative_to(root)}: {what}")
    return bad


def dist_build(notes: str = "") -> str:
    if STATE["busy"]:
        return "Уже собираю"
    STATE["busy"] = True
    try:
        if OUT.exists():
            shutil.rmtree(OUT)
        OUT.mkdir(parents=True)
        try:
            import office_license
            # Открытый ключ проверки — в сборку, закрытый остаётся у владельца. ВАЖНО: ensure_keys() без закрытого
            # ключа создала бы НОВУЮ пару и подменила license_public.txt — все выданные ключи перестали бы работать.
            # Поэтому трогаем ключи только там, где закрытый ключ есть (у владельца), а на сборщике берём файл как есть.
            if office_license.has_private():
                office_license.ensure_keys()
        except Exception as e:
            log(f"ключи активации: {e}")
        if not (BASE / "license_public.txt").exists():
            raise RuntimeError("нет license_public.txt — без него ни один ключ активации не пройдёт проверку")
        for f in CODE:
            if (BASE / f).exists():
                _copy(BASE / f, OUT / f)
        for d in CODE_DIRS:
            if (BASE / d).exists():
                for f in (BASE / d).rglob("*"):
                    if f.is_file() and "__pycache__" not in f.parts and "node_modules" not in f.parts:
                        _copy(f, OUT / d / f.relative_to(BASE / d))
        # Remotion-студия без node_modules (ставится кнопкой в офисе)
        rs = BASE / "remotion_studio"
        if rs.exists():
            for f in rs.rglob("*"):
                rel = f.relative_to(rs)
                if f.is_file() and not {"node_modules", "__pycache__", "out", "public"} & set(rel.parts) and f.name != "install.log":
                    _copy(f, OUT / "remotion_studio" / rel)
            _neutralize_remotion(OUT / "remotion_studio")
        # шаблоны агентов-нарезчиков. Новым людям нужен только «юмор» (из него клонируются их каналы);
        # агент Рехаба — личный, в поставку не идёт. Из шаблона убираем следы канала владельца.
        seen = set()
        srcs = [{"type": t, "folder": str(BASE / "templates_src" / t)} for t in TEMPLATE_TYPES
                if (BASE / "templates_src" / t).exists()]
        try:
            srcs += O["load_agents"]()
        except Exception:
            pass
        for a in srcs:
            t = a.get("type")
            if t not in TEMPLATE_TYPES or t in seen or not Path(a["folder"]).exists():
                continue
            seen.add(t)
            for f in Path(a["folder"]).iterdir():
                if f.is_file() and f.suffix.lower() in AGENT_TEMPLATE_EXT and not AGENT_SKIP.match(f.name):
                    _copy(f, OUT / "templates" / t / f.name)
            _neutralize_template(OUT / "templates" / t, t)
            ex = Path(a["folder"]) / ".env.example"
            if ex.exists():
                _copy(ex, OUT / "templates" / t / ".env.example")
            st = Path(a["folder"]) / "settings.txt"
            if st.exists():         # настройки агента — только имена ключей, без значений
                keys = [l.split("=", 1)[0].strip() for l in st.read_text(encoding="utf-8-sig", errors="replace").splitlines()
                        if "=" in l and not l.lstrip().startswith("#")]
                (OUT / "templates" / t / "settings.txt").write_text("\n".join(f"{k}=" for k in keys) + "\n", encoding="utf-8")
        (OUT / "start_office.bat").write_text(
            '@echo off\r\nchcp 65001 >nul\r\ncd /d "%~dp0"\r\nrem ИИ-офис запускается без окна. Выключить — кнопка 🔌 в офисе.\r\n'
            'where pythonw >nul 2>nul || (echo Нужен Python 3.11+ с python.org (галочка Add to PATH) & pause & exit /b)\r\n'
            'start "" pythonw office.py\r\n', encoding="utf-8")
        (OUT / "settings.txt").write_text(_settings_template(), encoding="utf-8")
        (OUT / "agents.json").write_text("[]", encoding="utf-8")
        (OUT / "staff_roles.json").write_text("[]", encoding="utf-8")
        (OUT / "ПРОЧТИ.txt").write_text(README, encoding="utf-8")
        bad = _scan_secrets(OUT)
        bad += [f"{f.name}: закрытый ключ" for f in OUT.rglob("*") if f.name in ("license_private.key", "licenses_issued.json", "license.key")]
        if bad:
            shutil.rmtree(OUT)
            STATE["msg"] = "⛔ Сборка отменена — нашёл похожее на ключи: " + "; ".join(bad[:5])
            log(STATE["msg"])
            return STATE["msg"]
        protected = _protect(OUT)
        v = version()
        files = sorted(str(f.relative_to(OUT)).replace("\\", "/") for f in OUT.rglob("*") if f.is_file())
        nv = {"version": int(v.get("version", 0)) + 1, "date": dt.datetime.now().isoformat(timespec="minutes"),
              "notes": notes.strip()[:2000], "protected": protected,
              "code": [f for f in files if f not in USER_FILES and f != "version.json" and not f.startswith("design/")],
              "remove": GONE + (OBSOLETE if protected else [])}
        (OUT / "version.json").write_text(json.dumps(nv, ensure_ascii=False, indent=1), encoding="utf-8")
        VERSION_FILE.write_text(json.dumps(nv, ensure_ascii=False, indent=1), encoding="utf-8")
        z = DIST / f"ai_office_v{nv['version']}.zip"
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in OUT.rglob("*"):
                if f.is_file() and "setup_ui" not in f.parts:            # картинки установщика в обновлении не нужны
                    zf.write(f, Path("ИИ-офис") / f.relative_to(OUT))
        STATE["msg"] = f"✅ Версия {ver_str(nv['version'])} собрана: {z} ({z.stat().st_size // 1024} КБ)"
        log(STATE["msg"])
        return STATE["msg"]
    except Exception as e:
        STATE["msg"] = f"⚠️ сборка: {type(e).__name__}: {e}"
        log(STATE["msg"])
        return STATE["msg"]
    finally:
        STATE["busy"] = False


README = """ИИ-ОФИС — ИИ-студия видео на твоём ПК

1. Нужны: Windows 10/11, Python 3.11+ (python.org, галочка «Add to PATH»), Node.js 22+ (nodejs.org),
   ffmpeg (winget install ffmpeg), Claude Code (claude.ai/code) — в нём работают все ИИ-сотрудники.
2. Распакуй папку «ИИ-офис» в любое место (например, в «Документы») и запусти start_office.bat.
3. Откроется офис и мастер: опиши, какие видео хочешь делать, — ИИ соберёт первый цех.
4. Ключи и пароли вписываешь только сам (settings.txt и настройки цехов). Никому их не отправляй.
5. Обновления приходят сами (UPDATE_AUTO=1 в settings.txt). Твои цеха, ролики и настройки при обновлении не меняются.
"""


def dist_test() -> str:
    """Ставит свежую сборку в соседнюю папку ai_office_test и запускает её на порту 8766 — как у нового человека."""
    msg = dist_build("тестовая сборка")
    if not msg.startswith("✅"):
        return msg
    dst = BASE.parent / "ai_office_test"
    if dst.exists():
        old = BASE.parent / f"ai_office_test_old_{dt.datetime.now():%Y%m%d_%H%M%S}"
        try:
            dst.rename(old)
        except OSError:
            return f"Папка {dst} занята — закрой тестовый офис (кнопка 🔌 в нём) и попробуй снова"
    shutil.copytree(OUT, dst)
    st = dst / "settings.txt"
    st.write_text(st.read_text(encoding="utf-8").replace("OFFICE_PORT=8765", "OFFICE_PORT=8766")
                  .replace("UPDATE_AUTO=1", "UPDATE_AUTO=0"), encoding="utf-8")
    base_py = Path(getattr(__import__("sys"), "_base_executable", "") or __import__("sys").executable)
    pyw = base_py.with_name("pythonw.exe") if base_py.with_name("pythonw.exe").exists() else base_py
    subprocess.Popen([str(pyw), "office.py"], cwd=str(dst), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=(0x00000008 | NOWIN) if os.name == "nt" else 0)
    log(f"тестовый офис запущен: {dst} → http://localhost:8766")
    return f"✅ Чистый офис запущен в {dst} — откроется http://localhost:8766 (как у нового человека). Твой офис не затронут."


def _iscc() -> Path | None:
    for c in (Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
              Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
              Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe"):
        if c.exists():
            return c
    w = shutil.which("ISCC") or shutil.which("iscc")
    return Path(w) if w else None


def build_installer(notes: str = "") -> str:
    """Собирает AIOffice-Setup-vN.exe (Inno Setup): программа ставится как обычная, с ярлыком и удалением в Windows."""
    STATE["msg"] = "⏳ собираю чистую версию…"
    msg = dist_build(notes or "установщик")
    if not msg.startswith("✅"):
        return msg
    # uv — ставит программе свой Python при установке (без него у человека ничего не заработает)
    uv = Path(os.environ["UV_EXE"]) if os.environ.get("UV_EXE") and Path(os.environ["UV_EXE"]).exists() else None
    if not uv and (BASE / "tts" / "uvpkg").exists():
        uv = next((p for p in (BASE / "tts" / "uvpkg").rglob("uv.exe") if p.is_file()), None)
    if not uv:
        STATE["msg"] = "⚠️ не нашёл uv.exe (tts\\uvpkg) — без него установщик не соберу"
        return STATE["msg"]
    (OUT / "tools" / "uv").mkdir(parents=True, exist_ok=True)
    shutil.copy2(uv, OUT / "tools" / "uv" / "uv.exe")
    iscc = _iscc()
    if not iscc:
        STATE["msg"] = "⏳ ставлю Inno Setup (сборщик установщиков, ~6 МБ, winget)…"
        log(STATE["msg"])
        subprocess.run(["winget", "install", "--id", "JRSoftware.InnoSetup", "-e", "--silent", "--accept-package-agreements",
                        "--accept-source-agreements"], capture_output=True, timeout=1200, creationflags=NOWIN)
        iscc = _iscc()
        if not iscc:
            STATE["msg"] = "⚠️ Inno Setup не поставился — поставь вручную: winget install JRSoftware.InnoSetup"
            return STATE["msg"]
    v = version()["version"]
    vs = ver_str(v)
    STATE["msg"] = "⏳ собираю установщик…"
    r = subprocess.run([str(iscc), f"/DSrcDir={OUT}", f"/DOutDir={DIST}", f"/DAppVersion={vs}", "/Q", str(BASE / "installer.iss")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, creationflags=NOWIN)
    exe = DIST / f"AIOffice-Setup-v{vs}.exe"
    if r.returncode or not exe.exists():
        STATE["msg"] = f"⚠️ сборка установщика: {(r.stderr or r.stdout).strip()[-400:]}"
        log(STATE["msg"])
        return STATE["msg"]
    STATE["msg"] = f"✅ Установщик готов: {exe} ({exe.stat().st_size // 1048576} МБ)"
    log(STATE["msg"])
    return STATE["msg"]


# ======================================================================= публикация (у владельца)

def _git(args, cwd: Path, timeout=600):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=NOWIN)


NEWS = BASE / "news.json"


def news() -> list:
    try:
        return json.loads(NEWS.read_text(encoding="utf-8"))
    except Exception:
        return []


NEWS_LOCK = threading.Lock()                     # список пишут проверка обновлений, быстрая почта и отметка «прочитано»
DM = 1_000_000                                  # с этого номера идут личные сообщения автора


def _news_put(items: list, dm_only: bool = False):
    """Новый список с сервера; отметки «прочитано» остаются. dm_only: пришли только личные, общие новости не трогаем."""
    with NEWS_LOCK:
        was = news()
        old = {n["id"]: n for n in was}
        out = [dict(n, **{k: old[n["id"]][k] for k in ("read", "told") if k in old.get(n["id"], {})}) for n in items]
        if dm_only:
            out = sorted(out + [n for n in was if n["id"] <= DM], key=lambda n: str(n.get("at")), reverse=True)
        for n in out:
            n.setdefault("read", False)
        if out != was:
            NEWS.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


def news_read(only=None):
    """Прочитано: всё или одна запись."""
    with NEWS_LOCK:
        items = news()
        for n in items:
            if only is None or n["id"] == only:
                n["read"] = True
        NEWS.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def dm_new() -> dict | None:
    """Самое раннее непрочитанное личное сообщение: его показывает любая страница офиса."""
    l = [n for n in news() if n["id"] > DM and not n.get("read")]
    return {k: l[-1].get(k) for k in ("id", "at", "text")} if l else None


def inbox():
    """Забрать личные сообщения и сказать серверу, какие прочитаны."""
    if cfg().get("UPDATE_SOURCE") == "self" or not _lic().server():
        return
    read = [n["id"] for n in news() if n["id"] > DM and n.get("read") and not n.get("told")][:20]
    rep = _force_report()
    d = _srv_post("/api/inbox", dict(_creds(), read=read, **rep), timeout=20)
    if not d.get("ok"):
        return
    _force_told(rep)
    forced(d.get("force"))
    _news_put(d.get("dm") or [], dm_only=True)
    if read:
        with NEWS_LOCK:
            items = news()
            for n in items:
                if n["id"] in read:
                    n["told"] = True
            NEWS.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")


def inbox_loop():
    while True:
        time.sleep(60)
        try:
            if O["ui_open"]():                  # окно закрыто — письма приходят вместе с проверкой обновлений
                inbox()
        except Exception:
            pass


# ---------------------------------------------------------------- «Принудительное обновление» от автора программы
# Команда приходит от сервера лицензий номером. Этапы: get — качает, wait — ждёт перезапуска, done / err — итог.
# Перезапускает обычный наблюдатель за office.py: он сам дожидается конца работы, а этапы цехов переживают перезапуск.
FORCE = BASE / "data" / "force.json"


def _force() -> dict:
    try:
        f = json.loads(FORCE.read_text(encoding="utf-8"))
        return f if isinstance(f, dict) else {}
    except (OSError, ValueError):
        return {}


def _force_set(**kw):
    FORCE.parent.mkdir(parents=True, exist_ok=True)
    FORCE.write_text(json.dumps(dict(_force(), **kw)), encoding="utf-8")


def _force_report() -> dict:
    f = _force()
    return {"force": {"id": f["id"], "st": f["st"]}} if f.get("id") and f.get("told") != f.get("st") else {}


def _force_told(rep: dict):
    if rep and _force().get("id") == rep["force"]["id"]:
        _force_set(told=rep["force"]["st"])


def forced(fid) -> bool:
    """Новая команда — выполнить один раз. True — взялись, обычное автообновление сейчас не нужно."""
    if not isinstance(fid, int) or fid <= 0 or fid == _force().get("id"):
        return False
    FORCE.parent.mkdir(parents=True, exist_ok=True)
    FORCE.write_text(json.dumps({"id": fid, "st": "get"}), encoding="utf-8")
    log("автор прислал обновление с перезапуском офиса")
    threading.Thread(target=_force_run, daemon=True).start()
    return True


def _force_say():
    try:
        inbox()
    except Exception:
        pass                                    # скажем при следующей связи


def _force_run():
    _force_say()
    ok = False
    for i in range(3):
        if i:
            time.sleep(60)
        while STATE["busy"]:
            time.sleep(2)
        if not check(True, auto=False).get("ok"):
            continue
        if STATE["update"]:
            apply()                             # новый office.py → перезапуск
            ok = not STATE["update"]
        else:                                   # версия уже последняя — только перезапуск
            os.utime(BASE / "office.py")
            ok = True
        if ok:
            break
    _force_set(st="wait" if ok else "err")
    _force_say()


def _force_start():
    f = _force()
    if f.get("st") == "wait":
        _force_set(st="done")
        _force_say()
    elif f.get("st") == "get":                  # офис выключили посреди скачивания
        _force_run()


def _lic():
    import office_license
    return office_license


def _srv_post(path: str, body: dict, timeout=60, raw=False):
    L = _lic()
    req = urllib.request.Request(L.server() + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"content-type": "application/json", "User-Agent": "ai-office-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    return data if raw else json.loads(data.decode("utf-8"))


SRV_MOVED = "Сервер лицензий переехал в другой аккаунт Cloudflare: он и обновления выпускаются через GitHub, отсюда запускать нельзя"


def srv_moved(conf: dict) -> bool:
    """Сервер разворачивали с этого ПК, а офис уже работает с другим адресом: выкладка отсюда затёрла бы переадресацию на старом."""
    new = _lic().server()
    return bool(new and conf.get("url") and conf["url"].rstrip("/") != new)


def publish(notes: str = "") -> str:
    """Новая версия всем: через сервер лицензий (Cloudflare) — получают только действующие ключи."""
    try:
        import license_deploy as LD
    except Exception:
        LD = None
    c = LD.conf() if LD else {}
    if srv_moved(c):
        return SRV_MOVED
    if not c.get("url") or not c.get("kv"):
        return "Сначала разверни сервер лицензий (раздел «Регистрация через почту и Google» ниже) — через него идут обновления"
    msg = dist_build(notes)
    if not msg.startswith("✅"):
        return msg
    v = version()
    z = DIST / f"ai_office_v{v['version']}.zip"
    lj = DIST / "latest.json"
    lj.write_text(json.dumps({k: v[k] for k in ("version", "date", "notes")}, ensure_ascii=False), encoding="utf-8")
    for key, f in (("latest.zip", z), ("latest.json", lj)):
        r = LD.wr(["kv", "key", "put", "--namespace-id", c["kv"], key, "--path", str(f)], timeout=900)
        if r.returncode:
            STATE["msg"] = f"⚠️ не удалось выложить {key}: {(r.stderr or r.stdout)[-300:]}"
            return STATE["msg"]
    if notes.strip():
        try:
            req = urllib.request.Request(f"{c['url']}/api/news/add?key={c['setup_key']}", method="POST",
                                         data=json.dumps({"text": f"🆕 Версия {v['version']}: {notes.strip()}"}).encode(),
                                         headers={"content-type": "application/json", "User-Agent": "ai-office"})
            urllib.request.urlopen(req, timeout=30).read()
        except Exception:
            pass
    log(f"версия {v['version']} опубликована на сервере лицензий")
    STATE["msg"] = f"✅ Версия {ver_str(v['version'])} опубликована на сервере — у всех обновится в течение пары часов"
    return f"✅ Версия {v['version']} опубликована — у всех обновится в течение пары часов, в офисе появится «Что нового»"


def add_news(text: str) -> str:
    try:
        import license_deploy as LD
        c = LD.conf()
        req = urllib.request.Request(f"{_lic().server() or c['url']}/api/news/add?key={c['setup_key']}", method="POST",
                                     data=json.dumps({"text": text.strip()[:3000]}).encode(), headers={"content-type": "application/json", "User-Agent": "ai-office"})
        urllib.request.urlopen(req, timeout=30).read()
        return "📰 Новость отправлена всем"
    except Exception as e:
        return f"Не получилось: {e}"


# ======================================================================= обновление (у получателей)

def _get(url: str, timeout=60) -> bytes:
    h = {"User-Agent": "ai-office-updater"}
    tok = (cfg().get("UPDATE_TOKEN") or "").strip()
    if tok:
        h["Authorization"] = f"token {tok}"
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _creds() -> dict:
    L = _lic()
    key = L.LIC.read_text(encoding="utf-8").strip() if L.LIC.exists() else ""
    return {"key": key, "machine": L.machine_code()}


def check(force: bool = False, auto: bool = True) -> dict:
    c = cfg()
    if c.get("UPDATE_SOURCE") == "self":
        return {"ok": False, "msg": "это офис-источник обновлений"}
    if not force and time.time() - STATE["checked"] < 9 * 60:      # проверка — короткий запрос, раз в 10 минут
        return {"ok": True, "update": STATE["update"]}
    STATE["checked"] = time.time()
    try:
        if _lic().server():
            try:
                stat = O["work_stat"]()               # версия и числа (сколько цехов, роликов), без названий и содержимого
            except Exception:
                stat = {}
            rep = _force_report()
            d = _srv_post("/api/update/latest", dict(_creds(), stat=stat, **rep))
            _force_told(rep)
            auto = auto and not forced(d.get("force"))
            remote = d.get("latest") or {}
            if d.get("pk_keys"):                      # сервер раздаёт ключ(и) бандла валидным лицензиям (ротация)
                try:
                    _lic().save_bundle_keys(d["pk_keys"])
                except Exception:
                    pass
            if d.get("news") is not None:
                _news_put(d["news"])
        elif c.get("UPDATE_REPO"):
            remote = json.loads(_get(f"https://raw.githubusercontent.com/{c['UPDATE_REPO']}/main/version.json").decode("utf-8"))
        else:
            return {"ok": False, "msg": "обновления не настроены"}
    except Exception as e:
        return {"ok": False, "msg": f"сервер обновлений недоступен: {e}"}
    STATE["update"] = remote if int(remote.get("version", 0) or 0) > int(version().get("version", 0)) else None
    if auto and STATE["update"] and c.get("UPDATE_AUTO", "1") == "1":
        threading.Thread(target=apply, daemon=True).start()
    return {"ok": True, "update": STATE["update"]}


def _put(dst: Path, data: bytes):
    """Записать файл обновления. Загруженный модуль ядра (.pyd) Windows перезаписать не даёт, но даёт переименовать:
    старый уходит в *.aio_old (удалится при следующем запуске), новый ложится на его место."""
    if dst.name != "office.py" and dst.exists() and dst.read_bytes() == data:      # office.py пишем всегда: по его дате офис перезапускается
        return
    tmp = dst.with_name(dst.name + ".aio_new")
    tmp.write_bytes(data)
    try:
        os.replace(tmp, dst)
        return
    except PermissionError:
        pass
    # файл занят (загруженный .pyd или удерживаемый, напр. office.ico) — пробуем переименовать старый и подложить новый
    for _ in range(3):
        try:
            old = dst.with_name(f"{dst.name}.{int(time.time() * 1000)}.aio_old")
            os.replace(dst, old)
            os.replace(tmp, dst)
            return
        except OSError:
            time.sleep(0.3)
    # жёстко заблокирован (office.ico держит запущенный офис) — не срываем обновление:
    # оставляем *.aio_new, его подложит _cleanup_old при следующем запуске
    log(f"{dst.name} заменится при перезапуске (сейчас занят другим процессом)")


def _cleanup_old():
    # сначала подложить файлы, которые не удалось заменить на ходу (были заняты, напр. office.ico) —
    # сейчас прежний процесс уже вышел, файл свободен
    for f in list(BASE.glob("*.aio_new")):
        dst = f.with_name(f.name[:-len(".aio_new")])
        try:
            os.replace(f, dst)
        except OSError:                          # всё ещё занят — не выбрасываем новый файл, подложим при следующем запуске
            pass
    for f in list(BASE.glob("*.aio_old")):
        try:
            f.unlink()
        except OSError:
            pass
    for rel in GONE:
        try:
            (BASE / rel).unlink(missing_ok=True)
        except OSError:
            pass
    # переход с открытой версии: старое обновление не умело удалять файлы — убираем исходники ядра,
    # если рядом уже стоит его скомпилированная версия (иначе код остался бы лежать открытым).
    # У владельца исходники — рабочий код, там ничего не трогаем.
    if (BASE / "license_private.key").exists() or cfg().get("UPDATE_SOURCE") == "self":
        return
    for rel in OBSOLETE:
        f = BASE / rel
        if f.suffix == ".py" and f.is_file() and (list(BASE.glob(f"{f.stem}.*.pyd")) or list(BASE.glob(f"{f.stem}.*.so"))):
            try:
                f.unlink()
            except OSError:
                pass


def apply() -> str:
    c = cfg()
    if STATE["busy"]:
        return "уже обновляюсь"
    STATE["busy"] = True
    try:
        if _lic().server():
            data = _srv_post("/api/update/zip", _creds(), timeout=600, raw=True)
        elif c.get("UPDATE_REPO"):
            data = _get(f"https://github.com/{c['UPDATE_REPO']}/archive/refs/heads/main.zip", 300)
        else:
            return "нечего обновлять"
        if not data or data[:2] != b"PK":          # сервер вернул не архив (ошибка, пустой ответ, текст) — не трогаем офис
            snippet = ""
            try:
                snippet = ": " + data.decode("utf-8", "replace").strip()[:200] if data else " (пустой ответ)"
            except Exception:
                pass
            raise RuntimeError(f"сервер обновлений вернул не архив{snippet}")
        zf = zipfile.ZipFile(io.BytesIO(data))
        root = zf.namelist()[0].split("/")[0]
        remote = json.loads(zf.read(f"{root}/version.json").decode("utf-8"))
        allowed = remote.get("code") or CODE
        bk = BASE / "backups" / f"before_update_v{remote.get('version')}_{dt.datetime.now():%Y%m%d_%H%M}"
        n = 0
        keep = {"settings.txt", "agents.json", "staff_roles.json", "start_office.bat"}     # своё у человека не трогаем
        for name in zf.namelist():
            rel = name[len(root) + 1:]
            if not rel or name.endswith("/") or rel in keep:
                continue
            if not any(rel == a or (a.endswith("/") and rel.startswith(a)) for a in allowed):
                continue
            if ".." in Path(rel).parts:
                continue
            dst = BASE / rel
            if dst.exists():
                (bk / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bk / rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if rel == "office.py":
                continue            # office.py — последним, он перезапускает офис
            _put(dst, zf.read(name))
            n += 1
        for rel in remote.get("remove") or []:          # старые открытые исходники после перехода на защищённую поставку
            f = BASE / rel
            if ".." not in Path(rel).parts and f.is_file():
                (bk / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, bk / rel)
                f.unlink()
        VERSION_FILE.write_text(json.dumps(remote, ensure_ascii=False, indent=1), encoding="utf-8")
        (BASE / "whatsnew.json").write_text(json.dumps({"version": ver_str(remote.get("version")), "notes": remote.get("notes", ""),
                                                        "shown": False}, ensure_ascii=False), encoding="utf-8")
        if f"{root}/office.py" in zf.namelist():
            _put(BASE / "office.py", zf.read(f"{root}/office.py"))     # новая дата office.py → офис перезапустится
            n += 1
        STATE["update"] = None
        STATE["msg"] = f"✅ Офис обновлён до версии {ver_str(remote.get('version'))} ({n} файлов). {remote.get('notes', '')}"
        log(STATE["msg"])
        return STATE["msg"]
    except Exception as e:
        STATE["msg"] = f"⚠️ обновление не получилось: {e}"
        log(STATE["msg"])
        return STATE["msg"]
    finally:
        STATE["busy"] = False


def loop():
    time.sleep(60)
    while True:
        try:
            check()
        except Exception:
            pass
        time.sleep(600)           # новая версия ставится сама в течение ~10 минут после выхода


def start():
    _cleanup_old()
    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=inbox_loop, daemon=True).start()
    threading.Thread(target=_force_start, daemon=True).start()


def info() -> dict:
    c = cfg()
    return {"version": version(), "repo": c.get("UPDATE_REPO", "") or (_lic().server() if _lic().server() else ""), "self": c.get("UPDATE_SOURCE") == "self",
            "auto": c.get("UPDATE_AUTO", "1") == "1", "update": STATE["update"], "msg": STATE["msg"], "busy": STATE["busy"]}
