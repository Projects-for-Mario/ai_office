"""Только чтение: тип аккаунта Instagram агента и число подписчиков (для пробных Reels).
Запуск питоном агента: python ig_probe.py <папка агента> <файл результата>"""
import json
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


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as e:
        Path(sys.argv[2]).write_text(json.dumps({"error": f"{type(e).__name__}: {str(e)[:300]}"}, ensure_ascii=False),
                                     encoding="utf-8")
