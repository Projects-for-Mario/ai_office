"""Сервер лицензий ИИ-офиса на Cloudflare владельца: развернуть / обновить из офиса.
Секреты (токен бота, ключи почты и Google, ключ подписи) вводит владелец в своём офисе — они уходят прямо
в Cloudflare (wrangler secret put) и в чат/логи не попадают. Проект Worker — папка license_server."""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROJ = BASE / "license_server"
CONF = BASE / "license_server.json"        # что уже настроено (без значений секретов)
STATE = {"busy": False, "log": []}
NOWIN = 0x08000000 if os.name == "nt" else 0


def log(m):
    STATE["log"].append(m)
    STATE["log"] = STATE["log"][-40:]


def conf() -> dict:
    try:
        return json.loads(CONF.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_conf(c: dict):
    CONF.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")


def _npx() -> str:
    return shutil.which("npx.cmd") or shutil.which("npx") or r"C:\Program Files\nodejs\npx.cmd"


WLOG = BASE / "license_server" / "deploy.log"


def _wrangler_cmd() -> list[str]:
    """Wrangler ставится один раз в папку license_server (npm install), дальше запускается напрямую — без долгого npx."""
    local = PROJ / "node_modules" / ".bin" / ("wrangler.cmd" if os.name == "nt" else "wrangler")
    if not local.exists():
        npm = shutil.which("npm.cmd") or shutil.which("npm") or r"C:\Program Files\nodejs\npm.cmd"
        log("⏳ первый раз ставлю Wrangler (инструмент Cloudflare), 1–3 минуты…")
        cmd = [npm, "install", "--no-audit", "--no-fund", "wrangler@3"]
        if os.name == "nt":
            cmd = ["cmd", "/c", *cmd]
        r = subprocess.run(cmd, cwd=str(PROJ), capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=900, creationflags=NOWIN, stdin=subprocess.DEVNULL)
        with open(WLOG, "a", encoding="utf-8") as f:
            f.write("$ npm install wrangler@3\n" + (r.stdout or "")[-3000:] + (r.stderr or "")[-3000:] + "\n")
        if not local.exists():
            raise RuntimeError("Wrangler не поставился: " + (r.stderr or r.stdout or "")[-300:])
        log("✅ Wrangler готов")
    return (["cmd", "/c", str(local)] if os.name == "nt" else [str(local)])


def wr(args, inp: str | None = None, timeout=600) -> subprocess.CompletedProcess:
    cmd = _wrangler_cmd() + list(args)
    env = dict(os.environ, WRANGLER_SEND_METRICS="false")
    r = subprocess.run(cmd, cwd=str(PROJ), input=inp if inp is not None else "", capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=NOWIN, env=env)
    with open(WLOG, "a", encoding="utf-8") as f:       # без секретов: вывод wrangler их не печатает, ввод не пишем
        f.write(f"$ wrangler {' '.join(a for a in args if a not in ('put',))}\n{(r.stdout or '')[-2000:]}{(r.stderr or '')[-2000:]}\n")
    return r


def tg_chat_id(token: str) -> str:
    """Владелец пишет новому боту /start — находим его id в getUpdates."""
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/deleteWebhook", timeout=20).read()   # иначе getUpdates недоступен
    except Exception:
        pass
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20) as r:
        d = json.loads(r.read().decode())
    for u in reversed(d.get("result", [])):
        m = u.get("message") or {}
        if m.get("from", {}).get("id"):
            return str(m["from"]["id"])
    return ""


def deploy(secrets_in: dict) -> None:
    """secrets_in: TG_TOKEN, RESEND_KEY, MAIL_FROM, GOOGLE_ID, GOOGLE_SECRET (пустые — не менять)."""
    if STATE["busy"]:
        return
    STATE.update(busy=True, log=[])
    c = conf()
    try:
        if not PROJ.exists():
            raise RuntimeError("нет папки license_server")
        log("⏳ проверяю вход в Cloudflare…")
        who = wr(["whoami"], timeout=300)
        if "You are logged in" not in (who.stdout + who.stderr):
            log("🔑 Открываю вход в Cloudflare в браузере — войди и нажми Allow (до 5 минут)…")
            lg = wr(["login"], timeout=420)
            if lg.returncode:
                raise RuntimeError("вход в Cloudflare не выполнен")
        log("✅ Cloudflare: вход есть")
        toml = (PROJ / "wrangler.toml").read_text(encoding="utf-8")
        if "REPLACE_WITH_ID" in toml:
            r = wr(["d1", "create", "ai_office_license"])
            m = re.search(r'database_id\s*=\s*"([0-9a-f\-]{36})"', r.stdout + r.stderr)
            if not m:
                lst = wr(["d1", "list", "--json"])
                try:
                    m2 = next((x["uuid"] for x in json.loads(lst.stdout) if x.get("name") == "ai_office_license"), None)
                except Exception:
                    m2 = None
                if not m2:
                    raise RuntimeError("не получилось создать базу D1: " + (r.stderr or r.stdout)[-300:])
                dbid = m2
            else:
                dbid = m.group(1)
            (PROJ / "wrangler.toml").write_text(toml.replace("REPLACE_WITH_ID", dbid), encoding="utf-8")
            log("✅ база лицензий создана")
        toml = (PROJ / "wrangler.toml").read_text(encoding="utf-8")
        if "REPLACE_WITH_KV_ID" in toml:
            r = wr(["kv", "namespace", "create", "REL"])
            m = re.search(r'id\s*=\s*"([0-9a-f]{32})"', r.stdout + r.stderr)
            if not m:
                raise RuntimeError("не получилось создать хранилище обновлений (KV): " + (r.stderr or r.stdout)[-300:])
            (PROJ / "wrangler.toml").write_text(toml.replace("REPLACE_WITH_KV_ID", m.group(1)), encoding="utf-8")
            c["kv"] = m.group(1)
            log("✅ хранилище обновлений создано")
        r = wr(["d1", "execute", "ai_office_license", "--remote", "--file", "schema.sql", "-y"])
        log("✅ таблицы на месте" if r.returncode == 0 else "⚠️ таблицы: " + (r.stderr or r.stdout)[-200:])
        r = wr(["deploy"], timeout=900)
        m = re.search(r"https://[\w.\-]+\.workers\.dev", r.stdout + r.stderr)
        if r.returncode or not m:
            raise RuntimeError("выкладка не удалась: " + (r.stderr or r.stdout)[-400:])
        url = m.group(0)
        log(f"✅ сервер выложен: {url}")
        put = {}
        sk_file = BASE / "license_private.key"
        if not c.get("sign"):
            import secure
            put["SIGN_KEY"] = secure.dec(sk_file.read_text(encoding="utf-8").strip())
        if not c.get("setup_key"):
            c["setup_key"] = secrets.token_urlsafe(18)
        if not c.get("setup_key_set"):
            put["SETUP_KEY"] = c["setup_key"]
        tok = (secrets_in.get("TG_TOKEN") or "").strip()
        if tok:
            log("⏳ ищу тебя в боте (сообщение /start)…")
            cid = tg_chat_id(tok)
            if not cid:
                try:
                    me = json.loads(urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/getMe", timeout=20).read().decode())
                    bn = "@" + me["result"]["username"]
                except Exception:
                    bn = "твой бот"
                raise RuntimeError(f"этот токен — от бота {bn}, и он не видит твоего /start. Открой именно {bn}, напиши ему /start "
                                   "и снова нажми «Развернуть» (если токен от другого бота — возьми токен этого бота в @BotFather → /mybots → API Token)")
            put["TG_TOKEN"] = tok
            put["TG_ADMIN"] = cid
        elif not c.get("tg"):
            raise RuntimeError("вставь токен бота")
        for k in ("BREVO_KEY", "RESEND_KEY", "MAIL_FROM", "GOOGLE_ID", "GOOGLE_SECRET"):
            if (secrets_in.get(k) or "").strip():
                put[k] = secrets_in[k].strip()
        for k, v in put.items():
            log(f"⏳ сохраняю {k} в Cloudflare…")
            r = wr(["secret", "put", k], inp=v + "\n")
            if r.returncode:
                raise RuntimeError(f"секрет {k} не сохранился: " + (r.stderr or r.stdout)[-200:])
            c[{"SIGN_KEY": "sign", "TG_TOKEN": "tg", "TG_ADMIN": "tg_admin", "RESEND_KEY": "mail", "BREVO_KEY": "mail", "MAIL_FROM": "mail_from",
               "GOOGLE_ID": "google", "GOOGLE_SECRET": "google_secret", "SETUP_KEY": "setup_key_set"}[k]] = True
            log(f"✅ {k} сохранён в Cloudflare")
        c["url"] = url
        save_conf(c)
        with urllib.request.urlopen(urllib.request.Request(f"{url}/setup?key={c['setup_key']}", headers={"User-Agent": "ai-office"}),
                                    timeout=30) as resp:
            res = json.loads(resp.read().decode())
        log(f"✅ бот подключён: {'да' if res.get('webhook') else 'нет'} · почта: {'да' if res.get('mail') else 'нет'} · Google: {'да' if res.get('google') else 'нет'}")
        (BASE / "license_server.txt").write_text(url, encoding="utf-8")
        log("✅ Готово. Новые сборки и обновления будут регистрироваться через этот сервер.")
    except Exception as e:
        log(f"⚠️ {e}")
    finally:
        save_conf(c)
        STATE["busy"] = False


def start(secrets_in: dict) -> str:
    threading.Thread(target=deploy, args=(secrets_in,), daemon=True).start()
    return "Разворачиваю сервер лицензий… ход — ниже"


def info() -> dict:
    c = conf()
    return {"url": c.get("url", ""), "tg": bool(c.get("tg")), "mail": bool(c.get("mail")), "google": bool(c.get("google")),
            "busy": STATE["busy"], "log": STATE["log"][-20:],
            "google_redirect": (c.get("url", "") + "/auth/google/callback") if c.get("url") else ""}
