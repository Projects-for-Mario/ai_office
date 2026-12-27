"""Витрина склада: инструменты по полкам, простыми словами, и что из них работает в каждом цехе.

sklad.py ставит и проверяет инструменты, здесь — всё, что видит владелец: на какой вкладке лежит, зачем нужен, какому цеху подойдёт,
и подключение к цеху. Подключённый инструмент (w["tools"]) сотрудники берут первым, с пожеланием владельца (w["tool_notes"]);
отключённый (w["tools_off"]) цеху не предлагается вовсе. Всё остальное установленное сотрудники видят и берут по необходимости."""
from __future__ import annotations

import re

import studio_ws as W

CATS = [("voice", "🎙", "Озвучка и звук"), ("cut", "✂️", "Монтаж"), ("text", "💬", "Субтитры и титры"), ("art", "🎨", "Мультики и графика"),
        ("src", "📥", "Материалы"), ("craft", "🧠", "Методики"), ("base", "⚙️", "Основа офиса")]

# id: (вкладка, что делает, кому подойдёт — признаки цеха, пример просьбы, где ещё настраивается в цехе)
SHOW = {
    "voice": ("voice", "Озвучивает ролики: 10 студийных голосов без интернета, с эмоциями, и голоса Microsoft на русском, украинском и других языках.", "voice toon fact",
              "Озвучивай спокойным мужским голосом", "voices"),
    "ear": ("voice", "Слушает готовую озвучку: слово проглочено или сказано не так — реплика переговаривается сама. Ставит ударения по смыслу: «за́мок» и «замо́к». Офис ставит его сам.", "voice toon fact", "", ""),
    "eleven": ("voice", "Самые естественные голоса. Платный сервис, есть бесплатный лимит. Впиши ключ — голоса появятся в каждом цехе.", "voice toon fact", "Главного героя озвучивай голосом ElevenLabs", "voices"),
    "gemini_tts": ("voice", "Голоса Google Gemini: играют реплику как актёр — шёпотом, со смехом, с обидой. Работает по ключу, есть небольшой бесплатный лимит в день.", "voice toon fact", "Реплики героев озвучивай голосами Gemini, с эмоциями", "voices"),
    "openai_tts": ("voice", "Живые голоса OpenAI, хорошо говорят по-русски. Платный сервис, работает по ключу.", "voice fact", "Озвучивай голосом OpenAI", "voices"),
    "voice_clone": ("voice", "Озвучивает голосом по образцу: дай 5–15 секунд записи своего голоса или голоса, на который у тебя есть разрешение. Нужна видеокарта NVIDIA.", "voice",
                    "Озвучивай моим голосом, образец прикладываю к первому ролику", "voices"),
    "sound": ("voice", "Пишет свою музыку под настроение ролика, добавляет 40 звуков (шаги, дверь, смех, взрыв) и шум места. Авторских прав на неё ни у кого нет.", "*",
              "Фоном тихая спокойная музыка, на шутках — смешной звук", ""),
    "ffmpeg": ("cut", "Режет, склеивает и собирает готовый ролик: звук, картинки, вертикальный кадр. Без него цеха не работают.", "*", "Ролик не длиннее 30 секунд, без чёрных полос", ""),
    "ffmpeg_skill": ("cut", "Аккуратный монтаж: ровная громкость, правильная обрезка под вертикаль, файл под требования каждой соцсети. Агент сам проверяет, что вышло.", "cuts mine ad talk",
                     "Выровняй громкость и готовь файл под TikTok и YouTube Shorts", ""),
    "contentskills": ("cut", "Монтаж шортсов с готовыми оформлениями: комикс, GTA, хоррор, технологии и другие, 6 видов субтитров, переходы и звуки.", "cuts talk", "Монтируй нарезки в оформлении comic, субтитры яркие", ""),
    "video_effects": ("cut", "Эффекты вокруг человека в кадре: графика за спиной, карточки у головы, свет прожектора, кнопка «Подписаться». Лицо ничего не закрывает.", "talk",
                      "Когда называю цифру, показывай рядом с головой карточку с ней", ""),
    "stream": ("cut", "Находит лучшие моменты в многочасовой трансляции Twitch или YouTube и собирает вертикальный ролик: лицо стримера сверху, игра снизу.", "stream", "Делай 5 нарезок с каждой трансляции, от 20 до 45 секунд", ""),
    "subs": ("text", "Слушает видео и делает субтитры по словам. По этой же расшифровке цех находит интересные моменты.", "cuts talk fact mine stream voice", "Субтитры крупные, слово подсвечивай, когда его говорят", ""),
    "remotion": ("text", "Анимированные титры, заставки, подписи и графики.", "fact ad cuts talk mine", "В начале каждого ролика — короткая заставка с названием", ""),
    "remotion_skills": ("text", "Правила от создателей Remotion: с ними титры и субтитры «слово под голос» выходят аккуратнее. Работает вместе с Remotion.", "fact ad cuts talk", "Субтитры — каждое слово точно под голос", ""),
    "hyperframes": ("text", "Ролики из текста без съёмки: инфографика, схемы, карточки, титры. Сотни готовых блоков.", "fact ad", "Цифры и списки показывай инфографикой, а не текстом", ""),
    "toon": ("art", "Рисованные мультики целиком: герои с мимикой, 17 мест действия, 12 стилей, губы по голосу, камера и эффекты.", "toon", "Больше крупных планов и реакций героев", "look"),
    "live": ("art", "Рисует картинки для мультика и оживляет их: герои говорят, моргают, дышат. Картинка как в большом мультфильме, видеокарта не нужна. Рисует ChatGPT по твоей подписке.", "toon", "Сделай мультик живыми кадрами, герои войлочные", "look"),
    "real3d": ("art", "Объёмные мультики: герои с мехом и волосами, комнаты и улицы с настоящим светом. Включается стилем рисовки цеха.", "toon", "Снимай в 3D, мягкий вечерний свет", "look"),
    "motion": ("art", "Снимает настоящее движение в мини-сериалах: походка, волосы на ветру, дождь. Считает твоя видеокарта, бесплатно. Нужна NVIDIA от 6 ГБ и 16 ГБ оперативной памяти. Без неё ролик тоже выйдет: кадры оживит сам офис.", "", "", ""),
    "blender": ("art", "Программа, на которой снимаются объёмные мультики и свои 3D-сцены. Быстрее всего работает с видеокартой.", "toon3d", "Заставку сделай 3D-сценой с названием канала", ""),
    "p5brush": ("art", "Рисунок «от руки»: акварель, карандаш, тушь. Может рисоваться прямо на глазах.", "toon fact", "Фоны акварельные, в начале картинка рисуется на глазах", ""),
    "sculta": ("art", "Делает 3D-предмет и картинки с ним: товар, логотип, реквизит. Видеокарта не нужна.", "ad toon", "Показывай товар 3D-моделью с разных сторон", ""),
    "stock": ("src", "Бесплатные видео и фото по теме ролика. Нужен бесплатный ключ Pixabay.", "fact ad", "Подбирай кадры по теме на стоке", ""),
    "download": ("src", "Скачивает видео по ссылке, чтобы цех его нарезал или разобрал.", "cuts stream", "Вставь ссылку на видео в новый ролик", ""),
    "web": ("src", "Ищет в интернете факты, новости и тренды для идей и сценариев.", "fact", "Каждый факт проверяй по двум источникам", ""),
    "skills": ("craft", "Готовые инструкции, которые сотрудники читают перед работой. Ниже — какие есть на этом ПК.", "", "", ""),
    "agency": ("craft", "Специалисты: сотрудник этапа работает по методике монтажёра, сценариста, арт-директора. Ниже — кого можно позвать.", "", "", ""),
    "python_media": ("base", "Рисует кадры и графики кодом, когда готового инструмента нет. Офис ставит его сам.", "", "", ""),
    "gpu": ("base", "Видеокарта этого ПК: ускоряет монтаж, 3D и распознавание речи.", "", "", ""),
    "publish": ("base", "Выкладывает готовые ролики в TikTok, YouTube и Instagram по расписанию цеха. Вход в соцсети — в настройках цеха.", "", "", ""),
}
WITH = {"remotion_skills": ["remotion"], "real3d": ["toon", "blender"]}             # подключил одно — нужно и другое
KEYED = ("stock", "eleven", "gemini_tts", "openai_tts", "live")                                            # работают по ключу, а не после установки

# признак цеха → (слова в описании и этапах, как назвать это владельцу)
TRAITS = {"cuts": (r"нарез|вырез|фрагмент|момент|наріз|clips?\b", "нарезки"), "talk": (r"говорящ\w+ голов|в камеру|на камеру|блог|подкаст|интервью|інтервʼю|экспертн", "человек говорит в кадре"),
          "fact": (r"факт|истори[ияй]|закадр|дикт|познават|образоват|новост|обзор|топ.?\d|навча|цікав", "рассказ с голосом за кадром"), "ad": (r"реклам|товар|магазин|кофейн|продаж|услуг|бренд|промо", "реклама и товары"),
          "mine": (r"мо[иеё]\w* (видео|съ[её]мк|фото)|загружаю|моїх відео|съёмк[уи] с телефон", "монтаж твоих видео"), "voice": (r"озвуч|голос|tts\.py", "есть озвучка")}
NAMES = {"toon": "мультики", "toon3d": "объёмные мультики", "stream": "нарезки трансляций", **{k: v[1] for k, v in TRAITS.items()}}

# что есть в папке навыков Claude Code: начало имени → простое объяснение (остальное берём из описания самого навыка)
SKILLS = [("ai-office-router", "Помогает сотруднику выбрать нужный навык под задачу"), ("find-skills", "Ищет новые навыки, когда готового не хватает"), ("ffmpeg-skill", "Монтаж на этом ПК: нарезка, звук, формат"),
          ("effects", "Эффекты вокруг человека, который говорит в камеру"), ("hyperframes", "Ролики из текста: титры, схемы, инфографика"), ("media-use", "Подбирает музыку, картинки и звуки к ролику"),
          ("remotion", "Титры, заставки и субтитры в Remotion"), ("reverse-any-video", "Разбирает чужой ролик и собирает такой же по устройству проект"), ("style-sampling", "Делает новый выпуск в проверенном стиле: коллаж, финансы и другие"),
          ("youtube", "Темы, описания и разбор роликов YouTube"), ("synced", ""), ("session-start-hook", "")]


def traits(w: dict) -> set[str]:
    """Чем занимается цех — по этапам, описанию и источникам"""
    import streams
    ai = [s for s in w.get("stages") or [] if s.get("type", "ai") == "ai"]
    t = " ".join([w.get("name") or "", w.get("goal") or ""] + [f"{s.get('name')} {s.get('do')}" for s in ai])
    out = {k for k, (rx, _) in TRAITS.items() if re.search(rx, t, re.I)}
    if W._cartoon_strict(w) or w.get("style_preset") and W._is_cartoon(w):
        out = (out & {"voice"}) | {"toon"} | ({"toon3d"} if W.style_engine(w) in ("real", "blender") else set())
    if streams.is_stream(w):
        out = (out - {"fact", "voice"}) | {"stream", "cuts"}
    inp = w.get("inputs") or {}
    if inp.get("links") or inp.get("watch") or w.get("watch"):
        out |= {"cuts"}
    return out


def note(tid: str) -> tuple:
    return SHOW.get(tid) or ("", "", "", "", "")


def cat_of(t: dict) -> str:
    """Полка для инструмента, который подключили ссылкой с GitHub: по его же описанию"""
    if t["id"] in SHOW:
        return SHOW[t["id"]][0]
    s = f"{t.get('name')} {t.get('what')} {t.get('when')}".lower()
    for c, rx in (("voice", r"озвуч|голос|музык|звук|voice|speech|music|audio"), ("text", r"субтитр|титр|caption|subtitle"), ("art", r"3d|рисун|мульт|анимац|график|картин|image|draw"), ("cut", r"монтаж|нарез|эффект|edit|cut|video"),
                  ("src", r"скач|поиск|сток|download|search")):
        if re.search(rx, s):
            return c
    return "craft"


def skills() -> list[dict]:
    """Навыки этого ПК простыми словами; одинаковые семейства — одной строкой"""
    out: dict[str, dict] = {}
    for n in W._skills():
        k, about = next(((k, a) for k, a in SKILLS if n.startswith(k)), (n, None))
        if about == "":
            continue
        if k in out:
            out[k]["n"] += 1
            continue
        d = ""
        if about is None:
            try:
                m = re.search(r"(?m)^description:\s*[>|]?-?\s*\n?\s*[\"']?(.{10,400})", (W.SKILLS_DIR / n / "SKILL.md").read_text(encoding="utf-8", errors="replace"))
                d = W.cut_text(m[1].strip().strip("\"'"), 170) if m else ""
            except OSError:
                pass
        out[k] = {"id": n if about is None else k, "about": about or "", "raw": d, "n": 1}
    return sorted(out.values(), key=lambda x: not x["about"])


def shop(w: dict, tools: list[dict] | None = None) -> dict:
    """Инструменты одного цеха: {id: {use, why, note}}. use: pin — подключён, auto — нужен этапам и работает сам, off — отключён, fit — подойдёт, '' — вряд ли пригодится"""
    import sklad
    T, tr = tools or W.tools_all(), traits(w)
    pins, off, need, notes = set(w.get("tools") or []), set(w.get("tools_off") or []), set(sklad.needs(w)), w.get("tool_notes") or {}
    out = {}
    for t in T:
        tid = t["id"]
        c, _, who, _, _ = note(tid)
        if c == "base" or tid in ("skills", "agency"):
            continue
        who = set(who.split()); hit = [x for x in ("stream", "toon3d", "toon", "talk", "ad", "fact", "cuts", "mine", "voice") if x in who & tr]
        use = "off" if tid in off else "pin" if tid in pins else "auto" if tid in need or tid == "ffmpeg" else "fit" if hit or "*" in who else ""
        if use == "fit" and tid == "blender" or use == "fit" and tid == "real3d" and "toon3d" not in tr:
            use = ""                                              # 3D включается стилем рисовки, сам по себе Blender цеху не нужен
        out[tid] = {"use": use, "why": NAMES[hit[0]] if hit else "", "note": str(notes.get(tid) or "")}
    for tid in pins - set(out):                                    # навык с этого ПК, подключённый к цеху
        if tid.startswith("skill:"):
            out[tid] = {"use": "pin", "why": "", "note": str(notes.get(tid) or "")}
    return out


def view() -> dict:
    """Страница «Склад»: полки, описания и что где подключено"""
    T = W.tools_all()
    items = {}
    for t in T:
        c, plain, who, ask, go = note(t["id"])
        items[t["id"]] = {"cat": cat_of(t), "plain": plain or t.get("what") or "", "who": [NAMES[x] for x in who.split() if x in NAMES and x != "voice"], "ask": ask, "go": go, "every": "*" in who}
    ws = [{"id": w["id"], "name": w["name"], "emoji": w.get("emoji") or "🏭", "toon": "toon" in traits(w), "tools": shop(w, T),
           "stages": [{"name": s["name"], "emoji": s.get("emoji") or "", "persona": W.persona_id(s.get("persona") or "")} for s in w["stages"] if s.get("type", "ai") == "ai"]} for w in W.ws_list()]
    return {"cats": [{"id": a, "emoji": b, "name": c} for a, b, c in CATS], "items": items, "shops": ws, "skills": skills(), "people": W.agency_index()}


def plan(d: dict) -> dict:
    """Новый цех до создания: что в нём будет работать и что ещё можно подключить"""
    T = {t["id"]: t for t in W.tools_all()}
    v = shop(dict(d, id=d.get("id") or ""), list(T.values()))
    row = lambda k, x: {"id": k, "name": T[k]["name"].split(" (")[0].split(" — ")[0], "emoji": T[k]["emoji"], "plain": note(k)[1], "ask": note(k)[3], "state": T[k]["state"], "auto": bool(T[k].get("install")), **x}
    return {"on": [row(k, x) for k, x in v.items() if x["use"] in ("pin", "auto") and k in T], "fit": [row(k, x) for k, x in v.items() if x["use"] == "fit"], "off": [row(k, x) for k, x in v.items() if x["use"] == "off"]}


def put(wid: str, tid: str, act: str, text: str = "") -> dict:
    """Кнопки «Подключить к цеху», «Отключить», «Как раньше» (auto)"""
    w = W.ws_get(wid)
    T = {t["id"]: t for t in W.tools_all()}
    sk = tid[6:] if tid.startswith("skill:") else ""
    if not w or tid not in T and not (sk and re.fullmatch(r"[\w\-]{2,60}", sk) and any(n.startswith(sk) for n in W._skills())):
        return {"ok": False, "msg": "Такого инструмента или цеха нет"}
    name = f"Навык {sk}" if sk else T[tid]["name"].split(" (")[0].split(" — ")[0]
    pins, off, notes = [t for t in w.get("tools") or [] if t != tid], [t for t in w.get("tools_off") or [] if t != tid], dict(w.get("tool_notes") or {})
    notes.pop(tid, None)
    if act == "on":
        more = [x for x in WITH.get(tid, []) if x in T]
        pins += [tid] + [x for x in more if x not in pins]
        off = [t for t in off if t not in more]
        if text.strip():
            notes[tid] = re.sub(r"\s+", " ", text).strip()[:400]
    elif act == "off":
        if tid == "ffmpeg":
            return {"ok": False, "msg": "Без монтажа ffmpeg цех не соберёт ролик, его отключать нельзя"}
        off.append(tid)
    W.ws_update(wid, {"tools": pins, "tools_off": off, "tool_notes": notes})
    if act == "off":
        return {"ok": True, "msg": f"«{w['name']}»: {name} — не используется"}
    if act != "on":
        return {"ok": True, "msg": f"«{w['name']}»: {name} — на усмотрение сотрудников"}
    t = T.get(tid) or {}
    tail = "" if sk or t.get("state") == "ok" else ". Осталось вписать ключ — на карточке инструмента" if tid in KEYED else ". Ставлю его, это займёт несколько минут" if t.get("install") else ". На этом ПК его поставить нельзя: " + (t.get("msg") or "не хватает железа")
    return {"ok": True, "msg": f"«{w['name']}»: {name} подключён, начнёт работать со следующего этапа{tail}"}


def person(wid: str, i: int, pid: str) -> dict:
    """Специалист на этап цеха"""
    w = W.ws_get(wid)
    ai = [s for s in (w or {}).get("stages") or [] if s.get("type", "ai") == "ai"]
    if not w or not 0 <= i < len(ai) or pid and pid not in W.SPECIALISTS:
        return {"ok": False, "msg": "Такого этапа или специалиста нет"}
    ai[i]["persona"] = pid
    W.ws_update(wid, {"stages": w["stages"]})
    return {"ok": True, "msg": f"«{w['name']}», этап «{ai[i]['name']}»: " + (f"работает «{W.SPECIALISTS[pid][1]}»" if pid else "без специалиста")}


def head(w: dict, kind: str) -> str:
    """В задание сотруднику: инструменты, которые владелец подключил к этому цеху, — первыми и с его пожеланием"""
    notes, out = w.get("tool_notes") or {}, []
    T = {t["id"]: t for t in W.tools_all()}
    for tid in w.get("tools") or []:
        t = T.get(tid)
        if tid.startswith("skill:"):
            f = next((W.SKILLS_DIR / n / "SKILL.md" for n in W._skills() if n.startswith(tid[6:])), None)
            if f:
                out.append(f"- 🧠 Навык {tid[6:]}: прочитай {f} и работай по нему, где он подходит этапу." + (f" ПОЖЕЛАНИЕ ВЛАДЕЛЬЦА: {notes[tid]}" if notes.get(tid) else ""))
            continue
        ks = W.ROUTE.get(tid, ("", ""))[0]
        if t and t["work"] and (not kind or not ks or kind in ks.split()):
            out.append(f"- {t['emoji']} {t['name'].split(' (')[0]}" + (f" — ПОЖЕЛАНИЕ ВЛАДЕЛЬЦА: {notes[tid]}" if notes.get(tid) else ""))
    return ("Подключены к этому цеху — бери их в первую очередь везде, где они подходят этапу (как пользоваться — ниже в списке):\n" + "\n".join(out) + "\n\nВесь склад:\n") if out else ""
