"""Админ-панель владельца офиса: заявки, кто в сети, статистика, выпуск обновлений всем.

Файл есть в каждой копии, но без разрешения сервера бесполезен: компьютер получает доступ только после кнопки «Разрешить» в Telegram владельца.
Секрет этого компьютера придумывается здесь, хранится зашифрованным (DPAPI) в data/admin.json и на страницу офиса не попадает.
Вкладку видит только тот офис, где лежит закрытый ключ владельца или уже есть такой секрет."""
import json
import os
import secrets
import threading
import time
import urllib.error
from pathlib import Path

import secure

BASE = Path(__file__).resolve().parent
FILE = BASE / "data" / "admin.json"
O: dict = {}
STATE = {"wait": 0, "at": 0.0, "busy": False}
OPS = {"link", "state", "publish", "pause", "req", "issue", "news", "news_del", "notify", "admin_del", "note", "tester", "dm", "dm_del", "force", "revoke", "restore", "extend", "phone_del", "plans"}
_LOCK = threading.Lock()


def _token() -> str:
    try:
        return secure.dec(json.loads(FILE.read_text(encoding="utf-8")).get("t", ""))
    except (OSError, ValueError, AttributeError):
        return ""


def _make() -> str:
    with _LOCK:
        t = _token()
        if not t:
            t = secrets.token_urlsafe(36)
            FILE.parent.mkdir(parents=True, exist_ok=True)
            FILE.write_text(json.dumps({"t": secure.enc(t)}), encoding="utf-8")
        return t


def can() -> bool:
    """Показывать ли вкладку. Настоящую проверку делает сервер."""
    try:
        return O["office_license"].has_private() or FILE.exists()
    except KeyError:
        return False


def call(op: str, body: dict | None = None) -> dict:
    if op not in OPS or not can():
        return {"ok": False, "msg": "Только у владельца офиса"}
    if op == "phone_del":                        # телефоны знает сам офис, серверу о них не сообщаем
        import phone_link
        return phone_link.adm_close(str((body or {}).get("id", "")))
    D = O["office_dist"]
    b = {k: v for k, v in (body or {}).items() if k not in ("key", "machine", "admin")}
    b.update(D._creds(), admin=_make() if op == "link" else _token())
    if op == "link":
        b["pc"] = os.environ.get("COMPUTERNAME", "")[:60]
    try:
        r = D._srv_post(f"/api/admin/{op}", b, timeout=120 if op == "publish" else 30)
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": {403: "Ключ активации этого офиса не действует", 404: "Сервер ещё не умеет админ-панель: его надо обновить"}.get(e.code, f"Сервер ответил {e.code}")}
    except (OSError, ValueError) as e:
        return {"ok": False, "msg": f"Сервер недоступен: {str(e)[:120]}"}
    if op == "state" and r.get("ok"):
        STATE.update(wait=len(r.get("pending") or []) + (1 if (r.get("release") or {}).get("beta") else 0), at=time.time())
        import phone_link
        r["phones"] = phone_link.adm_list()
    return r


def badge() -> int:
    """Сколько дел ждёт владельца (заявки и готовое обновление) — для меню. Спрашивает сервер в фоне, не чаще раза в 5 минут."""
    if not _token():
        return 0
    if time.time() - STATE["at"] > 300 and not STATE["busy"]:
        STATE.update(busy=True, at=time.time())

        def go():
            try:
                call("state")
            finally:
                STATE["busy"] = False
        threading.Thread(target=go, daemon=True).start()
    return STATE["wait"]
