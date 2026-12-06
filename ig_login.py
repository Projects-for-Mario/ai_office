# -*- coding: utf-8 -*-
"""Вход в Instagram для агента — как вход в TikTok: открывается окно браузера, ты сам вводишь логин, пароль и код.
Когда вход состоялся, скрипт сам записывает сессию в настройки агента (строка IG_SESSIONID) — копировать ничего не надо.
Пароль скрипт не видит и не хранит. Сессию нигде не показывает.

    python ig_login.py <путь к settings.txt агента> [имя]
"""
import sys
import time
from pathlib import Path

import tiktok_worker as W


def save(settings: Path, value: str):
    raw = settings.read_text(encoding="utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines, done = raw.splitlines(), False
    for i, l in enumerate(lines):
        if l.split("=", 1)[0].strip() == "IG_SESSIONID":
            lines[i], done = f"IG_SESSIONID={value}", True
    if not done:
        lines.append(f"IG_SESSIONID={value}")
    settings.write_text(nl.join(lines) + nl, encoding="utf-8")


def main():
    settings = Path(sys.argv[1])
    name = sys.argv[2] if len(sys.argv) > 2 else "ig"
    if not settings.exists():
        sys.exit(f"Не нашёл файл настроек: {settings}")
    print("Открываю окно Instagram. Войди в аккаунт (логин, пароль, код) — окно закроется само.", flush=True)
    pw, ctx = W.open_login_browser("ig_" + name)
    ok = False
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded", timeout=120000)
        t0 = time.time()
        while time.time() - t0 < 900:                    # 15 минут на вход
            try:
                cookies = ctx.cookies("https://www.instagram.com")
            except Exception:
                print("Окно закрыли до входа.", flush=True)
                break
            sid = next((c["value"] for c in cookies if c["name"] == "sessionid" and c.get("value")), "")
            if sid:
                time.sleep(5)                            # даём Instagram закончить вход
                save(settings, sid)
                ok = True
                break
            time.sleep(2)
    finally:
        for x in (ctx.close, pw.stop):
            try:
                x()
            except Exception:
                pass
    print("ГОТОВО: вход выполнен, сессия записана в настройки агента. Теперь нажми «Перезапуск» у канала в офисе."
          if ok else "Вход не выполнен — запусти ещё раз.", flush=True)


if __name__ == "__main__":
    main()
