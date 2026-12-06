"""Скачать чужой публичный Reels по коду через сохранённую сессию Instagram агента (без входа по паролю).
    python ig_fetch.py <код> <выход.mp4> <файл сессии instagram_session.json>   → JSON {"ok", "caption", "user"}"""
import json, shutil, sys, tempfile
from pathlib import Path

code, dst, sess = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
try:
    from instagrapi import Client
    cl = Client()
    cl.load_settings(sess)
    pk = cl.media_pk_from_code(code)
    info = cl.media_info(pk)
    with tempfile.TemporaryDirectory() as td:
        p = cl.video_download(pk, Path(td))
        shutil.move(str(p), dst)
    print(json.dumps({"ok": True, "caption": (info.caption_text or "")[:1000],
                      "user": getattr(info.user, "username", "")}, ensure_ascii=True))
except Exception as e:
    print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=True))
