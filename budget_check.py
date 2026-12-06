"""Остаток бюджета рекламной кампании Prime Oracles: открывает страницу кампании (без входа) и читает
«Осталось $X», «Конец: …». Печатает JSON: {"ok": true, "left": 224.0, "spent_pct": 0, "end": "31 января 2027"}."""
import json, os, re, shutil, sys
from pathlib import Path


def chan() -> str:
    if shutil.which("chrome") or any(Path(p).exists() for p in (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"))):
        return "chrome"
    return "msedge"


def num(s: str) -> float:
    s = s.replace("\u00a0", "").replace(" ", "")
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    return float(s.replace(",", ""))


def main(url: str):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel=chan(), headless=True)
        p = b.new_page(locale="ru-RU")
        p.goto(url, wait_until="domcontentloaded", timeout=90000)
        txt = ""
        for _ in range(30):
            p.wait_for_timeout(1000)
            txt = p.inner_text("body")
            if "Осталось" in txt or "Left" in txt:
                break
        b.close()
    m = re.search(r"Осталось\s*\$\s*([\d .,\u00a0]+)", txt) or re.search(r"\$\s*([\d .,\u00a0]+)\s*left", txt, re.I)
    if not m:
        print(json.dumps({"ok": False, "err": "no budget on page", "text": txt[:300]}, ensure_ascii=True))
        return
    left = num(m.group(1).strip())
    bud = re.search(r"БЮДЖЕТ КАМПАНИИ\s*\$\s*([\d .,\u00a0]+)", txt, re.I)
    end = re.search(r"Конец:\s*([^\n]+)", txt)
    closed = bool(re.search(r"(Кампания завершена|Завершена|Бюджет исчерпан|Приём заявок закрыт)", txt, re.I))
    print(json.dumps({"ok": True, "left": left, "budget": num(bud.group(1).strip()) if bud else None,
                      "end": end.group(1).strip() if end else "", "closed": closed}, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as e:
        print(json.dumps({"ok": False, "err": str(e)[:300]}, ensure_ascii=True))
