"""
Facebook Reels для ИИ-офиса: вход (ты сам входишь в обычном окне Chrome и переключаешься на свою страницу) и публикация роликов
на эту страницу. Работает в окружении TikTok-загрузчика (там есть Playwright).

    python facebook_worker.py login  <цех>
    python facebook_worker.py check  <цех>
    python facebook_worker.py stats  <цех>          (подписчики страницы и просмотры роликов, которые выложил офис)
    python facebook_worker.py upload <цех> <видео.mp4> <подпись.txt> [dry]      (dry — дойти до кнопки «Опубликовать» и не нажимать)

Последняя строка вывода — JSON {"ok": ..., "msg": ...}. Пароль нигде не сохраняется: вход живёт в профиле браузера tiktok\\fb_<цех>\\profile.

Куда выкладывать, решает сам Facebook: у переключённого на страницу окна есть метка i_user с номером страницы. Перед каждой загрузкой
сверяем её с той, что была при входе, — ролик цеха не попадёт ни в личный профиль, ни на чужую страницу.
Второй раз тот же ролик не выкладывается: до нажатия «Опубликовать» пишем это в журнал (sent.json) рядом с профилем.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

import tiktok_worker as W
import youtube_worker as Y

HOME = "https://www.facebook.com/"
NEXT = r"далее|далі|next|weiter|dalej|suivant|siguiente|avanti"
POST = r"опубликовать|опублікувати|поделиться|поширити|publish|post|share|veröffentlichen|posten|teilen|opublikuj|publier|publicar|pubblica"
CLOSE = r"закрыть|закрити|close|schließen|не сейчас|не зараз|not now|jetzt nicht|понятно|зрозуміло|got it|ок|ok"
TEXT = r"опи[шс]|describe|beschreib|opis|décri|descri"
LATER = r"вы временно заблокированы|тимчасово заблоковано|temporarily blocked|you're temporarily|vorübergehend (?:gesperrt|blockiert)|слишком часто|going too fast"
GUARD = r"checkpoint|/login|two_step|recover"
KEEP = 90 * 86400            # столько помним начатые публикации


def out(ok: bool, msg: str, **kw):
    print(json.dumps({"ok": ok, "msg": msg, **kw}, ensure_ascii=True), flush=True)
    sys.exit(0 if ok else 1)


def name(ch: str) -> str:
    return "fb_" + ch


def box(ch: str) -> Path:
    return W.chan_dir(name(ch))


def read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write(p: Path, d: dict):
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(t, p)


def who(ctx) -> tuple[str, str]:
    """(человек, страница) — от чьего имени открыт Facebook. Страница пустая: окно открыто от имени человека."""
    c = {x["name"]: x.get("value") or "" for x in ctx.cookies(HOME)}
    return c.get("c_user", ""), c.get("i_user", "")


def page_url(pid: str, tab: str = "") -> str:
    return f"{HOME}profile.php?id={pid}" + (f"&sk={tab}" if tab else "")


def open_ctx(ch: str):
    Y.ROOT = W.ROOT                       # тот же запуск браузера, что у YouTube, но профиль — рядом с остальными соцсетями цеха
    os.environ["YT_WINDOW"] = os.environ.get("FB_WINDOW", "hidden")
    return Y.open_ctx(name(ch))


def snap(page, ch: str, what: str):
    """Для разбора неудачи: что было на экране (только на ПК владельца)."""
    try:
        page.screenshot(path=str(box(ch) / f"last_{what}.png"))
        (box(ch) / f"last_{what}.txt").write_text(page.url + "\n\n" + page.evaluate(Y.DEEP_TEXT)[:6000], encoding="utf-8")
    except Exception:
        pass


def title_of(page) -> str:
    try:
        t = page.locator("h1").all_inner_texts()
        return next((x.strip().splitlines()[0] for x in reversed(t) if x.strip()), "")[:80]
    except Exception:
        return ""


def cmd_login(ch: str):
    """Владелец входит сам и переключается на страницу цеха. Увидели страницу — запоминаем её и закрываем окно."""
    pw, ctx = W.open_login_browser(name(ch))
    hint = False
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        W.open_page(page, HOME)
        t0 = time.time()
        was = who(ctx)[1]                 # окно уже открыто от имени страницы (повторный вход): даём минуту переключиться на другую
        while time.time() - t0 < 1500:
            try:
                me, pid = who(ctx)
            except Exception:
                out(False, "окно закрыли раньше, чем выбрали страницу: войди и переключись на страницу Facebook" if hint else "окно входа закрыли до входа")
            if me and pid and (pid != was or time.time() - t0 > 60):
                page = ctx.pages[-1] if ctx.pages else page
                time.sleep(4)
                try:
                    page.goto(page_url(pid), wait_until="domcontentloaded", timeout=60000)
                    time.sleep(4)
                except Exception:
                    pass
                nm = title_of(page)
                write(box(ch) / "login.json", {"at": dt.datetime.now().isoformat(timespec="minutes"), "page": pid, "name": nm})
                out(True, f"вход выполнен: {nm or 'страница ' + pid}", page=pid, name=nm)
            if me and not hint:           # вошёл как человек — сразу показываем список его страниц
                hint = True
                (box(ch) / "stage.txt").write_text("page", encoding="utf-8")
                time.sleep(4)
                W.open_page(page, HOME + "pages/?category=your_pages")
            time.sleep(2)
        out(False, "вошёл, но страница не выбрана: нажми «Войти» ещё раз и переключись на страницу Facebook" if hint else "за 25 минут вход не выполнен")
    finally:
        Y.close_ctx(pw, ctx)


def ready(ctx, page, ch: str) -> str:
    """Открыт ли Facebook от имени той самой страницы. Ответ — что мешает (пусто — всё в порядке)."""
    want = read(box(ch) / "login.json").get("page")
    if not want:
        return "не выполнен вход в Facebook"
    page.goto(page_url(want), wait_until="domcontentloaded", timeout=90000)
    time.sleep(4)
    me, pid = who(ctx)
    if not me or re.search(GUARD, page.url):
        return "вход в Facebook устарел — нужно «Войти» заново"
    if pid != want:
        return "вход в Facebook сейчас не от имени страницы цеха — нажми «Войти» и переключись на страницу"
    return ""


def cmd_check(ch: str):
    pw, ctx, page = open_ctx(ch)
    try:
        bad = ready(ctx, page, ch)
        snap(page, ch, "check")
        nm = title_of(page)
    finally:
        Y.close_ctx(pw, ctx)
    out(not bad, bad or f"вход есть: {nm}")


def reels(page, pid: str, scroll: int = 0) -> dict[str, str]:
    """Ролики страницы: {номер: текст на карточке (там же просмотры)}"""
    page.goto(page_url(pid, "reels_tab"), wait_until="domcontentloaded", timeout=90000)
    res: dict[str, str] = {}
    for i in range(8 + scroll):
        page.wait_for_timeout(1500)
        for href, t in page.evaluate("Array.from(document.querySelectorAll('a[href*=\"/reel/\"]')).map(a=>[a.href, a.innerText||a.getAttribute('aria-label')||''])"):
            m = re.search(r"/reel/(\d{6,})", href)
            if m:
                res[m.group(1)] = res.get(m.group(1)) or t.strip()
        if i >= 3 and not scroll:
            break
        if scroll:
            page.mouse.wheel(0, 2500)
    return res


def button(page, rx: str):
    """Видимая включённая кнопка с такой надписью — последняя на странице: в шагах мастера нужная всегда ниже."""
    for b in reversed(page.get_by_role("button", name=re.compile(rf"^\s*(?:{rx})\s*$", re.I)).all()):
        try:
            if b.is_visible() and b.get_attribute("aria-disabled") != "true" and b.is_enabled():
                return b
        except Exception:
            pass
    return None


def field(page):
    """Поле описания ролика: комментарии к чужим роликам и поиск на него похожи, поэтому смотрим на подпись поля."""
    rx = re.compile(TEXT, re.I)
    for e in page.locator('[contenteditable="true"][role="textbox"], textarea').all():
        try:
            about = " ".join(e.get_attribute(k) or "" for k in ("aria-label", "aria-placeholder", "placeholder"))
            if e.is_visible() and rx.search(about):
                return e
        except Exception:
            pass
    return None


def calm(page):
    """Всплывшие подсказки закрываем, настройки не трогаем."""
    for d in page.locator('[role="dialog"]').all():
        try:
            b = d.get_by_role("button", name=re.compile(rf"^\s*(?:{CLOSE})\s*$", re.I)).first
            if d.is_visible() and not d.locator('input[type="file"]').count() and not field(d) and b.is_visible():
                b.click(timeout=3000)
        except Exception:
            pass


def video_id(f: Path) -> str:
    st = f.stat()
    return f"{f.resolve()}|{st.st_size}|{int(st.st_mtime)}"


def journal(ch: str) -> dict:
    return {k: v for k, v in read(box(ch) / "sent.json").items() if isinstance(v, dict) and v.get("t", 0) > time.time() - KEEP}


def prepare(page, ch: str, video: Path, text: str):
    """Загружает файл и проходит мастер до кнопки «Опубликовать». Возвращает эту кнопку."""
    page.goto(HOME + "reels/create/", wait_until="domcontentloaded", timeout=90000)
    inp = page.locator('input[type="file"][accept*="video"]')
    try:
        inp.first.wait_for(state="attached", timeout=60000)
    except Exception:
        snap(page, ch, "upload")
        out(False, "Facebook не открыл страницу загрузки ролика — повторю сам")
    inp.first.set_input_files(str(video))
    t0, typed, said = time.time(), False, 0.0
    while time.time() - t0 < 1500:                       # слабый интернет: кнопка «Далее» включается, когда ролик загрузился
        page.wait_for_timeout(2000)
        if re.search(GUARD, page.url):
            out(False, "вход в Facebook устарел — нужно «Войти» заново")
        f = field(page)
        if f and not typed:
            f.click(timeout=10000)
            page.keyboard.press("Control+A")
            page.keyboard.insert_text(text)
            page.wait_for_timeout(1500)
            page.keyboard.press("Escape")                # список хэштегов закрывает кнопку
            got = re.sub(r"\W+", "", f.evaluate("e => e.value || e.innerText || ''"))
            if text.strip() and re.sub(r"\W+", "", text)[:40] not in got:
                snap(page, ch, "upload")
                out(False, "Facebook: описание не вписалось — повторю сам")
            typed = True
        nxt = button(page, NEXT)
        if nxt:
            try:
                nxt.click(timeout=8000)
            except Exception:
                calm(page)
            continue
        go = button(page, POST) if typed else None
        if go:
            return go
        if time.time() - said > 20:
            said = time.time()
            calm(page)
    snap(page, ch, "upload")
    out(False, "Facebook: не дошёл до кнопки «Опубликовать» за 25 минут" if typed else "Facebook: не нашёл поле описания — ролик не выложен")


def confirm(page, pid: str, before: dict, taken: set) -> str:
    """Новый ролик на странице, которого до загрузки не было. Facebook обрабатывает видео не сразу — ждём до 10 минут."""
    for wait in (20, 30, 45, 60, 90, 120, 120, 120):
        time.sleep(wait)
        try:
            new = [x for x in reels(page, pid) if x not in before and x not in taken]
        except Exception:
            continue
        if new:
            return max(new, key=int)
    return ""


def cmd_upload(ch: str, video: str, cap_file: str, dry: bool = False):
    f, text, jf = Path(video), Path(cap_file).read_text(encoding="utf-8").strip()[:2200], box(ch) / "sent.json"
    j, vid = journal(ch), video_id(Path(video))
    old = j.get(vid) or {}
    if old.get("id"):
        out(True, "этот ролик уже на странице", url=f"{HOME}reel/{old['id']}")
    pw, ctx, page = open_ctx(ch)
    try:
        bad = ready(ctx, page, ch)
        if bad:
            snap(page, ch, "upload")
            out(False, bad)
        pid, taken = read(box(ch) / "login.json")["page"], {v["id"] for v in j.values() if v.get("id")}
        now_ = reels(page, pid)
        if old and not dry:                              # прошлый раз кнопку нажали, а офис закрылся: сперва смотрим, не вышел ли он
            new = [x for x in now_ if x not in old.get("before", []) and x not in taken]
            if new:
                j[vid].update(id=max(new, key=int))
                write(jf, j)
                out(True, "ролик на странице", url=f"{HOME}reel/{j[vid]['id']}")
            if time.time() - old["t"] < 1800:            # Facebook мог ещё не обработать видео; позже — его там точно нет, выкладываем снова
                out(False, "ролик уже отправляли на Facebook, но на странице его пока не видно — посмотри сам", maybe_posted=True)
        go = prepare(page, ch, f, text)
        if who(ctx)[1] != pid:
            out(False, "вход в Facebook сейчас не от имени страницы цеха — нажми «Войти» и переключись на страницу")
        snap(page, ch, "ready")
        if dry:
            out(True, "дошёл до кнопки «Опубликовать», не нажимал")
        j[vid] = {"t": time.time(), "before": list(now_)}
        write(jf, j)                                     # до нажатия: если нас закроют, следующий об этом узнает
        try:
            go.click(timeout=20000)
        except Exception as e:
            if "Timeout" in type(e).__name__ and button(page, POST):      # кнопку закрывало окно — нажатия не было
                j.pop(vid)
                write(jf, j)
                snap(page, ch, "upload")
                out(False, "Facebook: кнопка «Опубликовать» не нажалась — повторю сам")
        page.wait_for_timeout(8000)
        if re.search(LATER, page.evaluate(Y.DEEP_TEXT), re.I):
            j.pop(vid)
            write(jf, j)
            snap(page, ch, "upload")
            out(False, "Facebook временно ограничил публикации на этой странице — попробую позже")
        t0 = time.time()
        while button(page, POST) is None and "/reels/create" in page.url and time.time() - t0 < 300:      # пока отправляется, страницу не трогаем
            page.wait_for_timeout(2000)
        snap(page, ch, "upload")
        new = confirm(page, pid, now_, taken)
        if not new:
            out(False, "кнопку «Опубликовать» нажал, но на странице ролик не появился — посмотри сам", maybe_posted=True)
        j[vid].update(id=new, at=dt.datetime.now().isoformat(timespec="minutes"))
        write(jf, j)
        out(True, "ролик опубликован", url=f"{HOME}reel/{new}")
    finally:
        Y.close_ctx(pw, ctx)


def views(t: str) -> str:
    """Число просмотров с карточки ролика: «1,2 тыс.», «345», «12.5K»"""
    m = re.search(r"(?m)^\s*(\d[\d.,\s\u00a0\u202f]*(?:тыс|тис|млн|K|M|Tsd|Mio)?\.?)\s*(?:просмотр\w*|перегляд\w*|views?|plays?|Aufrufe)?\s*$", t, re.I)
    return m.group(1).strip() if m else ""


def cmd_stats(ch: str):
    pw, ctx, page = open_ctx(ch)
    try:
        bad = ready(ctx, page, ch)
        if bad:
            out(False, bad)
        text = page.evaluate(Y.DEEP_TEXT)
        m = re.search(r"(\d[\d.,\s\u00a0\u202f]*(?:тыс\.?|тис\.?|млн\.?|K|M|Tsd\.?|Mio\.?)?)\s*(?:подписчик|підписник|читач|follower)", text, re.I)
        mine = {v["id"]: v for v in journal(ch).values() if v.get("id")}
        got = reels(page, read(box(ch) / "login.json")["page"], 12)
        nm = read(box(ch) / "login.json").get("name") or ""
    finally:
        Y.close_ctx(pw, ctx)
    # день выхода чужих роликов на карточке не написан, поэтому считаем только те, что выложил офис
    out(True, f"роликов: {len(mine)}", followers=m.group(1).strip() if m else None, name=nm,
        items=[{"id": k, "at": v.get("at") or dt.datetime.fromtimestamp(v["t"]).isoformat(timespec="minutes"), "views": views(got[k])} for k, v in mine.items() if k in got])


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        if a[0] == "upload":
            cmd_upload(a[1], a[2], a[3], "dry" in a[4:])
        else:
            {"login": cmd_login, "check": cmd_check, "stats": cmd_stats}[a[0]](a[1])
    except SystemExit:
        raise
    except Exception as e:
        closed = "has been closed" in str(e) or "existing browser session" in str(e)
        out(False, "браузер Facebook занят или закрыт — повторю сам" if closed else f"Facebook: {type(e).__name__}: {str(e)[:160]}")
