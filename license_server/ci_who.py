"""Чей Cloudflare подключён к сборке: почта (часть букв скрыта), имя аккаунта и начало его номера. Ничего не меняет."""
import json
import os
import re
import urllib.error
import urllib.request

API = os.environ.get("CF_API", "https://api.cloudflare.com/client/v4")
ACC = os.environ["CLOUDFLARE_ACCOUNT_ID"].strip()


def get(path: str):
    rq = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"].strip()})
    try:
        with urllib.request.urlopen(rq, timeout=30) as r:
            return json.loads(r.read())["result"], ""
    except urllib.error.HTTPError as e:
        try:
            return None, "; ".join(x.get("message", "") for x in json.loads(e.read())["errors"])[:120]
        except (ValueError, KeyError):
            return None, str(e.code)
    except (OSError, ValueError, KeyError) as e:
        return None, type(e).__name__


def hide(t: str) -> str:
    """ivan.petrov77@gmail.com → iva*****77@gmail.com: владелец узнает, посторонний — нет."""
    return re.sub(r"([\w.+-]+)@", lambda m: m[1][:3] + "*" * max(1, len(m[1]) - 5) + m[1][-2:] + "@" if len(m[1]) > 6 else m[1][:2] + "***@", t)


def main():
    out = [f"номер аккаунта начинается на {ACC[:6]}, заканчивается на {ACC[-4:]}"]
    for name, path, pick in (("почта", "/user", lambda r: r.get("email", "")), ("аккаунт", f"/accounts/{ACC}", lambda r: r.get("name", "")),
                             ("аккаунты ключа", "/accounts", lambda r: ", ".join(x.get("name", "") for x in r)),
                             ("участники", f"/accounts/{ACC}/members", lambda r: ", ".join((x.get("user") or {}).get("email", "") for x in r)),
                             ("адрес", f"/accounts/{ACC}/workers/subdomain", lambda r: r.get("subdomain", ""))):
        r, err = get(path)
        out.append(f"{name}: {hide(pick(r)) or 'пусто'}" if r is not None else f"{name}: не показывает ({err})")
    print("::notice::" + " | ".join(out))


if __name__ == "__main__":
    main()
