"""Длинный ролик для YouTube из свежих видео агента Рехаба (кружки и видео из Telegram / Трубы / REHABKS).
Запускается питоном агента Рехаба (там telethon, faster-whisper, cv2, PIL).

    python longvid.py fetch <папка агента> <рабочая папка> <дней назад> <цель, сек> <максимум, сек> <used.json>
        — агент Рехаба в это время должен быть остановлен (один файл сессии Telegram)
    python longvid.py build <папка агента> <рабочая папка>
    python longvid.py thumb <рабочая папка> <текст обложки> <номер отрывка>

Вид кадра как у фан-нарезок: вертикальное видео/кружок — приближенный почти квадратный кадр по центру на всю
высоту, по бокам то же видео размытое; горизонтальное — на весь кадр. Сверху по центру — наша надпись
(LONG_MARK, по умолчанию REHAB FAN LIVE), мат запикан. Своих субтитров нет (LONG_SUBS=1 — включить). Последняя строка вывода — JSON.
"""
import asyncio
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

NW = 0x08000000 if os.name == "nt" else 0
W, H = 1920, 1080
FG_ASPECT = 1.05                        # ширина/высота центрального (чёткого) кадра у вертикальных видео
MARK = os.environ.get("LONG_MARK", "REHAB FAN LIVE")
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def done(**k):
    print(json.dumps(k, ensure_ascii=True), flush=True)
    sys.exit(0)


def say(msg: str):
    print(msg, flush=True)


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 3600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, creationflags=NW)


# ---------------------------------------------------------------- отбор и скачивание

def dhash(img) -> int:
    import cv2
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (g[:, 1:] > g[:, :-1]).flatten()
    return sum(1 << i for i, b in enumerate(bits) if b)


def signature(f: Path) -> dict:
    import cv2
    cap = cv2.VideoCapture(str(f))
    n = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    hs = []
    for p in (0.25, 0.5, 0.75):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n * p))
        ok, img = cap.read()
        hs.append(dhash(img) if ok else 0)
    cap.release()
    return {"dur": n / fps if fps else 0, "h": hs}


def same(a: dict, b: dict) -> bool:
    if abs(a["dur"] - b["dur"]) > 1.5:
        return False
    dist = [bin(x ^ y).count("1") for x, y in zip(a["h"], b["h"]) if x and y]
    return bool(dist) and sum(dist) / len(dist) <= 10


async def fetch(agent: Path, work: Path, days: int, target: float, mx: float, used_f: Path):
    from dotenv import load_dotenv
    load_dotenv(agent / ".env")
    if (agent / "settings.txt").exists():
        load_dotenv(agent / "settings.txt", override=True)
    from telethon import TelegramClient

    used = set(json.loads(used_f.read_text(encoding="utf-8"))) if used_f.exists() else set()
    db = sqlite3.connect(agent / "data" / "state.db", timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    try:
        db.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    removed = set()        # то, что владелец просил нигде не выставлять
    for r in db.execute("SELECT video_ids FROM prepared WHERE status IN ('removed', 'blocked')"):
        try:
            removed |= set(json.loads(r["video_ids"] or "[]"))
        except ValueError:
            pass
    since = (dt.datetime.now() - dt.timedelta(days=days)).strftime("%Y-%m-%d")
    rows = [dict(r) for r in db.execute(
        "SELECT id, channel_id, channel, msg_id, posted_at, is_round, caption FROM videos WHERE posted_at>=? "
        "AND status NOT IN ('skipped','duplicate','deleted') ORDER BY posted_at DESC, msg_id DESC", (since,))]
    rows = [r for r in rows if r["id"] not in removed and f"{r['channel_id']}:{r['msg_id']}" not in used]
    db.close()
    if not rows:
        done(ok=False, err="нет свежих видео")

    tg = TelegramClient(str(agent / "data" / "telegram"), int(os.getenv("TG_API_ID") or 0), os.getenv("TG_API_HASH"))
    await tg.connect()
    if not await tg.is_user_authorized():
        done(ok=False, err="Telegram: нет входа")
    ents = {}
    async for d in tg.iter_dialogs():
        if d.is_channel:
            ents[d.entity.id] = d.entity
    msgs = {}
    for cid in {r["channel_id"] for r in rows}:
        ent = ents.get(cid)
        if ent is None:
            say(f"канал {cid} не найден среди подписок — пропускаю")
            continue
        ids = [r["msg_id"] for r in rows if r["channel_id"] == cid]
        for i in range(0, len(ids), 100):
            for m in await tg.get_messages(ent, ids=ids[i:i + 100]):
                if m is not None:
                    msgs[(cid, m.id)] = m

    # чередуем источники (Телеграм / Труба / REHABKS), чтобы ролик не был из одного канала
    by_ch: dict[int, list] = {}
    for r in rows:
        m = msgs.get((r["channel_id"], r["msg_id"]))
        if not m or not m.file or not (m.video or m.video_note):
            continue
        dur = float(m.file.duration or 0)
        if dur < 4 or dur > 600:
            continue
        r["dur"] = dur
        by_ch.setdefault(r["channel_id"], []).append(r)
    # Reels, которые владелец прислал ссылкой (лежат готовыми в extra.json рядом)
    ex_f = used_f.parent / "extra.json"
    try:
        extras = json.loads(ex_f.read_text(encoding="utf-8")) if ex_f.exists() else []
    except ValueError:
        extras = []
    for e in extras:
        if e.get("key") not in used and Path(e.get("file", "")).exists() and (e.get("posted") or "") >= since:
            by_ch.setdefault("ext", []).append({"id": e["key"], "channel": "Instagram", "msg_id": e["key"],
                                               "channel_id": "ext", "posted_at": e.get("posted"), "is_round": 0,
                                               "caption": "", "dur": float(e.get("dur") or 0), "local": e["file"]})
    # владелец попросил начать ролик с определённых видео (pin.json: id видео агента по порядку) — они первыми
    pin_f = used_f.parent / "pin.json"
    try:
        pins = [int(x) for x in json.loads(pin_f.read_text(encoding="utf-8"))] if pin_f.exists() else []
    except (ValueError, TypeError):
        pins = []
    pinned = []
    for p in pins:
        for cid in list(by_ch):
            hit = [r for r in by_ch[cid] if r["id"] == p]
            if hit:
                pinned.append(hit[0])
                by_ch[cid].remove(hit[0])
    if pins:
        say(f"начинаю с {len(pinned)} видео, которые выбрал владелец")
    order = list(pinned)
    while any(by_ch.values()):
        for cid in list(by_ch):
            if by_ch[cid]:
                order.append(by_ch[cid].pop(0))

    src = work / "src"
    src.mkdir(parents=True, exist_ok=True)
    chosen, sigs, total = [], [], 0.0
    for r in order:
        if total >= target:
            break
        if total + r["dur"] > mx:
            continue
        f = Path(r["local"]) if r.get("local") else src / f"{r['id']}.mp4"
        if not r.get("local") and not (f.exists() and f.stat().st_size > 10000):
            say(f"скачиваю {r['channel']} #{r['msg_id']} ({r['dur']:.0f} с)")
            tmp = src / f"{r['id']}.part"
            try:
                await tg.download_media(msgs[(r["channel_id"], r["msg_id"])], file=str(tmp))
                tmp.replace(f)
            except Exception as e:
                say(f"  не скачалось: {e}")
                tmp.unlink(missing_ok=True)
                continue
        sg = signature(f)
        if any(same(sg, s) for s in sigs):
            say(f"  повтор (уже есть такое же видео) — пропускаю #{r['msg_id']}")
            if not r.get("local"):
                f.unlink(missing_ok=True)
            continue
        sigs.append(sg)
        chosen.append({"vid": r["id"], "key": r["id"] if r.get("local") else f"{r['channel_id']}:{r['msg_id']}", "channel": r["channel"],
                       "posted": r["posted_at"], "round": bool(r["is_round"]), "dur": r["dur"], "file": str(f),
                       "caption": (r["caption"] or "")[:300]})
        total += r["dur"]
    await tg.disconnect()
    pin_pos = {r["id"]: k for k, r in enumerate(pinned)}
    chosen.sort(key=lambda c: (0, pin_pos[c["vid"]], "", "") if c["vid"] in pin_pos
                else (1, 0, c["posted"] or "", str(c["vid"])))
    (work / "clips.json").write_text(json.dumps(chosen, ensure_ascii=False, indent=1), encoding="utf-8")
    done(ok=True, clips=len(chosen), total=round(total))


# ---------------------------------------------------------------- монтаж

BAD = re.compile(              # тот же список мата, что в bleep.py для Shorts
    r"(пизд|п[иі]зж|^(ни|на|по|до|о|при|за)?ху[йеёяию]|"
    r"^(за|на|по|вы|от|у|раз|до|под|при|про|съ|из|в|о|долбо|ото)?[еёe][бb](а|у|л|ну|ан|ен|ин|и|ы|о|ё|$)|"
    r"[её]бан|[её]бн|^бля(дь|д|ть|т|$)|^сук(а|и|у|ой|е)?$|^мудак|^мудил|^пид[оа]р|^залуп|^гандон|^шлюх|^манд[аеуы]$)",
    re.I)


def clean(w: str) -> str:
    return re.sub(r"[^а-яёa-z]", "", w.lower())


def probe(f: Path) -> dict:
    r = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(f)], timeout=120)
    j = json.loads(r.stdout or "{}")
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), {})
    a = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    rot = rot or int(float((v.get("tags") or {}).get("rotate", 0) or 0))
    if abs(rot) % 180 == 90:
        w, h = h, w
    return {"w": w, "h": h, "audio": a, "dur": float(j.get("format", {}).get("duration") or 0)}


def sub_band(f: Path, n: int = 24):
    """Вшитые субтитры оригинала: строки, где во многих кадрах есть «текст» (много переходов светлое/тёмное).
    Возвращает (верх, низ) полосы в долях высоты или None."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(f))
    N = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    rows = []
    for k in range(n):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(N * (k + 0.5) / n))
        ok, img = cap.read()
        if not ok:
            continue
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, (540, max(2, int(540 * g.shape[0] / g.shape[1]))))
        rows.append(np.abs(np.diff((g > 205).astype(np.int8), axis=1)).sum(axis=1))
    cap.release()
    if len(rows) < 6:
        return None
    frac = (np.array(rows) >= 20).mean(axis=0)
    fs = np.convolve(frac, np.ones(5) / 5, mode="same")
    h = len(fs)
    lo = int(h * 0.3)
    i = lo + int(np.argmax(fs[lo:]))
    if fs[i] < 0.12:
        return None
    a = b = i
    while a > 0 and fs[a - 1] >= fs[i] * 0.35:
        a -= 1
    while b < h - 1 and fs[b + 1] >= fs[i] * 0.35:
        b += 1
    if (b - a) / h > 0.2:
        return None
    return a / h, (b + 1) / h


def ts(t: float) -> str:
    t = max(t, 0)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def write_ass(path: Path, cues: list[dict], dur: float, st):
    head = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        "Style: Sub,Arial,60,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,1,2,200,200,70,204\n"
        # наш водяной знак: белый жирный, чуть прозрачный, сверху по центру
        "Style: Mark,Arial Black,58,&H33FFFFFF,&H33FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,9,0,1,0,2,8,0,0,34,204\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    lines = [f"Dialogue: 1,{ts(0)},{ts(dur + 1)},Mark,,0,0,0,,{MARK}"]
    for c in (cues if os.environ.get("LONG_SUBS", "0") == "1" else []):     # свои субтитры — по умолчанию нет
        t = st.strip_emoji(st.censor(c["text"])).replace("{", "(").replace("}", ")")
        if t.strip():
            lines.append(f"Dialogue: 0,{ts(c['start'])},{ts(min(c['end'], dur))},Sub,,0,0,0,,{t}")
    path.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")


def build(agent: Path, work: Path):
    sys.path.insert(0, str(agent))
    os.environ.setdefault("SUBS_MIN_CONF", "0.3")
    import subtitles as st

    clips = json.loads((work / "clips.json").read_text(encoding="utf-8"))
    segs, t0 = [], 0.0
    for i, c in enumerate(clips, 1):
        f = Path(c["file"])
        seg = work / f"seg_{i:03d}.mp4"
        info = probe(f)
        dur = info["dur"] or c["dur"]
        say(f"[{i}/{len(clips)}] {f.name}: {info['w']}x{info['h']}, {dur:.0f} с")
        words = st.transcribe(f, "small") if info["audio"] else []
        text = " ".join(w["word"] for w in words)
        if not (seg.exists() and seg.stat().st_size > 50000):
            cues = st.group_words(words, max_words=7, max_chars=42, max_dur=3.2)
            write_ass(work / f"seg_{i:03d}.ass", cues, dur, st)
            # кадр
            bg = (f"scale=480:270:force_original_aspect_ratio=increase,crop=480:270,boxblur=14:2,"
                  f"scale={W}:{H},eq=brightness=-0.12:saturation=1.1")
            if info["w"] and info["w"] / max(info["h"], 1) < 1.3:          # вертикальное / кружок
                iw, ih = info["w"], info["h"]
                ch = min(ih, int(iw / FG_ASPECT))
                band = sub_band(f)
                if band:              # вшитые субтитры оригинала оставляем в кадре — окно ниже/выше
                    ch = min(ih, max(ch, int((band[1] + 0.06 - 0.4) / 0.6 * ih)))
                    say(f"  в видео есть свои субтитры ({band[0]:.0%}–{band[1]:.0%} высоты) — оставляю их в кадре")
                ch = ch // 2 * 2
                y0 = int((ih - ch) * 0.4) // 2 * 2
                fw = int(H * iw / ch) // 2 * 2
                fg = f"crop={iw // 2 * 2}:{ch}:0:{y0},scale={fw}:{H}:flags=lanczos"
            else:
                fg = f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos"
            fo = max(dur - 0.25, 0)
            vf = (f"[0:v]split=2[a][b];[a]{bg}[bg];[b]{fg},setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,"
                  f"ass=seg_{i:03d}.ass,fade=t=in:st=0:d=0.2,fade=t=out:st={fo:.2f}:d=0.25,fps=30,format=yuv420p[v]")
            # звук: мат — тишина + писк, громкость выровнена
            hits = [w for w in words if BAD.search(clean(w["word"]))]
            spans = []
            for w in hits:
                a_, b_ = max(0.0, w["start"] - 0.05), w["end"] + 0.05
                if spans and a_ <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], b_)
                else:
                    spans.append([a_, b_])
            cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(f)]
            if info["audio"]:
                af = "[0:a]aresample=48000,aformat=channel_layouts=stereo"
                if spans:
                    cond = "+".join(f"between(t,{a_:.2f},{b_:.2f})" for a_, b_ in spans)
                    af += (f",volume=volume=0:enable='{cond}'[m];sine=frequency=1000:sample_rate=48000,"
                           f"aformat=channel_layouts=stereo,volume=volume='if({cond},0.3,0)':eval=frame[s];"
                           f"[m][s]amix=inputs=2:duration=first:normalize=0")
                af += f",loudnorm=I=-15:TP=-1.5:LRA=11,aresample=48000,afade=t=in:d=0.15,afade=t=out:st={fo:.2f}:d=0.25[aout]"
                fc = vf + ";" + af
                cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[aout]"]
            else:
                cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
                        "-filter_complex", vf, "-map", "[v]", "-map", "1:a", "-shortest"]
            cmd += ["-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-r", "30",
                    "-g", "60", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
                    "-video_track_timescale", "15360", seg.name]
            r = run(cmd, cwd=work)
            if r.returncode != 0 or not seg.exists():
                say(f"  не смонтировался: {(r.stderr or '')[-300:]}")
                seg.unlink(missing_ok=True)
                continue
            if spans:
                say(f"  запикано мест: {len(spans)}")
        d2 = probe(seg)["dur"] or dur
        segs.append({"i": i, "key": c["key"], "vid": c["vid"], "file": seg.name, "src": c["file"], "start": round(t0, 2),
                     "dur": round(d2, 2), "text": text[:1500], "channel": c["channel"]})
        t0 += d2
    if len(segs) < 3:
        done(ok=False, err="смонтировалось меньше 3 отрывков")
    (work / "list.txt").write_text("".join(f"file '{s['file']}'\n" for s in segs), encoding="utf-8")
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list.txt",
             "-c", "copy", "-movflags", "+faststart", "video.mp4"], cwd=work)
    if r.returncode != 0:
        done(ok=False, err="склейка: " + (r.stderr or "")[-300:])
    (work / "segments.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")
    done(ok=True, segments=len(segs), total=round(t0), video=str(work / "video.mp4"))


# ---------------------------------------------------------------- обложка

def font(size: int):
    from PIL import ImageFont
    for p in (r"C:\Windows\Fonts\ariblk.ttf", r"C:\Windows\Fonts\arialbd.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def best_frame(work: Path, src: str, dur: float):
    """Самый резкий кадр из нескольких точек отрывка (PIL Image) или None."""
    import cv2
    from PIL import Image
    fr = work / "thumb_frame.jpg"
    best = None
    for p in (0.35, 0.5, 0.65, 0.2, 0.8):
        fr.unlink(missing_ok=True)
        run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{dur * p:.2f}", "-i", src, "-frames:v", "1",
             "-q:v", "2", str(fr)], timeout=120)
        img = cv2.imread(str(fr)) if fr.exists() else None
        if img is not None:
            sharp = cv2.Laplacian(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
            if best is None or sharp > best[0]:
                best = (sharp, Image.open(fr).convert("RGB").copy())
    fr.unlink(missing_ok=True)
    return best[1] if best else None


def thumb(work: Path, text: str, idx: int, extra: str = ""):
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
    segs = json.loads((work / "segments.json").read_text(encoding="utf-8"))
    s = next((x for x in segs if x["i"] == idx), segs[0])
    # кадры для обложки «вручную» (ChatGPT и т.п.): главный отрывок + ещё до 3 ярких моментов
    want = [s["i"]] + [int(x) for x in re.findall(r"\d+", extra or "") if int(x) != s["i"]]
    n = 0
    for k in want:
        sk = next((x for x in segs if x["i"] == k), None)
        im_k = best_frame(work, sk["src"], sk["dur"]) if sk else None
        if im_k is not None:
            n += 1
            im_k.save(work / f"frame_{n}.jpg", quality=95)
        if n >= 4:
            break
    first = work / "frame_1.jpg"
    if not first.exists():
        done(ok=False, err="нет кадра для обложки")
    best = (0, Image.open(first).convert("RGB"))
    im = best[1]
    TW, TH = 1280, 720
    # фон — то же изображение, размытое; по центру — кадр на всю высоту
    bgi = im.copy()
    sc = max(TW / bgi.width, TH / bgi.height)
    bgi = bgi.resize((int(bgi.width * sc) + 1, int(bgi.height * sc) + 1))
    bgi = bgi.crop(((bgi.width - TW) // 2, (bgi.height - TH) // 2, (bgi.width - TW) // 2 + TW,
                    (bgi.height - TH) // 2 + TH)).filter(ImageFilter.GaussianBlur(18))
    bgi = ImageEnhance.Brightness(bgi).enhance(0.6)
    fg = im.copy()
    if fg.width / fg.height < 1.3:
        ch = min(fg.height, int(fg.width / 1.0))
        top = int((fg.height - ch) * 0.35)
        fg = fg.crop((0, top, fg.width, top + ch))
        fg = fg.resize((int(TH * fg.width / fg.height), TH))
    else:
        sc = max(TW / fg.width, TH / fg.height)
        fg = fg.resize((int(fg.width * sc) + 1, int(fg.height * sc) + 1))
        fg = fg.crop(((fg.width - TW) // 2, (fg.height - TH) // 2, (fg.width - TW) // 2 + TW,
                      (fg.height - TH) // 2 + TH))
    fg = ImageEnhance.Contrast(ImageEnhance.Color(fg).enhance(1.25)).enhance(1.12)
    bgi.paste(fg, ((TW - fg.width) // 2, 0))
    canvas = bgi.convert("RGBA")
    shade = Image.new("RGBA", (TW, TH), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for y in range(TH // 2, TH):                # затемнение снизу под текст
        sd.line([(0, y), (TW, y)], fill=(0, 0, 0, int(200 * (y - TH / 2) / (TH / 2))))
    canvas = Image.alpha_composite(canvas, shade)
    d = ImageDraw.Draw(canvas)
    # текст: 1–2 строки капсом, первая жёлтая, вторая белая, толстая обводка
    words = re.sub(r"\s+", " ", text.upper()).strip().split(" ")
    size = 118
    while True:
        f = font(size)
        lines, cur = [], ""
        for w in words:
            nxt = (cur + " " + w).strip()
            if d.textlength(nxt, font=f) <= TW - 90:
                cur = nxt
            else:
                lines.append(cur)
                cur = w
        lines.append(cur)
        if len(lines) <= 2 or size <= 60:
            break
        size -= 8
    lines = lines[:2]
    y = TH - 40 - len(lines) * int(size * 1.08)
    for k, ln in enumerate(lines):
        x = (TW - d.textlength(ln, font=f)) / 2
        d.text((x, y), ln, font=f, fill=(255, 221, 0) if k == 0 else (255, 255, 255),
               stroke_width=max(6, size // 12), stroke_fill=(0, 0, 0))
        y += int(size * 1.08)
    # пометка «фан»
    bf = font(30)
    label = "ФАН-КАНАЛ · REHAB FAN LIVE"
    lw = d.textlength(label, font=bf)
    d.rounded_rectangle([24, 22, 24 + lw + 36, 22 + 50], radius=12, fill=(220, 20, 60))
    d.text((24 + 18, 28), label, font=bf, fill=(255, 255, 255))
    out = work / "thumb.jpg"
    canvas.convert("RGB").save(out, quality=90)
    done(ok=True, thumb=str(out), frames=n)


# ---------------------------------------------------------------- «вау»-перемонтаж готового ролика

ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-r", "30", "-g", "60", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-video_track_timescale", "15360"]
ASS_HEAD = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            "Style: Box,Arial Black,64,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,0,0,3,18,0,2,80,80,90,204\n"
            "Style: Big,Arial Black,96,&H00FFFFFF,&H00FFFFFF,&H00000000,&H90000000,-1,0,0,0,100,100,2,0,1,7,3,5,80,80,0,204\n"
            "Style: Small,Arial Black,54,&H0000D7FF,&H0000D7FF,&H00000000,&H90000000,-1,0,0,0,100,100,4,0,1,5,2,2,80,80,120,204\n"
            "Style: Chap,Arial Black,46,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,0,0,3,14,0,7,60,60,120,204\n"
            "\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")


def _esc(t: str) -> str:
    return re.sub(r"[{}\\]", "", re.sub(r"[^\w\s!?.,…:%«»\"'-]", "", t or "")).strip()


def remix(work: Path, plan_f: Path):
    """Тизер из ярких моментов (зум, белая вспышка, надписи) + карточка с названием + основной ролик
    со всплывающими названиями глав. Результат — video_v2.mp4 рядом."""
    plan = json.loads(plan_f.read_text(encoding="utf-8"))
    src = work / "video.mp4"
    parts = []
    # 1) тизер
    for k, m in enumerate(plan.get("teaser", [])[:6], 1):
        d = float(m.get("d", 4.5))
        ass = work / f"tz_{k}.ass"
        ass.write_text(ASS_HEAD + f"Dialogue: 0,0:00:00.15,0:00:{d - 0.1:05.2f},Box,,0,0,0,,"
                       "{\\fad(80,80)\\t(0,150,\\fscx110\\fscy110)\\t(150,300,\\fscx100\\fscy100)}"
                       f"{_esc(m.get('text', '')).upper()}\n", encoding="utf-8")
        out = work / f"tz_{k}.mp4"
        vf = (f"scale=w='trunc(1920*(1.0+0.10*t/{d})/2)*2':h=-2:eval=frame,crop=1920:1080,setsar=1,"
              f"eq=saturation=1.15:contrast=1.05,ass={ass.name},fade=t=in:st=0:d=0.15:color=white,"
              f"fade=t=out:st={d - 0.12:.2f}:d=0.12:color=white")
        r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{float(m['t']):.2f}", "-t", f"{d:.2f}",
                 "-i", str(src), "-vf", vf, "-af", f"afade=t=in:d=0.08,afade=t=out:st={d - 0.1:.2f}:d=0.1",
                 *ENC, out.name], cwd=work)
        if r.returncode == 0 and out.exists():
            parts.append(out.name)
        else:
            say(f"тизер {k}: {(r.stderr or '')[-200:]}")
    # 2) карточка с названием (размытый кадр + крупный текст + «смотри до конца»)
    card_t = float(plan.get("card_d", 2.6))
    ass = work / "card.ass"
    title = _esc(plan.get("card", "")).upper()
    ass.write_text(ASS_HEAD + f"Dialogue: 0,0:00:00.00,0:00:{card_t:05.2f},Big,,0,0,0,,"
                   "{\\fad(120,150)\\t(0,250,\\fscx106\\fscy106)\\t(250,450,\\fscx100\\fscy100)}"
                   f"{title}\n"
                   f"Dialogue: 0,0:00:00.40,0:00:{card_t:05.2f},Small,,0,0,0,,{{\\fad(150,150)}}СМОТРИ ДО КОНЦА\n",
                   encoding="utf-8")
    ct = float(plan.get("card_from", 60))
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{ct:.2f}", "-t", f"{card_t:.2f}", "-i", str(src),
             "-f", "lavfi", "-t", f"{card_t:.2f}", "-i", "anoisesrc=c=pink:a=0.35:r=48000",
             "-filter_complex",
             f"[0:v]boxblur=20:2,eq=brightness=-0.25,ass={ass.name},fade=t=in:st=0:d=0.12:color=white[v];"
             f"[1:a]highpass=f=500,lowpass=f=6000,volume='if(lt(t,0.6),0.9*(1-t/0.6),0)':eval=frame,"
             f"aformat=channel_layouts=stereo[a]",
             "-map", "[v]", "-map", "[a]", *ENC, "card.mp4"], cwd=work)
    if r.returncode == 0:
        parts.append("card.mp4")
    else:
        say("карточка: " + (r.stderr or "")[-200:])
    lead = 0.0
    for pn in parts:
        lead += probe(work / pn)["dur"]
    # 3) основной ролик: всплывающие названия глав
    ev = []
    for c in plan.get("chapters", []):
        t0 = float(c["t"])
        nm = _esc(c.get("name", ""))
        if not nm:
            continue
        ev.append(f"Dialogue: 0,{ts(t0 + 0.3)},{ts(t0 + 3.6)},Chap,,0,0,0,,"
                  "{\\move(-700,120,60,120,0,280)\\fad(0,250)}▶ " + nm)
    ass = work / "chap.ass"
    ass.write_text(ASS_HEAD.replace("Alignment, MarginL", "Alignment, MarginL") + "\n".join(ev) + "\n", encoding="utf-8")
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vf", f"ass={ass.name}",
             *ENC, "main_v2.mp4"], cwd=work, timeout=4 * 3600)
    if r.returncode != 0:
        done(ok=False, err="главы: " + (r.stderr or "")[-250:])
    parts.append("main_v2.mp4")
    (work / "list_v2.txt").write_text("".join(f"file '{p}'\n" for p in parts), encoding="utf-8")
    r = run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", "list_v2.txt",
             "-c", "copy", "-movflags", "+faststart", "video_v2.mp4"], cwd=work)
    if r.returncode != 0:
        done(ok=False, err="склейка v2: " + (r.stderr or "")[-250:])
    for pn in parts:
        (work / pn).unlink(missing_ok=True)
    for f in work.glob("tz_*.ass"):
        f.unlink(missing_ok=True)
    done(ok=True, video=str(work / "video_v2.mp4"), lead=round(lead, 2), total=round(probe(work / "video_v2.mp4")["dur"]))


if __name__ == "__main__":
    try:
        cmd = sys.argv[1]
        if cmd == "fetch":
            asyncio.run(fetch(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5]),
                              float(sys.argv[6]), Path(sys.argv[7])))
        elif cmd == "build":
            build(Path(sys.argv[2]), Path(sys.argv[3]))
        elif cmd == "remix":
            remix(Path(sys.argv[2]), Path(sys.argv[3]))
        elif cmd == "thumb":
            thumb(Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), sys.argv[5] if len(sys.argv) > 5 else "")
        else:
            done(ok=False, err="неизвестная команда")
    except SystemExit:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        done(ok=False, err=f"{type(e).__name__}: {str(e)[:250]}")
