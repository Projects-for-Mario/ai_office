"""ИИ-студия: цеха-конвейеры из любых этапов.

Цех (workshops/<id>/workshop.json) — что делаем, для каких площадок и по каким этапам. Каждый ролик — карточка
(workshops/<id>/items/<item>/item.json), которая идёт по этапам. ИИ-этап делает сотрудник (Claude Code) прямо в папке
ролика, пользуясь складом инструментов (workshops/_tools). Этап с «одобрением» ждёт владельца. Этап «публикация»
выкладывает final.mp4 в TikTok / YouTube в ближайшее время из расписания цеха.

Подключается из office.py: studio_ws.setup(globals()); studio_ws.start()."""
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

O: dict = {}                    # глобальные имена office.py (log, tt_run, yt_run, TT_LOCK, read_settings …)
BASE = Path(__file__).resolve().parent
WS = BASE / "workshops"
TOOLS = WS / "_tools"
import pack_loader as PACK          # зашифрованный пакет ролей и навыков (pk/bundle.bin)
P5B = (BASE / "tools" / "g1") if (BASE / "tools" / "g1").exists() else (BASE / "tools" / "p5brush")          # p5.brush: рисунок «от руки» → PNG/MP4
CSK = BASE / "tools" / "contentskills"   # ContentSkills (blotato): видеоредактор для агентов, темы, эффекты, субтитры
LOCK = threading.RLock()
NOWIN = 0x08000000 if os.name == "nt" else 0
DETACH = (0x00000008 | 0x00000200 | NOWIN) if os.name == "nt" else 0     # DETACHED_PROCESS | NEW_PROCESS_GROUP
STATE = {"started": False, "msg": "", "setup": "", "designs": {}, "publishing": set()}
STAGE_TIMEOUT = 100 * 60
ID_RE = re.compile(r"^[a-z0-9_]{2,30}$")
ITEM_RE = re.compile(r"^[0-9a-z\-]{6,40}$")


def log(msg: str):
    try:
        O["log"]("🏭 " + msg)
    except Exception:
        pass


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def cfg() -> dict:
    try:
        return O["read_settings"](O["SETTINGS"])
    except Exception:
        return {}


def rj(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def wj(p: Path, data):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for i in range(10):                      # Windows: файл могли на миг открыть (антивирус/чтение) — os.replace даёт WinError 5
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            time.sleep(0.1 + i * 0.1)
    try:                                      # в крайнем случае — прямая запись, лишь бы не потерять данные
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:                                   # родной Windows API — без запуска tasklist.exe на каждый тик
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            h = k.OpenProcess(0x1000, False, int(pid))     # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ctypes.get_last_error() == 5        # ERROR_ACCESS_DENIED → процесс есть
            try:
                code = wintypes.DWORD()
                if k.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259               # STILL_ACTIVE
                return True
            finally:
                k.CloseHandle(h)
        except Exception:
            try:
                r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True,
                                   creationflags=NOWIN, errors="replace")
                return str(pid) in (r.stdout or "")
            except Exception:
                return True                                # не смогли проверить — считаем живым, чтобы не плодить дубли
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_tree(pid: int):
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=NOWIN, timeout=20)
        except Exception:
            try:
                import ctypes
                k = ctypes.WinDLL("kernel32", use_last_error=True)
                h = k.OpenProcess(0x0001, False, int(pid))     # PROCESS_TERMINATE
                if h:
                    k.TerminateProcess(h, 1)
                    k.CloseHandle(h)
            except Exception:
                pass
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


# ======================================================================= склад инструментов

def studio_py() -> Path:
    return TOOLS / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def tts_py() -> Path:
    return BASE / "tts" / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def remotion_dir() -> Path:
    return Path(cfg().get("REMOTION_DIR", str(BASE / "remotion_studio")))


def sculta_dir() -> Path:
    return TOOLS / "sculta"


def sculta_bin() -> Path:
    d = sculta_dir() / "node_modules" / ".bin"
    return d / ("sculta-3d.cmd" if os.name == "nt" else "sculta-3d")


# ======================================================================= видеокарта и Blender
GPU: dict = {}


def gpu_info() -> dict:
    """Какая видеокарта на ПК (NVIDIA — по nvidia-smi). Кэш на час."""
    if GPU.get("at", 0) > time.time() - 3600:
        return GPU
    info = {"nvidia": False, "name": "", "vram_gb": 0}
    smi = shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if os.name == "nt" and Path(r"C:\Windows\System32\nvidia-smi.exe").exists() else "")
    if smi:
        try:
            out = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], capture_output=True,
                                 text=True, timeout=15, creationflags=NOWIN).stdout.strip().splitlines()
            if out:
                name, mem = (out[0].split(",") + ["0"])[:2]
                info.update(nvidia=True, name=name.strip(), vram_gb=round(int(float(mem.strip() or 0)) / 1024, 1))
        except Exception:
            pass
    GPU.clear()
    GPU.update(info, at=time.time())
    return GPU


def blender_exe() -> Path | None:
    d = BASE / "tools" / "blender"
    if not d.exists():
        return None
    exe = "blender.exe" if os.name == "nt" else "blender"
    return next((p for p in sorted(d.glob(f"*/{exe}"), reverse=True)), None) or (d / exe if (d / exe).exists() else None)


BLENDER_GPU_PY = r'''"""Подключить видеокарту в Blender. В начале своего скрипта сцены:
    exec(open(r"<путь к этому файлу>", encoding="utf-8").read()); setup_render(scene, engine="EEVEE", fps=30)
engine: "EEVEE" — быстро и красиво (мультики, 2D/2.5D, toon), "CYCLES" — фотореалистичнее, медленнее (GPU OptiX/CUDA)."""
import bpy


def setup_gpu():
    """Cycles: включаем все видеокарты (OptiX → CUDA → HIP → oneAPI). EEVEE видеокарту берёт сам."""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("OPTIX", "CUDA", "HIP", "ONEAPI", "METAL"):
            try:
                prefs.compute_device_type = kind
                prefs.get_devices()
                devs = [d for d in prefs.devices if d.type == kind]
                if devs:
                    for d in prefs.devices:
                        d.use = d.type == kind
                    print("GPU:", kind, [d.name for d in devs])
                    return kind
            except Exception:
                continue
    except Exception as e:
        print("GPU: нет", e)
    return None


def setup_render(scene=None, engine="EEVEE", fps=30, w=1080, h=1920, samples=None, toon=False):
    scene = scene or bpy.context.scene
    names = [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    if engine.upper().startswith("EEVEE"):
        scene.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in names else "BLENDER_EEVEE"
        try:
            scene.eevee.taa_render_samples = samples or 64    # красивее и без зерна; сэмплы почти не едят ОЗУ
            scene.eevee.use_gtao = True                       # мягкое затенение в углах — объём и глубина
            for attr, val in (("use_soft_shadows", True), ("use_shadow_jitter_viewport", True),
                              ("use_bloom", True), ("taa_samples", 16)):
                try:
                    setattr(scene.eevee, attr, val)           # мягкие тени и лёгкое свечение — живая картинка
                except Exception:
                    pass
            try:
                scene.eevee.use_raytracing = False            # полная трассировка тяжёлая по VRAM — для мультика не нужна
            except Exception:
                pass
        except Exception:
            pass
    else:
        scene.render.engine = "CYCLES"
        kind = setup_gpu()
        scene.cycles.device = "GPU" if kind else "CPU"
        scene.cycles.samples = samples or 96
        scene.cycles.use_denoising = True
        try:
            scene.cycles.denoiser = "OPTIX" if kind == "OPTIX" else "OPENIMAGEDENOISE"
        except Exception:
            pass
    try:
        scene.render.use_simplify = True                      # меньше геометрии в памяти при рендере
        scene.render.simplify_subdivision_render = 2
    except Exception:
        pass
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = w, h, 100
    scene.render.fps = fps
    scene.render.image_settings.file_format = "PNG"
    scene.render.film_transparent = False
    scene.view_settings.view_transform = "Standard" if toon else "AgX" if "AgX" in [x.identifier for x in
        bpy.types.ColorManagedViewSettings.bl_rna.properties["view_transform"].enum_items] else "Filmic"
    if toon:                                   # мультяшный контур
        scene.render.use_freestyle = True
        try:
            scene.render.line_thickness = 2.0
        except Exception:
            pass
    return scene
'''


def _is_cartoon(w: dict) -> bool:
    """Мультяшный ли цех (как isCartoon во фронте) — к нему применяется выбор стиля."""
    if (w.get("hero") or {}).get("on"):
        return True
    txt = " ".join([w.get("name") or "", w.get("goal") or "", w.get("style") or ""] +
                   [(s.get("name") or "") + " " + (s.get("do") or "") for s in w.get("stages", [])])
    return bool(re.search(r"мульт|анимац|персонаж|cartoon|герой", txt, re.I))


# Добавляется к промпту этапа рисовки/анимации для стилей, которые рендерятся на видеокарте.
_GPU_RENDER_DIRECTIVE = (
    "\n# ⚙️ Объёмный 3D-мультик в Blender на ВИДЕОКАРТЕ (EEVEE)\n"
    "Этот цех делает НАСТОЯЩИЙ объёмный 3D-мультик в Blender, а не плоскую 2D-рисовку. НЕ рисуй кадры на процессоре "
    "через cairo/Pillow. Работай скриптом Blender без окна (blender -b -P scene.py) — считает видеокарта.\n"
    f"- В начале скрипта: exec(open(r\"{TOOLS / 'blender_gpu.py'}\", encoding=\"utf-8\").read()); "
    "setup_render(bpy.context.scene, engine=\"EEVEE\", fps=30) — включает видеокарту и экономный режим памяти.\n"
    "- Герой — объёмная 3D-модель: бери из hero/hero.blend цеха (append), заново не моделируй; если её нет — "
    "смоделируй один раз (простые формы: сферы/капсулы, toon-материал) и сохрани в hero/hero.blend.\n"
    "- Сцены объёмные: пол/стены/реквизит простыми 3D-формами, фон не пустой (окружение в тему ролика), "
    "движение камеры для ощущения объёма.\n"
    "- КРАСОТА КАРТИНКИ (это важно, делай аккуратно):\n"
    "  • Свет: трёхточечный и мягкий (key + fill + rim/контровой сзади для ободка света на герое), area-лампы с мягкой тенью, "
    "лёгкое затенение в углах (GTAO уже включён). Плоский свет в лоб — плохо.\n"
    "  • Формы: сглаживай поверхности (bpy.ops.object.shade_smooth), скругляй острые края (модификатор Bevel), "
    "без угловатых граней там, где их быть не должно.\n"
    "  • Материалы: аккуратные Principled BSDF — кожа с лёгким Subsurface, ткань/пластик с правильной шероховатостью и бликом; "
    "не чисто плоская заливка, а с мягким объёмным затенением.\n"
    "  • Камера: чуть портретный ракурс, лёгкая глубина резкости (DoF) с фокусом на герое, фон мягко размыт.\n"
    "  • Цвет: приятная гамма, мягкий контраст; сэмплов хватает (64), картинка без зерна и без «лесенки» на краях.\n"
    "  • Персонаж живой: выразительная поза и мимика, лёгкая анимация (не статика).\n"
    "- БЕРЕГИ ПАМЯТЬ (на ПК её мало, иначе рендер убьёт нехватка памяти): рендери ПО ОДНОЙ сцене, кадры сразу в frames/; "
    "после каждой сцены очищай данные (удаляй объекты + bpy.ops.outliner.orphans_purge(do_recursive=True)); не держи все "
    "кадры в памяти; тяжёлые текстуры не грузи (бери цвет/материал); разрешение ровно 1080×1920; один процесс Blender за раз.\n"
    "- Сначала отрендери 2–3 проверочных кадра и посмотри их, потом весь ролик. Собери ffmpeg h264_nvenc (видеокарта): "
    "озвучка, тихая музыка без авторских прав, крупные субтитры. Итог: final.mp4 + cover.jpg (яркий кадр с героем).\n"
    "- Если Blender ещё не установлен — напиши об этом, офис поставит его сам.\n"
)


STYLE_PRESETS = [
    {"id": "cartoon", "emoji": "🧊", "name": "Объёмный 3D", "engine": "blender",
     "desc": "Мягкий 3D-мультяшный стиль на видеокарте: большая голова, крупные глаза, toon-свет, тёплые цвета — как в анимационных студиях.",
     "prompt": "Объёмный мультяшный стиль (3D toon): мягкие округлые формы, большая голова, большие выразительные глаза, toon-материал с 2–3 ступенями тени, тёплый мягкий свет, 3–4 насыщенных цвета, лёгкий контур."},
    {"id": "anime", "emoji": "🗾", "name": "Аниме 3D", "engine": "blender",
     "desc": "Аниме на видеокарте: cell-shading, большие блестящие глаза, острые причёски, чёткие тени.",
     "prompt": "Стиль аниме (3D cell-shading): большие блестящие глаза, острые пряди волос, клеточная закраска с чёткими границами теней, тонкий контур (freestyle), выразительные позы и эмоции."},
    {"id": "clay", "emoji": "🟠", "name": "Пластилин", "engine": "blender",
     "desc": "Пластилиновая анимация на видеокарте: объёмные фигурки, мягкий свет, округлые формы с фактурой пластилина.",
     "prompt": "Пластилиновый стиль (claymation): округлые объёмные формы с мягкими бликами, фактура пластилина (лёгкая шероховатость, отпечатки пальцев), тёплый мягкий свет, уютные цвета."},
    {"id": "flat", "emoji": "⬜", "name": "Плоский 3D", "engine": "blender",
     "desc": "Плоский чистый стиль на видеокарте: простые формы, ровные заливки, flat-свет без градиентов.",
     "prompt": "Плоский (flat) стиль в 3D: простые геометричные формы, ровные однотонные материалы без бликов (flat/emission shading), тонкий контур, глаза-точки, минимум деталей — чисто и современно."},
    {"id": "studio2d", "emoji": "🖼", "name": "Параллакс 2.5D", "engine": "blender",
     "desc": "Слоистый 2.5D на видеокарте: персонажи и фоны — плоскости на разной глубине, параллакс, движение камеры, мягкий свет, размытие движения.",
     "prompt": "Слоистый 2.5D-стиль (в Blender): персонажи и фоны — плоскости-слои на разной глубине для параллакса, плавные наезды камеры, мягкий свет и лёгкая виньетка, motion blur, частицы (пыль, искры) где уместно."},
    {"id": "classic", "emoji": "🎨", "name": "Рисованный мультик", "engine": "toon", "toon": "classic",
     "desc": "Классический 2D-мультфильм: живая мимика, жирный тёплый контур, губы по голосу, смена планов. Быстро и на любом ПК.",
     "prompt": "Классический рисованный мультфильм: сочные цвета, выразительная мимика и жесты, комедийный тайминг."},
    {"id": "anime2d", "emoji": "🌸", "name": "Аниме", "engine": "toon", "toon": "anime",
     "desc": "Рисованное аниме: большие блестящие глаза, тонкий контур, чёткие тени.",
     "prompt": "Рисованное аниме: крупные планы глаз, сильные эмоции, драматичные паузы, speedlines в напряжённых местах."},
    {"id": "soft", "emoji": "🧸", "name": "Мягкий", "engine": "toon", "toon": "soft",
     "desc": "Без контуров, мягкие объёмные тени и свечение — для малышей и добрых историй.",
     "prompt": "Мягкий детский мультфильм: округлые герои-зверята, тёплый свет, добрый юмор, понятная мораль без нравоучений."},
    {"id": "flat2d", "emoji": "🟦", "name": "Плоский", "engine": "toon", "toon": "flat",
     "desc": "Современная плоская графика: чистые заливки, глаза-точки, минимум деталей.",
     "prompt": "Современная плоская графика: 3–4 цвета в кадре, чистая композиция, лаконичный юмор."},
    {"id": "comic", "emoji": "💥", "name": "Комикс", "engine": "toon", "toon": "comic",
     "desc": "Страница комикса: жирные контуры, точки-растр, надписи-взрывы «БАМ!».",
     "prompt": "Комикс / поп-арт: яркие насыщенные цвета, частые крупные планы, fx boom со словами-взрывами, speedlines на ударах."},
    {"id": "pixel", "emoji": "👾", "name": "Пиксель-арт", "engine": "toon", "toon": "pixel",
     "desc": "Ретро-игра: крупные пиксели и ограниченная палитра.",
     "prompt": "Ретро-игра 8–16 бит: простые силуэты, контрастные цвета, отсылки к играм (жизни, уровни, боссы) — без чужих персонажей."},
    {"id": "doodle", "emoji": "✏️", "name": "Дудл", "engine": "toon", "toon": "doodle",
     "desc": "Нарисовано ручкой в тетради: живые неровные линии и штриховка.",
     "prompt": "Скетч от руки: простые герои, весёлая небрежность, школьно-тетрадное настроение."},
    {"id": "stickman", "emoji": "🏃", "name": "Стикман", "engine": "toon", "toon": "stickman",
     "desc": "Человечки из палочек — чистая динамика и юмор жестов.",
     "prompt": "Стикман: юмор держится на позах, движении и тайминге; простые фоны (gradient, burst, park)."},
    {"id": "cutout", "emoji": "✂️", "name": "Аппликация", "engine": "toon", "toon": "cutout",
     "desc": "Вырезано из цветной бумаги: слои с тенями, как театр из картона.",
     "prompt": "Бумажная аппликация: спокойные тёплые цвета, простые формы, уютный театральный тон."},
    {"id": "watercolor", "emoji": "🖌️", "name": "Акварель", "engine": "toon", "toon": "watercolor",
     "desc": "Нежная акварель на бумаге — для сказок и добрых историй.",
     "prompt": "Акварельная сказка: мягкие пастельные цвета, природа, неторопливый добрый ритм."},
    {"id": "noir", "emoji": "🕵️", "name": "Нуар", "engine": "toon", "toon": "noir",
     "desc": "Чёрно-белый детектив: тени, контраст, драма.",
     "prompt": "Чёрно-белый нуар: детективная ирония, ночь, дождь, крупные планы; цвета героев выбирай контрастные по светлоте."},
    {"id": "neon", "emoji": "🌃", "name": "Неон", "engine": "toon", "toon": "neon",
     "desc": "Ночной неон: свечение, фиолетово-синий город.",
     "prompt": "Неоновая ночь: night_city, lab, space; светлая одежда героев, киберпанк-настроение."},
]
STYLE_IDS = {x["id"] for x in STYLE_PRESETS}


def style_preset_of(w: dict) -> dict:
    pid = w.get("style_preset") or default_style(w)
    return next((x for x in STYLE_PRESETS if x["id"] == pid), None) or next(x for x in STYLE_PRESETS if x["id"] == "classic")


def _blender_stages(w: dict) -> bool:
    return any("blender" in (x.get("do") or "").lower() for x in w.get("stages", []))


def default_style(w: dict) -> str:
    """Стиль, когда владелец его не выбирал: рисованный мультик; 3D — только если этапы цеха сами написаны под Blender."""
    if not _blender_stages(w):
        return "classic"
    return "studio2d" if any("2.5d" in (x.get("do") or "").lower() for x in w.get("stages", [])) else "cartoon"


def is_toon(w: dict) -> bool:
    """Цех рисует мультики встроенным 2D-движком toon.py."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return False
    return _is_cartoon(w) and style_preset_of(w).get("engine") == "toon"


def _cartoon_strict(w: dict) -> bool:
    """Точно мультики (а не ролики, где в тексте этапа просто мелькнуло слово «герой» или «персонаж»)."""
    txt = " ".join([w.get("name") or "", w.get("goal") or ""] + [x.get("name") or "" for x in w.get("stages", [])])
    return bool((w.get("hero") or {}).get("on") or re.search(r"мульт(?!и-?(язы|медиа|форм))|cartoon|аниме", txt, re.I))


def migrate_styles():
    """Один раз: форма настроек раньше сама записывала цеху стиль «cartoon» (3D из примитивов), хотя владелец его не выбирал,
    а этапы написаны под рисованный мультик. Противоречивое задание и дало провал качества — возвращаем рисованный стиль."""
    for w in ws_list():
        if w.get("style_v2"):
            continue
        w["style_v2"] = True
        if w.get("style_preset") == "cartoon" and not _blender_stages(w) and not (hero_dir(w["id"]) / "hero.blend").exists() and _cartoon_strict(w):
            w["style_preset"] = "classic"
            log(f"{w['name']}: стиль переключён на «Рисованный мультик» (новый движок). Вернуть 3D — в «Оформлении» цеха")
        ws_save(w)


def style_engine(w: dict) -> str:
    """Движок выбранного стиля: 'blender' (видеокарта) или '2d' (процессор)."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return "2d"
    return style_preset_of(w).get("engine") or "2d"


def style_preset_prompt(w: dict) -> str:
    if not w.get("style_preset") and not _cartoon_strict(w):
        return ""
    p = style_preset_of(w)
    look = f"\n# Стиль мультиков цеха — «{p['name']}»\n{p['prompt']}\n"
    return (_GPU_RENDER_DIRECTIVE + look) if p.get("engine") == "blender" else look


def free_mem_mb() -> int:
    """Сколько свободной оперативной памяти (МБ). 0 — если не удалось измерить (тогда не ограничиваем)."""
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS()
            m.dwLength = ctypes.sizeof(MS)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return int(m.ullAvailPhys // (1024 * 1024))
        else:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def builtin_tools() -> list[dict]:
    sp, tp, rd = studio_py(), tts_py(), remotion_dir()
    ytpy = ""
    try:
        ytpy = str(O["_ytdlp_py"]())
    except Exception:
        pass
    return [
        {"id": "ffmpeg", "emoji": "🎞", "name": "Монтаж ffmpeg", "ok": bool(shutil.which("ffmpeg")),
         "what": "резка, склейка, масштаб 9:16, наложение звука/музыки/субтитров/картинок, ускорение, кадры",
         "how": "ffmpeg и ffprobe есть в PATH."},
        {"id": "python_media", "emoji": "🐍", "name": "Python для медиа", "ok": sp.exists(),
         "what": "рисование кадров (Pillow), анимация кадр за кадром, numpy, moviepy, requests",
         "how": f'"{sp}" — Python 3.11 студии с pillow, numpy, moviepy, requests, edge-tts, faster-whisper. '
                f"Свои пакеты ставь только туда: \"{sp}\" -m pip install <пакет>."},
        {"id": "toon", "emoji": "🎨", "name": "Мультяшный движок toon.py", "ok": sp.exists() and toon_ready(),
         "what": "рисованные 2D-мультики целиком: персонажи (люди, звери, роботы) с мимикой, позами и губами по голосу, 17 фонов, "
                 "12 стилей, камера и смена планов, эффекты, субтитры по словам, музыка и звуки. Описываешь ролик в movie.json — движок рисует",
         "how": f'"{sp}" "{TOOLS / "toon.py"}" docs — полная инструкция; check | chars | sheet | render movie.json --out final.mp4'},
        {"id": "voice", "emoji": "🎙", "name": "Озвучка edge-tts", "ok": sp.exists(),
         "what": "живые голоса Microsoft (нужен интернет): ru-RU-DmitryNeural, ru-RU-SvetlanaNeural, ru-RU-DariyaNeural, "
                 "uk-UA-OstapNeural, en-US-GuyNeural и др.; скорость и тон настраиваются",
         "how": f'"{sp}" "{TOOLS / "tts.py"}" --text-file реплика.txt --voice ru-RU-DmitryNeural --rate +5% '
                f"--pitch +0Hz --out реплика.mp3   (разные голоса = разные персонажи)"},
        {"id": "voice_clone", "emoji": "🧬", "name": "Клон голоса Chatterbox", "ok": tp.exists(),
         "what": "озвучка голосом из образца (5–15 сек wav), офлайн на видеокарте, медленно (~20 сек на 1 сек речи)",
         "how": f'"{tp}" "{TOOLS / "tts.py"}" --engine chatterbox --ref образец.wav --text-file t.txt --out t.wav'},
        {"id": "subs", "emoji": "💬", "name": "Распознавание речи (субтитры)", "ok": sp.exists(),
         "what": "текст и тайминги слов из видео/аудио → .srt/.json (faster-whisper, модель small)",
         "how": f'"{sp}" "{TOOLS / "transcribe.py"}" входное.mp4 --out subs.json --srt subs.srt --lang ru'},
        {"id": "remotion", "emoji": "🎬", "name": "Remotion (анимация на React)", "ok": (rd / "node_modules").exists(),
         "what": "анимированная графика, 2D-сцены, титры; рендер в mp4",
         "how": f"Проект: {rd} (там есть node_modules). Свою композицию делай в отдельной папке ролика, не ломая проект студии: "
                f"скопируй package.json/remotion.config, сделай ссылку node_modules → {rd}\\node_modules "
                f"(cmd /c mklink /J node_modules \"{rd}\\node_modules\"), рендер: npx remotion render <id> out.mp4."},
        {"id": "sculta", "emoji": "🧊", "name": "3D-модели Sculta (без видеокарты)", "ok": sculta_bin().exists(),
         "what": "быстрое 3D-моделирование без видеокарты: делает 3D-модели (.glb/.obj/.stl) и статичные картинки-превью "
                 "(4 вида или один ракурс). Лёгкая альтернатива Blender для реквизита, предметов и статичных 3D-кадров. "
                 "НЕ умеет анимацию и видео — для движения нужен ffmpeg/Remotion/Blender",
         "how": f'Язык модели узнать: "{sculta_bin()}" spec   (темы: "{sculta_bin()}" spec -t scene). '
                f'Собрать модель и превью: "{sculta_bin()}" eval --out деталь.glb --render превью.png --size 512 скрипт.sculta '
                f'(вид: --view quad|front|iso). Пример скрипта: part = box(1,1,0.6) | bevel(all,0.08,2) | color(0.2,0.6,1)'},
        {"id": "stock", "emoji": "🗂", "name": "Стоковые видео и фото Pixabay", "ok": bool(_pixabay()),
         "what": "бесплатные футажи/фото по ключевым словам (лицензия Pixabay — можно в соцсетях)",
         "how": "Ключ в переменной окружения PIXABAY_KEY (не выводи его). API: https://pixabay.com/api/videos/?key=…&q=…"},
        {"id": "download", "emoji": "⬇", "name": "Скачивание видео (yt-dlp)", "ok": bool(ytpy),
         "what": "скачать видео по ссылке (YouTube и др.) для нарезки/разбора — только то, что можно использовать",
         "how": f'"{ytpy}" -m yt_dlp -f "bv*[height<=1080]+ba/b" -o src.mp4 <ссылка>' if ytpy else "не найден"},
        {"id": "web", "emoji": "🌐", "name": "Поиск в интернете", "ok": True,
         "what": "тренды, факты, референсы, проверка идей", "how": "инструменты WebSearch и WebFetch."},
        {"id": "skills", "emoji": "🧠", "name": "Навыки Claude Code на этом ПК", "ok": bool(_skills()),
         "what": "готовые методики: " + (", ".join(_skills()[:40]) or "нет"),
         "how": "навыки подключаются сами по смыслу задачи; можно вызвать явно: /имя-навыка",
         "source": "https://github.com/Jakeschincariol/youtube-agent-skill"},
        {"id": "openmontage", "emoji": "🎥", "name": "OpenMontage (видеостудия для Claude Code)", "ok": _om().exists(),
         "what": "полный цикл видео по этапам: разбор референса, сценарий, озвучка (ElevenLabs/Piper), субтитры по словам, "
                 "Remotion-сборка, нарезка длинных видео, перевод и дубляж",
         "how": f"папка {_om()} — свои инструкции в README/AGENTS.md, venv внутри; ключи в его .env (не читать)",
         "source": "https://github.com/calesthio/OpenMontage"},
        {"id": "mpt", "emoji": "🖨", "name": "MoneyPrinterTurbo", "ok": _mpt().exists(),
         "what": "ролик «текст → стоковые кадры + озвучка + субтитры» одной командой (API на 127.0.0.1)",
         "how": f"папка {_mpt()}, офис запускает его сам (видеостудия)", "source": "https://github.com/harry0703/MoneyPrinterTurbo"},
        {"id": "agency", "emoji": "👥", "name": "Библиотека специалистов", "ok": bool(agency_index()),
         "what": f"{len(agency_index())} готовых ролей-экспертов (TikTok-стратег, монтажёр коротких видео, сторителлер, "
                 "бренд-дизайнер, гейм-дизайнер…) — сотрудник этапа может работать «в роли» специалиста",
         "how": "в настройках этапа выбери «специалиста» — его методика добавится в инструкцию сотрудника",
         "source": ""},
        {"id": "contentskills", "emoji": "🎬", "name": "ContentSkills — видеоредактор для ИИ (темы, эффекты, субтитры, раскадровка)",
         "ok": (CSK / ".tools").exists() and (CSK / "package.json").exists(),
         "what": "полноценный монтаж шортсов агентом: 17 тем (comic, gta6, tech, horror, chalkboard…), десятки эффектов, 6 стилей "
                 "субтитров, 3D, графики, переходы, 29 звуков, раскадровка с одобрением, проверка качества готового ролика, "
                 "ролики без лица с локальной озвучкой (английский). Скиллы: make-video, quality-check, viral-hooks, post-writer и др.",
         "how": f'работай в папке {CSK}: сначала прочитай {CSK / "AGENTS.md"} и нужный скилл в {CSK / "skills"} (make-video — главный); '
                f'команды — npm run … в этой папке (make, cut, transcribe, check, qa, dashboard). Готовые ролики копируй в папку ролика цеха. '
                f'Платные части (generate через kie.ai, публикация через Blotato) НЕ используй. Озвучка встроенным голосом — только английский: '
                f'для русской речи бери edge-tts/свой голос со склада и подавай как свою озвучку. Если ok=false — установку запускают со склада.',
         "source": "https://github.com/blotato/contentskills"},
        {"id": "p5brush", "emoji": "🖌", "name": "Рисунок «от руки» (акварель, карандаш, тушь, штриховка)",
         "ok": (P5B / "node_modules" / "puppeteer-core").exists(),
         "what": "живая рисованная графика и анимация: карандаши, уголь, маркеры, акварельные заливки с растёканием, штриховка, "
                 "векторные поля; фоны, заставки, «рисуется на глазах», иллюстрации для мультиков и шортсов → PNG или MP4",
         "how": f'node "{P5B / "render.mjs"}" скетч.js out.mp4 --w 1080 --h 1920 --fps 30 --seconds 6   (out.png — одна картинка, финальный кадр). '
                f'Скетч: const CONFIG={{w,h,fps,seconds,seed,bg,accumulate}}; function draw(brush,t,i,W,H){{…}} (+ необязательный setup(brush,W,H)); '
                f'кадр очищается сам (accumulate:true — рисунок копится). API — {P5B / "API.md"} (раздел Standalone + Shared API), '
                f'пример — {P5B / "examples" / "watercolor_sun.js"}. Рендер ~0.5 сек на кадр 1080×1920 — для длинных сцен делай короткие петли или PNG + ffmpeg. '
                f'Если ok=false: в папке {P5B} выполни npm install.',
         "source": "https://github.com/acamposuribe/p5.brush"},
        {"id": "hyperframes", "emoji": "🧩", "name": "HyperFrames (ролик из слов, графика и анимация из HTML → видео)",
         "ok": any("hyperframes" in x for x in _skills()),
         "what": "ролик по текстовому описанию, анимированные титры, инфографика, моушн-дизайн на HTML/CSS/JS с рендером в mp4; "
                 "сотни готовых блоков (registry) и подбор музыки/медиа (media-use)",
         "how": f"npx --yes hyperframes@latest (команды: --help); инструкции — скиллы hyperframes* в {SKILLS_DIR}; "
                f"проекты — в папке ролика. Если ok=false — установка со склада (нужен Node.js 22+)",
         "source": "https://github.com/heygen-com/hyperframes"},
        {"id": "remotion_skills", "emoji": "🎞", "name": "Скиллы Remotion (анимации кодом, субтитры «каждое слово под голос»)",
         "ok": any(x.startswith("remotion") for x in _skills()),
         "what": "официальные инструкции от создателей Remotion: как правильно делать анимации, переходы, графики, "
                 "субтитры с подсветкой слова под голос, рендер — агент делает ролики в Remotion без ошибок новичка",
         "how": f"прочитай SKILL.md скилла remotion-best-practices в {SKILLS_DIR} и нужные rules/*.md (субтитры — captions); "
                f"проект Remotion офиса — {remotion_dir()}",
         "source": "https://github.com/remotion-dev/skills"},
        {"id": "video_effects", "emoji": "✨", "name": "Эффекты для видео «говорю в камеру» (больше 50 эффектов)",
         "ok": (VFX / "SKILL.md").exists(),
         "what": "находит лицо, вырезает человека из комнаты, кладёт графику за спину и следит, чтобы ничего не закрывало лицо. "
                 "Например: glass-widgets — стеклянные виджеты вокруг головы; orbit — ролики кружат вокруг; spotlight — свет гаснет, "
                 "человек в луче; tap — кнопка «Подписаться» жмётся сама; checklist — чек-лист под подбородком; reject-stamp — штамп «нет». "
                 "Можно по времени: «orbit с 3 по 6 секунду». Рендер 1080p, звук не меняется, субтитров нет — их делает этап субтитров",
         "how": f"прочитай {VFX / 'SKILL.md'} и делай по нему; работай из папки {VFX}. Окружение уже готово — scripts/setup.sh НЕ запускай, "
                f"Python скилла: {VFX / '.venv' / 'Scripts' / 'python.exe'}. Сначала проверка кадров (--still), потом рендер; "
                f"результат — *_effects.mp4 рядом с исходником, звук не меняется",
         "source": "https://github.com/Vibha-Ramprakash/claude-video-effects"},
        {"id": "ffmpeg_skill", "emoji": "🎬", "name": "FFmpeg Skill (локальный монтаж: нарезка, субтитры, звук, формат — без ключей)",
         "ok": (FFSKILL / "SKILL.md").exists(),
         "what": "42 локальных ffmpeg-инструмента для агента: нарезка и склейка, кадрирование 9:16/1:1, субтитры, нормализация громкости, "
                 "экспорт под площадки. Агент сам проверяет результат. Без облака и API-ключей — только ffmpeg на твоём ПК",
         "how": f"прочитай {FFSKILL / 'SKILL.md'} и делай по нему; проверка возможностей — python3 {FFSKILL / 'scripts' / '_contract.py'} doctor. "
                f"Если ok=false — установка со склада (скачает скилл и поставит ffmpeg)",
         "source": "https://github.com/kajisho5/ffmpeg-skill"},
        {"id": "blender", "emoji": "🧊", "name": "Blender — 3D и качественное 2D на видеокарте",
         "ok": bool(blender_exe()),
         "what": "настоящие 3D-мультики (модели, свет, камера, анимация, мягкие тени), мультяшный toon-стиль с контуром, "
                 "2D «как в студии»: Grease Pencil или 2.5D — картинки персонажей на слоях с параллаксом, камерой, светом, "
                 "размытием движения и частицами. Рендер на видеокарте",
         "how": f'"{blender_exe() or "blender.exe"}" -b -P сцена.py -- (без окна). В начале сцена.py: '
                f'exec(open(r"{TOOLS / "blender_gpu.py"}", encoding="utf-8").read()); setup_render(bpy.context.scene, engine="EEVEE", fps=30) '
                f'— EEVEE для мультиков (быстро), CYCLES для красоты (OptiX). Кадры → PNG в frames/, потом ffmpeg'
                f'{" -c:v h264_nvenc -preset p5 -cq 19" if gpu_info().get("nvidia") else " -c:v libx264 -crf 18"} -pix_fmt yuv420p. '
                f"Сначала отрендери 2–3 кадра (--render-frame) и посмотри их, потом весь ролик. Модель героя — hero/hero.blend "
                f"(append), не моделируй заново. Если ok=false — установка со склада (Blender 4.5 LTS, без прав администратора)",
         "source": "https://www.blender.org"},
        {"id": "gpu", "emoji": "🎮", "name": "Видеокарта", "ok": True,
         "what": (f"{gpu_info().get('name')} ({gpu_info().get('vram_gb')} ГБ)" if gpu_info().get("nvidia") else "NVIDIA не найдена — рендер на процессоре"),
         "how": ("кодируй видео ffmpeg -c:v h264_nvenc -preset p5 -cq 19 (в разы быстрее), Blender — EEVEE/Cycles OptiX, "
                 "распознавание речи — на видеокарте само" if gpu_info().get("nvidia") else "ffmpeg -c:v libx264 -preset veryfast")},
        {"id": "publish", "emoji": "📤", "name": "Публикация TikTok / YouTube", "ok": True,
         "what": "этап «Публикация» сам выкладывает final.mp4 по расписанию цеха (вход в аккаунты — в настройках цеха)",
         "how": "ничего делать не нужно: положи final.mp4 и publish.json {title, description, hashtags}."},
    ]


AGENCY = {"index": None}


def agency_index() -> list[dict]:
    """Библиотека ролей-специалистов: читается из зашифрованного пакета pk/bundle.bin (на диск не распаковывается)."""
    if AGENCY["index"] is not None:
        return AGENCY["index"]
    out = []
    for name in PACK.names("roles/"):
        head = PACK.get(name).decode("utf-8", errors="replace")[:1500]
        m = re.search(r"^name:\s*(.+)$", head, re.M)
        ds = re.search(r"^description:\s*(.+)$", head, re.M)
        em = re.search(r"^emoji:\s*(.+)$", head, re.M)
        pid = Path(name).stem
        out.append({"id": pid, "name": (m.group(1).strip() if m else pid),
                    "description": (ds.group(1).strip() if ds else "")[:220], "emoji": (em.group(1).strip() if em else "👤")})
    AGENCY["index"] = out
    return out


def persona_text(pid: str) -> str:
    if not pid or not re.fullmatch(r"[\w\-]+", pid):
        return ""
    raw = PACK.get(f"roles/{pid}.md")
    if raw is None:
        return ""
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"^---.*?---\s*", "", t, flags=re.S)
    return t[:3500]


def _skills() -> list[str]:
    d = Path.home() / ".claude" / "skills"
    try:
        return sorted(x.name for x in d.iterdir() if x.is_dir() and (x / "SKILL.md").exists())
    except Exception:
        return []


def _om() -> Path:
    return Path(cfg().get("OPENMONTAGE_DIR", r"F:\YouTube Cloud\OpenMontage"))


def _mpt() -> Path:
    try:
        return O["mpt_dir"]()
    except Exception:
        return BASE / "tools" / "MPT"


def _pixabay() -> str:
    try:
        return O["pixabay_key"]() or ""
    except Exception:
        return ""


INSTALLABLE = {"blender", "voice_clone", "contentskills", "hyperframes", "remotion_skills", "video_effects", "ffmpeg_skill", "find_skills", "sculta"}
TESTABLE = {"p5brush"}


def tools_all() -> list[dict]:
    extra = rj(TOOLS / "tools.json", []) or []
    for t in extra:
        t.setdefault("emoji", "🧩")
        t["ok"] = bool(t.get("ok", True)) and (not t.get("path") or Path(t["path"]).exists())
        t["custom"] = True
    out = builtin_tools() + extra
    for t in out:
        t["install"] = t.get("id") in INSTALLABLE and not t.get("ok")
        t["test"] = t.get("id") in TESTABLE and bool(t.get("ok"))
    return out


def tools_text() -> str:
    return "\n".join(f"- {t['emoji']} {t['name']}: {t['what']}. Как: {t['how']}" for t in tools_all() if t.get("ok"))


TTS_PY_MARK = 1
TTS_PY = r'''"""Озвучка для цехов: edge-tts (по умолчанию), chatterbox (клон голоса), ElevenLabs или OpenAI TTS.
После синтеза — студийная обработка: срез гула, лёгкая компрессия, громкость -16 LUFS, 48 кГц (--raw — без неё).
Многоязычные голоса (en-US-AndrewMultilingualNeural и др.) говорят по-русски живее обычных — подбирай на слух."""
import argparse, asyncio, os, subprocess, sys
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--text"); p.add_argument("--text-file"); p.add_argument("--out", required=True)
p.add_argument("--voice", default="ru-RU-DmitryNeural"); p.add_argument("--rate", default="+0%"); p.add_argument("--pitch", default="+0Hz")
p.add_argument("--engine", default="edge"); p.add_argument("--ref"); p.add_argument("--lang", default="ru")
p.add_argument("--emotion", type=float, default=0.5, help="chatterbox: 0.3 спокойно … 1.0 очень эмоционально")
p.add_argument("--raw", action="store_true")
p.add_argument("--stability", type=float, default=0.35, help="elevenlabs: ниже — эмоциональнее")
a = p.parse_args()
text = (a.text or Path(a.text_file).read_text(encoding="utf-8")).strip()
out = Path(a.out)
tmp = out.with_name(out.stem + "_tts_raw" + (".mp3" if a.engine == "edge" else ".wav"))
try:                                     # сильный сдвиг тона делает голос «роботом» — ограничиваем
    hz = int(a.pitch.replace("Hz", "")); a.pitch = f"{max(-6, min(6, hz)):+d}Hz"
except Exception:
    pass
if a.engine == "edge":
    import edge_tts
    for i in range(5):
        try:
            asyncio.run(edge_tts.Communicate(text, a.voice, rate=a.rate, pitch=a.pitch).save(str(tmp)))
            break
        except Exception:
            if i == 4:
                raise
            import time; time.sleep(3)
elif a.engine == "eleven":
    import json, urllib.request
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        sys.exit("нет ключа ElevenLabs (ввести: Голоса цеха → ElevenLabs)")
    body = json.dumps({"text": text, "model_id": os.environ.get("ELEVENLABS_MODEL", "eleven_multilingual_v2"),
                       "voice_settings": {"stability": a.stability, "similarity_boost": 0.8, "style": 0.45,
                                          "use_speaker_boost": True}}).encode()
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{a.voice}?output_format=mp3_44100_192",
                                 data=body, headers={"xi-api-key": key, "Content-Type": "application/json"})
    tmp = tmp.with_suffix(".mp3")
    try:
        tmp.write_bytes(urllib.request.urlopen(req, timeout=120).read())
    except urllib.error.HTTPError as e:
        sys.exit(f"ElevenLabs: {e.code} {e.read()[:200].decode('utf-8', 'replace')}")
elif a.engine == "openai":
    import json, urllib.request
    key = os.environ.get("OPENAI_TTS_KEY", "")
    if not key:
        sys.exit("нет ключа OpenAI (ввести: Голоса цеха → OpenAI)")
    body = json.dumps({"model": os.environ.get("OPENAI_TTS_MODEL", "gpt-4o-mini-tts"), "voice": a.voice, "input": text,
                       "response_format": "mp3",
                       "instructions": "Говори живо и естественно, с эмоциями по смыслу текста, как диктор коротких роликов."}).encode()
    req = urllib.request.Request("https://api.openai.com/v1/audio/speech", data=body,
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    tmp = tmp.with_suffix(".mp3")
    try:
        tmp.write_bytes(urllib.request.urlopen(req, timeout=120).read())
    except urllib.error.HTTPError as e:
        sys.exit(f"OpenAI TTS: {e.code} {e.read()[:200].decode('utf-8', 'replace')}")
else:
    import torchaudio, perth
    if getattr(perth, "PerthImplicitWatermarker", None) is None:
        perth.PerthImplicitWatermarker = perth.DummyWatermarker
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS
    if a.ref and not a.ref.lower().endswith(".wav"):     # образец mp3 → wav (надёжнее для загрузчика модели)
        rw = out.with_name(out.stem + "_ref.wav")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", a.ref, "-ac", "1", "-ar", "24000", str(rw)], capture_output=True)
        a.ref = str(rw) if rw.exists() else a.ref
    m = ChatterboxMultilingualTTS.from_pretrained(device="cuda" if torch.cuda.is_available() else "cpu")
    kw = {"exaggeration": a.emotion, "cfg_weight": 0.3 if a.emotion >= 0.7 else 0.5}
    wav = m.generate(text, language_id=a.lang, audio_prompt_path=a.ref, **kw) if a.ref else m.generate(text, language_id=a.lang, **kw)
    torchaudio.save(str(tmp), wav, m.sr)
if a.raw:
    os.replace(tmp, out)
else:
    af = ("highpass=f=70,lowpass=f=15000,"
          "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05,areverse,"
          "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.08,areverse,"
          "acompressor=threshold=-20dB:ratio=2.5:attack=5:release=80:makeup=1.5,"
          "loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000")
    codec = ["-c:a", "libmp3lame", "-b:a", "192k"] if out.suffix.lower() == ".mp3" else []
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(tmp), "-af", af, *codec, str(out)], capture_output=True, text=True)
    if r.returncode != 0:
        os.replace(tmp, out)
    else:
        tmp.unlink(missing_ok=True)
print("ok", out)
'''

TRANSCRIBE_PY = r'''"""Речь → слова с таймингами (faster-whisper). Пример: transcribe.py in.mp4 --out s.json --srt s.srt --lang ru"""
import argparse, json
p = argparse.ArgumentParser(); p.add_argument("src"); p.add_argument("--out", default="subs.json"); p.add_argument("--srt")
p.add_argument("--lang", default=None); p.add_argument("--model", default="small")
a = p.parse_args()
from faster_whisper import WhisperModel
try:
    m = WhisperModel(a.model, device="cuda", compute_type="int8_float16")
except Exception:
    m = WhisperModel(a.model, device="cpu", compute_type="int8")
segs, info = m.transcribe(a.src, language=a.lang, word_timestamps=True, vad_filter=True)
out = []
for s in segs:
    out.append({"start": s.start, "end": s.end, "text": s.text.strip(),
                "words": [{"w": w.word.strip(), "s": w.start, "e": w.end} for w in (s.words or [])]})
json.dump({"lang": info.language, "segments": out}, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
if a.srt:
    f = lambda t: f"{int(t//3600):02d}:{int(t%3600//60):02d}:{int(t%60):02d},{int(t*1000%1000):03d}"
    with open(a.srt, "w", encoding="utf-8") as fh:
        for i, s in enumerate(out, 1):
            fh.write(f"{i}\n{f(s['start'])} --> {f(s['end'])}\n{s['text']}\n\n")
print("ok", len(out))
'''

RUNNER_PY = r'''"""Запускает один ИИ-этап цеха (выбранный ИИ-агент) отдельно от офиса — перезапуск офиса работу не прерывает."""
import json, subprocess, sys, time, os
from pathlib import Path
job = Path(sys.argv[1])
j = json.loads((job / "job.json").read_text(encoding="utf-8"))
res = {"ok": False, "text": "", "started": time.time()}
try:
    cmd = j["cmd"]
    r = subprocess.run(cmd, input=(job / "prompt.txt").read_text(encoding="utf-8"), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=j.get("timeout", 6000), cwd=j["cwd"],
                       creationflags=0x08000000 if os.name == "nt" else 0)
    parse = j.get("parse", "claude_json")      # какой ИИ работал: claude_json | gemini_json | file:<путь> | text
    try:
        if parse == "claude_json":
            d = json.loads(r.stdout)
            res["text"] = str(d.get("result", ""))
            res["ok"] = not d.get("is_error")
            res["cost"] = d.get("total_cost_usd")
        elif parse == "gemini_json":
            i = r.stdout.find("{")
            d = json.loads(r.stdout[i:])
            res["ok"] = not d.get("error")
            res["text"] = str(d.get("response", "") if res["ok"] else d["error"])
        elif parse.startswith("file:"):
            f = Path(parse[5:])
            res["text"] = f.read_text(encoding="utf-8", errors="replace").strip() if f.exists() else ""
            res["ok"] = r.returncode == 0
            if not res["ok"] or not res["text"]:    # ошибка (например, лимит ChatGPT) пишется в stderr — не теряем её
                tail = ((r.stderr or "")[-3000:] + "\n" + (r.stdout or "")[-1500:]).strip()
                res["text"] = (res["text"] + "\n\n" + tail).strip()
        else:
            raise ValueError
    except Exception:
        res["text"] = ((r.stdout or "")[-3000:] + "\n" + (r.stderr or "")[-3000:]).strip()
        res["ok"] = r.returncode == 0
except subprocess.TimeoutExpired:
    res["text"] = "Этап не уложился во время и был остановлен"
except Exception as e:
    res["text"] = f"{type(e).__name__}: {e}"
res["ended"] = time.time()
(job / "result.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
'''


def _node_ok() -> tuple[str, int]:
    for exe in (shutil.which("node.exe"), shutil.which("node"), r"C:\Program Files\nodejs\node.exe"):
        if exe and Path(exe).exists():
            try:
                v = subprocess.run([exe, "-v"], capture_output=True, text=True, timeout=20, creationflags=NOWIN).stdout.strip()
                return exe, int(v.lstrip("v").split(".")[0])
            except Exception:
                continue
    return "", 0


def sculta_install() -> str:
    """Ставит 3D-движок Sculta (npm sculta-3d) в склад инструментов, в фоне."""
    if STATE.get("install", "").startswith("⏳"):
        return STATE["install"]

    def run():
        logf = BASE / "tools" / "sculta_install.log"
        logf.parent.mkdir(parents=True, exist_ok=True)
        lg = open(logf, "a", encoding="utf-8")

        def say(m):
            STATE["install"] = m
            lg.write(time.strftime("%d.%m %H:%M:%S  ") + m + "\n"); lg.flush()
        try:
            node, ver = _node_ok()
            if not node:
                say("⚠️ Sculta: нужен Node.js — поставь Node.js LTS с nodejs.org и нажми «Установить» ещё раз")
                return
            d = sculta_dir(); d.mkdir(parents=True, exist_ok=True)
            say("⏳ Sculta: ставлю 3D-движок через npm…")
            cmd = ["npm", "install", "sculta-3d", "--no-fund", "--no-audit", "--loglevel=error"]
            if os.name == "nt":
                cmd = ["cmd", "/c", *cmd]
            subprocess.run(cmd, cwd=str(d), stdout=lg, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=1800, creationflags=NOWIN)
            if sculta_bin().exists():
                say("✅ Sculta установлена — агенты могут делать 3D-модели и превью без видеокарты")
            else:
                say("⚠️ Sculta: установка не завершилась — см. tools/sculta_install.log")
        except Exception as e:
            say(f"⚠️ Sculta: ошибка установки — {str(e)[:160]}")
    threading.Thread(target=run, daemon=True).start()
    return "⏳ Ставлю Sculta…"


SKILLS_DIR = Path.home() / ".claude" / "skills"   # скиллы агентов (Claude Code читает их отсюда)
VFX = SKILLS_DIR / "effects"                       # claude-video-effects: 51 эффект для роликов «говорю в камеру»
FFSKILL = SKILLS_DIR / "ffmpeg-skill"              # kajisho5/ffmpeg-skill: 42 локальных ffmpeg-инструмента, без ключей
def _migrate_legacy():
    """Переезд со старых версий: папки с чужими именами переименовываем (node_modules сохраняем),
    открытые копии ролей и навыков удаляем — теперь они в зашифрованном пакете pk."""
    try:
        for old, new in (("p5brush", "g1"),):
            a, b = BASE / "tools" / old, BASE / "tools" / new
            if a.exists() and not b.exists():
                shutil.move(str(a), str(b))
        for d in (BASE / "agency-agents", BASE / "skills", TOOLS / "agency"):
            if d.exists():
                shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass


_migrate_legacy()


def _ensure_bundled():
    """Раскладывает навыки и агентов из зашифрованного пакета в ~/.claude, если их там ещё нет.
    Своё (уже установленное или созданное вами) не трогаем."""
    # по умолчанию — только маршрутизатор и поиск навыков: остальные описания грузятся в каждый запрос Claude
    # и тратят токены; остальные навыки и агенты ставятся по выбору
    AUTO_SKILLS = {"ai-office-router", "find-skills"}
    try:
        for name in sorted(AUTO_SKILLS):
            dest = SKILLS_DIR / name
            if (dest / "SKILL.md").exists():
                continue
            pre = f"skills/{name}/"
            for f in PACK.names(pre):
                target = dest / f[len(pre):]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(PACK.get(f))
    except Exception:
        pass


_ensure_bundled()


# Скиллы для агентов: что ставить и как проверить, что встало
SKILL_TOOLS = {
    "hyperframes": {"label": "HyperFrames", "node": 22,
                    "cmds": [["npx", "--yes", "hyperframes@latest", "skills", "update"]],
                    "ok": lambda: any("hyperframes" in x for x in _skills())},
    "remotion_skills": {"label": "Скиллы Remotion", "node": 22,
                        "cmds": [["npx", "--yes", "skills", "add", "remotion-dev/skills", "-g", "-a", "claude-code", "-y"]],
                        "ok": lambda: any(x.startswith("remotion") for x in _skills())},
    # скилл ждёт своё окружение .venv в своей папке (у него это делает bash scripts/setup.sh — на Windows bash обычно нет),
    # поэтому окружение создаём сами на Python офиса: тогда команды из его SKILL.md работают как есть
    "video_effects": {"label": "Эффекты для видео", "repo": ("Vibha-Ramprakash", "claude-video-effects"), "dest": VFX,
                      "own_venv": ["-r", "requirements.txt", "faster-whisper"], "ffmpeg": True,
                      "ok": lambda: (VFX / "SKILL.md").exists() and _py_works(VFX / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))},
    "ffmpeg_skill": {"label": "FFmpeg Skill", "repo": ("kajisho5", "ffmpeg-skill"), "dest": FFSKILL, "ffmpeg": True,
                     "ok": lambda: (FFSKILL / "SKILL.md").exists()},
    "find_skills": {"label": "Поиск навыков", "bundled": "find-skills", "dest": SKILLS_DIR / "find-skills",
                    "ok": lambda: (SKILLS_DIR / "find-skills" / "SKILL.md").exists()},
}


def _install_bundled(spec: dict) -> bool:
    """Копирует навык из зашифрованного пакета в папку скиллов агентов."""
    pre = f"skills/{spec['bundled']}/"
    files = PACK.names(pre)
    if not files:
        return False
    dest = spec["dest"]
    shutil.rmtree(dest, ignore_errors=True)
    for f in files:
        target = dest / f[len(pre):]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(PACK.get(f))
    return (dest / "SKILL.md").exists()


def _get_repo(owner: str, repo: str, dest: Path, say) -> bool:
    """Скачать репозиторий в dest (git, иначе архивом). Старую копию заменяем целиком."""
    import io
    import zipfile
    tmp = dest.with_name(dest.name + "_new")
    shutil.rmtree(tmp, ignore_errors=True)
    git = shutil.which("git")
    if git:
        say(f"⏳ скачиваю {owner}/{repo} (git)…")
        subprocess.run([git, "clone", "--depth", "1", f"https://github.com/{owner}/{repo}.git", str(tmp)],
                       capture_output=True, timeout=1800, creationflags=NOWIN)
    if not tmp.exists():
        say(f"⏳ скачиваю {owner}/{repo} (архив)…")
        data = urllib.request.urlopen(urllib.request.Request(f"https://github.com/{owner}/{repo}/archive/HEAD.zip",
                                                             headers={"User-Agent": "ai-office"}), timeout=900).read()
        unz = dest.with_name(dest.name + "_unz")
        shutil.rmtree(unz, ignore_errors=True)
        zipfile.ZipFile(io.BytesIO(data)).extractall(unz)
        shutil.move(str(next(unz.iterdir())), str(tmp))
        shutil.rmtree(unz, ignore_errors=True)
    if not tmp.exists():
        return False
    shutil.rmtree(tmp / ".git", ignore_errors=True)
    shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(tmp), str(dest))
    return True


def _skill_install(tid: str) -> str:
    spec = SKILL_TOOLS[tid]
    name = spec["label"]
    if STATE.get("install", "").startswith("⏳"):
        return STATE["install"]

    def run():
        logf = BASE / "tools" / f"{tid}_install.log"
        logf.parent.mkdir(parents=True, exist_ok=True)
        lg = open(logf, "a", encoding="utf-8")

        def say(m):
            STATE["install"] = f"{name}: {m}" if not m.startswith(("⏳", "✅", "⚠️")) else m.replace("⏳ ", f"⏳ {name}: ", 1) \
                .replace("✅ ", f"✅ {name}: ", 1).replace("⚠️ ", f"⚠️ {name}: ", 1)
            lg.write(time.strftime("%d.%m %H:%M:%S  ") + STATE["install"] + "\n")
            lg.flush()

        try:
            env = dict(os.environ)
            if spec.get("node"):
                node, ver = _node_ok()
                if ver < spec["node"]:
                    say(f"⏳ нужен Node.js {spec['node']}+ (сейчас {ver or 'нет'}) — ставлю (winget, без окон)…")
                    for verb in ("install", "upgrade"):
                        subprocess.run(["winget", verb, "--id", "OpenJS.NodeJS.LTS", "-e", "--silent", "--accept-package-agreements",
                                        "--accept-source-agreements"], stdout=lg, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       timeout=1800, creationflags=NOWIN)
                    node, ver = _node_ok()
                    if ver < spec["node"]:
                        say(f"⚠️ нужен Node.js {spec['node']}+ (сейчас {ver or 'нет'}). Поставь Node.js LTS с nodejs.org и нажми «Установить» ещё раз")
                        return
                env["PATH"] = os.pathsep.join([str(Path(node).parent), env.get("PATH", "")])
            if spec.get("bundled"):
                if not _install_bundled(spec):
                    say("⚠️ не получилось распаковать навык из пакета — переустанови офис")
                    return
            if spec.get("repo"):
                if not _get_repo(*spec["repo"], spec["dest"], say):
                    say("⚠️ не получилось скачать с GitHub — проверь интернет и нажми ещё раз")
                    return
            for cmd in spec.get("cmds", []):
                say(f"⏳ {' '.join(cmd[:4])}…")
                full = ["cmd", "/c", *cmd] if os.name == "nt" else cmd
                r = subprocess.run(full, env=env, stdout=lg, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                   timeout=1800, creationflags=NOWIN)
                if r.returncode:
                    say(f"⚠️ команда не прошла (код {r.returncode}). Подробности: {logf}")
                    return
            if spec.get("ffmpeg") and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
                say("⏳ ставлю ffmpeg (winget)…")
                subprocess.run(["winget", "install", "--id", "Gyan.FFmpeg", "-e", "--silent", "--accept-package-agreements",
                                "--accept-source-agreements"], stdout=lg, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               timeout=1800, creationflags=NOWIN)
            if spec.get("own_venv"):
                d = spec["dest"]
                vpy = d / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
                base_py = Path(sys.executable)
                if base_py.name.lower() == "pythonw.exe":
                    base_py = base_py.with_name("python.exe")
                if not _py_works(vpy):
                    say("⏳ готовлю окружение Python для скилла…")
                    shutil.rmtree(d / ".venv", ignore_errors=True)
                    subprocess.run([str(base_py), "-m", "venv", str(d / ".venv")], stdout=lg, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, timeout=900, creationflags=NOWIN)
                say("⏳ ставлю пакеты (поиск лица, вырезание фона, распознавание речи) — 3–10 минут…")
                r = subprocess.run([str(vpy), "-m", "pip", "install", "-q", *spec["own_venv"]], cwd=str(d), stdout=lg,
                                   stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=3600, creationflags=NOWIN)
                if r.returncode:
                    say(f"⚠️ пакеты не поставились. Подробности: {logf}")
                    return
            say("✅ установлено — цеха видят его на складе" if spec["ok"]() else f"⚠️ установка прошла, но скилл не найден. Подробности: {logf}")
        except Exception as e:
            say(f"⚠️ {e}")
        finally:
            lg.close()
    STATE["install"] = f"⏳ {name}: начинаю установку…"
    threading.Thread(target=run, daemon=True).start()
    return f"Ставлю «{name}» — ход видно на складе"


def blender_install() -> str:
    """Blender 4.5 LTS (portable zip, ~400 МБ) в tools/blender — без установщика и прав администратора."""
    if blender_exe():
        return "Blender уже установлен"
    if STATE.get("install", "").startswith("⏳"):
        return STATE["install"]

    def run():
        import zipfile
        logf = BASE / "tools" / "blender_install.log"
        logf.parent.mkdir(parents=True, exist_ok=True)

        def say(m):
            STATE["install"] = m
            with open(logf, "a", encoding="utf-8") as lg:
                lg.write(time.strftime("%d.%m %H:%M:%S  ") + m + "\n")
        try:
            say("⏳ Blender: ищу свежую версию 4.5 LTS…")
            ver = "4.5.11"
            try:
                idx = urllib.request.urlopen(urllib.request.Request("https://download.blender.org/release/Blender4.5/",
                                                                    headers={"User-Agent": "ai-office"}), timeout=60).read().decode("utf-8", "replace")
                ns = re.findall(r"blender-4\.5\.(\d+)-windows-x64\.zip", idx)
                if ns:
                    ver = f"4.5.{max(map(int, ns))}"
            except Exception:
                pass
            url = f"https://download.blender.org/release/Blender4.5/blender-{ver}-windows-x64.zip"
            d = BASE / "tools" / "blender"
            d.mkdir(parents=True, exist_ok=True)
            zf = d / f"blender-{ver}.zip"
            req = urllib.request.Request(url, headers={"User-Agent": "ai-office"})
            with urllib.request.urlopen(req, timeout=120) as r, open(zf, "wb") as f:
                total, got = int(r.headers.get("Content-Length") or 0), 0
                while True:
                    ch = r.read(1 << 20)
                    if not ch:
                        break
                    f.write(ch)
                    got += len(ch)
                    if total:
                        STATE["install"] = f"⏳ Blender {ver}: скачиваю {got * 100 // total}% ({got >> 20} из {total >> 20} МБ)"
            say(f"⏳ Blender {ver}: распаковываю…")
            with zipfile.ZipFile(zf) as z:
                z.extractall(d)
            zf.unlink(missing_ok=True)
            exe = blender_exe()
            if not exe:
                say("⚠️ Blender: распаковал, но blender.exe не нашёл — нажми «Установить» ещё раз")
                return
            r = subprocess.run([str(exe), "-b", "--factory-startup", "--python-expr",
                                "import bpy;exec(open(r'%s',encoding='utf-8').read());print('GPU_KIND',setup_gpu())" % (TOOLS / "blender_gpu.py")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, creationflags=NOWIN)
            kind = (re.search(r"GPU_KIND (\w+)", r.stdout or "") or [None, "None"])[1]
            say(f"✅ Blender {ver} установлен" + (f" — рендер на видеокарте ({kind})" if kind != "None" else " — видеокарта для Cycles не найдена, EEVEE работает"))
            log(f"склад: Blender {ver} установлен, GPU: {kind}")
        except Exception as e:
            say(f"⚠️ Blender: не получилось — {str(e)[:200]}")
    STATE["install"] = "⏳ Blender: начинаю установку…"
    threading.Thread(target=run, daemon=True).start()
    return "Ставлю Blender (~400 МБ) — ход видно на складе"


def chatterbox_auto():
    """Есть видеокарта NVIDIA, а живой озвучки нет — ставим её сами (раз в сутки пробуем, если не вышло)."""
    if os.name != "nt" or tts_py().exists() or STATE.get("cb_auto") or not gpu_info().get("nvidia"):
        return
    mark = BASE / "tts" / "auto_try.txt"
    if mark.exists() and mark.stat().st_mtime > time.time() - 86400:
        STATE["cb_auto"] = True
        return
    STATE["cb_auto"] = True
    mark.parent.mkdir(exist_ok=True)
    mark.write_text(now(), encoding="utf-8")
    log("есть видеокарта NVIDIA — ставлю живую озвучку Chatterbox (в фоне, ~6 ГБ)")
    O["tts_setup_run"]()


def blender_needed() -> bool:
    """Какому-то цеху нужен Blender, а его нет — ставим сами (один раз за запуск)."""
    if blender_exe() or STATE.get("blender_auto") or os.name != "nt":
        return False
    for w in ws_list():
        if w.get("active", True) and (style_engine(w) == "blender" or
                                      any("blender" in (s.get("do") or "").lower() for s in w.get("stages", []))):
            STATE["blender_auto"] = True
            log(f"цеху «{w['name']}» нужен Blender — ставлю его сам")
            blender_install()
            return True
    return False


def tool_install(tid: str) -> str:
    """Установка большого инструмента склада в фоне: ход — в STATE['install'] и tools/<id>_install.log."""
    if tid == "blender":
        return blender_install()
    if tid == "voice_clone":
        return O["tts_setup_run"]()
    if tid == "sculta":
        return sculta_install()
    if tid in SKILL_TOOLS:
        return _skill_install(tid)
    if tid != "contentskills":
        return "Для этого инструмента установки пока нет"
    if STATE.get("install", "").startswith("⏳"):
        return STATE["install"]

    def run():
        logf = BASE / "tools" / "contentskills_install.log"
        logf.parent.mkdir(parents=True, exist_ok=True)
        lg = open(logf, "a", encoding="utf-8")

        def say(m):
            STATE["install"] = m
            lg.write(time.strftime("%d.%m %H:%M:%S  ") + m + "\n"); lg.flush()

        def sh(cmd, cwd=None, env=None, timeout=3600):
            if os.name == "nt" and str(cmd[0]).lower().endswith((".cmd", ".bat")) or cmd[0] in ("npm", "npx"):
                cmd = ["cmd", "/c", *cmd]
            r = subprocess.run(cmd, cwd=cwd, env=env, stdout=lg, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               timeout=timeout, creationflags=NOWIN)
            return r.returncode
        try:
            node, ver = _node_ok()
            if ver < 22:
                say(f"⏳ ContentSkills: нужен Node.js 22+ (сейчас {ver or 'нет'}) — ставлю свежий Node.js (winget, без окон)…")
                sh(["winget", "install", "--id", "OpenJS.NodeJS.LTS", "-e", "--silent", "--accept-package-agreements",
                    "--accept-source-agreements"], timeout=1800)
                sh(["winget", "upgrade", "--id", "OpenJS.NodeJS.LTS", "-e", "--silent", "--accept-package-agreements",
                    "--accept-source-agreements"], timeout=1800)
                node, ver = _node_ok()
                if ver < 22:
                    say(f"⚠️ ContentSkills: не получилось поставить Node.js 22+ (сейчас {ver or 'нет'}). Поставь Node.js LTS с nodejs.org и нажми «Установить» ещё раз")
                    return
            if not (CSK / "package.json").exists():
                git = shutil.which("git")
                if git:
                    say("⏳ ContentSkills: скачиваю проект с GitHub (git)…")
                    sh([git, "clone", "--depth", "1", "https://github.com/blotato/contentskills.git", str(CSK)], timeout=1800)
                if not (CSK / "package.json").exists():
                    say("⏳ ContentSkills: скачиваю проект с GitHub (архив)…")
                    import zipfile, io
                    req = urllib.request.Request("https://codeload.github.com/blotato/contentskills/zip/refs/heads/main",
                                                 headers={"User-Agent": "ai-office"})
                    data = urllib.request.urlopen(req, timeout=600).read()
                    tmp = CSK.with_name("contentskills_tmp")
                    shutil.rmtree(tmp, ignore_errors=True)
                    zipfile.ZipFile(io.BytesIO(data)).extractall(tmp)
                    inner = next(tmp.iterdir())
                    shutil.move(str(inner), str(CSK))
                    shutil.rmtree(tmp, ignore_errors=True)
                if not (CSK / "package.json").exists():
                    say("⚠️ ContentSkills: не получилось скачать проект — проверь интернет и нажми ещё раз")
                    return
            env = dict(os.environ)
            extra = [str(BASE / "runtime" / "uv"), str(Path(node).parent)]
            ff = shutil.which("ffmpeg")
            env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
            if not shutil.which("uv", path=env["PATH"]):
                say("⚠️ ContentSkills: не найден uv (он идёт с офисом в runtime\\uv) — переустанови офис свежим установщиком")
                return
            if not ff:
                say("⏳ ContentSkills: ставлю ffmpeg (winget)…")
                sh(["winget", "install", "--id", "Gyan.FFmpeg", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements"])
            # config.json голоса лежит на huggingface.co — у части провайдеров Node до него не достаёт («fetch failed»).
            # Качаем сами (Python), с запасным зеркалом; setup.mjs увидит файл с верной суммой и пропустит загрузку.
            cfgj = CSK / ".tools" / "voice-models" / "config.json"
            want = "bc333efa5ce4ceff433c8c8e5d027a1eca0166001e4e4a62bea2d26ff7a46890"
            import hashlib
            if not (cfgj.exists() and hashlib.sha256(cfgj.read_bytes()).hexdigest() == want):
                cfgj.parent.mkdir(parents=True, exist_ok=True)
                for host, url in (("huggingface.co", "https://huggingface.co/hexgrad/Kokoro-82M-v1.1-zh/resolve/main/config.json"),
                                  ("hf-mirror.com", "https://hf-mirror.com/hexgrad/Kokoro-82M-v1.1-zh/resolve/main/config.json"),
                                  ("GitHub", "https://raw.githubusercontent.com/XinchaoGou/Sonus/HEAD/models/kokoro-v1.1-zh-config.json"),
                                  ("GitHub-2", "https://raw.githubusercontent.com/x-x-gpu/g1-voice-assistant/HEAD/models/kokoro-v1.1-zh/config.json")):
                    try:
                        data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ai-office"}), timeout=60).read()
                        if hashlib.sha256(data).hexdigest() == want:
                            cfgj.write_bytes(data)
                            say(f"✓ config.json голоса скачан ({host})")
                            break
                    except Exception as e:
                        say(f"· config.json с {host} не скачался: {e}")
            say("⏳ ContentSkills: настраиваю — голос, эффекты, распознавание речи, браузер, примеры (≈1.5 ГБ, 10–30 минут)…")
            rc = sh([node, str(CSK / "pipeline" / "setup.mjs")], cwd=str(CSK), env=env, timeout=7200)
            if rc != 0:
                tail = ""
                try:
                    tail = [l for l in logf.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()][-1][:300]
                except Exception:
                    pass
                say(f"⚠️ ContentSkills: настройка не прошла ({tail}). Лог: {logf}")
                return
            say(f"✅ ContentSkills установлен: {CSK}. Цеха видят его на складе.")
        except Exception as e:
            say(f"⚠️ ContentSkills: {e}")
        finally:
            lg.close()
    STATE["install"] = "⏳ ContentSkills: начинаю установку…"
    threading.Thread(target=run, daemon=True).start()
    return "Ставлю ContentSkills — это 10–30 минут, ход видно на складе"


def tool_test(tid: str) -> str:
    """Проверка инструмента склада на этом ПК: короткий реальный прогон, результат — в STATE["tooltest"]."""
    if tid != "p5brush":
        return "Для этого инструмента проверки пока нет"
    if not (P5B / "node_modules" / "puppeteer-core").exists():
        return "p5.brush ещё ставится (npm install) — попробуй через минуту"
    out = TOOLS / "tests"
    out.mkdir(parents=True, exist_ok=True)

    def run():
        STATE["tooltest"] = "⏳ p5.brush: рисую тестовую картинку и 2-секундное видео…"
        node = shutil.which("node.exe") or shutil.which("node") or "node"
        res = []
        for args in ([str(out / "p5brush.png")], [str(out / "p5brush.mp4"), "--w", "540", "--h", "960", "--fps", "24", "--seconds", "2"]):
            try:
                r = subprocess.run([node, str(P5B / "render.mjs"), str(P5B / "examples" / "watercolor_sun.js"), *args], cwd=str(P5B),
                                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600, creationflags=NOWIN)
                ok = r.returncode == 0 and Path(args[0]).exists()
                res.append(("✅ " if ok else "⚠️ ") + Path(args[0]).name + ("" if ok else ": " + (r.stderr or r.stdout)[-300:]))
            except Exception as e:
                res.append(f"⚠️ {Path(args[0]).name}: {e}")
        STATE["tooltest"] = "p5.brush: " + " · ".join(res) + f" (папка {out})"
    threading.Thread(target=run, daemon=True).start()
    return "Проверяю p5.brush — 1–2 минуты"


PIP = ["pillow", "numpy", "moviepy", "requests", "edge-tts", "faster-whisper", "skia-python"]


def toon_ready() -> bool:
    return any((TOOLS / "venv").rglob("skia_python*.dist-info")) or any((TOOLS / "venv").rglob("skia/__init__.py"))


def _pip_studio(pkgs: list[str], fh) -> int:
    """Пакеты в Python студии: через uv, если он есть (в его venv нет pip), иначе обычным pip."""
    uv = next((p for p in (BASE / "tts" / "uvpkg").rglob("uv.exe" if os.name == "nt" else "uv") if p.is_file()), None)
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(BASE / "tts" / "python"), UV_CACHE_DIR=str(BASE / "tts" / "uv_cache"))
    rc = 1
    if uv:
        rc = subprocess.run([str(uv), "pip", "install", "--python", str(studio_py()), *pkgs], stdout=fh, stderr=fh, env=env,
                            creationflags=NOWIN, timeout=3600).returncode
    if rc:
        rc = subprocess.run([str(studio_py()), "-m", "pip", "install", *pkgs], stdout=fh, stderr=fh,
                            creationflags=NOWIN, timeout=3600).returncode
    return rc


def _setup_toon():
    """У старых установок Python студии уже есть, а рисовалки skia в нём нет — доставляем (~10 МБ)."""
    STATE["toon"] = "⏳"
    try:
        with open(TOOLS / "setup.log", "a", encoding="utf-8") as fh:
            ok = _pip_studio(["skia-python", "numpy"], fh) == 0
        STATE["toon"] = "✅" if ok else "⚠️"
        log("мультяшный движок готов" if ok else "⚠️ мультяшный движок не поставился — см. workshops/_tools/setup.log")
    except Exception as e:
        STATE["toon"] = "⚠️"
        log(f"мультяшный движок: {str(e)[:160]}")


def ensure_tools():
    """Помощники склада и Python студии (ставится один раз в фоне: ~300 МБ)."""
    TOOLS.mkdir(parents=True, exist_ok=True)
    for name, code in (("tts.py", TTS_PY), ("transcribe.py", TRANSCRIBE_PY), ("runner.py", RUNNER_PY),
                       ("blender_gpu.py", BLENDER_GPU_PY)):
        f = TOOLS / name
        if not f.exists() or f.read_text(encoding="utf-8") != code:
            f.write_text(code, encoding="utf-8")
    if P5B.exists() and not (P5B / "node_modules" / "puppeteer-core").exists() and not STATE.get("p5b"):
        STATE["p5b"] = True
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        if npm:
            try:
                subprocess.Popen(["cmd", "/c", npm, "install", "--no-audit", "--no-fund"] if os.name == "nt" else [npm, "install"],
                                 cwd=str(P5B), stdout=open(P5B / "install.log", "w"), stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, creationflags=NOWIN)
            except Exception:
                pass
    try:
        src = (BASE / "tools" / "g3" / "toon.src").read_text(encoding="utf-8")
        dst = TOOLS / "toon.py"
        if not dst.exists() or dst.read_text(encoding="utf-8") != src:
            dst.write_text(src, encoding="utf-8")
    except OSError as e:
        log(f"мультяшный движок не скопирован: {e}")
    if STATE["setup"].startswith("⏳"):
        return
    if studio_py().exists():
        if not STATE.get("toon") and not toon_ready():
            threading.Thread(target=_setup_toon, daemon=True).start()
        return
    threading.Thread(target=_setup_venv, daemon=True).start()


def _py_works(py: Path) -> bool:
    """Python реально запускается (а не только лежит файлом)."""
    try:
        return py.exists() and subprocess.run([str(py), "-c", "import sys"], capture_output=True, timeout=60,
                                              creationflags=NOWIN).returncode == 0
    except Exception:
        return False


def _setup_venv():
    STATE["setup"] = "⏳ ставлю Python студии (pillow, moviepy, edge-tts, faster-whisper)…"
    lf = TOOLS / "setup.log"
    try:
        uv = next((p for p in (BASE / "tts" / "uvpkg").rglob("uv.exe" if os.name == "nt" else "uv") if p.is_file()), None)
        env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(BASE / "tts" / "python"), UV_CACHE_DIR=str(BASE / "tts" / "uv_cache"))
        with open(lf, "a", encoding="utf-8") as fh:
            if uv:
                subprocess.run([str(uv), "venv", "--python", "3.11", str(TOOLS / "venv")], stdout=fh, stderr=fh,
                               env=env, creationflags=NOWIN, timeout=1800)
                if not _py_works(studio_py()):      # uv-трамплин на части машин не находит Python (os error 2)
                    fh.write("uv venv не запускается — пересоздаю штатным python -m venv\n")
                    shutil.rmtree(TOOLS / "venv", ignore_errors=True)
                    uv = None
            if uv:
                r = subprocess.run([str(uv), "pip", "install", "--python", str(studio_py()), *PIP], stdout=fh, stderr=fh, env=env,
                                   creationflags=NOWIN, timeout=3600)
            else:
                subprocess.run([sys.executable, "-m", "venv", str(TOOLS / "venv")], stdout=fh, stderr=fh,
                               creationflags=NOWIN, timeout=900)
                r = subprocess.run([str(studio_py()), "-m", "pip", "install", *PIP], stdout=fh, stderr=fh, creationflags=NOWIN, timeout=3600)
        STATE["setup"] = "✅ Python студии готов" if r.returncode == 0 else "⚠️ не всё поставилось — см. workshops/_tools/setup.log"
    except Exception as e:
        STATE["setup"] = f"⚠️ {str(e)[:200]}"
    log(STATE["setup"])


# ======================================================================= шаблоны цехов

def st(key, name, who, emoji, do, approve=False, kind="ai"):
    return {"key": key, "name": name, "who": who, "emoji": emoji, "do": do, "approve": approve, "type": kind}


PUBLISH = st("publish", "Публикация", "Публикатор", "📤", "Выложить final.mp4 по расписанию.", kind="publish")

TEMPLATES = {
    "cartoon": {
        "name": "Мультстудия", "emoji": "🎨", "icon": "🎨", "about": "Свои мультики: идея → сценарий → персонажи → анимация → озвучка → монтаж",
        "goal": "Короткие 2D-мультики с постоянными персонажами для TikTok/Shorts/Reels.",
        "format": "9:16", "duration": "40–70 секунд", "auto_per_day": 1,
        "stages": [
            st("idea", "Генератор идей", "Идейщик", "💡", "Придумай 5 идей серии в духе цеха (учти, что уже выходило — список в истории цеха), выбери лучшую по силе крючка в первые 2 секунды и пиши её в idea.md: название, логлайн, крючок, поворот, концовка/панчлайн."),
            st("script", "Сценарий", "Сценарист", "✍", "По idea.md напиши script.md: сцены по 3–8 сек, для каждой — место, действие, реплики с именем персонажа и эмоцией, звуки. Плюс voice.json: [{\"who\":…, \"text\":…, \"emotion\":…}] в порядке звучания."),
            st("art", "Персонажи и сцены", "Художник", "🖌", "Постоянных персонажей бери из «Библии цеха» (новых — придумай и опиши в bible_update.md вместе с их JSON). Собери movie.json: персонажи, сцены, фоны, свет, свои предметы. Посмотри лист персонажей и раскадровку, исправь слабое."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь voice.json через tts.py со склада: у каждого персонажа свой голос — если владелец выбрал голоса (блок «Голоса цеха»), только их. Эмоцию передавай текстом и скоростью, тон сдвигай не больше ±4Hz, без эхо и фильтров. Файлы voice/NN_кто.mp3, затем timeline.json с длительностями (ffprobe)."),
            st("anim", "Анимация и монтаж", "Аниматор", "🎬", "Поставь мультик по script.md и timeline.json: игра персонажей, смена планов, эффекты и звуки, субтитры, музыка. Посмотри раскадровку, исправь слабые места, отрендери final.mp4 (1080x1920, 30 fps) и cover.jpg, проверь готовое видео.", approve=True),
            dict(PUBLISH),
        ]},
    "cartoon3d": {
        "name": "3D-мультики (Blender)", "emoji": "🧊", "icon": "🧊",
        "about": "Объёмные мультики в Blender на видеокарте: герой-модель, свет, камера, анимация, озвучка",
        "goal": "Короткие 3D-мультики с постоянным героем для TikTok/Shorts/Reels — мягкий мультяшный стиль, как в анимационных студиях.",
        "format": "9:16", "duration": "30–60 секунд", "auto_per_day": 1, "hero": {"on": True},
        "stages": [
            st("idea", "Генератор идей", "Идейщик", "💡", "Придумай 5 идей серии в духе цеха (учти, что уже выходило), выбери лучшую. idea.md: крючок первых 2 секунд, сюжет, концовка, 4–8 сцен."),
            st("script", "Сценарий", "Сценарист", "✍", "По idea.md напиши script.md: сцены по 3–8 сек — место, действие, камера (общий/крупный/наезд), реплики с именем персонажа и эмоцией. Отдельно voice.json [{scene, who, text, emotion}]."),
            st("model", "Модели и сцены", "3D-художник", "🧊", "Сделай в Blender (скриптом сцена.py, запуск без окна) модели и окружение. Главный герой: если есть hero/hero.blend цеха — append его, НЕ моделируй заново; если нет — смоделируй его по описанию (простые мягкие формы, большая голова, выразительные глаза, 3–4 цвета, toon-материал) и сохрани копию в hero/hero.blend цеха. Риг: кости или shape keys для рта (открыт/закрыт), глаз, рук. Фоны — простые low-poly комнаты/улицы с тёплым светом. Отрендери по 1 кадру каждой сцены (art/scene_NN.png, EEVEE, видеокарта) — проверь, что красиво."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь voice.json через tts.py со склада (голоса — из «Голоса цеха», если выбраны), voice/NN_кто.mp3, timeline.json с длительностями (ffprobe)."),
            st("anim", "Анимация и рендер", "Аниматор", "🎬", "Анимируй в Blender по script.md и timeline.json: движение тела, моргание, рот по громкости реплики (shape key по огибающей звука), камера (плавные наезды, смена планов), мягкий свет, motion blur. Рендер EEVEE на видеокарте 1080×1920 30 fps в frames/, сначала 3 проверочных кадра — посмотри их. Собери video.mp4 ffmpeg (h264_nvenc, если есть NVIDIA), подложи озвучку и тихую музыку без авторских прав, субтитры крупно. Итог: final.mp4, cover.jpg (самый яркий кадр с героем + крупный текст-крючок), publish.json.", approve=True),
            dict(PUBLISH),
        ]},
    "cartoon2d_blender": {
        "name": "2D-мультики студийного качества (Blender)", "emoji": "🖼", "icon": "🖼",
        "about": "2D-мультики через Blender: персонажи на слоях, параллакс, камера, свет, размытие движения — на видеокарте",
        "goal": "Короткие 2D-мультики студийного качества с постоянными персонажами для TikTok/Shorts/Reels.",
        "format": "9:16", "duration": "40–70 секунд", "auto_per_day": 1, "hero": {"on": True},
        "stages": [
            st("idea", "Генератор идей", "Идейщик", "💡", "Придумай 5 идей серии (учти, что уже выходило), выбери лучшую. idea.md: крючок, сюжет, концовка, 5–9 сцен."),
            st("script", "Сценарий", "Сценарист", "✍", "По idea.md напиши script.md: сцены по 3–8 сек — место, действие, план камеры, реплики с именем персонажа и эмоцией. Отдельно voice.json [{scene, who, text, emotion}]."),
            st("art", "Персонажи и сцены", "Художник", "🖌", "Нарисуй (Python: cairo/Pillow, сглаженные контуры) персонажей по частям на прозрачном фоне: тело, голова, рты (открыт/закрыт), глаза (открыты/закрыты), руки в позах — art/chars/. Главного героя бери из папки hero/ цеха, не перерисовывай заново. Фоны по слоям для параллакса: дальний, средний, передний — art/bg/<сцена>_far/mid/near.png."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь voice.json через tts.py со склада (голоса — из «Голоса цеха», если выбраны), voice/NN_кто.mp3, timeline.json с длительностями (ffprobe)."),
            st("anim", "Анимация и рендер", "Аниматор", "🎬", "Собери мультик в Blender (2.5D): слои фона и части персонажей — плоскости с картинками на разной глубине (параллакс), камера с плавными наездами и сменой планов, мягкий свет и лёгкая виньетка, motion blur, частицы (пыль, искры) где уместно. Анимация: покачивание, моргание, рот по громкости реплики, жесты по сценарию. Рендер EEVEE на видеокарте 1080×1920 30 fps в frames/, сначала 3 проверочных кадра. ffmpeg (h264_nvenc, если есть NVIDIA): озвучка, тихая музыка без авторских прав, субтитры-стикеры крупно. Итог: final.mp4, cover.jpg, publish.json.", approve=True),
            dict(PUBLISH),
        ]},
    "facts": {
        "name": "Ролики на стоках", "emoji": "📚", "icon": "📚", "about": "Факты/истории/топы: сценарий → стоковые кадры → озвучка → монтаж с субтитрами",
        "goal": "Познавательные короткие ролики с закадровым голосом на стоковых видео.",
        "format": "9:16", "duration": "30–60 секунд", "auto_per_day": 2,
        "stages": [
            st("idea", "Тема и крючок", "Исследователь", "🔎", "Найди в интернете свежую цепляющую тему в нише цеха, проверь факты (2 источника), запиши topic.md: тема, крючок, 5–7 фактов с источниками."),
            st("script", "Сценарий", "Сценарист", "✍", "script.md: текст для озвучки 90–150 слов, первая фраза — крючок, короткие предложения; для каждой фразы — ключевые слова для поиска кадров (англ.)."),
            st("footage", "Подбор кадров", "Монтажёр-подборщик", "🗂", "Скачай со стока Pixabay по 1–2 вертикальных/подходящих видео на фразу в footage/, список в footage.json."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь script.md через tts.py со склада (голос — из «Голоса цеха», если выбран; иначе живой многоязычный, например en-US-AndrewMultilingualNeural), voice.mp3; распознай тайминги слов (transcribe) для субтитров."),
            st("edit", "Монтаж", "Монтажёр", "🎬", "Собери final.mp4 1080x1920: кадры под фразы, субтитры по словам крупно, озвучка, тихая музыка без авторских прав (или без музыки), cover.jpg.", approve=True),
            dict(PUBLISH),
        ]},
    "inbox": {
        "name": "Мои материалы", "emoji": "📥", "icon": "📥", "about": "Загружаешь своё видео и пишешь, что с ним сделать",
        "goal": "Обработка видео владельца по его указаниям: нарезка, субтитры, перевод, озвучка, трейлеры.",
        "format": "9:16", "duration": "как скажет владелец", "auto_per_day": 0,
        "stages": [
            st("plan", "Разбор задания", "Продюсер", "🧭", "Посмотри файлы в input/ (ffprobe, при необходимости распознай речь) и задание владельца. Запиши plan.md: что именно сделаешь, сколько роликов получится, какие инструменты."),
            st("make", "Обработка", "Монтажёр", "🎬", "Сделай по plan.md. Если роликов несколько — final.mp4, final_2.mp4, … Для каждого cover.jpg и publish.json (если роликов несколько — publish.json со списком).", approve=True),
            dict(PUBLISH),
        ]},
    "clips": {
        "name": "Нарезки длинных видео", "emoji": "✂", "icon": "✂", "about": "Ссылка на длинное видео → лучшие моменты → вертикальные клипы с субтитрами",
        "goal": "Вертикальные клипы с субтитрами из длинных видео (подкасты, интервью, стримы), на которые есть права.",
        "format": "9:16", "duration": "20–60 секунд", "auto_per_day": 0,
        "stages": [
            st("get", "Скачивание и расшифровка", "Разведчик", "⬇", "Возьми ссылки из раздела «Ссылки на видео» в задании (одна или несколько). Каждое видео скачай (yt-dlp) в src_1.mp4, src_2.mp4, … и распознай речь с таймингами (transcribe) в subs_1.json, subs_2.json, …. Если ссылок в задании нет — ничего не выдумывай, остановись и попроси владельца прислать ссылку."),
            st("pick", "Поиск моментов", "Редактор", "🎯", "По каждому subs_N.json выбери 3 самых сильных законченных момента 20–60 сек (крючок в начале, панчлайн в конце), moments.json: [{src,start,end,title,hook}]."),
            st("cut", "Монтаж клипов", "Монтажёр", "🎬", "Нарежь моменты в 1080x1920 (лицо/центр в кадре, размытый фон если нужно), субтитры по словам крупно, final.mp4, final_2.mp4, … + publish.json со списком.", approve=True),
            dict(PUBLISH),
        ]},
    "clips_ig": {
        "name": "Нарезки для Instagram", "emoji": "📺", "icon": "📺",
        "about": "Ссылки на видео → лучшие моменты → вертикальные клипы 9:16 с субтитрами для Reels",
        "goal": "Короткие вертикальные клипы для Instagram Reels из видео, на которые есть права (ссылки даёт владелец).",
        "format": "9:16", "duration": "15–60 секунд", "auto_per_day": 0,
        "stages": [
            st("get", "Скачивание и расшифровка", "Разведчик", "⬇", "Возьми ссылки из раздела «Ссылки на видео» в задании. Каждое видео скачай (yt-dlp) в src_1.mp4, src_2.mp4, … и распознай речь с таймингами (transcribe) в subs_1.json, subs_2.json, …. Если ссылок нет — остановись и попроси владельца прислать ссылку."),
            st("pick", "Поиск моментов", "Редактор", "🎯", "По каждому subs_N.json выбери 2–3 самых ярких момента 15–60 сек (крючок в первую секунду, законченная мысль), moments.json: [{src,start,end,title,hook}]."),
            st("cut", "Монтаж Reels", "Монтажёр", "🎬", "Нарежь моменты в 1080x1920 для Reels (лицо в центре, размытый фон сверху и снизу), субтитры по словам крупно, final.mp4, final_2.mp4, … + publish.json со списком. Знак чужого канала не ставь и не убирай.", approve=True),
            dict(PUBLISH),
        ]},
}


for _k, _m in {"cartoon": {},
               "facts": {"idea": "marketing-tiktok-strategist", "edit": "marketing-short-video-editing-coach"},
               "clips": {"pick": "marketing-short-video-editing-coach"}}.items():
    for _s in TEMPLATES[_k]["stages"]:
        _s["persona"] = _m.get(_s["key"], "")


# ======================================================================= цеха

def _safe_id(part: str) -> str:
    """Идентификатор цеха/ролика приходит из запроса — не пускаем «..», слэши и нули выше папки студии."""
    part = str(part)
    if not part or "/" in part or "\\" in part or part in (".", "..") or "\x00" in part:
        return "__invalid__"
    return part


def ws_dir(wid: str) -> Path:
    return WS / _safe_id(wid)


def ws_list() -> list[dict]:
    out = []
    if WS.exists():
        for d in sorted(WS.iterdir()):
            if d.is_dir() and not d.name.startswith("_"):
                w = rj(d / "workshop.json")
                if w:
                    out.append(w)
    return sorted(out, key=lambda w: w.get("order", 99))


def ws_get(wid: str) -> dict | None:
    return rj(ws_dir(wid) / "workshop.json") if wid and ID_RE.match(wid) else None


def ws_save(w: dict):
    w["updated"] = now()
    wj(ws_dir(w["id"]) / "workshop.json", w)


def slug(name: str) -> str:
    tr = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "a b v g d e e zh z i y k l m n o p r s t u f h c ch sh sch - y - e yu ya".split()))
    tr.update({"ъ": "", "ь": ""})
    s = "".join(tr.get(c, c) for c in (name or "").lower())
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:24] or "ceh"
    base, i = s, 2
    while ws_dir(s).exists() or any(a["id"] == s for a in _agents()):
        s, i = f"{base}_{i}", i + 1
    return s


def _agents() -> list[dict]:
    try:
        return O["load_agents"]()
    except Exception:
        return []


def ws_create(data: dict) -> dict:
    stages = data.get("stages") or []
    clean = []
    for s in stages:
        if not (s.get("name") or "").strip():
            continue
        kind = s.get("type") if s.get("type") in ("ai", "publish", "owner") else "ai"
        clean.append({"key": re.sub(r"[^a-z0-9_]", "", (s.get("key") or "").lower()) or f"s{len(clean) + 1}",
                      "name": s["name"].strip()[:60], "who": (s.get("who") or s["name"]).strip()[:40],
                      "emoji": (s.get("emoji") or "⚙")[:4], "do": (s.get("do") or "").strip()[:3000],
                      "approve": bool(s.get("approve")), "type": kind,
                      "persona": re.sub(r"[^\w\-]", "", s.get("persona") or "")[:80]})
    if not clean:
        raise ValueError("Нужен хотя бы один этап")
    wid = data.get("id") if data.get("id") and ID_RE.match(data["id"]) and not ws_dir(data["id"]).exists() else slug(data.get("name", ""))
    w = {"id": wid, "name": (data.get("name") or "Новый цех").strip()[:40], "emoji": (data.get("emoji") or "🏭")[:4],
         "kind": "pipeline", "goal": (data.get("goal") or "").strip()[:4000], "style": (data.get("style") or "").strip()[:3000],
         "format": data.get("format") or "9:16", "duration": data.get("duration") or "",
         "lang": data.get("lang") or "ru", "auto_per_day": int(data.get("auto_per_day") or 0),
         "backlog": int(data.get("backlog") or 2), "active": True, "stages": clean,
         "publish": dict({"tiktok": False, "youtube": False, "times": ["12:00", "19:00"], "hashtags": "", "auto": False},
                         **(data.get("publish") or {})),
         "created": now(), "order": len(ws_list()) + 10, "color": data.get("color") or "#74b9ff"}
    if isinstance(data.get("inputs"), dict):
        w["inputs"] = {k: bool(data["inputs"].get(k)) for k in ("links", "watch")}
    ws_dir(wid).mkdir(parents=True, exist_ok=True)
    (ws_dir(wid) / "items").mkdir(exist_ok=True)
    ws_save(w)
    ws_update(wid, {"publish": data.get("publish") or {}})
    w = ws_get(wid)
    if data.get("bible"):
        (ws_dir(wid) / "bible.md").write_text(str(data["bible"])[:20000], encoding="utf-8")
    ws_update(wid, {k: data[k] for k in ("ideas_mode", "hero", "style_preset", "ai") if k in data})
    if (data.get("hero") or {}).get("img"):              # картинка героя от владельца — образец для эскиза
        hero_upload(wid, data["hero"]["img"])
    w = ws_get(wid)
    if hero_of(w)["on"]:
        threading.Thread(target=hero_sketch, args=(wid,), daemon=True).start()
    log(f"создан цех «{w['name']}» ({wid}), этапов {len(clean)}")
    return w


def ws_update(wid: str, patch: dict) -> str:
    w = ws_get(wid)
    if not w:
        return "Нет такого цеха"
    for k in ("name", "emoji", "goal", "style", "format", "duration", "lang", "color"):
        if k in patch:
            w[k] = str(patch[k])[:4000]
    for k in ("auto_per_day", "backlog"):
        if k in patch:
            w[k] = max(0, min(20, int(patch[k] or 0)))
    if "active" in patch:
        w["active"] = bool(patch["active"])
    if "tg_notify" in patch:
        w["tg_notify"] = bool(patch["tg_notify"])
    if isinstance(patch.get("voices"), dict):         # голос персонажа, выбранный владельцем на слух
        vs = w.setdefault("voices", {})
        for who, x in patch["voices"].items():
            who = str(who).strip()[:40]
            if not x:
                vs.pop(who, None)
            elif who and re.fullmatch(r"(cb_)?[a-z]{2}-[A-Z]{2}-\w+Neural|el_[A-Za-z0-9]{10,40}|oa_[a-z]{2,12}", str(x.get("voice", ""))):
                vs[who] = {"voice": x["voice"], "rate": re.sub(r"[^\d+\-%]", "", str(x.get("rate") or "+0%"))[:5] or "+0%"}
                if x["voice"].startswith("cb_"):      # образец тембра для Chatterbox храним в цехе (проба может смениться)
                    src = vt_dir(w["id"]) / f"{x['voice'][3:]}.mp3"
                    if src.exists():
                        (ws_dir(w["id"]) / "voices").mkdir(exist_ok=True)
                        shutil.copy2(src, ws_dir(w["id"]) / "voices" / f"{x['voice'][3:]}.mp3")
    if "ai" in patch:                                  # свой ИИ и модель для этого цеха ("" — как в офисе)
        w["ai"] = ai_clean(patch["ai"])
    if patch.get("style_preset") in STYLE_IDS:
        w["style_preset"] = patch["style_preset"]
    if patch.get("ideas_mode") in IDEAS_MODES:
        w["ideas_mode"] = patch["ideas_mode"]
    if isinstance(patch.get("hero"), dict):
        h = hero_of(w)
        for k in ("name", "desc"):
            if k in patch["hero"]:
                h[k] = str(patch["hero"][k] or "").strip()[:2000]
        if "on" in patch["hero"]:
            h["on"] = bool(patch["hero"]["on"])
        w["hero"] = h
    if isinstance(patch.get("inputs"), dict):         # какие поля показывать в «Новый ролик»: ссылки, слежка за каналами
        w["inputs"] = {k: bool(patch["inputs"].get(k)) for k in ("links", "watch")}
    if "publish" in patch and isinstance(patch["publish"], dict):
        p = w.setdefault("publish", {})
        for k in ("tiktok", "youtube", "instagram", "auto"):
            if k in patch["publish"]:
                p[k] = bool(patch["publish"][k])
        if "instagram_agent" in patch["publish"]:
            p["instagram_agent"] = re.sub(r"[^\w\-]", "", str(patch["publish"]["instagram_agent"]))[:40]   # "self" — свой аккаунт цеха
        if "hashtags" in patch["publish"]:
            p["hashtags"] = str(patch["publish"]["hashtags"])[:500]
        if "times" in patch["publish"]:
            t = patch["publish"]["times"]
            t = t if isinstance(t, list) else re.split(r"[,\s]+", str(t))
            p["times"] = sorted({x.zfill(5) for x in t if re.fullmatch(r"\d{1,2}:\d{2}", x or "")})
    if "stages" in patch and isinstance(patch["stages"], list):
        new = []
        for s in patch["stages"]:
            if not (s.get("name") or "").strip():
                continue
            new.append({"key": re.sub(r"[^a-z0-9_]", "", (s.get("key") or "").lower()) or f"s{len(new) + 1}",
                        "name": s["name"].strip()[:60], "who": (s.get("who") or s["name"]).strip()[:40],
                        "emoji": (s.get("emoji") or "⚙")[:4], "do": (s.get("do") or "").strip()[:3000],
                        "approve": bool(s.get("approve")),
                        "type": s.get("type") if s.get("type") in ("ai", "publish", "owner") else "ai",
                        "persona": re.sub(r"[^\w\-]", "", s.get("persona") or "")[:80]})
        if new:
            # ролики в работе держатся за номер этапа — переносим их на тот же этап в новом списке (по key, потом по названию)
            old = w.get("stages") or []
            def _map(i):
                if i >= len(old):
                    return min(i, len(new) - 1)
                o = old[i]
                for j, n in enumerate(new):
                    if n["key"] == o.get("key"):
                        return j
                for j, n in enumerate(new):
                    if n["name"].lower() == (o.get("name") or "").lower():
                        return j
                return min(i, len(new) - 1)
            if [x.get("key") for x in old] != [x["key"] for x in new]:
                for it in items(wid):
                    if it.get("status") in ("done", "ready"):
                        continue
                    ns = _map(int(it.get("stage") or 0))
                    if ns != it.get("stage"):
                        it["stage"] = ns
                        item_save(wid, it)
            w["stages"] = new
    if "bible" in patch:
        (ws_dir(wid) / "bible.md").write_text(str(patch["bible"])[:20000], encoding="utf-8")
    ws_save(w)
    return "Сохранено"


def ws_delete(wid: str) -> str:
    """Цех не стираем — переносим в workshops/_archive (ролики и файлы остаются)."""
    w = ws_get(wid)
    if not w:
        return "Нет такого цеха"
    for it in items(wid):
        if it.get("status") == "working":
            kill_tree(it.get("pid", 0))
    dst = WS / "_archive" / f"{wid}_{dt.datetime.now():%Y%m%d_%H%M}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(ws_dir(wid)), str(dst))
    log(f"цех «{w['name']}» убран в архив: {dst}")
    return f"Цех убран в архив ({dst}) — файлы целы"


def bible(wid: str) -> str:
    f = ws_dir(wid) / "bible.md"
    return f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""


def lessons(wid: str) -> str:
    f = ws_dir(wid) / "lessons.md"
    return f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""


def add_lesson(wid: str, text: str):
    f = ws_dir(wid) / "lessons.md"
    lines = [l for l in (lessons(wid).splitlines()) if l.strip()]
    lines.append(f"- {dt.datetime.now():%d.%m} {text.strip()[:300]}")
    f.write_text("\n".join(lines[-40:]) + "\n", encoding="utf-8")


# ======================================================================= карточки (ролики)

def item_dir(wid: str, iid: str) -> Path:
    return ws_dir(wid) / "items" / _safe_id(iid)


def items(wid: str) -> list[dict]:
    d = ws_dir(wid) / "items"
    out = []
    if d.exists():
        for x in d.iterdir():
            it = rj(x / "item.json")
            if it:
                out.append(it)
    return sorted(out, key=lambda i: i.get("created", ""), reverse=True)


def item_get(wid: str, iid: str) -> dict | None:
    return rj(item_dir(wid, iid) / "item.json") if iid and ITEM_RE.match(iid) else None


def item_save(wid: str, it: dict):
    it["updated"] = now()
    wj(item_dir(wid, it["id"]) / "item.json", it)


def item_new(wid: str, brief: str = "", source: str = "owner", title: str = "", status: str = "queued") -> dict:
    iid = f"{dt.datetime.now():%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    it = {"id": iid, "ws": wid, "title": title or (brief.strip().split("\n")[0][:60] if brief.strip() else ""),
          "brief": brief.strip()[:4000], "stage": 0, "status": status, "source": source, "created": now(),
          "history": [], "comments": [], "tries": 0, "pid": 0}
    d = item_dir(wid, iid)
    (d / "input").mkdir(parents=True, exist_ok=True)
    item_save(wid, it)
    return it


def files_of(wid: str, iid: str) -> list[dict]:
    d = item_dir(wid, iid)
    out = []
    if d.exists():
        for f in sorted(d.rglob("*")):
            if f.is_file() and ".job" not in f.parts and f.name != "item.json" and "node_modules" not in f.parts:
                rel = f.relative_to(d).as_posix()
                if rel.count("/") > 3:
                    continue
                out.append({"f": rel, "size": f.stat().st_size, "t": f.stat().st_mtime})
    return out[:3000]


def finals(wid: str, iid: str) -> list[Path]:
    d = item_dir(wid, iid)
    fs = sorted(d.glob("final*.mp4"), key=lambda p: (len(p.stem), p.stem))
    return fs


# ======================================================================= главный герой цеха и идеи роликов
IDEAS_MODES = ("auto", "approve", "mine")      # цех придумывает сам · цех предлагает — владелец одобряет · только идеи владельца
HERO_EXT = (".png", ".jpg", ".jpeg", ".webp")


def hero_dir(wid: str) -> Path:
    return ws_dir(wid) / "hero"


def hero_of(w: dict) -> dict:
    return dict({"on": False, "name": "", "desc": "", "status": "none", "note": "", "busy": False}, **(w.get("hero") or {}))


def hero_files(wid: str) -> list[str]:
    d = hero_dir(wid)
    return sorted(p.name for p in d.iterdir() if p.suffix.lower() in HERO_EXT) if d.exists() else []


def hero_set(wid: str, **kw):
    w = ws_get(wid)
    if w:
        w["hero"] = dict(hero_of(w), **kw)
        ws_save(w)


def hero_upload(wid: str, data_url: str) -> str:
    """Картинка героя от владельца (data:image/...;base64,…) — образец для художника."""
    import base64
    m = re.match(r"data:image/(png|jpe?g|webp);base64,(.+)", data_url or "", re.S)
    if not m:
        return "Нужна картинка PNG, JPG или WEBP"
    raw = base64.b64decode(m.group(2))
    if len(raw) > 12 * 1024 * 1024:
        return "Картинка больше 12 МБ"
    d = hero_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    ext = "jpg" if m.group(1).startswith("jp") else m.group(1)
    (d / f"ref_owner.{ext}").write_bytes(raw)
    return "Картинка героя загружена"


def hero_pin(wid: str, iid: str, rel: str, name: str = "", desc: str = "") -> str:
    """Зафиксировать героя по картинке из готового ролика цеха: копируем её и все его позы рядом (тот же префикс имени)."""
    src = file_path(wid, iid, rel)
    if not src or src.suffix.lower() not in HERO_EXT:
        return "Картинка не найдена"
    d = hero_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob("hero_*"):
        old.unlink()
    prefix = re.split(r"[_\-]", src.stem)[0]
    n = 0
    for f in sorted(src.parent.glob(f"{prefix}*")):
        if f.suffix.lower() in HERO_EXT and n < 24:
            shutil.copy2(f, d / f"hero_{f.name}")
            n += 1
    shutil.copy2(src, d / f"hero_main{src.suffix.lower()}")
    w = ws_get(wid)
    h = hero_of(w)
    hero_set(wid, on=True, status="approved", note="", name=(name or h["name"] or prefix.capitalize())[:80],
             desc=(desc or h["desc"])[:2000])
    log(f"{w['name']}: главный персонаж закреплён — {src.name} (+{n} поз)")
    return f"Главный персонаж закреплён: {n} картинок. Дальше все ролики цеха — с ним"


def _is3d(w: dict) -> bool:
    # объёмный герой нужен для 3D-движка стиля (всё, кроме плоской 2D-студии) или 3D-этапов в шаблоне
    if style_engine(w) == "blender" and (style_preset_of(w).get("id") not in ("studio2d", "flat")):
        return True
    return any(re.search(r"blender|3d|3д", (x.get("do") or "") + " " + (x.get("name") or ""), re.I) and
               re.search(r"модел|3d|3д", (x.get("do") or "") + " " + (x.get("name") or ""), re.I) for x in w.get("stages", []))


def _hero_how(w: dict) -> str:
    if _is3d(w) and blender_exe():
        return f"""Сделай героя в 3D в Blender ("{blender_exe()}" -b -P hero.py, в начале hero.py:
exec(open(r"{TOOLS / 'blender_gpu.py'}", encoding="utf-8").read()); setup_render(bpy.context.scene, engine="EEVEE")):
- модель: мягкие простые формы, большая голова, выразительные глаза, 3–4 цвета, toon-материал; риг или shape keys рта/глаз;
- сохрани hero.blend в текущей папке (весь герой в коллекции "Hero");
- hero_main.png 800×800 — рендер героя крупно, спокойная поза, мягкий свет;
- hero_sheet.png 1600×900 — 4 рендера: анфас, три четверти, радость, испуг;"""
    if is_toon(w):
        run = f'"{studio_py()}" "{TOOLS / "toon.py"}"'
        return f"""Героя рисует встроенный мультяшный движок (не Pillow и не SVG). Сначала прочитай: {run} docs
- movie.json: "style":"{style_preset_of(w).get('toon', 'classic')}", "subs": false, в chars — один герой: подбери вид, причёску, одежду, цвета и аксессуары под описание и образцы
  (чего нет в движке — дорисуй в ext.py: def acc_имя(c, b, t) — аксессуар в координатах головы, и добавь имя в acc); одна сцена с фоном "gradient" и этим героем;
- {run} chars movie.json --out hero_sheet.png — герой с разными эмоциями и позами; ОТКРОЙ, сравни с описанием, поправь;
- {run} still movie.json --t 1 --out hero_main.png — герой крупно (shots: medium);
- в hero.md обязательно вставь JSON героя из chars целиком — по нему он будет одинаковым во всех роликах;"""
    return """Сделай в текущей папке кодом (Python + Pillow или cairo — так, как цех рисует мультики):
- hero_sheet.png 1600×900 — герой в полный рост: спокойная поза, радость, испуг, злость; одинаковые формы, цвета, одежда;
- hero_main.png 800×800 — герой крупно, спокойная поза, прозрачный или однотонный фон;"""


def hero_sketch(wid: str, comment: str = ""):
    """Художник рисует эскиз главного героя на одобрение: лист с позами и эмоциями в hero/."""
    w = ws_get(wid)
    if not w:
        return
    h = hero_of(w)
    hero_set(wid, busy=True, status="drawing", note="")
    d = hero_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    refs = "\n".join(f"- {d / f}" for f in hero_files(wid) if f.startswith("ref_")) or "- нет, рисуй по описанию"
    prompt = f"""Ты — художник цеха «{w['name']}» ИИ-студии. Нарисуй ГЛАВНОГО ПЕРСОНАЖА цеха на одобрение владельцу.
Цель цеха: {w.get('goal') or '—'}
Стиль цеха: {w.get('style') or '—'}{style_preset_prompt(w)}
Имя героя: {h['name'] or 'придумай короткое'}
Описание от владельца: {h['desc'] or 'нет — придумай по цели цеха'}
Образцы от владельца (открой и повтори внешность):
{refs}
{('Замечания владельца к прошлому эскизу — исправь: ' + comment) if comment else ''}
{style_prompt(w)}

{_hero_how(w)}
- hero.md — описание внешности словами (рост, формы, цвета HEX, одежда, причёска, отличительные черты), чтобы любой художник повторил.
Простые узнаваемые формы, чёткий контур, 3–4 основных цвета. Не трогай файлы ref_*. Ответь одной строкой: что нарисовал."""
    try:
        O["_claude"](prompt, ["Bash", "Read", "Write", "Edit"], d, 900, light=False)
        ok = (d / "hero_main.png").exists() or (d / "hero_sheet.png").exists()
        hero_set(wid, busy=False, status="review" if ok else "none",
                 note="" if ok else "Художник не сохранил эскиз — нажми «Нарисовать эскиз» ещё раз")
        if ok:
            log(f"{w['name']}: эскиз главного персонажа готов — нужна твоя проверка")
            try:
                O["notify_hero"](w)
            except Exception:
                pass
    except Exception as e:
        hero_set(wid, busy=False, status="none", note=f"не получилось: {str(e)[:200]}")


def hero_approve(wid: str) -> str:
    d = hero_dir(wid)
    md = d / "hero.md"
    if md.exists():
        hero_set(wid, desc=md.read_text(encoding="utf-8")[:2000])
    hero_set(wid, status="approved", note="")
    return "Главный персонаж утверждён — все новые ролики будут с ним"


def hero_prompt(w: dict) -> str:
    h = hero_of(w)
    if not h["on"]:
        return ""
    files = hero_files(w["id"])
    imgs = "\n".join(f"- {hero_dir(w['id']) / f}" for f in files) or "- картинок пока нет"
    if h["status"] == "approved":
        return f"""
# Главный персонаж цеха — УТВЕРЖДЁН ВЛАДЕЛЬЦЕМ, внешность менять НЕЛЬЗЯ
Имя: {h['name'] or '—'}
Описание: {h['desc'] or '—'}
Образцы (открой перед работой и рисуй героя ровно таким — те же формы, цвета, одежда, причёска):
{imgs}
Он — главный герой каждого ролика. Нужна новая поза или эмоция — дорисуй её в том же стиле, сохранив узнаваемость.
Готовые картинки героя можно копировать в art/ ролика и использовать как есть.
{('3D-модель героя: ' + str(hero_dir(w['id']) / 'hero.blend') + ' — в Blender только append (Object/Collection), не моделируй заново.') if (hero_dir(w['id']) / 'hero.blend').exists() else ''}
"""
    return f"""
# Главный персонаж цеха — ещё не утверждён владельцем
Владелец хочет постоянного героя: {h['name'] or ''} — {h['desc'] or 'описание не задано'}. Образцы: {imgs}
"""


# ======================================================================= голоса цеха (подбор на слух)
VOICE_CANDIDATES = [
    ("ru-RU-DmitryNeural", "Дмитрий — мужской, русский"), ("ru-RU-SvetlanaNeural", "Светлана — женский, русский"),
    ("ru-RU-DariyaNeural", "Дарья — женский, русский"),
    ("en-US-AndrewMultilingualNeural", "Эндрю — мужской, живой (многоязычный)"),
    ("en-US-BrianMultilingualNeural", "Брайан — мужской, молодой (многоязычный)"),
    ("de-DE-FlorianMultilingualNeural", "Флориан — мужской (многоязычный)"),
    ("fr-FR-RemyMultilingualNeural", "Реми — мужской (многоязычный)"),
    ("en-US-AvaMultilingualNeural", "Ава — женский, тёплый (многоязычный)"),
    ("en-US-EmmaMultilingualNeural", "Эмма — женский (многоязычный)"),
    ("de-DE-SeraphinaMultilingualNeural", "Серафина — женский (многоязычный)"),
    ("fr-FR-VivienneMultilingualNeural", "Вивьен — женский (многоязычный)"),
]


# ======================================================================= эталон качества (видео/картинка владельца)
def style_dir(wid: str) -> Path:
    return ws_dir(wid) / "style_ref"


def style_state(wid: str) -> dict:
    d = style_dir(wid)
    st = rj(d / "state.json", {}) or {}
    st["frames"] = sorted(p.name for p in d.glob("ref_*.jpg")) if d.exists() else []
    st["guide"] = (d / "style.md").read_text(encoding="utf-8") if (d / "style.md").exists() else ""
    return st


def style_del(wid: str) -> str:
    d = style_dir(wid)
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    return "Эталон убран — цех рисует в своём стиле"


def style_ref_process(wid: str, src: Path):
    """Видео-эталон → 12 кадров (только картинка; голоса чужих людей не берём) → арт-директор пишет style.md:
    точные правила рисовки, анимации, камеры, эффектов и подачи озвучки, чтобы цех достигал этого уровня."""
    d = style_dir(wid)
    wj(d / "state.json", {"busy": True, "msg": "⏳ разбираю эталон…"})
    try:
        for f in d.glob("ref_*.jpg"):
            f.unlink()
        if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", "scale=720:-2", str(d / "ref_01.jpg")],
                           capture_output=True, creationflags=NOWIN)
        else:
            dur = 0.0
            try:
                dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)],
                                           capture_output=True, text=True, creationflags=NOWIN).stdout.strip() or 0)
            except Exception:
                pass
            n = 12
            for i in range(n):
                t = max(0.2, dur * (i + 0.5) / n) if dur else i * 2
                subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
                                "-vf", "scale=720:-2", "-q:v", "3", str(d / f"ref_{i + 1:02d}.jpg")], capture_output=True, creationflags=NOWIN)
        frames = sorted(d.glob("ref_*.jpg"))
        if not frames:
            wj(d / "state.json", {"busy": False, "msg": "⚠️ не получилось взять кадры из файла"})
            return
        w = ws_get(wid)
        lst = "\n".join(f"- {f}" for f in frames)
        prompt = f"""Ты — арт-директор анимационной студии. Владелец цеха «{w['name']}» прислал ЭТАЛОН качества:
так должны выглядеть мультики цеха (тема роликов не важна — важны отрисовка, анимация и подача). Открой и внимательно
рассмотри все кадры:
{lst}
Цель цеха: {w.get('goal') or '—'}
Напиши в {d / 'style.md'} подробное руководство по стилю, по которому художник и аниматор цеха (рисуют кодом: Python+cairo,
Blender 2.5D) смогут повторить ЭТОТ уровень. Конкретно и измеримо, без общих слов:
1. Персонажи: пропорции (голова к телу), толщина и цвет контура (px при 1080×1920), форма глаз и блики, брови, рот (набор
   форм рта для речи), детали лица (щетина точками, веснушки, мешки под глазами, румянец, слёзы), волосы, одежда и узоры.
2. Цвет: палитра HEX (кожа, контуры, тени), заливки плоские или с тенью, где тени.
3. Фоны: насколько детальные, узоры (обои, плитка, мебель), размытие фона для глубины, слои.
4. Камера и монтаж: крупные планы, наезды, тряска, смена планов (как часто), композиция кадра 9:16.
5. Анимация: что двигается (моргание, рот, руки, голова), плавность, «отыгрыш» эмоций.
6. Эффекты: частицы (снег, искры, осколки), вспышки, переходы.
7. Озвучка (по манере кадров и жанру): живые эмоциональные голоса, паузы, интонации — как этого добиться нашими средствами.
8. Чек-лист «готово к одобрению» из 8–10 пунктов, по которому аниматор сравнивает свой кадр с эталоном.
Ответь одной строкой: стиль в двух словах."""
        O["_claude"](prompt, ["Read", "Write"], d, 900, light=False)
        ok = (d / "style.md").exists()
        wj(d / "state.json", {"busy": False, "msg": "✅ эталон разобран — цех рисует по нему" if ok else "⚠️ разбор не получился — загрузи ещё раз"})
        if ok:
            log(f"{w['name']}: эталон качества разобран — {len(frames)} кадров, руководство style.md")
        try:
            src.unlink()                      # исходник не храним — кадров и руководства достаточно
        except Exception:
            pass
    except Exception as e:
        wj(d / "state.json", {"busy": False, "msg": f"⚠️ {str(e)[:200]}"})


def style_prompt(w: dict) -> str:
    d = style_dir(w["id"])
    g = d / "style.md"
    if not g.exists():
        return ""
    frames = sorted(d.glob("ref_*.jpg"))
    return f"""
# ЭТАЛОН КАЧЕСТВА ВЛАДЕЛЬЦА — рисуй и анимируй на этом уровне (тема роликов своя, стиль — как у эталона)
Перед работой открой 3–4 кадра эталона и сравни с ними свой результат: {', '.join(str(f) for f in frames[:12])}
{g.read_text(encoding='utf-8')[:6000]}
"""


ELEVEN: dict = {"at": 0, "voices": []}


def eleven_voices() -> list[tuple[str, str]]:
    """Голоса ElevenLabs владельца (свои + готовые), если введён ключ. Кэш 10 минут."""
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        return []
    if ELEVEN["at"] > time.time() - 600:
        return ELEVEN["voices"]
    out = []
    try:
        r = json.loads(urllib.request.urlopen(urllib.request.Request("https://api.elevenlabs.io/v1/voices",
                                                                     headers={"xi-api-key": key}), timeout=30).read())
        vs = sorted(r.get("voices", []), key=lambda v: v.get("category") != "cloned")
        for v in vs[:8]:
            lab = v.get("labels") or {}
            g = {"male": "мужской", "female": "женский"}.get(lab.get("gender", ""), "")
            out.append((f"el_{v['voice_id']}", f"{v.get('name')} — {g} {lab.get('age', '')} (ElevenLabs)".replace("  ", " ")))
    except Exception as e:
        log(f"ElevenLabs: список голосов не получен — {str(e)[:120]}")
    ELEVEN.update(at=time.time(), voices=out)
    return out


OPENAI_VOICES = [("alloy", "Alloy — нейтральный"), ("ash", "Ash — мужской, бодрый"), ("coral", "Coral — женский, тёплый"),
                 ("echo", "Echo — мужской, спокойный"), ("nova", "Nova — женский, живой"), ("onyx", "Onyx — мужской, низкий"),
                 ("sage", "Sage — женский, мягкий"), ("shimmer", "Shimmer — женский, звонкий")]


def openai_voices() -> list[tuple[str, str]]:
    """Голоса OpenAI TTS (говорят по-русски), если владелец ввёл ключ OpenAI."""
    if not os.environ.get("OPENAI_TTS_KEY"):
        return []
    return [(f"oa_{v}", f"{n} (OpenAI)") for v, n in OPENAI_VOICES]


def voice_candidates() -> list[tuple[str, str]]:
    out = list(VOICE_CANDIDATES)
    if tts_py().exists():                  # Chatterbox на видеокарте: тот же тембр, но живая эмоциональная подача
        out += [("cb_ru-RU-DmitryNeural", "Дмитрий — живой, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_en-US-BrianMultilingualNeural", "Брайан — живой, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_ru-RU-SvetlanaNeural", "Светлана — живая, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_en-US-AvaMultilingualNeural", "Ава — живая, с эмоциями (Chatterbox, видеокарта)")]
    return out + eleven_voices() + openai_voices()


def vt_dir(wid: str) -> Path:
    return ws_dir(wid) / "voice_test"


def voice_test(wid: str, text: str):
    """Одна фраза — всеми голосами: владелец слушает и назначает голос каждому персонажу."""
    d = vt_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*.mp3"):
        f.unlink()
    (d / "text.txt").write_text(text, encoding="utf-8")
    cands = voice_candidates()
    st = {"busy": True, "done": 0, "total": len(cands), "err": ""}
    wj(d / "state.json", st)
    for v, _ in cands:
        try:
            r = subprocess.run(voice_cmd(v, d / "text.txt", d / f"{v}.mp3", d), capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=600, creationflags=NOWIN)
            if r.returncode != 0:
                st["err"] = (r.stderr or "").strip().splitlines()[-1][:200] if r.stderr else "не получилось"
        except Exception as e:
            st["err"] = str(e)[:200]
        st["done"] += 1
        wj(d / "state.json", st)
    st["busy"] = False
    wj(d / "state.json", st)


def voice_cmd(v: str, text_file: Path, out: Path, ref_dir: Path, rate: str = "+0%") -> list[str]:
    """Команда озвучки для голоса v: edge (ru-RU-…Neural), cb_<edge> — Chatterbox с тембром этого голоса, el_<id> — ElevenLabs, oa_<voice> — OpenAI."""
    tts = str(TOOLS / "tts.py")
    if v.startswith("cb_"):
        ref = ref_dir / f"{v[3:]}.mp3"
        return [str(tts_py()), tts, "--engine", "chatterbox", "--ref", str(ref), "--emotion", "0.7", "--lang", "ru",
                "--text-file", str(text_file), "--out", str(out)]
    if v.startswith("el_"):
        return [str(studio_py()), tts, "--engine", "eleven", "--voice", v[3:], "--text-file", str(text_file), "--out", str(out)]
    if v.startswith("oa_"):
        return [str(studio_py()), tts, "--engine", "openai", "--voice", v[3:], "--text-file", str(text_file), "--out", str(out)]
    return [str(studio_py()), tts, "--text-file", str(text_file), "--voice", v, "--rate", rate, "--out", str(out)]


def voice_test_state(wid: str) -> dict:
    d = vt_dir(wid)
    st = rj(d / "state.json", {}) or {}
    have = {f.stem for f in d.glob("*.mp3")} if d.exists() else set()
    st["voices"] = [{"id": v, "name": n, "ok": v in have} for v, n in voice_candidates()]
    st["eleven"] = bool(os.environ.get("ELEVENLABS_API_KEY"))
    st["openai"] = bool(os.environ.get("OPENAI_TTS_KEY"))
    st["chatterbox"] = tts_py().exists()
    st["gpu"] = gpu_info().get("name", "")
    st["text"] = (d / "text.txt").read_text(encoding="utf-8") if (d / "text.txt").exists() else ""
    return st


def voices_prompt(w: dict) -> str:
    vs = w.get("voices") or {}
    if not vs:
        return ""
    def cmd(x):
        v = x["voice"]
        c = voice_cmd(v, Path("реплика.txt"), Path("реплика.mp3"), ws_dir(w["id"]) / "voices", x.get("rate") or "+0%")
        return " ".join(f'"{a}"' if (" " in a or "\\" in a) else a for a in c)
    lines = "\n".join(f"- {who}: {cmd(x)}" for who, x in vs.items())
    return f"""
# Голоса цеха — ВЫБРАНЫ ВЛАДЕЛЬЦЕМ НА СЛУХ, используй ровно их
{lines}
Команды выше — готовые: меняй только файлы реплики. Chatterbox (--engine chatterbox) — играет эмоции, --emotion 0.4 спокойно …
0.9 крик/истерика: подбирай под эмоцию реплики. ElevenLabs (--engine eleven) — самый живой; --stability 0.25 для сильных эмоций. OpenAI (--engine openai) — живой, ровный.
Если команда голоса упала (нет ключа, лимит, нет видеокарты) — озвучь эту реплику обычным голосом ru-RU-DmitryNeural/SvetlanaNeural
и напиши в отчёте, что случилось. Все команды сами чистят звук и выравнивают громкость. Не сдвигай тон больше чем на ±4Hz
и не добавляй эхо/фильтры — от этого голос звучит роботом. Эмоцию передавай текстом: восклицания, многоточия, короткие фразы.
"""


def ideas_file(wid: str) -> Path:
    return ws_dir(wid) / "ideas.json"


def ideas(wid: str) -> list[dict]:
    try:
        return json.loads(ideas_file(wid).read_text(encoding="utf-8"))
    except Exception:
        return []


def ideas_save(wid: str, lst: list[dict]):
    ideas_file(wid).write_text(json.dumps(lst[-300:], ensure_ascii=False, indent=1), encoding="utf-8")


def idea_add(wid: str, title: str, pitch: str, by: str = "owner", status: str = "approved") -> dict:
    lst = ideas(wid)
    x = {"id": uuid.uuid4().hex[:8], "title": title.strip()[:120], "pitch": pitch.strip()[:1500], "by": by,
         "status": status, "created": now()}
    lst.append(x)
    ideas_save(wid, lst)
    return x


def idea_set(wid: str, xid: str, status: str) -> str:
    lst = ideas(wid)
    for x in lst:
        if x["id"] == xid:
            if status == "delete":
                lst.remove(x)
            elif status == "start":
                it = item_new(wid, f"{x['title']}\n{x.get('pitch','')}", "idea", x["title"])
                it["prio"] = 100                      # «Сейчас» — вперёд очереди, цех берёт сразу
                item_save(wid, it)
                x.update(status="used", iid=it["id"])
            else:
                x["status"] = status
            ideas_save(wid, lst)
            return {"approved": "Идея одобрена — цех возьмёт её в работу по очереди",
                    "rejected": "Идея отклонена", "delete": "Идея удалена",
                    "start": "Ролик по идее запущен"}.get(status, "Готово")
    return "Идея не найдена"


def ideas_generate(wid: str, n: int = 5, hint: str = "") -> str:
    """Агенты придумывают идеи будущих роликов — владелец одобряет или отклоняет."""
    w = ws_get(wid)
    if not w:
        return "Нет такого цеха"
    w["ideas_gen_at"] = now()
    ws_save(w)
    have = "\n".join(f"- {x['title']}" for x in ideas(wid) if x["status"] in ("proposed", "approved", "used")) or "—"
    prompt = f"""Ты — идейщик цеха «{w['name']}». Придумай {n} идей для новых коротких роликов.
Цель цеха: {w.get('goal') or '—'}
Стиль: {w.get('style') or '—'}
{hero_prompt(w)}
Библия цеха (кратко): {bible(wid)[:2500] or '—'}
Уже были или предложены (не повторяй темы):
{have}
Уже выходили ролики:
{recent_titles(wid) or '—'}
{('Пожелание владельца: ' + hint) if hint else ''}
{_SCRIPT_CRAFT if _cartoon_strict(w) else 'Избегай общих мест: конкретный факт, человек, число или ситуация вместо «интересные факты о…».'}
Сначала молча набросай втрое больше идей, вычеркни банальные и похожие, оставь только те, ради которых сам остановил бы ленту.
Каждая идея: цепляющее название (до 70 знаков) и пересказ в 2–3 предложениях — крючок, что происходит, чем цепляет концовка
(в стиле и формате этого цеха: для мультиков — сюжет с поворотом, для познавательных — факт и интрига, для нарезок — тема/герой).
Ответь ТОЛЬКО JSON: {{"ideas": [{{"title": "…", "pitch": "…"}}]}}"""
    try:
        data = O["_json_from"](think(w, prompt, [], ws_dir(wid), 600))
    except Exception as e:
        return f"Идеи не получились: {str(e)[:160]}"
    got = 0
    for x in (data.get("ideas") or [])[:n]:
        if (x.get("title") or "").strip():
            idea_add(wid, x["title"], x.get("pitch") or "", "ai", "proposed")
            got += 1
    if got:
        log(f"{w['name']}: агенты предложили {got} идей — ждут твоего одобрения")
        try:
            O["notify_ideas"](w, got)
        except Exception:
            pass
    return f"Агенты предложили {got} идей — одобри подходящие" if got else "Идеи не получились — попробуй ещё раз"


# ======================================================================= ИИ-этап

def ai_clean(x) -> dict:
    """Выбор ИИ для цеха/ролика: {"engine": "claude|codex|gemini|qwen" или "" (как в офисе), "model": "" (по умолчанию)}."""
    import ai_engines as AI
    x = x if isinstance(x, dict) else {}
    eng = str(x.get("engine") or "")
    eng = eng if eng in AI.ENGINES else ""
    model = re.sub(r"[^\w.:/\-]", "", str(x.get("model") or ""))[:80] if eng else ""
    eff = str(x.get("effort") or "")
    return {"engine": eng, "model": model, "effort": eff if eff in AI.EFFORTS else ""}


def ai_of(w: dict | None, it: dict | None = None) -> dict:
    """Какой ИИ делает этапы: выбор ролика → выбор цеха → общий ИИ офиса."""
    lst = [ai_clean((src or {}).get("ai")) for src in (it, w)]
    eff = next((a["effort"] for a in lst if a["effort"]), "")
    a = next((a for a in lst if a["engine"]), {"engine": "", "model": ""})
    return dict(a, effort=eff)


def think(w: dict, prompt: str, tools: list[str], cwd: Path, timeout: int) -> str:
    """Творческая задача цеха (идеи): тем же ИИ и той же моделью, что делают ролики, — «экономная» модель даёт пресные идеи."""
    import ai_engines as AI
    a = ai_of(w)
    if a["engine"] and AI.exe_of(a["engine"]):
        return AI.run_agent(prompt, tools, cwd, timeout, model=a["model"], eid=a["engine"], effort=a["effort"] or AI.effort_default())
    return O["_claude"](prompt, tools, cwd, timeout, light=False)


def stage_cmd(tools: list[str], add_dirs: list[Path], cwd: Path, out_file: Path,
              w: dict | None = None, it: dict | None = None, kind: str = "") -> tuple[list[str], str, dict]:
    """Команда ИИ-этапа: ИИ, выбранный для ролика или цеха, иначе агент из мастера 🧠 (Claude / Codex / Gemini / Qwen)."""
    import ai_engines as AI
    pick = ai_of(w, it)
    eid = pick["engine"] or cfg().get("WS_ENGINE") or AI.current()
    if not eid:
        raise RuntimeError("ИИ-агент не подключён — нажми 🧠 в офисе")
    if pick["engine"] and not AI.exe_of(eid):
        mine = bool(ai_clean((it or {}).get("ai"))["engine"])
        raise RuntimeError(f"Для этого {'ролика' if mine else 'цеха'} выбран {AI.ENGINES[eid]['name']}, но он не установлен — "
                           f"подключи его в «Подключение ИИ» или выбери другой ИИ "
                           f"{'в карточке ролика (🧠 ИИ этого ролика)' if mine else 'в настройках цеха (🧠 ИИ цеха)'}")
    model = pick["model"] if pick["engine"] == eid else ""
    if not model and eid == "claude":
        try:
            model = cfg().get("WS_MODEL") or O["brain_model"](False)
        except Exception:
            pass
    if not model:
        model = AI.engine_model(eid)
    eff = pick["effort"] or AI.effort_default()
    if kind == "voice" and eff == "high":
        eff = "medium"                            # озвучка — запуск готовых команд, глубоко думать не о чем
    return AI.agent_cmd(eid, tools, cwd, True, model, add_dirs, out_file, effort=eff)


def history_text(wid: str, it: dict) -> str:
    out = []
    for h in it.get("history", [])[-8:]:
        out.append(f"[{h.get('stage_name')}] {h.get('who')}: {str(h.get('text', ''))[:900]}")
    return "\n\n".join(out)


def recent_titles(wid: str, n: int = 25) -> str:
    return "\n".join(f"- {i['title']}" for i in items(wid)[:n] if i.get("title"))


def stage_kind(s: dict) -> str:
    """Что это за этап по смыслу: idea | script | art | voice | anim | '' — ключи и названия у цехов разные."""
    k, n = (s.get("key") or "").lower(), (s.get("name") or "").lower()
    if s.get("type", "ai") != "ai":
        return ""
    for kind, keys, rx in (("anim", ("anim", "edit", "cut", "make", "montage"), r"анимац|монтаж|рендер|сборк"),
                           ("voice", ("voice",), r"озвуч|голос|диктор"), ("script", ("script",), r"сценари"),
                           ("idea", ("idea",), r"иде[яий]|тема и крючок"), ("art", ("art", "model", "characters"), r"персонаж|художн|модел|визуал")):
        if k in keys or re.search(rx, n):
            return kind
    return ""


_SCRIPT_CRAFT = """
Ты пишешь как комедийный сценарист и режиссёр анимации, а не как маркетолог. Зрителя держит ИСТОРИЯ, не «польза».
- Одна сцена-ситуация, один понятный конфликт: герой ОЧЕНЬ чего-то хочет → ему мешают → каждая попытка хуже прошлой → поворот.
  Проверка: перескажи одной фразой «Герой хочет …, но …, поэтому …, и в итоге …». Не получается — сюжета нет, переделай.
- Первая реплика — сразу внутри конфликта (без «Привет», «Однажды», «Знаете ли вы»). К 2-й секунде ясно, что не так.
- Нарастание: минимум 3 ступени, каждая неожиданнее и абсурднее предыдущей. Каждые 5–7 секунд — новое событие, а не разговор.
- Концовка: поворот, который переворачивает смысл начала, и короткий панчлайн ПОСЛЕДНЕЙ репликой. Лучше — петля к началу.
- Герои разные: у каждого своя цель, слабость и манера речи (словечки, темп). По реплике без имени понятно, кто говорит.
- Реплики живые, разговорные, 2–9 слов. Герои не объясняют чувства («я злюсь»), а показывают делом. Никакой морали и канцелярита.
- Показывай, а не рассказывай: в каждой сцене есть действие, предмет или реакция, смешные без звука.
Запрещено: «в мире, где…», сон/«это всё приснилось», объяснение шутки, чужие персонажи и бренды, общие слова, ИИ-штампы."""


def persona_block(w: dict, si: int) -> str:
    s = w["stages"][si]
    # методики маркетологов делали из мультиков рекламные посты: в мультцехе идею и сценарий ведёт блок «Как сделать хорошо»
    if s.get("persona", "").startswith(("marketing-", "design-visual")) and craft(w, si):
        return ""
    t = persona_text(s.get("persona", ""))
    return f"# Твоя экспертиза (методика специалиста — применяй её к задаче этапа)\n{t}\n" if t else ""


def craft(w: dict, si: int) -> str:
    """Как сделать этап хорошо. Важнее старых описаний этапов: цеха, созданные раньше, тоже должны работать по-новому."""
    kind = stage_kind(w["stages"][si])
    if not kind or not (_cartoon_strict(w) and _is_cartoon(w)):
        return ""
    toon, sp, tp = is_toon(w), studio_py(), TOOLS / "toon.py"
    run = f'"{sp}" "{tp}"'
    style = style_preset_of(w).get("toon", "classic")
    t = ""
    if kind == "idea":
        t = _SCRIPT_CRAFT + """
Порядок: 1) набросай 12 идей одной строкой, 2) вычеркни похожие друг на друга, на вышедшее и первое, что пришло в голову (оно приходит всем),
3) оставшиеся оцени по 10 баллам: крючок · конфликт · неожиданность концовки · смешно ли это БЕЗ слов · хватит ли 2–3 героев,
4) лучшую доведи: в idea.md — название, пересказ одной фразой, первая реплика, 3 ступени нарастания, поворот, последняя реплика.
Идея ниже 8 по любому пункту — придумай другую. Если идею дал владелец — эти же вопросы задай ей и усиль, сюжет не меняй."""
    elif kind == "script":
        t = _SCRIPT_CRAFT + """
Порядок: 1) напиши черновик; 2) прочитай вслух глазами скучающего зрителя и отметь места, где он листнёт дальше; 3) перепиши: выкинь 20% слов,
усиль поворот, проверь, что каждая реплика двигает конфликт или смешит; 4) только после этого сохрани script.md.
Для каждой сцены: место и время суток, кто где стоит, действие, план камеры, реплики «Имя (эмоция): текст», звуки и эффекты.
voice.json — [{"n":1,"scene":1,"who":"Имя","text":"…","emotion":"…"}]. Эмоции: neutral happy laugh sad cry angry furious scared surprised smug
think love tired disgust shy dead — у соседних реплик одного героя по возможности разные. Всего 9–18 реплик, 2–3 героя, 3–6 сцен, 25–60 секунд."""
        if toon:
            t += f"\nСцены пиши под возможности движка (фоны, позы, эффекты): {run} docs"
    elif kind == "voice":
        t = """
- Каждому герою — свой голос, заметно отличающийся (мужской/женский, темп). Один и тот же голос во всём ролике — брак.
- Темп живой: обычно --rate +8%…+18%, испуг и злость быстрее, грусть медленнее (-5%). Сильные эмоции — знаками «?!», «…», короткими фразами.
- Слова с неоднозначным ударением и числа пиши словами; ё ставь обязательно. Файлы: voice/01_имя.mp3 … по порядку voice.json.
- Проверь каждый файл ffprobe: пустых и длиннее 6 секунд быть не должно (длинную реплику раздели на две)."""
    elif kind == "art" and toon:
        t = f"""
Мультик рисует встроенный движок — НЕ рисуй персонажей и фоны через Pillow, SVG, cairo или Remotion (так получаются «каляки»).
1) {run} docs — прочитай инструкцию целиком. 2) Собери movie.json ("style":"{style}"): chars — все герои, scenes — по script.md (фон, время суток,
кто где стоит, эмоции, props, fx), lines с text/who/emotion и audio «voice/01_имя.mp3» (озвучка появится на следующем этапе — пока поле audio не пиши).
3) Героев делай непохожими СИЛУЭТОМ и цветом: разные build, причёска, одежда, аксессуар; одежда контрастна фону. Постоянных героев бери из библии один в один.
4) Важный предмет истории, которого в движке нет, нарисуй в ext.py (prop_…, bg_…) аккуратно: 3–6 форм, те же кисти b.shape/b.limb.
5) {run} chars movie.json --out chars.png и {run} sheet movie.json --out storyboard.png — ОТКРОЙ обе картинки и посмотри: герои различимы, эмоция читается,
ничего не перекрыто и не обрезано, фон в тему. Исправь и посмотри ещё раз. JSON персонажей сохрани в bible_update.md, если они новые."""
    elif kind == "anim" and toon:
        t = f"""
Мультик рисует встроенный движок — НЕ рисуй кадры через Pillow, SVG, cairo, Remotion или Blender, даже если так написано в задаче этапа.
1) {run} docs — прочитай инструкцию целиком. 2) Возьми movie.json прошлого этапа (нет — собери по script.md, "style":"{style}"), каждой реплике впиши audio —
файл из voice/. Длительности, губы, моргание, жесты, смену планов и субтитры движок делает сам.
3) Режиссура — то, что делаешь ты: "hook" (3–5 слов на первые секунды); вход/уход/пробежки героев (keys с x); реакция молчащего героя (keys с emotion в момент
чужой реплики); пауза 0.3–0.6 с перед панчлайном (pause); fx и sfx на каждом ударе, испуге и шутке (но не чаще раза в 2 секунды); shots с close на главной реплике;
смена фона или времени суток между сценами; музыка под настроение (music).
4) {run} check movie.json — исправь ВСЕ «ОШИБКА» и «СОВЕТ». 5) {run} sheet movie.json --out sheet.png — ОТКРОЙ и посмотри каждый план придирчиво:
понятно ли без звука, что происходит? читается ли эмоция? нет ли пустых, одинаковых подряд, обрезанных планов? Запиши минимум 3 слабых места, исправь, посмотри снова.
6) {run} render movie.json --out final.mp4. 7) {run} cover movie.json --t СЕКУНДА --text "ДВА-ТРИ СЛОВА" --out cover.jpg — самый эмоциональный кадр; открой и проверь.
8) publish.json. Если skia не найдена: "{sp}" -m pip install skia-python numpy (или uv pip)."""
    elif kind in ("anim", "art"):
        t = """
- Сначала 3 проверочных кадра (общий, средний, крупный) — ОТКРОЙ их и сравни с хорошим мультфильмом: силуэт героя понятен, лицо живое, свет объёмный, фон не пустой.
  Запиши 3 слабых места, исправь и посмотри снова; только потом рендери весь ролик.
- Планы меняются каждые 2–4 секунды: общий → средний → крупный на эмоции. Герой не стоит столбом: моргает, жестикулирует, реагирует на чужие реплики.
- Готовое видео проверь по кадрам (сетка из 12 кадров ffmpeg tile): нет чёрных и застывших мест, субтитры читаются, губы двигаются на репликах."""
    return f"\n# КАК СДЕЛАТЬ ЭТОТ ЭТАП ХОРОШО (важнее задачи этапа ниже, если они противоречат)\n{t.strip()}\n" if t else ""


def build_prompt(w: dict, it: dict, si: int) -> str:
    s = w["stages"][si]
    d = item_dir(w["id"], it["id"])
    try:
        n_in = sum(1 for f in (d / "input").iterdir() if f.is_file())
    except OSError:
        n_in = 0
    many = (f"""
- У владельца МНОГО входных файлов ({n_in} в input/). Не открывай их по одному — не успеешь (на этап {STAGE_TIMEOUT // 60} мин).
  Сначала одним Python-скриптом сделай каталог media_index.json (имя, тип, длительность, размер кадра, вертикальное ли,
  дата съёмки — ffprobe), затем листы просмотра в contact/: по видео — полоска из 4–6 кадров (ffmpeg, scale+tile),
  фото — сетки по 20–30 миниатюр с подписями имён (HEIC читай через ffmpeg или pillow-heif). Смотри листы, а не файлы.
  Если каталог и листы уже есть от прошлого этапа — используй их, не делай заново.
  Отбирай по листам и каталогу; в результат этапа запиши, какие файлы взял и почему, какие отбросил (кратко, группами).""" if n_in > 40 else "")
    comments = [c for c in it.get("comments", []) if c.get("stage") == si or c.get("stage") is None]
    nxt = w["stages"][si + 1]["name"] if si + 1 < len(w["stages"]) else "—"
    return f"""Ты — {s['who']} ({s['emoji']} этап «{s['name']}») в цехе «{w['name']}» ИИ-студии владельца.

# Цех
Цель: {w.get('goal') or '—'}
Стиль и правила: {w.get('style') or '—'}
Формат: {w.get('format', '9:16')}, длительность: {w.get('duration') or 'на твоё усмотрение'}, язык роликов: {w.get('lang', 'ru')}

# Библия цеха (персонажи, стиль, постоянные правила)
{bible(w['id'])[-5000:] or 'пока пусто — если ты создаёшь что-то постоянное (персонажей, стиль), опиши это в bible_update.md'}

{style_preset_prompt(w)}{hero_prompt(w)}{voices_prompt(w)}{style_prompt(w)}
# Уроки цеха (выводы прошлых роликов и замечания владельца — соблюдай)
{lessons(w['id'])[-3000:] or 'пока нет'}

# Ролик
Задание владельца: {it.get('brief') or 'нет — придумай сам в рамках цели цеха'}{chr(10) + 'Идею выбрал владелец — НЕ придумывай другую: разверни именно её (название и сюжет сохрани).' if it.get('source') in ('idea', 'owner') and it.get('brief') else ''}
Название: {it.get('title') or 'ещё нет'}
Уже выходило в цехе (не повторяйся):
{recent_titles(w['id']) or '—'}

# Что сделано на прошлых этапах
{history_text(w['id'], it) or 'это первый этап'}

# Замечания владельца к этому этапу
{chr(10).join(('- [НОВОЕ — исправь обязательно] ' if c.get('state') in ('new', 'taken') else '- ') + c['text'] for c in comments) or 'нет'}
{'Это ПЕРЕДЕЛКА по замечаниям владельца: сначала исправь каждое [НОВОЕ] замечание, остальное не ломай. Первой строкой ответа напиши «ИСПРАВЛЕНО: …» — коротко, что именно изменил по каждому замечанию.' if any(c.get('state') in ('new', 'taken') for c in comments) else ''}

{persona_block(w, si)}{craft(w, si)}
{('# ПРОШЛАЯ ПОПЫТКА ЭТОГО ЭТАПА НЕ ПРИНЯТА — причина (исправь именно это, готовые файлы не переделывай зря):' + chr(10) + str(it.get('last_fail'))[-1500:] + chr(10)) if it.get('last_fail') else ''}
# Твоя задача на этом этапе
{s['do'] or s['name']}
Следующий этап: «{nxt}» — оставь ему всё нужное в файлах.

# Склад инструментов на этом ПК (Windows)
{tools_text()}

# Правила
- Работай ТОЛЬКО в папке ролика: {d} (входные файлы владельца — input/). Чужие папки, офис и агентов не трогай.{many}
- Ключи, пароли, токены, .env, settings.txt — не читай и не выводи.
- Озвучка — только через {TOOLS / 'tts.py'} (он сам чистит звук и выравнивает громкость). Тон голоса не сдвигай больше ±4Hz,
  эхо и фильтры на голос не накладывай — от этого голос звучит роботом. Голоса из блока «Голоса цеха» (если есть) — обязательны.
- Используй только материалы, которые можно публиковать (свои, сток с лицензией, файлы владельца).
- Итоговое видео — final.mp4 (несколько — final_2.mp4 …), обложка cover.jpg, текст публикации publish.json
  {{"title": "…", "description": "…", "hashtags": "#… #…"}} — если это твой этап.
- Если узнал название ролика — запиши его одной строкой в title.txt.
- Не ставь программы в систему; пакеты Python — только в Python студии.
- В конце ответа: 3–6 строк по-русски — что сделал и какие файлы. Последней строкой «УРОК: …» — один вывод на будущее.
"""


def start_stage(w: dict, it: dict):
    si = it["stage"]
    it.pop("retry_at", None)
    it.pop("limit_requeued", None)
    it.pop("empty_requeued", None)
    if (it.get("error") or "").startswith("ИИ упёрся в лимит"):
        it["error"] = ""
    d = item_dir(w["id"], it["id"])
    job = d / ".job" / f"s{si}_{int(time.time())}"
    job.mkdir(parents=True, exist_ok=True)
    (job / "prompt.txt").write_text(build_prompt(w, it, si), encoding="utf-8")
    tools = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite"]
    adds = [TOOLS]
    if remotion_dir().exists():
        adds.append(remotion_dir())
    cmd_, parse_, envx_ = stage_cmd(tools, adds, d, job / "last_message.txt", w, it, stage_kind(w["stages"][si]))
    wj(job / "job.json", {"cmd": cmd_, "parse": parse_, "cwd": str(d), "timeout": STAGE_TIMEOUT})
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PIXABAY_KEY=_pixabay(), HF_HOME=str(BASE / "tts" / "hf"), **envx_)
    p = subprocess.Popen([sys.executable, str(TOOLS / "runner.py"), str(job)], cwd=str(d), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=DETACH)
    it.update(status="working", pid=p.pid, job=str(job), started=time.time(), error="")
    took = False
    for c in it.get("comments", []):
        if c.get("state") == "new" and c.get("stage") in (si, None):
            c.update(state="taken", taken_at=now(), who=w["stages"][si]["who"])
            took = True
    item_save(w["id"], it)
    if took:
        fix_notify(w, it, "taken")
    _staff(w, si, f"{it.get('title') or 'новый ролик'}: {w['stages'][si]['name'].lower()}…")
    log(f"{w['name']}: {w['stages'][si]['who']} взялся за «{it.get('title') or it['id']}» ({w['stages'][si]['name']})")


def _staff(w: dict, si: int, msg: str, sec: int = 1800):
    try:
        O["staff_set"](f"ws:{w['id']}:{si}", msg, sec)
    except Exception:
        pass


_NO_ACCESS_RX = re.compile(r"approval request failed|approval.{0,20}(denied|rejected|failed)|sandbox.{0,40}(denied|blocked)|"
                           r"не (удалось|смог\w*) (оформить|получить) (разрешение|доступ)|нужен (рабочий )?доступ к папке", re.I)


def stage_needs_video(w: dict, si: int) -> bool:
    """Этап обязан оставить готовое видео: монтаж прямо перед публикацией или этап, которому велено сделать final.mp4."""
    s = w["stages"][si]
    if s.get("type", "ai") != "ai":
        return False
    nxt = w["stages"][si + 1] if si + 1 < len(w["stages"]) else None
    return bool(nxt and nxt.get("type") == "publish") or "final.mp4" in (s.get("do") or "")


def qc_video(f: Path) -> list[str]:
    """Техническая проверка мультика: размер, звук, чёрные и застывшие места. Не смогли проверить — не придираемся."""
    if not f.exists():
        return []
    bad = []
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration", "-of", "json", str(f)],
                           capture_output=True, text=True, timeout=60, creationflags=NOWIN)
        d = json.loads(p.stdout or "{}")
        dur = float((d.get("format") or {}).get("duration") or 0)
        v = next((x for x in d.get("streams", []) if x.get("codec_type") == "video"), None)
        if not v or dur <= 0:
            return ["видео не открывается"]
        if min(v.get("width") or 0, v.get("height") or 0) < 700:
            bad.append(f"маленький размер кадра {v.get('width')}×{v.get('height')} (нужно 1080×1920)")
        if dur < 8:
            bad.append(f"слишком короткое ({dur:.0f} с)")
        sound = any(x.get("codec_type") == "audio" for x in d.get("streams", []))
        if not sound:
            bad.append("нет звука")
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(f), "-vf", "fps=6,scale=180:-2,blackdetect=d=1:pix_th=0.08,freezedetect=n=0.0006:d=4",
                            *(["-af", "volumedetect"] if sound else ["-an"]), "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=240, creationflags=NOWIN)
        e = r.stderr or ""
        black = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", e))
        frz = sum(float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", e))
        if len(re.findall("freeze_start", e)) > len(re.findall("freeze_end", e)):
            frz += dur - float(re.findall(r"freeze_start: ([\d.]+)", e)[-1])
        if black > max(2, dur * .12):
            bad.append(f"{black:.0f} с чёрного экрана")
        if frz > max(4, dur * .2):
            bad.append(f"{frz:.0f} с картинка стоит неподвижно — нужна анимация и смена планов")
        m = re.search(r"mean_volume: (-?[\d.]+)", e)
        if m and float(m.group(1)) < -45:
            bad.append("звук почти не слышен")
    except Exception as ex:
        log(f"проверка видео пропущена: {str(ex)[:120]}")
    return bad


def check_stage_result(w: dict, it: dict, res: dict) -> dict:
    """ИИ сказал «готово», но результата нет — это провал этапа, а не «ждёт одобрения» с пустым роликом."""
    if not res.get("ok"):
        return res
    si, text = it["stage"], (res.get("text") or "")
    if len(text) < 1500 and _LIMIT_HARD_RX.search(text):
        return dict(res, ok=False)                # ИИ вернул «успех», но на деле упёрся в лимит — ждём сброса
    if _NO_ACCESS_RX.search(text):
        return dict(res, ok=False, text=text + "\n\nИИ не получил доступ к папке ролика (запрос разрешения не прошёл) — файлы не созданы. "
                    "Если это ChatGPT (Codex) — обнови офис: в новой версии Codex работает в папке ролика без запросов разрешения.")
    if stage_needs_video(w, si) and not finals(w["id"], it["id"]):
        return dict(res, ok=False, text=text + "\n\nЭтап закончился, но готового видео (final.mp4) в папке ролика нет — повторяю этап.")
    if stage_needs_video(w, si) and _cartoon_strict(w):
        bad = qc_video(item_dir(w["id"], it["id"]) / "final.mp4")
        if bad and not it.get("qc_redo"):
            it["qc_redo"] = True                  # один повтор: вечно гонять ролик по кругу нельзя, дальше решает владелец
            return dict(res, ok=False, text="Проверка качества готового видео нашла брак: " + "; ".join(bad) + ". Исправь и отрендери заново.")
        if bad:
            return dict(res, text=text + "\n\n⚠️ Проверка качества: " + "; ".join(bad))
    return res


def finish_stage(w: dict, it: dict, res: dict):
    si = it["stage"]
    s = w["stages"][si]
    d = item_dir(w["id"], it["id"])
    res = check_stage_result(w, it, res)
    text = (res.get("text") or "").strip()
    m = re.search(r"УРОК:\s*(.+)$", text, re.M)
    if m and res.get("ok"):
        add_lesson(w["id"], f"[{s['name']}] {m.group(1).strip()}")
    tf = d / "title.txt"
    if tf.exists():
        t = tf.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if t:
            it["title"] = t[0][:80]
    bu = d / "bible_update.md"
    if bu.exists() and res.get("ok"):
        with open(ws_dir(w["id"]) / "bible.md", "a", encoding="utf-8") as fh:
            fh.write(f"\n\n## {dt.datetime.now():%d.%m.%Y} — {it.get('title') or it['id']}\n" +
                     bu.read_text(encoding="utf-8", errors="replace").strip()[:6000] + "\n")
        try:
            os.replace(bu, d / f"bible_update_{si}.md")   # перезапись, не падаем если файл уже есть (переработка)
        except OSError:
            bu.unlink(missing_ok=True)
    if res.get("ok"):
        fx = re.search(r"ИСПРАВЛЕНО:\s*(.+?)(?:\n\s*\n|\nУРОК:|$)", text, re.S)
        fixed = False
        for c in it.get("comments", []):
            if c.get("state") == "taken":
                c.update(state="done", done_at=now(), answer=(fx.group(1).strip() if fx else text.strip().split("\n")[0])[:600])
                fixed = True
        if fixed:
            fix_notify(w, it, "done")
    it["history"].append({"stage": si, "stage_name": s["name"], "who": s["who"], "at": now(), "ok": bool(res.get("ok")),
                          "text": text[:6000], "sec": int((res.get("ended") or time.time()) - (res.get("started") or time.time())),
                          "cost": res.get("cost")})
    it["pid"] = 0
    if res.get("ok"):
        it.pop("last_fail", None)
        if stage_needs_video(w, si):
            it.pop("qc_redo", None)
    lim = None if res.get("ok") else _limit_reset(text)
    if lim:
        it["limit_waits"] = it.get("limit_waits", 0) + 1
        if it["limit_waits"] > 12:
            # этап слишком долго не проходит (лимиты ИИ или нехватка памяти) — не крутим бесконечно, зовём владельца
            it["status"], it["error"] = "failed", "этап долго не проходит (лимиты ИИ или мало памяти) — нужна твоя проверка"
            it.pop("retry_at", None)
            _staff(w, si, "завис на лимитах/памяти — нужна проверка", 300)
            log(f"{w['name']}: этап «{s['name']}» завис ({it['limit_waits']} ожиданий лимита) — остановил, зову владельца")
            _notify(f"🏭 {w['name']}: «{it.get('title') or 'ролик'}» застрял на этапе «{s['name']}» (лимиты ИИ или мало памяти). Нужна твоя проверка в офисе.")
        else:
            # ИИ упёрся в лимит подписки — это не ошибка ролика: ждём сброса и продолжаем сами
            it["status"], it["retry_at"] = "queued", lim.isoformat(timespec="minutes")
            it["error"] = f"ИИ упёрся в лимит подписки — продолжу сам после {lim:%H:%M}"
            _staff(w, si, f"жду сброса лимита ИИ до {lim:%H:%M}", 60)
            log(f"{w['name']}: лимит ИИ — «{s['name']}» продолжится после {lim:%H:%M}")
    elif not res.get("ok"):
        it["tries"] = it.get("tries", 0) + 1
        it["last_fail"] = text[-1500:]
        it["error"] = text[-600:] or "этап не получился"
        it["status"] = "queued" if it["tries"] < 2 else "failed"
        _staff(w, si, f"не получилось: {it['error'][:80]}", 60)
        log(f"{w['name']}: этап «{s['name']}» не получился ({it['tries']}) — {it['error'][:120]}")
        if it["status"] == "failed":
            _notify(f"🏭 {w['name']}: «{it.get('title') or 'ролик'}» — этап «{s['name']}» не прошёл: {it['error'][:110]}. Нужна твоя проверка в офисе.")
    else:
        it["tries"] = 0
        if s.get("approve"):
            it["status"] = "review"
            _notify(f"🏭 {w['name']}: «{it.get('title') or 'ролик'}» — этап «{s['name']}» готов, нужна твоя проверка в офисе.")
            try:
                O["notify_review"](w, it, s)
            except Exception:
                pass
        else:
            advance(w, it)
        _staff(w, si, f"готово: {it.get('title') or ''} — {s['name'].lower()}", 90)
    item_save(w["id"], it)


_LIMIT_RX = re.compile(r"(usage.limit|hit your (?:usage |session |weekly |daily )?limit|limit reached|rate.?limit|5-hour limit|"
                       r"out of (?:extra )?usage|usage_limit_reached|usage_not_included|insufficient_quota|quota.exceeded|"
                       r"exceeded (?:your )?(?:current )?quota|resource.exhausted|too many requests|(?:status|code|http)\W{0,3}429\b|exceeded retry limit|"
                       r"out of credits|credits? (?:are )?depleted|credit limit|spend.limit)", re.I)
# Короткие сообщения «упёрся в лимит», когда ИИ всё же вернул код успеха (бывает у Codex/Gemini)
_LIMIT_HARD_RX = re.compile(r"(hit your (?:usage |session |weekly |daily )?limit|usage limit reached|usage_limit_reached|"
                            r"insufficient_quota|quota exceeded|resource_exhausted|out of credits)", re.I)
_MON = {m: i + 1 for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"))}


def _hm(h: int, mi: int, ap: str):
    ap = (ap or "").lower().replace(".", "")
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return (h, mi) if h < 24 and mi < 60 else None


def _limit_reset(text: str):
    """Если этап упал из‑за лимита подписки ИИ (Claude, ChatGPT/Codex, Gemini…) — вернуть время, когда пробовать снова, иначе None."""
    if not text or not _LIMIT_RX.search(text):
        return None
    nowd = dt.datetime.now()
    pad = dt.timedelta(minutes=2)
    # «try again in 2 days 3 hours 15 minutes» / «retry in 45s» / «через 3 ч»
    m = re.search(r"(?:try again|retry|resets?)\s+in\s+((?:\d+(?:\.\d+)?\s*(?:days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b[\s,and]*)+)", text, re.I)
    if m:
        sec = 0.0
        for n, u in re.findall(r"(\d+(?:\.\d+)?)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", m.group(1), re.I):
            u = u.lower()
            sec += float(n) * (86400 if u.startswith("d") else 3600 if u.startswith("h") else 60 if u.startswith("m") else 1)
        if sec > 0:
            return nowd + dt.timedelta(seconds=max(sec, 600)) + pad     # не дёргаем ИИ чаще раза в 10 минут
    # «try again at Dec 23rd, 2026 5:12 PM» / «try again at 5:12 PM» / «resets at 3pm» / «resets 14:30»
    m = re.search(r"(?:try again|resets?|available again)\s+(?:at|on|after)?\s*"
                  r"(?:(?:[A-Za-z]{3,9},?\s+)?([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s*(\d{4})?,?\s*(?:at\s+)?)?"
                  r"(\d{1,2})(?::(\d{2}))?\s*([ap]\.?m\.?)?", text, re.I)
    if m and (m.group(5) or m.group(6) or m.group(1)):
        hm = _hm(int(m.group(4)), int(m.group(5) or 0), m.group(6))
        mon = _MON.get((m.group(1) or "").lower()[:3])
        if hm:
            try:
                if mon:
                    t = dt.datetime(int(m.group(3) or nowd.year), mon, int(m.group(2)), hm[0], hm[1])
                    if t < nowd - dt.timedelta(days=200):
                        t = t.replace(year=t.year + 1)
                else:
                    t = nowd.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
                    if t <= nowd:
                        t += dt.timedelta(days=1)
                if t > nowd:
                    return t + pad
            except ValueError:
                pass
    m = re.search(r"(?:\||resets?_at\"?\s*[:=]\s*\"?)(\d{10})\b", text)          # «limit reached|<unix-время>» / "resets_at": <unix>
    if m:
        t = dt.datetime.fromtimestamp(int(m.group(1)))
        if t > nowd:
            return t + pad
    return nowd + dt.timedelta(minutes=30)


def advance(w: dict, it: dict):
    it["stage"] += 1
    it["error"] = ""
    it["tries"] = 0
    it["limit_waits"] = 0
    it.pop("retry_at", None)
    it.pop("limit_requeued", None)
    it.pop("empty_requeued", None)
    it.pop("mem_waits", None)
    it.pop("mem_noted", None)
    if it["stage"] >= len(w["stages"]):
        it["status"] = "done"
        it["stage"] = len(w["stages"]) - 1
        it["done_at"] = now()
    else:
        nxt = w["stages"][it["stage"]]
        it["status"] = "owner" if nxt.get("type") == "owner" else "queued"


def _notify(text: str):
    try:
        b = O["BOT"].get("bot")
        if b:
            b.send(text)
    except Exception:
        pass


# ======================================================================= публикация

def next_slot(w: dict) -> dt.datetime:
    times = (w.get("publish") or {}).get("times") or ["12:00", "19:00"]
    taken = set()
    for it in items(w["id"]):
        for v in (it.get("pub") or {}).values():
            if isinstance(v, dict) and v.get("slot"):
                taken.add(v["slot"][:16])
        if it.get("pub_at"):
            taken.add(it["pub_at"][:16])
    soon = dt.datetime.now() + dt.timedelta(minutes=5)
    for d in range(0, 30):
        day = dt.date.today() + dt.timedelta(days=d)
        for t in sorted(times):
            try:
                slot = dt.datetime.combine(day, dt.time.fromisoformat(t))
            except ValueError:
                continue
            if slot >= soon and slot.isoformat(timespec="minutes") not in taken:
                return slot
    return soon


def cover_upload(wid: str, iid: str, data_url: str) -> str:
    """Своя обложка владельца → cover.jpg 1080×1920 (её берут TikTok, YouTube и Instagram)."""
    import base64
    m = re.match(r"data:image/(png|jpe?g|webp);base64,(.+)", data_url or "", re.S)
    if not m:
        return "Нужна картинка PNG, JPG или WEBP"
    d = item_dir(wid, iid)
    if not d.exists():
        return "Ролик не найден"
    src = d / f"cover_owner.{'jpg' if m.group(1).startswith('jp') else m.group(1)}"
    src.write_bytes(base64.b64decode(m.group(2)))
    cov = d / "cover.jpg"
    if cov.exists() and not (d / "cover_auto.jpg").exists():
        shutil.copy2(cov, d / "cover_auto.jpg")          # обложку цеха не теряем — можно вернуть
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
                        "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black",
                        "-q:v", "2", str(cov)], capture_output=True, creationflags=NOWIN)
    if r.returncode != 0:
        return "Не получилось обработать картинку"
    it = item_get(wid, iid)
    if it:
        it["cover_owner"] = True
        item_save(wid, it)
    return "Твоя обложка поставлена — с ней ролик выйдет в TikTok, YouTube и Instagram"


def cover_generate(wid: str, iid: str, hint: str = "") -> str:
    """Агент рисует новую обложку cover.jpg по пожеланию владельца, в стиле цеха. Обложку агента сохраняем — можно вернуть."""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return "Ролик не найден"
    d = item_dir(wid, iid)
    if not d.exists():
        return "Ролик не найден"
    cov = d / "cover.jpg"
    if cov.exists() and not (d / "cover_auto.jpg").exists():
        shutil.copy2(cov, d / "cover_auto.jpg")      # обложку агента не теряем — можно вернуть

    def rd(name, n):
        f = d / name
        return f.read_text(encoding="utf-8", errors="replace")[:n] if f.exists() else ""
    title = it.get("title") or publish_text(wid, iid).get("title") or ""
    p = style_preset_of(w)
    prompt = f"""Ты — художник канала «{w['name']}» (короткие вертикальные ролики). Сделай ПРИВЛЕКАТЕЛЬНУЮ обложку (превью) для этого ролика — файл cover.jpg 1080×1920 (9:16) в текущей папке. Перезапиши cover.jpg, больше ничего не трогай.
Ролик: «{title}»
О чём ролик: {rd('idea.md', 1200) or rd('script.md', 1500) or it.get('brief') or '—'}
Стиль рисовки цеха: {p['name']} — {p['prompt']}
{('Пожелание владельца по обложке: ' + hint) if hint.strip() else 'Сделай яркую обложку: крупный кадр героя/сцены плюс короткий цепляющий текст-крючок большими буквами.'}
Как сделать: можно взять подходящий кадр из final.mp4 (ffmpeg -ss … -i final.mp4 -frames:v 1) и дорисовать крупный текст-крючок и акценты (Python: cairo или Pillow), либо нарисовать обложку целиком в стиле цеха. Текст — крупный, читаемый на телефоне, контрастный. Лицо/герой — крупно. Итог строго: cover.jpg, 1080×1920."""
    O["_claude"](prompt, ["Bash", "Read", "Write", "Edit"], d, 600, light=False)
    if not cov.exists():
        return "Не получилось сделать обложку — попробуй ещё раз или опиши подробнее"
    it = item_get(wid, iid)
    if it:
        it["cover_owner"] = True
        item_save(wid, it)
    return "Готово — обложка сделана по твоему пожеланию. Не нравится — верни обложку агента кнопкой рядом."


def cover_reset(wid: str, iid: str) -> str:
    """Вернуть обложку, которую сделал сам агент (cover_auto.jpg → cover.jpg)."""
    d = item_dir(wid, iid)
    if not d.exists():
        return "Ролик не найден"
    auto = d / "cover_auto.jpg"
    if not auto.exists():
        return "Сейчас и так стоит обложка агента"
    shutil.copy2(auto, d / "cover.jpg")
    for extra in ("cover_owner.jpg", "cover_owner.png", "cover_owner.webp"):
        (d / extra).unlink(missing_ok=True)
    it = item_get(wid, iid)
    if it:
        it["cover_owner"] = False
        item_save(wid, it)
    return "Вернул обложку, которую сделал агент"


def publish_text(wid: str, iid: str) -> dict:
    pj = rj(item_dir(wid, iid) / "publish.json", None)
    if isinstance(pj, list):
        pj = pj[0] if pj else {}
    return pj or {}


def publish_text_set(wid: str, iid: str, data: dict) -> str:
    d = item_dir(wid, iid)
    if not d.exists():
        return "Ролик не найден"
    pj = {k: str(data.get(k) or "").strip()[:lim] for k, lim in (("title", 100), ("description", 2000), ("hashtags", 400))}
    wj(d / "publish.json", pj)
    it = item_get(wid, iid)
    if it:
        it["desc_owner"] = True
        if pj["title"]:
            it["title"] = pj["title"][:80]
        item_save(wid, it)
    return "Описание сохранено"


def desc_generate(wid: str, iid: str, hint: str = "", auto: bool = False) -> str:
    """SMM-агент пишет название, описание и хэштеги под ролик: по сценарию, идее и цели канала."""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return "Ролик не найден"
    d = item_dir(wid, iid)

    def rd(name, n):
        f = d / name
        return f.read_text(encoding="utf-8", errors="replace")[:n] if f.exists() else ""
    old = publish_text(wid, iid)
    prompt = f"""Ты — SMM-редактор канала «{w['name']}» (короткие вертикальные ролики: TikTok, YouTube Shorts, Instagram Reels).
Цель канала: {w.get('goal') or '—'}
Язык: {w.get('lang') or 'ru'}
Ролик: «{it.get('title') or old.get('title') or ''}»
Сценарий / текст ролика:
{rd('script.md', 3500) or rd('plan.md', 2500) or rd('moments.md', 2500) or '—'}
Идея / тема:
{rd('idea.md', 1500) or rd('topic.md', 1500) or it.get('brief') or '—'}
Текущее описание (можно взять удачное, но сделай лучше): {json.dumps(old, ensure_ascii=False)[:800]}
Хэштеги канала, обязательно включи: {(w.get('publish') or {}).get('hashtags') or '—'}
Уроки канала: {lessons(wid)[-1500:] or '—'}
{('Пожелание владельца: ' + hint) if hint else ''}

Напиши публикацию, которая цепляет и вызывает комментарии:
- title: до 70 знаков, крючок или смешной конфликт, без кликбейта, без кавычек-ёлочек по краям;
- description: 2–4 коротких строки. 1) крючок, 2) о чём ролик без спойлера концовки, 3) вопрос зрителям, чтобы писали в комментарии, 4) короткий призыв подписаться. 1–3 эмодзи всего, без воды;
- hashtags: 6–9 штук через пробел: 2–3 широких (#мультик #юмор), 3–4 по теме ролика, 1–2 нишевых; только существующие слова, без ошибок.
Проверь орфографию. Ответь ТОЛЬКО JSON: {{"title": "…", "description": "…", "hashtags": "#… #…"}}"""
    try:
        data = O["_json_from"](O["_claude"](prompt, [], d, 300, light=True))
    except Exception as e:
        return f"Описание не получилось: {str(e)[:160]}"
    if not (data.get("title") or data.get("description")):
        return "Описание не получилось — попробуй ещё раз"
    if old and not (d / "publish_prev.json").exists():
        wj(d / "publish_prev.json", old)
    wj(d / "publish.json", {"title": str(data.get("title") or old.get("title") or "")[:100],
                            "description": str(data.get("description") or "")[:2000],
                            "hashtags": " ".join(t if t.startswith("#") else "#" + t for t in str(data.get("hashtags") or "").split())[:400]})
    it = item_get(wid, iid)
    it["desc_ai"] = now()
    if not auto:
        it["desc_owner"] = False
    if data.get("title"):
        it["title"] = str(data["title"])[:80]
    item_save(wid, it)
    log(f"{w['name']}: описание для «{it.get('title')}» написано")
    return "Агент написал новое описание"


def publish_meta(w: dict, it: dict, n: int) -> dict:
    d = item_dir(w["id"], it["id"])
    pj = rj(d / "publish.json", None)
    if isinstance(pj, list):
        pj = pj[n] if n < len(pj) else (pj[0] if pj else {})
    pj = pj or {}
    title = (pj.get("title") or it.get("title") or w["name"])[:95]
    tags = (pj.get("hashtags") or "") + " " + ((w.get("publish") or {}).get("hashtags") or "")
    tags = " ".join(dict.fromkeys(t for t in tags.split() if t.startswith("#")))
    desc = (pj.get("description") or "").strip()
    return {"title": title, "description": f"{desc}\n\n{tags}".strip(), "tags": [t.lstrip("#") for t in tags.split()][:15],
            "caption": f"{title}\n\n{desc}\n\n{tags}".strip()[:2100],
            "thumb": str(d / "cover.jpg") if (d / "cover.jpg").exists() else ""}


def publish_item(w: dict, it: dict):
    """Выкладывает все final*.mp4 ролика в выбранные площадки. Вызывается в отдельном потоке."""
    key = f"{w['id']}/{it['id']}"
    if key in STATE["publishing"]:
        return
    STATE["publishing"].add(key)
    try:
        p = w.get("publish") or {}
        fs = finals(w["id"], it["id"])
        pub = it.setdefault("pub", {})
        if not fs:
            it["status"], it["error"] = "failed", "нет final.mp4 — публиковать нечего"
            item_save(w["id"], it)
            return
        _staff(w, it["stage"], f"публикую «{it.get('title') or ''}»…", 1800)
        ok_all = True
        for n, f in enumerate(fs):
            meta = publish_meta(w, it, n)
            jd = item_dir(w["id"], it["id"]) / ".job"
            jd.mkdir(exist_ok=True)
            if p.get("tiktok") and not (pub.get(f"tiktok:{n}") or {}).get("ok"):
                cf = jd / f"tt_caption_{n}.txt"
                cf.write_text(meta["caption"], encoding="utf-8")
                with O["TT_LOCK"]:
                    try:
                        r = O["tt_run"](["upload", w["id"], str(f), str(cf), "now"], 900, cover=meta["thumb"])
                    except Exception as e:
                        r = {"ok": False, "msg": str(e)[:200]}
                pub[f"tiktok:{n}"] = {"ok": bool(r.get("ok")), "msg": str(r.get("msg", ""))[:300], "at": now()}
                ok_all &= bool(r.get("ok"))
            if p.get("youtube") and not (pub.get(f"youtube:{n}") or {}).get("ok"):
                mf = jd / f"yt_meta_{n}.json"
                wj(mf, {k: meta[k] for k in ("title", "description", "tags", "thumb")})
                with O["TT_LOCK"]:
                    try:
                        r = O["yt_run"](["upload", w["id"], str(f), str(mf), dt.datetime.now().isoformat(timespec="minutes")], 2400)
                    except Exception as e:
                        r = {"ok": False, "msg": str(e)[:200]}
                pub[f"youtube:{n}"] = {"ok": bool(r.get("ok")), "msg": str(r.get("msg", ""))[:300], "at": now(),
                                       "url": r.get("url", "")}
                ok_all &= bool(r.get("ok"))
            if p.get("instagram") and not (pub.get(f"instagram:{n}") or {}).get("ok"):
                own = p.get("instagram_agent") == "self"            # свой аккаунт цеха (вход в настройках цеха)
                ag = next((a for a in _agents() if a.get("id") == p.get("instagram_agent")), None)
                if own:                                              # python с instagrapi берём у любого агента
                    ag = next((a for a in _agents() if (Path(a["folder"]) / "venv").exists()), None)
                fld = Path(ag["folder"]) if ag else None
                py = fld / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python") if fld else None
                sess = (ws_dir(w["id"]) / "instagram_session.json") if own else (fld / "data" / "instagram_session.json" if fld else None)
                sid = O["ws_ig_sessionid"](w["id"]) if own else ""
                if own and not sid and not sess.exists():
                    r = {"ok": False, "msg": "нет входа в Instagram цеха: настройки цеха → «🔑 Войти в Instagram»"}
                elif not ag or not py or not py.exists() or not (sess.exists() or sid):
                    r = {"ok": False, "msg": "не выбран аккаунт Instagram: в настройках цеха выбери агента, у которого уже есть вход в Instagram"}
                else:
                    cf = jd / f"ig_caption_{n}.txt"
                    cf.write_text(meta["caption"], encoding="utf-8")
                    try:
                        out = subprocess.run([str(py), str(BASE / "ig_publish.py"), str(sess), str(f), str(cf), meta["thumb"]],
                                             env=dict(os.environ, PYTHONIOENCODING="utf-8", IG_SESSIONID=sid), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900,
                                             creationflags=0x08000000 if os.name == "nt" else 0)
                        js = next((json.loads(x) for x in reversed(out.stdout.splitlines()) if x.startswith("{")), {})
                        r = {"ok": bool(js.get("ok")), "msg": js.get("err") or (f"instagram.com/reel/{js['code']}" if js.get("code") else out.stderr[-200:])}
                    except Exception as e:
                        r = {"ok": False, "msg": str(e)[:200]}
                pub[f"instagram:{n}"] = {"ok": bool(r.get("ok")), "msg": str(r.get("msg", ""))[:300], "at": now()}
                ok_all &= bool(r.get("ok"))
        # разбираем, что не прошло и почему: сломанный вход повтором не лечится — нужен владелец
        def _login_fail(msg: str) -> bool:
            return bool(re.search(r"вход|войти|login|session|устар|не выполнен|не выбран|авториз|нет входа", str(msg), re.I))

        enabled = [k for k in ("tiktok", "youtube", "instagram") if p.get(k)]
        bad = {k: v for k, v in pub.items() if not v.get("ok")}
        good = [k for k, v in pub.items() if v.get("ok")]
        bad_login = bad and all(_login_fail(v.get("msg", "")) for v in bad.values())
        if ok_all:
            it["status"], it["done_at"] = "done", now()
            it["error"] = ""
            _notify(f"📤 {w['name']}: «{it.get('title') or 'ролик'}» опубликован.")
        elif good and bad_login:
            # где-то опубликовалось, остальное блокирует только сломанный вход — считаем ролик опубликованным,
            # но предупреждаем, что нужно войти. Больше не переносим по кругу.
            plat = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram"}
            okn = ", ".join(sorted({plat.get(k.split(":")[0], k.split(":")[0]) for k in good}))
            needn = ", ".join(sorted({plat.get(k.split(":")[0], k.split(":")[0]) for k in bad}))
            it["status"], it["done_at"] = "done", now()
            it["error"] = ""
            it["pub_note"] = f"Опубликовано: {okn}. Нужен вход: {needn} — войди в настройках цеха и нажми «Опубликовать сейчас»."
            _notify(f"📤 {w['name']}: «{it.get('title') or 'ролик'}» опубликован в {okn}. Для {needn} нужен вход — войди и нажми «Опубликовать сейчас».")
        elif bad_login:
            # ничего не опубликовалось и мешает только вход — повтор по времени бесполезен, ждём владельца
            it["status"] = "needs_login"
            it["error"] = "; ".join(f"{k}: {v['msg']}" for k, v in bad.items())[:600]
            _notify(f"⚠️ {w['name']}: «{it.get('title') or 'ролик'}» не опубликован — нужен вход: "
                    + ", ".join(sorted({k.split(':')[0] for k in bad})) + ". Войди и нажми «Опубликовать сейчас».")
        else:
            it["tries"] = it.get("tries", 0) + 1
            it["status"] = "pub_wait" if it["tries"] < 3 else "failed"
            it["pub_at"] = (dt.datetime.now() + dt.timedelta(minutes=40)).isoformat(timespec="minutes")
            it["error"] = "; ".join(f"{k}: {v['msg']}" for k, v in bad.items())[:600]
        item_save(w["id"], it)
        log(f"{w['name']}: публикация «{it.get('title')}» — {'ок' if ok_all else (it.get('pub_note') or it.get('error') or '')[:150]}")
    finally:
        STATE["publishing"].discard(key)


# ======================================================================= конвейер

OFFLINE = False          # нет интернета — новые этапы не начинаем (офис включит обратно сам)


def tick():
    cfgv = cfg()
    if cfgv.get("WS_ENGINE", "1") == "0" or OFFLINE:
        return
    par = max(1, int(cfgv.get("WS_PARALLEL", "1") or 1))
    working = 0
    queue = []
    for w in ws_list():
        for it in items(w["id"]):
            stt = it.get("status")
            if stt == "working":
                job = Path(it.get("job") or "")
                rf = job / "result.json"
                if rf.exists():
                    finish_stage(w, it, rj(rf, {}) or {})
                elif not pid_alive(it.get("pid", 0)):
                    if time.time() - it.get("started", 0) > 90:
                        finish_stage(w, it, {"ok": False, "text": "процесс этапа пропал (перезагрузка ПК?) — повторю"})
                    else:
                        working += 1
                elif time.time() - it.get("started", 0) > STAGE_TIMEOUT + 600:
                    kill_tree(it.get("pid", 0))
                    finish_stage(w, it, {"ok": False, "text": "этап завис — остановил"})
                else:
                    working += 1
            elif stt == "failed" and not it.get("limit_requeued") and _limit_reset(it.get("error") or ""):
                lim = _limit_reset(it.get("error") or "")   # упал из‑за лимита ИИ — это не ошибка, вернём в очередь
                if lim - dt.datetime.now() > dt.timedelta(hours=6):   # старая ошибка — лимит давно сбросился
                    lim = dt.datetime.now()
                it.update(status="queued", tries=0, limit_requeued=1, retry_at=lim.isoformat(timespec="minutes"),
                          error=f"ИИ упёрся в лимит подписки — продолжу сам после {lim:%H:%M}")
                item_save(w["id"], it)
            elif stt == "failed" and not it.get("empty_requeued") and (it.get("error") or "").strip() in ("", "этап не получился"):
                # ИИ упал молча (раньше так терялось сообщение о лимите ChatGPT) — один раз пробуем снова сами
                it.update(status="queued", tries=1, empty_requeued=1, error="ИИ ничего не ответил — пробую этап ещё раз")
                item_save(w["id"], it)
            elif stt == "queued" and w.get("active", True):
                if it.get("retry_at") and it["retry_at"] > dt.datetime.now().isoformat(timespec="minutes"):
                    continue                           # ждём сброса лимита ИИ
                if w["stages"][it["stage"]].get("type") == "publish":
                    if not any((w.get("publish") or {}).get(k) for k in ("tiktok", "youtube", "instagram")):
                        it["status"] = "ready"         # площадки не выбраны — лежит готовым, владелец скачает сам
                        item_save(w["id"], it)
                    else:
                        it["status"], it["pub_at"] = "pub_wait", next_slot(w).isoformat(timespec="minutes")
                        item_save(w["id"], it)
                        if not it.get("desc_owner") and not it.get("desc_ai"):     # SMM-агент дописывает описание
                            threading.Thread(target=desc_generate, args=(w["id"], it["id"], "", True), daemon=True).start()
                else:
                    queue.append((it.get("prio", 0), it.get("updated", ""), w, it))
            elif stt == "pub_wait" and w.get("active", True) and it.get("pub_at", "") <= dt.datetime.now().isoformat(timespec="minutes"):
                threading.Thread(target=publish_item, args=(w, it), daemon=True).start()
    # автоматические новые ролики (идеи) для цехов своего производства
    for w in ws_list():
        n = int(w.get("auto_per_day") or 0)
        if not n or not w.get("active", True):
            continue
        its = items(w["id"])
        today = dt.date.today().isoformat()
        made = sum(1 for i in its if i.get("source") in ("auto", "idea") and i.get("created", "").startswith(today))
        open_ = sum(1 for i in its if i.get("status") in ("queued", "working", "review", "owner"))
        if made < n and open_ < int(w.get("backlog") or 2):
            mode = w.get("ideas_mode") or "auto"
            ready = [x for x in ideas(w["id"]) if x["status"] == "approved"]
            if ready:                                        # сначала одобренные идеи (владельца — первыми)
                x = sorted(ready, key=lambda x: (x["by"] != "owner", x["created"]))[0]
                idea_set(w["id"], x["id"], "start")
                it = item_get(w["id"], [i for i in ideas(w["id"]) if i["id"] == x["id"]][0]["iid"])
                queue.append((0, it["updated"], w, it))
            elif mode == "auto":
                it = item_new(w["id"], "", "auto")
                queue.append((0, it["updated"], w, it))
            elif mode == "approve" and sum(1 for x in ideas(w["id"]) if x["status"] == "proposed") < 3 \
                    and (w.get("ideas_gen_at") or "") < (dt.datetime.now() - dt.timedelta(hours=6)).isoformat(timespec="minutes"):
                threading.Thread(target=ideas_generate, args=(w["id"],), daemon=True).start()
    queue.sort(key=lambda x: (-x[0], x[1]))
    slots = max(0, par - working)
    free = free_mem_mb()
    if free and free < 900 and working > 0:        # мало свободной памяти и что-то уже делается — новое не начинаем
        if not STATE.get("lowmem_note"):
            STATE["lowmem_note"] = True
            log(f"мало свободной памяти ({free} МБ) — новые этапы подождут, пока освободится")
        slots = 0
    elif free and free >= 1100:
        STATE["lowmem_note"] = False
    for _, _, w, it in queue[:slots]:
        s = w["stages"][it["stage"]]
        heavy = style_engine(w) == "blender" and bool(
            re.search(r"анимац|монтаж|сцен|рисуй|render|blender|рендер", (s.get("name", "") + " " + s.get("do", "")).lower()))
        if heavy and free and free < 1200:          # объёмный 3D-рендер требует памяти — иначе процесс убьёт нехватка ОЗУ
            it["mem_waits"] = it.get("mem_waits", 0) + 1
            if it["mem_waits"] == 25 and not it.get("mem_noted"):
                it["mem_noted"] = True
                item_save(w["id"], it)
                _notify(f"🏭 {w['name']}: «{it.get('title') or 'ролик'}» ждёт свободной оперативной памяти для объёмного 3D-рендера. "
                        f"Закрой лишние программы — или выбери лёгкий стиль (Стикман/Дудл/Комикс) в «🎨 Стиль», он рисуется без видеокарты.")
            if not STATE.get("lowmem_note"):
                STATE["lowmem_note"] = True
                log(f"мало памяти ({free} МБ) для 3D-рендера «{s['name']}» — подождёт, пока освободится")
            continue
        try:
            start_stage(w, it)
            if free:
                free = max(0, free - (900 if heavy else 400))   # стартовавший этап займёт память — не запускаем ещё тяжёлый
        except Exception as e:
            it["status"], it["error"] = "failed", f"не запустился: {e}"[:400]
            item_save(w["id"], it)
            log(f"{w['name']}: этап не запустился — {e}")


def ws_watch_add(wid: str, url: str) -> str:
    url = (url or "").strip()
    if not url.startswith("http"):
        return "Вставь ссылку на канал YouTube (youtube.com/@…)"
    yl = O.get("_yt_list")
    if not yl:
        return "Отслеживание недоступно"
    try:
        vids = yl(url)
    except Exception as e:
        return f"Не получилось открыть канал: {str(e)[:120]}"
    if not vids:
        return "Не получилось открыть канал на YouTube — проверь ссылку"
    with LOCK:
        w = ws_get(wid)
        if not w:
            return "Нет такого цеха"
        w.setdefault("watch", [])
        if any(x.get("url") == url for x in w["watch"]):
            return "Этот канал уже отслеживается"
        w["watch"].append({"url": url, "seen": [v["id"] for v in vids], "added": now(), "checked": now()})
        ws_save(w)
    log(f"цех {wid}: слежу за каналом {url} — новые выпуски пойдут в нарезки")
    return "Слежу за каналом: каждый новый выпуск цех сам нарежет и опубликует"


def ws_watch_del(wid: str, url: str) -> str:
    with LOCK:
        w = ws_get(wid)
        if not w:
            return "Нет такого цеха"
        w["watch"] = [x for x in w.get("watch", []) if x.get("url") != (url or "").strip()]
        ws_save(w)
    return "Канал убран из отслеживания"


_WATCH_LAST: dict[str, float] = {}


def watch_tick():
    """Раз в ~3 часа проверяет отслеживаемые каналы цехов: новый выпуск → новый ролик в цехе (по ссылке)."""
    yl = O.get("_yt_list")
    if not yl:
        return
    now_t = time.time()
    with LOCK:
        jobs = [(w["id"], list(w.get("watch") or [])) for w in ws_list() if w.get("watch")]
    for wid, watch in jobs:
        if now_t - _WATCH_LAST.get(wid, 0) < 3 * 3600:
            continue
        _WATCH_LAST[wid] = now_t
        for ch in watch:
            try:
                vids = yl(ch["url"])              # подпроцесс yt-dlp — вне LOCK
            except Exception as e:
                log(f"цех {wid}: канал {ch.get('url')}: {str(e)[:100]}")
                continue
            seen = set(ch.get("seen") or [])
            new = [v for v in vids if v["id"] not in seen]
            with LOCK:
                for v in reversed(new[:2]):       # не больше двух выпусков за раз
                    vurl = f"https://www.youtube.com/watch?v={v['id']}"
                    action(wid, "", "new", f"Сделай нарезки из нового выпуска. Ссылка на видео:\n{vurl}")
                    log(f"цех {wid}: новый выпуск «{(v.get('title') or '')[:60]}» → в нарезки")
                w2 = ws_get(wid)
                if w2:
                    for c2 in w2.get("watch", []):
                        if c2.get("url") == ch["url"]:
                            c2["seen"] = (list(seen | {v["id"] for v in vids}))[-200:]
                            c2["checked"] = now()
                    ws_save(w2)


def loop():
    ensure_tools()
    try:
        migrate_styles()
    except Exception as e:
        log(f"стили цехов: {e}")
    while True:
        try:
            with LOCK:
                tick()
            STATE["msg"] = ""
        except Exception as e:
            STATE["msg"] = f"{type(e).__name__}: {e}"[:300]
            log(f"конвейер: {STATE['msg']}")
        try:
            watch_tick()
        except Exception as e:
            log(f"отслеживание каналов: {str(e)[:150]}")
        try:
            blender_needed()
            chatterbox_auto()
        except Exception:
            pass
        time.sleep(15)


def setup(ns: dict):
    O.clear()
    O.update(ns)


def start():
    if STATE["started"]:
        return
    STATE["started"] = True
    WS.mkdir(exist_ok=True)
    threading.Thread(target=loop, daemon=True).start()


# ======================================================================= действия владельца

def fix_notify(w: dict, it: dict, phase: str):
    try:
        O["notify_fix"](w, it, phase)
    except Exception:
        pass


def action(wid: str, iid: str, act: str, text: str = "", src: str = "office", ai: dict | None = None) -> str:
    with LOCK:
        w = ws_get(wid)
        if not w:
            return "Нет такого цеха"
        if act == "pause":
            w["active"] = False
            ws_save(w)
            return "Цех на паузе — текущий этап доработает, новые не начнутся"
        if act == "resume":
            w["active"] = True
            ws_save(w)
            return "Цех работает"
        if act == "new":
            it = item_new(wid, text, "owner")
            it["prio"] = 1
            if ai is not None:
                it["ai"] = ai_clean(ai)
            item_save(wid, it)
            return f"Принято в работу — первым этапом займётся {w['stages'][0]['who']}"
        it = item_get(wid, iid)
        if not it:
            return "Нет такого ролика"
        st_ = it.get("status")
        if act == "approve":
            if st_ not in ("review", "owner"):
                return "Этот ролик сейчас не ждёт одобрения"
            if stage_needs_video(w, it["stage"]) and not finals(wid, iid):
                return "Видео ещё нет (final.mp4 не создан) — одобрять нечего. Нажми «🔁 Повторить этап» или отправь на переделку"
            if text.strip():
                it["comments"].append({"at": now(), "stage": None, "text": text.strip()[:1000]})
            advance(w, it)
            item_save(wid, it)
            return "Одобрено — дальше по конвейеру"
        if act == "redo":
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            if text.strip():
                it["comments"].append({"at": now(), "stage": it["stage"], "text": text.strip()[:1000], "state": "new",
                                       "id": uuid.uuid4().hex[:6], "who": w['stages'][it['stage']]['who'], "src": src})
                add_lesson(wid, f"Владелец ({w['stages'][it['stage']]['name']}): {text.strip()[:250]}")
                fix_notify(w, it, "new")
            it.update(status="queued", tries=0, prio=1, error="")
            item_save(wid, it)
            return f"Отправил на переделку: {w['stages'][it['stage']]['who']} учтёт замечание"
        if act == "back":
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            it["stage"] = max(0, it["stage"] - 1)
            if text.strip():
                it["comments"].append({"at": now(), "stage": it["stage"], "text": text.strip()[:1000], "state": "new",
                                       "id": uuid.uuid4().hex[:6], "who": w['stages'][it['stage']]['who'], "src": src})
            it.update(status="queued", tries=0, prio=1, error="")
            item_save(wid, it)
            return f"Вернул на этап «{w['stages'][it['stage']]['name']}»"
        if act == "restart":            # заново с первого этапа (прошлые этапы не оставили файлов); задание и замечания остаются
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            it.update(stage=0, status="queued", tries=0, error="", pid=0, prio=1)
            it.pop("retry_at", None)
            item_save(wid, it)
            return f"Начинаю ролик заново — первым этапом займётся {w['stages'][0]['who']}"
        if act == "retry":
            it.update(status="queued" if w["stages"][it["stage"]].get("type") != "publish" else "pub_wait",
                      tries=0, error="", pub_at=now()[:16])
            it.pop("retry_at", None)
            item_save(wid, it)
            return "Повторяю"
        if act == "skip":
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            advance(w, it)
            item_save(wid, it)
            return "Этап пропущен"
        if act == "pub_time":           # владелец сам выбирает время публикации: «12:00» или «2026-12-13T12:00»
            m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})?[T ]?(\d{1,2}):(\d{2})", text.strip())
            if not m:
                return "Время в формате 12:00"
            d0 = dt.date.fromisoformat(m.group(1)) if m.group(1) else dt.date.today()
            at = dt.datetime.combine(d0, dt.time(int(m.group(2)) % 24, int(m.group(3)) % 60))
            if not m.group(1) and at < dt.datetime.now():
                at += dt.timedelta(days=1)
            if at < dt.datetime.now() - dt.timedelta(minutes=1):
                return "Это время уже прошло"
            if w["stages"][it["stage"]].get("type") != "publish" and st_ not in ("pub_wait", "ready", "done", "needs_login"):
                return "Ролик ещё не дошёл до публикации"
            it.update(status="pub_wait", pub_at=at.isoformat(timespec="minutes"), tries=0, pub_fixed=True)
            item_save(wid, it)
            return f"Опубликуется {at:%d.%m в %H:%M}"
        if act == "publish_now":
            if w["stages"][it["stage"]].get("type") != "publish" and st_ not in ("ready", "done"):
                return "Ролик ещё не дошёл до публикации"
            it.update(status="pub_wait", pub_at=now()[:16], tries=0)
            item_save(wid, it)
            return "Публикую в ближайшую минуту"
        if act == "start":
            if text.strip():
                it["brief"] = text.strip()[:4000]
                if not it.get("title"):
                    it["title"] = it["brief"].split("\n")[0][:60]
            it.update(status="queued", tries=0, prio=1, error="")
            if ai is not None:
                it["ai"] = ai_clean(ai)
            it.pop("draft", None)
            item_save(wid, it)
            return f"Принято в работу — первым этапом займётся {w['stages'][it['stage']]['who']}"
        if act == "stop":
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            it.update(status="paused", pid=0)
            item_save(wid, it)
            return "Остановлено"
        if act == "delete":
            if st_ == "working":
                kill_tree(it.get("pid", 0))
            dst = ws_dir(wid) / "_trash" / iid
            dst.parent.mkdir(exist_ok=True)
            shutil.move(str(item_dir(wid, iid)), str(dst))
            return "Убрано в корзину цеха"
        if act == "ai":                 # свой ИИ для одного ролика: text — JSON {"engine","model"}
            try:
                it["ai"] = ai_clean(json.loads(text or "{}"))
            except Exception:
                return "Не понял выбор ИИ"
            item_save(wid, it)
            import ai_engines as AI
            return (f"Этот ролик дальше делает {AI.ENGINES[it['ai']['engine']]['name']}"
                    + (f" ({it['ai']['model']})" if it["ai"]["model"] else "")) if it["ai"]["engine"] else "Ролик делает ИИ цеха"
        if act == "brief":
            it["brief"] = text.strip()[:4000]
            item_save(wid, it)
            return "Задание обновлено"
        return "?"


def item_upload_path(wid: str, iid: str, name: str) -> Path | None:
    if not ws_get(wid) or not item_get(wid, iid):
        return None
    name = re.sub(r"[^\w\-. ()а-яА-ЯёЁ]", "_", Path(name).name)[:120] or "file.bin"
    p = item_dir(wid, iid) / "input" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def file_path(wid: str, iid: str, rel: str) -> Path | None:
    d = item_dir(wid, iid).resolve()
    try:
        p = (d / rel).resolve()
        p.relative_to(d)
    except Exception:
        return None
    if ".job" in p.parts or not p.is_file():
        return None
    return p


# ======================================================================= ИИ-архитектор (мастер)

def design(text: str, base: str = "", ws: str = "") -> str:
    jid = uuid.uuid4().hex[:8]
    STATE["designs"][jid] = {"state": "working", "started": time.time()}
    w = ws_get(ws) if ws else None
    threading.Thread(target=_redesign if w else _design, args=(jid, text, w if w else base), daemon=True).start()
    return jid


def _redesign(jid: str, text: str, w: dict):
    """Доработка уже существующего цеха по описанию владельца: меняем только то, о чём просят."""
    cur = {k: w.get(k) for k in ("name", "emoji", "goal", "style", "format", "duration", "lang", "auto_per_day", "stages", "publish", "inputs")}
    prompt = f"""Ты — архитектор ИИ-студии. У владельца уже работает цех (конвейер видео). Он хочет его доработать.
Внеси ТОЛЬКО те изменения, о которых он просит (и то, что из них неизбежно следует) — остальное оставь как было,
слово в слово. У существующих этапов сохраняй поле "key". Новым этапам придумай новый key латиницей.
Этапы выполняет ИИ (Claude Code) на ПК владельца, пользуясь ТОЛЬКО этим складом инструментов:
{tools_text()}
Нельзя: платные сервисы, которых нет на складе; чужой контент без прав; нейросетевое видео — анимацию делаем кодом.
Если нужен инструмент, которого нет, — укажи его в "missing" (название и зачем). Последний этап — публикация (type "publish").

Текущий цех (JSON):
{json.dumps(cur, ensure_ascii=False)[:9000]}

Текущая библия цеха:
{bible(w["id"])[:3000]}

"inputs" — какие поля нужны владельцу в форме «Новый ролик»: {{"links": bool, "watch": bool}}. links — поле для ссылок
на чужие видео (YouTube и др.), только если цех режет/обрабатывает видео по ссылкам; watch — слежка за YouTube-каналами
(новый выпуск цех сам берёт в работу). Если цех работает с СОБСТВЕННЫМИ видео/фото владельца (он загружает файлы) или
придумывает ролики сам — оба false. Файлы владелец может загрузить всегда.

Что хочет владелец:
{text[:4000]}

Ответь ТОЛЬКО JSON того же вида, что текущий цех (все поля, включая неизменённые), плюс
"bible" (полная, если меняешь; иначе не указывай), "missing":[{{"name","why"}}] и
"changes": ["коротко по-русски, что именно поменял — 1 строка на изменение"]."""
    try:
        out = O["_claude"](prompt, ["WebSearch"], BASE, 600, light=False)
        data = O["_json_from"](out)
        if not isinstance(data, dict) or not data.get("stages"):
            raise ValueError("архитектор вернул пустой ответ — попробуй описать по‑другому")
        STATE["designs"][jid] = {"state": "ok", "data": data}
    except Exception as e:
        STATE["designs"][jid] = {"state": "error", "msg": str(e)[:300]}


def _design(jid: str, text: str, base: str):
    tpl = TEMPLATES.get(base)
    example = json.dumps({k: tpl[k] for k in ("name", "emoji", "goal", "format", "duration", "auto_per_day", "stages")},
                         ensure_ascii=False)[:5000] if tpl else json.dumps(
        {k: TEMPLATES["cartoon"][k] for k in ("name", "emoji", "goal", "format", "duration", "auto_per_day", "stages")},
        ensure_ascii=False)[:5000]
    prompt = f"""Ты — архитектор ИИ-студии. Владелец описал, какой цех (производственный конвейер видео) ему нужен.
Спроектируй цех: этапы по порядку, у каждого — сотрудник (имя-должность), эмодзи и подробная инструкция «do»
(что сделать, из каких файлов прошлых этапов, какие файлы оставить следующему; финальный этап монтажа делает final.mp4,
cover.jpg и publish.json). Этапы выполняет ИИ (Claude Code) на ПК владельца, пользуясь ТОЛЬКО этим складом инструментов:
{tools_text()}

Нельзя: платные сервисы, которых нет на складе; чужой контент без прав; нейросетевое видео (нет такой видеокарты) —
мультики рисует движок toon.py со склада, графику и титры — Remotion. Если владельцу явно нужен инструмент, которого нет, — укажи его
в "missing" (название и зачем), но цех спроектируй из того, что есть.
Где нужен вкус владельца — ставь "approve": true (обычно на этапе перед публикацией и, при желании, на идее/сценарии).
Каждому ИИ-этапу можно дать "persona" — id специалиста из библиотеки (его методика добавится к инструкции):
{', '.join(a['id'] for a in agency_index() if a['id'].split('-')[0] in ('marketing', 'design', 'game', 'specialized', 'product', 'paid', 'testing', 'support', 'academic'))[:6000]}
Последний этап — публикация: {{"key":"publish","name":"Публикация","who":"Публикатор","emoji":"📤","type":"publish"}}.
"auto_per_day" — сколько роликов в день цех начинает сам (0 — только по заданиям владельца/загрузкам).
"inputs" — какие поля нужны владельцу в форме «Новый ролик»: {{"links": bool, "watch": bool}}. links — поле для ссылок
на чужие видео (YouTube и др.), только если цех режет/обрабатывает видео по ссылкам; watch — слежка за YouTube-каналами
(новый выпуск цех сам берёт в работу). Если цех работает с СОБСТВЕННЫМИ видео/фото владельца (он загружает файлы) или
придумывает ролики сам — оба false. Файлы владелец может загрузить всегда.
"style" — постоянные правила стиля, "bible" — стартовая библия (персонажи, мир, тон), если уместно.
"style_preset" — стиль мультиков (только если цех делает мультики). Рисованные, быстрый движок со склада (toon.py): {', '.join(x['id'] + '=' + x['name'].lower() for x in STYLE_PRESETS if x['engine'] == 'toon')}.
3D в Blender (медленно, нужна видеокарта; только если владелец прямо просит 3D или пластилин): {', '.join(x['id'] + '=' + x['name'].lower() for x in STYLE_PRESETS if x['engine'] == 'blender')}. По умолчанию classic.
Для рисованных мультиков этапы: идея, сценарий, персонажи и сцены, озвучка, анимация и монтаж (рисует toon.py, а не Pillow/SVG).
"ideas_mode" — откуда берутся идеи роликов: "auto" (цех придумывает и делает сам), "approve" (агенты предлагают названия
с пересказом, владелец одобряет — если владелец хочет контролировать темы), "mine" (только идеи владельца).
"hero" — постоянный главный персонаж: {{"on": true, "name": "…", "desc": "внешность, одежда, характер"}}, если владелец
говорит о постоянном герое/персонаже/маскоте или это мультики с одним героем; иначе {{"on": false}}.
Озвучку этапы делают только через tts.py со склада (голоса владелец выберет на слух в «Голосах цеха»: Microsoft, Chatterbox,
ElevenLabs, OpenAI — выбранные голоса подставятся в этап сами). Если в роликах звучит речь (диктор, закадровый голос,
персонажи говорят) — ОБЯЗАТЕЛЬНО отдельный этап озвучки: "name":"Озвучка", "who":"Актёр озвучки", "emoji":"🎙",
в "do" — озвучить реплики через tts.py голосами цеха (каждому персонажу свой голос) и сложить файлы для монтажа.

Пример формата (другой цех):
{example}

Описание владельца:
{text[:4000]}

Ответь ТОЛЬКО JSON: {{"name","emoji","goal","style","format","duration","lang","auto_per_day","inputs","ideas_mode","hero","stages":[…],
"style_preset","bible","missing":[{{"name","why"}}],"publish":{{"tiktok":bool,"youtube":bool,"instagram":bool,"times":["HH:MM"],"hashtags"}}}}"""
    try:
        out = O["_claude"](prompt, ["WebSearch"], BASE, 600, light=False)
        data = O["_json_from"](out)
        STATE["designs"][jid] = {"state": "ok", "data": data}
    except Exception as e:
        STATE["designs"][jid] = {"state": "error", "msg": str(e)[:300]}


def design_status(jid: str) -> dict:
    return STATE["designs"].get(jid) or {"state": "error", "msg": "нет такого задания"}


# ======================================================================= склад: инструмент из GitHub

def tool_add_github(url: str, note: str = "") -> str:
    m = re.match(r"^https://github\.com/([\w.\-]+)/([\w.\-]+)/?$", (url or "").strip().removesuffix(".git"))
    if not m:
        return "Нужна ссылка вида https://github.com/автор/репозиторий"
    name = m.group(2)
    try:
        tid = O["task_add"](f"🧩 Подключить инструмент на склад студии: {url}\n"
                            f"Поставь репозиторий в {TOOLS / 'gh' / name} (git clone, зависимости — в отдельный venv "
                            f"внутри этой папки, систему не трогать), проверь, что работает, и добавь карточку в "
                            f"{TOOLS / 'tools.json'} (список объектов: id, emoji, name, what — что умеет, how — точная "
                            f"команда запуска для ИИ-сотрудников, path — путь к главному файлу, source — ссылка). "
                            f"{('Зачем: ' + note) if note else ''}", "ИИ-офис")
        return (f"Задача #{tid} на доске: ИИ-программист изучит и поставит «{name}». Нажми «🤖 Выполнить» у задачи "
                f"(на доске задач) — это твоё подтверждение установки.")
    except Exception as e:
        return f"Не получилось поставить задачу: {e}"


# ======================================================================= сводка для страниц

def summary() -> dict:
    out = []
    for w in ws_list():
        its = items(w["id"])
        per_stage = [0] * len(w["stages"])
        for i in its:
            if i.get("status") not in ("done", "failed") and i.get("stage", 0) < len(per_stage):
                per_stage[i["stage"]] += 1
        cur = [i for i in its if i.get("status") == "working"]
        out.append(dict(w, counts={
            "total": len(its), "done": sum(1 for i in its if i.get("status") == "done"),
            "review": sum(1 for i in its if i.get("status") in ("review", "owner")),
            "failed": sum(1 for i in its if i.get("status") == "failed"),
            "working": len(cur), "per_stage": per_stage},
            working=[{"id": i["id"], "stage": i["stage"], "title": i.get("title", "")} for i in cur],
            bible_size=len(bible(w["id"]))))
    agents = []
    for a in _agents():
        agents.append({"id": a["id"], "name": a["name"], "type": a.get("type"), "instagram": a.get("instagram", "")})
    return {"workshops": out, "agents": agents, "owner": (O["BASE"] / "license_private.key").exists(),
            "personas": [{"id": a["id"], "name": a["name"], "emoji": a["emoji"]} for a in agency_index()], "templates": {k: {x: v[x] for x in ("name", "emoji", "about")}
                                                              for k, v in TEMPLATES.items()},
            "setup": STATE["setup"], "msg": STATE["msg"], "tools": tools_all(),
            "install": STATE.get("install", ""), "tooltest": STATE.get("tooltest", ""),
            "first_run": not out and not agents}


def ws_items_view(wid: str, limit: int = 60) -> list[dict]:
    out = []
    for i in items(wid)[:limit]:
        x = {k: i.get(k) for k in ("id", "title", "brief", "stage", "status", "created", "updated", "error", "source",
                                   "pub_at", "pub", "done_at", "retry_at")}
        x["finals"] = [f.name for f in finals(wid, i["id"])]
        x["cover"] = (item_dir(wid, i["id"]) / "cover.jpg").exists()
        x["last"] = (i.get("history") or [{}])[-1].get("text", "")[:300] if i.get("history") else ""
        out.append(x)
    return out


def state_lite() -> list[dict]:
    """Короткая сводка для 3D-офиса (раз в 4 секунды)."""
    out = []
    try:
        for w in ws_list():
            its = items(w["id"])
            out.append({"id": w["id"], "name": w["name"], "emoji": w.get("emoji", "🏭"), "active": w.get("active", True),
                        "color": w.get("color", "#74b9ff"),
                        "stages": [{"who": s["who"], "emoji": s.get("emoji", ""), "name": s["name"]} for s in w["stages"]],
                        "working": [{"stage": i["stage"], "title": i.get("title", "")} for i in its if i.get("status") == "working"],
                        "review": sum(1 for i in its if i.get("status") in ("review", "owner")),
                        "queued": sum(1 for i in its if i.get("status") in ("queued", "pub_wait")),
                        "done": sum(1 for i in its if i.get("status") == "done")})
    except Exception:
        pass
    return out
