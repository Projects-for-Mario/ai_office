"""Чей Cloudflare подключён к сборке (часть букв почты скрыта), на месте ли файлы обновлений и отвечают ли серверы. Ничего не меняет."""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
KV = re.search(r'^id = "([^"]+)"', (HERE / "wrangler.toml").read_text(encoding="utf-8"), re.M)[1]
NOW = (HERE.parent / "license_server.txt").read_text(encoding="utf-8").strip().rstrip("/")
OLD = "https://ai-office-license.auto-launcher-diag.workers.dev"        # прежний адрес: пересылает на новый (move/moved.js)
API = os.environ.get("CF_API", "https://api.cloudflare.com/client/v4")
ACC = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()


def get(path: str):
    rq = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"].strip()})
    try:
        with urllib.request.urlopen(rq, timeout=30) as r:
            d = json.loads(r.read())
            return d.get("result", d), ""                  # файл из хранилища приходит как есть, без обёртки "result"
    except urllib.error.HTTPError as e:
        try:
            return None, "; ".join(x.get("message", "") for x in json.loads(e.read())["errors"])[:120]
        except (ValueError, KeyError):
            return None, str(e.code)
    except (OSError, ValueError, KeyError) as e:
        return None, type(e).__name__


def alive(url: str) -> str:
    try:
        with urllib.request.urlopen(urllib.request.Request(url + "/api/info", headers={"User-Agent": "ai-office-ci"}), timeout=30) as r:
            d = json.loads(r.read())
        return f"отвечает (srv {d.get('srv', 1)}, бот {'есть' if d.get('bot') else 'НЕТ'})"
    except (OSError, ValueError) as e:
        return f"НЕ отвечает ({str(e)[:60]})"


def hide(t: str) -> str:
    """ivan.petrov77@gmail.com → iva*****77@gmail.com: владелец узнает, посторонний — нет."""
    return re.sub(r"([\w.+-]+)@", lambda m: m[1][:3] + "*" * max(1, len(m[1]) - 5) + m[1][-2:] + "@" if len(m[1]) > 6 else m[1][:2] + "***@", t)


def main():
    out = [f"номер аккаунта начинается на {ACC[:6]}, заканчивается на {ACC[-4:]}"]
    for name, path, pick in (("почта", "/user", lambda r: r.get("email", "")), ("аккаунт", f"/accounts/{ACC}", lambda r: r.get("name", "")),
                             ("аккаунты ключа", "/accounts", lambda r: ", ".join(x.get("name", "") for x in r)),
                             ("участники", f"/accounts/{ACC}/members", lambda r: ", ".join((x.get("user") or {}).get("email", "") for x in r)),
                             ("файлы обновлений", f"/accounts/{ACC}/storage/kv/namespaces/{KV}/keys", lambda r: ", ".join(x["name"] for x in r)),
                             ("обновление", f"/accounts/{ACC}/storage/kv/namespaces/{KV}/values/latest.json", lambda r: f"версия {r['version']} от {r.get('date', '')}"),
                             ("серверы", f"/accounts/{ACC}/workers/scripts", lambda r: ", ".join(x["id"] for x in r)),
                             ("адрес", f"/accounts/{ACC}/workers/subdomain", lambda r: r.get("subdomain", ""))):
        r, err = get(path)
        out.append(f"{name}: {hide(pick(r)) or 'пусто'}" if r is not None else f"{name}: не показывает ({err})")
    out += [f"новый адрес {alive(NOW)}", f"старый адрес {alive(OLD)}"]
    print("::notice::" + " | ".join(out))


if __name__ == "__main__":
    main()
