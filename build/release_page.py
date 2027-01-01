"""Страница Releases на GitHub: её видят обычные люди, поэтому сверху — кнопка «Скачать», ниже — понятное «Что нового».

  python build/release_page.py create 1.1.34 установщик.exe [--draft]   — новый выпуск (--draft: сборка для владельца)
  python build/release_page.py sync                      — открыть всем черновик той версии, которую владелец выпустил кнопкой
  python build/release_page.py tidy                      — один раз переписать прежние выпуски в том же виде

Сборка для владельца лежит в Releases черновиком: посторонние её не видят. Кнопка «Выпустить обновление» в админ-панели
отдаёт офисам готовый файл и про GitHub не знает, поэтому черновик открывает sync (workflow «Страница скачивания», раз в час).
Описание — из changelog.json: всё, что появилось после прошлого выпуска для всех, без пунктов для разработки (dev).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = os.environ.get("GITHUB_REPOSITORY", "Projects-for-Mario/ai_office")
FILE = "AIOffice-Setup.exe"          # имя всегда одно: на нём держится ссылка …/releases/latest/download/AIOffice-Setup.exe


def run(*a: str, ok: bool = True) -> str:
    r = subprocess.run(a, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    if r.returncode and ok:
        raise SystemExit(f"{' '.join(a[:4])}: {r.stderr.strip()[:400]}")
    return r.stdout.strip() if not r.returncode else ""


def changelog_at(ref: str) -> list[dict]:
    """changelog.json другой версии (тег или коммит). В сборке история неполная — недостающее докачиваем."""
    if not run("git", "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", ok=False):
        run("git", "fetch", "-q", "--depth", "1", "origin", f"refs/tags/{ref}:refs/tags/{ref}" if ref.startswith("v") else ref, ok=False)
    t = run("git", "show", f"{ref}:changelog.json", ok=False)
    return json.loads(t) if t else []


def fresh(cl: list[dict], was: list[dict]) -> list[dict]:
    """Записи, которых не было в прошлом выпуске, новые сверху. Нечего показать — последняя запись."""
    old = {e["id"] for e in was}
    new = [e for e in cl if e["id"] not in old] if was else []
    return (new or cl[-1:])[::-1]


def points(e: dict) -> list[str]:
    out = []
    for p in e.get("parts") or []:
        if p.get("dev"):
            continue
        out.append("\n".join([f"### {p.get('e', '')} {p['h']}".replace("  ", " "), *([p["p"], ""] if p.get("p") else []), *[f"- {x}" for x in p.get("x") or []]]))
    items = [f"- {i['x']}" for i in e.get("items") or [] if not i.get("dev")]
    return out + (["\n".join(items)] if items else [])


def page(display: str, entries: list[dict]) -> tuple[str, str]:
    """Название и описание выпуска."""
    body = [f"## [⬇️ Скачать ИИ-офис для Windows](https://github.com/{REPO}/releases/latest/download/{FILE})",      # и со старого выпуска человек должен скачать последнюю версию
            "Нужен только этот файл: скачай и запусти. Если офис уже стоит, скачивать ничего не надо, он обновится сам.",
            "---"]
    for e in entries:
        pts = points(e)
        if not pts and not e.get("lead"):
            continue
        if len(entries) > 1:
            body.append(f"## {e['title']}")
        body += [e["lead"]] if e.get("lead") else []
        body += pts
    if len(body) == 3:
        body.append("Небольшие исправления.")
    body += ["---", "<sub>«Source code» в списке ниже GitHub добавляет сам. Это код программы, для установки он не нужен.</sub>"]
    return f"ИИ-офис {display}: {entries[0]['title']}", "\n\n".join(body) + "\n"


def latest() -> str:
    return run("gh", "api", f"repos/{REPO}/releases/latest", "--jq", ".tag_name", ok=False)


def texts(display: str, cl: list[dict]) -> list[str]:
    """Название и описание — в виде ключей для gh."""
    was = latest()
    title, body = page(display, fresh(cl, changelog_at(was) if was else []))
    f = Path(tempfile.gettempdir()) / "release.md"
    f.write_text(body, encoding="utf-8")
    return ["--title", title, "--notes-file", str(f)]


def create(display: str, exe: str, kind: str):
    cl = json.loads((ROOT / "changelog.json").read_text(encoding="utf-8"))
    f = Path(tempfile.gettempdir()) / FILE
    shutil.copyfile(exe, f)
    run("gh", "release", "create", f"v{display}", str(f), "--target", os.environ["GITHUB_SHA"], kind, *texts(display, cl))
    print(f"{display}: {'черновик, посторонние не видят' if kind == '--draft' else 'открыта всем'}")


def released() -> int:
    """Номер версии, которую сейчас получают все офисы (хранилище обновлений, только чтение)."""
    kv = re.search(r'^id = "([0-9a-f]+)"', (ROOT / "license_server/wrangler.toml").read_text(encoding="utf-8"), re.M)[1]
    rq = urllib.request.Request(f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()}/storage/kv/namespaces/{kv}/values/latest.json",
                                headers={"Authorization": "Bearer " + os.environ["CLOUDFLARE_API_TOKEN"].strip()})
    with urllib.request.urlopen(rq, timeout=30) as r:
        return int(json.loads(r.read())["version"])


def sync():
    n = released()
    display = f"1.{n // 100}.{n % 100}"
    rel = json.loads(run("gh", "api", f"repos/{REPO}/releases?per_page=50"))
    r = next((x for x in rel if x["tag_name"] == f"v{display}"), None)
    if not r:
        return print(f"::warning::в Releases нет версии {display}")
    if not r["draft"] and not r["prerelease"]:
        return print(f"{display}: уже открыта всем")
    if not any(a["name"] == FILE for a in r["assets"]):
        return print(f"::warning::{display}: в черновике нет {FILE}, не открываю")
    cl = changelog_at(r["target_commitish"]) or changelog_at(f"v{display}")
    edit = ["gh", "release", "edit", f"v{display}", "--draft=false", "--prerelease=false", "--latest"]
    if cl:                              # пока черновик ждал, могла выйти другая версия — список «что нового» считаем заново
        edit += texts(display, cl)
    run(*edit)
    print(f"::notice::{display}: страница скачивания открыта всем")


# прежние заголовки, которые обычному человеку ничего не говорят
PLAIN = {"1.1.18": "Сервер офиса переехал", "1.0.95": "Окно офиса больше не закрывается само", "1.0.80": "Стабильнее сохранение данных",
         "1.0.75": "Меньше ошибок при сохранении", "1.0.72": "Исправлен главный экран", "1.0.67": "Защита программы"}


def patch(path: str, data: dict):
    r = subprocess.run(["gh", "api", "-X", "PATCH", f"repos/{REPO}/releases/{path}", "--input", "-", "--silent"], input=json.dumps(data),
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise SystemExit(f"{path}: {r.stderr.strip()[:300]}")


def tidy():
    """Понятные названия и описания у всех вышедших версий. Пробные сборки владельца (prerelease) — в черновики. Ничего не удаляет."""
    rel, n = [], 1
    while True:
        part = json.loads(run("gh", "api", f"repos/{REPO}/releases?per_page=100&page={n}"))
        rel += part
        if len(part) < 100:
            break
        n += 1
    top, was = latest(), []
    for r in sorted((x for x in rel if not x["draft"]), key=lambda x: [int(i) for i in x["tag_name"][1:].split(".")]):
        if r["prerelease"]:
            patch(str(r["id"]), {"draft": True})
            print(r["tag_name"], "→ черновик")
            continue
        display, cl = r["tag_name"][1:], changelog_at(r["tag_name"])
        if not cl:
            print(f"::warning::{display}: нет changelog.json, не трогаю")
            continue
        title, body = page(display, fresh(cl, was))
        was = cl
        if r["tag_name"] == top:             # ссылка «Скачать» ищет файл под постоянным именем
            for a in r["assets"]:
                if a["name"].startswith("AIOffice-Setup-") and len(r["assets"]) == 1:
                    patch(f"assets/{a['id']}", {"name": FILE})
        patch(str(r["id"]), {"name": f"ИИ-офис {display}: {PLAIN[display]}" if display in PLAIN else title, "body": body})
        print(r["tag_name"], "готово")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:2] == ["create"] and len(sys.argv) in (4, 5):
        create(sys.argv[2], str(Path(sys.argv[3]).resolve()), "--draft" if sys.argv[4:] == ["--draft"] else "--latest")
    elif sys.argv[1:] == ["sync"]:
        sync()
    elif sys.argv[1:] == ["tidy"]:
        tidy()
    else:
        raise SystemExit(__doc__)
