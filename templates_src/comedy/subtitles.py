"""
Субтитры и текст в видео.

- распознаёт речь локально (faster-whisper, бесплатно, без интернет-сервисов; модель
  скачивается один раз при первом запуске);
- собирает крупные субтитры по 2–4 слова, как в TikTok/Reels;
- добавляет сверху текст-крючок (например, подпись поста из Telegram);
- маскирует мат в субтитрах, чтобы Instagram не резал охват;
- чистит подпись от рекламы: промокоды, «продолжение в закрытом канале» и т.п.
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("agent")

# ------------------------------------------------------------------ фильтр рекламы в подписи

# строки с такими словами в подпись Instagram и в текст на видео не попадают
AD_PATTERNS = [
    r"промо\s*код", r"промокод", r"\bпромо\b", r"\bкод\b", r"скидк", r"кэшб[еэ]к", r"бонус",
    r"реклам", r"спонсор", r"партн[её]р", r"\bерид\b", r"erid", r"\bинн\b",
    r"закрыт\w*\s+(тг|канал|чат|групп)", r"приват", r"\bvip\b", r"вип", r"18\s*\+",
    r"продолжени", r"полн\w+\s+(видео|верси|выпуск)", r"смотри\w*\s+(в|на)\s", r"целиком",
    r"подпис\w*", r"переход\w*", r"жми", r"ссылк", r"в\s+шапке", r"в\s+профил", r"в\s+био",
    r"\bбот\w*", r"\bтг\b", r"телеграм", r"telegram", r"t\.me", r"@\w{3,}", r"https?://", r"www\.",
    r"казино", r"ставк", r"\bбк\b", r"букмекер", r"слот", r"розыгрыш", r"конкурс", r"\bприз",
    r"депозит", r"фрибет", r"заработ", r"доход", r"₽|\bруб\b|\$|€", r"\d+\s*%",
    r"купи", r"заказ", r"доставк", r"оплат",
]
AD_RE = re.compile("|".join(AD_PATTERNS), re.I)
EMOJI_ONLY_RE = re.compile(r"^[\W_]+$")


def clean_caption(text: str) -> str:
    """Убирает из подписи строки с рекламой, промокодами, ссылками и призывами в закрытые каналы."""
    keep = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            keep.append("")
            continue
        if AD_RE.search(s):
            continue
        if DATE_ONLY_RE.match(strip_emoji(s).strip(" -—–•·.,")):
            continue  # строка-дата («1 сентября»)
        if EMOJI_ONLY_RE.match(s) and not re.search(r"#\w", s):
            continue  # строка из одних эмодзи-стрелочек и т.п.
        keep.append(s)
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()
    return out


def strip_emoji(text: str) -> str:
    """Эмодзи и спецсимволы шрифт на видео не нарисует — убираем их из надписей."""
    import unicodedata
    out = "".join(ch for ch in text if not (unicodedata.category(ch) in ("So", "Cs", "Co", "Cn")
                                             or 0xFE00 <= ord(ch) <= 0xFE0F or ord(ch) == 0x200D))
    return re.sub(r"\s{2,}", " ", out).strip()


DATE_ONLY_RE = re.compile(
    r"^(\d{1,2}\s*(январ|феврал|март|апрел|ма[йя]|июн|июл|август|сентябр|октябр|ноябр|декабр)\w*"
    r"(\s*\d{2,4})?|\d{1,2}[./-]\d{1,2}([./-]\d{2,4})?|(сегодня|вчера|день\s*\d+|\d+\s*день))$", re.I)


def hook_from_caption(text: str, max_len: int = 42) -> str:
    """Короткий текст-крючок для верха видео: первая содержательная строка подписи без хештегов."""
    for line in clean_caption(text).splitlines():
        s = strip_emoji(re.sub(r"#\w+", "", line)).strip(" -—–•·.,")
        s = re.sub(r"\s{2,}", " ", s)
        if DATE_ONLY_RE.match(s):
            continue  # «1 сентября», «01.09» — не крючок
        if len(re.sub(r"[\W_]", "", s)) >= 3:
            if len(s) > max_len:
                cut = s[:max_len].rsplit(" ", 1)[0]
                s = cut + "…"
            return s
    return ""


# ------------------------------------------------------------------ мат

SWEAR_ROOTS = [
    "хуй", "хуя", "хуе", "хуё", "хуи", "пизд", "ебат", "ебан", "ебал", "ебу", "ебё", "еба", "ёба", "ебл",
    "бля", "сука", "суки", "сучк", "мудак", "мудил", "гандон", "залуп", "пидор", "пидар", "шлюх", "уеб",
    "заеб", "наеб", "выеб", "поеб", "отъеб", "съеб", "доеб",
]
_SWEAR_RE = re.compile(r"\b\w*(" + "|".join(map(re.escape, SWEAR_ROOTS)) + r")\w*\b", re.I)


def censor(text: str) -> str:
    def mask(m):
        w = m.group(0)
        return w[0] + "*" * (len(w) - 2) + w[-1] if len(w) > 2 else w[0] + "*"
    return _SWEAR_RE.sub(mask, text)


# ------------------------------------------------------------------ распознавание речи

_model = None


def _ensure_faster_whisper() -> bool:
    try:
        import faster_whisper  # noqa: F401
        return True
    except ImportError:
        log.info("   ставлю распознавание речи (faster-whisper) — один раз, 1–3 минуты...")
        r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "faster-whisper"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            log.error("   не удалось поставить faster-whisper:\n" + r.stderr[-800:])
            return False
        try:
            import faster_whisper  # noqa: F401
            return True
        except ImportError:
            return False


MODEL_FILES = ["config.json", "model.bin", "tokenizer.json", "vocabulary.txt"]
MODEL_HOSTS = ["https://huggingface.co", "https://hf-mirror.com"]
MODELS_DIR = Path(__file__).resolve().parent / "data" / "models"


def download_model(model_name: str) -> Path:
    """Скачивает модель faster-whisper в data/models/<имя> сам: с докачкой, повторами и запасным зеркалом."""
    import time
    import requests
    target = MODELS_DIR / model_name
    target.mkdir(parents=True, exist_ok=True)
    repo = f"Systran/faster-whisper-{model_name}"
    dead_hosts: set[str] = set()
    for fname in MODEL_FILES:
        dst = target / fname
        if dst.exists() and dst.stat().st_size > 0:
            continue
        last_err = None
        for host in MODEL_HOSTS:
            if host in dead_hosts:
                continue
            url = f"{host}/{repo}/resolve/main/{fname}"
            for attempt in range(3):
                try:
                    part = dst.with_suffix(dst.suffix + ".part")
                    have = part.stat().st_size if part.exists() else 0
                    headers = {"Range": f"bytes={have}-"} if have else {}
                    with requests.get(url, headers=headers, stream=True, timeout=60) as r:
                        if r.status_code == 416:  # уже докачано
                            part.replace(dst); break
                        r.raise_for_status()
                        mode = "ab" if have and r.status_code == 206 else "wb"
                        total = int(r.headers.get("Content-Length", 0)) + (have if mode == "ab" else 0)
                        done = have if mode == "ab" else 0
                        shown = 0.0
                        with open(part, mode) as f:
                            for chunk in r.iter_content(1 << 20):
                                f.write(chunk); done += len(chunk)
                                if total > 20_000_000 and time.time() - shown > 3:
                                    shown = time.time()
                                    print(f"\r   модель {fname}: {done / 1048576:.0f} / {total / 1048576:.0f} МБ",
                                          end="", flush=True)
                        if total > 20_000_000:
                            print()
                    part.replace(dst)
                    break
                except Exception as e:
                    last_err = e
                    time.sleep(3 * (attempt + 1))
            if dst.exists():
                break
            dead_hosts.add(host)
            log.info(f"   {host} недоступен ({str(last_err)[:80]}), пробую другой источник...")
        if not dst.exists():
            raise RuntimeError(f"не удалось скачать модель распознавания ({last_err}). "
                               f"Можно скачать вручную: файлы {', '.join(MODEL_FILES)} со страницы "
                               f"huggingface.co/{repo} в папку {target}")
    return target


def load_audio(video: Path):
    """Звук из видео: моно 16 кГц float32 через ffmpeg (без PyAV — его новые версии ломают faster-whisper)."""
    import numpy as np
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
                        "-ar", "16000", "-f", "f32le", "-"], capture_output=True, creationflags=flags)
    if r.returncode != 0:
        log.error("   не удалось извлечь звук: " + r.stderr.decode("utf-8", "replace")[-300:])
        return None
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def transcribe(video: Path, model_name: str = "small", language: str = "ru") -> list[dict]:
    """Возвращает слова с таймкодами: [{'start', 'end', 'word'}]. Пусто — если речи нет."""
    global _model
    if not _ensure_faster_whisper():
        return []
    from faster_whisper import WhisperModel
    if _model is None:
        local = MODELS_DIR / model_name
        if not all((local / f).exists() for f in MODEL_FILES):
            log.info(f"   скачиваю модель распознавания «{model_name}» (один раз, ~0,5 ГБ)...")
            local = download_model(model_name)
        _model = WhisperModel(str(local), device="cpu", compute_type="int8")
    audio = load_audio(video)
    if audio is None or len(audio) < 16000 // 2:
        return []
    segments, _info = _model.transcribe(
        audio, language=language, vad_filter=True, word_timestamps=True,
        beam_size=5, condition_on_previous_text=False,
    )
    words = []
    for seg in segments:
        if seg.no_speech_prob is not None and seg.no_speech_prob > 0.75:
            continue
        for w in seg.words or []:
            t = w.word.strip()
            if t:
                words.append({"start": float(w.start), "end": float(w.end), "word": t})
    return words


def group_words(words: list[dict], max_words: int = 4, max_chars: int = 22, max_dur: float = 2.2) -> list[dict]:
    """Склеивает слова в короткие фразы для крупных субтитров."""
    cues, cur = [], []
    for w in words:
        if cur:
            text = " ".join(x["word"] for x in cur + [w])
            gap = w["start"] - cur[-1]["end"]
            if (len(cur) >= max_words or len(text) > max_chars or w["end"] - cur[0]["start"] > max_dur
                    or gap > 0.6 or re.search(r"[.!?…]$", cur[-1]["word"])):
                cues.append(cur); cur = []
        cur.append(w)
    if cur:
        cues.append(cur)
    out = []
    for i, c in enumerate(cues):
        start, end = c[0]["start"], c[-1]["end"]
        if i + 1 < len(cues):  # держим фразу на экране до следующей, если пауза короткая
            nxt = cues[i + 1][0]["start"]
            end = nxt if nxt - end < 0.5 else end + 0.25
        else:
            end += 0.3
        out.append({"start": start, "end": max(end, start + 0.4),
                    "text": " ".join(x["word"] for x in c).strip(" ,"),
                    "words": [{"t": x["word"].strip(), "start": x["start"], "end": x["end"]} for x in c
                              if x["word"].strip()]})
    return out


# ------------------------------------------------------------------ ASS-файл

def _ts(t: float) -> str:
    t = max(t, 0)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _esc(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _karaoke_lines(c: dict, uppercase: bool, do_censor: bool) -> list[str]:
    """Слова фразы появляются по одному в момент, когда их произносят; текущее слово — жёлтое.
    Ещё не сказанные слова уже стоят на месте, но прозрачные — строка не «прыгает»."""
    ws = []
    for w in c["words"]:
        t = strip_emoji(censor(w["t"]) if do_censor else w["t"]).strip()
        if t:
            ws.append((t.upper() if uppercase else t, w["start"]))
    if not ws:
        return []
    out = []
    for i, (_, st) in enumerate(ws):
        a = c["start"] if i == 0 else st
        b = ws[i + 1][1] if i + 1 < len(ws) else c["end"]
        if b - a < 0.02:
            continue
        parts = []
        for j, (t, _) in enumerate(ws):
            t = _esc(t)
            if j < i:
                parts.append(r"{\c&HFFFFFF&\alpha&H00&}" + t)
            elif j == i:
                parts.append(r"{\c&H00D7FF&\alpha&H00&}" + t)   # жёлтый (в ASS цвет пишется как BGR)
            else:
                parts.append(r"{\alpha&HFF&}" + t)
        pop = r"{\fad(60,0)\t(0,90,\fscx106\fscy106)\t(90,160,\fscx100\fscy100)}" if i == 0 else ""
        out.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Sub,,0,0,0,,{pop}" + " ".join(parts))
    return out


def write_ass(path: Path, cues: list[dict], hook: str, duration: float, *, uppercase: bool = True,
              do_censor: bool = True, sub_margin_v: int = 420, hook_margin_v: int = 250,
              hook_seconds: float = 0.0, watermark: str = "", karaoke: bool = True,
              cta: str = "", cta_seconds: float = 2.4) -> Path:
    """
    Субтитры внизу (над зоной кнопок Instagram), крючок вверху (ниже шапки).
    Размеры рассчитаны на кадр 1080x1920 и безопасные зоны Reels.
    hook_seconds = 0 — крючок висит весь ролик.
    """
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        # белый жирный текст с чёрной обводкой — читается на любом фоне
        f"Style: Sub,Arial,74,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,6,2,2,90,90,{sub_margin_v},204\n"
        # крючок: чёрный текст на жёлтой плашке
        f"Style: Hook,Arial,64,&H00000000,&H00000000,&H0000D7FF,&H0000D7FF,-1,0,0,0,100,100,0,0,3,18,0,8,80,80,{hook_margin_v},204\n"
        # призыв подписаться в конце ролика: белый текст на фирменной бирюзовой плашке
        "Style: Cta,Arial,58,&H00FFFFFF,&H00FFFFFF,&H008C800E,&H008C800E,-1,0,0,0,100,100,0,0,3,20,0,8,80,80,600,204\n"
        "Style: Mark,Arial,34,&H80FFFFFF,&H80FFFFFF,&H80000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,3,40,40,330,204\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines = []
    if hook:
        h = censor(hook) if do_censor else hook
        end = hook_seconds if hook_seconds > 0 else duration
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(end)},Hook,,0,0,0,,{_esc(h.upper() if uppercase else h)}")
    if cta and duration > 8:
        a = max(0.0, duration - cta_seconds)
        pop = r"{\fad(120,0)\t(0,120,\fscx108\fscy108)\t(120,220,\fscx100\fscy100)}"
        lines.append(f"Dialogue: 2,{_ts(a)},{_ts(duration)},Cta,,0,0,0,,{pop}{_esc(cta)}")
    if watermark:
        lines.append(f"Dialogue: 0,{_ts(0)},{_ts(duration)},Mark,,0,0,0,,{_esc(watermark)}")
    for c in cues:
        if karaoke and c.get("words"):
            lines += _karaoke_lines(c, uppercase, do_censor)
            continue
        t = strip_emoji(censor(c["text"]) if do_censor else c["text"])
        if uppercase:
            t = t.upper()
        # лёгкое «выпрыгивание» фразы
        anim = r"{\fad(60,40)\t(0,90,\fscx106\fscy106)\t(90,160,\fscx100\fscy100)}"
        lines.append(f"Dialogue: 0,{_ts(c['start'])},{_ts(c['end'])},Sub,,0,0,0,,{anim}{_esc(t)}")
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return path
