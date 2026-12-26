"""Развёртывание сервера лицензий из сборки (Actions → «Сборка и выпуск» → server = true).
На сервере держится активация всех пользователей, поэтому: сверяем его ответы до и после, убеждаемся, что новый код
не потеряет ничего из того, что уже работает, и при любом расхождении возвращаем прежнюю версию. Секреты не читаем и не выводим."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
URL = os.environ.get("SERVER_URL") or (HERE.parent / "license_server.txt").read_text(encoding="utf-8").strip().rstrip("/")
NAME = re.search(r'^name = "([^"]+)"', (HERE / "wrangler.toml").read_text(encoding="utf-8"), re.M)[1]
SRV = int(re.search(r"^const SRV = (\d+)", (HERE / "src/index.js").read_text(encoding="utf-8"), re.M)[1])
WR = os.environ.get("WRANGLER", "npx --yes wrangler@3").split()
ROUTE = re.compile(r"""["'`](/(?:api|auth|tg|p|login|setup)(?:/[a-z_/]*)?)["'`]""")
FAKE = {"key": "ci-probe", "machine": "CI-PROBE"}            # такого ключа нет: сервер отвечает отказом и ничего не пишет


def say(t: str, kind: str = "notice"):
    print(f"::{kind}::{t}", flush=True)


def stop(t: str):
    say(t, "error")
    sys.exit(1)


def wr(*a, timeout=300) -> subprocess.CompletedProcess:
    return subprocess.run([*WR, *a], cwd=HERE, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def tail(r) -> str:
    t = re.sub(r"\s+", " ", re.sub(r"\x1b\[[0-9;]*m", "", (r.stderr or "") + (r.stdout or "")))
    m = re.search(r"\[?ERROR\]? .*", t)                      # сама причина, а не хвост с советами
    return m[0][:500] if m else t[-500:]


def ask(path: str, body: dict | None = None):
    rq = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                                headers={"User-Agent": "ai-office-ci", "Content-Type": "application/json", "Cache-Control": "no-cache"})
    for n in range(3):
        try:
            with urllib.request.urlopen(rq, timeout=30) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except OSError as e:
            err = str(e)
            time.sleep(3)
    return 0, err


def info() -> dict:
    try:
        return json.loads(ask("/api/info")[1])
    except ValueError:
        return {}


def probe() -> dict:
    i = info()
    return {"главная": ask("/"), "бот": (i.get("ok"), i.get("bot")), "проверка ключа": ask("/api/check", FAKE), "заявка": ask("/api/req/ci-probe"),
            "обновления": ask("/api/update/latest", FAKE), "уведомления": ask("/api/notify/poll", FAKE), "вход": ask("/login")[0]}


def differ(before: dict, after: dict) -> list[str]:
    """Что стало отвечать иначе. Чего раньше не было вовсе (404) — может появиться, это не поломка."""
    return [k for k in before if before[k] != after[k] and before[k] != 404 and not (isinstance(before[k], tuple) and before[k][0] == 404)]


def names() -> list[str]:
    r = wr("secret", "list")
    m = re.search(r"\[.*\]", r.stdout, re.S)
    if r.returncode or not m:
        stop("не вижу список секретов сервера: " + tail(r))
    return sorted(x["name"] for x in json.loads(m[0]))


def version() -> str:
    r = wr("deployments", "status", "--json")
    m = re.search(r"\{.*\}", r.stdout, re.S)
    if r.returncode or not m:
        stop("у ключа Cloudflare нет доступа к серверу лицензий, ничего не менял: " + tail(r))
    return max(json.loads(m[0])["versions"], key=lambda v: v.get("percentage", 0))["version_id"]


def live() -> str:
    if os.environ.get("LIVE_FILE"):
        return Path(os.environ["LIVE_FILE"]).read_text(encoding="utf-8")
    rq = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID']}/workers/scripts/{NAME}/content/v2",
                                headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"]})
    with urllib.request.urlopen(rq, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def main():
    was, sec, before = version(), names(), probe()
    if not before["бот"][0] or before["проверка ключа"][0] != 200:
        stop(f"сервер и до обновления отвечает не так, как надо, — не трогаю: {before['проверка ключа']}")
    r = wr("deploy", "--dry-run", "--outdir", "out")
    if r.returncode:
        stop("новый код не собирается: " + tail(r))
    try:
        old = set(ROUTE.findall(live()))
    except Exception as e:
        stop(f"не смог прочитать код, который работает сейчас, — не трогаю: {type(e).__name__} {str(e)[:120]}")
    lost = old - set(ROUTE.findall((HERE / "out/index.js").read_text(encoding="utf-8")))
    if lost or not old:
        stop(f"на сервере есть то, чего нет в новом коде, — не трогаю: {sorted(lost)}")
    say(f"до обновления: версия {was[:8]}, srv {info().get('srv', 1)}, адресов {len(old)}, секретов {len(sec)}")
    r = wr("deploy", "--keep-vars", timeout=600)
    bad = "" if r.returncode == 0 else "не выложился: " + tail(r)
    if not bad:
        seen = 0
        for _ in range(30):
            seen = seen + 1 if info().get("srv") == SRV else 0
            if seen >= 3:
                break
            time.sleep(4)
        after = probe()
        diff = differ(before, after)
        code, text = max(ask("/api/learn/list", FAKE), ask("/api/admin/state", FAKE), key=lambda r: r[0] != 403)      # обе закрыты для чужого ключа
        bad = "новая версия не отвечает" if seen < 3 else "изменились ответы: " + ", ".join(diff) if diff else \
            f"общая база или админ-панель отвечает {code}: {text[:80]}" if code != 403 else "пропали секреты" if set(sec) - set(names()) else ""
    if not bad:
        say(f"сервер обновлён: srv {SRV}, прежние ответы совпали, общая база включена")
        return
    if version() != was:
        b = wr("rollback", was, "--yes", "--message", "auto rollback")
        for _ in range(20):
            if version() == was and probe() == before:
                stop(f"вернул прежнюю версию ({bad})")
            time.sleep(4)
        stop(f"ВНИМАНИЕ: откат не подтвердился ({bad}); {tail(b)}")
    stop(f"сервер прежний ({bad})")


if __name__ == "__main__":
    main()
