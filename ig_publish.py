"""Опубликовать готовый ролик в Instagram Reels через сохранённую сессию аккаунта (как у агента).
    python ig_publish.py <файл сессии> <видео.mp4> <файл подписи.txt> [обложка.jpg] [время выхода, unix-секунды]
    python ig_publish.py seen <файл сессии> <файл подписи.txt> <id ролика или -> <время выхода>   — вышел ли запланированный
Печатает одну строку JSON: {"ok": true, "code": "…", "sched": true, "pk": "…"} или {"ok": false, "err": "…"}.
Пароль здесь не вводится: сессия уже сохранена агентом при его входе."""
import json
import os
import sys
import time
from pathlib import Path


def login(sess: Path):
    from instagrapi import Client
    cl = Client()
    cl.delay_range = [2, 5]
    if sess.exists():
        cl.load_settings(sess)
    elif os.environ.get("IG_SESSIONID"):       # свой аккаунт цеха: первый раз входим по сессии из браузера
        cl.login_by_sessionid(os.environ["IG_SESSIONID"])
    else:
        raise RuntimeError("у аккаунта нет сохранённой сессии — войди в Instagram через агента")
    return cl


def find(cl, pk: str, caption: str, since: float):
    """Ролик среди последних в аккаунте: по id, а если он неизвестен — по началу подписи и времени выхода."""
    head = " ".join(caption.split())[:60]
    for m in cl.user_clips(cl.account_info().pk, 12):
        if pk and str(m.pk) == pk or not pk and head and " ".join((m.caption_text or "").split())[:60] == head and m.taken_at.timestamp() >= since:
            return m
    return None


def upload(cl, video: Path, caption: str, thumb: Path | None, at: int) -> dict:
    kw, t0 = {}, time.time()
    if thumb and thumb.exists():
        kw["thumbnail"] = thumb
    if not at:
        return {"ok": True, "code": cl.clip_upload(video, caption, **kw).code}
    kw["extra_data"] = {"publish_mode": "scheduled",
                        "content_scheduling_metadata": json.dumps({"scheduled_publish_time": at}, separators=(",", ":"))}
    pk = ""
    try:
        pk = str(cl.clip_upload(video, caption, **kw).pk)
    except Exception as e:
        last = cl.last_json if isinstance(cl.last_json, dict) else {}
        if type(e).__name__ != "ClipConfigureError" or last.get("status") != "ok":
            raise
        pk = str((last.get("media") or {}).get("pk") or "")      # принят, но ответ без ролика: он ещё не опубликован
    for _ in range(2):                                           # не вышел ли он сразу, мимо расписания
        time.sleep(20)
        m = find(cl, pk, caption, t0 - 60)
        if m:
            return {"ok": True, "code": m.code}
    return {"ok": True, "sched": True, "pk": pk}


def main(a: list[str]) -> dict:
    if a[0] == "seen":
        cl = login(Path(a[1]))
        m = find(cl, a[3].strip("-"), Path(a[2]).read_text(encoding="utf-8")[:2200], float(a[4]) - 1800)
        cl.dump_settings(Path(a[1]))
        return {"ok": True, "seen": bool(m), "code": m.code if m else ""}
    sess = Path(a[0])
    cl = login(sess)
    r = upload(cl, Path(a[1]), Path(a[2]).read_text(encoding="utf-8")[:2200], Path(a[3]) if len(a) > 3 and a[3] else None,
               int(a[4]) if len(a) > 4 else 0)
    try:
        cl.dump_settings(sess)
    except OSError:                                              # ролик уже ушёл — из-за файла сессии ошибкой это не считаем
        pass
    return r


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv[1:]), ensure_ascii=True))
    except Exception as e:
        print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=True))
