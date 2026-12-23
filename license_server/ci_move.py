"""Переезд сервера лицензий в другой аккаунт Cloudflare (Actions → «Сборка и выпуск» → move = check | go).

check — только смотрит: хватает ли прав, что лежит в старом аккаунте и не мешает ли что-то в новом.
go    — переезд. Пока готовится новый сервер, старый работает как обычно. Потом старый на минуту-две просит подождать
        (чтобы ни одна заявка не потерялась), база копируется и сверяется, и старый адрес начинает пересылать всё на новый.
Любая неудача — старый сервер возвращается, каким был; старая база не меняется вовсе. В новом аккаунте ничего не удаляется
и не перезаписывается. Ни секреты, ни данные людей в журнал не попадают."""
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import ci_deploy as D

HERE, NAME, SRV, WR, say, stop = D.HERE, D.NAME, D.SRV, D.WR, D.say, D.stop
API = os.environ.get("CF_API", "https://api.cloudflare.com/client/v4")
TOML = (HERE / "wrangler.toml").read_text(encoding="utf-8")
OLD_DB, DB_NAME = (re.search(rf'^{k} = "([^"]+)"', TOML, re.M)[1] for k in ("database_id", "database_name"))
OLD_KV = re.search(r'^id = "([^"]+)"', TOML, re.M)[1]
TRY = int(os.environ.get("MOVE_TRIES", "45"))
PREVIEW = False                                          # были ли у старого сервера адреса предпросмотра (узнаёт check)
NAP = float(os.environ.get("MOVE_NAP", "4"))


class Denied(Exception):
    pass


def tail(r) -> str:
    """Конец вывода wrangler для журнала: без ссылок (по ссылке выгрузки база скачивается целый час) и без значений из базы."""
    return re.sub(r"'[^']*'", "'…'", re.sub(r"https?://\S+", "<ссылка>", D.tail(r)))


class Acc:
    def __init__(self, label: str, token: str, acc: str):
        self.label, self.token, self.acc = label, os.environ.get(token, "").strip(), os.environ.get(acc, "").strip()

    def wr(self, *a, cwd=HERE, inp=None, timeout=300) -> subprocess.CompletedProcess:
        env = dict(os.environ, CLOUDFLARE_API_TOKEN=self.token, CLOUDFLARE_ACCOUNT_ID=self.acc, CI="1", WRANGLER_SEND_METRICS="false")
        for k in ("CLOUDFLARE_NEW_API_TOKEN", "CLOUDFLARE_NEW_ACCOUNT_ID", "CLOUDFLARE_OLD_API_TOKEN", "CLOUDFLARE_OLD_ACCOUNT_ID"):
            env.pop(k, None)
        return subprocess.run([*WR, *a], cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env,
                              **({"input": inp} if inp is not None else {"stdin": subprocess.DEVNULL}))

    def raw(self, method: str, path: str, data: bytes | None = None, ctype="application/json") -> bytes:
        rq = urllib.request.Request(f"{API}/accounts/{self.acc}{path}", data=data, method=method,
                                    headers={"Authorization": "Bearer " + self.token, "Content-Type": ctype})
        for n in range(3):
            try:
                with urllib.request.urlopen(rq, timeout=120) as r:
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code >= 500 and n < 2:
                    time.sleep(3)
                    continue
                try:
                    msg = "; ".join(str(x.get("message")) for x in json.loads(e.read())["errors"])
                except (ValueError, KeyError, TypeError):
                    msg = ""
                raise Denied(f"{e.code} {msg[:120]}".strip()) from None
            except OSError as e:
                if n == 2:
                    raise Denied(f"нет связи с Cloudflare: {type(e).__name__}") from None
                time.sleep(3)
        raise Denied("нет ответа")

    def api(self, method: str, path: str, body: dict | None = None):
        return json.loads(self.raw(method, path, None if body is None else json.dumps(body).encode()))["result"]


def probe(url: str) -> dict:
    D.URL = url
    return D.probe()


def same(url: str, before: dict) -> bool:
    return not D.differ(before, probe(url))


def until(fn, tries: int = 0, need: int = 1) -> bool:
    """Ждём, пока новое состояние разойдётся по серверам Cloudflare: need подтверждений подряд."""
    n = 0
    for _ in range(tries or TRY):
        n = n + 1 if fn() else 0
        if n >= need:
            return True
        time.sleep(NAP)
    return False


def kv_keys(a: Acc, ns: str) -> list[dict]:
    out, cur = [], ""
    while True:
        r = json.loads(a.raw("GET", f"/storage/kv/namespaces/{ns}/keys?limit=1000" + (f"&cursor={cur}" if cur else "")))
        out += r["result"]
        cur = (r.get("result_info") or {}).get("cursor") or ""
        if not cur:
            return out


def tables(a: Acc, db: str) -> dict:
    q = lambda sql: a.api("POST", f"/d1/database/{db}/query", {"sql": sql})[0]["results"]
    names = [x["name"] for x in q("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name") if not re.match(r"_cf_|sqlite_|d1_", x["name"])]
    return {n: q(f'SELECT COUNT(*) AS n FROM "{n}"')[0]["n"] for n in names}


def sql_lines(p: Path) -> list[str]:
    return sorted(x for x in p.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("PRAGMA"))


def ours(new: Acc) -> bool | None:
    """Сервер с таким именем в новом аккаунте: None — нет, True — остался от прошлой попытки, False — чужой, не трогаем."""
    if NAME not in [x["id"] for x in new.api("GET", "/workers/scripts")]:
        return None
    s = new.api("GET", f"/workers/scripts/{NAME}/settings")
    return any(b.get("name") == "MOVED" for b in s.get("bindings") or [])


def check() -> tuple:
    global PREVIEW
    old, new = Acc("старый", "CLOUDFLARE_OLD_API_TOKEN", "CLOUDFLARE_OLD_ACCOUNT_ID"), Acc("новый", "CLOUDFLARE_NEW_API_TOKEN", "CLOUDFLARE_NEW_ACCOUNT_ID")
    bad, x = [], {}

    def need(key: str, title: str, fn):
        try:
            x[key] = fn()
        except Denied as e:
            bad.append(f"{title} ({e})")
        except (KeyError, IndexError, TypeError, ValueError) as e:
            bad.append(f"{title}: непонятный ответ ({type(e).__name__})")
    lack = [n for n, v in (("CLOUDFLARE_NEW_API_TOKEN", new.token), ("CLOUDFLARE_NEW_ACCOUNT_ID", new.acc)) if not v]
    if new.acc and new.acc == old.acc:
        bad.append("в CLOUDFLARE_NEW_ACCOUNT_ID записан старый аккаунт")
    elif new.acc and not re.fullmatch(r"[0-9a-f]{32}", new.acc):
        bad.append("CLOUDFLARE_NEW_ACCOUNT_ID — это 32 знака из цифр и букв a–f, а записано другое")
    need("tables", "старый ключ: нужно право D1", lambda: tables(old, OLD_DB))
    need("keys", "старый ключ: нужно право Workers KV Storage", lambda: kv_keys(old, OLD_KV))
    need("sub", "старый ключ: нужно право Workers Scripts", lambda: old.api("GET", f"/workers/scripts/{NAME}/subdomain"))
    need("live", "старый ключ: нужно право Workers Scripts", lambda: old.raw("GET", f"/workers/scripts/{NAME}/content/v2").decode("utf-8", "replace"))
    need("secrets", "старый ключ: нужно право Workers Scripts", lambda: sorted(s["name"] for s in old.api("GET", f"/workers/scripts/{NAME}/secrets")))
    if not lack and not bad[:1] == ["в CLOUDFLARE_NEW_ACCOUNT_ID записан старый аккаунт"]:
        need("dbs", "новый ключ: нужно право D1", lambda: [d["name"] for d in new.api("GET", "/d1/database?per_page=100")])
        need("kvs", "новый ключ: нужно право Workers KV Storage", lambda: [d["title"] for d in new.api("GET", "/storage/kv/namespaces?per_page=100")])
        need("ours", "новый ключ: нужно право Workers Scripts", lambda: ours(new))
        need("home", "в новом аккаунте ещё нет адреса workers.dev — открой раздел Workers & Pages и придумай имя", lambda: new.api("GET", "/workers/subdomain")["subdomain"])
        if x.get("ours") is False:
            bad.append(f"в новом аккаунте уже есть другой сервер с именем {NAME} — его не трогаю")
    PREVIEW = bool((x.get("sub") or {}).get("previews_enabled"))
    if "env.TO + u.pathname" in x.get("live", ""):
        bad.append("старый сервер уже только пересылает на новый: переезд был, второй раз не нужен")
    elif x.get("live"):
        routes = set(D.ROUTE.findall(x["live"]))
        lost = routes - set(D.ROUTE.findall("".join(p.read_text(encoding="utf-8") for p in (HERE / "src").glob("*.js"))))
        if lost or not routes:
            bad.append(f"на старом сервере есть то, чего нет в новом коде: {sorted(lost)}")
    if "tables" in x:
        say("старая база: " + ", ".join(f"{k} {v}" for k, v in x["tables"].items()))
    if "keys" in x:
        say("файлы обновлений: " + ", ".join(k["name"] for k in x["keys"]))
    if "secrets" in x:
        say("секреты сервера: " + ", ".join(x["secrets"]))
    if x.get("home"):
        say(f"новый адрес будет https://{NAME}.{x['home']}.workers.dev")
    for n in lack:
        say(f"в секретах GitHub нет {n}", "error")
    for b in dict.fromkeys(bad):
        say(b, "error")
    if lack or bad:
        sys.exit(1)
    if not x["tables"].get("licenses"):
        stop("в старой базе не нашёл лицензий — не переношу")
    return old, new, x


def free(name: str, taken: list[str]) -> str:
    return next(n for n in [name, *(f"{name}_{k}" for k in range(2, 99))] if n not in taken)


def take_secrets(old: Acc, x: dict, tmp: Path) -> dict:
    """Секреты старого сервера — зашифрованными, через его отдельную версию на адресе предпросмотра."""
    pem = tmp / "k.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:4096", "-out", str(pem)], check=True, capture_output=True)
    pem.chmod(0o600)
    pub = subprocess.run(["openssl", "pkey", "-in", str(pem), "-pubout", "-outform", "DER"], check=True, capture_output=True).stdout
    pw, d = secrets.token_urlsafe(32), tmp / "handover"
    d.mkdir()
    js = (HERE / "move/handover.js").read_text(encoding="utf-8")
    for a, b in (("__PUB__", base64.b64encode(pub).decode()), ("__EXP__", str(int(time.time() * 1000) + 15 * 60000)), ("__PASS__", pw), ("__NAMES__", json.dumps(x["secrets"]))):
        js = js.replace(a, b)
    (d / "index.js").write_text(js, encoding="utf-8")
    (d / "wrangler.toml").write_text(f'name = "{NAME}"\nmain = "index.js"\ncompatibility_date = "2025-06-01"\nworkers_dev = true\npreview_urls = true\n', encoding="utf-8")
    shown = PREVIEW
    switch = lambda v: old.api("POST", f"/workers/scripts/{NAME}/subdomain", {"enabled": bool(x["sub"].get("enabled", True)), "previews_enabled": v})
    try:
        if not shown:
            switch(True)
        r = old.wr("versions", "upload", "--message", "handover", cwd=d)
        m = re.search(r"Preview URL:\s*(https?://\S+)", r.stdout + r.stderr)
        if r.returncode or not m:
            stop("не смог подготовить передачу секретов, старый сервер не тронут: " + tail(r))
        got: dict = {}

        def call() -> bool:
            rq = urllib.request.Request(os.environ.get("PREVIEW_URL") or m[1], data=b"", method="POST", headers={"x-move": pw, "User-Agent": "ai-office-ci"})
            try:
                with urllib.request.urlopen(rq, timeout=30) as q:
                    got.update(json.loads(q.read()))
                return True
            except (OSError, ValueError):
                return False
        if not until(call):
            stop("отдельная версия для передачи секретов не ответила, старый сервер не тронут")
    finally:
        if not shown:
            switch(False)
    out = {}
    for n in x["secrets"]:
        r = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", str(pem), "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
                            "-pkeyopt", "rsa_mgf1_md:sha256"], input=base64.b64decode(got.get(n, "")), capture_output=True)
        out[n] = r.stdout.decode("utf-8")
        if r.returncode or not out[n]:
            stop(f"секрет {n} не передался, старый сервер не тронут")
        for line in out[n].splitlines():
            print(f"::add-mask::{line}", flush=True)
    pem.unlink()
    return out


def go():
    old, new, x = check()
    was = live_version(old)
    old_url, new_url = D.URL, os.environ.get("NEW_URL") or f"https://{NAME}.{x['home']}.workers.dev"
    before = probe(old_url)
    if not before["бот"][0] or before["проверка ключа"][0] != 200:
        stop("старый сервер и сейчас отвечает не так, как надо, — не трогаю")
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        sec = take_secrets(old, x, tmp)
        try:
            export(old, HERE, DB_NAME, tmp / "try.sql")                 # пробная выгрузка: права и формат — до того, как трогать сервер
            db_name = free(DB_NAME, x["dbs"])
            db = new.api("POST", "/d1/database", {"name": db_name, "primary_location_hint": "weur"})["uuid"]
            kv = new.api("POST", "/storage/kv/namespaces", {"title": free("ai-office-REL", x["kvs"])})["id"]
            for k in x["keys"]:
                q = urllib.parse.quote(k["name"], safe="")
                b = old.raw("GET", f"/storage/kv/namespaces/{OLD_KV}/values/{q}")
                new.raw("PUT", f"/storage/kv/namespaces/{kv}/values/{q}", b, "application/octet-stream")
                if not until(lambda: hashlib.sha256(new.raw("GET", f"/storage/kv/namespaces/{kv}/values/{q}")).digest() == hashlib.sha256(b).digest()):
                    stop(f"файл {k['name']} скопировался не полностью, старый сервер не тронут")
            proj = tmp / "new"
            shutil.copytree(HERE / "src", proj / "src")
            (proj / "wrangler.toml").write_text(TOML.replace(OLD_DB, db).replace(OLD_KV, kv).replace(f'"{DB_NAME}"', f'"{db_name}"')
                                                .replace("\n[triggers]", 'workers_dev = true\npreview_urls = false\n\n[vars]\nMOVED = "1"\n\n[triggers]', 1), encoding="utf-8")
            r = new.wr("deploy", cwd=proj, timeout=600)
            if r.returncode:
                stop("новый сервер не выложился, старый не тронут: " + tail(r))
            r = new.wr("secret", "bulk", cwd=proj, inp=json.dumps(sec))
            have = sorted(s["name"] for s in new.api("GET", f"/workers/scripts/{NAME}/secrets"))
            if r.returncode or have != x["secrets"]:
                stop("секреты не записались в новый сервер, старый не тронут")
            D.URL = new_url                                             # у нового имени workers.dev сертификат появляется не сразу
            if not until(lambda: D.ask("/")[0] == 200, tries=TRY * 3, need=3):
                stop(f"новый адрес {new_url} не отвечает ({D.ask('/')[1][:80]}), старый сервер не тронут — повтори позже")
        except Denied as e:
            stop(f"Cloudflare отказал при подготовке, старый сервер не тронут: {e}")
        say("новый сервер готов, переношу базу")
        try:
            t0 = time.time()
            forward(old, tmp, "", was, lambda: probe_code(old_url) == 503)
            time.sleep(min(NAP * 2, 8))                                 # запросы, начатые до паузы, дописывают своё
            export(old, HERE, DB_NAME, tmp / "old.sql")
            r = new.wr("d1", "execute", db_name, "--remote", "--yes", "--file", str(tmp / "old.sql"), cwd=proj, timeout=600)
            if r.returncode:
                raise RuntimeError("база не загрузилась: " + tail(r)[:300])
            export(new, proj, db_name, tmp / "new.sql")
            a, b = tables(old, OLD_DB), tables(new, db)
            if a != b or sql_lines(tmp / "old.sql") != sql_lines(tmp / "new.sql"):
                raise RuntimeError("база в новом аккаунте отличается от старой")
            if not until(lambda: same(new_url, before)):
                raise RuntimeError("новый сервер отвечает иначе: " + ", ".join(D.differ(before, probe(new_url))))
            forward(old, tmp, new_url, was, lambda: same(old_url, before))
            if D.info().get("srv") != SRV:
                raise RuntimeError("старый адрес не пересылает на новый сервер")
            say(f"старый адрес пересылает на новый, пауза длилась {time.time() - t0:.0f} с")
        except Exception as e:
            why = str(e)[:300] if isinstance(e, (RuntimeError, Denied)) else type(e).__name__
            stop((f"не получилось, старый сервер вернул как был: {why}" if back(old, was, old_url, before) else f"ВНИМАНИЕ: возврат старого сервера не подтвердился ({why})"))
    D.URL = new_url
    code, text = D.ask("/setup?key=" + urllib.parse.quote(sec.get("SETUP_KEY", "")))
    try:
        hook = json.loads(text)
    except ValueError:
        hook = {}
    say("бот переключён на новый сервер" if hook.get("webhook") else f"бот пока ходит через старый адрес (ответ {code}) — это работает, но переключить нужно", "notice" if hook.get("webhook") else "warning")
    if "GOOGLE_ID" in sec:
        say(f"вход через Google: добавь в Google Cloud адрес возврата {new_url}/auth/google/callback", "warning")
    say("перенесено: " + ", ".join(f"{k} {v}" for k, v in a.items()))
    say(f"ГОТОВО url={new_url} d1={db} d1_name={db_name} kv={kv} прежняя_версия={was}")


def live_version(a: Acc) -> str:
    r = a.wr("deployments", "status", "--json")
    m = re.search(r"\{.*\}", r.stdout, re.S)
    if r.returncode or not m:
        raise RuntimeError("не вижу версию сервера: " + tail(r))
    return max(json.loads(m[0])["versions"], key=lambda v: v.get("percentage", 0))["version_id"]


def back(old: Acc, was: str, url: str, before: dict | None = None) -> bool:
    for _ in range(3):
        old.wr("rollback", was, "--yes", "--message", "auto rollback")
        if until(lambda: live_version(old) == was and (same(url, before) if before else probe_code(url) == 200), tries=max(3, TRY // 3), need=2):
            return True
    return False


def rescue():
    """Перенос оборвали посреди паузы (сборку остановили, машина упала) — возвращаем прежнюю версию старого сервера."""
    old = Acc("старый", "CLOUDFLARE_OLD_API_TOKEN", "CLOUDFLARE_OLD_ACCOUNT_ID")
    v = {b["name"]: b.get("text", "") for b in old.api("GET", f"/workers/scripts/{NAME}/settings").get("bindings") or [] if b.get("type") == "plain_text"}
    if "WAS" not in v or v.get("TO"):
        say("старый сервер не на паузе, возвращать нечего")
    elif back(old, v["WAS"], D.URL):
        say("старый сервер снят с паузы, прежняя версия на месте")
    else:
        stop("ВНИМАНИЕ: старый сервер остался на паузе")


def probe_code(url: str) -> int:
    D.URL = url
    return D.ask("/api/info")[0]


def export(a: Acc, cwd: Path, name: str, out: Path):
    r = a.wr("d1", "export", name, "--remote", "--output", str(out), cwd=cwd, timeout=600)
    if r.returncode or not out.exists() or "CREATE TABLE" not in out.read_text(encoding="utf-8"):
        raise Denied("база не выгрузилась: " + tail(r)[:300])


def forward(old: Acc, tmp: Path, to: str, was: str, ok):
    d = tmp / "moved"
    d.mkdir(exist_ok=True)
    (d / "index.js").write_text((HERE / "move/moved.js").read_text(encoding="utf-8"), encoding="utf-8")
    (d / "wrangler.toml").write_text(f'name = "{NAME}"\nmain = "index.js"\ncompatibility_date = "2025-06-01"\ncompatibility_flags = ["global_fetch_strictly_public"]\n'
                                     f'workers_dev = true\npreview_urls = {str(PREVIEW).lower()}\n\n[vars]\nTO = "{to}"\nWAS = "{was}"\n', encoding="utf-8")
    r = old.wr("deploy", "--keep-vars", cwd=d, timeout=600)     # секреты остаются при сервере
    if r.returncode:
        raise RuntimeError("переадресация не выложилась: " + tail(r))
    if not until(ok, need=3):
        raise RuntimeError("старый адрес не переключился" if to else "старый сервер не встал на паузу")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["go"]:
            go()
        elif sys.argv[1:] == ["check"]:
            check()
            say("всё готово к переносу")
        elif sys.argv[1:] == ["rescue"]:
            rescue()
        else:
            stop("нужно: check, go или rescue")
    except (Denied, RuntimeError) as e:
        stop(str(e)[:400])
