"""Опубликовать готовый ролик в Instagram Reels через сохранённую сессию аккаунта (как у агента).
    python ig_publish.py <файл сессии> <видео.mp4> <файл подписи.txt> [обложка.jpg]
Печатает одну строку JSON: {"ok": true, "code": "..."} или {"ok": false, "err": "..."}.
Пароль здесь не вводится: сессия уже сохранена агентом при его входе."""
import json, sys
from pathlib import Path

sess, video, cap_file = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
thumb = Path(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4] else None
try:
    from instagrapi import Client
    cl = Client()
    cl.delay_range = [2, 5]
    import os
    if sess.exists():
        cl.load_settings(sess)
    elif os.environ.get("IG_SESSIONID"):       # свой аккаунт цеха: первый раз входим по сессии из браузера
        cl.login_by_sessionid(os.environ["IG_SESSIONID"])
    else:
        raise RuntimeError("у аккаунта нет сохранённой сессии — войди в Instagram через агента")
    caption = cap_file.read_text(encoding="utf-8")[:2200]
    media = cl.clip_upload(video, caption, thumb) if thumb and thumb.exists() else cl.clip_upload(video, caption)
    cl.dump_settings(sess)
    print(json.dumps({"ok": True, "code": media.code}, ensure_ascii=True))
except Exception as e:
    print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=True))
