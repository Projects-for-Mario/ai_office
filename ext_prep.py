"""Reels из Instagram по ссылке владельца → ролик для TikTok и YouTube Shorts Рехаба (+ исходник для длинного ролика).
Запуск питоном агента Рехаба:
    python ext_prep.py <код Reels> <папка агента> <папка для исходников длинного ролика>
Субтитры: если в видео уже есть свои — наши не добавляем; если нет — добавляем (обычный читаемый шрифт).
Последняя строка — JSON {"ok", "file", "thumb", "dur", "caption", "burned"}."""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def done(**k):
    print(json.dumps(k, ensure_ascii=True), flush=True)
    sys.exit(0)


def main(code: str, agent: Path, extra_dir: Path):
    sys.path.insert(0, str(agent))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import subtitles as st
    import video_tools as vt
    from longvid import sub_band

    prep = agent / "data" / "prepared"
    work = agent / "data" / "work"
    extra_dir.mkdir(parents=True, exist_ok=True)
    raw = extra_dir / f"ext_{code}.mp4"
    caption = ""
    if not (raw.exists() and raw.stat().st_size > 10000):
        from instagrapi import Client
        cl = Client()
        cl.load_settings(agent / "data" / "instagram_session.json")
        pk = cl.media_pk_from_code(code)
        info = cl.media_info(pk)
        caption = (info.caption_text or "")[:1000]
        with tempfile.TemporaryDirectory() as td:
            p = cl.video_download(pk, Path(td))
            shutil.move(str(p), raw)
    dur = float(vt.probe(raw)["duration"])
    burned = sub_band(raw) is not None
    ass = None
    if not burned:
        words = st.transcribe(raw, "small")
        cues = st.group_words(words)
        if cues:
            ass = st.write_ass(work / f"sub_ext_{code}.ass", cues, "", dur, do_censor=True)
    out = prep / f"ext_{code}.mp4"
    vt.convert_to_reels(raw, out, "blur", None, True, ass)
    thumb = vt.make_thumbnail(out, prep / f"ext_{code}.jpg")
    if ass:
        Path(ass).unlink(missing_ok=True)
    done(ok=True, file=str(out), thumb=str(thumb), dur=round(dur, 2), caption=caption, burned=burned, raw=str(raw))


if __name__ == "__main__":
    try:
        main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
    except SystemExit:
        raise
    except Exception as e:
        done(ok=False, err=f"{type(e).__name__}: {str(e)[:250]}")
