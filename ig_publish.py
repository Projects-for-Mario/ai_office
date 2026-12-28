"""Опубликовать готовый ролик в Instagram Reels через сохранённую сессию аккаунта (как у агента).
    python ig_publish.py <файл сессии> <видео.mp4> <файл подписи.txt> [обложка.jpg] [время выхода, unix-секунды]
    python ig_publish.py seen <файл сессии> <файл подписи.txt> <id ролика или -> <время выхода>   — вышел ли запланированный
Печатает одну строку JSON: {"ok": true, "code": "…", "sched": true, "pk": "…"} или {"ok": false, "err": "…"}.
Пароль здесь не вводится: сессия уже сохранена агентом при его входе.

Второй раз тот же ролик не выкладывается. Офис мог перезапуститься посреди загрузки, а прежняя загрузка при этом доходит до конца сама:
новая ждёт её (замок рядом с файлом сессии), а если этот ролик уже начинали выкладывать (журнал там же) — сперва ищет его в профиле."""
import contextlib
import json
import os
import sys
import time
from pathlib import Path


WAIT = 600                  # секунд ждём чужую загрузку в тот же аккаунт
KEEP = 14 * 86400           # столько помним начатые загрузки
SKEW = 300                  # часы ПК и Instagram могут расходиться на минуты


class Posted(Exception):
    """Instagram принял ролик, хотя ответ не дошёл."""
    def __init__(self, media):
        super().__init__("ролик уже в профиле")
        self.media = media


@contextlib.contextmanager
def alone(sess: Path):
    """Одна загрузка в аккаунт за раз — даже из разных процессов. Процесс закрыли — Windows снимает замок сама."""
    f, t0 = open(sess.with_name(sess.stem + ".lock"), "a+b"), time.time()
    try:
        while True:
            try:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() - t0 > WAIT:
                    raise RuntimeError("в этот Instagram ещё идёт другая загрузка — повторю позже") from None
                time.sleep(3)
        yield
    finally:
        f.close()


def journal(sess: Path) -> tuple[Path, dict]:
    p = sess.with_name(sess.stem + "_sent.json")
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return p, {k: v for k, v in d.items() if v.get("t", 0) > time.time() - KEEP} if isinstance(d, dict) else {}


def write(p: Path, d: dict):
    t = p.with_suffix(".tmp")
    t.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(t, p)


def video_id(video: Path) -> str:
    st = video.stat()
    return f"{video.resolve()}|{st.st_size}|{int(st.st_mtime)}"


def guard(cl, caption: str, since: float, skip=(), sched: bool = False):
    """Библиотека сама повторяет команду «опубликовать», если ответ не дошёл, — так выходил второй такой же ролик.
    Перед повтором смотрим, не появился ли он в профиле. Возвращает отметку, давали ли команду вообще."""
    send, st = cl._send_private_request, {"sent": False, "lost": False}

    def f(endpoint, *a, **kw):
        if "configure_to_clips" not in str(endpoint):
            return send(endpoint, *a, **kw)
        if st["lost"] and sched:                                 # запланированный в профиле не виден — повторять нельзя
            raise Posted(None)
        if st["lost"]:
            time.sleep(15)
            m = find(cl, "", caption, since, skip)
            if m:
                raise Posted(m)
        st.update(sent=True, lost=True)
        try:
            r = send(endpoint, *a, **kw)
        except Exception as e:
            st["lost"] = "Transcode not finished" not in str(e)      # «ещё обрабатываю» — точно не вышел, повторять можно
            raise
        st["lost"] = False
        return r
    cl._send_private_request = f
    return st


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


def find(cl, pk: str, caption: str, since: float, skip=(), n: int = 12):
    """Ролик среди последних в аккаунте: по id, а если он неизвестен — по началу подписи и времени выхода.
    skip — коды других наших роликов: у частей одного ролика подпись бывает одинаковой."""
    head = " ".join(caption.split())[:60]
    for m in cl.user_clips(cl.account_info().pk, n):
        if m.code in skip:
            continue
        if pk and str(m.pk) == pk or not pk and head and " ".join((m.caption_text or "").split())[:60] == head and m.taken_at.timestamp() >= since:
            return m
    return None


def upload(cl, video: Path, caption: str, thumb: Path | None, at: int, skip=()) -> dict:
    kw, t0 = {}, time.time()
    if thumb and thumb.exists():
        kw["thumbnail"] = thumb
    if not at:
        st = guard(cl, caption, t0 - SKEW, skip)
        try:
            return {"ok": True, "code": cl.clip_upload(video, caption, **kw).code}
        except Posted as e:
            return {"ok": True, "code": e.media.code}
        except Exception:
            if not st["sent"]:
                raise
            time.sleep(20)                                       # Instagram часто принимает ролик, но отвечает ошибкой
            m = find(cl, "", caption, t0 - SKEW, skip)
            if m:
                return {"ok": True, "code": m.code}
            raise
    kw["extra_data"] = {"publish_mode": "scheduled",
                        "content_scheduling_metadata": json.dumps({"scheduled_publish_time": at}, separators=(",", ":"))}
    pk, st = "", guard(cl, caption, t0 - SKEW, skip, True)
    try:
        pk = str(cl.clip_upload(video, caption, **kw).pk)
    except Posted:
        pass
    except Exception as e:
        last = cl.last_json if isinstance(cl.last_json, dict) else {}
        lost = st["lost"] and not getattr(getattr(e, "response", None), "status_code", None)     # ответ не дошёл вовсе
        if not st["sent"] or not lost and last.get("status") != "ok":
            e.clean = True                                       # Instagram ролик точно не принял
            raise
        last = {} if lost else last
        pk = str((last.get("media") or {}).get("pk") or "")      # принят, но ответ без ролика: он ещё не опубликован
    for _ in range(2):                                           # не вышел ли он сразу, мимо расписания
        time.sleep(20)
        m = find(cl, pk, caption, t0 - 60, skip)
        if m:
            return {"ok": True, "code": m.code}
    return {"ok": True, "sched": True, "pk": pk}


def main(a: list[str]) -> dict:
    if a[0] == "seen":
        cl = login(Path(a[1]))
        m = find(cl, a[3].strip("-"), Path(a[2]).read_text(encoding="utf-8")[:2200], float(a[4]) - 1800)
        cl.dump_settings(Path(a[1]))
        return {"ok": True, "seen": bool(m), "code": m.code if m else ""}
    sess, video, caption = Path(a[0]), Path(a[1]), Path(a[2]).read_text(encoding="utf-8")[:2200]
    at = int(a[4]) if len(a) > 4 else 0
    with alone(sess):
        cl = login(sess)
        jf, j = journal(sess)
        vid = video_id(video)
        old, skip = j.get(vid), {v["code"] for k, v in j.items() if k != vid and v.get("code")}
        if old and at and old.get("sched", 0) > time.time():     # уже ставили в расписание (или ответа не было): второй раз не ставим,
            return {"ok": True, "sched": True, "pk": old.get("pk", "")}      # в назначенное время офис посмотрит, вышел ли он
        if old and not at:                                       # этот файл уже начинали выкладывать — вдруг он вышел
            for cap in {old.get("caption", ""), caption}:
                m = find(cl, "", cap, old["t"] - SKEW, skip, 60)       # за две недели могло выйти много новых
                if m:
                    return {"ok": True, "code": m.code}
        j[vid] = {"t": old["t"] if old else time.time(), "caption": caption, **({"sched": at} if at else {})}
        write(jf, j)                                             # до загрузки: если нас закроют, следующий об этом узнает
        try:
            r = upload(cl, video, caption, Path(a[3]) if len(a) > 3 and a[3] else None, at, skip)
        except Exception as e:
            if getattr(e, "clean", False):
                j[vid].pop("sched", None)
                write(jf, j)
            raise
        try:
            if not r.get("sched"):
                j[vid].pop("sched", None)
            j[vid].update(code=r.get("code", ""), pk=r.get("pk", ""))
            write(jf, j)
            cl.dump_settings(sess)
        except OSError:                                          # ролик уже ушёл — из-за файла сессии ошибкой это не считаем
            pass
        return r


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv[1:]), ensure_ascii=True))
    except Exception as e:
        print(json.dumps({"ok": False, "err": f"{type(e).__name__}: {str(e)[:200]}"}, ensure_ascii=True))
