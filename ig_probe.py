"""Только чтение: тип аккаунта Instagram, число подписчиков и просмотры последних Reels.
Запуск питоном агента: python ig_probe.py <папка агента> <файл результата>
Для аккаунта цеха: python ig_probe.py <файл сессии instagram_session.json> - [сколько роликов]   (ответ — строкой JSON; первый вход — по IG_SESSIONID)"""
import json
import os
import sys
from pathlib import Path


def main(agent: Path, out: Path):
    from instagrapi import Client
    cl = Client()
    cl.load_settings(agent / "data" / "instagram_session.json")
    me = cl.account_info()
    u = cl.user_info(me.pk)
    res = {"username": u.username, "followers": u.follower_count, "is_business": u.is_business,
           "account_type": getattr(u, "account_type", None), "category": getattr(u, "category_name", None),
           "is_private": u.is_private}
    out.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")


def shop(sess: Path, n: int = 36) -> dict:
    from instagrapi import Client
    cl = Client()
    cl.delay_range = [2, 5]
    if sess.exists():
        cl.load_settings(sess)
    elif os.environ.get("IG_SESSIONID"):
        cl.login_by_sessionid(os.environ["IG_SESSIONID"])
    else:
        raise RuntimeError("нет входа в Instagram")
    me = cl.account_info()
    u = cl.user_info(me.pk)
    vids = [{"title": (m.caption_text or "")[:90], "views": int(m.play_count or m.view_count or 0) or (None if m.like_count else 0), "at": m.taken_at.isoformat()[:16],
             "url": f"https://www.instagram.com/reel/{m.code}/"} for m in cl.user_clips(me.pk, n)]
    cl.dump_settings(sess)
    return {"username": u.username, "followers": u.follower_count, "videos": sorted(vids, key=lambda v: v["at"], reverse=True)}


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[2] == "-":
        try:
            print(json.dumps(shop(Path(sys.argv[1]), int((sys.argv[3:] or ["36"])[0])), ensure_ascii=True))
        except Exception as e:
            print(json.dumps({"error": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=True))
        sys.exit(0)
    try:
        main(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as e:
        Path(sys.argv[2]).write_text(json.dumps({"error": f"{type(e).__name__}: {str(e)[:300]}"}, ensure_ascii=False),
                                     encoding="utf-8")
