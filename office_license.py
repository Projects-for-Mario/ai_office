"""Ключи активации ИИ-офиса.

У владельца (источник обновлений) лежит закрытый ключ license_private.key — им он подписывает ключи для знакомых.
В копии офиса есть только открытый ключ license_public.txt: он проверяет подпись, но выпустить новый ключ не может.
Ключ привязан к «коду ПК» (отпечаток Windows MachineGuid): переданный другому человеку софт с чужим ключом не запустится.
Подпись — Ed25519 (RFC 8032), чистый Python без внешних библиотек."""
import base64
import datetime as dt
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

BASE = Path(__file__).resolve().parent
PRIV = BASE / "license_private.key"
PUB = BASE / "license_public.txt"
LIC = BASE / "license.key"            # ключ, который ввёл получатель
ISSUED = BASE / "licenses_issued.json"
CONTACTS = BASE / "contacts.json"
SERVER_FILE = BASE / "license_server.txt"     # адрес сервера лицензий (кладётся в сборку)
STATE_FILE = BASE / "license_state.json"       # последняя онлайн-проверка
GRACE_DAYS = 7
EPOCH = dt.date(2026, 1, 1)

# ----------------------------------------------------------------------- Ed25519 (RFC 8032, эталонная реализация)
_p = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_d = -121665 * pow(121666, _p - 2, _p) % _p
_I = pow(2, (_p - 1) // 4, _p)


def _sha512(b):
    return hashlib.sha512(b).digest()


def _xrecover(y):
    xx = (y * y - 1) * pow(_d * y * y + 1, _p - 2, _p)
    x = pow(xx, (_p + 3) // 8, _p)
    if (x * x - xx) % _p != 0:
        x = (x * _I) % _p
    if x % 2 != 0:
        x = _p - x
    return x


_By = 4 * pow(5, _p - 2, _p) % _p
_B = (_xrecover(_By), _By, 1, _xrecover(_By) * _By % _p)


def _add(P, Q):
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % _p
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % _p
    C = 2 * P[3] * Q[3] * _d % _p
    D = 2 * P[2] * Q[2] % _p
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _p, G * H % _p, F * G % _p, E * H % _p)


def _mul(P, e):
    Q = (0, 1, 1, 0)
    while e > 0:
        if e & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        e >>= 1
    return Q


def _enc_point(P):
    zi = pow(P[2], _p - 2, _p)
    x, y = P[0] * zi % _p, P[1] * zi % _p
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _dec_point(s):
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _xrecover(y)
    if (x & 1) != sign:
        x = _p - x
    P = (x, y, 1, x * y % _p)
    if (-x * x + y * y - 1 - _d * x * x * y * y) % _p != 0:
        raise ValueError("точка не на кривой")
    return P


def _secret_expand(sk):
    h = _sha512(sk)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_from_secret(sk: bytes) -> bytes:
    a, _ = _secret_expand(sk)
    return _enc_point(_mul(_B, a))


def sign(sk: bytes, msg: bytes) -> bytes:
    a, prefix = _secret_expand(sk)
    A = _enc_point(_mul(_B, a))
    r = int.from_bytes(_sha512(prefix + msg), "little") % _L
    R = _enc_point(_mul(_B, r))
    h = int.from_bytes(_sha512(R + A + msg), "little") % _L
    s = (r + h * a) % _L
    return R + int.to_bytes(s, 32, "little")


def verify(pk: bytes, msg: bytes, sig: bytes) -> bool:
    try:
        if len(sig) != 64 or len(pk) != 32:
            return False
        A, R = _dec_point(pk), _dec_point(sig[:32])
        s = int.from_bytes(sig[32:], "little")
        if s >= _L:
            return False
        h = int.from_bytes(_sha512(sig[:32] + pk + msg), "little") % _L
        P1 = _mul(_B, s)
        P2 = _add(R, _mul(A, h))
        return _enc_point(P1) == _enc_point(P2)
    except Exception:
        return False


# ----------------------------------------------------------------------- код ПК и ключи

def machine_code() -> str:
    """Короткий код этого ПК (10 байт отпечатка MachineGuid Windows) — его получатель отправляет владельцу."""
    raw = ""
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                           winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0))
        raw = winreg.QueryValueEx(k, "MachineGuid")[0]
    except Exception:
        try:
            raw = Path("/etc/machine-id").read_text().strip()
        except Exception:
            raw = os.environ.get("COMPUTERNAME", "") + str(Path.home())
    h = hashlib.sha256(("ai-office:" + raw).encode()).digest()[:10]
    s = base64.b32encode(h).decode().rstrip("=")
    return "-".join(s[i:i + 4] for i in range(0, len(s), 4))


def _code_bytes(code: str) -> bytes:
    s = re.sub(r"[^A-Z2-7]", "", code.upper())
    if len(s) != 16:
        raise ValueError("неверный код ПК")
    return base64.b32decode(s)


def _b32(b: bytes) -> str:
    return base64.b32encode(b).decode().rstrip("=")


def _unb32(s: str) -> bytes:
    s = re.sub(r"[^A-Z2-7]", "", s.upper())
    return base64.b32decode(s + "=" * (-len(s) % 8))


def has_private() -> bool:
    return PRIV.exists()


def ensure_keys():
    """У владельца: создать пару ключей один раз."""
    if not PRIV.exists():
        sk = secrets.token_bytes(32)
        PRIV.write_text(base64.b64encode(sk).decode(), encoding="utf-8")
        PUB.write_text(base64.b64encode(public_from_secret(sk)).decode(), encoding="utf-8")
    elif not PUB.exists():
        sk = base64.b64decode(_priv_text())
        PUB.write_text(base64.b64encode(public_from_secret(sk)).decode(), encoding="utf-8")


def issue(code: str, name: str, days: int = 0) -> dict:
    """Выпустить ключ для ПК с кодом code. days=0 — бессрочно."""
    ensure_keys()
    mb = _code_bytes(code)
    if len(mb) != 10:
        raise ValueError("неверный код ПК")
    sk = base64.b64decode(_priv_text())
    issued = json.loads(ISSUED.read_text(encoding="utf-8")) if ISSUED.exists() else []
    lid = (max([x["id"] for x in issued] + [0]) + 1) % 65536
    exp = (dt.date.today() + dt.timedelta(days=days) - EPOCH).days if days > 0 else 0
    payload = bytes([1]) + mb + exp.to_bytes(2, "big") + lid.to_bytes(2, "big")
    key = _b32(payload + sign(sk, payload))
    key = "AIO-" + "-".join(key[i:i + 6] for i in range(0, len(key), 6))
    rec = {"id": lid, "name": name.strip()[:80], "code": code.upper().strip(), "days": days,
           "until": (EPOCH + dt.timedelta(days=exp)).isoformat() if exp else "", "at": dt.datetime.now().isoformat(timespec="minutes"),
           "key": key, "revoked": False}
    issued.append(rec)
    ISSUED.write_text(json.dumps(issued, ensure_ascii=False, indent=1), encoding="utf-8")
    return rec


def check_key(key: str) -> tuple[bool, str, dict]:
    if not PUB.exists():
        return False, "в программе нет открытого ключа проверки", {}
    try:
        raw = _unb32(key.replace("AIO-", "", 1))
        payload, sig = raw[:15], raw[15:]
        pk = base64.b64decode(PUB.read_text(encoding="utf-8").strip())
        if len(payload) != 15 or not verify(pk, payload, sig):
            return False, "ключ неверный", {}
        if payload[1:11] != _code_bytes(machine_code()):
            return False, "этот ключ выдан для другого компьютера", {}
        exp = int.from_bytes(payload[11:13], "big")
        lid = int.from_bytes(payload[13:15], "big")
        until = EPOCH + dt.timedelta(days=exp) if exp else None
        if until and dt.date.today() > until:
            return False, f"срок ключа закончился {until:%d.%m.%Y}", {"id": lid}
        return True, "ok", {"id": lid, "until": until.isoformat() if until else ""}
    except Exception:
        return False, "ключ неверный", {}


def server() -> str:
    try:
        return SERVER_FILE.read_text(encoding="utf-8").strip().rstrip("/")
    except Exception:
        return ""


def _state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _http(method: str, url: str, body: dict | None = None, timeout=15) -> dict:
    import urllib.request
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"content-type": "application/json", "User-Agent": "ai-office"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _smbios_uuid(raw: bytes) -> str:
    """Номер материнской платы из таблицы SMBIOS (запись «System Information»). Пустые и заводские одинаковые номера не считаются."""
    i = 8                                                       # заголовок RawSMBIOSData
    while i + 4 <= len(raw):
        kind, size = raw[i], raw[i + 1]
        if size < 4:
            break
        if kind == 1 and size >= 24:
            u = raw[i + 8:i + 24].hex()
            return "" if len(set(u)) < 4 or u in ("00020003000400050006000700080009", "03000200040005000006000700080009") else u
        end = raw.find(b"\0\0", i + size)
        if end < 0:
            break
        i = end + 2
    return ""


def hardware_code() -> str:
    """Отпечаток железа: не меняется после переустановки Windows, поэтому второй пробный период не включится. Сам номер никуда не уходит."""
    try:
        import ctypes
        get, sig = ctypes.windll.kernel32.GetSystemFirmwareTable, 0x52534D42
        n = get(sig, 0, None, 0)
        buf = ctypes.create_string_buffer(n)
        u = _smbios_uuid(buf.raw) if n and get(sig, 0, buf, n) else ""
    except Exception:
        u = ""
    return hashlib.sha256(("ai-office:hw:" + u).encode()).hexdigest()[:32] if u else ""


def _pc_name() -> str:
    return os.environ.get("COMPUTERNAME", "")[:60]


def _key_id(key: str) -> int:
    return int.from_bytes(_unb32(key.replace("AIO-", "", 1))[13:15], "big")


def can_trial() -> bool:
    """Ключа на этом ПК не было: можно спросить пробный период. Положен ли он, решает сервер."""
    return bool(server()) and not has_private() and not LIC.exists()


def trial_start() -> dict:
    """Первая установка: сервер сам выдаёт ключ на несколько дней. Срок считает он, а не часы этого ПК."""
    if not can_trial():
        return {"ok": False, "reason": "used"}
    try:
        r = _http("POST", f"{server()}/api/trial", {"machine": machine_code(), "hw": hardware_code(), "pc": _pc_name()}, timeout=25)
    except Exception:
        return {"ok": False, "reason": "net", "msg": "Нет связи с сервером. Проверь интернет, попробую ещё раз сам"}
    if not r.get("ok"):
        return {"ok": False, "reason": r.get("reason", ""), "msg": r.get("msg", "")}
    res = activate(str(r.get("key", "")))
    if res["ok"]:
        st = _state()
        st.update(trial=r.get("lid"), known=True, block="", last_ok=dt.datetime.now().isoformat(timespec="minutes"))
        STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    return {"ok": res["ok"], "until": r.get("until", ""), "msg": res["msg"]}


def plans() -> dict:
    """Сроки и цены для формы продления: их меняет автор на сервере."""
    try:
        return _http("GET", f"{server()}/api/plans", timeout=15) if server() else {"ok": False}
    except Exception:
        return {"ok": False}


def renew(b: dict) -> dict:
    """Заявка на продление: автор получает её в Telegram."""
    if not server():
        return {"ok": False, "msg": "в этой копии нет сервера лицензий — введи ключ вручную"}
    try:
        r = _http("POST", f"{server()}/api/renew", {"machine": machine_code(), "pc": _pc_name(), "days": b.get("days"),
                                                   **{k: str(b.get(k) or "")[:500] for k in ("name", "contact", "note")}}, timeout=25)
    except Exception:
        return {"ok": False, "msg": "Заявка не ушла: нет связи с сервером. Проверь интернет и нажми ещё раз"}
    if r.get("ok"):
        st = _state()
        st.pop("req", None)                                     # ответ ждём по коду ПК, а не по старой заявке
        st["renew"] = dt.datetime.now().isoformat(timespec="minutes")
        STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    return r


def renew_state() -> dict:
    """Что с заявкой, пока офис ещё работает. Автор одобрил — берём новый ключ без перезапуска."""
    if not server() or has_private():
        return {"status": "none"}
    try:
        r = _http("GET", f"{server()}/api/bymachine/{machine_code()}", timeout=15)
    except Exception:
        return {"status": "error"}
    st, new = _state(), str(r.get("key") or "")
    if r.get("status") == "approved":
        if not st.get("renew"):
            return {"status": "none"}
        cur = LIC.read_text(encoding="utf-8").strip() if LIC.exists() else ""
        if new and new != cur and check_key(new)[0]:
            LIC.write_text(new, encoding="utf-8")
        st.pop("renew", None)
        st.update(block="", last_ok=dt.datetime.now().isoformat(timespec="minutes"))
        STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    return {"status": r.get("status", "none")}


def next_check() -> float:
    """Через сколько секунд снова сверяться с сервером: обычно раз в 12 часов, а если ждём ответа или кончается пробный период — раньше."""
    s, st, info = 12 * 3600.0, _state(), status()
    now = dt.datetime.now()
    try:
        if st.get("renew") and now - dt.datetime.fromisoformat(st["renew"]) < dt.timedelta(days=7):
            s = 600.0
        if info.get("trial") and info.get("until"):
            s = min(s, (dt.datetime.fromisoformat(info["until"]) + dt.timedelta(days=1, minutes=1) - now).total_seconds())
    except ValueError:
        pass
    return max(60.0, s)


def online_start() -> dict:
    """Регистрация/вход: заявка на сервере, ссылка на страницу входа (почта или Google)."""
    srv = server()
    if not srv:
        return {"ok": False, "msg": "в этой копии нет сервера лицензий — введи ключ вручную"}
    r = _http("POST", f"{srv}/api/start", {"machine": machine_code(), "pc": os.environ.get("COMPUTERNAME", "")[:60]})
    if r.get("ok"):
        st = _state()
        st["req"] = r["req"]
        STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    return r


def online_bot() -> str:
    try:
        return _http("GET", f"{server()}/api/info", timeout=10).get("bot", "") if server() else ""
    except Exception:
        return ""


def online_poll_machine() -> dict:
    """Человек отправил код ПК боту — ждём, когда владелец выдаст ключ, и активируемся сами."""
    if not server():
        return {"status": "none"}
    try:
        r = _http("GET", f"{server()}/api/bymachine/{machine_code()}", timeout=15)
    except Exception as e:
        return {"status": "error", "msg": str(e)[:200]}
    if r.get("status") == "approved" and r.get("key"):
        res = activate(r["key"])
        if res["ok"]:
            st = _state()
            st.pop("renew", None)
            st.update(last_ok=dt.datetime.now().isoformat(timespec="minutes"), block="")
            STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
        return {"status": "approved", "ok": res["ok"], "msg": res["msg"]}
    return {"status": r.get("status", "none"), "msg": r.get("msg", "")}


def online_poll() -> dict:
    srv, st = server(), _state()
    if not srv or not st.get("req"):
        return {"status": "none"}
    try:
        r = _http("GET", f"{srv}/api/req/{st['req']}")
    except Exception as e:
        return {"status": "error", "msg": str(e)[:200]}
    if r.get("status") == "approved" and r.get("key"):
        res = activate(r["key"])
        if res["ok"]:
            st.pop("req", None)
            st.update(last_ok=dt.datetime.now().isoformat(timespec="minutes"), block="")
            STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
        return {"status": "approved", "ok": res["ok"], "msg": res["msg"]}
    return {"status": r.get("status", "unknown"), "msg": r.get("msg", "")}


def online_check() -> dict:
    """Раз в сутки: ключ не отозван и не перенесён на другой ПК. Без связи — работает до GRACE_DAYS дней."""
    srv = server()
    key = LIC.read_text(encoding="utf-8").strip() if LIC.exists() else ""
    if not srv or not key or has_private():
        return {"ok": True}
    st = _state()
    try:
        r = _http("POST", f"{srv}/api/check", {"key": key, "machine": machine_code()})
        st = _state()                                           # пока ждали ответ, человек мог отправить заявку
        if r.get("ok"):
            st.update(last_ok=dt.datetime.now().isoformat(timespec="minutes"), block="", known=bool(r.get("known")))
            if r.get("key") and r["key"] != key and check_key(r["key"])[0]:      # автор сменил срок: берём новый ключ
                LIC.write_text(r["key"], encoding="utf-8")
                st.pop("renew", None)
        elif r.get("known"):
            st["block"] = r.get("msg") or "ключ больше не действует"
    except Exception:
        pass
    STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    return {"ok": not st.get("block")}


def status() -> dict:
    """Состояние активации этой копии офиса."""
    if has_private():
        return {"active": True, "owner": True, "code": machine_code()}
    key = LIC.read_text(encoding="utf-8").strip() if LIC.exists() else ""
    ok, msg, info = check_key(key) if key else (False, "офис ещё не активирован", {})
    st = _state()
    if ok and st.get("block"):
        ok, msg = False, st["block"]
    if ok and server() and st.get("known") and st.get("last_ok"):
        try:
            if dt.datetime.now() - dt.datetime.fromisoformat(st["last_ok"]) > dt.timedelta(days=GRACE_DAYS):
                ok, msg = False, f"нет связи с сервером лицензий больше {GRACE_DAYS} дней — подключи интернет"
        except Exception:
            pass
    revoked = set()
    try:
        revoked = set(json.loads((BASE / "revoked.json").read_text(encoding="utf-8")))
    except Exception:
        pass
    if ok and info.get("id") in revoked:
        ok, msg = False, "ключ отозван — свяжись с владельцем программы"
    return {"active": ok, "owner": False, "code": machine_code(), "msg": msg, "until": info.get("until", ""),
            "contacts": contacts(), "online": bool(server()), "pending": bool(st.get("req")), "can_trial": can_trial(), "renew": bool(st.get("renew")),
            "trial": bool(st.get("trial")) and info.get("id") == st["trial"], "left": _left(info.get("until", ""))}


def _left(until: str) -> int | None:
    """Сколько дней осталось: 0 — последний день, None — без срока."""
    return max(0, (dt.date.fromisoformat(until) - dt.date.today()).days) if until else None


def activate(key: str) -> dict:
    ok, msg, info = check_key(key.strip())
    if ok:
        old = LIC.read_text(encoding="utf-8").strip() if LIC.exists() else ""
        st = _state()
        if st.get("block") and old and info["id"] != _key_id(old):      # прежний ключ закрыт, а этот новый: запрет к нему не относится
            st["block"] = ""
            STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
        LIC.write_text(key.strip(), encoding="utf-8")
    return {"ok": ok, "msg": "✅ Офис активирован" if ok else msg}


def _priv_text() -> str:
    import secure
    return secure.dec(PRIV.read_text(encoding="utf-8").strip())


def protect_private():
    """Ключ подписи владельца (license_private.key) — хранится зашифрованным (DPAPI): украденный файл бесполезен."""
    import secure
    if PRIV.exists() and secure.IS_WIN:
        t = PRIV.read_text(encoding="utf-8").strip()
        if t and not t.startswith(secure.PREFIX):
            PRIV.write_text(secure.enc(t), encoding="utf-8")


def save_bundle_keys(keys) -> bool:
    """Ключ(и) шифрования бандла, выданные сервером лицензий валидной копии (для ротации ключа).
    Храним в pk/keys.bin зашифрованными (DPAPI): скопированный файл на другом ПК бесполезен."""
    try:
        hexes = [str(k).strip().lower() for k in (keys or []) if re.fullmatch(r"[0-9a-fA-F]{32,}", str(k).strip())]
        if not hexes:
            return False
        dest = BASE / "pk" / "keys.bin"
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = "\n".join(dict.fromkeys(hexes))        # без дублей, порядок сохраняем
        if dest.exists():
            cur = dest.read_text(encoding="utf-8").strip()
            try:
                import secure
                if cur.startswith(getattr(secure, "PREFIX", "dpapi:")):
                    cur = secure.dec(cur)
            except Exception:
                pass
            if cur.strip() == text:                   # уже актуально — не трогаем диск
                return True
        try:
            import secure
            if secure.IS_WIN:
                text = secure.enc(text)
        except Exception:
            pass
        dest.write_text(text, encoding="utf-8")
        try:
            import pack_loader
            pack_loader._CACHE = None                 # сбросим кэш — применить новый ключ сразу
        except Exception:
            pass
        return True
    except Exception:
        return False


def contacts() -> dict:
    try:
        return json.loads(CONTACTS.read_text(encoding="utf-8"))
    except Exception:
        return {"text": "Чтобы получить ключ, свяжись с автором программы.", "telegram": "", "discord": "", "email": "", "price": ""}


def save_contacts(c: dict):
    keep = {k: str(c.get(k, ""))[:300] for k in ("text", "telegram", "discord", "email", "price", "site")}
    CONTACTS.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")


def issued() -> list[dict]:
    return json.loads(ISSUED.read_text(encoding="utf-8")) if ISSUED.exists() else []


def revoke(lid: int) -> list[int]:
    lst = issued()
    for x in lst:
        if x["id"] == lid:
            x["revoked"] = True
    ISSUED.write_text(json.dumps(lst, ensure_ascii=False, indent=1), encoding="utf-8")
    ids = [x["id"] for x in lst if x.get("revoked")]
    (BASE / "revoked.json").write_text(json.dumps(ids), encoding="utf-8")
    return ids
