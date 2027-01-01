"""
Агент юмористического канала: YouTube (Creative Commons) → Instagram Reels + Stories, TikTok — через Telegram.

  python comedy.py --login        первый вход в новый Instagram-аккаунт
  python comedy.py --find         только найти подходящие ролики и показать список
  python comedy.py --preview      смонтировать 2 ролика в data/ready без публикации
  python comedy.py                основной режим: искать, монтировать, публиковать по графику
  python comedy.py --status       что найдено, готово и опубликовано
  python comedy.py --analyze      анализ: что заходит (форматы, длина, время, авторы, топ/худшие)
  Свои ролики: кинь видео в папку «мои_ролики» — агент смонтирует (субтитры, «подпишись») и выложит первым.
  python comedy.py --ideas        идеи для съёмки: что заходит + тренды YouTube (data/ideas.txt)
  python comedy.py --compilation  собрать подборку «Топ-5» сейчас (выйдет вечером)
  python comedy.py --remake       удалить готовые (неопубликованные) ролики и смонтировать заново

Источник — только ролики YouTube со свободной лицензией Creative Commons (CC BY): их разрешено
использовать и изменять с указанием автора. Автор указывается в подписи и на видео.
Настройки и ключи — в settings.txt.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

import subtitles as st
import text_detect as td
import video_tools as vt

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
WORK, PREP, READY, TIKTOK = DATA / "work", DATA / "prepared", DATA / "ready", DATA / "tiktok"
LIB = DATA / "library"
OWN = BASE / "мои_ролики"            # сюда кидаешь свои снятые ролики — агент смонтирует и выложит первыми
OWN_DONE = OWN / "готово"   # копии опубликованных роликов — из них собираются подборки «Топ-5»
for d in (DATA, WORK, PREP, READY, TIKTOK, LIB, OWN, OWN_DONE):
    d.mkdir(parents=True, exist_ok=True)

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%d.%m %H:%M:%S",
                    handlers=[logging.StreamHandler(sys.stdout),
                              logging.FileHandler(DATA / "comedy.log", encoding="utf-8")])
log = logging.getLogger("agent")
for noisy in ("telethon", "instagrapi", "public_request", "private_request", "urllib3", "httpx", "yt_dlp"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

load_dotenv(BASE / "settings.txt", override=True)


def env(n, d=""):
    return (os.getenv(n, d) or "").strip()



IG_LOC_KEYS = ("москв", "moscow", "moskau")


def ig_location(cl):
    """Метка места для Instagram (IG_LOCATION, по умолчанию «Москва»; пусто — без метки). Ищем один раз и
    запоминаем в data/ig_location.json. Ошибка — публикуем без метки."""
    import json as _j
    q = (env("IG_LOCATION", "Москва") or "").strip()
    if not q:
        return None
    from instagrapi.types import Location
    f = DATA / "ig_location.json"
    try:
        d = _j.loads(f.read_text(encoding="utf-8"))
        if d.get("q") == q and d.get("loc"):
            return Location(**d["loc"])
    except Exception:
        pass
    try:
        keys = IG_LOC_KEYS if q.lower().startswith("москв") else (q.lower()[:5],)
        found = cl.fbsearch_places(q) or []
        loc = next((x for x in found if any(k in (x.name or "").lower() for k in keys)), None)
        if loc is None:
            near = cl.location_search(55.7558, 37.6173) or []
            loc = next((x for x in near if any(k in (x.name or "").lower() for k in keys)), None)
        if loc is None:
            return None
        f.write_text(_j.dumps({"q": q, "loc": (loc.model_dump() if hasattr(loc, "model_dump") else loc.dict())}, ensure_ascii=False, default=str), encoding="utf-8")
        return loc
    except Exception:
        return None

def env_int(n, d):
    try:
        return int(env(n, str(d)))
    except ValueError:
        return d


def env_bool(n, d):
    return env(n, "1" if d else "0").lower() in ("1", "true", "yes", "да", "on")


class C:
    yt_key = env("YT_API_KEY")
    ig_username = env("IG_USERNAME")
    ig_password = env("IG_PASSWORD")
    ig_sessionid = env("IG_SESSIONID")
    queries = [q.strip() for q in env("SEARCH_QUERIES", "приколы|смешно|скетч|пранк|юмор|смешные моменты|"
                                      "угар|ржака").split("|") if q.strip()]
    region = env("REGION", "RU")
    fresh_days = env_int("FRESH_DAYS", 30)
    min_views = env_int("MIN_VIEWS", 3000)
    min_sec, max_sec = env_int("MIN_SOURCE_SEC", 15), env_int("MAX_SOURCE_SEC", 180)  # Reels — до 3 минут
    find_every_h = env_int("FIND_EVERY_HOURS", 4)
    queries_per_run = env_int("QUERIES_PER_RUN", 12)   # сколько запросов за один поиск (квота YouTube — ~100 поисков в сутки)
    min_queue = env_int("MIN_QUEUE", 5)                # если исходников в очереди меньше — искать сразу, не ждать
    windows = env("PUBLISH_WINDOWS", "7:00-10:30,17:00-01:00")
    warmup_start, warmup_step, daily_max = env_int("WARMUP_START", 3), env_int("WARMUP_STEP", 1), env_int("DAILY_MAX", 10)
    gap_min, gap_max = env_int("GAP_MIN", 45), env_int("GAP_MAX", 75)
    prepare_ahead = env_int("PREPARE_AHEAD", 12)   # сколько готовых роликов держать в запасе
    clip_min, clip_max, clips_per_video = env_int("CLIP_MIN_SEC", 20), env_int("CLIP_MAX_SEC", 50), env_int("CLIPS_PER_VIDEO", 3)
    single_up_to = env_int("SINGLE_UP_TO_SEC", 60)  # карусель принимает видео до 60 сек
    hashtags = env("HASHTAGS", "#юмор #приколы #смешно")
    channel_name = env("CHANNEL_NAME", "")
    story_every = env_int("STORY_EVERY", 2)   # 0 = без историй, 1 = история к каждому ролику, 2 = к каждому второму
    pin_question = env_bool("PIN_QUESTION", True)
    tiktok_to_telegram = env_bool("TIKTOK_TO_TELEGRAM", True)
    tiktok_hashtags = env("TIKTOK_HASHTAGS", "#юмор #приколы #смешно #рекомендации")
    subs_model = env("SUBS_MODEL", "small")
    tg_api_id, tg_api_hash = env_int("TG_API_ID", 0), env("TG_API_HASH")
    check_deleted_min = env_int("CHECK_DELETED_MIN", 20)   # как часто проверять, не удалил ли ты ролик вручную
    block_channel_after = env_int("BLOCK_CHANNEL_AFTER", 2)  # после стольких удалённых роликов автора — его больше не брать
    stats_every_h = env_int("STATS_EVERY_HOURS", 12)   # как часто писать итог статистики в окно/лог
    comp_every_days = env_int("COMPILATION_EVERY_DAYS", 3)   # подборка «Топ-5» раз в N дней; 0 = выкл.
    comp_size = env_int("COMPILATION_SIZE", 5)
    comp_clip_max = env_int("COMPILATION_CLIP_MAX_SEC", 20)
    lib_days = env_int("LIBRARY_DAYS", 21)                 # сколько дней хранить копии опубликованных роликов
    ideas_every_days = env_int("IDEAS_EVERY_DAYS", 7)      # идеи для съёмки раз в N дней; 0 = выкл.
    pace_on = env_bool("PACE_BY_VIEWS", True)          # темп публикаций по просмотрам прошлого ролика
    pace_low = env_int("PACE_LOW_VIEWS", 10)           # меньше — подождать ещё
    pace_good = env_int("PACE_GOOD_VIEWS", 60)         # больше — сегодня можно на ролик больше
    pace_extend_min = env_int("PACE_EXTEND_MIN", 30)   # на сколько продлить паузу
    pace_max_ext = env_int("PACE_MAX_EXTENSIONS", 2)   # не больше стольких продлений подряд (потом всё равно публикуем)
    pace_max_bonus = env_int("PACE_MAX_BONUS", 3)      # не больше стольких дополнительных роликов в день
    end_cta = env_bool("END_CTA", True)   # «Подпишись» на последних секундах ролика
    carousel_every = env_int("CAROUSEL_EVERY", 0)      # каждый N-й пост (1 = каждый) — карусель «видео + картинка»; 0 = выкл.
    carousel_max_sec = env_int("CAROUSEL_MAX_SEC", 60)
    # чужие сериалы/мультфильмы/ТВ, перезалитые под «свободной» лицензией, — брать нельзя (страйки)
    block_words = [w.strip().lower() for w in env("BLOCK_WORDS", "").split("|") if w.strip()]
    skip_burned_subs = env_bool("SKIP_BURNED_SUBS", False)
    ad_channels = env("AD_CHANNELS", "Полезная Рыбалка,Kartina.TV").split(",")   # каналы, которые снимают рекламу
    # Instagram берёт только ролики, которые лучше всего зашли в TikTok (TikTok получает всё подряд — как тест)
    ig_from_tiktok = env_bool("IG_FROM_TIKTOK", False)
    clips_only = env_bool("CLIPS_ONLY", False)   # канал только из нарезок по ссылкам владельца: YouTube сам не ищем
    tt_min_age_h = env_int("TT_MIN_AGE_H", 12)        # сколько часов ролик должен провисеть в TikTok до оценки
    tt_min_views = env_int("TT_MIN_VIEWS", 0)         # минимум просмотров в TikTok (плюс выше медианы)
    tt_drop_days = env_int("TT_DROP_DAYS", 4)         # слабые в TikTok через столько дней убираем
    tt_keep_max = env_int("TT_KEEP_MAX", 80)
    # страховка: если из TikTok нет данных и в Instagram ничего не выходило столько часов — берём лучший по старой оценке
    tt_fallback_h = env_int("TT_FALLBACK_H", 3)          # сколько роликов максимум держим на диске в ожидании оценки  # 1 = ролики с вшитыми субтитрами вообще не брать
    # 1 = «через телефон»: агент только готовит ролики (без вшитых субтитров — их сделает Edits/Instagram),
    # а публикуешь ты: офис присылает ролики в Telegram-бота канала, ты ставишь их в очередь в Edits.
    phone_mode = env_bool("MANUAL_PUBLISH", False)
    # монтаж: remotion = студия Remotion (анимированные субтитры, знак канала, концовка с кнопкой), ffmpeg = как раньше
    renderer = env("RENDERER", "ffmpeg").lower()
    remotion_dir = env("REMOTION_DIR", r"F:\ai_office\remotion_studio")
    caption_style = env("CAPTION_STYLE", "pop")   # pop / karaoke / box



# Перезаливы чужого: сериалы, мультфильмы, фильмы, ТВ-шоу. Их «CC»-лицензия ненастоящая —
# права у студий, за такое прилетают страйки и бан аккаунта.
BLOCK_DEFAULT = [
    "симпсон", "simpson", "футурам", "futurama", "гриффин", "family guy", "южный парк", "south park",
    "рик и морти", "rick and morty", "губка боб", "spongebob", "шрек", "shrek", "смешарик", "маша и медведь",
    "мультфильм", "мультик", "мультсериал", "аниме", "anime", "сериал", "фильм", "кино", "kino", "movie",
    "серия", "сезон", "эпизод", "episode", "season", "трейлер", "озвучк", "дубляж", "переозвуч",
    "comedy club", "камеди клаб", "камеди", "тнт", "стс", "уральские пельмени", "наша раша", "интерны",
    "универ", "реальные пацаны", "сашатаня", "кухня", "воронины", "папины дочки", "ералаш", "6 кадров",
    "однажды в россии", "импровизация", "comedy баттл", "что было дальше", "контакты в телефоне",
    "квн", "kvn", "вечерний ургант", "ургант", "мистер бин", "mr bean", "minecraft", "майнкрафт",
    "gta", "roblox", "роблокс", "fortnite", "brawl stars", "standoff",
]


# Реклама казино и ставок: такие ролики не берём вообще (бан аккаунта, нарушение правил Instagram)
GAMBLING_RE = re.compile(
    r"казино|casino|букмекер|ставк[аиуое]|\bставлю\b|\bбет\b|\bbet\b|1\s?x\s?bet|1хбет|melbet|мелбет|"
    r"pin[\s-]?up|пин[\s-]?ап|vavada|вавада|azino|азино|joy\s?casino|mostbet|мостбет|\b1\s?win\b|1вин|"
    r"fonbet|фонбет|winline|винлайн|лига\s+ставок|olimp\s?bet|олимпбет|leonbet|леонбет|bet\s?boom|бетбум|"
    r"\bслот[ыа]?\b|игровы[ех] автомат|рулетк|джекпот|jackpot|фриспин|freespin|фрибет|freebet|промокод|"
    r"депозит|\bдеп\b|выигрыш[а-я]* в", re.I)


# Ролики, снятые как реклама товара/сервиса (например, «Полезная Рыбалка» с наборами приманок): не берём никуда
AD_RE = re.compile(
    r"ссылк[а-я]* в (?:описании|профиле|шапке|био)|переходи(?:те)? по ссылке|\bзакаж(?:и|ите)\b|заказать (?:можно|у нас|на)|"
    r"\bкупи(?:ть|те)? (?:можно|у нас|на|по ссылке)|скидк[а-я]*|промокод|артикул|wildberries|вайлдбер|\bwb\b|\bozon\b|"
    r"\bозон[еау]?\b|aliexpress|алиэкспресс|маркетплейс|наш(?:ем|ей)? магазин|интернет[- ]магазин|доставк[а-я]* по|"
    r"#реклама|\bреклама\b|\berid\b|спонсор|набор pro|приманк|воблер|колебалк|силиконов[а-я]* приманк|"
    r"на kartina|kartina\.tv|смотрите (?:на|в приложении)|в нашем приложении|оформи(?:те)? подписку", re.I)


def ad_reason(*texts) -> str:
    m = AD_RE.search(" ".join(t or "" for t in texts))
    return m.group(0) if m else ""


def gambling_reason(*texts) -> str:
    m = GAMBLING_RE.search(" ".join(t or "" for t in texts))
    return m.group(0) if m else ""


def blocked_reason(*texts) -> str:
    low = " ".join(t or "" for t in texts).lower()
    for w in BLOCK_DEFAULT + C.block_words:
        if w and w in low:
            return w
    g = gambling_reason(*texts)
    if g:
        return f"реклама казино/ставок ({g})"
    low_ch = [x.strip().lower() for x in C.ad_channels if x.strip()]
    if any(ch and ch in low for ch in low_ch):
        return "канал снимает рекламу"
    a = ad_reason(*texts)
    return f"рекламный ролик ({a})" if a else ""


INTROS = ["😂", "🤣", "😭😂", "💀", "🔥", "😅", "🙈", "👀"]
CTAS = ["Подпишись — каждый день новая ржака 😂", "Подписывайся, чтобы не пропустить угар 🔥",
        "Больше смешного — в профиле 👆", "Отправь другу, пусть тоже поржёт 😂",
        "Сохрани, чтобы пересмотреть 😅", "Ставь ❤️, если зашло"]

END_CTAS = ["ПОДПИШИСЬ\nТУТ КАЖДЫЙ ДЕНЬ РЖАКА", "ПОДПИШИСЬ — ЗАВТРА ЕЩЁ СМЕШНЕЕ",
            "ПОДПИШИСЬ НА ДОЗУ СМЕХА", "ЕЩЁ БОЛЬШЕ УГАРА В ПРОФИЛЕ"]

# вопросы подходят к любому смешному ролику — без «кто прав», которого может не быть в видео
QUESTIONS = ["Как тебе такое? 👇", "Узнал себя? 😂👇", "Оцени угар от 1 до 10 👇", "Было у тебя такое? 👇",
             "Отметь друга, который так же 😂", "Смешно или кринж? 👇", "Что бы ты ответил? 👇",
             "Пересмотрел больше одного раза? 😅👇"]

HASHTAG_POOL = ["#юмор", "#приколы", "#смешно", "#ржака", "#угар", "#смешноевидео", "#приколы2026", "#юмор2026",
                "#смех", "#рек", "#рекомендации", "#reels", "#funny", "#жиза", "#позитив", "#настроение"]


def pick_quote(words: list[dict]) -> str:
    """Самая «цитатная» фраза из речи в ролике: законченное предложение на 3–12 слов,
    с ! или ? и поближе к концу (там обычно панчлайн)."""
    sents, cur = [], []
    for w in words:
        t = w["word"].strip()
        if not t:
            continue
        cur.append(t)
        if re.search(r"[.!?…]$", t):
            sents.append(" ".join(cur)); cur = []
    if cur:
        sents.append(" ".join(cur))
    best, best_score = "", -1.0
    for i, snt in enumerate(sents):
        n = len(snt.split())
        if not 3 <= n <= 12:
            continue
        score = (2 if re.search(r"[!?]$", snt) else 0) + i / max(1, len(sents)) + (1 if 4 <= n <= 9 else 0)
        if score > best_score:
            best, best_score = snt, score
    best = st.strip_emoji(best).strip(" .…")
    if st.censor(best) != best:   # мат в первой строке подписи — риск, что Instagram урежет показы
        return ""
    return best[:1].upper() + best[1:] if best else ""


def source_tags(title: str) -> list[str]:
    """Хэштеги автора из названия на YouTube (#петренто, #реакция), без мусора вроде #shorts."""
    junk = {"#shorts", "#short", "#youtube", "#ютуб", "#tiktok", "#тикток", "#reels", "#рекомендации", "#рек"}
    out = []
    for t in re.findall(r"#[\wа-яё]+", title.lower()):
        if t not in junk and t not in out and len(t) > 3:
            out.append(t)
    return out[:3]


def build_caption(src_row, words: list[dict], own: bool = False):
    """Подпись под постом: заголовок или цитата из ролика, вопрос, призыв, автор, хэштеги."""
    title = clean_title(src_row["title"], 120)
    ch = (src_row["channel"] or "").lower()
    weak = len(title.split()) < 3 or title.lower() in ch or ch in title.lower()
    quote = pick_quote(words) if words else ""
    lines = []
    if weak and quote:
        lines.append(f"{random.choice(INTROS)} «{quote}»")
    elif weak:
        lines.append(random.choice(["Досмотри до конца 😂", "Это надо видеть 😂", "Жиза 😅", "Без комментариев 😂",
                                    "Ну вы поняли 😅", "Я не могу 😭😂"]))
    else:
        lines.append(f"{random.choice(INTROS)} {title}")
        if quote and quote.lower() not in title.lower():
            lines.append(f"«{quote}»")
    q = random.choice(QUESTIONS)
    tags = ["#смехотерапия"] + source_tags(src_row["title"])
    tags += [t for t in C.hashtags.split() if t not in tags]
    tags += [t for t in random.sample(HASHTAG_POOL, len(HASHTAG_POOL)) if t not in tags][: max(0, 10 - len(tags))]
    credit = [] if own else [f"🎬 Автор: {src_row['channel']}"]
    caption = "\n\n".join(lines + [q, random.choice(CTAS)] + credit + [" ".join(tags[:10])])
    tt_first = f"«{quote}» 😂" if weak and quote else f"{title} 😂"
    tt_tags = list(dict.fromkeys(C.tiktok_hashtags.split() + source_tags(src_row["title"]) + ["#смехотерапия"]))
    tt = f"{tt_first}\n\n" + ("" if own else f"🎬 {src_row['channel']}\n") + " ".join(tt_tags)
    return caption, q, tt

# ---------------------------------------------------------------- база

db = sqlite3.connect(DATA / "state.db", check_same_thread=False, timeout=30)
db.row_factory = sqlite3.Row
db.execute("PRAGMA busy_timeout=30000")   # ждём блокировку, а не падаем с «database is locked»
try:
    db.execute("PRAGMA journal_mode=WAL")  # читатели и писатели не блокируют друг друга (офис и агент)
    db.execute("PRAGMA synchronous=NORMAL")
except Exception:
    pass
db.executescript("""
CREATE TABLE IF NOT EXISTS sources (
    yt_id TEXT PRIMARY KEY, title TEXT, channel TEXT, channel_id TEXT, published TEXT,
    duration REAL, views INTEGER, likes INTEGER, score REAL, license TEXT,
    status TEXT DEFAULT 'new',      -- new / used / failed / skipped
    found_at TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS clips (
    id INTEGER PRIMARY KEY AUTOINCREMENT, yt_id TEXT, part TEXT, file TEXT, thumb TEXT, caption TEXT,
    comment TEXT, tiktok_caption TEXT, dur REAL, score REAL,
    status TEXT DEFAULT 'ready',    -- ready / published / failed
    created_at TEXT, published_at TEXT, ig_code TEXT, ig_pk TEXT, story INTEGER DEFAULT 0, note TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS ig_stats (
    code TEXT PRIMARY KEY, pk TEXT, taken_at TEXT, kind TEXT, plays INTEGER, likes INTEGER,
    comments INTEGER, updated_at TEXT
);
""")


for _col in ("tt_posted_at TEXT", "tt_views INTEGER"):   # их заполняет ИИ-офис: когда ролик вышел в TikTok и сколько набрал
    try:
        db.execute(f"ALTER TABLE clips ADD COLUMN {_col}"); db.commit()
    except sqlite3.OperationalError:
        pass


def tt_threshold() -> int:
    """Порог «хорошо зашёл в TikTok»: выше слабейших 40% роликов, которые за неделю успели провисеть в TikTok
    TT_MIN_AGE_H часов (свежие и ещё не вышедшие не считаем — у них просмотров пока нет)."""
    now = dt.datetime.now()
    since = (now - dt.timedelta(days=7)).isoformat(timespec="minutes")
    ripe = (now - dt.timedelta(hours=C.tt_min_age_h)).isoformat(timespec="minutes")
    only = " AND note LIKE 'campclip:%'" if C.clips_only else ""
    vals = sorted(r[0] for r in db.execute("SELECT tt_views FROM clips WHERE tt_views IS NOT NULL AND tt_posted_at>=? "
                                           "AND tt_posted_at<=?" + only, (since, ripe)))
    cut = vals[int(len(vals) * 0.4)] if vals else 0
    return max(C.tt_min_views, cut)


def _part(c):
    """('3', '4') для части серии '3/4', иначе (0, 0)."""
    m = re.match(r"\s*(\d+)\s*/\s*(\d+)", c["part"] or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def pick_clip_only():
    """Режим «только нарезки»: в Instagram идут нарезки, лучше всего набравшие в TikTok. Части одной серии — строго
    по порядку: начатую серию сначала доводим до конца, а новую начинаем только с первой части."""
    rows = db.execute("SELECT * FROM clips WHERE note LIKE 'campclip:%' AND status IN ('ready','published') ORDER BY id").fetchall()
    series = {}
    for c in rows:
        if _part(c)[0]:
            series.setdefault(c["yt_id"], []).append(c)
    for parts in series.values():                       # начатая серия — следующая часть без ожидания просмотров
        parts.sort(key=lambda c: _part(c)[0])
        pub = [c for c in parts if c["status"] == "published"]
        nxt = next((c for c in parts if c["status"] == "ready"), None)
        if pub and nxt and all(_part(c)[0] < _part(nxt)[0] for c in pub) and len(pub) == _part(nxt)[0] - 1:
            return nxt
    ripe = (dt.datetime.now() - dt.timedelta(hours=C.tt_min_age_h)).isoformat(timespec="minutes")
    ok = [c for c in rows if c["status"] == "ready" and _part(c)[0] in (0, 1)]     # одиночные и первые части
    hit = [c for c in ok if c["tt_views"] is not None and (c["tt_posted_at"] or "9") <= ripe and c["tt_views"] >= tt_threshold()]
    if hit:
        return max(hit, key=lambda c: (c["tt_views"], -c["id"]))
    last = db.execute("SELECT MAX(published_at) FROM clips WHERE status='published'").fetchone()[0]
    idle_h = (dt.datetime.now() - dt.datetime.fromisoformat(last)).total_seconds() / 3600 if last else 99
    if idle_h < C.tt_fallback_h or not ok:
        return None
    fb = max(ok, key=lambda c: (c["tt_views"] if c["tt_views"] is not None else -1, -c["id"]))
    log.info(f"   просмотров из TikTok пока нет, а в Instagram пусто уже {idle_h:.0f} ч — беру нарезку [{fb['id']}]")
    return fb


def pick_for_instagram(evening: bool):
    """Что выложить в Instagram. Обычный режим — лучший по оценке; режим «из TikTok» — лучший по просмотрам в TikTok."""
    if C.clips_only:
        return pick_clip_only()
    extra = "" if evening else " AND IFNULL(note,'')<>'compilation'"
    if not C.ig_from_tiktok:
        return db.execute("SELECT * FROM clips WHERE status='ready'" + extra + " ORDER BY score DESC, id LIMIT 1").fetchone()
    ripe = (dt.datetime.now() - dt.timedelta(hours=C.tt_min_age_h)).isoformat(timespec="minutes")
    hit = db.execute("SELECT * FROM clips WHERE status='ready' AND tt_views IS NOT NULL AND tt_posted_at<=? "
                     "AND tt_views>=?" + extra + " ORDER BY tt_views DESC, id LIMIT 1", (ripe, tt_threshold())).fetchone()
    if hit:
        return hit
    last = db.execute("SELECT MAX(published_at) FROM clips WHERE status='published'").fetchone()[0]
    idle_h = (dt.datetime.now() - dt.datetime.fromisoformat(last)).total_seconds() / 3600 if last else 99
    if idle_h < C.tt_fallback_h:
        return None
    # данных из TikTok пока нет (или все ещё «свежие») — Instagram не простаивает: сначала уже побывавшие в TikTok
    # с просмотрами, потом лучшие по оценке
    fb = db.execute("SELECT * FROM clips WHERE status='ready'" + extra +
                    " ORDER BY IFNULL(tt_views,-1) DESC, score DESC, id LIMIT 1").fetchone()
    if fb:
        log.info(f"   из TikTok пока нет данных, а в Instagram пусто уже {idle_h:.0f} ч — беру лучший готовый [{fb['id']}]")
    return fb


def ready_for_stock() -> int:
    """Сколько роликов ещё ждут TikTok (в режиме «из TikTok» уже выложенные в TikTok не считаем — нужны новые)."""
    if C.ig_from_tiktok:
        return db.execute("SELECT COUNT(*) FROM clips WHERE status='ready' AND tt_posted_at IS NULL").fetchone()[0]
    return db.execute("SELECT COUNT(*) FROM clips WHERE status='ready'").fetchone()[0]


def drop_weak_tiktok() -> int:
    """Ролики, которые за TT_DROP_DAYS дней в TikTok так и не набрали порог, в Instagram не пойдут — убираем с диска."""
    if not C.ig_from_tiktok or C.clips_only:     # в режиме нарезок файлами распоряжается офис
        return 0
    old = (dt.datetime.now() - dt.timedelta(days=C.tt_drop_days)).isoformat(timespec="minutes")
    thr = tt_threshold()
    rows = db.execute("SELECT * FROM clips WHERE status='ready' AND tt_posted_at IS NOT NULL AND tt_posted_at<=? "
                      "AND IFNULL(tt_views,0)<?", (old, thr)).fetchall()
    waiting = db.execute("SELECT * FROM clips WHERE status='ready' AND tt_posted_at IS NOT NULL "
                         "ORDER BY IFNULL(tt_views,-1) ASC, id").fetchall()
    if len(waiting) > C.tt_keep_max:          # место на диске: лишние — самые слабые
        rows = list(rows) + list(waiting[:len(waiting) - C.tt_keep_max])
    n = 0
    for c in {r["id"]: r for r in rows}.values():
        db.execute("UPDATE clips SET status='rejected', note=? WHERE id=?",
                   (f"слабо в TikTok: {c['tt_views'] or 0} просм.", c["id"]))
        for x in (c["file"], c["thumb"], str(Path(c["file"]).with_suffix(".txt"))):
            if x:
                Path(x).unlink(missing_ok=True)
        n += 1
    db.commit()
    if n:
        log.info(f"   TikTok: {n} слабых ролик(ов) в Instagram не пойдут — убрал (порог {thr} просм.)")
    return n


def meta_get(k):
    r = db.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
    return r["value"] if r else None


def meta_set(k, v):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v))); db.commit()


# ---------------------------------------------------------------- поиск на YouTube

def iso_dur(s: str) -> float:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return 0
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def yt(path: str, **params) -> dict:
    import requests
    params["key"] = C.yt_key
    r = requests.get(f"https://www.googleapis.com/youtube/v3/{path}", params=params, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"YouTube API {r.status_code}: {r.text[:300]}")
    return r.json()


def find_videos() -> int:
    """Ищет свежие русскоязычные смешные ролики с лицензией CC BY и сортирует по скорости набора просмотров."""
    if not C.yt_key:
        log.error("Нет ключа YouTube (YT_API_KEY в settings.txt) — см. инструкцию в начале файла.")
        return 0
    after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=C.fresh_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = []
    # каждый раз берём другой набор запросов и меняем сортировку — так находим больше разного
    pool = C.queries[:]
    random.shuffle(pool)
    plan = []
    for q in pool[: C.queries_per_run]:
        plan.append((q, random.choice(["viewCount", "viewCount", "relevance", "date"])))
    for q, order in plan:
        for dur in ("short",):  # до 4 минут: длиннее 3 минут мы всё равно не берём
            try:
                res = yt("search", part="id", type="video", videoLicense="creativeCommon", q=q,
                         relevanceLanguage="ru", regionCode=C.region, order=order, publishedAfter=after,
                         videoDuration=dur, maxResults=50, safeSearch="moderate")
            except Exception as e:
                log.error(f"Поиск «{q}»: {e}")
                if "quota" in str(e).lower():
                    return 0
                continue
            ids += [it["id"]["videoId"] for it in res.get("items", []) if it.get("id", {}).get("videoId")]
    ids = [i for i in dict.fromkeys(ids) if not db.execute("SELECT 1 FROM sources WHERE yt_id=?", (i,)).fetchone()]
    added = 0
    for i in range(0, len(ids), 50):
        res = yt("videos", part="snippet,contentDetails,statistics,status", id=",".join(ids[i:i + 50]))
        for v in res.get("items", []):
            sn, stt, cd, stat = v["snippet"], v.get("statistics", {}), v["contentDetails"], v.get("status", {})
            dur = iso_dur(cd.get("duration"))
            views = int(stt.get("viewCount", 0))
            title = sn.get("title", "")
            if meta_get(f"block_ch:{sn.get('channelId', '')}"):
                continue
            if blocked_reason(title, sn.get("channelTitle", ""), sn.get("description", "")[:600],
                              " ".join(sn.get("tags", []) or [])):
                continue
            ok = (stat.get("license") == "creativeCommon" and not stat.get("madeForKids")
                  and C.min_sec <= dur <= C.max_sec and views >= C.min_views
                  and re.search(r"[а-яё]", title.lower()) and sn.get("categoryId") != "10")
            if not ok:
                continue
            pub = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
            hours = max(1.0, (dt.datetime.now(dt.timezone.utc) - pub).total_seconds() / 3600)
            score = views / hours ** 0.8  # скорость набора просмотров
            db.execute("INSERT OR IGNORE INTO sources(yt_id,title,channel,channel_id,published,duration,views,likes,"
                       "score,license,found_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (v["id"], title, sn.get("channelTitle", ""), sn.get("channelId", ""), sn["publishedAt"], dur,
                        views, int(stt.get("likeCount", 0)), score, stat.get("license"),
                        dt.datetime.now().isoformat(timespec="seconds")))
            added += 1
    db.commit()
    total = db.execute("SELECT COUNT(*) FROM sources WHERE status='new'").fetchone()[0]
    log.info(f"Поиск на YouTube: новых подходящих роликов {added}, всего в очереди {total}.")
    return added


# ---------------------------------------------------------------- скачивание и монтаж

def ensure_ytdlp():
    try:
        import yt_dlp  # noqa
    except ImportError:
        log.info("Ставлю yt-dlp (скачивание с YouTube), один раз...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "yt-dlp"], check=True)


def download_yt(yt_id: str) -> Path:
    ensure_ytdlp()
    import yt_dlp
    out = WORK / f"yt_{yt_id}.mp4"
    if out.exists():
        return out
    opts = {"format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/b",
            "merge_output_format": "mp4", "outtmpl": str(WORK / f"yt_{yt_id}.%(ext)s"),
            "quiet": True, "no_warnings": True, "noprogress": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([f"https://www.youtube.com/watch?v={yt_id}"])
    if not out.exists():
        cand = sorted(WORK.glob(f"yt_{yt_id}.*"))
        if not cand:
            raise RuntimeError("видео не скачалось")
        cand[0].replace(out)
    return out


def clean_title(t: str, max_len: int = 40) -> str:
    t = re.sub(r"#\S+", "", t)
    t = re.sub(r"\(.*?\)|\[.*?\]|\|.*$", "", t)
    t = st.strip_emoji(t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -—–:.,!")
    if len(t) > max_len:
        t = t[:max_len].rsplit(" ", 1)[0] + "…"
    return t


def pick_clips(words: list[dict], total: float) -> list[tuple[float, float]]:
    """Ролик всегда целиком, без деления на части — чтобы досматривали, а не ждали продолжения.
    Срезаем только тишину в самом начале (если речь начинается позже 1,5 сек)."""
    start = max(0.0, words[0]["start"] - 0.3) if words and words[0]["start"] > 1.5 else 0.0
    return [(start, total)]


_RS = {"mod": None, "said": False}


def _rs():
    """Студия Remotion, если включена (RENDERER=remotion) и установлена. Иначе None — монтаж через ffmpeg."""
    if C.renderer != "remotion":
        return None
    if _RS["mod"] is None:
        p = Path(C.remotion_dir) / "rstudio.py"
        if p.exists():
            sys.path.insert(0, str(p.parent))
            try:
                import rstudio
                _RS["mod"] = rstudio
            except Exception as e:
                log.info(f"   Remotion не загрузился ({e}) — монтирую через ffmpeg")
    m = _RS["mod"]
    if m is not None and m.ready():
        return m
    if not _RS["said"]:
        _RS["said"] = True
        log.info("   Remotion ещё не установлен (ИИ-офис → Видеостудия → «Установить Remotion») — монтирую через ffmpeg")
    return None


def _rs_reel(rs, src: Path, out: Path, info: dict, start: float, dur: float, words_rel: list, hook: str,
             own_subs: bool) -> bool:
    """Монтаж одного ролика в Remotion. False — не получилось (тогда монтируем через ffmpeg)."""
    props = {"video": "@video", "srcW": int(info.get("width") or 1080), "srcH": int(info.get("height") or 1920),
             "trimBefore": round(start, 3), "durationSec": round(dur, 3),
             "words": [] if own_subs else rs.words_ms(words_rel, 0, dur),
             "hook": hook or "", "captions": C.caption_style if not own_subs else "none",
             "brand": rs.brand("comedy", name=C.channel_name), "intro": True,
             "outro": bool(C.end_cta), "outroSec": 2.6, "outroText": ""}
    try:
        rs.render("Reel", props, {"video": src}, out, log=log.info)
        return True
    except Exception as e:
        log.info(f"   Remotion не смонтировал ({str(e)[:160]}) — монтирую через ffmpeg")
        return False


def prepare(src_row) -> int:
    yt_id = src_row["yt_id"]
    log.info(f"— готовлю: «{src_row['title'][:60]}» ({src_row['channel']}, {src_row['views']} просм., "
             f"{src_row['duration']:.0f} сек)")
    try:
        src = download_yt(yt_id)
    except Exception as e:
        db.execute("UPDATE sources SET status='failed', note=? WHERE yt_id=?", (str(e)[:200], yt_id)); db.commit()
        log.error(f"   не скачалось: {e}")
        return 0
    info = vt.probe(src)
    dur = info["duration"]
    if dur > C.max_sec:
        db.execute("UPDATE sources SET status='skipped', note='длиннее лимита Reels' WHERE yt_id=?", (yt_id,)); db.commit()
        src.unlink(missing_ok=True)
        log.info(f"   длиннее {C.max_sec} сек — пропускаю (резать на части не будем)")
        return 0
    try:
        seen = td.analyze_video(src, dur)
    except Exception as e:
        log.warning(f"   проверка текста в кадре не удалась ({e})")
        seen = {"subs": False, "title": False, "text_frac": 0}
    if seen["subs"]:
        log.info(f"   в видео уже есть свои субтитры ({int(seen['text_frac'] * 100)}% кадров) — свои не накладываю")
        if C.skip_burned_subs:
            db.execute("UPDATE sources SET status='skipped', note='вшитые субтитры' WHERE yt_id=?", (yt_id,)); db.commit()
            src.unlink(missing_ok=True)
            return 0
    if seen["title"]:
        log.info("   сверху уже есть чужой заголовок — свой не ставлю")
    try:
        words = st.transcribe(src, C.subs_model)
    except Exception as e:
        log.error(f"   распознавание речи не удалось ({e}) — без субтитров")
        words = []
    speech = " ".join(w["word"] for w in words)
    said = gambling_reason(speech) or ad_reason(speech) or ad_reason(src_row["title"], src_row["channel"])
    if said:   # в самом ролике рекламируют казино/товар/сервис — не берём ни в TikTok, ни в Instagram
        log.info(f"   это реклама («{said}») — пропускаю ролик")
        db.execute("UPDATE sources SET status='skipped', note=? WHERE yt_id=?", (f"реклама: {said}", yt_id))
        db.commit()
        src.unlink(missing_ok=True)
        return 0
    clips = pick_clips(words, dur)
    hook_base = clean_title(src_row["title"])
    # Вертикальное видео занимает весь кадр — плашка сверху закроет часть картинки, поэтому не ставим.
    # У горизонтального видео сверху пустая размытая полоса — там плашка ничего не перекрывает.
    vertical = info.get("height", 0) > info.get("width", 1) * 1.1
    weak = (len(hook_base.split()) < 2 or hook_base.lower().strip("… ") in src_row["channel"].lower()
            or src_row["channel"].lower() in hook_base.lower())
    no_hook = seen["title"] or vertical or weak
    if vertical and not seen["title"]:
        log.info("   вертикальное видео — плашку с заголовком не ставлю, чтобы не закрывать картинку")
    credit = f"© {src_row['channel']}"
    made = 0
    for n, (a, b) in enumerate(clips, 1):
        part = f"{n}/{len(clips)}" if len(clips) > 1 else ""
        hook = "" if no_hook else hook_base + (f" · {part}" if part else "")
        seg = [dict(w, start=w["start"] - a, end=w["end"] - a) for w in words if a - 0.05 <= w["start"] and w["end"] <= b + 0.05]
        cues = [] if (seen["subs"] or C.phone_mode) else st.group_words(seg)
        out = PREP / f"c_{yt_id}_{n}.mp4"
        rs = _rs()
        if not (rs and _rs_reel(rs, src, out, info, a, b - a, seg, hook, bool(seen["subs"] or C.phone_mode))):
            ass = st.write_ass(WORK / f"sub_{yt_id}_{n}.ass", cues, hook, b - a, watermark="",
                               cta=random.choice(END_CTAS) if C.end_cta else "")
            vt.convert_to_reels(src, out, "blur", b - a, True, ass, a)
        thumb = vt.make_thumbnail(out, WORK / f"c_{yt_id}_{n}.jpg")
        caption, q, tt_caption = build_caption(src_row, seg)
        out.with_suffix(".txt").write_text(caption, encoding="utf-8")  # чтобы видеть подпись до публикации
        score = (src_row["score"] or 0) - n  # части одного видео идут подряд, но не вытесняют свежие хиты
        db.execute("INSERT INTO clips(yt_id,part,file,thumb,caption,comment,tiktok_caption,dur,score,created_at) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)", (yt_id, part, str(out), str(thumb), caption, q, tt_caption,
                                                    b - a, score, dt.datetime.now().isoformat(timespec="seconds")))
        made += 1
    db.execute("UPDATE sources SET status='used' WHERE yt_id=?", (yt_id,)); db.commit()
    src.unlink(missing_ok=True)
    for f in WORK.glob(f"sub_{yt_id}_*"):
        f.unlink(missing_ok=True)
    log.info(f"   ✔ готово роликов: {made}")
    return made


# ---------------------------------------------------------------- Instagram

class Insta:
    def __init__(self):
        from instagrapi import Client
        self.Client, self.file, self.cl = Client, DATA / "instagram_session.json", None

    def login(self):
        from instagrapi.exceptions import LoginRequired, TwoFactorRequired
        cl = self.Client(); cl.delay_range = [2, 6]
        cl.challenge_code_handler = lambda u, c: input(f"\nКод подтверждения Instagram ({c}): ").strip()
        if self.file.exists():
            cl.load_settings(self.file)
            try:
                cl.account_info(); self.cl = self._patch(cl)
                log.info(f"Instagram: вошёл по сохранённой сессии (@{cl.username or C.ig_username})")
                return
            except LoginRequired:
                old = cl.get_settings(); cl = self.Client(); cl.set_uuids(old.get("uuids", {}))
        def by_password():
            if not (C.ig_username and C.ig_password):
                sys.exit("Сессия Instagram истекла. Впиши логин и пароль аккаунта в окне входа и нажми «Войти заново».")
            try:
                cl.login(C.ig_username, C.ig_password)
            except TwoFactorRequired:
                cl.login(C.ig_username, C.ig_password, verification_code=input("Код из приложения (2FA): ").strip())

        if C.ig_sessionid:
            try:
                cl.login_by_sessionid(C.ig_sessionid)
            except Exception as e:
                log.info(f"Instagram: сохранённая сессия больше не действует ({type(e).__name__}); вхожу по логину и паролю")
                by_password()
        else:
            by_password()
        cl.dump_settings(self.file); self.cl = self._patch(cl)
        log.info(f"Instagram: вход выполнен (@{C.ig_username})")

    @staticmethod
    def _patch(cl):
        """Для историй и каруселей instagrapi сам делает обложку через moviepy — его может не быть.
        Делаем обложку сами через ffmpeg."""
        orig = cl.video_rupload

        def video_rupload(path, thumbnail=None, *a, **k):
            if thumbnail is None:
                thumbnail = vt.make_thumbnail(Path(path), Path(str(path) + ".jpg"))
            return orig(path, thumbnail, *a, **k)
        cl.video_rupload = video_rupload
        return cl


def parse_windows(text):
    out = []
    for p in re.split(r",\s*", text or ""):
        m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*-\s*(\d{1,2})(?::(\d{2}))?", p.strip())
        if m:
            out.append(((int(m[1]) * 60 + int(m[2] or 0)) % 1440, (int(m[3]) * 60 + int(m[4] or 0)) % 1440))
    return out


WEEKDAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def windows_text(d: dt.date) -> str:
    """Окна на конкретный день: сначала особые даты (PUBLISH_WINDOWS_DATES), потом день недели
    (PUBLISH_WINDOWS_SUN и т.п.), иначе обычные PUBLISH_WINDOWS."""
    for item in re.split(r";\s*", env("PUBLISH_WINDOWS_DATES", "")):
        if "=" in item:
            k, v = item.split("=", 1)
            if k.strip() == d.isoformat():
                return v.strip()
    return env(f"PUBLISH_WINDOWS_{WEEKDAYS[d.weekday()]}", "") or C.windows


def in_window(now=None):
    now = now or dt.datetime.now()
    m = now.hour * 60 + now.minute
    today = parse_windows(windows_text(now.date()))
    if not today and not parse_windows(C.windows):
        return True
    if any((a <= m < b) if a < b else m >= a for a, b in today):
        return True
    # хвост вчерашнего окна через полночь (например 17:00-01:00)
    yesterday = parse_windows(windows_text(now.date() - dt.timedelta(days=1)))
    return any(a >= b and m < b for a, b in yesterday)


def day_key(t=None):
    return ((t or dt.datetime.now()) - dt.timedelta(hours=5)).date().isoformat()


def published_today():
    rows = db.execute("SELECT published_at FROM clips WHERE status='published'").fetchall()
    return sum(1 for r in rows if day_key(dt.datetime.fromisoformat(r["published_at"])) == day_key())


def daily_limit():
    first = meta_get("first_post_day")
    days = (dt.date.today() - dt.date.fromisoformat(first)).days if first else 0
    bonus = int(meta_get(f"bonus:{day_key()}") or 0)   # +ролики за хорошие просмотры сегодня
    return min(C.daily_max, C.warmup_start + days * C.warmup_step + bonus)


def pace_check(ig, bonus_only: bool = False) -> int:
    """Темп по просмотрам: перед новым роликом смотрим, как идёт прошлый.
    Мало просмотров — ждём ещё (Instagram ещё раздаёт прошлый ролик, новый его «перебьёт»).
    Хорошо идёт — сегодня можно выложить на ролик больше. Возвращает, сколько секунд ещё подождать."""
    if not C.pace_on or ig is None:
        return 0
    last = db.execute("SELECT * FROM clips WHERE status='published' AND ig_pk IS NOT NULL "
                      "ORDER BY published_at DESC LIMIT 1").fetchone()
    if not last:
        return 0
    if time.time() - float(meta_get(f"pace_at:{last['id']}") or 0) < 900:
        return 0   # этот ролик проверяли меньше 15 минут назад
    meta_set(f"pace_at:{last['id']}", time.time())
    try:
        plays = None
        for m in ig.cl.user_medias_v1(ig.cl.user_id, amount=5):
            if str(m.pk) == str(last["ig_pk"]):
                plays = m.play_count or m.view_count or 0
                break
    except Exception as e:
        log.info(f"   темп: не смог узнать просмотры ({str(e)[:60]}) — публикую по таймеру")
        return 0
    if plays is None:
        return 0
    age = (dt.datetime.now() - dt.datetime.fromisoformat(last["published_at"])).total_seconds() / 60
    if plays >= C.pace_good:
        if not meta_get(f"bonus_for:{last['id']}"):
            meta_set(f"bonus_for:{last['id']}", 1)
            k = f"bonus:{day_key()}"
            if int(meta_get(k) or 0) < C.pace_max_bonus:
                meta_set(k, int(meta_get(k) or 0) + 1)
                log.info(f"📈 прошлый ролик: {plays} просмотров за {age:.0f} мин — идёт хорошо, сегодня +1 ролик "
                         f"(план {daily_limit()})")
                return 0
        if not bonus_only:
            log.info(f"📈 прошлый ролик: {plays} просмотров за {age:.0f} мин — публикую дальше")
        return 0
    if bonus_only:   # план на сегодня выполнен — просто ждём, вдруг ролик «разгонится»
        return 0
    ext = int(meta_get(f"pace_ext:{last['id']}") or 0)
    if plays < C.pace_low and ext < C.pace_max_ext:
        meta_set(f"pace_ext:{last['id']}", ext + 1)
        log.info(f"⏳ прошлый ролик: всего {plays} просмотров за {age:.0f} мин — даю ему ещё {C.pace_extend_min} мин")
        return C.pace_extend_min * 60
    log.info(f"   прошлый ролик: {plays} просмотров за {age:.0f} мин — публикую следующий")
    return 0


def _note_dislike(yt_id: str):
    """Учитываем, что ролик тебе не понравился; после BLOCK_CHANNEL_AFTER таких — автора больше не берём."""
    src = db.execute("SELECT channel_id, channel FROM sources WHERE yt_id=?", (yt_id,)).fetchone()
    if not (src and src["channel_id"] and C.block_channel_after):
        return
    n = db.execute("SELECT COUNT(*) FROM clips c JOIN sources s ON s.yt_id=c.yt_id "
                   "WHERE c.status IN ('deleted','rejected') AND s.channel_id=?", (src["channel_id"],)).fetchone()[0]
    if n >= C.block_channel_after:
        db.execute("UPDATE sources SET status='skipped', note='автор в стоп-листе' "
                   "WHERE channel_id=? AND status='new'", (src["channel_id"],))
        if not meta_get(f"block_ch:{src['channel_id']}"):
            meta_set(f"block_ch:{src['channel_id']}", 1)
            log.info(f"   у автора «{src['channel']}» тебе не зашло роликов: {n} — больше его не беру")


def check_rejected() -> int:
    """Ролики, которые ты удалил из папки data\\prepared до публикации, — пропускаем, на их место готовим новые."""
    n = 0
    for c in db.execute("SELECT * FROM clips WHERE status='ready'").fetchall():
        if Path(c["file"]).exists():
            continue
        n += 1
        db.execute("UPDATE clips SET status='rejected', note='удалён до публикации' WHERE id=?", (c["id"],))
        for x in (c["thumb"], str(Path(c["file"]).with_suffix(".txt"))):
            if x:
                try:
                    Path(x).unlink(missing_ok=True)
                except OSError:
                    pass
        log.info(f"✂  {Path(c['file']).name} удалён тобой до публикации — пропускаю, подготовлю замену")
        _note_dislike(c["yt_id"])
    db.commit()
    return n


# ---------------------------------------------------------------- анализ работы

def collect_stats(ig: Insta, amount: int = 100) -> dict:
    """Забирает из Instagram просмотры/лайки/комменты по последним постам и число подписчиков."""
    medias = ig.cl.user_medias_v1(ig.cl.user_id, amount=amount)
    now = dt.datetime.now().isoformat(timespec="minutes")
    for m in medias:
        kind = "карусель" if m.media_type == 8 else "reels" if (m.product_type or "") == "clips" else "видео"
        plays = getattr(m, "play_count", None) or getattr(m, "view_count", None) or 0
        if m.media_type == 8 and not plays:
            plays = max([(getattr(r, "view_count", None) or getattr(r, "play_count", None) or 0)
                         for r in (getattr(m, "resources", None) or [])] or [0])
        db.execute("INSERT INTO ig_stats VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET plays=excluded.plays, "
                   "likes=excluded.likes, comments=excluded.comments, kind=excluded.kind, updated_at=excluded.updated_at",
                   (m.code, str(m.pk), m.taken_at.astimezone().isoformat(timespec="minutes"), kind, plays,
                    m.like_count or 0, m.comment_count or 0, now))
    db.commit()
    link_phone_posts(medias)
    try:
        followers = ig.cl.private_request(f"users/{ig.cl.user_id}/info/").get("user", {}).get("follower_count")
    except Exception:
        followers = None
    return {"followers": followers, "count": len(medias)}


def _find_just_posted(ig, caption: str):
    """Есть ли в профиле ролик с этой подписью, выложенный за последние 20 минут."""
    try:
        medias = ig.cl.user_medias_v1(ig.cl.user_id, amount=6)
    except Exception:
        return None
    key = _norm((caption or "").split("\n")[0])[:40]
    now = dt.datetime.now(dt.timezone.utc)
    for m in medias:
        if (now - m.taken_at).total_seconds() < 1200 and key and key in _norm(getattr(m, "caption_text", "") or ""):
            return m
    return None


def _norm(t: str) -> str:
    return re.sub(r"[^\w]+", "", (t or "").lower())


def link_phone_posts(medias) -> int:
    """Ролики, которые ты выложил сам через Edits (офис отметил их «в очереди»), находим в профиле —
    по первой строке подписи, а если подпись меняли — по времени публикации (±40 мин). Тогда статистика,
    проверка удалённых и подборки работают для них так же, как для роликов, выложенных агентом."""
    rows = db.execute("SELECT * FROM clips WHERE status='published' AND ig_pk IS NULL AND published_at IS NOT NULL").fetchall()
    if not rows:
        return 0
    taken = {str(r[0]) for r in db.execute("SELECT ig_pk FROM clips WHERE ig_pk IS NOT NULL")}
    free = [m for m in medias if str(m.pk) not in taken]
    linked = 0
    for c in rows:
        key = _norm((c["caption"] or "").split("\n")[0])[:40]
        at = dt.datetime.fromisoformat(c["published_at"])
        hit = next((m for m in free if key and len(key) >= 12 and key in _norm(getattr(m, "caption_text", "") or "")), None)
        if hit is None:
            near = [m for m in free if abs((m.taken_at.astimezone().replace(tzinfo=None) - at).total_seconds()) <= 2400]
            hit = min(near, key=lambda m: abs((m.taken_at.astimezone().replace(tzinfo=None) - at).total_seconds()), default=None)
        if hit is not None:
            db.execute("UPDATE clips SET ig_pk=?, ig_code=?, published_at=? WHERE id=?",
                       (str(hit.pk), hit.code, hit.taken_at.astimezone().replace(tzinfo=None).isoformat(timespec="seconds"), c["id"]))
            free.remove(hit)
            linked += 1
    if linked:
        db.commit()
        log.info(f"📱 нашёл в профиле {linked} ролик(ов), выложенных через Edits — статистика по ним считается")
    return linked


def _med(xs):
    import statistics
    return statistics.median(xs) if xs else 0


def stats_rows():
    return db.execute(
        "SELECT g.*, c.dur, c.published_at, c.story, s.title, s.channel FROM ig_stats g "
        "LEFT JOIN clips c ON c.ig_pk=g.pk LEFT JOIN sources s ON s.yt_id=c.yt_id ORDER BY g.taken_at").fetchall()


def stats_summary(ig: Insta) -> None:
    """Короткий итог раз в STATS_EVERY_HOURS часов — в окно агента и в comedy.log."""
    last = meta_get("stats_at")
    if last and time.time() - float(last) < C.stats_every_h * 3600:
        return
    meta_set("stats_at", time.time())
    try:
        info = collect_stats(ig, 60)
    except Exception as e:
        log.info(f"📊 статистика не получена ({str(e)[:80]})"); return
    prev = meta_get("followers")
    f = info["followers"]
    if f is not None:
        meta_set("followers", f)
    since = (dt.datetime.now().astimezone() - dt.timedelta(hours=72)).isoformat(timespec="minutes")
    until = (dt.datetime.now().astimezone() - dt.timedelta(hours=24)).isoformat(timespec="minutes")
    rows = [r for r in stats_rows() if since <= (r["taken_at"] or "") <= until]
    plays = [r["plays"] for r in rows]
    msg = f"📊 Итог: подписчиков {f}" + (f" ({int(f) - int(prev):+d} за {C.stats_every_h} ч)" if prev and f is not None else "")
    if plays:
        best = max(rows, key=lambda r: r["plays"])
        msg += (f"; постов за сутки–трое назад {len(plays)}, просмотров медиана {_med(plays):.0f}, "
                f"в среднем {sum(plays) / len(plays):.0f}, лучший {best['plays']} (instagram.com/p/{best['code']})")
    log.info(msg + ".  Подробно: python comedy.py --analyze")


def analyze(ig: Insta) -> None:
    """Полный разбор: что заходит, а что нет. Пишет отчёт в окно и в data\\analytics.csv."""
    import csv
    info = collect_stats(ig, 300)
    rows = [r for r in stats_rows() if r["taken_at"] and r["taken_at"] <= (dt.datetime.now().astimezone() - dt.timedelta(hours=12)).isoformat(timespec="minutes")]
    if not rows:
        print("Пока нечего анализировать: нужны посты старше 12 часов."); return
    P = lambda rs: [r["plays"] for r in rs]
    line = lambda name, rs: (f"  {name:<28} постов {len(rs):>3} · просмотры медиана {_med(P(rs)):>6.0f} · "
                             f"в среднем {sum(P(rs)) / max(1, len(rs)):>6.0f} · лайков в среднем "
                             f"{sum(r['likes'] for r in rs) / max(1, len(rs)):.1f}")
    print(f"\n=== Анализ канала {C.channel_name or ''} ===")
    print(f"Подписчиков: {info['followers']}   Постов в разборе (старше 12 ч): {len(rows)}\n")
    print("Формат:")
    for k in sorted({r["kind"] for r in rows}):
        print(line(k, [r for r in rows if r["kind"] == k]))
    print("\nДлина ролика:")
    for name, a, b in (("до 20 сек", 0, 20), ("20–40 сек", 20, 40), ("40–60 сек", 40, 60), ("больше 60 сек", 60, 9999)):
        rs = [r for r in rows if r["dur"] is not None and a <= r["dur"] < b]
        if rs:
            print(line(name, rs))
    print("\nВремя публикации:")
    for name, a, b in (("утро 5–11", 5, 11), ("день 11–17", 11, 17), ("вечер 17–21", 17, 21), ("ночь 21–5", 21, 29)):
        rs = [r for r in rows if a <= (int(r["taken_at"][11:13]) + (24 if int(r["taken_at"][11:13]) < 5 else 0)) < b]
        if rs:
            print(line(name, rs))
    by_ch = {}
    for r in rows:
        if r["channel"]:
            by_ch.setdefault(r["channel"], []).append(r)
    if by_ch:
        print("\nАвторы с YouTube (лучшие по медиане, от 2 постов):")
        for ch, rs in sorted(((c, rs) for c, rs in by_ch.items() if len(rs) >= 2), key=lambda x: -_med(P(x[1])))[:8]:
            print(line(ch[:28], rs))
    srt = sorted(rows, key=lambda r: -r["plays"])
    print("\nТоп-5:")
    for r in srt[:5]:
        print(f"  {r['plays']:>7} просм. · {r['likes']:>4} ❤ · instagram.com/p/{r['code']} · {(r['title'] or '')[:50]}")
    print("Худшие 5:")
    for r in srt[-5:]:
        print(f"  {r['plays']:>7} просм. · {r['likes']:>4} ❤ · instagram.com/p/{r['code']} · {(r['title'] or '')[:50]}")
    out = DATA / "analytics.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["ссылка", "опубликовано", "формат", "просмотры", "лайки", "комменты", "длина, сек", "автор", "название"])
        for r in rows:
            w.writerow([f"https://www.instagram.com/p/{r['code']}/", r["taken_at"][:16].replace("T", " "), r["kind"],
                        r["plays"], r["likes"], r["comments"], round(r["dur"] or 0), r["channel"] or "", r["title"] or ""])
    print(f"\nТаблица со всеми постами: {out}  (открывается в Excel)\n")


def check_deleted(ig: Insta) -> int:
    """Сверяет опубликованное за последние 3 дня с тем, что реально есть в профиле.
    Удалённый тобой ролик не считается в дневной план — агент выложит вместо него следующий.
    Автора, чьи ролики ты удалил несколько раз, агент больше не берёт."""
    since = (dt.datetime.now() - dt.timedelta(days=3)).isoformat(timespec="minutes")
    mine = db.execute("SELECT * FROM clips WHERE status='published' AND published_at>=? AND ig_pk IS NOT NULL",
                      (since,)).fetchall()
    if not mine:
        return 0
    try:
        medias = ig.cl.user_medias_v1(ig.cl.user_id, amount=max(30, len(mine) + 10))
        live = {str(m.pk) for m in medias}
    except Exception as e:
        log.info(f"   проверка удалённых не удалась ({str(e)[:80]})")
        return 0
    if not live:  # пустой ответ — скорее сбой, чем «удалил всё»
        return 0
    gone = 0
    free = [m for m in medias if str(m.pk) not in {str(c["ig_pk"]) for c in mine}]
    for c in mine:
        if str(c["ig_pk"]) in live:
            continue
        # вышедший по расписанию ролик получает в Instagram новый номер: ищем его по подписи и времени, иначе он вышел бы ещё раз
        key, at = _norm(c["caption"] or "")[:60], dt.datetime.fromisoformat(c["published_at"])
        hit = next((m for m in free if key and _norm(getattr(m, "caption_text", "") or "")[:60] == key
                    and abs((m.taken_at.astimezone().replace(tzinfo=None) - at).total_seconds()) <= 5400), None)
        if hit is not None:
            free.remove(hit)
            db.execute("UPDATE clips SET ig_pk=?, ig_code=? WHERE id=?", (str(hit.pk), hit.code, c["id"])); db.commit()
            continue
        gone += 1
        db.execute("UPDATE clips SET status='deleted', note=CASE WHEN note LIKE 'campclip:%' THEN note ELSE 'удалён вручную' END WHERE id=?", (c["id"],))
        log.info(f"🗑  ролик instagram.com/p/{c['ig_code']} удалён с канала — выложу вместо него новый")
        db.commit()
        _note_dislike(c["yt_id"])
    db.commit()
    return gone


async def publish(ig: Insta, clip, tg=None) -> bool:
    from instagrapi.exceptions import FeedbackRequired, PleaseWaitFewMinutes, RateLimitError, LoginRequired
    f = Path(clip["file"])
    if not f.exists():
        log.warning(f"   файл ролика [{clip['id']}] пропал ({f.name}) — убираю из очереди")
        db.execute("UPDATE clips SET status='failed', note=CASE WHEN note LIKE 'campclip:%' THEN note ELSE 'файл пропал' END WHERE id=?", (clip["id"],)); db.commit()
        return False
    thumb = Path(clip["thumb"] or (WORK / (f.stem + ".jpg")))
    if not thumb.exists():   # обложку могли удалить при чистке папки work — делаем заново из самого ролика
        thumb.parent.mkdir(parents=True, exist_ok=True)
        vt.make_thumbnail(f, thumb)
        if str(thumb) != clip["thumb"]:
            db.execute("UPDATE clips SET thumb=? WHERE id=?", (str(thumb), clip["id"])); db.commit()
    n_next = db.execute("SELECT COUNT(*) FROM clips WHERE status='published'").fetchone()[0] + 1
    slides = sorted(BASE.glob("slide_*.jpg"))
    carousel = bool(C.carousel_every and n_next % C.carousel_every == 0 and clip["dur"] <= C.carousel_max_sec and slides)
    log.info(f"— публикую ролик [{clip['id']}] ({clip['dur']:.0f} сек){' каруселью: видео + картинка' if carousel else ''}")
    extra = []
    try:
        if carousel:
            v45 = WORK / f"car_{clip['id']}.mp4"
            await asyncio.to_thread(vt.to_feed_4x5, f, v45)
            extra = [v45, Path(str(v45) + ".jpg")]
            media = await asyncio.to_thread(ig.cl.album_upload, [v45, random.choice(slides)], clip["caption"],
                                            location=ig_location(ig.cl))
        else:
            media = await asyncio.to_thread(ig.cl.clip_upload, f, clip["caption"], thumb,
                                            location=ig_location(ig.cl))
    except FeedbackRequired as e:
        log.warning(f"Instagram ограничил действия ({e}). Пауза 6 часов."); await asyncio.sleep(6 * 3600); return False
    except (PleaseWaitFewMinutes, RateLimitError) as e:
        log.warning(f"Instagram просит подождать ({e}). Пауза 45 минут."); await asyncio.sleep(2700); return False
    except LoginRequired:
        await asyncio.to_thread(ig.login); return False
    except Exception as e:
        db.execute("UPDATE clips SET note=CASE WHEN note LIKE 'campclip:%' THEN note ELSE ? END WHERE id=?", (str(e)[:300], clip["id"])); db.commit()
        # Instagram часто ПРИНИМАЕТ ролик, но отвечает ошибкой — повтор дал бы дубль. Сначала смотрим профиль.
        media = await asyncio.to_thread(_find_just_posted, ig, clip["caption"])
        if media is None:
            tries = int(meta_get(f"upload_fail:{clip['id']}") or 0) + 1
            meta_set(f"upload_fail:{clip['id']}", tries)
            if tries >= 2:
                db.execute("UPDATE clips SET status='failed' WHERE id=?", (clip["id"],)); db.commit()
            if re.search(r"restrict|feedback|spam|limit|try again later|blocked|community", str(e), re.I):
                log.warning(f"Instagram ограничил действия ({str(e)[:120]}). Пауза 12 часов, чтобы не усугубить.")
                await asyncio.sleep(12 * 3600); return False
            log.error(f"   ошибка загрузки ({str(e)[:150]}) — следующая попытка через 30 минут")
            await asyncio.sleep(1800); return False
        log.warning(f"   Instagram ответил ошибкой, но ролик вышел (instagram.com/reel/{media.code}) — повторять не буду")
    finally:
        for x in extra:
            x.unlink(missing_ok=True)
    ig.cl.dump_settings(ig.file)
    now = dt.datetime.now().isoformat(timespec="minutes")
    db.execute("UPDATE clips SET status='published', published_at=?, ig_code=?, ig_pk=? WHERE id=?",
               (now, media.code, str(media.pk), clip["id"])); db.commit()
    if not meta_get("first_post_day"):
        meta_set("first_post_day", dt.date.today().isoformat())
    log.info(f"   ✅ {'Карусель' if carousel else 'Reels'}: https://www.instagram.com/{'p' if carousel else 'reel'}/{media.code}/")
    if C.pin_question:
        try:
            await asyncio.sleep(random.uniform(20, 40))
            c = await asyncio.to_thread(ig.cl.media_comment, media.id, clip["comment"])
            await asyncio.to_thread(ig.cl.comment_pin, media.id, c.pk)
            log.info(f"   закрепил вопрос: «{clip['comment']}»")
        except Exception as e:
            log.info(f"   вопрос не закрепился ({str(e)[:80]})")
    n_pub = db.execute("SELECT COUNT(*) FROM clips WHERE status='published'").fetchone()[0]
    if C.story_every and n_pub % C.story_every == 0:
        try:
            await asyncio.sleep(random.uniform(30, 60))
            story_file = WORK / f"story_{clip['id']}.mp4"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-t", "15", "-c", "copy",
                            str(story_file)], check=True)
            await asyncio.to_thread(ig.cl.video_upload_to_story, story_file, "")
            db.execute("UPDATE clips SET story=1 WHERE id=?", (clip["id"],)); db.commit()
            story_file.unlink(missing_ok=True)
            log.info("   + история (первые 15 сек ролика)")
        except Exception as e:
            log.info(f"   история не загрузилась ({str(e)[:80]})")
    if tg is None:
        # Telegram не настроен — ролик для TikTok кладём в папку data\\tiktok вместе с подписью
        shutil.copy(f, TIKTOK / f.name)
        (TIKTOK / (f.stem + ".txt")).write_text(clip["tiktok_caption"], encoding="utf-8")
        log.info("   📁 ролик для TikTok сохранён в папке data\\tiktok (с подписью в .txt)")
    elif C.tiktok_to_telegram:
        try:
            await tg.send_file("me", str(f), caption="Для TikTok 👇\n\n" + clip["tiktok_caption"],
                               supports_streaming=True)
            log.info("   📱 ролик для TikTok отправлен тебе в Telegram («Избранное»)")
        except Exception as e:
            shutil.copy(f, TIKTOK / f.name)
            (TIKTOK / (f.stem + ".txt")).write_text(clip["tiktok_caption"], encoding="utf-8")
            log.info(f"   Telegram недоступен ({str(e)[:60]}) — ролик для TikTok в папке data\\tiktok")
    if clip["note"] != "compilation":
        try:
            shutil.copy2(f, LIB / f"{clip['id']}.mp4")   # для будущих подборок
        except OSError:
            pass
    for x in (f, Path(clip["thumb"]) if clip["thumb"] else None, f.with_suffix(".txt")):
        if x is None:          # у нарезок из выпусков нет отдельной обложки
            continue
        try:
            x.unlink(missing_ok=True)
        except OSError:
            pass  # файл открыт в плеере — удалится при следующей уборке
    return True


async def get_tg():
    if not (C.tiktok_to_telegram and C.tg_api_id):
        return None
    from telethon import TelegramClient
    tg = TelegramClient(str(DATA / "telegram"), C.tg_api_id, C.tg_api_hash)
    await tg.start()  # при первом запуске спросит номер телефона и код
    return tg


async def run(args):
    ig = None
    if not args.find:
        while True:
            try:
                ig = Insta(); await asyncio.to_thread(ig.login)
                break
            except Exception as e:
                if args.login:
                    raise
                # Instagram не пускает (ждёт подтверждения личности, сменили пароль и т.п.). Не падаем и не долбим вход
                # каждую минуту — частые попытки только ухудшают дело. Проверяем раз в 3 часа.
                log.warning(f"Instagram не пускает в аккаунт: {type(e).__name__}: {str(e)[:120]}. Похоже, нужно подтверждение "
                            f"в приложении Instagram. Жду 3 часа и попробую снова; после подтверждения нажми «Перезапуск».")
                await asyncio.sleep(3 * 3600)
    if args.login:
        if C.tiktok_to_telegram and C.tg_api_id:
            tg = await get_tg()
            me = await tg.get_me()
            log.info(f"Telegram: вошёл как {me.first_name} — ролики для TikTok будут приходить в «Избранное»")
            await tg.disconnect()
        return
    if args.analyze:
        await asyncio.to_thread(analyze, ig)
        return
    if args.find:
        find_videos()
        for r in db.execute("SELECT * FROM sources WHERE status='new' ORDER BY score DESC LIMIT 20"):
            print(f"  {r['views']:>8} просм. · {r['duration']:>4.0f} сек · {r['channel'][:22]:<22} · {r['title'][:60]}")
        return
    if args.preview:
        if not db.execute("SELECT 1 FROM sources WHERE status='new'").fetchone():
            find_videos()
        for r in db.execute("SELECT * FROM sources WHERE status='new' ORDER BY score DESC LIMIT ?", (args.preview,)).fetchall():
            prepare(r)
        log.info("Готово: ролики в папке data\\prepared (рядом .txt с подписью). Не нравится — просто удали .mp4.")
        return
    tg = await get_tg()
    log.info(f"Юмор-канал: публикую сегодня в {windows_text(dt.date.today())}, сегодня до {daily_limit()} роликов (дальше больше), "
             f"пауза {C.gap_min}–{C.gap_max} мин, история к каждому {C.story_every}-му; готовлю впрок {C.prepare_ahead}.")
    if C.clips_only:
        log.info("Режим «только нарезки»: YouTube сам не ищу. Ссылки на выпуски даёшь ты в офисе («🎬 Нарезки»), "
                 "в Instagram идут нарезки, лучше всего набравшие в TikTok; части серий — строго по порядку.")
    if C.ig_from_tiktok:
        log.info(f"Режим «TikTok → Instagram»: в TikTok идут все ролики (офис), в Instagram — только те, что набрали в "
                 f"TikTok больше, чем 40% роликов за неделю (сейчас порог {tt_threshold()} просм.), через {C.tt_min_age_h} ч.")
    last = db.execute("SELECT MAX(published_at) FROM clips WHERE status='published'").fetchone()[0]
    next_pub = dt.datetime.fromisoformat(last).timestamp() + C.gap_min * 60 if last else 0
    said = set()
    last_check = 0.0
    while True:
        check_rejected()
        # «Опубликовать сейчас» из ИИ-офиса — без оглядки на окна, паузу и лимиты
        pn = meta_get("publish_now")
        if pn:
            db.execute("DELETE FROM meta WHERE key='publish_now'"); db.commit()
            clip = db.execute("SELECT * FROM clips WHERE id=? AND status='ready'", (pn,)).fetchone()
            if clip and Path(clip["file"]).exists():
                log.info(f"🚀 публикую сейчас по команде из офиса: [{clip['id']}]")
                if await publish(ig, clip, tg):
                    next_pub = time.time() + random.randint(C.gap_min * 60, C.gap_max * 60)
                continue
        try:
            await asyncio.to_thread(stats_summary, ig)
        except Exception as e:
            log.info(f"📊 статистика: {str(e)[:80]}")
        if time.time() - last_check > C.check_deleted_min * 60:
            last_check = time.time()
            if await asyncio.to_thread(check_deleted, ig):
                # освободилось место в плане — следующий ролик через 5–10 минут (если сейчас окно публикаций)
                next_pub = min(next_pub, time.time() + random.randint(300, 600))
                said.clear()
        last_find = float(meta_get("last_find") or 0)
        queue = db.execute("SELECT COUNT(*) FROM sources WHERE status='new'").fetchone()[0]
        if not C.clips_only and (time.time() - last_find > C.find_every_h * 3600
                                 or (queue < C.min_queue and time.time() - last_find > 3600)):
            meta_set("last_find", time.time())
            await asyncio.to_thread(find_videos)
        ready = ready_for_stock()
        if time.time() - float(meta_get("tt_drop_at") or 0) > 3600:
            meta_set("tt_drop_at", time.time())
            drop_weak_tiktok()
        if C.phone_mode:
            pass   # публикуешь ты через Edits — агент только готовит ролики и собирает статистику
        elif in_window() and time.time() >= next_pub and published_today() >= daily_limit():
            await asyncio.to_thread(pace_check, ig, True)   # вдруг прошлый ролик «зашёл» — тогда сегодня +1
        if not C.phone_mode and in_window() and time.time() >= next_pub and published_today() < daily_limit():
            wait = await asyncio.to_thread(pace_check, ig)
            if wait:
                next_pub = time.time() + wait
                continue
            evening = dt.datetime.now().hour >= 17 or dt.datetime.now().hour < 2
            clip = pick_for_instagram(evening)
            if clip is None and C.ig_from_tiktok and ("tt_wait", day_key(), dt.datetime.now().hour) not in said:
                said.add(("tt_wait", day_key(), dt.datetime.now().hour))
                log.info(f"⏳ Жду ролик, который хорошо зашёл в TikTok (порог {tt_threshold()} просм., "
                         f"не раньше {C.tt_min_age_h} ч после выхода) — в Instagram пока ничего.")
            if clip and await publish(ig, clip, tg):
                next_pub = time.time() + random.randint(C.gap_min * 60, C.gap_max * 60)
                log.info(f"   следующий не раньше {dt.datetime.fromtimestamp(next_pub):%H:%M}; "
                         f"сегодня {published_today()} из {daily_limit()}")
                continue
        try:
            if await asyncio.to_thread(prepare_own):
                continue
            if not C.clips_only:
                if await asyncio.to_thread(maybe_build_compilation):
                    continue
                await asyncio.to_thread(maybe_ideas)
        except Exception as e:
            log.info(f"   подборка/идеи: {str(e)[:120]}")
        if ready < C.prepare_ahead and not C.clips_only:
            src = db.execute("SELECT * FROM sources WHERE status='new' ORDER BY score DESC LIMIT 1").fetchone()
            if src:
                await asyncio.to_thread(prepare, src)
                continue
        state = ("phone" if C.phone_mode else "limit" if published_today() >= daily_limit() else "window" if not in_window()
                 else "gap" if time.time() < next_pub else "empty")
        if (state, day_key()) not in said:
            said.add((state, day_key()))
            log.info({"phone": "Режим «через телефон»: готовлю ролики, публикуешь ты через Edits (офис пришлёт их в бота).",
                      "limit": "План на сегодня выполнен — готовлю ролики на завтра.",
                      "window": "Сейчас не время публикаций — готовлю впрок.",
                      "gap": f"Жду до {dt.datetime.fromtimestamp(next_pub):%H:%M}.",
                      "empty": ("Нет нарезок, набравших просмотры в TikTok, — жду (ссылки на видео даёшь ты в офисе: «🎬 Нарезки»)."
                                if C.clips_only else "Нет готовых роликов — жду новых находок на YouTube.")}[state]
                     + f" Готово впрок: {ready}.")
        if args.once:
            break
        for _ in range(12):   # ждём минуту, но на «опубликовать сейчас» реагируем за 5 секунд
            await asyncio.sleep(5)
            if meta_get("publish_now"):
                break


def recaption():
    """Переписывает подписи у готовых (ещё не опубликованных) роликов по новым правилам,
    без перемонтажа: речь берётся из самого готового ролика."""
    rows = db.execute("SELECT c.*, s.title AS s_title, s.channel AS s_channel FROM clips c "
                      "JOIN sources s ON s.yt_id=c.yt_id WHERE c.status='ready'").fetchall()
    for c in rows:
        f = Path(c["file"])
        if not f.exists():
            continue
        try:
            words = st.transcribe(f, C.subs_model)
        except Exception:
            words = []
        caption, q, tt = build_caption({"title": c["s_title"], "channel": c["s_channel"]}, words)
        db.execute("UPDATE clips SET caption=?, comment=?, tiktok_caption=? WHERE id=?", (caption, q, tt, c["id"]))
        f.with_suffix(".txt").write_text(caption, encoding="utf-8")
        log.info(f"   ✎ {f.name}: {caption.splitlines()[0]}")
    db.commit()
    print(f"Подписи обновлены у {len(rows)} готовых роликов (смотри .txt в data\\prepared).")


def remake():
    """Удаляет готовые, но ещё не опубликованные ролики и возвращает их исходники в очередь —
    при следующем запуске они смонтируются заново по новым правилам. Опубликованное не трогает."""
    rows = db.execute("SELECT * FROM clips WHERE status='ready'").fetchall()
    ids = set()
    for c in rows:
        for f in (c["file"], c["thumb"]):
            if f:
                Path(f).unlink(missing_ok=True)
                (READY / Path(f).name).unlink(missing_ok=True)
        (READY / (Path(c["file"]).stem + ".txt")).unlink(missing_ok=True)
        Path(c["file"]).with_suffix(".txt").unlink(missing_ok=True)
        ids.add(c["yt_id"])
    db.execute("DELETE FROM clips WHERE status='ready'")
    back = skipped = 0
    for yid in ids:
        s = db.execute("SELECT * FROM sources WHERE yt_id=?", (yid,)).fetchone()
        if s and blocked_reason(s["title"], s["channel"]):
            db.execute("UPDATE sources SET status='skipped', note='перезалив чужого' WHERE yt_id=?", (yid,)); skipped += 1
        else:
            db.execute("UPDATE sources SET status='new' WHERE yt_id=?", (yid,)); back += 1
    # и очередь чистим от перезаливов
    for s in db.execute("SELECT * FROM sources WHERE status='new'").fetchall():
        if blocked_reason(s["title"], s["channel"]):
            db.execute("UPDATE sources SET status='skipped', note='перезалив чужого' WHERE yt_id=?", (s["yt_id"],))
            if s["yt_id"] not in ids:
                skipped += 1
    db.commit()
    print(f"Удалено готовых роликов: {len(rows)}. Вернул в очередь на новый монтаж: {back}. "
          f"Убрал перезаливы сериалов/мультфильмов: {skipped}.")
    print("Дальше: python comedy.py --preview  (проверить)  или  python comedy.py  (работа)")


# ---------------------------------------------------------------- свои ролики

def prepare_own() -> bool:
    """Берёт один новый ролик из папки «мои_ролики»: вертикальный формат, анимированные субтитры,
    призыв подписаться, подпись. Если рядом лежит .txt с тем же именем — его текст идёт первой строкой подписи.
    Такие ролики публикуются раньше остальных. Исходник переезжает в «мои_ролики\\готово»."""
    files = sorted(f for f in OWN.iterdir() if f.is_file() and f.suffix.lower() in (".mp4", ".mov", ".m4v", ".avi", ".mkv"))
    if not files:
        return False
    f = files[0]
    if time.time() - f.stat().st_mtime < 60:
        return False   # файл ещё копируется
    log.info(f"🎬 свой ролик: {f.name} — монтирую")
    import hashlib
    yid = "own_" + hashlib.md5(f"{f.name}{f.stat().st_size}".encode()).hexdigest()[:10]
    try:
        info = vt.probe(f)
        dur = min(info["duration"], C.max_sec)
        try:
            words = st.transcribe(f, C.subs_model)
        except Exception:
            words = []
        seen = td.analyze_video(f, dur) if words else {"subs": False}
        cues = [] if (seen.get("subs") or C.phone_mode) else st.group_words([w for w in words if w["end"] <= dur + 0.05])
        out = PREP / f"c_{yid}.mp4"
        rs = _rs()
        if f.stem.endswith("__final"):
            # готовый ролик из видеостудии (уже с субтитрами и концовкой) — без перемонтажа
            shutil.copy2(f, out)
        elif not (rs and _rs_reel(rs, f, out, info, 0, dur, words, "", bool(seen.get("subs") or C.phone_mode))):
            ass = st.write_ass(WORK / f"sub_{yid}.ass", cues, "", dur, watermark="",
                               cta=random.choice(END_CTAS) if C.end_cta else "")
            vt.convert_to_reels(f, out, "blur", dur, True, ass, 0)
        thumb = vt.make_thumbnail(out, WORK / f"c_{yid}.jpg")
        note_txt = f.with_suffix(".txt")
        title = note_txt.read_text(encoding="utf-8", errors="replace").strip() if note_txt.exists() else ""
        row = {"title": title or re.sub(r"[_\-]+", " ", f.stem), "channel": C.channel_name or ""}
        caption, q, tt = build_caption(row, words, own=True)
        if title:   # твой текст — первой строкой, как есть
            caption = title + "\n\n" + caption.split("\n\n", 1)[1]
        db.execute("INSERT OR IGNORE INTO sources(yt_id,title,channel,status,found_at) VALUES(?,?,?,'used',?)",
                   (yid, row["title"][:200], C.channel_name or "свой", dt.datetime.now().isoformat(timespec="seconds")))
        db.execute("INSERT INTO clips(yt_id,part,file,thumb,caption,comment,tiktok_caption,dur,score,created_at,note) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?,'own')", (yid, "", str(out), str(thumb), caption, q, tt, dur, 5e8,
                                                         dt.datetime.now().isoformat(timespec="seconds")))
        db.commit()
        out.with_suffix(".txt").write_text(caption, encoding="utf-8")
        log.info(f"   ✔ свой ролик готов ({dur:.0f} сек) — выйдет следующим")
    except Exception as e:
        log.error(f"   свой ролик не смонтировался: {e}")
    for x in (f, f.with_suffix(".txt")):
        if x.exists():
            try:
                x.replace(OWN_DONE / x.name)
            except OSError:
                pass
    return True


# ---------------------------------------------------------------- подборки «Топ-5»

COMP_INTROS = ["Топ-5 приколов недели", "Топ-5 самых смешных", "Топ-5 до слёз"]


def maybe_build_compilation(force: bool = False) -> bool:
    """Раз в COMPILATION_EVERY_DAYS собирает подборку из лучших опубликованных роликов:
    заставка → №5 … №1 (номер на экране первые секунды) → финал «подпишись». Публикуется вечером как Reels."""
    if not C.comp_every_days and not force:
        return False
    for old in LIB.glob("*.mp4"):   # уборка старых копий
        if time.time() - old.stat().st_mtime > C.lib_days * 86400:
            old.unlink(missing_ok=True)
    last = float(meta_get("comp_at") or 0)
    if not force and time.time() - last < C.comp_every_days * 86400:
        return False
    if db.execute("SELECT 1 FROM clips WHERE status='ready' AND note='compilation'").fetchone():
        return False
    used = {r[0] for r in db.execute("SELECT key FROM meta WHERE key LIKE 'comp_used:%'")}
    cutoff = (dt.datetime.now() - dt.timedelta(hours=12)).isoformat(timespec="minutes")
    rows = db.execute("SELECT c.*, IFNULL(g.plays, -1) AS plays, s.channel AS s_channel FROM clips c "
                      "LEFT JOIN ig_stats g ON g.pk=c.ig_pk LEFT JOIN sources s ON s.yt_id=c.yt_id "
                      "WHERE c.status='published' AND IFNULL(c.note,'')<>'compilation' AND c.published_at<=?",
                      (cutoff,)).fetchall()
    cand = [r for r in rows if (LIB / f"{r['id']}.mp4").exists() and f"comp_used:{r['id']}" not in used]
    if len(cand) < C.comp_size:
        if not force:
            meta_set("comp_at", time.time() - (C.comp_every_days - 0.5) * 86400)  # проверим снова через полдня
        else:
            log.info(f"Для подборки нужно {C.comp_size} опубликованных роликов старше 12 ч, есть {len(cand)}.")
        return False
    top = sorted(cand, key=lambda r: (-r["plays"], -(r["score"] or 0)))[: C.comp_size]
    order = list(reversed(top))   # №5 первым, лучший — №1 в конце
    log.info(f"🏆 собираю подборку «Топ-{len(order)}» из лучших роликов…")
    idx = random.randint(1, 3)
    out = PREP / f"comp_{dt.datetime.now():%Y%m%d_%H%M}.mp4"
    rs = _rs()
    done = False
    if rs:
        clips, files = [], {}
        for i, r in enumerate(order):
            p = LIB / f"{r['id']}.mp4"
            inf = vt.probe(p)
            files[f"c{i}"] = p
            clips.append({"video": f"@c{i}", "srcW": inf["width"], "srcH": inf["height"], "trimBefore": 0,
                          "durationSec": round(min(inf["duration"] - 2.8, C.comp_clip_max), 2), "words": []})
        try:
            rs.render("Top5", {"clips": clips, "title": COMP_INTROS[idx - 1].replace("Топ-5", "").strip(" —:") or "приколов",
                               "sub": "смотри до №1", "brand": rs.brand("comedy", name=C.channel_name),
                               "captions": "none", "outroText": "какой номер лучший? пиши в комментах"},
                      files, out, log=log.info)
            done = True
        except Exception as e:
            log.info(f"   подборка в Remotion не собралась ({str(e)[:160]}) — собираю через ffmpeg")
    if not done:
        _render_compilation([LIB / f"{r['id']}.mp4" for r in order], BASE / f"comp_intro_{idx}.jpg",
                            BASE / "comp_outro.jpg", out)
    thumb = vt.make_thumbnail(out, WORK / (out.stem + ".jpg"))
    authors = list(dict.fromkeys(r["s_channel"] for r in order if r["s_channel"]))
    q = "Какой номер лучший? Пиши цифру 👇"
    tags = ["#смехотерапия", "#топ5", "#подборка", "#приколы", "#юмор", "#смешно", "#ржака", "#смешноевидео",
            "#угар", "#рекомендации"]
    caption = "\n\n".join([f"🏆 {COMP_INTROS[idx - 1]}", q, random.choice(CTAS),
                            "🎬 Авторы: " + ", ".join(authors), " ".join(tags)])
    tt = f"🏆 {COMP_INTROS[idx - 1]} 😂\n\n🎬 {', '.join(authors)}\n{C.tiktok_hashtags} #топ5 #подборка"
    yid = "comp_" + out.stem[5:]
    db.execute("INSERT OR IGNORE INTO sources(yt_id,title,channel,status,found_at) VALUES(?,?,?,'used',?)",
               (yid, COMP_INTROS[idx - 1], C.channel_name or "подборка", dt.datetime.now().isoformat(timespec="seconds")))
    db.execute("INSERT INTO clips(yt_id,part,file,thumb,caption,comment,tiktok_caption,dur,score,created_at,note) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,'compilation')",
               (yid, "", str(out), str(thumb), caption, q, tt, vt.probe(out)["duration"], 1e9,
                dt.datetime.now().isoformat(timespec="seconds")))
    for r in order:
        db.execute("INSERT OR IGNORE INTO meta VALUES(?, '1')", (f"comp_used:{r['id']}",))
    db.commit()
    meta_set("comp_at", time.time())
    out.with_suffix(".txt").write_text(caption, encoding="utf-8")
    log.info(f"   ✔ подборка готова: {out.name} ({vt.probe(out)['duration']:.0f} сек) — выйдет вечером")
    return True


def _render_compilation(clips: list[Path], intro: Path, outro: Path, out: Path, intro_sec=1.6, outro_sec=2.2):
    n = len(clips)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-loop", "1", "-t", str(intro_sec), "-i", str(intro),
           "-f", "lavfi", "-t", str(intro_sec), "-i", "anullsrc=r=44100:cl=stereo"]
    fc, seq = [f"[0:v]scale=1080:1920,setsar=1,fps=30,format=yuv420p[v0]", "[1:a]anull[a0]"], ["[v0][a0]"]
    k = 2
    for i, c in enumerate(clips):
        info = vt.probe(c)
        T = min(info["duration"], C.comp_clip_max)
        num = n - i   # №5 … №1
        cmd += ["-t", f"{T:.2f}", "-i", str(c), "-loop", "1", "-t", f"{T:.2f}", "-i", str(BASE / f"comp_num_{num}.png")]
        vi, pi = k, k + 1
        k += 2
        fc.append(f"[{vi}:v]setpts=PTS-STARTPTS,scale=1080:1920,setsar=1,fps=30[c{i}];"
                  f"[c{i}][{pi}:v]overlay=36:470:enable='lt(t,2.6)',format=yuv420p[v{i + 1}]")
        if info.get("has_audio", True):
            fc.append(f"[{vi}:a]asetpts=PTS-STARTPTS,aresample=44100,aformat=channel_layouts=stereo[a{i + 1}]")
        else:
            cmd += ["-f", "lavfi", "-t", f"{T:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
            fc.append(f"[{k}:a]anull[a{i + 1}]")
            k += 1
        seq.append(f"[v{i + 1}][a{i + 1}]")
    cmd += ["-loop", "1", "-t", str(outro_sec), "-i", str(outro),
            "-f", "lavfi", "-t", str(outro_sec), "-i", "anullsrc=r=44100:cl=stereo"]
    fc.append(f"[{k}:v]scale=1080:1920,setsar=1,fps=30,format=yuv420p[ve];[{k + 1}:a]anull[ae]")
    seq.append("[ve][ae]")
    fc.append("".join(seq) + f"concat=n={n + 2}:v=1:a=1[v][a]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "21", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (подборка): " + r.stderr[-400:])
    return out


# ---------------------------------------------------------------- идеи для съёмки

OWN_IDEAS = [
    "Жиза курьера: «как клиент описывает адрес» vs «где он на самом деле» — короткий скетч от первого лица",
    "«Ожидание / реальность» про любую работу: первый день vs через год",
    "Клиент vs мастер: «а можно сделать мощнее, но чтобы не жрала?» — диалог в гараже",
    "Реакция на ролик из тренда ниже: лицо в углу, свой комментарий в конце",
    "Повтори ролик из тренда своими словами и со своей концовкой — сюжет брать можно, видео — нет",
    "«Типы людей в …» (в очереди, в пробке, в спортзале) — 3–4 коротких сценки, один человек играет всех",
    "Озвучь кота или собаку: бытовая сценка + твой голос «за животное»",
    "Скрытая камера по-доброму: попроси друга сделать что-то странное в обычном месте",
]


def ideas_report(save: bool = True) -> str:
    """Что заходит на канале + что сейчас в тренде на YouTube (любые лицензии — только для вдохновения)
    + форматы, которые можно снять самому."""
    lines = [f"💡 ИДЕИ ДЛЯ СЪЁМКИ — {dt.date.today():%d.%m.%Y}", ""]
    since = (dt.datetime.now().astimezone() - dt.timedelta(days=14)).isoformat(timespec="minutes")
    best = [r for r in stats_rows() if (r["taken_at"] or "") >= since and r["title"]]
    best.sort(key=lambda r: -r["plays"])
    if best:
        lines.append("Что заходит у тебя (последние 2 недели):")
        for r in best[:5]:
            lines.append(f"  • {r['plays']} просм. — {r['title'][:70]}  (instagram.com/p/{r['code']})")
        lines.append("  → снимай похожее по теме и формату")
        lines.append("")
    if C.yt_key:
        after = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ids = []
        for q in random.sample(C.queries, min(4, len(C.queries))):
            try:
                res = yt("search", part="id", type="video", q=q, relevanceLanguage="ru", regionCode=C.region,
                         order="viewCount", publishedAfter=after, videoDuration="short", maxResults=25)
                ids += [it["id"]["videoId"] for it in res.get("items", []) if it.get("id", {}).get("videoId")]
            except Exception as e:
                lines.append(f"(тренды не загрузились: {str(e)[:80]})")
                break
        trend = []
        for i in range(0, len(ids[:50]), 50):
            for v in yt("videos", part="snippet,statistics", id=",".join(ids[i:i + 50])).get("items", []):
                sn = v["snippet"]
                if not re.search(r"[а-яё]", sn.get("title", "").lower()) or blocked_reason(sn.get("title"), sn.get("channelTitle")):
                    continue
                pub = dt.datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
                hours = max(1.0, (dt.datetime.now(dt.timezone.utc) - pub).total_seconds() / 3600)
                views = int(v.get("statistics", {}).get("viewCount", 0))
                trend.append((views / hours, views, sn["title"], v["id"]))
        trend.sort(reverse=True)
        if trend:
            lines.append("В тренде на YouTube за неделю (сюжеты для своей версии — само видео брать нельзя):")
            for _, views, title, vid in list(dict.fromkeys(trend))[:10]:
                lines.append(f"  • {views:,} просм. — {clean_title(title, 80)}  (youtu.be/{vid})".replace(",", " "))
            lines.append("")
    lines.append("Форматы, которые можно снять самому:")
    for t in random.sample(OWN_IDEAS, 4):
        lines.append(f"  • {t}")
    lines += ["", "Свои ролики (снятые тобой) Instagram продвигает сильнее перезаливов — даже 1–2 в неделю заметно помогут."]
    text = "\n".join(lines)
    if save:
        (DATA / "ideas.txt").write_text(text, encoding="utf-8")
    return text


def maybe_ideas():
    if not C.ideas_every_days:
        return
    last = float(meta_get("ideas_at") or 0)
    if time.time() - last < C.ideas_every_days * 86400:
        return
    meta_set("ideas_at", time.time())
    ideas_report()
    log.info("💡 Новые идеи для съёмки — открой data\\ideas.txt  (или: python comedy.py --ideas)")


def show_status():
    print("\nНайдено на YouTube:", dict(db.execute("SELECT status, COUNT(*) FROM sources GROUP BY status").fetchall()))
    print("Ролики:", dict(db.execute("SELECT status, COUNT(*) FROM clips GROUP BY status").fetchall()))
    print(f"Сегодня опубликовано {published_today()} из {daily_limit()}\n\nПоследние публикации:")
    for c in db.execute("SELECT * FROM clips WHERE status='published' ORDER BY published_at DESC LIMIT 15"):
        print(f"  {c['published_at']}  instagram.com/reel/{c['ig_code']}  {'+история' if c['story'] else ''}")


def main():
    p = argparse.ArgumentParser(description="Юмор-канал: YouTube CC → Instagram")
    p.add_argument("--login", action="store_true"); p.add_argument("--find", action="store_true")
    p.add_argument("--preview", nargs="?", const=2, type=int); p.add_argument("--status", action="store_true")
    p.add_argument("--once", action="store_true"); p.add_argument("--remake", action="store_true")
    p.add_argument("--analyze", action="store_true"); p.add_argument("--recaption", action="store_true")
    p.add_argument("--ideas", action="store_true"); p.add_argument("--compilation", action="store_true")
    args = p.parse_args()
    if args.status:
        return show_status()
    if args.remake:
        return remake()
    if args.recaption:
        return recaption()
    if args.ideas:
        print(ideas_report()); print("\nСохранено в data\\ideas.txt"); return
    if args.compilation:
        vt.check_ffmpeg()
        print("Готово — подборка в data\\prepared, выйдет вечером." if maybe_build_compilation(force=True)
              else "Подборку собрать пока не из чего."); return
    vt.check_ffmpeg()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nОстановлено. Следующий запуск продолжит с того же места.")


if __name__ == "__main__":
    main()
