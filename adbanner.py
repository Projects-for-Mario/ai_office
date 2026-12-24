"""Баннеры и рекламные вставки цеха. Правила задаются словами («Доработать цех») или в «⚙ Настройки → Баннеры»,
а вставляет их сам офис через ffmpeg — сразу после монтажа, до проверки владельцем. ИИ этим не занимается, поэтому результат всегда одинаковый.

Два вида: insert — вставка между фрагментами (картинка или клип на весь экран, основное видео продолжается после неё);
overlay — баннер поверх видео (в углу, сверху, снизу). Чистая версия ролика лежит в orig/ — баннер можно убрать или заменить."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path

import studio_ws as W

IMG, VID = (".png", ".jpg", ".jpeg", ".webp"), (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".gif")
AT = ("middle", "every", "start", "end", "time")
POS = {"top": ("(W-w)/2", "H*0.07"), "bottom": ("(W-w)/2", "H*0.80-h"), "center": ("(W-w)/2", "(H-h)/2"), "tl": ("W*0.04", "H*0.07"),
       "tr": ("W*0.96-w", "H*0.07"), "bl": ("W*0.04", "H*0.80-h"), "br": ("W*0.96-w", "H*0.80-h"),
       "seam": ("(W-w)/2", "H*{seam}-h/2")}     # seam — подпись на стыке вебки и игры (где стык, пишет stream.py); нижние 18% кадра закрыты кнопками соцсетей
MAX = 8
BUSY: set[str] = set()


def folder(wid: str) -> Path:
    return W.ws_dir(wid) / "banners"


def _num(v, lo, hi, df):
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return df


def _seam(v) -> float:
    return _num(v, 0.05, 0.95, 0.3594)


def clean(lst, old=()) -> list[dict]:
    """Правила из формы или от ИИ — в безопасный вид. Файл и id берём только из уже сохранённых правил."""
    have, out = {x["id"]: x for x in old or ()}, []
    for x in (lst if isinstance(lst, list) else [])[:MAX]:
        if not isinstance(x, dict):
            continue
        was = have.pop(str(x.get("id") or ""), None) or {}
        g = lambda k, d=None: x[k] if x.get(k) is not None else was.get(k, d)      # noqa: E731
        r = {"id": was.get("id") or uuid.uuid4().hex[:6], "on": bool(g("on", True)), "name": str(g("name") or "Баннер").strip()[:60],
             "kind": g("kind") if g("kind") in ("insert", "overlay") else "insert", "at": g("at") if g("at") in AT else "middle",
             "count": int(_num(g("count"), 1, 10, 1)), "every": int(_num(g("every"), 8, 3600, 30)), "sec": round(_num(g("sec"), 0, 7200, 0), 1),
             "dur": round(_num(g("dur"), 0, 60, 0), 1), "pos": g("pos") if g("pos") in POS else "bottom", "size": int(_num(g("size"), 8, 100, 60)),
             "from": round(_num(g("from"), 0, 7200, 0), 1), "show": round(_num(g("show"), 0, 7200, 0), 1), "sound": bool(g("sound", True)),
             "text": re.sub(r"\s+", " ", str(g("text") or "")).strip()[:120], "file": was.get("file", "")}
        out.append(r)
    return out


def src(w: dict, r: dict) -> Path | None:
    """Файл баннера: загруженный владельцем или табличка, которую офис рисует из текста."""
    d = folder(w["id"])
    if r.get("file") and (d / r["file"]).is_file():
        return d / r["file"]
    if r.get("text"):
        dark = r.get("kind") == "overlay" and r.get("pos") == "seam"
        p = d / f"text_{r['id']}_{'d' if dark else ''}{abs(hash_(r['text'])):x}.png"
        if p.is_file() or _plate(r["text"], p, dark):
            return p
    return None


def hash_(t: str) -> int:
    import zlib
    return zlib.crc32(t.encode())


PLATE = r'''
import sys, os
from PIL import Image, ImageDraw, ImageFont
text, out = open(sys.argv[1], encoding="utf-8").read().strip(), sys.argv[2]
fp = next((p for p in (r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                       "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf") if os.path.exists(p)), None)
f = ImageFont.truetype(fp, 64) if fp else ImageFont.load_default(64)
lines, cur = [], ""
for word in text.split():
    t = (cur + " " + word).strip()
    if cur and f.getlength(t) > 860: lines.append(cur); cur = word
    else: cur = t
lines.append(cur)
w = int(max(f.getlength(x) for x in lines)) + 120; h = 84 * len(lines) + 76
im = Image.new("RGBA", (w, h), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
dark = len(sys.argv) > 3 and sys.argv[3] == "dark"          # подпись с ником: тёмная плашка с тонкой белой рамкой
a, b = ((18, 18, 24, 235), (255, 255, 255, 235)) if dark else ((255, 214, 10, 255), (20, 18, 30, 255))
d.rounded_rectangle((0, 0, w - 1, h - 1), h // 2 if dark and len(lines) == 1 else 40, fill=a, outline=b, width=5 if dark else 8)
for i, x in enumerate(lines): d.text((w / 2, 38 + 84 * i + 42), x, font=f, fill=b, anchor="mm")
im.save(out)
'''


def _plate(text: str, out: Path, dark: bool = False) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    tf, sf = out.with_suffix(".txt"), W.TOOLS / "plate.py"
    try:
        tf.write_text(text, encoding="utf-8")
        W.TOOLS.mkdir(parents=True, exist_ok=True)
        sf.write_text(PLATE, encoding="utf-8")
        subprocess.run([str(W.studio_py()), str(sf), str(tf), str(out), "dark" if dark else ""], capture_output=True, timeout=60, creationflags=W.NOWIN)
    except Exception as e:
        W.log(f"табличка баннера не нарисовалась: {e}")
    finally:
        tf.unlink(missing_ok=True)
    return out.is_file()


def active(w: dict) -> list[dict]:
    return [r for r in w.get("banners") or [] if r.get("on") and (r.get("text") or (r.get("file") and (folder(w["id"]) / r["file"]).is_file()))]


def where(r: dict) -> str:
    """Правило человеческими словами — для карточек и ответа архитектора."""
    if r["kind"] == "overlay":
        p = {"top": "сверху", "bottom": "снизу", "center": "по центру", "tl": "слева сверху", "tr": "справа сверху", "bl": "слева снизу", "br": "справа снизу",
             "seam": "на стыке вебки и игры"}[r["pos"]]
        t = "весь ролик" if not r["from"] and not r["show"] else f"с {r['from']:g}-й секунды" + (f" на {r['show']:g} с" if r["show"] else " и до конца")
        return f"поверх видео {p}, {t}"
    t = {"middle": "между фрагментами" if r["count"] == 1 else f"между фрагментами, вставок: {r['count']}", "every": f"между фрагментами примерно каждые {r['every']} с",
         "start": "в начале ролика", "end": "в конце ролика", "time": f"на {r['sec']:g}-й секунде"}[r["at"]]
    return "вставка " + t + (f", {r['dur']:g} с" if r["dur"] else "")


def view(w: dict) -> list[dict]:
    d = folder(w["id"])
    return [dict(r, where=where(r), has=bool(r.get("file") and (d / r["file"]).is_file()), video=Path(r.get("file") or "").suffix.lower() in VID) for r in w.get("banners") or []]


def prompt(w: dict, si: int) -> str:
    """Монтажёру: баннеры вставит офис. Ему — не рисовать их самому, а подсказать стыки фрагментов."""
    rs = active(w)
    if not rs or not W.stage_needs_video(w, si):
        return ""
    t = "\n# Баннеры и реклама\nБаннеры в готовое видео вставит сам офис после этого этапа: " + "; ".join(f"«{r['name']}» — {where(r)}" for r in rs) + \
        ".\nСам баннеры не рисуй, не вставляй и место под них не оставляй — final.mp4 должен быть без рекламы."
    if any(r["kind"] == "insert" and r["at"] in ("middle", "every") for r in rs):
        t += "\nОставь ad_points.json — секунды, где в готовом видео заканчивается один фрагмент (сцена, мысль) и начинается другой, речь в этот момент молчит: {\"final.mp4\": [12.4, 27.9], \"final_2.mp4\": [15.0]}."
    return t + "\n"


# ---------------------------------------------------------------- ffmpeg

def _ff(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=W.NOWIN)


def probe(f: Path) -> dict:
    d = json.loads(_ff(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height,avg_frame_rate,duration:stream_side_data=rotation:format=duration",
                        "-of", "json", str(f)], 60).stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v:
        raise ValueError(f"{f.name}: видео не открывается")
    a, _, b = str(v.get("avg_frame_rate") or "30/1").partition("/")
    fps = float(a) / float(b or 1) if float(b or 1) and float(a) else 30.0
    ww, hh = int(v["width"]), int(v["height"])
    if any(abs(int(float(s.get("rotation") or 0))) % 180 == 90 for s in v.get("side_data_list") or []):
        ww, hh = hh, ww
    return {"w": ww // 2 * 2, "h": hh // 2 * 2, "fps": min(60.0, fps), "dur": float((d.get("format") or {}).get("duration") or v.get("duration") or 0),
            "sound": any(s.get("codec_type") == "audio" for s in d.get("streams", []))}


def cuts(f: Path) -> tuple[list[float], list[tuple[float, float]]]:
    """Смены кадра и паузы в речи — чтобы не резать ролик на полуслове."""
    e = _ff(["ffmpeg", "-hide_banner", "-nostats", "-i", str(f), "-vf", "scale=240:-2,select='gt(scene,0.25)',showinfo", "-af", "silencedetect=n=-32dB:d=0.18",
             "-f", "null", "-"], 900).stderr or ""
    if "silence_" not in e and "pts_time" not in e:         # без звука -af не работает — только картинка
        e = _ff(["ffmpeg", "-hide_banner", "-nostats", "-i", str(f), "-vf", "scale=240:-2,select='gt(scene,0.25)',showinfo", "-an", "-f", "null", "-"], 900).stderr or ""
    st, en = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", e)], [float(x) for x in re.findall(r"silence_end: ([\d.]+)", e)]
    return [float(x) for x in re.findall(r"pts_time:([\d.]+)", e)], list(zip(st, en + [1e9] * (len(st) - len(en))))


def snap(t: float, dur: float, marks: list[float], scenes: list[float], quiet: list[tuple[float, float]], used: list[float]) -> float:
    """Ближайший удобный стык: отмеченный монтажёром → смена кадра в паузе → пауза → смена кадра → как просили."""
    win = max(4.0, dur * .15)
    calm = lambda x: any(a - .08 <= x <= b + .08 for a, b in quiet)       # noqa: E731
    c = [(abs(x - t) * .4, x) for x in marks] + [(abs(x - t) + (0 if calm(x) else 6), x) for x in scenes] + \
        [(abs((a + min(b, dur)) / 2 - t) + 2, (a + min(b, dur)) / 2) for a, b in quiet]
    ok = [(k, x) for k, x in c if abs(x - t) <= win * (2 if x in marks else 1) and 2 <= x <= dur - 2 and all(abs(x - u) > 4 for u in used)]
    return min(ok)[1] if ok else t


def points(r: dict, dur: float, marks, info, used: list[float]) -> list[float]:
    if r["at"] == "start":
        return [0.0]
    if r["at"] == "end":
        return [dur]
    if r["at"] == "time":
        return [r["sec"]] if 0 <= r["sec"] < dur else []
    n = int((dur - 3) // r["every"]) if r["at"] == "every" else r["count"]
    n = min(n, 10, int(dur // 8))                       # ролик короче 8 секунд не режем, и между вставками должно быть что смотреть
    want = [r["every"] * (i + 1) for i in range(n)] if r["at"] == "every" else [dur * (i + 1) / (n + 1) for i in range(n)]
    out = []
    for t in want:
        x = snap(t, dur, marks, *info(), used + out)
        if 1.5 <= x <= dur - 1.5 and all(abs(x - u) > 3 for u in used + out):
            out.append(x)
    return out


def render(w: dict, f: Path, out: Path, rules: list[dict], marks: list[float], seam: float = 0.3594) -> int:
    """Собирает ролик с баннерами. Возвращает, сколько баннеров получилось поставить (0 — ставить нечего, файл не создан)."""
    m = probe(f)
    dur, W_, H_, fps = m["dur"], m["w"], m["h"], f"{m['fps']:.4f}"
    cache: list = []

    def info():
        if not cache:
            cache.append(cuts(f))
        return cache[0]
    ins, used = [], []
    for r in [x for x in rules if x["kind"] == "insert"]:
        p = src(w, r)
        for t in points(r, dur, marks, info, used) if p else []:
            ins.append((t, len(ins), r, p))
            used.append(t)
    ins.sort(key=lambda x: x[:2])
    over = [(r, p) for r in rules if r["kind"] == "overlay" and r["from"] < dur and (p := src(w, r))]
    if not ins and not over:
        return 0
    args, flt, parts, k = [], [], [], 0

    def add(*a) -> int:
        nonlocal k
        args.extend(a)
        k += 1
        return k - 1
    norm = f"fps={fps},setsar=1,format=yuv420p,setpts=PTS-STARTPTS"
    aud = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    edges = [0.0] + [t for t, *_ in ins] + [dur]
    for i in range(len(edges) - 1):
        a, b = edges[i], edges[i + 1]
        if b - a > .05:                                 # кусок основного видео
            n, L = add("-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(f)), b - a
            flt.append(f"[{n}:v]scale={W_}:{H_},{norm}[m{i}_0]")
            last = f"m{i}_0"
            for j, (r, p) in enumerate(over):
                t0, t1 = max(r["from"], a), min(r["from"] + r["show"] if r["show"] else dur, b)
                if t1 - t0 < .05:
                    continue
                loop = ["-loop", "1", "-framerate", fps] if p.suffix.lower() in IMG else ["-ignore_loop", "0"] if p.suffix.lower() == ".gif" else ["-stream_loop", "-1"]
                o, (x, y) = add(*loop, "-t", f"{L:.3f}", "-i", str(p)), POS[r["pos"]]
                y = y.replace("{seam}", f"{seam:.4f}")
                bw = int(W_ * r["size"] / 100) // 2 * 2
                flt.append(f"[{o}:v]format=rgba,scale=w={bw}:h={int(H_ * .7)}:force_original_aspect_ratio=decrease,setsar=1[o{i}_{j}]")
                flt.append(f"[{last}][o{i}_{j}]overlay=x='{x}':y='{y}':eof_action=repeat:enable='between(t,{t0 - a:.3f},{t1 - a:.3f})'[m{i}_{j + 1}]")
                last = f"m{i}_{j + 1}"
            flt.append(f"[{last}]format=yuv420p[v{i}m]")
            if m["sound"]:
                flt.append(f"[{n}:a]{aud},asetpts=PTS-STARTPTS,afade=t=in:d=0.03,afade=t=out:st={max(0, L - .03):.3f}:d=0.03[a{i}m]")
            else:
                flt.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{L:.3f}[a{i}m]")
            parts.append(f"[v{i}m][a{i}m]")
        if i < len(ins):                                # баннер на весь экран: целиком, по краям — он же размытый
            _, _, r, p = ins[i]
            img = p.suffix.lower() in IMG
            bi = None if img else probe(p)
            L = (r["dur"] or 4.0) if img else min(r["dur"] or 1e9, bi["dur"] or r["dur"] or 4.0)
            n = add(*(["-loop", "1", "-framerate", fps] if img else []), "-t", f"{L:.3f}", "-i", str(p))
            flt.append(f"[{n}:v]format=rgba,split[b{i}a][b{i}b];[b{i}a]scale={W_}:{H_}:force_original_aspect_ratio=increase,crop={W_}:{H_},"
                       f"boxblur=30:2,eq=brightness=-0.12,format=yuv420p[b{i}c];[b{i}b]scale={W_}:{H_}:force_original_aspect_ratio=decrease[b{i}d];"
                       f"[b{i}c][b{i}d]overlay=(W-w)/2:(H-h)/2,{norm}[v{i}b]")
            if bi and bi["sound"] and r["sound"]:
                flt.append(f"[{n}:a]loudnorm=I=-16:TP=-1.5,{aud},asetpts=PTS-STARTPTS,apad,atrim=0:{L:.3f}[a{i}b]")
            else:
                flt.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{L:.3f}[a{i}b]")
            parts.append(f"[v{i}b][a{i}b]")
    flt.append("".join(parts) + f"concat=n={len(parts)}:v=1:a=1[v][a]")
    r_ = _ff(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args, "-filter_complex", ";".join(flt), "-map", "[v]", "-map", "[a]", "-r", fps,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
             int(300 + dur * 20))
    if r_.returncode != 0 or not out.is_file() or out.stat().st_size < 1000:
        out.unlink(missing_ok=True)
        raise ValueError(((r_.stderr or "").strip().splitlines() or ["ffmpeg не собрал видео"])[-1][:200])
    want = dur + sum((r["dur"] or 4.0) if p.suffix.lower() in IMG else min(r["dur"] or 1e9, probe(p)["dur"]) for _, _, r, p in ins)
    got = probe(out)["dur"]
    if abs(got - want) > 1.5:                           # потеряли кусок ролика — такое не публикуем
        out.unlink(missing_ok=True)
        raise ValueError(f"длина не сошлась: {got:.1f} вместо {want:.1f} с")
    return len(ins) + len(over)


# ---------------------------------------------------------------- ролик

def restore(w: dict, it: dict):
    """Перед новой работой над видео возвращаем версию без баннера: иначе он вставился бы дважды."""
    d = W.item_dir(w["id"], it["id"])
    fs = sorted((d / "orig").glob("final*.mp4")) if (d / "orig").is_dir() else []
    for f in fs:
        if (d / f.name).exists():
            os.replace(f, d / f.name)
        else:
            f.unlink(missing_ok=True)
    if fs:
        it.pop("ad", None)
        it["ad_wait"] = True


def apply(w: dict, it: dict) -> str:
    """Ставит баннеры во все готовые видео ролика. Возвращает строку для «Хода работы»; ролик не портится, даже если не вышло."""
    rules, d = active(w), W.item_dir(w["id"], it["id"])
    it.pop("ad_wait", None)
    if not rules or it.get("ad_off"):
        return ""
    restore(w, it)
    it.pop("ad_wait", None)
    try:
        pts = json.loads((d / "ad_points.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pts = {}
    try:
        seams = json.loads((d / "seam.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seams = {}
    n, tmp, done = 0, d / "banner_tmp.mp4", []
    try:
        for f in W.finals(w["id"], it["id"]):
            m = pts.get(f.name) if isinstance(pts, dict) else pts if f.name == "final.mp4" else []
            k = render(w, f, tmp, rules, [float(x) for x in m or [] if isinstance(x, (int, float))],
                       _seam(seams.get(f.name) if isinstance(seams, dict) else None))
            if k:
                (d / "orig").mkdir(exist_ok=True)
                os.replace(f, d / "orig" / f.name)
                os.replace(tmp, f)
                done.append(f.name)
                n += k
    except Exception as e:
        tmp.unlink(missing_ok=True)
        restore(w, it)
        it.pop("ad_wait", None)
        msg = str(e)[:200]
        it["ad"] = {"err": msg, "at": W.now()}
        W.log(f"{w['name']}: баннер не вставился — {msg}")
        W._notify(f"⚠️ {w['name']}: в «{it.get('title') or 'ролик'}» баннер не вставился ({msg[:100]}). Ролик остался без него.")
        return f"⚠️ Баннер не вставился: {msg}. Ролик остался без баннера."
    if not n:
        it["ad"] = {"n": 0, "at": W.now()}
        return "🏷 Ролик слишком короткий для вставки — баннера в нём нет."
    it["ad"] = {"n": n, "at": W.now(), "names": [r["name"] for r in rules]}
    return "🏷 Баннеры на месте: " + "; ".join(f"«{r['name']}» — {where(r)}" for r in rules) + "."


def item_act(wid: str, iid: str, what: str) -> str:
    """Кнопки в карточке ролика: поставить (заново) или убрать баннеры."""
    w, it, key = W.ws_get(wid), W.item_get(wid, iid), f"{wid}/{iid}"
    if not w or not it:
        return "Нет такого ролика"
    if it.get("status") == "working" or key in W.STATE["publishing"] or key in BUSY:
        return "Ролик сейчас занят — подожди, пока закончится работа"
    if not W.finals(wid, iid):
        return "Готового видео ещё нет"
    if (it.get("ad") or {}).get("n") and not any((W.item_dir(wid, iid) / "orig").glob("final*.mp4")):
        return "Версии без баннера уже нет — её убрала очистка после публикации. Повтори этап монтажа, если нужен другой баннер"
    if what == "off":
        with W.LOCK:
            it = W.item_get(wid, iid)
            restore(w, it)
            it.pop("ad_wait", None)
            it["ad_off"] = True
            W.wj(W.item_dir(wid, iid) / "item.json", it)
        return "Баннеры из этого ролика убраны"
    if not active(w):
        return "Сначала добавь баннер: «⚙ Настройки → Вид и звук → Баннеры и вставки»"
    BUSY.add(key)

    def go():
        try:
            cur = W.item_get(wid, iid)
            cur.pop("ad_off", None)
            apply(w, cur)

            def fn():
                x = W.item_get(wid, iid)
                for k in ("ad", "ad_wait", "ad_off"):
                    x.pop(k, None)
                    if k in cur:
                        x[k] = cur[k]
                W.wj(W.item_dir(wid, iid) / "item.json", x)
            with W.LOCK:
                fn()
        except Exception as e:
            W.log(f"баннеры: {e}")
        finally:
            BUSY.discard(key)
    threading.Thread(target=go, daemon=True).start()
    return "Ставлю баннеры — минута-две, потом обнови карточку"


# ---------------------------------------------------------------- настройки цеха

def save(wid: str, lst) -> str:
    with W.LOCK:
        w = W.ws_get(wid)
        if not w:
            return "Нет такого цеха"
        w["banners"] = clean(lst, w.get("banners"))
        W.ws_save(w)
    return "Сохранено"


def remove(wid: str, bid: str) -> str:
    with W.LOCK:
        w = W.ws_get(wid)
        r = next((x for x in (w or {}).get("banners") or [] if x["id"] == bid), None)
        if not r:
            return "Нет такого баннера"
        w["banners"] = [x for x in w["banners"] if x["id"] != bid]
        W.ws_save(w)
        if r.get("file"):
            (folder(wid) / Path(r["file"]).name).unlink(missing_ok=True)
    return "Баннер убран"


def upload_path(wid: str, bid: str, name: str) -> Path | None:
    w, ext = W.ws_get(wid), Path(name).suffix.lower()
    if not w or ext not in IMG + VID or not any(x["id"] == bid for x in w.get("banners") or []):
        return None
    folder(wid).mkdir(parents=True, exist_ok=True)
    return folder(wid) / f"up_{bid}_{uuid.uuid4().hex[:6]}{ext}"


def uploaded(wid: str, bid: str, f: Path) -> str:
    try:
        probe(f)
    except Exception:
        f.unlink(missing_ok=True)
        return "Файл не открывается — нужна картинка или видео"
    with W.LOCK:
        w = W.ws_get(wid)
        r = next(x for x in w["banners"] if x["id"] == bid)
        old, r["file"] = r.get("file"), f"{bid}_{uuid.uuid4().hex[:6]}{f.suffix}"
        os.replace(f, folder(wid) / r["file"])
        W.ws_save(w)
    if old:
        (folder(wid) / Path(old).name).unlink(missing_ok=True)
    return "Баннер загружен — встанет в каждый новый ролик этого цеха"


def test(wid: str) -> dict:
    """Пример: баннеры на последнем готовом ролике цеха, сам ролик не меняется."""
    w = W.ws_get(wid)
    if not w or not active(w):
        return {"msg": "Сначала загрузи картинку или видео баннера"}
    st = W.STATE.setdefault("adtest", {})
    if (st.get(wid) or {}).get("busy"):
        return {"msg": "Уже собираю пример"}
    for it in W.items(wid):
        d = W.item_dir(wid, it["id"])
        f = next((p for p in (d / "orig" / "final.mp4", d / "final.mp4") if p.is_file()), None)
        if f and it.get("status") != "working":
            break
    else:
        return {"msg": "В цехе ещё нет готового ролика — пример покажу после первого"}

    def go():
        try:
            folder(wid).mkdir(parents=True, exist_ok=True)
            t = folder(wid) / "tmp_test.mp4"
            n = render(w, f, t, active(w), [])
            if n:
                os.replace(t, folder(wid) / "test.mp4")
            st[wid] = {"ok": bool(n), "msg": f"Пример на ролике «{it.get('title') or 'ролик'}»" if n else "Этот ролик слишком короткий для вставки", "at": dt.datetime.now().timestamp()}
        except Exception as e:
            st[wid] = {"msg": f"Не получилось: {str(e)[:200]}"}
    st[wid] = {"busy": True, "msg": "Собираю пример — минута-две…"}
    threading.Thread(target=go, daemon=True).start()
    return st[wid]


def file(wid: str, name: str) -> Path | None:
    p = folder(wid) / Path(name).name
    return p if W.ws_get(wid) and p.is_file() and p.suffix.lower() in IMG + VID else None


def drop_unused(w: dict):
    """Файлы баннеров, которых больше нет в правилах (цех перестроили словами), — в сторону, а не в мусор."""
    d, keep = folder(w["id"]), {r.get("file") for r in w.get("banners") or []}
    for p in d.glob("*") if d.is_dir() else []:
        if re.match(r"[0-9a-f]{6}_[0-9a-f]{6}\.", p.name) and p.name not in keep:
            (d / "_old").mkdir(exist_ok=True)
            shutil.move(str(p), str(d / "_old" / p.name))
