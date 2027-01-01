"""ИИ-студия: цеха-конвейеры из любых этапов.

Цех (workshops/<id>/workshop.json) — что делаем, для каких площадок и по каким этапам. Каждый ролик — карточка
(workshops/<id>/items/<item>/item.json), которая идёт по этапам. ИИ-этап делает сотрудник (Claude Code) прямо в папке
ролика, пользуясь складом инструментов (workshops/_tools). Этап с «одобрением» ждёт владельца. Этап «публикация»
выкладывает final.mp4 в TikTok / YouTube в ближайшее время из расписания цеха.

Подключается из office.py: studio_ws.setup(globals()); studio_ws.start()."""
import contextlib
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
import i18n
import pcload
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
    for i in range(4):
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except PermissionError:                  # Windows: файл как раз заменяют новым — это не «файла нет»
            time.sleep(0.03 * (i + 1))
        except Exception:
            return default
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
    if pid:
        pcload.kill_tree(pid)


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
    """Какой видеокартой можно пользоваться: в «Нагрузке ПК» её могли запретить."""
    return {"nvidia": False, "name": "", "vram_gb": 0} if pcload.conf()["gpu"] <= 0 else gpu_real()


def gpu_real() -> dict:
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
    exe, own = ("blender.exe", "blender.cmd") if os.name == "nt" else ("blender", "blender.sh")
    return next((p for p in sorted(d.glob(f"*/{exe}"), reverse=True)), None) or next((d / x for x in (exe, own) if (d / x).is_file()), None)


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


def setup_render(scene=None, engine="EEVEE", fps=30, w=None, h=None, samples=None, toon=False):
    scene = scene or bpy.context.scene
    w, h = w or int(os.environ.get("VIDEO_W", 1080)), h or int(os.environ.get("VIDEO_H", 1920))     # размер кадра этого ролика задаёт офис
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
    if _cartoon_strict(w):
        return True
    # слова «герой» и «персонаж» бывают и в нарезках с фактами — считаем цех мультяшным, только если ему выбран стиль рисовки
    txt = " ".join([w.get("name") or "", w.get("goal") or ""] + [s.get("name") or "" for s in w.get("stages", [])])
    return bool(w.get("style_preset") and re.search(r"анимац|персонаж", txt, re.I))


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
    "кадры в памяти; тяжёлые текстуры не грузи (бери цвет/материал); разрешение — как в блоке «Кадр»; один процесс Blender за раз.\n"
    "- Сначала отрендери 2–3 проверочных кадра и посмотри их, потом весь ролик. Собери ffmpeg h264_nvenc (видеокарта): "
    "озвучка, тихая музыка без авторских прав, крупные субтитры. Итог: final.mp4 + cover.jpg (яркий кадр с героем).\n"
    "- Если Blender ещё не установлен — напиши об этом, офис поставит его сам.\n"
)


STYLE_PRESETS = [
    {"id": "real", "emoji": "🎥", "name": "Реалистичный 3D", "engine": "real",
     "desc": "Кино-картинка для любого героя — человека, зверя, робота: мех и волосы прядями, настоящая кожа, ткань и дерево, мягкий свет, глубина резкости, губы по голосу. Нужен Blender; с видеокартой ролик считается 30–90 минут, без неё — за ночь.",
     "prompt": "Реалистичный 3D-мультфильм уровня кинотеатра: природные цвета, утренний или вечерний свет, крупные планы с живыми глазами, неторопливая камера, "
               "юмор через игру и паузы. Мало героев (2–3), мало мест (1–3), зато каждый план красив."},
    {"id": "voxel", "emoji": "🟩", "name": "Кубический мир", "engine": "real", "toon": "voxel", "film": "voxel",
     "desc": "Всё из блоков, как в играх-песочницах: кубические герои, деревья и дома с пиксельной фактурой, живая мимика, губы по голосу. Нужен Blender; считается быстрее реалистичного.",
     "prompt": "Кубический мир (воксели): герои, дома, деревья и облака собраны из блоков с крупной пиксельной фактурой, цвета сочные и чистые. Юмор игр-песочниц: стройка, "
               "добыча, крафт, ночные страхи, нелепая логика блоков. Мир, герои и чудища — только свои: не копируй персонажей, мобов, предметы и названия из существующих игр."},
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
     "prompt": "Комикс / поп-арт: яркие насыщенные цвета, крупные планы — только на сильных эмоциях, в остальных герой виден по пояс или целиком вместе с местом действия, fx boom со словами-взрывами, speedlines на ударах."},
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
    {"id": "live_film", "emoji": "🎬", "name": "Кукольное кино", "engine": "live", "toon": "soft",
     "desc": "Как кадр из большого анимационного фильма: выразительные герои, мягкий свет, шерсть и дерево, которые хочется потрогать.",
     "prompt": "Кукольное кино: выразительные герои с характером, богатые материалы (шерсть, дерево, ткань), мягкий кинематографический свет, глубина. Мало мест и героев, зато каждый кадр хочется рассматривать.",
     "look": "high-end 3D animated feature film still, sculpted stylised characters with big expressive eyes, tactile materials (wool, wood, brushed fabric), soft cinematic key light with gentle rim light, shallow depth of field, rich but natural colours"},
    {"id": "live_paint", "emoji": "🖼️", "name": "Ожившая картина", "engine": "live", "toon": "watercolor",
     "desc": "Густые мазки маслом или гуашью, тёплый свет, герои оживают прямо на холсте. Для сказок, притч и красивых историй.",
     "prompt": "Ожившая картина: видимые мазки, тёплый свет одного источника, цельная палитра из 4–5 цветов, спокойный ритм, выразительные лица.",
     "look": "gouache and oil painting, visible confident brush strokes, painterly edges, limited warm palette of 4-5 colours, one warm light source, storybook mood"},
    {"id": "live_felt", "emoji": "🧶", "name": "Войлочные игрушки", "engine": "live", "toon": "cutout",
     "desc": "Герои сваляны из шерсти, вокруг миниатюрный мир из ткани и дерева. Уютно и необычно.",
     "prompt": "Мир войлочных игрушек: герои из валяной шерсти, пуговицы, вышивка, миниатюрные декорации из ткани, картона и дерева, тёплый настольный свет, добрый юмор.",
     "look": "needle-felted wool characters in a handmade miniature set of fabric, cardboard and wood, visible fibres and stitches, macro photography of a tabletop diorama, warm soft lamp light"},
    {"id": "live_book", "emoji": "📖", "name": "Книжная иллюстрация", "engine": "live", "toon": "doodle",
     "desc": "Тонкая линия тушью и акварель на бумаге, как в хорошей детской книге.",
     "prompt": "Книжная иллюстрация: живая линия тушью, прозрачная акварель, фактура бумаги, много воздуха, точные детали, тихий умный юмор.",
     "look": "classic children's book illustration, fine ink line, transparent watercolour washes on textured paper, airy composition, delicate precise details"},
]
STYLE_IDS = {x["id"] for x in STYLE_PRESETS}


# размер кадра: (ширина, высота, значок, как назвать)
FORMATS = {"9:16": (1080, 1920, "📱", "вертикальное"), "16:9": (1920, 1080, "🖥", "горизонтальное"), "1:1": (1080, 1080, "⬛", "квадратное")}


def fmt_clean(v) -> str:
    """Формат из формы, от Джарвиса или от архитектора → 9:16 | 16:9 | 1:1 | both (цех делает и те, и другие)."""
    t = str(v or "").lower()
    tall, wide = bool(re.search(r"9\s*[:x×/]\s*16|1080\s*[x×]\s*1920|верт|vert", t)), bool(re.search(r"16\s*[:x×/]\s*9|1920\s*[x×]\s*1080|гориз|horiz", t))
    return "both" if t == "both" or tall and wide else "16:9" if wide else "1:1" if re.search(r"1\s*:\s*1|квадр|square", t) else "9:16"


def fmt(w: dict, it: dict | None = None) -> str:
    """Формат ролика: свой, а если не задан — как в цехе."""
    f = (it or {}).get("format")
    if f in FORMATS:
        return f
    f = fmt_clean(w.get("format"))
    return f if f in FORMATS else "9:16"


def ws_for(w: dict, it: dict | None) -> dict:
    """Цех глазами одного ролика: свой стиль рисовки, свой формат кадра, своя длительность и площадки под этот формат. Сохранять такой цех нельзя."""
    sm = (it or {}).get("sample") or {}                  # заказан ролик, похожий на выученный образец: вид задаёт образец, а не цех
    sid, f, kw = (it or {}).get("style_preset") or sm.get("style"), fmt(w, it), {}
    if sm:
        kw["hero"] = dict(w.get("hero") or {}, on=False)
        kw.update(sample=sm["id"], toon=bool(sm.get("style")))
    if sid in STYLE_IDS and sid != w.get("style_preset"):
        kw["style_preset"] = sid
    if f != w.get("format"):
        kw["format"] = f
    if f == "16:9" and w.get("both") and str(w.get("duration_wide") or "").strip():
        kw["duration"] = w["duration_wide"]
    p = w.get("publish") or {}
    if f == "16:9" and w.get("both") and p.get("times_wide"):      # у горизонтальных своё время выхода
        p = kw["publish"] = dict(p, times=p["times_wide"])
    off = [k for k, v in (p.get("only") or {}).items() if p.get(k) and v in ("tall", "wide") and (v == "wide") != (f == "16:9")]
    if off:
        kw["publish"] = dict(p, **{k: False for k in off})
    return dict(w, **kw) if kw else w


def cut_text(t: str, n: int) -> str:
    """Короче n знаков, но не посреди слова: по концу фразы, если он недалеко, иначе по слову с многоточием"""
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) <= n:
        return t
    c = t[:n]
    end = max(c.rfind(x) for x in (". ", "! ", "? ", "; "))
    if end >= n * 0.6:
        return c[:end + 1].rstrip("; ")
    return c.rsplit(" ", 1)[0].rstrip(" ,;:—-(") + "…"


def fit_size(text: str, f: str) -> str:
    """Размер кадра в инструкциях и командах — под формат этого ролика."""
    W, H = FORMATS[f][:2]
    text = re.sub(r"(?:1080(\s*[x×]\s*)1920|1920(\s*[x×]\s*)1080)(?!\d)", lambda m: f"{W}{m[1] or m[2]}{H}", text)
    text = re.sub(r"--w (?:1080|1920) --h (?:1080|1920)", f"--w {W} --h {H}", text)
    return text if f == "9:16" else re.sub(r"(?<![\d:])9:16(?![\d:])", f, text)


def fmt_prompt(w: dict) -> str:
    """Что значит формат для работы: композиция, исходники, субтитры, обложка."""
    f = fmt(w)
    W, H, _, nm = FORMATS[f]
    t = f"ФОРМАТ ЭТОГО РОЛИКА — {nm.upper()}, {f}, ровно {W}×{H}. Все кадры, final.mp4 и cover.jpg — только в этом размере. " \
        "Если в цели, библии, уроках или задаче этапа назван другой размер кадра — это про другие ролики цеха."
    if f == "16:9":
        t += """
Горизонтальный кадр — это не растянутый вертикальный: используй ширину (герои и предметы по третям, видно место действия, общие планы работают).
Горизонтальные исходники показывай на весь кадр, без обрезки по центру и без размытых полей; вертикальные — по высоте кадра, а по бокам их же размытая копия.
Сток ищи горизонтальный. Субтитры — одна-две строки внизу по центру, высота букв 5–6% кадра. Это обычное видео, а не Shorts/Reels: не называй его так в тексте."""
    elif f == "1:1":
        t += "\nКвадрат: главное — в центре, исходники обрезай аккуратно или клади на размытый фон; субтитры внизу, крупно."
    else:
        t += "\nИсходники и сток бери вертикальные, а горизонтальные кадрируй по главному или клади на размытый фон."
    return t


def style_name(sid: str) -> str:
    return next((x["name"] for x in STYLE_PRESETS if x["id"] == sid), "как в цехе")


def style_preset_of(w: dict) -> dict:
    pid = w.get("style_preset") or default_style(w)
    return next((x for x in STYLE_PRESETS if x["id"] == pid), None) or next(x for x in STYLE_PRESETS if x["id"] == "classic")


def _blender_stages(w: dict) -> bool:
    return any("blender" in (x.get("do") or "").lower() for x in w.get("stages", []))


def default_style(w: dict) -> str:
    """Стиль, когда владелец его не выбирал: рисованный мультик; 3D — только если этапы цеха сами написаны под Blender."""
    if not _blender_stages(w):
        return "classic"
    if any("2.5d" in (x.get("do") or "").lower() for x in w.get("stages", [])):
        return "studio2d"
    return "cartoon" if w.get("id") and (hero_dir(w["id"]) / "hero.blend").exists() else "real"      # своя модель героя уже есть — не бросаем её


def is_toon(w: dict) -> bool:
    """Цех рисует мультики встроенным 2D-движком toon.py."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return False
    e = style_preset_of(w).get("engine")
    return _is_cartoon(w) and (e == "toon" or e == "live" and not painter())      # рисовать некому — тот же мультик делает встроенный движок


def painter() -> str:
    """Кто сейчас рисует картинки (codex / openai / gemini); '' — некому"""
    import ai_team
    return ai_team.painter()


def is_live(w: dict) -> bool:
    """Цех делает мультики «живыми кадрами»: картинки рисует ИИ-художник (picture.py), оживляет live.py."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return False
    return _is_cartoon(w) and style_preset_of(w).get("engine") == "live" and bool(painter())


def is_real(w: dict) -> bool:
    """Цех снимает реалистичные 3D-мультики движком film3d.py (Blender)."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return False
    return _is_cartoon(w) and style_preset_of(w).get("engine") == "real"


def stage_timeout(w: dict) -> int:
    return 5 * 3600 if is_real(w) else 3 * 3600 if is_live(w) else STAGE_TIMEOUT


def _cartoon_strict(w: dict) -> bool:
    """Точно мультики (а не ролики, где в тексте этапа просто мелькнуло слово «герой» или «персонаж»)."""
    txt = " ".join([w.get("name") or "", w.get("goal") or ""] + [x.get("name") or "" for x in w.get("stages", [])])
    return bool((w.get("hero") or {}).get("on") or w.get("toon") or re.search(r"мульт(?!и-?(язы|медиа|форм))|cartoon|аниме", txt, re.I))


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
    """Движок выбранного стиля: 'toon' (рисованный), 'real' (реалистичный 3D), 'blender' (сцены пишет сам ИИ) или '2d'."""
    if not w.get("style_preset") and not _cartoon_strict(w):
        return "2d"
    e = style_preset_of(w).get("engine") or "2d"
    return "toon" if e == "live" and not painter() else e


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
    return [
        {"id": "ffmpeg", "emoji": "🎞", "name": "Монтаж ffmpeg", "ok": bool(shutil.which("ffmpeg")),
         "what": "резка, склейка, масштаб 9:16, наложение звука/музыки/субтитров/картинок, ускорение, кадры",
         "how": "ffmpeg и ffprobe есть в PATH."},
        {"id": "python_media", "emoji": "🐍", "name": "Python для медиа", "ok": sp.exists(),
         "what": "рисование кадров (Pillow), анимация кадр за кадром, numpy, moviepy, requests",
         "how": f'"{sp}" — Python 3.11 студии с pillow, numpy, moviepy, requests, edge-tts, faster-whisper. '
                f"Свои пакеты ставь только туда: \"{sp}\" -m pip install <пакет>."},
        {"id": "toon", "emoji": "🎨", "name": "Рисованные мультики", "ok": sp.exists() and toon_ready() and bool(shutil.which("ffmpeg")),
         "what": "рисованные 2D-мультики целиком: персонажи (люди, звери, роботы) с мимикой, позами и губами по голосу, 17 фонов, "
                 "12 стилей, камера и смена планов, эффекты, субтитры по словам, музыка и звуки. Описываешь ролик в movie.json — движок рисует",
         "how": f'"{sp}" "{TOOLS / "toon.py"}" docs — полная инструкция; check | chars | sheet | render movie.json --out final.mp4'},
        {"id": "live", "emoji": "🎬", "name": "Живые кадры: ИИ-художник", "ok": bool(painter()) and sp.exists() and toon_ready(),
         "what": "мультик из готовых картинок: ИИ-художник рисует лист героя, место и кадры, движок оживляет их — губы по голосу, моргание, взгляд, дыхание, камера, свет, звук",
         "how": f'картинки — "{sp}" "{TOOLS / "picture.py"}" --help (образцы манеры, лист героя, место, кадры, правка, прозрачный вырез); оживить — "{sp}" "{TOOLS / "live.py"}" docs'},
        {"id": "real3d", "emoji": "🎥", "name": "Реалистичные 3D-мультики", "ok": bool(blender_exe()) and sp.exists() and toon_ready(),
         "what": "тот же movie.json, что у toon.py, но картинку снимает Blender: герои с мехом, волосами и кожей, комнаты и улицы с настоящим светом, "
                 "глубина резкости, губы по голосу. Режиссура, звук и субтитры — автоматически",
         "how": f'"{sp}" "{TOOLS / "film3d.py"}" docs — инструкция; check | chars | sheet | render (в фоне) | wait movie.json --out final.mp4'},
        {"id": "voice", "emoji": "🎙", "name": "Озвучка (живые голоса)", "ok": sp.exists() and (TOOLS / "voices" / "supertonic3" / "voice.bin").exists(),
         "what": "10 студийных голосов без интернета (st_0…st_9) с эмоциями, голоса Microsoft (ru-RU-DmitryNeural, ru-RU-SvetlanaNeural, украинские uk-UA-OstapNeural, uk-UA-PolinaNeural, en-US-AndrewMultilingualNeural…), "
                 "ElevenLabs, Gemini и OpenAI по ключу владельца. Ударения и ё ставятся сами по смыслу, главное слово — в *звёздочках*. Целый мультик озвучивается одной командой, мультяшный тембр — --tone",
         "how": f'весь мультик: "{sp}" "{TOOLS / "tts.py"}" movie movie.json; одна фраза: "{sp}" "{TOOLS / "tts.py"}" --text-file реплика.txt --voice st_6 --emotion happy --out реплика.mp3; '
                f'список голосов и эмоций: "{sp}" "{TOOLS / "tts.py"}" list'},
        {"id": "ear", "emoji": "👂", "name": "Слух: проверка озвучки", "ok": sp.exists() and (TOOLS / "voices" / "ear" / "encoder.int8.onnx").exists(),
         "what": "слышит русскую речь и точное время каждого слова на процессоре, без интернета: проверяет озвучку, расшифровывает видео",
         "how": f'проверить озвучку: "{sp}" "{TOOLS / "ear.py"}" check реплика.mp3 --text "что должно звучать"; расшифровать запись по словам: "{sp}" "{TOOLS / "ear.py"}" видео.mp4 --out words.json --srt subs.srt (без знаков препинания)'},
        {"id": "sound", "emoji": "🎼", "name": "Музыка и звуки (живые инструменты)", "ok": sp.exists() and (TOOLS / "sounds" / "GeneralUser-GS.sf2").exists(),
         "what": "своя музыка любой длины без авторских прав (весёлая, спокойная, грустная, тревожная, эпичная, хитрая, фанк, сказочная, погоня), 40 звуков действий "
                 "(дверь, шаги, фанфары, смех, взрыв…) и атмосфера места (улица, парк, море)",
         "how": f'"{sp}" "{TOOLS / "sound.py"}" list; music fun 40 music.mp3; sfx door door.wav; amb street 20 street.wav. Готовый ролик с музыкой сводит команда mix (sound.py --help): сама приглушает её под голосом'},
        {"id": "voice_clone", "emoji": "🧬", "name": "Клон голоса Chatterbox", "ok": tp.exists(),
         "what": "озвучка голосом из образца (5–15 сек wav), офлайн на видеокарте, медленно (~20 сек на 1 сек речи)",
         "how": f'"{tp}" "{TOOLS / "tts.py"}" --engine chatterbox --ref образец.wav --text-file t.txt --out t.wav'},
        {"id": "subs", "emoji": "💬", "name": "Распознавание речи (субтитры)", "ok": sp.exists(),
         "what": "текст и тайминги слов из видео/аудио → .srt/.json (faster-whisper, модель small)",
         "how": f'"{sp}" "{TOOLS / "transcribe.py"}" входное.mp4 --out subs.json --srt subs.srt --lang ru (украинская речь — uk, английская — en)'},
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
        {"id": "download", "emoji": "⬇", "name": "Скачивание видео (yt-dlp)", "ok": any((TOOLS / "venv").rglob("yt_dlp/__init__.py")),
         "what": "скачать видео по ссылке (YouTube и др.) для нарезки/разбора — только то, что можно использовать",
         "how": f'"{sp}" -m yt_dlp -f "bv*[height<=1080]+ba/b" -o src.mp4 <ссылка>'},
        {"id": "stream", "emoji": "🎮", "name": "Нарезка трансляций (Twitch, YouTube)", "ok": (TOOLS / "stream.py").exists() and any((TOOLS / "venv").rglob("yt_dlp/__init__.py")),
         "what": "яркие моменты многочасовой записи стрима по крику, смеху, речи и клипам зрителей — без скачивания всей записи; скачать только нужные куски; найти вебку и собрать "
                 "вертикальный ролик: лицо стримера сверху, игра снизу, крупные субтитры по словам",
         "how": f'"{sp}" "{TOOLS / "stream.py"}" list | find | get | look | vert — по шагам, подробно: "{sp}" "{TOOLS / "stream.py"}" --help'},
        {"id": "web", "emoji": "🌐", "name": "Поиск в интернете", "ok": True,
         "what": "тренды, факты, референсы, проверка идей", "how": "инструменты WebSearch и WebFetch."},
        {"id": "skills", "emoji": "🧠", "name": "Навыки Claude Code на этом ПК", "ok": bool(_skills()),
         "what": "готовые методики: " + (", ".join(_skills()[:40]) or "нет"),
         "how": "навыки подключаются сами по смыслу задачи; можно вызвать явно: /имя-навыка",
         "source": "https://github.com/Jakeschincariol/youtube-agent-skill"},
        {"id": "agency", "emoji": "👥", "name": "Библиотека специалистов", "ok": bool(agency_index()),
         "what": f"{len(agency_index())} готовых методик (стратег TikTok, монтажёр, моушн-дизайнер, арт-директор, "
                 "редактор живого текста, исследователь…) — сотрудник этапа может работать «в роли» специалиста",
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
                f'для русской речи бери edge-tts/свой голос со склада и подавай как свою озвучку.',
         "source": "https://github.com/blotato/contentskills"},
        {"id": "p5brush", "emoji": "🖌", "name": "Рисунок «от руки» (акварель, карандаш, тушь, штриховка)",
         "ok": (P5B / "node_modules" / "puppeteer-core").exists(),
         "what": "живая рисованная графика и анимация: карандаши, уголь, маркеры, акварельные заливки с растёканием, штриховка, "
                 "векторные поля; фоны, заставки, «рисуется на глазах», иллюстрации для мультиков и шортсов → PNG или MP4",
         "how": f'node "{P5B / "render.mjs"}" скетч.js out.mp4 --w 1080 --h 1920 --fps 30 --seconds 6   (out.png — одна картинка, финальный кадр). '
                f'Скетч: const CONFIG={{w,h,fps,seconds,seed,bg,accumulate}}; function draw(brush,t,i,W,H){{…}} (+ необязательный setup(brush,W,H)); '
                f'кадр очищается сам (accumulate:true — рисунок копится). API — {P5B / "API.md"} (раздел Standalone + Shared API), '
                f'пример — {P5B / "examples" / "watercolor_sun.js"}. Рендер ~0.5 сек на кадр 1080×1920 — для длинных сцен делай короткие петли или PNG + ffmpeg. '
                f'',
         "source": "https://github.com/acamposuribe/p5.brush"},
        {"id": "hyperframes", "emoji": "🧩", "name": "HyperFrames (ролик из слов, графика и анимация из HTML → видео)",
         "ok": any("hyperframes" in x for x in _skills()),
         "what": "ролик по текстовому описанию, анимированные титры, инфографика, моушн-дизайн на HTML/CSS/JS с рендером в mp4; "
                 "сотни готовых блоков (registry) и подбор музыки/медиа (media-use)",
         "how": f"npx --yes hyperframes@latest (команды: --help); инструкции — скиллы hyperframes* в {SKILLS_DIR}; "
                f"проекты — в папке ролика.",
         "source": "https://github.com/heygen-com/hyperframes"},
        {"id": "remotion_skills", "emoji": "🎞", "name": "Скиллы Remotion (анимации кодом, субтитры «каждое слово под голос»)",
         "ok": any(x.startswith("remotion") for x in _skills()),
         "what": "официальные инструкции от создателей Remotion: как правильно делать анимации, переходы, графики, "
                 "субтитры с подсветкой слова под голос, рендер — агент делает ролики в Remotion без ошибок новичка",
         "how": f"прочитай SKILL.md скилла remotion-best-practices в {SKILLS_DIR} и нужные rules/*.md (субтитры — captions); "
                f"проект Remotion офиса — {remotion_dir()}",
         "source": "https://github.com/remotion-dev/skills"},
        {"id": "video_effects", "emoji": "✨", "name": "Эффекты для видео «говорю в камеру» (больше 50 эффектов)",
         "ok": (VFX / "SKILL.md").exists() and (VFX / ".venv").exists(),
         "what": "находит лицо, вырезает человека из комнаты, кладёт графику за спину и следит, чтобы ничего не закрывало лицо. "
                 "Например: glass-widgets — стеклянные виджеты вокруг головы; orbit — ролики кружат вокруг; spotlight — свет гаснет, "
                 "человек в луче; tap — кнопка «Подписаться» жмётся сама; checklist — чек-лист под подбородком; reject-stamp — штамп «нет». "
                 "Можно по времени: «orbit с 3 по 6 секунду». Рендер 1080p, звук не меняется, субтитров нет — их делает этап субтитров",
         "how": f"прочитай {VFX / 'SKILL.md'} и делай по нему; работай из папки {VFX}. Окружение уже готово — scripts/setup.sh НЕ запускай, "
                f"Python скилла: {VFX / '.venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')}. Сначала проверка кадров (--still), потом рендер; "
                f"результат — *_effects.mp4 рядом с исходником, звук не меняется",
         "source": "https://github.com/Vibha-Ramprakash/claude-video-effects"},
        {"id": "ffmpeg_skill", "emoji": "🎬", "name": "FFmpeg Skill (локальный монтаж: нарезка, субтитры, звук, формат — без ключей)",
         "ok": (FFSKILL / "SKILL.md").exists(),
         "what": "42 локальных ffmpeg-инструмента для агента: нарезка и склейка, кадрирование 9:16/1:1, субтитры, нормализация громкости, "
                 "экспорт под площадки. Агент сам проверяет результат. Без облака и API-ключей — только ffmpeg на твоём ПК",
         "how": f"прочитай {FFSKILL / 'SKILL.md'} и делай по нему; вместо python3 в его командах пиши \"{sp}\" (например \"{sp}\" \"{FFSKILL / 'scripts' / '_contract.py'}\" doctor)",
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
                f"(append), не моделируй заново.",
         "source": "https://www.blender.org"},
        {"id": "eleven", "emoji": "⭐", "name": "ElevenLabs — самые естественные голоса", "ok": bool(os.environ.get("ELEVENLABS_API_KEY")),
         "what": "озвучка голосами ElevenLabs владельца по его ключу", "how": f'"{sp}" "{TOOLS / "tts.py"}" --text-file реплика.txt --voice el_… --out реплика.mp3 (голоса: list); расходует платный лимит владельца, поэтому только готовый текст'},
        {"id": "gemini_tts", "emoji": "✨", "name": "Голоса Gemini", "ok": bool(os.environ.get("GEMINI_TTS_KEY")),
         "what": "озвучка голосами Google Gemini по ключу владельца: голос играет реплику как актёр", "how": f'"{sp}" "{TOOLS / "tts.py"}" --text-file реплика.txt --voice gm_Puck --emotion angry --out реплика.mp3; лимит небольшой, поэтому только готовый текст'},
        {"id": "openai_tts", "emoji": "🤖", "name": "Голоса OpenAI", "ok": bool(os.environ.get("OPENAI_TTS_KEY")),
         "what": "озвучка голосами OpenAI по ключу владельца, хорошо говорят по-русски", "how": f'"{sp}" "{TOOLS / "tts.py"}" --text-file реплика.txt --voice oa_… --out реплика.mp3 (голоса: list); расходует платный лимит владельца, поэтому только готовый текст'},
        {"id": "gpu", "emoji": "🎮", "name": "Видеокарта", "ok": True,
         "what": (f"{gpu_info().get('name')} ({gpu_info().get('vram_gb')} ГБ)" if gpu_info().get("nvidia") else "NVIDIA не найдена — рендер на процессоре"),
         "how": ("кодируй видео ffmpeg -c:v h264_nvenc -preset p5 -cq 19 (в разы быстрее), Blender — EEVEE/Cycles OptiX, "
                 "распознавание речи — на видеокарте само" if gpu_info().get("nvidia") else "ffmpeg -c:v libx264 -preset veryfast")},
        {"id": "publish", "emoji": "📤", "name": "Публикация TikTok / YouTube", "ok": True,
         "what": "этап «Публикация» сам выкладывает final.mp4 по расписанию цеха (вход в аккаунты — в настройках цеха)",
         "how": "ничего делать не нужно: положи final.mp4 и publish.json {title, description, hashtags}."},
    ]


AGENCY = {"index": None}
# Специалисты — методики из пакета навыков: сотрудник этапа работает «в роли» такого специалиста
SPECIALISTS = {
    "short-video-distribution": ("📱", "Стратег TikTok / Shorts / Reels", "крючки, удержание, время выхода, хэштеги"), "content-engine": ("🧭", "Контент-стратег", "рубрики, серии, переработка идеи под площадки"),
    "video-editing": ("✂️", "Монтажёр видео", "ритм, склейки, нарезка длинного в короткое"), "youtube-content": ("▶️", "Автор YouTube", "темы, описания, главы, разбор роликов"),
    "remotion-video-creation": ("🎬", "Моушн-дизайнер", "анимированная графика и титры в Remotion"), "motion-foundations": ("🌀", "Мастер анимации", "тайминг, плавность, приоритет движения"),
    "manim-video": ("📐", "Аниматор схем и формул", "объясняющие ролики с графиками"), "p5js": ("🎨", "Художник генеративной графики", "живые фоны, частицы, узоры кодом"),
    "ascii-video": ("⌨️", "ASCII-аниматор", "ролики в стиле терминала и символов"), "baoyu-infographic": ("📊", "Дизайнер инфографики", "данные и списки в понятных картинках"),
    "taste": ("👁", "Арт-директор", "вкус: композиция, цвет, что убрать"), "claude-design": ("🖥", "Дизайнер экранов", "макеты, карточки, обложки"),
    "brand-voice": ("🗣", "Голос бренда", "единая манера речи во всех текстах"), "humanizer": ("✍️", "Редактор живого текста", "убирает «ИИ-стиль» и канцелярит"),
    "article-writing": ("📝", "Автор текстов", "статьи, посты, закадровый текст"), "marketing-campaign": ("📣", "Маркетолог", "кампании, офферы, прогревы"), "seo": ("🔎", "SEO-специалист", "заголовки, ключи, описания для поиска"),
    "market-research": ("📈", "Аналитик рынка", "ниша, конкуренты, спрос"), "deep-research": ("🔬", "Исследователь", "проверка фактов по нескольким источникам"), "competitor-news-monitor": ("📰", "Разведчик трендов", "новости и ходы конкурентов"),
    "songwriting-and-ai-music": ("🎵", "Автор песен", "тексты и структура песен"), "crosspost": ("🔁", "Кросспостер", "один материал — разные площадки"), "dashboard-builder": ("📟", "Дизайнер отчётов", "цифры и панели"),
}
OLD_PERSONAS = {"tiktok": "short-video-distribution", "short-video": "video-editing", "editing": "video-editing", "content": "content-engine", "seo": "seo", "visual": "taste", "brand": "brand-voice", "instagram": "short-video-distribution",
                "youtube": "youtube-content", "story": "article-writing", "research": "deep-research", "trend": "competitor-news-monitor", "growth": "marketing-campaign", "ui": "claude-design"}


def persona_id(pid: str) -> str:
    """Старые цеха ссылаются на роли прежней библиотеки — подбираем ближайшего специалиста"""
    if not pid or pid in SPECIALISTS:
        return pid or ""
    return next((v for k, v in OLD_PERSONAS.items() if k in pid), "")


def agency_index() -> list[dict]:
    """Библиотека специалистов: методики читаются из зашифрованного пакета pk/bundle.bin (на диск не распаковываются)."""
    if AGENCY["index"] is None:
        AGENCY["index"] = [{"id": k, "emoji": e, "name": n, "description": d} for k, (e, n, d) in SPECIALISTS.items() if PACK.get(f"skills/{k}/SKILL.md")]
    return AGENCY["index"]


def persona_text(pid: str) -> str:
    raw = PACK.get(f"skills/{persona_id(pid)}/SKILL.md") if persona_id(pid) else None
    if raw is None:
        return ""
    t = raw.decode("utf-8", errors="replace")
    t = re.sub(r"^---.*?---\s*", "", t, flags=re.S)
    return t[:5000]


def _skills() -> list[str]:
    d = Path.home() / ".claude" / "skills"
    try:
        return sorted(x.name for x in d.iterdir() if x.is_dir() and (x / "SKILL.md").exists())
    except Exception:
        return []


def _pixabay() -> str:
    try:
        return O["pixabay_key"]() or ""
    except Exception:
        return ""


# инструмент → (на каких этапах полезен, когда его брать). Этап без ясного смысла видит весь склад
ROUTE = {
    "ffmpeg": ("art voice anim cut", "любой монтаж, склейка, звук, проверка готового файла"), "python_media": ("art anim cut", "своя графика и расчёты, когда нет готового инструмента"),
    "toon": ("script art voice anim", "ЛЮБОЙ рисованный мультик — всегда вместо рисования кадров кодом"), "real3d": ("script art voice anim", "объёмный, реалистичный мультик"),
    "live": ("art anim cut", "в стиле цеха написано «живые кадры» или нужна красивая картинка: обложка, фон, иллюстрация. Каждая картинка тратит лимит владельца — рисуй только нужное"),
    "voice": ("voice anim cut", "вся речь в роликах"), "sound": ("voice anim cut", "музыка и звуки в ЛЮБОМ ролике вместо поиска чужих треков"), "voice_clone": ("voice", "нужен голос по образцу владельца или сильные эмоции"),
    "subs": ("anim cut pick", "субтитры и поиск моментов по речи"), "remotion": ("art anim cut", "титры, графика, субтитры со стилем, заставки"), "sculta": ("art", "3D-предмет или превью без видеокарты"),
    "stock": ("art anim cut", "ролики о реальном мире, закадровый рассказ"), "download": ("idea pick cut", "в задании есть ссылка на видео"), "stream": ("anim cut pick", "в задании запись трансляции или канал Twitch, видео длиннее часа"), "web": ("idea script pick", "факты, тренды, проверка"),
    "skills": ("idea script art voice anim cut pick", "нужна готовая методика"), "agency": ("idea script", "этап работает в роли специалиста"), "contentskills": ("anim cut", "шортс «говорящая голова» или нарезка с темой, эффектами и субтитрами"),
    "p5brush": ("art anim", "акварель, карандаш, «рисуется на глазах», живые фоны"), "hyperframes": ("anim cut", "ролик из текста: титры, инфографика, моушн-дизайн на HTML"), "remotion_skills": ("anim cut", "перед любой работой в Remotion — прочитай правила"),
    "video_effects": ("anim cut", "человек говорит в камеру: графика за спиной, виджеты вокруг головы"), "ffmpeg_skill": ("cut anim", "нарезка, кадрирование 9:16, громкость, экспорт под площадки"), "blender": ("art anim", "своя 3D-сцена, которой нет в film3d.py"),
    "ear": ("voice", "готовая озвучка — сверить, что все слова прозвучали; русская запись — узнать, что и когда сказано"), "gemini_tts": ("voice", "персонажу или диктору выбран голос gm_…"),
    "eleven": ("voice", "персонажу или диктору выбран голос el_…, или владелец просит самое естественное звучание"), "openai_tts": ("voice", "выбран голос oa_…"),
    "gpu": ("anim cut", ""), "publish": ("anim cut", ""),
}


def tools_all() -> list[dict]:
    import sklad
    extra = rj(TOOLS / "tools.json", []) or []
    for t in extra:
        t.setdefault("emoji", "🧩")
        t["ok"] = bool(t.get("ok", True)) and (not t.get("path") or Path(t["path"]).exists())
        t["custom"] = True
    out, d = builtin_tools() + extra, sklad.db()
    for t in out:
        t.setdefault("id", re.sub(r"\W+", "_", t.get("name", "tool")).lower())
        sklad.decorate(t, d)
        t["when"] = ROUTE.get(t["id"], ("", t.get("when", "")))[1]
        t["work"] = bool(t.get("ok")) and t["state"] != "bad"           # этим цеха пользуются прямо сейчас
    return out


def tools_text(kind: str = "", w: dict | None = None) -> str:
    """Что сотруднику дать в руки: только проверенное и подходящее его этапу (kind — смысл этапа), с подсказкой, когда что брать.
    w — цех: подключённое к нему владельцем идёт первым и с пожеланием, отключённое не показываем вовсе."""
    import shelf
    out, off = [shelf.head(w, kind)] if w else [], set((w or {}).get("tools_off") or [])
    for t in tools_all():
        if t["id"] in off:
            continue
        ks = ROUTE.get(t["id"], ("", ""))[0]
        if t["work"] and (not kind or not ks or kind in ks.split()):
            out.append(f"- {t['emoji']} {t['name']}: {t['what']}." + (f" КОГДА БРАТЬ: {t['when']}." if t["when"] else "") + f" Как: {t['how']}")
    return "\n".join(x for x in out if x)


def tool_dirs() -> list[Path]:
    """Папки установленных инструментов: сотруднику любого ИИ нужен к ним доступ"""
    return [d for d in (TOOLS, remotion_dir(), CSK, P5B, VFX, FFSKILL, BASE / "tools" / "blender") if d.exists()]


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


def tool_install(tid: str) -> str:
    import sklad
    return sklad.install(tid)


def tool_test(tid: str) -> str:
    import sklad
    return sklad.check(tid)


def copy_engines():
    """Движки студии (мультики, 3D, голоса, музыка) — из поставки в рабочую папку склада; Blender прописываем движку 3D."""
    TOOLS.mkdir(parents=True, exist_ok=True)
    for n in ("toon", "live", "picture", "film3d", "blend3d", "sound", "tts", "livevoice", "stress", "ear", "prosody", "stream", "look"):
        try:
            src, dst = (BASE / "tools" / "g3" / f"{n}.src").read_text(encoding="utf-8"), TOOLS / f"{n}.py"
            if not dst.exists() or dst.read_text(encoding="utf-8") != src:
                dst.write_text(src, encoding="utf-8")
        except OSError as e:
            log(f"движок {n} не скопирован: {e}")
    b = blender_exe()
    if b:
        py = b.parent / "py" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        c = {"exe": str(py if b.suffix in (".cmd", ".sh") and py.exists() else b)}
        if rj(TOOLS / "blender.json") != c:
            wj(TOOLS / "blender.json", c)


PIP = ["pillow", "numpy", "moviepy", "requests", "edge-tts", "faster-whisper", "skia-python", "yt-dlp"]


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


def ensure_tools():
    """Помощники склада и Python студии (ставится один раз в фоне: ~300 МБ)."""
    TOOLS.mkdir(parents=True, exist_ok=True)
    for name, code in (("transcribe.py", TRANSCRIBE_PY), ("runner.py", RUNNER_PY),
                       ("blender_gpu.py", BLENDER_GPU_PY)):
        f = TOOLS / name
        if not f.exists() or f.read_text(encoding="utf-8") != code:
            f.write_text(code, encoding="utf-8")
    copy_engines()
    if STATE["setup"].startswith("⏳"):
        return
    if studio_py().exists():                  # чего не хватает старой установке — доставит sklad.auto()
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
        "name": "Мультстудия", "emoji": "🎨", "icon": "🎨", "about": "Свои мультики в любом стиле — рисованный, аниме, комикс, реалистичный 3D, кубический мир: стиль выберешь ниже, а отдельному ролику можно дать другой",
        "goal": "Короткие мультики с постоянными персонажами.",
        "format": "9:16", "duration": "40–70 секунд", "auto_per_day": 1,
        "stages": [
            st("idea", "Генератор идей", "Идейщик", "💡", "Придумай 5 идей серии в духе цеха (учти, что уже выходило — список в истории цеха), выбери лучшую по силе крючка в первые 2 секунды и пиши её в idea.md: название, логлайн, крючок, поворот, концовка/панчлайн."),
            st("script", "Сценарий", "Сценарист", "✍", "По idea.md напиши script.md: сцены по 3–8 сек, для каждой — место, действие, реплики с именем персонажа и эмоцией, звуки. Плюс voice.json: [{\"who\":…, \"text\":…, \"emotion\":…}] в порядке звучания."),
            st("art", "Персонажи и сцены", "Художник", "🖌", "Постоянных персонажей бери из «Библии цеха» (новых — придумай и опиши в bible_update.md вместе с их JSON). Собери movie.json: персонажи, сцены, фоны, свет, свои предметы. Посмотри лист персонажей и раскадровку, исправь слабое."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь voice.json через tts.py со склада: у каждого персонажа свой голос — если владелец выбрал голоса (блок «Голоса цеха»), только их. Эмоцию передавай текстом и скоростью, тон сдвигай не больше ±4Hz, без эхо и фильтров. Файлы voice/NN_кто.mp3, затем timeline.json с длительностями (ffprobe)."),
            st("anim", "Анимация и монтаж", "Аниматор", "🎬", "Поставь мультик по script.md и timeline.json: игра персонажей, смена планов, эффекты и звуки, субтитры, музыка. Посмотри раскадровку, исправь слабые места, отрендери final.mp4 (1080x1920, 30 fps) и cover.jpg, проверь готовое видео.", approve=True),
            dict(PUBLISH),
        ]},
    "facts": {
        "name": "Факты и истории с диктором", "emoji": "📚", "icon": "📚", "about": "Познавательные ролики: цех сам находит тему, пишет текст, подбирает бесплатные видео со стоков и озвучивает",
        "goal": "Познавательные короткие ролики с закадровым голосом на стоковых видео.",
        "format": "9:16", "duration": "30–60 секунд", "auto_per_day": 2, "inputs": {"links": False, "watch": False},
        "stages": [
            st("idea", "Тема и крючок", "Исследователь", "🔎", "Найди в интернете свежую цепляющую тему в нише цеха, проверь факты (2 источника), запиши topic.md: тема, крючок, 5–7 фактов с источниками."),
            st("script", "Сценарий", "Сценарист", "✍", "script.md: текст для озвучки 90–150 слов, первая фраза — крючок, короткие предложения; для каждой фразы — ключевые слова для поиска кадров (англ.)."),
            st("footage", "Подбор кадров", "Монтажёр-подборщик", "🗂", "Скачай со стока Pixabay по 1–2 вертикальных/подходящих видео на фразу в footage/, список в footage.json."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь script.md через tts.py со склада (голос — из «Голоса цеха», если выбран; иначе студийный st_7 или st_6, а если их нет — en-US-AndrewMultilingualNeural), voice.mp3; распознай тайминги слов (transcribe) для субтитров."),
            st("edit", "Монтаж", "Монтажёр", "🎬", "Собери final.mp4 1080x1920: кадры под фразы, субтитры по словам крупно, озвучка, тихая музыка без авторских прав (или без музыки), cover.jpg.", approve=True),
            dict(PUBLISH),
        ]},
    "inbox": {
        "name": "Мои материалы", "emoji": "📥", "icon": "📥", "about": "Загружаешь СВОИ видео и фото с ПК и пишешь, что сделать: смонтировать, обрезать, добавить субтитры, перевести",
        "goal": "Обработка видео владельца по его указаниям: нарезка, субтитры, перевод, озвучка, трейлеры.",
        "format": "9:16", "duration": "как скажет владелец", "auto_per_day": 0, "ideas_mode": "mine", "inputs": {"links": False, "watch": False},
        "stages": [
            st("plan", "Разбор задания", "Продюсер", "🧭", "Посмотри файлы в input/ (ffprobe, при необходимости распознай речь) и задание владельца. Запиши plan.md: что именно сделаешь, сколько роликов получится, какие инструменты."),
            st("make", "Обработка", "Монтажёр", "🎬", "Сделай по plan.md. Если роликов несколько — final.mp4, final_2.mp4, … Для каждого cover.jpg и publish.json (если роликов несколько — publish.json со списком).", approve=True),
            dict(PUBLISH),
        ]},
    "clips": {
        "name": "Нарезки длинных видео", "emoji": "✂", "icon": "✂", "about": "Трансляции Twitch, подкасты, выпуски YouTube: ссылка или слежка за каналом → лучшие моменты → вертикальные клипы с субтитрами",
        "goal": "Вертикальные клипы с субтитрами из длинных видео (подкасты, интервью, стримы), на которые есть права.",
        "format": "9:16", "duration": "20–60 секунд", "auto_per_day": 0, "ideas_mode": "off", "inputs": {"links": True, "watch": True},
        "stages": [
            st("get", "Скачивание и расшифровка", "Разведчик", "⬇", "Возьми ссылки из раздела «Ссылки на видео» в задании (одна или несколько). Каждое видео скачай (yt-dlp) в src_1.mp4, src_2.mp4, … и распознай речь с таймингами (transcribe) в subs_1.json, subs_2.json, …. Если ссылок в задании нет — ничего не выдумывай, остановись и попроси владельца прислать ссылку."),
            st("pick", "Поиск моментов", "Редактор", "🎯", "По каждому subs_N.json выбери 3 самых сильных законченных момента 20–60 сек (крючок в начале, панчлайн в конце), moments.json: [{src,start,end,title,hook}]."),
            st("cut", "Монтаж клипов", "Монтажёр", "🎬", "Нарежь моменты в 1080x1920 (лицо/центр в кадре, размытый фон если нужно), субтитры по словам крупно и не под кнопками приложений (нижние 18% кадра и правый край свободны), final.mp4, final_2.mp4, … + publish.json со списком. Знак чужого канала не ставь и не закрывай.", approve=True),
            dict(PUBLISH),
        ]},
    "promo": {
        "name": "Реклама товара или услуги", "emoji": "🛍", "icon": "🛍", "about": "Твои фото и пара слов о товаре → сценарий → голос → динамичный рекламный ролик",
        "goal": "Короткие рекламные ролики о товарах и услугах владельца: польза за секунды, честно, с призывом к действию.",
        "format": "9:16", "duration": "15–30 секунд", "auto_per_day": 0, "ideas_mode": "mine", "inputs": {"links": False, "watch": False},
        "stages": [
            st("brief", "Разбор товара", "Маркетолог", "🧭", "Открой фото и видео владельца в input/ и его задание. brief.md: что продаём, кому, главная выгода, 3 факта, цена и контакты — только если их дал владелец. Свойства, отзывы и скидки не выдумывай: чего не хватает, напиши отдельной строкой «уточнить у владельца»."),
            st("script", "Сценарий", "Сценарист", "✍", "script.md на 15–30 секунд: первые 2 секунды — проблема или вопрос покупателя, затем товар крупно, 2–3 выгоды по одной на план, призыв к действию. Для каждого плана: какое фото/видео из input/, надпись до 5 слов, фраза диктора."),
            st("voice", "Озвучка", "Диктор", "🎙", "Озвучь фразы через tts.py со склада (голос — из «Голоса цеха», если выбран): voice/NN.mp3, timeline.json с длительностями (ffprobe)."),
            st("edit", "Монтаж", "Монтажёр", "🎬", "Собери final.mp4 1080x1920 из материалов владельца: товар не искажай и не перерисовывай, плавные наезды и смена планов каждые 1–3 секунды, крупные надписи графикой (Remotion), голос, тихая музыка без авторских прав. Последний план — призыв и контакты. cover.jpg — товар крупно и главная выгода, publish.json.", approve=True),
            dict(PUBLISH),
        ]},
}


for _k, _m in {"cartoon": {},
               "facts": {"idea": "deep-research", "script": "short-video-distribution", "edit": "video-editing"},
               "clips": {"pick": "video-editing"}}.items():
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
    w = {"id": wid, "name": (i18n.to_uk(data.get("name") or "Новый цех") if i18n.ui_lang() == "uk" else data.get("name") or "Новый цех").strip()[:40], "emoji": (data.get("emoji") or "🏭")[:4],
         "kind": "pipeline", "goal": (data.get("goal") or "").strip()[:4000], "style": (data.get("style") or "").strip()[:3000],
         "format": fmt_clean(data.get("format")).replace("both", "9:16"), "both": fmt_clean(data.get("format")) == "both", "duration": data.get("duration") or "",
         "lang": (data.get("lang") or i18n.ui_lang()).strip()[:20], "auto_per_day": int(data.get("auto_per_day") or 0),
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
    ws_update(wid, {k: data[k] for k in ("ideas_mode", "hero", "style_preset", "ai", "banners", "auto_wide", "duration_wide", "payout", "cuts", "tools", "tools_off", "tool_notes", "sources", "live", "ex", "look") if data.get(k) is not None})
    if (data.get("hero") or {}).get("img"):              # картинка героя от владельца — образец для эскиза
        hero_upload(wid, data["hero"]["img"])
    w = ws_get(wid)
    if hero_of(w)["on"]:
        threading.Thread(target=hero_sketch, args=(wid,), daemon=True).start()
    log(f"создан цех «{w['name']}» ({wid}), этапов {len(clean)}")
    import sklad
    if O.get("soc_prepare"):
        O["soc_prepare"](w)
    sklad.for_shop(w)                                    # чего не хватает цеху — ставится сразу, пока владелец настраивает
    return w


def ws_update(wid: str, patch: dict) -> str:
    w = ws_get(wid)
    if not w:
        return "Нет такого цеха"
    import sklad
    had, was_ = sklad.needs(w), json.loads(json.dumps({k: w.get(k) for k in ("goal", "style", "stages")} | {"bible": bible(wid)}))
    for k in ("name", "emoji", "goal", "style", "duration", "duration_wide", "lang", "color"):
        if k in patch:
            w[k] = str(patch[k])[:4000]
    if patch.get("format"):
        f, was = fmt_clean(patch["format"]), fmt(w)
        w["both"], w["format"] = f == "both", "9:16" if f == "both" else f
        if w["format"] != was:                         # начатые и готовые ролики остаются в том формате, в каком их делали
            for it in items(wid):
                if not it.get("format") and (it.get("stage") or it.get("status") not in ("queued", "paused")):
                    it["format"] = was
                    wj(item_dir(wid, it["id"]) / "item.json", it)
    for k in ("auto_per_day", "auto_wide", "backlog"):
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
            elif who and re.fullmatch(r"st_[0-9]|(cb_)?[a-z]{2}-[A-Z]{2}-\w+Neural|el_[A-Za-z0-9]{10,40}|oa_[a-z]{2,12}|gm_[A-Za-z]{2,20}|qw_[a-z0-9]{2,20}", str(x.get("voice", ""))):
                vs[who] = {"voice": x["voice"], "rate": re.sub(r"[^\d+\-%]", "", str(x.get("rate") or "+0%"))[:5] or "+0%"}
                if x["voice"].startswith("cb_"):      # образец тембра для Chatterbox храним в цехе (проба может смениться)
                    src = vt_dir(w["id"]) / f"{x['voice'][3:]}.mp3"
                    if src.exists():
                        (ws_dir(w["id"]) / "voices").mkdir(exist_ok=True)
                        shutil.copy2(src, ws_dir(w["id"]) / "voices" / f"{x['voice'][3:]}.mp3")
    if "ai" in patch:                                  # свой ИИ и модель для этого цеха ("" — как в офисе)
        w["ai"] = ai_clean(patch["ai"])
    if patch.get("style_preset") in STYLE_IDS:
        if (w.get("hero") or {}).get("status") == "approved" and not w["hero"].get("style"):
            w["hero"]["style"] = style_preset_of(w)["id"]      # герой нарисован в прежнем стиле — запоминаем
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
        for k in ("tiktok", "youtube", "instagram", "facebook", "auto", "ahead"):
            if k in patch["publish"]:
                p[k] = bool(patch["publish"][k])
        if isinstance(patch["publish"].get("only"), dict):     # соцсеть только для вертикальных или только для горизонтальных
            for k, v in patch["publish"]["only"].items():
                if k in NET_NAME:
                    p.setdefault("only", {})[k] = v if v in ("tall", "wide") else ""
        if "instagram_agent" in patch["publish"]:
            p["instagram_agent"] = re.sub(r"[^\w\-]", "", str(patch["publish"]["instagram_agent"]))[:40]   # "self" — свой аккаунт цеха
        if "hashtags" in patch["publish"]:
            p["hashtags"] = str(patch["publish"]["hashtags"])[:500]
        if "must" in patch["publish"]:                # строка, которая обязана быть в каждом описании
            p["must"] = re.sub(r"[ \t]+", " ", str(patch["publish"]["must"] or "")).strip()[:200]
        for k in ("times", "times_wide"):             # times_wide — для горизонтальных, когда цех делает оба формата; пусто — как у вертикальных
            if k not in patch["publish"]:
                continue
            t = patch["publish"][k] or []
            t = t if isinstance(t, list) else re.split(r"[,\s]+", str(t))
            p[k] = sorted({x.zfill(5) for x in map(str, t) if re.fullmatch(r"\d{1,2}:\d{2}", x)})
            if p[k] and "window" not in patch["publish"]:
                p.pop("window", None)                     # назвали точное время — промежуток больше не действует
        if "window" in patch["publish"]:              # «с … до …»: лучшее время внутри офис выбирает сам
            import besttime
            p["window"] = besttime.clean(patch["publish"]["window"])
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
    if gone := _replaced(was_, {**w, "bible": str(patch.get("bible", was_["bible"]))})[0]:                 # правило поменяли — выводы ИИ по старому правилу больше не учат («старше 5 дней не нарезать»)
        ls = lessons(wid).splitlines()
        keep = [x for x in ls if not _nums(x) & gone or re.match(r"- \d\d\.\d\d Владелец \(", x)]
        if len(keep) < len(ls):
            (ws_dir(wid) / "lessons.md").write_text("\n".join(keep) + "\n", encoding="utf-8")
    if isinstance(patch.get("banners"), list):         # баннеры и вставки: правила меняются, загруженные файлы остаются за ними
        import adbanner as banners
        w["banners"] = banners.clean(patch["banners"], w.get("banners"))
        banners.drop_unused(w)
    if "bible" in patch:
        (ws_dir(wid) / "bible.md").write_text(str(patch["bible"])[:20000], encoding="utf-8")
    if "payout" in patch:                             # условия выплат за просмотры — офис следит за ними сам
        import payouts
        w["payout"] = payouts.clean(patch["payout"])
    if isinstance(patch.get("cuts"), dict):           # несколько роликов с одного стрима и список нарезанных стримов
        import cuts
        w["cuts"] = cuts.clean(patch["cuts"])
    if isinstance(patch.get("tools"), list):
        w["tools"] = [str(t) for t in patch["tools"] if re.fullmatch(r"\w{2,30}|skill:[\w\-]{2,60}", str(t))][:20]
        w["tool_notes"] = {k: v for k, v in (w.get("tool_notes") or {}).items() if k in w["tools"]}
    if isinstance(patch.get("tool_notes"), dict):     # пожелания владельца к подключённым инструментам
        w["tool_notes"] = {str(k): str(v)[:400] for k, v in patch["tool_notes"].items() if k in (w.get("tools") or []) and str(v).strip()}
    if isinstance(patch.get("tools_off"), list):      # этим цех не пользуется
        w["tools_off"] = [str(t) for t in patch["tools_off"] if re.fullmatch(r"\w{2,30}", str(t)) and t not in (w.get("tools") or [])][:40]
    if isinstance(patch.get("sources"), list):        # каналы, названные в описании: следим сразу, проверка — в фоне
        import streams
        streams.put(w, patch["sources"])
    if isinstance(patch.get("live"), bool):           # резать прямо во время эфира
        for c in w.get("watch") or []:
            c["air"] = patch["live"]
    ws_save(w)
    if patch.get("ex"):                               # образец владельца: кадры и разбор остаются в цехе
        import examples
        examples.attach(w, str(patch["ex"]), str(patch.get("look") or ""))
    if any(patch.get(k) for k in ("stages", "style_preset", "tools", "sources")):
        sklad.for_shop(w, had)                        # правка добавила цеху новое умение — ставим только его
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
    drop = [i for i, l in enumerate(lines) if "Владелец (" not in l][:max(0, len(lines) - 40)]      # слова владельца выводами сотрудников не вытесняем
    f.write_text("\n".join([l for i, l in enumerate(lines) if i not in drop][-60:]) + "\n", encoding="utf-8")


def lessons_text(wid: str) -> str:
    """Уроки для задания: сначала все замечания владельца, потом свежие выводы сотрудников без повторов.
    Раньше брали последние 3000 знаков, и десятки одинаковых выводов вытесняли слова владельца."""
    lines = [l for l in lessons(wid).splitlines() if l.strip()]
    own = [l for l in lines if "Владелец (" in l][-12:]
    got, seen = [], []
    for l in reversed([l for l in lines if "Владелец (" not in l]):
        ws = {x[:5] for x in re.findall(r"[а-яёa-zіїєґ]{4,}", re.sub(r"^- [\d.]+ (\[[^\]]*\])?", "", l).lower())}
        if any(len(ws & x) > .5 * min(len(ws), len(x) or 1) for x in seen):
            continue
        seen.append(ws)
        got.append(l)
        if len(got) >= 12:
            break
    return ("Замечания владельца (главное):\n" + "\n".join(own) + "\n" if own else "") + ("Выводы сотрудников:\n" + "\n".join(reversed(got)) if got else "")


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


def files_in(d: Path) -> list[dict]:
    """Файлы ролика. Рендер в это время пишет, переименовывает и удаляет кадры: файл пропал между «вижу» и «сколько весит» —
    просто пропускаем его. Path.rglob на таком месте роняет весь список."""
    out, top = [], str(d)
    for root, dirs, fs in os.walk(top):
        rel = os.path.relpath(root, top).replace("\\", "/")
        rel = "" if rel == "." else rel + "/"
        dirs[:] = [x for x in dirs if x not in (".job", "node_modules")] if rel.count("/") < 3 else []
        for n in fs:
            try:
                st = os.stat(os.path.join(root, n))
            except OSError:
                continue
            out.append({"f": rel + n, "size": st.st_size, "t": st.st_mtime})
    return sorted(out, key=lambda x: x["f"].split("/"))


def files_of(wid: str, iid: str) -> list[dict]:
    return files_cut([x for x in files_in(item_dir(wid, iid)) if x["f"].rsplit("/", 1)[-1] != "item.json"], 3000)


def files_cut(fl: list[dict], n: int) -> list[dict]:
    """Не больше n файлов. У объёмного ролика тысячи кадров: обрезаем кадры в подпапках, а не готовое видео, тексты и звук."""
    if len(fl) <= n:
        return fl
    def weight(x):
        f = x["f"].lower()
        return 0 if "/" not in f and not re.search(r"\d{3,}\.(png|jpe?g|webp)$", f) else 1 if f.endswith((".mp4", ".webm", ".mov")) else 2 if f.endswith((".mp3", ".wav", ".m4a", ".md")) else 3
    keep = {x["f"] for x in sorted(fl, key=weight)[:n]}
    return [x for x in fl if x["f"] in keep]


def finals(wid: str, iid: str) -> list[Path]:
    d = item_dir(wid, iid)
    fs = sorted(d.glob("final*.mp4"), key=lambda p: (len(p.stem), p.stem))
    return fs


# ======================================================================= главный герой цеха и идеи роликов
IDEAS_MODES = ("auto", "approve", "mine", "off")      # цех придумывает сам · цех предлагает — владелец одобряет · только идеи владельца · идеи не нужны (нарезки, обработка)
HERO_EXT = (".png", ".jpg", ".jpeg", ".webp")


def hero_dir(wid: str, sid: str = "") -> Path:
    """Папка героя; sid — его версия под другой стиль рисовки."""
    return ws_dir(wid) / "hero" / f"style_{sid}" if sid in STYLE_IDS else ws_dir(wid) / "hero"


def hero_of(w: dict) -> dict:
    return dict({"on": False, "name": "", "desc": "", "status": "none", "note": "", "busy": False}, **(w.get("hero") or {}))


def hero_files(wid: str, sid: str = "") -> list[str]:
    d = hero_dir(wid, sid)
    return sorted(p.name for p in d.iterdir() if p.suffix.lower() in HERO_EXT) if d.exists() else []


def hero_set(wid: str, sid: str = "", **kw):
    with LOCK:
        w = ws_get(wid)
        if w and sid:
            h = hero_of(w)
            looks = h.setdefault("looks", {})
            looks[sid] = {"status": "none", "note": "", "busy": False, **looks.get(sid, {}), **kw}
            w["hero"] = h
            ws_save(w)
        elif w:
            w["hero"] = dict(hero_of(w), **kw)
            ws_save(w)


def hero_main_style(w: dict) -> str:
    """В каком стиле нарисован основной герой цеха."""
    return hero_of(w).get("style") or w.get("style_preset") or default_style(w)


def hero_look(w: dict) -> str:
    """Версия героя под стиль ролика: её id или '' — основной герой."""
    sid = style_preset_of(w)["id"]
    return sid if sid != hero_main_style(w) and (hero_of(w).get("looks") or {}).get(sid, {}).get("status") == "approved" else ""


def hero_state(w: dict) -> dict:
    """Герой со всеми версиями — для экранов офиса и телефона."""
    h = dict(hero_of(w), files=hero_files(w["id"]), style=hero_main_style(w))
    h["looks"] = {k: dict(v, files=hero_files(w["id"], k)) for k, v in (h.get("looks") or {}).items() if k in STYLE_IDS}
    return h


def hero_redraw(wid: str, sids: list[str], comment: str = "") -> str:
    """Перерисовать того же героя под другие стили — по очереди, каждый на одобрение."""
    w = ws_get(wid)
    if not w:
        return "Нет такого цеха"
    looks = hero_of(w).get("looks") or {}
    sids = [s for s in dict.fromkeys(sids) if s in STYLE_IDS and s != hero_main_style(w) and not looks.get(s, {}).get("busy")][:8]
    if not sids:
        return "Выбери другой стиль — в этом герой уже есть или рисуется прямо сейчас"
    if not hero_of(w)["desc"] and not hero_files(wid):
        return "Сначала опиши героя или нарисуй основной эскиз"
    for s in sids:
        hero_set(wid, s, busy=True, status="drawing", note="")

    def go():
        for s in sids:
            hero_sketch(wid, comment, s)
    threading.Thread(target=go, daemon=True).start()
    return f"Художник рисует героя в стиле «{style_name(sids[0])}»" + (f" и ещё в {len(sids) - 1} — по очереди, каждый пришлю на одобрение" if len(sids) > 1 else " — пришлю на одобрение")


def hero_look_del(wid: str, sid: str) -> str:
    if sid not in STYLE_IDS:
        return "Нет такой версии"
    with LOCK:
        w = ws_get(wid)
        h = hero_of(w or {})
        if not w or sid not in (h.get("looks") or {}):
            return "Нет такой версии"
        if h["looks"][sid].get("busy"):
            return "Художник ещё рисует — подожди пару минут"
        h["looks"].pop(sid)
        w["hero"] = h
        ws_save(w)
    shutil.rmtree(hero_dir(wid, sid), ignore_errors=True)
    return "Версия героя убрана"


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
    it_ = item_get(wid, iid) or {}
    hero_set(wid, on=True, status="approved", note="", style=style_preset_of(ws_for(w, it_))["id"], name=(name or h["name"] or prefix.capitalize())[:80],
             desc=(desc or h["desc"])[:2000])
    log(f"{w['name']}: главный персонаж закреплён — {src.name} (+{n} поз)")
    return f"Главный персонаж закреплён: {n} картинок. Дальше все ролики цеха — с ним"


def _is3d(w: dict) -> bool:
    if is_real(w):                                    # героя собирает film3d.py, модель руками не нужна
        return False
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
    if is_live(w):
        run = f'"{studio_py()}" "{TOOLS / "picture.py"}"'; look = style_preset_of(w).get("look", "").replace('"', "")
        have = [cast_look(w) / f"style_{i}.png" for i in (1, 2)]; got = all(f.exists() for f in have)
        return f"""Героя рисует ИИ-художник командой picture.py (не Pillow, не SVG, не Blender). Описания — по-английски, без чужих персонажей, брендов и имён художников.
{f'- образцы манеры цеха уже есть: --ref "{have[0]}" --ref "{have[1]}";' if got else f'- сначала два образца манеры: {run} style --what "…" --out style_1.png --look "{look}" и второй, другой натюрморт — style_2.png;'}
- лист героя: {run} sheet --who "подробное описание" --out hero_sheet.png {'' if got else '--ref style_1.png --ref style_2.png '}--look "{look}" (образцы от владельца, если есть, — тоже в --ref; зверушка, робот или предмет — добавь --creature: рот нарисует движок);
- ОТКРОЙ лист и сравни с описанием и образцами: три вида одного героя, ничего не обрезано, нет текста. Не так — {run} fix hero_sheet.png --what "одна правка";
- hero_main.png 800×800 — вырежи из листа вид анфас, крупно голова и плечи (Pillow, только обрезка);
- команде ставь таймаут 600000 мс, картинка рисуется 1–3 минуты;"""
    if is_toon(w) or is_real(w):
        run = f'"{studio_py()}" "{TOOLS / ("film3d.py" if is_real(w) and blender_exe() else "toon.py")}"'
        return f"""Героя рисует встроенный движок (не Pillow, не SVG и не свой скрипт Blender). Сначала прочитай: {run} docs
- movie.json: "style":"{style_preset_of(w).get('film') or style_preset_of(w).get('toon', 'classic')}", "subs": false, в chars — один герой: подбери вид, причёску, одежду, цвета и аксессуары под описание и образцы
  (чего нет в движке — добавь сам, как описано в docs, и впиши имя в acc); одна сцена с фоном "gradient" и этим героем;
- {run} chars movie.json --out hero_sheet.png — герой с разными эмоциями и позами; ОТКРОЙ, сравни с описанием, поправь;
- {run} still movie.json --t 1 --out hero_main.png — герой крупно (shots: medium);
- в hero.md обязательно вставь JSON героя из chars целиком — по нему он будет одинаковым во всех роликах;"""
    return """Сделай в текущей папке кодом (Python + Pillow или cairo — так, как цех рисует мультики):
- hero_sheet.png 1600×900 — герой в полный рост: спокойная поза, радость, испуг, злость; одинаковые формы, цвета, одежда;
- hero_main.png 800×800 — герой крупно, спокойная поза, прозрачный или однотонный фон;"""


def hero_sketch(wid: str, comment: str = "", sid: str = ""):
    """Художник рисует эскиз главного героя на одобрение: лист с позами и эмоциями в hero/ (sid — версия под другой стиль)."""
    w = ws_get(wid)
    if not w:
        return
    h = hero_of(w)
    if sid:
        w = dict(w, style_preset=sid)
        hero_set(wid, sid, busy=True, status="drawing", note="")
    else:
        hero_set(wid, busy=True, status="drawing", note="", style=style_preset_of(w)["id"])
    d, d0 = hero_dir(wid, sid), hero_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    own = [f for f in hero_files(wid) if f.startswith("ref_") or sid]
    refs = "\n".join(f"- {d0 / f}" for f in own[:12]) or "- нет, рисуй по описанию"
    if sid:
        refs += f"""\nЭто УЖЕ СУЩЕСТВУЮЩИЙ герой цеха: перерисуй ЕГО ЖЕ в стиле «{style_preset_of(w)['name']}». Сохрани всё, по чему его узнают: вид, пропорции силуэта, причёску или
окрас, цвета, одежду, аксессуары, характер — меняется только техника рисовки. Прежние файлы в папке {d0} не трогай, результат сохраняй в текущую папку.""" + (
            f"\nОписание и JSON героя в прежнем стиле: {d0 / 'hero.md'}" if (d0 / "hero.md").exists() else "")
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
        if is_live(w):                                    # picture.py читает, чем рисовать, из окружения
            import ai_team
            os.environ.update(ai_team.paint_env())
        O["_claude"](prompt, ["Bash", "Read", "Write", "Edit"], d, 2400 if is_live(w) else 900, light=False)
        if is_live(w):
            for i in (1, 2):
                if (d / f"style_{i}.png").exists() and not (cast_look(w) / f"style_{i}.png").exists():
                    cast_look(w).mkdir(parents=True, exist_ok=True); shutil.copy2(d / f"style_{i}.png", cast_look(w) / f"style_{i}.png")
        ok = (d / "hero_main.png").exists() or (d / "hero_sheet.png").exists()
        hero_set(wid, sid, busy=False, status="review" if ok else "none",
                 note="" if ok else "Художник не сохранил эскиз — нажми «Нарисовать» ещё раз")
        if ok:
            log(f"{w['name']}: эскиз главного персонажа готов — нужна твоя проверка")
            try:
                O["notify_hero"](w)
            except Exception:
                pass
    except Exception as e:
        hero_set(wid, sid, busy=False, status="none", note=f"не получилось: {str(e)[:200]}")


def hero_approve(wid: str, sid: str = "") -> str:
    if sid in STYLE_IDS:
        md = hero_dir(wid, sid) / "hero.md"
        hero_set(wid, sid, status="approved", note="", desc=md.read_text(encoding="utf-8")[:2500] if md.exists() else "")
        return f"Готово: ролики в стиле «{style_name(sid)}» пойдут с этой версией героя"
    d = hero_dir(wid)
    md = d / "hero.md"
    if md.exists():
        hero_set(wid, desc=md.read_text(encoding="utf-8")[:2000])
    hero_set(wid, status="approved", note="")
    return "Главный персонаж утверждён — все новые ролики будут с ним"


def hero_prompt(w: dict) -> str:
    name, spec = hero_toon(w)
    return _hero_prompt(w) + (f"""
Для движка toon.py герой уже собран. В movie.json поставь chars["{name}"] один в один так (меняются только voice и tone):
{json.dumps(spec, ensure_ascii=False)}
Сам кепку, наушники, причёску и одежду героя не подбирай и не рисуй в ext.py. Нужен он же в другой одежде — заведи второго персонажа с другим именем и той же основой.
""" if name else "")


def _hero_prompt(w: dict) -> str:
    h = hero_of(w)
    if not h["on"]:
        return ""
    sid = hero_look(w)
    if sid:
        h = dict(h, desc=h["looks"][sid].get("desc") or h["desc"])
    hd, now_ = hero_dir(w["id"], sid), style_preset_of(w)["id"]
    files = hero_files(w["id"], sid)
    imgs = "\n".join(f"- {hd / f}" for f in files) or "- картинок пока нет"
    if h["status"] == "approved" and not sid and now_ != hero_main_style(w) and style_engine(w) != "2d":
        return f"""
# Главный персонаж цеха — утверждён владельцем, но в другом стиле («{style_name(hero_main_style(w))}»)
Имя: {h['name'] or '—'}
Описание: {h['desc'] or '—'}
Образцы (открой): {imgs}
Этот ролик — в стиле «{style_preset_of(w)['name']}»: нарисуй ТОГО ЖЕ героя в этом стиле. Вид, силуэт, причёска или окрас, цвета, одежда и аксессуары прежние — меняется только техника.
"""
    if h["status"] == "approved" or sid:
        return f"""
# Главный персонаж цеха — УТВЕРЖДЁН ВЛАДЕЛЬЦЕМ, внешность менять НЕЛЬЗЯ
Имя: {h['name'] or '—'}
Описание: {h['desc'] or '—'}
Образцы (открой перед работой и рисуй героя ровно таким — те же формы, цвета, одежда, причёска):
{imgs}
Он — главный герой каждого ролика. Нужна новая поза или эмоция — дорисуй её в том же стиле, сохранив узнаваемость.
Готовые картинки героя можно копировать в art/ ролика и использовать как есть.
{('3D-модель героя: ' + str(hd / 'hero.blend') + ' — в Blender только append (Object/Collection), не моделируй заново.') if (hd / 'hero.blend').exists() else ''}
"""
    return f"""
# Главный персонаж цеха — ещё не утверждён владельцем
Владелец хочет постоянного героя: {h['name'] or ''} — {h['desc'] or 'описание не задано'}. Образцы: {imgs}
"""


# ======================================================================= язык роликов
def lang_code(w: dict) -> str:
    v = str(w.get("lang") or "").strip().lower()
    return "ru" if not v or v.startswith(("ru", "рус", "рос")) else "uk" if v.startswith(("uk", "ua", "укр")) else v


def lang_prompt(w: dict) -> str:
    """Язык всего, что увидит и услышит зритель. Инструкции этапов написаны по-русски, поэтому другой язык называем прямо."""
    v = lang_code(w)
    if v == "ru":
        return ""
    name = {"uk": "украинский (українська)", "en": "английский", "pl": "польский", "de": "немецкий", "es": "испанский"}.get(v, v)
    return f"""
# ЯЗЫК РОЛИКОВ — {name.upper()}. Это важнее примеров на русском в инструкциях.
Всё, что видит и слышит зритель, — только на этом языке: реплики и текст диктора, надписи в кадре, субтитры, текст обложки, название, описание, хэштеги, идеи.
Пиши сразу на нём, как носитель, а не переводом с русского.""" + ("""
Живой современный украинский: без русизмов и суржика, правильные кличні відмінки (Миколо, друже), буквы і ї є ґ и апостроф на месте. Ни одного русского слова в кадре и в озвучке.
Голоса: студийные st_0…st_9 говорят по-украински; Microsoft — uk-UA-OstapNeural (мужской), uk-UA-PolinaNeural (женский). Русские голоса ru-RU-… и Chatterbox (cb_) для украинского не бери.
Команды: tts.py — добавь --lang uk (в movie.json — "lang": "uk"), transcribe.py — --lang uk. Проверь, что шрифт надписей содержит і ї є ґ.""" if v == "uk" else f"""
Команды: tts.py и transcribe.py — добавь --lang {v[:2]} (в movie.json — "lang": "{v[:2]}"); голос бери многоязычный (…MultilingualNeural) или студийный st_N.""") + "\n"


# ======================================================================= голоса цеха (подбор на слух)
VOICE_CANDIDATES = [
    ("ru-RU-DmitryNeural", "Дмитрий — мужской, русский"), ("ru-RU-SvetlanaNeural", "Светлана — женский, русский"),
    ("ru-RU-DariyaNeural", "Дарья — женский, русский"),
    ("uk-UA-OstapNeural", "Остап — мужской, украинский"), ("uk-UA-PolinaNeural", "Полина — женский, украинский"),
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
    return "Образец убран — цех работает в своём стиле"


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
        try:
            src.unlink()                      # исходник не храним — кадров и руководства достаточно
        except OSError:
            pass
        style_ref_read(wid)
    except Exception as e:
        wj(d / "state.json", {"busy": False, "msg": f"⚠️ {str(e)[:200]}"})


def style_ref_read(wid: str):
    """Кадры образца → style.md: для мультиков — отрисовка и анимация, для остальных цехов — монтаж и подача."""
    d = style_dir(wid)
    try:
        frames = sorted(d.glob("ref_*.jpg"))
        if not frames:
            wj(d / "state.json", {"busy": False, "msg": "⚠️ не получилось взять кадры из файла"})
            return
        w = ws_get(wid)
        lst = "\n".join(f"- {f}" for f in frames)
        import examples
        prompt = f"""Ты — режиссёр монтажа. Владелец цеха «{w['name']}» прислал ОБРАЗЕЦ: так должны выглядеть ролики цеха. Открой и внимательно рассмотри все кадры:
{lst}
Цель цеха: {w.get('goal') or '—'}
Напиши в {d / 'style.md'} {i18n.answer()} руководство для монтажёра — конкретно и измеримо, в долях кадра, без общих слов:
1. Раскладка: что где стоит (лицо, действие, фон), какую долю высоты занимает, рамки, размытый фон.
2. Заголовок и подписи: есть ли, где, размер, цвет букв и подложки HEX, регистр.
3. Субтитры: место по высоте, сколько слов сразу, размер, цвет обычных и выделенных слов, обводка, регистр.
4. Крупность, темп и смена планов, наезды, эффекты — если это видно по кадрам.
5. Если цех режет трансляции через stream.py — готовые ключи команды vert, повторяющие образец: --cam-at top|bottom, --cam-h 0.36, --title "…" --title-bg FF3B30 --title-color FFFFFF, --sub-y 0.67, --sub-size 78, --sub-color FFE500, --sub-words 3, --sub-case upper|asis.
6. Чек-лист из 6–8 пунктов, по которому монтажёр сравнит свой кадр с образцом.
Чего на кадрах не видно — не придумывай. {examples.COPY}
Ответь одной строкой: подача в двух словах.""" if not _is_cartoon(w) else f"""Ты — арт-директор анимационной студии. Владелец цеха «{w['name']}» прислал ЭТАЛОН качества:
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
4. Камера и монтаж: крупные планы, наезды, тряска, смена планов (как часто), композиция кадра.
5. Анимация: что двигается (моргание, рот, руки, голова), плавность, «отыгрыш» эмоций.
6. Эффекты: частицы (снег, искры, осколки), вспышки, переходы.
7. Озвучка (по манере кадров и жанру): живые эмоциональные голоса, паузы, интонации — как этого добиться нашими средствами.
8. Чек-лист «готово к одобрению» из 8–10 пунктов, по которому аниматор сравнивает свой кадр с эталоном.
Ответь одной строкой: стиль в двух словах."""
        O["_claude"](prompt, ["Read", "Write"], d, 900, light=False)
        ok = (d / "style.md").exists()
        wj(d / "state.json", {"busy": False, "msg": "✅ образец разобран — цех работает по нему" if ok else "⚠️ разбор не получился — загрузи ещё раз"})
        if ok:
            log(f"{w['name']}: образец разобран — {len(frames)} кадров, руководство style.md")
    except Exception as e:
        wj(d / "state.json", {"busy": False, "msg": f"⚠️ {str(e)[:200]}"})


def style_prompt(w: dict) -> str:
    d = style_dir(w["id"])
    g = d / "style.md"
    if not g.exists() or w.get("sample"):                 # у ролика свой образец — эталон цеха ему не указ
        return ""
    frames = sorted(d.glob("ref_*.jpg"))
    if not _is_cartoon(w):
        import examples
        return f"""
# ОБРАЗЕЦ ВЛАДЕЛЬЦА — ролики должны быть похожи на него раскладкой, субтитрами, заголовками и темпом
Перед монтажом открой кадры образца, после — поставь рядом свой кадр и сравни: {', '.join(str(f) for f in frames[:8])}
{examples.COPY}
{g.read_text(encoding='utf-8')[:6000]}
"""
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


GEMINI_VOICES = [("Puck", "Puck — мужской, задорный"), ("Charon", "Charon — мужской, рассказчик"), ("Fenrir", "Fenrir — мужской, напористый"), ("Algieba", "Algieba — мужской, мягкий"),
                 ("Kore", "Kore — женский, уверенный"), ("Leda", "Leda — женский, юный"), ("Aoede", "Aoede — женский, лёгкий"), ("Sulafat", "Sulafat — женский, тёплый")]


def gemini_voices() -> list[tuple[str, str]]:
    """Голоса Gemini: играют реплику по словесному указанию. Нужен ключ владельца (есть бесплатный лимит)."""
    return [(f"gm_{v}", f"{n} (Gemini)") for v, n in GEMINI_VOICES] if os.environ.get("GEMINI_TTS_KEY") else []


LIVE_VOICES = {"paren": "Парень — мужской, тёплый, с улыбкой", "klerk": "Клерк — мужской, сухой, усталый", "dyadya": "Дядя — мужской, низкий, добродушный", "ded": "Дед — мужской, ворчливый", "malchik": "Мальчик — детский, звонкий",
               "devushka": "Девушка — женский, мягкий", "mama": "Мама — женский, бойкий", "babushka": "Бабушка — женский, строгий, с хитрецой"}


def live_voices() -> list[tuple[str, str]]:
    """Живые голоса (Qwen3-TTS на видеокарте), если программа стоит на этом ПК: где она — в voices/live/home.txt."""
    d = TOOLS / "voices" / "live"
    try:
        home = Path((d / "home.txt").read_text(encoding="utf-8-sig").strip())
    except OSError:
        home = TOOLS / "tiny_voice"
    if not (home / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")).exists():
        return []
    return [(f"qw_{f.stem}", f"{LIVE_VOICES.get(f.stem, f.stem)} (живой, видеокарта)") for f in sorted(d.glob("*.wav")) if re.fullmatch(r"[a-z0-9]{2,20}", f.stem) and f.with_suffix(".txt").exists()]


def voice_candidates() -> list[tuple[str, str]]:
    st = [(f"st_{i}", f"{n} — {k}, {d} (студийный)") for i, (n, k, d) in enumerate((
        ("Алиса", "женский", "звонкая, бойкая"), ("Вика", "женский", "высокая, юная"), ("Соня", "женский", "мягкая, тёплая"), ("Лара", "женский", "яркая, уверенная"),
        ("Марта", "женский", "низкая, спокойная"), ("Лёва", "мужской", "лёгкий, молодой"), ("Борис", "мужской", "низкий, уверенный"), ("Глеб", "мужской", "ровный, дикторский"),
        ("Тимур", "мужской", "живой, разговорный"), ("Захар", "мужской", "бас, солидный")))]
    out = live_voices() + (st if (TOOLS / "voices" / "supertonic3" / "voice.bin").exists() else []) + list(VOICE_CANDIDATES)
    if tts_py().exists():                  # Chatterbox на видеокарте: тот же тембр, но живая эмоциональная подача
        out += [("cb_ru-RU-DmitryNeural", "Дмитрий — живой, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_en-US-BrianMultilingualNeural", "Брайан — живой, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_ru-RU-SvetlanaNeural", "Светлана — живая, с эмоциями (Chatterbox, видеокарта)"),
                ("cb_en-US-AvaMultilingualNeural", "Ава — живая, с эмоциями (Chatterbox, видеокарта)")]
    return out + eleven_voices() + gemini_voices() + openai_voices()


def vt_dir(wid: str) -> Path:
    return ws_dir(wid) / "voice_test"


def voice_test(wid: str, text: str):
    """Одна фраза — всеми голосами: владелец слушает и назначает голос каждому персонажу."""
    d = vt_dir(wid)
    d.mkdir(parents=True, exist_ok=True)
    for f in d.glob("*.mp3"):
        f.unlink()
    (d / "text.txt").write_text(text, encoding="utf-8")
    uk = bool(re.search(r"[іїєґ]", text, re.I))
    cands = [c for c in voice_candidates() if not (uk and c[0].startswith(("cb_", "ru-", "qw_")))]      # эти по-украински не говорят
    st = {"busy": True, "done": 0, "total": len(cands), "err": ""}
    wj(d / "state.json", st)
    for v, _ in cands:
        try:
            r = subprocess.run(voice_cmd(v, d / "text.txt", d / f"{v}.mp3", d), capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=600, creationflags=NOWIN)
            if r.returncode != 0:
                st["err"] = (r.stderr or "").strip().splitlines()[-1][:200] if r.stderr else "не получилось"
            elif "⚠" in (r.stdout or ""):          # сказано запасным голосом — на пробе это обман: пусть будет видно, что голос недоступен
                (d / f"{v}.mp3").unlink(missing_ok=True)
                st["err"] = "часть голосов сейчас недоступна (Microsoft не отвечает) — выбери студийный"
        except Exception as e:
            st["err"] = str(e)[:200]
        st["done"] += 1
        wj(d / "state.json", st)
    st["busy"] = False
    wj(d / "state.json", st)


def voice_cmd(v: str, text_file: Path, out: Path, ref_dir: Path, rate: str = "+0%", lang: str = "") -> list[str]:
    """Команда озвучки для голоса v: st_N — студийные без интернета, edge (ru-RU-…Neural), cb_<edge> — Chatterbox с тембром этого голоса, el_<id> — ElevenLabs, gm_<имя> — Gemini, oa_<voice> — OpenAI."""
    tts = str(TOOLS / "tts.py")
    more = ["--lang", lang] if lang else []
    if v.startswith("cb_"):
        ref = ref_dir / f"{v[3:]}.mp3"
        return [str(tts_py()), tts, "--engine", "chatterbox", "--ref", str(ref), "--emotion", "0.7", "--lang", lang or "ru",
                "--text-file", str(text_file), "--out", str(out)]
    if v.startswith("el_"):
        return [str(studio_py()), tts, "--engine", "eleven", "--voice", v[3:], "--text-file", str(text_file), "--out", str(out), *more]
    if v.startswith("gm_"):
        return [str(studio_py()), tts, "--engine", "gemini", "--voice", v[3:], "--text-file", str(text_file), "--out", str(out), *more]
    if v.startswith("oa_"):
        return [str(studio_py()), tts, "--engine", "openai", "--voice", v[3:], "--text-file", str(text_file), "--out", str(out)]
    return [str(studio_py()), tts, "--text-file", str(text_file), "--voice", v, "--rate", rate, "--out", str(out), *more]


def voice_test_state(wid: str) -> dict:
    d = vt_dir(wid)
    st = rj(d / "state.json", {}) or {}
    have = {f.stem for f in d.glob("*.mp3")} if d.exists() else set()
    st["voices"] = [{"id": v, "name": n, "ok": v in have} for v, n in voice_candidates()]
    st["eleven"] = bool(os.environ.get("ELEVENLABS_API_KEY"))
    st["openai"] = bool(os.environ.get("OPENAI_TTS_KEY"))
    st["gemini"] = bool(os.environ.get("GEMINI_TTS_KEY"))
    st["chatterbox"] = tts_py().exists()
    st["gpu"] = gpu_info().get("name", "")
    st["text"] = (d / "text.txt").read_text(encoding="utf-8") if (d / "text.txt").exists() else ""
    return st


VOICE_ACT = """Как получить живую речь:
- Главное слово фразы возьми в *звёздочки* в поле "say": «Ты опять съел *весь* сыр?». Одно слово на фразу; без звёздочек голос выберет его сам.
- Ударения и «ё» ставятся сами по смыслу. Редкое имя, фамилия или шуточное слово — поставь ударение плюсом перед гласной: «Кузьм+ич». Проверить: tts.py stress --text "…".
- Пиши, как говорят: фраза до 12 слов, одна мысль. Вопрос — с «?», нажим — «!», оборванная мысль — «…», перечисление — запятые: по знакам голос строит рисунок.
- Субтитры берут "text", голос — "say": в "text" звёздочек, плюсов и слов «как звучит» быть не должно.
- Озвученный дубль офис слушает сам и переговаривает, если слово пропало. Сверить вручную: ear.py check реплика.mp3 --text "…"."""


def voices_prompt(w: dict) -> str:
    vs = w.get("voices") or {}
    if not vs:
        return ""
    def cmd(x):
        v = x["voice"]
        c = voice_cmd(v, Path("реплика.txt"), Path("реплика.mp3"), ws_dir(w["id"]) / "voices", x.get("rate") or "+0%", "" if lang_code(w) == "ru" else lang_code(w)[:2])
        return " ".join(f'"{a}"' if (" " in a or "\\" in a) else a for a in c)
    lines = "\n".join(f"- {who}: {cmd(x)}" for who, x in vs.items())
    ids = ", ".join(f'"{who}": "{x["voice"]}"' for who, x in vs.items())
    return f"""
# Голоса цеха — ВЫБРАНЫ ВЛАДЕЛЬЦЕМ НА СЛУХ, используй ровно их
Мультик с movie.json: впиши голоса в chars.<имя>.voice ({ids}) и озвучь всё разом: "{studio_py()}" "{TOOLS / 'tts.py'}" movie movie.json --refs "{ws_dir(w['id']) / 'voices'}"
Отдельные реплики — готовые команды, меняй только файлы и --emotion:
{lines}
Студийные (st_) и мультики понимают --emotion именем: angry, happy, scared, sad, laugh, surprised, love, shy… Chatterbox (--engine chatterbox) — играет эмоции, --emotion 0.4 спокойно …
0.9 крик/истерика: подбирай под эмоцию реплики. Живые голоса (qw_) пишутся на видеокарте 10–25 минут на мультик: команда ответила «ЕЩЁ НЕ ГОТОВО» — это не ошибка, повтори её же
с таймаутом 600000 мс, она продолжит; голос не меняй, --tone и запятые вместо «!» им не нужны, дубль не понравился — добавь реплике "take": 2 в movie.json. ElevenLabs, Gemini и OpenAI играют эмоцию сами — передавай её тем же --emotion.
Если команда голоса упала (нет ключа, лимит, нет видеокарты) — озвучь эту реплику голосом st_6/st_1 или {'uk-UA-OstapNeural/PolinaNeural' if lang_code(w) == 'uk' else 'ru-RU-DmitryNeural/SvetlanaNeural'}
и напиши в отчёте, что случилось. Все команды сами чистят звук и выравнивают громкость. Мультяшный тембр — только --tone −4…+4 (или chars.<имя>.tone);
эхо и свои фильтры не добавляй — от этого голос звучит роботом. Эмоцию передавай текстом: восклицания, многоточия, короткие фразы.
{VOICE_ACT}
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


def idea_add(wid: str, title: str, pitch: str, by: str = "owner", status: str = "approved", style: str = "", format: str = "") -> dict:
    lst = ideas(wid)
    x = {"id": uuid.uuid4().hex[:8], "title": title.strip()[:120], "pitch": pitch.strip()[:1500], "by": by,
         "status": status, "created": now()}
    if style in STYLE_IDS:
        x["style_preset"] = style
    if format in FORMATS:
        x["format"] = format
    lst.append(x)
    ideas_save(wid, lst)
    return x


def idea_style(wid: str, xid: str, style: str) -> str:
    """Свой стиль рисовки для одной идеи; пусто — как в настройках цеха."""
    lst = ideas(wid)
    for x in lst:
        if x["id"] == xid:
            x.pop("style_preset", None)
            if style in STYLE_IDS:
                x["style_preset"] = style
            ideas_save(wid, lst)
            return f"Эта идея выйдет в стиле «{style_name(style)}»" if style in STYLE_IDS else "Стиль — как в настройках цеха"
    return "Идея не найдена"


def idea_format(wid: str, xid: str, f: str) -> str:
    """Формат для одной идеи; пусто — как решит цех."""
    lst = ideas(wid)
    for x in lst:
        if x["id"] == xid:
            x.pop("format", None)
            if f in FORMATS:
                x["format"] = f
            ideas_save(wid, lst)
            return f"Видео по этой идее будет {FORMATS[f][3]}" if f in FORMATS else "Формат — как в настройках цеха"
    return "Идея не найдена"


def idea_set(wid: str, xid: str, status: str, auto: bool = False, format: str = "") -> str:
    lst = ideas(wid)
    for x in lst:
        if x["id"] == xid:
            if status == "delete":
                lst.remove(x)
            elif status == "start":
                it = item_new(wid, f"{x['title']}\n{x.get('pitch','')}", "idea", x["title"])
                if x.get("style_preset") in STYLE_IDS:
                    it["style_preset"] = x["style_preset"]
                if (x.get("format") or format) in FORMATS:
                    it["format"] = x.get("format") or format
                if not auto:                          # владелец нажал сам — вперёд всей очереди
                    it["top"] = time.time()
                elif x.get("top"):                    # цех взял идею по очереди, а владелец ставил её первой
                    it["top"] = x["top"]
                item_save(wid, it)
                x.update(status="used", iid=it["id"])
            elif status in ("first", "first_off"):    # первой среди идей: цех возьмёт её следующей
                x.pop("top", None)
                if status == "first":
                    x.update(top=time.time(), status="approved")
            else:
                x["status"] = status
            ideas_save(wid, lst)
            if status == "first" and not any(int((ws_get(wid) or {}).get(k) or 0) for k in ("auto_per_day", "auto_wide")):
                return "Идея стоит первой, но цех сам ролики не начинает (в настройках 0 в день). Чтобы снять её, нажми «Снять первым»"
            return {"approved": "Идея одобрена — цех возьмёт её в работу по очереди",
                    "rejected": "Идея отклонена", "delete": "Идея удалена",
                    "first": "Идея первая — цех возьмёт её следующей", "first_off": "Идея снова в общей очереди",
                    "start": "Ролик по идее — первый в очереди. Начнётся, как только освободится место"}.get(status, "Готово")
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
{lang_prompt(w)}{hero_prompt(w)}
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
        return AI.run_agent(prompt, tools, cwd, timeout, model=a["model"] or AI.strong_model(a["engine"]), eid=a["engine"], effort=a["effort"] or AI.effort_default())
    return O["_claude"](prompt, tools, cwd, timeout, light=False)


def stage_cmd(tools: list[str], add_dirs: list[Path], cwd: Path, out_file: Path,
              w: dict | None = None, it: dict | None = None, kind: str = "") -> tuple[list[str], str, dict]:
    """Команда ИИ-этапа: ИИ, выбранный для ролика или цеха, иначе агент из мастера 🧠 (Claude / Codex / Gemini / Qwen)."""
    import ai_engines as AI
    pick = ai_of(w, it)
    import ai_team
    fixed = cfg().get("WS_ENGINE")
    eid = pick["engine"] or (fixed if fixed in AI.ENGINES else "") or ai_team.pick(kind or "anim", ai_busy()) or AI.current()
    if not eid:
        raise RuntimeError("ИИ-агент не подключён — подключи его в «Настройки → Подключение ИИ»")
    if pick["engine"] and not AI.exe_of(eid):
        mine = bool(ai_clean((it or {}).get("ai"))["engine"])
        raise RuntimeError(f"Для этого {'ролика' if mine else 'цеха'} выбран {AI.ENGINES[eid]['name']}, но он не установлен — "
                           f"подключи его в «Настройки → Подключение ИИ» или выбери другой ИИ "
                           f"{'в карточке ролика (🧠 ИИ этого ролика)' if mine else 'в настройках цеха (🧠 ИИ цеха)'}")
    model = pick["model"] if pick["engine"] == eid else ""
    if not model and eid == "claude":
        try:
            model = cfg().get("WS_MODEL") or O["brain_model"](False)
        except Exception:
            pass
    if not model:
        model = AI.engine_model(eid) if kind == "voice" else AI.strong_model(eid)
    eff = pick["effort"] or AI.effort_default()
    if kind == "voice" and eff == "high":
        eff = "medium"                            # озвучка — запуск готовых команд, глубоко думать не о чем
    c, parse, envx = AI.agent_cmd(eid, tools, cwd, True, model, add_dirs, out_file, effort=eff)
    return c, parse, dict(envx, AIO_AI=eid)


def ai_busy() -> dict:
    """Сколько этапов прямо сейчас ведёт каждый ИИ"""
    out: dict = {}
    for w in ws_list():
        for i in items(w["id"]):
            if i.get("status") == "working" and i.get("eng"):
                out[i["eng"]] = out.get(i["eng"], 0) + 1
    return out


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


# вид ошибки для автора программы: только слово из этого списка, сам текст ошибки офис не передаёт. Порядок важен: сверху — точные признаки
_FAIL_RX = [(k, re.compile(rx, re.I)) for k, rx in (
    ("pub", r"^(tiktok|youtube|instagram|facebook):\d"),
    ("noai", r"ИИ не подключ|Подключение ИИ»|\bclaude\b.{0,40}not found|\bcodex\b.{0,40}not found"),
    ("login", r"not logged in|please run /login|unauthori[sz]ed|invalid api key|authentication|\b401\b|token.{0,20}expired"),
    ("limit", r"лимит|usage limit|hit your .{0,20}limit|limit reached|rate.?limit|quota|out of credits"),
    ("access", r"не получил доступ к папке|PermissionError|permission denied|отказано в доступе"),
    ("mem", r"MemoryError|out of memory|не хватает памяти|мало памяти|No space left"),
    ("tool", r"(ffmpeg|ffprobe|blender|chrome|playwright|node)\b.{0,60}(not found|не найден|не установлен|No such file)|ModuleNotFoundError"),
    ("quality", r"^(Проверка сценария|Проверка героя|Проверка качества|Видео не в том формате|Ролик сделан не по настройкам)|нашла брак"),
    ("nofile", r"final\.mp4"),
    ("gone", r"процесс этапа пропал"),
    ("hung", r"завис(?!и[мт])|timed? ?out|timeout|таймаут"),
    ("net", r"getaddrinfo|ECONN|connection (error|reset|refused|aborted)|network error|SSLError|нет интернета"),
    ("start", r"^не запустился"))]


def fail_info(limit: int = 5) -> list:
    """Почему остановились ролики: [вид ошибки, этап, сколько]. Названий роликов и текстов здесь нет."""
    n = {}
    for w in ws_list():
        for i in items(w["id"]):
            if i.get("status") != "failed" or i.get("draft"):
                continue
            e = str(i.get("error") or "").strip()
            kind = next((k for k, rx in _FAIL_RX if rx.search(e)), "other")
            st = w.get("stages") or []
            stage = "pub" if kind == "pub" else stage_kind(st[i["stage"]]) if 0 <= int(i.get("stage") or 0) < len(st) else ""
            n[kind, stage] = n.get((kind, stage), 0) + 1
    return [[k, s, c] for (k, s), c in sorted(n.items(), key=lambda x: -x[1])[:limit]]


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
- Подготовка и выстрел: предмет или фраза из первых секунд возвращается в финале в новом смысле. Лишнего предмета в кадре нет.
- Говорят о пицце, а ссорятся из-за обиды: под репликами есть второй смысл. Никто не отвечает ровно на заданный вопрос.
- Ритм: длинная реплика → короткая → пауза → удар. Перед поворотом — тишина или нелепая спокойная фраза.
Запрещено: «в мире, где…», сон/«это всё приснилось», объяснение шутки, чужие персонажи и бренды, общие слова, ИИ-штампы."""

# Сценарий закадрового ролика: факты, реклама, истории, обзоры
_VOICE_CRAFT = """
- Первая фраза (до 9 слов) — конкретная странность, число, спор или последствие. Не «сегодня расскажу», не «знаете ли вы», не «представьте».
- Одна мысль на ролик. Каждая фраза либо добавляет новое, либо поднимает ставку; вычеркни фразу — если смысл не пострадал, она лишняя.
- Держи вопрос открытым: ответ — в последней трети. Между началом и ответом 2–3 маленьких поворота («но», «а потом», «и вот тут»), а не список «во-первых, во-вторых».
- Конкретика вместо оценок: не «невероятный», а сколько, где, кто, что случилось. Проверь каждый факт и число; чего не знаешь — не пиши.
- Пиши для уха: фразы 4–12 слов, одна мысль — одна фраза, глаголы вместо отглагольных существительных, числа словами. Прочитай вслух: где сбился — перепиши.
- Под каждую фразу — что в кадре: действие или деталь, которая ДОПОЛНЯЕТ слова, а не иллюстрирует их дословно. Соседние кадры разные по крупности и месту.
- Последняя фраза замыкает первую или ставит точку неожиданным фактом. Не «вот такая история», не «подписывайтесь, чтобы не пропустить».
Запрещено: канцелярит, ИИ-штампы («давайте разберёмся», «погрузимся», «это не просто …, это …»), пустые восторги, повторы одной мысли."""

_EDIT_CRAFT = """
- Монтаж по смыслу: смена кадра на новой мысли, действии или ударном слове, каждые 1,5–4 секунды; важный кадр можно подержать. Соседние кадры отличаются крупностью, ракурсом или местом.
- Один и тот же исходник, фото или стоковый ролик дважды не показывай. Нужно вернуться — другая крупность и другой отрезок. Похожие стоковые кадры подряд (два офиса, два города) — брак.
- Движение осмысленное: наезд к детали, отъезд к общему, панорама по взгляду. Одинаковый медленный зум на каждом кадре выглядит как слайд-шоу. Переходы — прямая склейка; эффектный переход — раз-два за ролик.
- Лица, руки с предметом и надписи целиком в кадре, голова не срезана, субтитры не закрывают рот и главное действие. Исходник не растягивай: кадрируй или подложи размытый фон.
- Звук: голос главный и ровный, стыки без щелчков, на действиях — 2–6 точных звуков, без звука на каждую склейку."""

_MUSIC_CRAFT = """
Музыка — только если она нужна ролику. Не нужна: в исходнике уже играет музыка, человек говорит важное или личное, интервью, инструкция, ASMR, живой звук сам держит внимание — тогда --music none.
Нужна — подбирай по смыслу куска, а не один трек на всё: завязка → напряжение → тишина перед главным → развязка. Настроения: fun chill sad tense epic sneaky party fairy chase.
Обычно 1–3 смены за ролик, на границе мысли, не посреди фразы. Перед ударной фразой или шуткой — 0,4–1 с тишины (none).
Сводит одна команда (сама приглушает музыку под голосом, делает финал и громкость): """


def music_help(video: str = "собранное_без_музыки.mp4") -> str:
    if not (studio_py().exists() and (TOOLS / "sounds" / "GeneralUser-GS.sf2").exists()):
        return ""
    return _MUSIC_CRAFT + f"""
"{studio_py()}" "{TOOLS / 'sound.py'}" mix {video} final.mp4 --music "0:sneaky 11.5:none 12.4:fun" --sfx "3.2:whoosh 12.4:hit"
Послушать себя нельзя, поэтому сверь секунды с таймингом речи: смена и тишина стоят между фразами. Если владелец просил свою музыку или тишину — сделай как он просил."""


def persona_block(w: dict, si: int) -> str:
    s = w["stages"][si]
    # методики маркетологов делали из мультиков рекламные посты: в мультцехе идею и сценарий ведёт блок «Как сделать хорошо»
    if s.get("persona", "") and craft(w, si):
        return ""
    t = persona_text(s.get("persona", ""))
    return f"# Твоя экспертиза (методика специалиста — применяй её к задаче этапа)\n{t}\n" if t else ""


# Режиссура любого мультика: четыре дорожки, которые отличают живой кадр от куклы
_DIRECT = """
Четыре дорожки кадра — проверь каждую сцену по всем четырём:
- ДВИЖЕНИЕ. Ничто не едет с одной скоростью: разгон, рывок, мягкая остановка. Перед сильным действием — короткий замах в другую сторону, после — перелёт и успокоение. Руки, уши, хвост, волосы догоняют тело. Молчащий герой дышит, моргает, реагирует.
- СВЕТ. Глаз ищет самое яркое: в кадре одна яркая точка внимания (лицо того, кто говорит, или важный предмет), остальное темнее и спокойнее. Свет приходит из видимого места: окно, лампа, экран.
- КАМЕРА. Крупность меняется вместе с чувством: общий — где мы, средний — разговор, крупный — решение или боль. Камера трогается и останавливается плавно; рывок — только на ударе. Герой крупный: лицо и плечи занимают больше половины высоты кадра, пустого пола почти нет.
- ЗВУК — половина мультика. У каждого удара, шага, хлопка, поворота есть свой звук точно в кадр, у места — свой фон, перед шуткой — тишина. Нет звука — нет веса."""


def cast_dir(wid: str) -> Path:
    """Листы героев и образцы манеры цеха: один раз нарисованы — служат всем роликам"""
    return ws_dir(wid) / "cast"


def cast_look(w: dict) -> Path:
    return cast_dir(w["id"]) / style_preset_of(w)["id"]


def cast_give(w: dict, d: Path):
    """Перед этапом: листы героев и образцы манеры — в папку ролика (сотрудник работает только в ней)"""
    src = cast_look(w); h, hd = hero_of(w), hero_dir(w["id"], hero_look(w))
    try:
        for f in src.glob("*.png") if src.exists() else ():
            if not (d / "cast" / f.name).exists():
                (d / "cast").mkdir(parents=True, exist_ok=True); shutil.copy2(f, d / "cast" / f.name)
        sheet, nm = hd / "hero_sheet.png", re.sub(r'[\\/:*?"<>|]+', "", h.get("name") or "").strip() or "Герой"
        if h.get("on") and h.get("status") == "approved" and sheet.exists() and hero_drawn_in(w) == style_preset_of(w)["id"]:
            (d / "cast").mkdir(parents=True, exist_ok=True); shutil.copy2(sheet, d / "cast" / f"{nm}.png")
    except OSError as e:
        log(f"{w['name']}: листы героев не скопировались — {e}")


def hero_drawn_in(w: dict) -> str:
    """В каком стиле нарисован герой, который пойдёт в ролик"""
    return hero_look(w) or hero_main_style(w)


def cast_keep(w: dict, d: Path):
    """После этапа: новые листы и образцы — в постоянный набор цеха. Уже лежащие не меняем: герой обязан быть одинаковым во всех роликах"""
    try:
        for f in sorted((d / "cast").glob("*.png")) if (d / "cast").exists() else ():
            if re.search(r"_v\d+$", f.stem) or (cast_look(w) / f.name).exists():
                continue
            cast_look(w).mkdir(parents=True, exist_ok=True); shutil.copy2(f, cast_look(w) / f.name)
    except OSError as e:
        log(f"{w['name']}: листы героев не сохранились — {e}")


def pictures_wait(d: Path, since: float) -> dt.datetime | None:
    """Закончился лимит картинок: когда пробовать снова (None — дело не в картинках)"""
    p = (rj(d / "pictures.json", {}) or {}).get("limit") or {}
    if not p or p.get("at", 0) < since:
        return None
    return _limit_reset(f"usage limit reached {p.get('text') or ''}") or dt.datetime.now() + dt.timedelta(hours=1)


def craft_live(w: dict, kind: str) -> str:
    """Мультик живыми кадрами: картинки рисует ИИ-художник по листам героев, движок их оживляет"""
    sp, pic, live = studio_py(), TOOLS / "picture.py", TOOLS / "live.py"; P, L, f = f'"{sp}" "{pic}"', f'"{sp}" "{live}"', fmt(w)
    if kind == "script":
        return """
Мультик собирается из нарисованных кадров: 2–3 героя, 1–2 места, 20–50 секунд. Герои говорят, смотрят, замирают, поворачиваются, держат предмет — это выходит отлично. Не пиши того, что в готовой картинке не показать:
бег, драку, танец, превращение на глазах. Нужно такое событие — покажи его последствие: звук за кадром и лица тех, кто видел.
Герои сидят или стоят рядом и видят друг друга: взгляды и паузы держат сцену. Первое место действия — самое красивое. Для каждой сцены перечисли 5–8 кадров: общий, средний на каждого, крупный, реакция молчащего, деталь."""
    if kind == "art":
        return f"""
Этот мультик собирается из ГОТОВЫХ КАРТИНОК: их рисует ИИ-художник, а оживляет движок. Кодом (Pillow, SVG, cairo, toon.py, Blender) не рисуй ничего.
Сначала прочитай: {P} --help и {L} docs. Манера цеха уже включена в художника, описывать её каждый раз не нужно. Описания картинок пиши по-английски: внешность, поза, взгляд, свет. Чужих персонажей, брендов и имён художников не называй.
Порядок — именно такой, каждый шаг опирается на прошлый:
1) ОБРАЗЦЫ МАНЕРЫ. В cast/ нет style_1.png и style_2.png — нарисуй два разных натюрморта (picture.py style): обычные предметы, без людей и текста. Есть — бери их, новых не рисуй.
2) ЛИСТЫ ГЕРОЕВ cast/Имя.png (picture.py sheet, оба образца в --ref): один герой, три вида рядом — анфас, три четверти, профиль. Лист уже лежит — герой утверждён, не перерисовывай. Герой-зверушка, робот или предмет — с --creature: рта на картинке нет, его рисует движок.
   Герои отличаются силуэтом, ростом и цветом, у каждого одна запоминающаяся деталь. Открой лист: три вида, один и тот же герой, ничего не обрезано.
3) ПУСТОЕ МЕСТО art/place.png (picture.py place, образцы в --ref): без героев, один источник тёплого света, верхняя треть спокойная.
4) ОБЩИЙ ПЛАН art/plan.png (picture.py plan): --ref art/place.png, потом листы. Герои крупные, 55–70% высоты кадра, лица видны, рты закрыты. Это главный кадр сцены: открой и доведи до хорошего (picture.py fix — ОДНА правка за раз).
5) ОСТАЛЬНЫЕ КАДРЫ — 5–8 штук того же места, одной командой picture.py batch: средний и крупный на каждого героя, реакция молчащего, крупно в самый сильный момент, деталь. В --ref всегда общий план, потом листы. Меняется только камера.
   Для каждого нового места — свой пустой кадр, свой общий план и свои кадры.
6) ОТКРОЙ КАЖДУЮ картинку и сверь: тот же герой, та же одежда и цвета; размеры героев как на общем плане; рот закрыт; нет текста и лишних пальцев; верхняя треть свободна. Не так — fix, не больше трёх правок на картинку, потом лучше нарисовать кадр заново. Манера поплыла — добавь образцы в --ref.
7) movie.json: chars (голос, пол), frames (картинки, role, of, light), scenes с репликами. Метки лица снимай с сетки: {L} zoom art/plan.png --out z.png, затем лицо крупно --at x,y,300. Потом {L} marks movie.json --out marks.png и {L} faces movie.json --out faces.png — ОТКРОЙ: рот на месте, веки закрывают глаз.
Всего не больше 25 картинок на ролик. В bible_update.md запиши имена героев и что они нарисованы в cast/.
Художник ответил «лимит картинок» — не заменяй картинки рисованием кодом. Если готовы общий план и по кадру на героя, собирай из них; нет — закончи этап одной строкой: ЖДУ КАРТИНКИ. Офис продолжит сам, готовые картинки останутся."""
    if kind == "anim":
        return f"""
Мультик собирается из готовых картинок art/ и cast/, оживляет их движок {L}. Сначала прочитай {L} docs. Кодом кадры не рисуй, Blender и toon.py не нужны.
1) Возьми movie.json прошлого этапа. Поля audio у реплик заполнила команда озвучки; нет — {f'"{sp}" "{TOOLS / "tts.py"}"'} movie movie.json. Проверь {L} marks и {L} faces: ОТКРОЙ, метки на лицах, рот и веки не съехали.
2) Твоя работа — режиссура: "hook" (3–5 слов), эмоция каждой реплики, пауза 0.3–0.6 с перед шуткой, "light" у кадра (где в кадре лампа или окно), fx и sfx на ударах и испугах, cards — если ролик объясняет шаги. Планы движок ставит сам: говорящий, реакция, крупно на сильном чувстве; свой shots — только для особого кадра.
3) Не хватает кадра (реакции, детали, нового места) — дорисуй: {P} frame --ref art/plan.png --ref cast/Имя.png. Не больше 8 новых.
{_DIRECT.strip()}
4) {L} check movie.json — исправь ВСЕ «ОШИБКА» и «СОВЕТ». 5) {L} sheet movie.json --out sheet.png — ОТКРОЙ: разные планы подряд, лица не закрыты, субтитры и карточки мимо лиц, взгляды в сторону собеседника. Найди минимум 3 слабых места, исправь, посмотри снова.
6) {L} render movie.json --out final.mp4 (ставь команде таймаут 600000 мс). 7) Открой сетку из 12 кадров готового видео (ffmpeg, fps + scale + tile): тело и фон не гнутся волной, губы двигаются на репликах. Гнётся — уменьши head или limbs у метки.
8) {L} cover movie.json --t СЕКУНДА --text "ДВА-ТРИ СЛОВА" --out cover.jpg. 9) publish.json."""
    return ""


def craft(w: dict, si: int) -> str:
    """Как сделать этап хорошо. Важнее старых описаний этапов: цеха, созданные раньше, тоже должны работать по-новому."""
    kind = stage_kind(w["stages"][si])
    if not kind and stage_needs_video(w, si):
        kind = "anim"
    if not kind:
        return ""
    if not (_cartoon_strict(w) and _is_cartoon(w)):
        t = {"idea": """Набросай 12 идей одной строкой, вычеркни банальные, похожие друг на друга и на вышедшее. Остальные оцени: останавливает ли первая секунда, есть ли открытый вопрос, чем удивит конец, есть ли что показать.
Лучшую доведи: первая фраза, поворот, последняя фраза. Идею или материал дал владелец — усиль подачу, суть не меняй.""",
             "script": _VOICE_CRAFT + """
Порядок: 1) черновик; 2) прочитай как скучающий зритель и отметь, где листнёт дальше; 3) выкинь 20% слов, усиль первую фразу и поворот; 4) сохрани только переписанное.""",
             "voice": """- Перечитай текст как актёр: у куска своё настроение (--emotion), смысловое слово в конце фразы, паузы — точкой и многоточием. Длинный текст озвучивай абзацами (до 3–4 фраз), а не одним файлом: интонация живее, переозвучить легче.
- Буква ё везде, числа и сокращения словами, иностранные названия — русскими буквами так, как звучат. Темп спокойный: 13–16 знаков в секунду, на интриге чуть медленнее.
- Проверь ffprobe: длительность каждого файла похожа на длину текста; пустой или вдвое длиннее ожидаемого — переозвучь.""",
             "anim": _EDIT_CRAFT + "\n" + music_help() + """
Перед сдачей сделай сетку из 12–16 кадров готового видео (ffmpeg, fps + scale + tile), ОТКРОЙ её и найди: повторы, обрезанные головы и надписи, пустые и чёрные кадры, субтитры поверх лица. Исправь и проверь снова."""}.get(kind, "")
        own = "Задача этапа и слова владельца важнее этих советов: что из них не подходит к ролику (например, нарезка чужой речи или простая обработка файла) — пропусти." if t else ""
        return f"\n# КАК СДЕЛАТЬ ЭТОТ ЭТАП ХОРОШО\n{t.strip()}\n{own}\n" if t else ""
    real = is_real(w) and bool(blender_exe())
    toon, sp, tp = is_toon(w) or is_real(w), studio_py(), TOOLS / ("film3d.py" if real else "toon.py")      # Blender ещё не встал — тот же фильм рисуем в 2D
    live = is_live(w)
    run = f'"{sp}" "{tp}"'
    style = style_preset_of(w).get("film") or style_preset_of(w).get("toon", "classic")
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
усиль поворот, проверь, что каждая реплика двигает конфликт или смешит; 4) ответь себе письменно: чего хочет герой? что в первых 2 секундах необычного? какой предмет или фраза
возвращается в финале? можно ли угадать концовку с середины (можно — придумай другую)? 5) только после этого сохрани script.md — офис проверит его и вернёт, если реплики длинные, одинаковые по эмоции или начало вялое.
Для каждой сцены: место и время суток, кто где стоит, действие, план камеры, реплики «Имя (эмоция): текст», звуки и эффекты.
voice.json — [{"n":1,"scene":1,"who":"Имя","text":"…","emotion":"…"}]. Эмоции: neutral happy laugh sad cry angry furious scared surprised smug
think love tired disgust shy dead — у соседних реплик одного героя по возможности разные. Всего 9–18 реплик, 2–3 героя, 3–6 сцен, 25–60 секунд."""
        t += craft_live(w, "script") if live else ""
        if toon:
            t += f"\nСцены пиши под возможности движка (фоны, позы, эффекты): {run} docs"
        if real:
            t += """
Картинку снимает Blender (реалистичный 3D), рендер дорогой: 2–3 героя, 1–3 места действия, 20–40 секунд. Смешное строй на мимике, паузах и предметах, а не на толпе и погонях.
Любимые планы: глаза крупно, медленный наезд, утренний или вечерний свет, герой, который замер и понял."""
    elif kind in ("art", "anim") and live:
        t = craft_live(w, kind)
    elif kind == "voice" and (toon or live) and (TOOLS / "voices" / "supertonic3" / "voice.bin").exists():
        t = f"""
Весь мультик озвучивает ОДНА команда: "{sp}" "{TOOLS / 'tts.py'}" movie movie.json{f' --refs "{ws_dir(w["id"]) / "voices"}"' if w.get("voices") else ''}
Она сама подберёт каждому герою свой голос, сыграет эмоцию из поля emotion, выровняет громкость и запишет voice/NN_кто.mp3 и поле audio в movie.json.
1) Проверь movie.json прошлого этапа (нет — собери: chars и lines из voice.json, поля who, text, emotion). Голос героя — chars.<имя>.voice, пол — "sex": "ж"|"м",
мультяшный тембр — "tone": от −4 (великан) до +4 (малыш). Голоса и эмоции: "{sp}" "{TOOLS / 'tts.py'}" list. Голоса владельца, если выбраны, обязательны.
2) Перечитай реплики как актёр: у каждой своя эмоция, знаки «?!», «…» расставлены по игре, {'буква ё везде, ' if lang_code(w) == 'ru' else ''}аббревиатуры и иностранные слова записаны {'русскими' if lang_code(w) == 'ru' else 'украинскими' if lang_code(w) == 'uk' else 'обычными'} буквами так, как звучат.
3) Озвучь, проверь ffprobe: пустых и длиннее 6 секунд быть не должно (длинную реплику раздели на две). Не понравилась одна — поправь текст/эмоцию, удали её mp3 и запусти команду снова.
4) timeline.json и сведение с музыкой не нужны: паузы, музыку, шаги, звуки и атмосферу места движок сводит сам.
{VOICE_ACT}"""
    elif kind == "voice":
        t = """
- Каждому герою — свой голос, заметно отличающийся (мужской/женский, темп). Один и тот же голос во всём ролике — брак.
- Темп живой: обычно --rate +8%…+18%, испуг и злость быстрее, грусть медленнее (-5%). Сильные эмоции — знаками «?!», «…», короткими фразами.
- Слова с неоднозначным ударением и числа пиши словами; ё ставь обязательно. Файлы: voice/01_имя.mp3 … по порядку voice.json.
- Проверь каждый файл ffprobe: пустых и длиннее 6 секунд быть не должно (длинную реплику раздели на две)."""
    elif kind == "art" and toon:
        t = f"""
Мультик {'снимает встроенный 3D-движок (Blender внутри)' if real else 'рисует встроенный движок'} — НЕ рисуй персонажей и фоны через Pillow, SVG, cairo или Remotion (так получаются «каляки»).
1) {run} docs — прочитай инструкцию целиком. 2) Собери movie.json ("style":"{style}"): chars — все герои, scenes — по script.md (фон, время суток,
кто где стоит, эмоции, props, fx), lines с text/who/emotion и audio «voice/01_имя.mp3» (озвучка появится на следующем этапе — пока поле audio не пиши).
3) Героев делай непохожими СИЛУЭТОМ и цветом: разные build, причёска, одежда, аксессуар; одежда контрастна фону. Постоянных героев бери из библии один в один.
4) Важный предмет истории, которого в движке нет, {'собери в ext3d.py (prop_…, bg_…) — примеры и кубики в docs' if real else 'нарисуй в ext.py (prop_…, bg_…) аккуратно: 3–6 форм, те же кисти b.shape/b.limb'}.
5) {run} chars movie.json --out chars.png и {run} sheet movie.json --out storyboard.png — ОТКРОЙ обе картинки и посмотри: герои различимы, эмоция читается,
ничего не перекрыто и не обрезано, фон в тему. Исправь и посмотри ещё раз. JSON персонажей сохрани в bible_update.md, если они новые."""
    elif kind == "anim" and toon:
        render = (f"""{run} render movie.json --out final.mp4 — рендер уходит В ФОН и идёт долго (с видеокартой 30–90 минут, без неё до нескольких часов: движок сам подберёт качество под --budget минут, по умолчанию 90).
Потом повторяй {run} wait movie.json --out final.mp4 (одна команда ждёт до 9 минут — ставь ей таймаут 600000 мс), пока не напишет «готово». Не заканчивай этап раньше и не запускай второй рендер.
«рендер прерван» — запусти render снова, готовые кадры сохранены. «ОШИБКА» — исправь причину (чаще всего ext3d.py) и повтори.""" if real else f"{run} render movie.json --out final.mp4.")
        t = f"""
Мультик {'снимает встроенный 3D-движок (Blender внутри)' if real else 'рисует встроенный движок'} — НЕ рисуй кадры через Pillow, SVG, cairo, Remotion или свой скрипт Blender, даже если так написано в задаче этапа.
1) {run} docs — прочитай инструкцию целиком. 2) Возьми movie.json прошлого этапа (нет — собери по script.md, "style":"{style}"), каждой реплике впиши audio —
файл из voice/ (если голос прошлого этапа записан командой tts.py movie — поле уже заполнено). Длительности, губы, моргание, жесты, смену планов и субтитры движок делает сам.
3) Режиссура — то, что делаешь ты: "hook" (3–5 слов на первые секунды); вход/уход/пробежки героев (keys с x); реакция молчащего героя (keys с emotion в момент
чужой реплики); пауза 0.3–0.6 с перед панчлайном (pause); fx и sfx на каждом ударе, испуге и шутке (но не чаще раза в 2 секунды);
каждый герой в сцене что-то ДЕЛАЕТ: берёт, прячет, показывает, уходит (keys с hold, pose, x) — а не стоит и говорит; смена фона или времени суток между сценами.
Планы (shots) не расписывай: режиссёр движка сам чередует ракурсы, реакции и планы через плечо и не повторяется; свой shots — только для особого кадра (предмет крупно, важная деталь).
{_DIRECT.strip()}
Музыка по смыслу: "music":"auto" сам меняет настроение по сценам; нужна точность — своя music у сцены и music_cues (смена, тишина перед шуткой); не нужна ролику — "none".
4) {run} check movie.json — исправь ВСЕ «ОШИБКА» и «СОВЕТ». 5) {run} sheet movie.json --out sheet.png — ОТКРОЙ и посмотри каждый план придирчиво:
понятно ли без звука, что происходит? читается ли эмоция? нет ли пустых, одинаковых подряд, обрезанных планов, лиц за другими героями, рук сквозь предметы, предметов в воздухе? Запиши минимум 3 слабых места, исправь, посмотри снова.
6) {render} 7) {run} cover movie.json --t СЕКУНДА --text "ДВА-ТРИ СЛОВА" --out cover.jpg — самый эмоциональный кадр; открой и проверь.
8) publish.json. Если skia не найдена: "{sp}" -m pip install skia-python numpy (или uv pip)."""
    elif kind in ("anim", "art"):
        t = """
- Сначала 3 проверочных кадра (общий, средний, крупный) — ОТКРОЙ их и сравни с хорошим мультфильмом: силуэт героя понятен, лицо живое, свет объёмный, фон не пустой.
  Запиши 3 слабых места, исправь и посмотри снова; только потом рендери весь ролик.
- Планы меняются каждые 2–4 секунды: общий → средний → крупный на эмоции. Герой не стоит столбом: моргает, жестикулирует, реагирует на чужие реплики.
- Готовое видео проверь по кадрам (сетка из 12 кадров ffmpeg tile): нет чёрных и застывших мест, субтитры читаются, губы двигаются на репликах."""
    return f"\n# КАК СДЕЛАТЬ ЭТОТ ЭТАП ХОРОШО (важнее задачи этапа ниже, если они противоречат)\n{t.strip()}\n" if t else ""


def bible_text(wid: str, head: int = 3000, tail: int = 4000) -> str:
    """Библия для задания. Она растёт с каждым роликом; раньше брали только конец, и правила, заданные владельцем в начале, пропадали."""
    t = bible(wid)
    if len(t) <= head + tail:
        return t
    return f"{t[:head]}\n\n[… середина пропущена, целиком: {ws_dir(wid) / 'bible.md'} …]\n\n{t[-tail:]}"


def hero_toon(w: dict) -> tuple[str, dict]:
    """Готовый герой для рисованного движка (hero/hero_toon.json: {"name", "spec"}): одна и та же запись для chars во всех роликах.
    Без неё каждый ролик собирал героя заново, и ChatGPT рисовал его в другой кепке и с другими наушниками."""
    x = rj(ws_dir(w["id"]) / "hero" / "hero_toon.json", None)
    h = w.get("hero") or {}
    if not isinstance(x, dict) or not isinstance(x.get("spec"), dict) or not h.get("on") or w.get("sample") or not is_toon(w) or hero_look(w):
        return "", {}
    return str(x.get("name") or h.get("name") or ""), x["spec"]


def hero_off(w: dict, it: dict) -> str:
    """Герой в movie.json не тот, что утвердил владелец"""
    name, spec = hero_toon(w)
    m = rj(item_dir(w["id"], it["id"]) / "movie.json", None)
    if not name or not isinstance(m, dict):
        return ""
    c = (m.get("chars") or {}).get(name)
    if not isinstance(c, dict):                    # героя назвали иначе или забыли; в ролике по сценарию без него это не ошибка
        try:
            said = name.lower() in (item_dir(w["id"], it["id"]) / "script.md").read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            said = False
        return f"героя «{name}» нет в movie.json, хотя он есть в сценарии: добавь chars[\"{name}\"] один в один из задания" if said else ""
    low = lambda v: str(v or "").lower()
    bad = [k for k in ("kind", "build", "skin", "hair", "hair_color", "top", "bottom", "pattern") if k in spec and low(c.get(k)) != low(spec[k])]
    bad += [a for a in spec.get("acc") or [] if a not in (c.get("acc") or [])]
    return f"герой «{name}» в movie.json не такой, как утвердил владелец ({', '.join(bad[:8])}): возьми его запись из задания один в один" if bad else ""


def secs_of(text) -> tuple[float, float] | None:
    """Длительность из настроек цеха в секундах: «30–60 секунд», «до 1 минуты», «1,5-2 мин». Не поняли — None."""
    t = re.sub(r"\([^)]*\)", " ", str(text or "").lower()).replace(",", ".")
    m = re.search(r"(?:(до|не более|максимум|от|не менее|минимум)\s*)?(\d+(?:\.\d+)?)\s*(сек\w*|с\b|мин\w*|м\b)?\s*(?:(?:[-–—]|до)\s*(\d+(?:\.\d+)?)\s*)?(сек\w*|с\b|мин\w*|м\b)", t)
    if not m or len(re.findall(r"\d+(?:\.\d+)?", t)) > (2 if m[4] else 1):
        return None
    k = lambda u: 60.0 if u.startswith("м") else 1.0
    a = float(m[2]) * k(m[3] or m[5])
    if m[4]:
        b = float(m[4]) * k(m[5])
        return (a, b) if a <= b else None
    return (0.0, a) if m[1] in ("до", "не более", "максимум") else (a, 1e9) if m[1] else (a * .7, a * 1.3)


def film_engine(w: dict) -> tuple[str, str]:
    """Каким движком цех обязан снимать мультик и какой "style" должен стоять в movie.json. ('', '') — движок свободный."""
    if w.get("sample") or not (_cartoon_strict(w) and _is_cartoon(w)):
        return "", ""
    if is_live(w):
        return "live.py", ""
    if is_toon(w) or is_real(w):
        p = style_preset_of(w)
        return "film3d.py" if is_real(w) and blender_exe() else "toon.py", p.get("film") or p.get("toon", "classic")
    return "", ""


def asked(w: dict, it: dict) -> str:
    """Настройки владельца одним списком в самом конце задания. Claude держит их в уме и так, а ChatGPT и другие ИИ
    к концу длинного задания теряли стиль, голоса и длительность, особенно на переделке."""
    eng, look = film_engine(w)
    L = [f"Кадр: {fmt(w)}, {FORMATS[fmt(w)][0]}×{FORMATS[fmt(w)][1]}."]
    if str(w.get("duration") or "").strip():
        L.append(f"Длительность ролика: {w['duration']}.")
    if eng:
        L.append(f"Стиль «{style_preset_of(w)['name']}»: картинку делает только {eng}" + (f', в movie.json "style": "{look}".' if look else "."))
    if name := hero_toon(w)[0]:
        L.append(f"Герой «{name}»: запись chars[\"{name}\"] один в один из раздела «Главный персонаж цеха».")
    if w.get("voices"):
        L.append("Голоса: " + ", ".join(f"{k} — {v['voice']}" for k, v in w["voices"].items()) + ".")
    L.append(f"Язык ролика: {lang_code(w)}.")
    if str(it.get("brief") or "").strip():
        L.append(f"Задание владельца: {cut_text(it['brief'], 600)}")
    redo = any(c.get("state") in ("new", "taken") for c in it.get("comments", []))
    return f"""
# ГЛАВНОЕ: что задал владелец. Сверь с этим списком результат, прежде чем закончить
{chr(10).join('- ' + x for x in L)}
Не подходит хотя бы один пункт — исправь сейчас, а не пиши об этом в отчёте.
""" + ("""Это переделка: открой готовые файлы ролика (script.md, voice.json, movie.json и другие) и измени в них только то, о чём просит замечание. Сюжет, герои, стиль, голоса и длительность остаются прежними, если замечание не говорит о них прямо.
До правки открой прежнюю раскадровку, после — новую, и сравни их: замечание исправлено, только если разница видна на картинке. Не видна — правь дальше.
""" if redo else "")


def build_prompt(w: dict, it: dict, si: int, eng: str = "") -> str:
    import adbanner as banners
    import cuts
    import learn
    import payouts
    import streams
    s = w["stages"][si]
    d = item_dir(w["id"], it["id"])
    try:
        n_in = sum(1 for f in (d / "input").iterdir() if f.is_file())
    except OSError:
        n_in = 0
    many = (f"""
- У владельца МНОГО входных файлов ({n_in} в input/). Не открывай их по одному — не успеешь (на этап {stage_timeout(w) // 60} мин).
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
Стиль и правила: {w.get('style') or '—'}{payouts.prompt(w)}
Формат: {fmt(w)}, длительность: {w.get('duration') or 'на твоё усмотрение'}, язык роликов: {lang_code(w)}
{lang_prompt(w)}
# Библия цеха (персонажи, стиль, постоянные правила)
{bible_text(w['id']) or 'пока пусто — если ты создаёшь что-то постоянное (персонажей, стиль), опиши это в bible_update.md'}

# Кадр
{fmt_prompt(w)}

{style_preset_prompt(w)}{hero_prompt(w)}{voices_prompt(w)}{style_prompt(w)}
# Уроки цеха (выводы прошлых роликов и замечания владельца — соблюдай; если вывод или прошлый отказ противоречит «Стилю и правилам» или задаче этапа, владелец правило поменял — действует правило)
{lessons_text(w['id']) or 'пока нет'}

{learn.prompt(w, si, it)}# Ролик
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
{fit_size(s['do'] or s['name'], fmt(w))}
{streams.prompt(w, it, si)}{cuts.prompt(w, it, si)}{nets_prompt(w, si)}{banners.prompt(w, si)}Следующий этап: «{nxt}» — оставь ему всё нужное в файлах.

# Склад инструментов на этом ПК (Windows) — подобрано под твой этап, всё проверено и работает. Бери готовое, а не пиши своё с нуля
{fit_size(tools_text(stage_kind(s) or ('cut' if stage_needs_video(w, si) else ''), w), fmt(w)).replace(fmt(w) + "/1:1", "9:16/16:9/1:1")}

# Правила
- Работай ТОЛЬКО в папке ролика: {d} (входные файлы владельца — input/). Чужие папки, офис и агентов не трогай.{many}
- Ключи, пароли, токены, .env, settings.txt — не читай и не выводи.
- Если в задаче этапа названа своя программа для озвучки, музыки, звуков или съёмки — работай ею, а две строки ниже не для тебя.
- Озвучка — только через {TOOLS / 'tts.py'} (он сам чистит звук и выравнивает громкость); эхо и фильтры на голос не накладывай.
  Музыку и звуки делай через {TOOLS / 'sound.py'} (если есть на складе): это живые инструменты, авторских прав ни у кого нет. Голоса из блока «Голоса цеха» (если есть) — обязательны.
- Используй только материалы, которые можно публиковать (свои, сток с лицензией, файлы владельца).
- Итоговое видео — final.mp4 (несколько — final_2.mp4 …), обложка cover.jpg, текст публикации publish.json
  {{"title": "…", "description": "…", "hashtags": "#… #…"}} — если это твой этап (отдельный текст под каждую соцсеть офис потом напишет сам).
- Если узнал название ролика — запиши его одной строкой в title.txt.
- Не ставь программы в систему; пакеты Python — только в Python студии.
- В конце ответа: 3–6 строк {i18n.answer()} — что сделал и какие файлы. Последней строкой «УРОК: …» — один вывод на будущее.
""" + (asked(w, it) if eng and eng != "claude" else "")


def start_stage(w: dict, it: dict):
    si, w = it["stage"], ws_for(w, it)
    import adbanner as banners
    banners.restore(w, it)
    it.pop("retry_at", None)
    it.pop("limit_requeued", None)
    it.pop("empty_requeued", None)
    if (it.get("error") or "").startswith(("ИИ упёрся в лимит", "Лимит картинок")):
        it["error"] = ""
    it["format"] = fmt(w)                                # дальше формат цеха можно менять — этот ролик останется каким начат
    d = item_dir(w["id"], it["id"])
    job = d / ".job" / f"s{si}_{int(time.time())}"
    job.mkdir(parents=True, exist_ok=True)
    tools = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "WebFetch", "TodoWrite"]
    import learn
    adds = tool_dirs() + learn.dirs(it)
    if is_live(w) and stage_kind(w["stages"][si]) in ("script", "art", "voice", "anim", ""):
        import ai_team
        cast_give(w, d)
        paint = dict(ai_team.paint_env(), AIO_LOOK=style_preset_of(w).get("look", ""))
    else:
        paint = {}
    cmd_, parse_, envx_ = stage_cmd(tools, adds, d, job / "last_message.txt", w, it, stage_kind(w["stages"][si]))
    (job / "prompt.txt").write_text(build_prompt(w, it, si, envx_.get("AIO_AI", "")), encoding="utf-8")
    wj(job / "job.json", {"cmd": cmd_, "parse": parse_, "cwd": str(d), "timeout": stage_timeout(w)})
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PIXABAY_KEY=_pixabay(), HF_HOME=str(BASE / "tts" / "hf"),
               VIDEO_W=str(FORMATS[fmt(w)][0]), VIDEO_H=str(FORMATS[fmt(w)][1]), **paint, **envx_)
    p = subprocess.Popen([sys.executable, str(TOOLS / "runner.py"), str(job)], cwd=str(d), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=DETACH)
    pcload.label(p.pid, f"{w['name']}: {w['stages'][si]['name']}")
    it.update(status="working", pid=p.pid, job=str(job), started=time.time(), error="", eng=envx_.get("AIO_AI", ""))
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


def nets_of(w: dict) -> list[str]:
    p = w.get("publish") or {}
    return [n for k, n in (("tiktok", "TikTok"), ("youtube", "YouTube Shorts" if fmt(w) != "16:9" else "YouTube"), ("instagram", "Instagram Reels" if fmt(w) != "16:9" else "Instagram"),
                              ("facebook", "Facebook Reels" if fmt(w) != "16:9" else "Facebook")) if p.get(k)]


def nets_text(w: dict) -> str:
    n = nets_of(w)
    return ({"16:9": "горизонтальные видео", "1:1": "короткие квадратные ролики"}.get(fmt(w), "короткие вертикальные ролики")) + (f": {', '.join(n)}; под другие площадки не пиши и не упоминай их" if n else "")


def nets_prompt(w: dict, si: int) -> str:
    """Делаем только под те соцсети, куда цех публикует: лишних версий, подписей и призывов под другие площадки не нужно."""
    n = nets_of(w)
    if not n or stage_kind(w["stages"][si]) in ("voice", "art"):
        return ""
    return f"Ролик выходит только в {' и '.join(n)}. Под другие площадки ничего не делай и не упоминай их — ни отдельных версий, ни подписей, ни призывов, даже если в задаче этапа или в цели цеха они названы.\n"


def stage_needs_video(w: dict, si: int) -> bool:
    """Этап обязан оставить готовое видео: монтаж прямо перед публикацией или этап, которому велено сделать final.mp4."""
    s = w["stages"][si]
    if s.get("type", "ai") != "ai":
        return False
    nxt = w["stages"][si + 1] if si + 1 < len(w["stages"]) else None
    return bool(nxt and nxt.get("type") == "publish") or "final.mp4" in (s.get("do") or "")


def video_size(f: Path) -> tuple[int, int]:
    """Размер кадра, каким его видит зритель (съёмка с телефона бывает повёрнута меткой). Не узнали — (0, 0)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation:stream_tags=rotate", "-of", "json", str(f)],
                           capture_output=True, text=True, timeout=60, creationflags=NOWIN)
        v = json.loads(r.stdout or "{}")["streams"][0]
        rot = next((x["rotation"] for x in v.get("side_data_list") or [] if "rotation" in x), (v.get("tags") or {}).get("rotate") or 0)
        a, b = int(v["width"]), int(v["height"])
        return (b, a) if int(float(rot)) % 180 else (a, b)
    except Exception:
        return 0, 0


def wrong_format(f: Path, want: str) -> str:
    """Вместо горизонтального вышло вертикальное (или наоборот)? Небольшое отличие пропорций — не беда."""
    a, b = video_size(f)
    if not a or not b:
        return ""
    W, H = FORMATS[want][:2]
    ok = a > b * 1.2 if want == "16:9" else b > a * 1.2 if want == "9:16" else max(a, b) < min(a, b) * 1.2
    return "" if ok else f"{f.name}: размер кадра {a}×{b}, а нужно {FORMATS[want][3]} видео {W}×{H}"


def off_settings(w: dict, it: dict) -> list[str]:
    """Чем готовый ролик расходится с настройками владельца: длительность, движок и стиль картинки."""
    d, bad = item_dir(w["id"], it["id"]), []
    want, files = secs_of(w.get("duration")), finals(w["id"], it["id"])
    if want and len(files) == 1:                          # несколько роликов с одной записи: длительность у каждого своя
        n = video_secs(files[0])
        if n and not want[0] * .85 - 1 <= n <= want[1] * 1.15 + 1:
            bad.append(f"ролик идёт {n:.0f} с, а владелец задал: {w['duration']}")
    eng, look = film_engine(w)
    if eng:
        m = rj(d / "movie.json", None)
        if not isinstance(m, dict):
            bad.append(f"мультик снят не движком цеха: нет movie.json. Сними его через {eng}, как сказано в задании")
        elif look and style_preset_of(w).get("engine") != "live" and str(m.get("style") or "classic") != look:
            bad.append(f"в movie.json стиль «{m.get('style') or 'classic'}», а владелец выбрал «{style_preset_of(w)['name']}» (\"style\": \"{look}\")")
    if x := hero_off(w, it):
        bad.append(x)
    return bad


def video_secs(f: Path) -> float:
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)], capture_output=True, text=True, timeout=60, creationflags=NOWIN)
        return float(r.stdout.strip())
    except Exception:
        return 0.0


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
            bad.append(f"маленький размер кадра {v.get('width')}×{v.get('height')}")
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


_WEAK_START = re.compile(r"^\W*(привет|здравствуй|всем привет|однажды|жил[иа]?[- ]был|знаете ли вы|а вы знали|сегодня (я|мы)|представьте|давным-давно|добро пожаловать|вітаю|привіт|одного разу)", re.I)
_CLICHE = re.compile(r"в мире,? где|это не просто .{2,40}, это|давайте (разбер|погруз|посмотрим)|погрузимся|всё это (был|оказал).{0,12}сон|приснилось|мораль так|и помните[,:]|вот такая (вот )?история", re.I)


def script_lint(w: dict, d: Path) -> list[str]:
    """Быстрая проверка сценария мультика по voice.json: вялое начало, длинные и одинаковые реплики, штампы"""
    v = rj(d / "voice.json", None)
    v = v.get("lines") if isinstance(v, dict) else v
    L = [x for x in v or [] if isinstance(x, dict) and str(x.get("text") or "").strip()] if isinstance(v, list) else []
    if len(L) < 4:
        return []
    bad, txt = [], [str(x["text"]).strip() for x in L]
    if _WEAK_START.search(txt[0]):
        bad.append(f"вялая первая реплика «{txt[0][:60]}» — начни сразу с конфликта")
    long = [t for t in txt if len(t.split()) > 14]
    if len(long) > max(1, len(txt) * .15):
        bad.append(f"реплик длиннее 14 слов: {len(long)} (например «{long[0][:70]}…») — разбей или сократи")
    em = [str(x.get("emotion") or "neutral") for x in L]
    if len(set(em)) < min(4, len(em) // 2) or em.count("neutral") > len(em) * .5:
        bad.append("эмоции почти не меняются — поставь каждой реплике свою по смыслу")
    who = [str(x.get("who") or "") for x in L]
    run = best = 1
    for a, b in zip(who, who[1:], strict=False):
        run = run + 1 if a == b else 1
        best = max(best, run)
    if len(set(who)) > 1 and best >= 5:
        bad.append(f"один герой говорит {best} реплик подряд — это монолог, а не сцена")
    c = _CLICHE.search(" ".join(txt))
    if c:
        bad.append(f"штамп «{c.group(0)[:50]}» — перепиши своими словами")
    if len({re.sub(r"\W+", "", t).lower() for t in txt}) < len(txt) * .8:
        bad.append("реплики повторяются")
    return bad


def same_shots(f: Path) -> str:
    """Однотипные кадры: сравниваем картинку сразу после каждой склейки. Не смогли измерить — не придираемся."""
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(f), "-an", "-vf", "scale=32:32,format=gray,fps=4", "-f", "rawvideo", "-"], capture_output=True, timeout=240, creationflags=NOWIN)
        fr = [p.stdout[i:i + 1024] for i in range(0, len(p.stdout) - 1023, 1024)]
        dif = lambda a, b: sum(abs(x - y) for x, y in zip(a, b, strict=True)) / 1024
        shots = [0] + [i for i in range(1, len(fr)) if dif(fr[i - 1], fr[i]) > 14]
        shots = [a for a, b in zip(shots, [*shots[1:], len(fr)], strict=True) if b - a >= 2]
        if len(fr) < 40:
            return ""
        if len(fr) / 4 / max(1, len(shots)) > 12:
            return f"за {len(fr) / 4:.0f} с всего {len(shots)} смены плана — нужны разные крупности и ракурсы"
        k = [fr[min(i + 1, len(fr) - 1)] for i in shots]
        rep = [i for i in range(1, len(k)) if any(dif(k[i], k[j]) < 5 for j in range(max(0, i - 4), i))]
        if len(k) >= 6 and len(rep) > len(k) * .4:
            return f"однотипные кадры: {len(rep)} из {len(k)} планов почти повторяют недавние (около {', '.join(f'{shots[i] / 4:.0f} с' for i in rep[:5])}) — смени крупность, ракурс, место или действие"
    except Exception as ex:
        log(f"проверка планов пропущена: {str(ex)[:120]}")
    return ""


def check_stage_result(w: dict, it: dict, res: dict) -> dict:
    """ИИ сказал «готово», но результата нет — это провал этапа, а не «ждёт одобрения» с пустым роликом."""
    if not res.get("ok"):
        return res
    si, text = it["stage"], (res.get("text") or "")
    if re.search(r"ЖДУ КАРТИНКИ", text):
        return dict(res, ok=False)
    if len(text) < 1500 and _LIMIT_HARD_RX.search(text):
        return dict(res, ok=False)                # ИИ вернул «успех», но на деле упёрся в лимит — ждём сброса
    if _NO_ACCESS_RX.search(text):
        return dict(res, ok=False, text=text + "\n\nИИ не получил доступ к папке ролика (запрос разрешения не прошёл) — файлы не созданы. "
                    "Если это ChatGPT (Codex) — обнови офис: в новой версии Codex работает в папке ролика без запросов разрешения.")
    if stage_needs_video(w, si) and not finals(w["id"], it["id"]):
        return dict(res, ok=False, text=text + "\n\nЭтап закончился, но готового видео (final.mp4) в папке ролика нет — повторяю этап.")
    if stage_needs_video(w, si) and it.get("format") in FORMATS and not it.get("fmt_redo"):
        bad = [x for x in (wrong_format(f, it["format"]) for f in finals(w["id"], it["id"])) if x]
        if bad:
            it["fmt_redo"] = True                 # одна попытка исправить; упрямый ролик покажем владельцу как есть
            return dict(res, ok=False, text="Видео не в том формате: " + "; ".join(bad) + ". Пересобери кадр под нужный размер (не растягивай картинку).")
    if stage_needs_video(w, si) and it.get("eng") not in ("", None, "claude"):
        bad = off_settings(ws_for(w, it), it)
        if bad and not it.get("set_redo"):
            it["set_redo"] = True                 # тоже одна попытка: дальше решает владелец, но расхождение он увидит
            if _cartoon_strict(w) and not it.get("qc_redo"):      # брак картинки говорим сразу же: второй отказ подряд остановил бы ролик
                it["qc_redo"] = True
                f = item_dir(w["id"], it["id"]) / "final.mp4"
                bad += [x for x in (*qc_video(f), same_shots(f)) if x]
            return dict(res, ok=False, text="Ролик сделан не по настройкам владельца: " + "; ".join(bad) + ". Исправь и собери заново.")
        if bad:
            text += "\n\n⚠️ Не по настройкам: " + "; ".join(bad)
            res = dict(res, text=text)
    if stage_kind(w["stages"][si]) == "script" and _cartoon_strict(w) and not it.get("script_redo"):
        bad = script_lint(w, item_dir(w["id"], it["id"]))
        if bad:
            it["script_redo"] = True              # одна переделка: дальше решает владелец
            return dict(res, ok=False, text="Проверка сценария нашла слабые места: " + "; ".join(bad) + ". Перепиши script.md и voice.json, сильные шутки сохрани.")
    if stage_kind(w["stages"][si]) == "art" and it.get("eng") not in ("", None, "claude") and not it.get("hero_redo") and (x := hero_off(ws_for(w, it), it)):
        it["hero_redo"] = True                    # ловим сразу, пока не озвучено и не снято
        return dict(res, ok=False, text="Проверка героя: " + x + ". Исправь movie.json и обнови раскадровку.")
    if stage_needs_video(w, si) and _cartoon_strict(w):
        f = item_dir(w["id"], it["id"]) / "final.mp4"
        bad = [x for x in (*qc_video(f), same_shots(f)) if x]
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
    if res.get("ok") and it.get("air") and (d / "skip.txt").exists() and not finals(w["id"], it["id"]):      # в куске эфира не оказалось ничего интересного
        log(f"{w['name']}: кусок эфира пропущен — {(d / 'skip.txt').read_text(encoding='utf-8', errors='replace').strip()[:120]}")
        it.update(status="paused", pid=0)
        item_save(w["id"], it)
        _action(w["id"], it["id"], "delete", "", "office", None, None, False)
        return
    import ai_engines as AI
    import ai_team
    res = check_stage_result(w, it, res)
    if not res.get("ok") and (h := pcload.crash_hint()):
        res = dict(res, text=f"{res.get('text') or ''}\n{h}".strip())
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
    if res.get("ok") and style_preset_of(ws_for(w, it)).get("engine") == "live":
        cast_keep(ws_for(w, it), d)
    if res.get("ok"):
        fx = re.search(r"ИСПРАВЛЕНО:\s*(.+?)(?:\n\s*\n|\nУРОК:|$)", text, re.S)
        fixed = False
        for c in it.get("comments", []):
            if c.get("state") == "taken":
                c.update(state="done", done_at=now(), answer=(fx.group(1).strip() if fx else text.strip().split("\n")[0])[:600])
                fixed = True
        if fixed:
            fix_notify(w, it, "done")
    kids = []                                             # другие ролики с этой же записи: у каждого своя карточка
    if res.get("ok"):
        import cuts
        try:
            cuts.note(w, it)
            kids = cuts.split(w, it)
        except Exception as e:
            log(f"{w['name']}: нарезки не разложились по карточкам — {str(e)[:150]}")
    if res.get("ok") and (stage_needs_video(w, si) or it.get("ad_wait")) and finals(w["id"], it["id"]):
        import adbanner as banners
        note = banners.apply(w, it)
        if note:
            text += "\n\n" + note
        for k in kids:
            banners.apply(w, k)
    it["history"].append({"stage": si, "stage_name": s["name"], "who": s["who"], "at": now(), "ok": bool(res.get("ok")),
                          "text": text[:6000], "sec": int((res.get("ended") or time.time()) - (res.get("started") or time.time())),
                          "cost": res.get("cost"), "ai": it.get("eng", "")})
    it["pid"] = 0
    if res.get("ok"):
        it.pop("last_fail", None)
        if stage_needs_video(w, si):
            it.pop("qc_redo", None)
            it.pop("script_redo", None)
            it.pop("set_redo", None)
            it.pop("hero_redo", None)
    pic = None if res.get("ok") or it.get("eng") == "codex" and _LIMIT_HARD_RX.search(text) else pictures_wait(d, float(res.get("started") or it.get("started") or 0))
    lim = None if res.get("ok") else pic or _limit_reset(text)
    if res.get("ok"):
        ai_team.note(it.get("eng", ""), stage_kind(s))
    elif lim and it.get("eng") and not pic:
        ai_team.limit(it["eng"], lim.timestamp())
        free = "" if ai_of(w, it)["engine"] or cfg().get("WS_ENGINE") in AI.ENGINES else ai_team.spare(it["eng"], stage_kind(s) or "anim")
        if free:                                          # есть кому продолжить прямо сейчас — цех не ждёт
            it["status"], it["error"] = "queued", ""
            log(f"{w['name']}: {AI.ENGINES[it['eng']]['name']} упёрся в лимит до {lim:%H:%M} — «{s['name']}» продолжает {AI.ENGINES[free]['name']}")
            _staff(w, si, f"продолжает {AI.ENGINES[free]['name']}", 60)
            item_save(w["id"], it)
            return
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
            it["error"] = f"{'Лимит картинок ChatGPT закончился' if pic else 'ИИ упёрся в лимит подписки'} — продолжу сам после {lim:%H:%M}"
            _staff(w, si, f"жду сброса лимита {'картинок' if pic else 'ИИ'} до {lim:%H:%M}", 60)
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
    for k in kids:                                        # дальше — как первый ролик: своя проверка или своё время выхода
        k["history"] = [dict(h) for h in it["history"]]
        if s.get("approve"):
            k["status"] = "review"
            _notify(f"🏭 {w['name']}: «{k.get('title') or 'ролик'}» — этап «{s['name']}» готов, нужна твоя проверка в офисе.")
            try:
                O["notify_review"](w, k, s)
            except Exception:
                pass
        else:
            advance(w, k)
        item_save(w["id"], k)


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

def next_slot(w: dict, it: dict | None = None) -> dt.datetime:
    """Ближайшее свободное время цеха. У горизонтальных своё время — тогда форматы не занимают время друг у друга."""
    full, me = w, it
    w = ws_for(w, it)
    p = w.get("publish") or {}
    times, own = p.get("times") or ["12:00", "19:00"], bool(me and full.get("both") and p.get("times_wide") and not p.get("window"))
    taken = set()
    for it in items(w["id"]):
        if own and (fmt(full, it) == "16:9") != (fmt(full, me) == "16:9"):
            continue
        for v in (it.get("pub") or {}).values():
            if isinstance(v, dict) and v.get("slot"):
                taken.add(v["slot"][:16])
        if it.get("pub_at"):
            taken.add(it["pub_at"][:16])
    soon = dt.datetime.now() + dt.timedelta(minutes=5)
    import besttime
    best = besttime.pick(w, taken, soon)
    if best:
        return best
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
    """Своя обложка владельца → cover.jpg в размере ролика (её берут TikTok, YouTube и Instagram)."""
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
    cw, ch = FORMATS[fmt(ws_get(wid) or {}, item_get(wid, iid))][:2]
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf",
                        f"scale={cw}:{ch}:force_original_aspect_ratio=decrease,pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2:color=black",
                        "-q:v", "2", str(cov)], capture_output=True, creationflags=NOWIN)
    if r.returncode != 0:
        return "Не получилось обработать картинку"
    it = item_get(wid, iid)
    if it:
        it["cover_owner"] = True
        item_save(wid, it)
    return "Твоя обложка поставлена — с ней ролик и выйдет"


def cover_generate(wid: str, iid: str, hint: str = "") -> str:
    """Агент рисует новую обложку cover.jpg по пожеланию владельца, в стиле цеха. Обложку агента сохраняем — можно вернуть."""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return "Ролик не найден"
    w = ws_for(w, it)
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
    p, (cw, ch) = style_preset_of(w), FORMATS[fmt(w)][:2]
    prompt = f"""Ты — художник канала «{w['name']}» ({nets_text(w)}). Сделай ПРИВЛЕКАТЕЛЬНУЮ обложку (превью) для этого ролика — файл cover.jpg {cw}×{ch} ({fmt(w)}) в текущей папке. Перезапиши cover.jpg, больше ничего не трогай.
Ролик: «{title}»
О чём ролик: {rd('idea.md', 1200) or rd('script.md', 1500) or it.get('brief') or '—'}
Стиль рисовки цеха: {p['name']} — {p['prompt']}
{lang_prompt(w)}{('Пожелание владельца по обложке: ' + hint) if hint.strip() else 'Сделай яркую обложку: крупный кадр героя/сцены плюс короткий цепляющий текст-крючок большими буквами.'}
Как сделать: можно взять подходящий кадр из final.mp4 (ffmpeg -ss … -i final.mp4 -frames:v 1) и дорисовать крупный текст-крючок и акценты (Python: cairo или Pillow), либо нарисовать обложку целиком в стиле цеха. Текст — крупный, читаемый на телефоне, контрастный. Лицо/герой — крупно. Итог строго: cover.jpg, {cw}×{ch}."""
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
    f, cur = d / "publish.json", publish_text(wid, iid)
    pj = dict(cur, **{k: str(data[k] or "").strip()[:lim] for k, lim in (("title", 100), ("description", 2000), ("hashtags", 400)) if k in data})
    nets = {k: dict(v) for k, v in (cur.get("nets") or {}).items() if isinstance(v, dict)}
    for k, v in (data.get("nets") or {}).items():
        if k in NET_NAME and isinstance(v, dict):
            nets[k] = {"text": str(v.get("text") or "").strip()[:4800], "hashtags": str(v.get("hashtags") or "").strip()[:400]}
    pj["nets"] = nets
    full = rj(f, None)
    wj(f, [pj, *full[1:]] if isinstance(full, list) and len(full) > 1 else pj)      # у пачки нарезок тексты остальных не трогаем
    it = item_get(wid, iid)
    if it:
        it["desc_owner"] = True
        if pj.get("title"):
            it["title"], it["title_owner"] = pj["title"][:80], True
        item_save(wid, it)
    return "Описание сохранено"


def _title_put(wid: str, iid: str, title: str):
    """Меняет только название публикации: описание и хэштеги остаются, у пачки нарезок — название первой."""
    f = item_dir(wid, iid) / "publish.json"
    pj = rj(f, None)
    if isinstance(pj, list) and pj:
        pj[0] = dict(pj[0], title=title)
    else:
        pj = dict(pj if isinstance(pj, dict) else {}, title=title)
    wj(f, pj)


def title_set(wid: str, iid: str, title: str) -> str:
    """Владелец выбрал название — дальше агент его не меняет."""
    title = " ".join(str(title or "").split())[:100]
    if not title:
        return "Напиши название"
    with LOCK:
        it = item_get(wid, iid)
        if not it:
            return "Ролик не найден"
        _title_put(wid, iid, title)
        it.update(title=title[:80], title_owner=True)
        item_save(wid, it)
    return "Название сохранено"


def _unquote(s: str) -> str:
    """Снимает кавычки только вокруг всего названия: «Кот» → Кот, но Пароль — «мяу» остаётся как есть."""
    s = " ".join(s.split())
    m = re.fullmatch(r'«([^«»]+)»|"([^"]+)"', s)
    return (m[1] or m[2]).strip() if m else s


def titles_of(wid: str, iid: str) -> list[str]:
    t = rj(item_dir(wid, iid) / "publish_titles.json", None)
    return [str(x) for x in t][:5] if isinstance(t, list) else []


def titles_generate(wid: str, iid: str, hint: str = "") -> dict:
    """Пять разных названий на выбор — по сценарию ролика и урокам канала."""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return {"msg": "Ролик не найден"}
    w = ws_for(w, it)
    d = item_dir(wid, iid)

    def rd(name, n):
        f = d / name
        return f.read_text(encoding="utf-8", errors="replace")[:n] if f.exists() else ""
    was = [publish_text(wid, iid).get("title") or it.get("title") or "", *titles_of(wid, iid)]
    prompt = f"""Ты — редактор канала «{w['name']}» ({nets_text(w)}).
Цель канала: {w.get('goal') or '—'}
Язык названий: {lang_code(w)}
{lang_prompt(w)}Сценарий / текст ролика:
{rd('script.md', 3500) or rd('plan.md', 2500) or rd('moments.md', 2500) or '—'}
Идея / тема:
{rd('idea.md', 1500) or rd('topic.md', 1500) or it.get('brief') or '—'}
Уроки канала: {lessons(wid)[-1500:] or '—'}
Уже предлагались, не повторяй: {json.dumps([x for x in was if x], ensure_ascii=False)}
{('Пожелание владельца: ' + hint) if hint else ''}

Придумай 5 РАЗНЫХ названий, каждое своим приёмом: интрига, смешной конфликт, вопрос, узнаваемая ситуация, неожиданный факт или цифра.
Каждое до 60 знаков, живым языком, точно про этот ролик, без вранья, без раскрытия концовки, без хэштегов и кавычек по краям, не больше одного эмодзи.
Проверь орфографию. Ответь ТОЛЬКО JSON: {{"titles": ["…", "…", "…", "…", "…"]}}"""
    try:
        data = O["_json_from"](O["_claude"](prompt, [], d, 300, light=True))
        got = data.get("titles") if isinstance(data, dict) else None
    except Exception as e:
        return {"msg": f"Названия не получились: {str(e)[:160]}"}
    out = list(dict.fromkeys(_unquote(x)[:100] for x in (got if isinstance(got, list) else []) if isinstance(x, str) and x.strip()))[:5]
    if not out:
        return {"msg": "Названия не получились — попробуй ещё раз"}
    wj(d / "publish_titles.json", out)
    log(f"{w['name']}: названия на выбор для «{it.get('title')}» готовы")
    return {"msg": "Названия готовы — выбери", "titles": out}


DESC_LOCK = threading.Lock()


NET_NAME = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
NET_RULES = {
    "tiktok": "TikTok — text: 1–2 коротких предложения, 60–150 знаков, живо, как пишут сами авторы: реакция на ситуацию или вопрос, на который хочется ответить. Поля «название» там нет, "
              "подпись должна быть понятна сама по себе. Ровно 3–5 хэштегов: сначала по теме ролика, потом по жанру.",
    "youtube": "YouTube — text (описание): первая строка с ключевыми словами, по которым ролик будут искать, затем 1–3 строки о чём ролик без спойлера концовки, вопрос зрителям и призыв подписаться на канал. "
               "Название берётся из title. 3–6 хэштегов: первые три YouTube покажет над названием, поэтому они самые точные.",
    "instagram": "Instagram — text: первая строка до 125 знаков — крючок (дальше текст спрячется под «ещё»), затем 1–3 короткие строки и вопрос, на который хочется ответить в комментариях. Ровно 3–5 хэштегов по теме.",
    "facebook": "Facebook — text: 2–4 короткие живые строки, как рассказал бы знакомым: что случилось и чем это близко зрителю, в конце простой вопрос или повод отправить ролик другу. "
                "Первая строка до 80 знаков должна быть понятна сама по себе. Хэштегов мало: 1–3 по теме.",
}


def nets_on(w: dict, plat: str = "") -> list[str]:
    p = w.get("publish") or {}
    return [k for k in NET_NAME if p.get(k) or k == plat]


def desc_auto(wid: str, iid: str, plat: str = ""):
    """Перед публикацией: SMM-агент пишет текст под каждую соцсеть, где его ещё нет. Готовое и выбранное владельцем не трогает."""
    with DESC_LOCK:                       # публикация ждёт, если текст уже пишется, а не заказывает второй
        w, it = ws_get(wid), item_get(wid, iid)
        if not w or not it or it.get("desc_owner"):
            return
        nets = nets_on(ws_for(w, it), plat)
        pj = rj(item_dir(wid, iid) / "publish.json", None)
        pack = pj if isinstance(pj, list) and len(pj) > 1 else [publish_text(wid, iid)]
        lack = [k for k in nets if any(not ((x.get("nets") or {}).get(k) or {}).get("text") for x in pack if isinstance(x, dict))]
        if it.get("desc_ai") and not lack:
            return
        desc_generate(wid, iid, "", True, plat)


def desc_generate(wid: str, iid: str, hint: str = "", auto: bool = False, plat: str = "") -> str:
    """SMM-агент пишет название и отдельный текст с хэштегами под каждую соцсеть цеха: по сценарию, идее и цели канала."""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return "Ролик не найден"
    w = ws_for(w, it)
    d = item_dir(wid, iid)

    def rd(name, n):
        f = d / name
        return f.read_text(encoding="utf-8", errors="replace")[:n] if f.exists() else ""
    full = rj(d / "publish.json", None)
    pack = [x if isinstance(x, dict) else {} for x in full] if isinstance(full, list) and len(full) > 1 else [publish_text(wid, iid)]
    nets, many = nets_on(w, plat), len(pack) > 1
    old = [{k: x.get(k) for k in ("title", "hook", "description", "hashtags") if x.get(k)} for x in pack]
    shape = {"title": "…", "description": "…", "hashtags": "#… #…", "nets": {k: {"text": "…", "hashtags": "#… #…"} for k in nets}}
    prompt = f"""Ты — SMM-редактор канала «{w['name']}» ({nets_text(w)}).
Цель канала: {w.get('goal') or '—'}
Язык: {lang_code(w)}
{lang_prompt(w)}Ролик: «{it.get('title') or old[0].get('title') or ''}», видео {FORMATS[fmt(w, it)][3]}
Сценарий / текст ролика:
{rd('script.md', 3500) or rd('plan.md', 2500) or rd('moments.json', 3500) or rd('moments.md', 2500) or '—'}
Идея / тема:
{rd('idea.md', 1500) or rd('topic.md', 1500) or it.get('brief') or '—'}
Текущий текст{' всех видео по порядку' if many else ''} (можно взять удачное, но сделай лучше): {json.dumps(old if many else old[0], ensure_ascii=False)[:3000 if many else 800]}
Хэштеги канала, обязательно включи: {(w.get('publish') or {}).get('hashtags') or '—'}
Уроки канала: {lessons(wid)[-1500:] or '—'}
{('Пожелание владельца: ' + hint) if hint else ''}

Напиши публикацию, которая цепляет и вызывает комментарии:
- title: до 70 знаков, крючок или смешной конфликт, без кликбейта, без хэштегов, без кавычек-ёлочек по краям;
- description: 2–3 короткие строки о ролике без привязки к соцсети; hashtags: 5–8 штук;
- nets: ОТДЕЛЬНЫЙ текст под каждую соцсеть по её правилам, не копируй один и тот же:
{chr(10).join('  · ' + NET_RULES[k] for k in nets) or '  · соцсети не выбраны — оставь пустым'}
Общие правила: пиши только о том, что действительно есть в сценарии, и не раскрывай концовку; в тексте для одной соцсети не упоминай другие; хэштеги — только в поле hashtags, каждый одним словом
без дефисов и ошибок, реальный, а не выдуманный; не повторяй название в тексте; 1–3 эмодзи на весь текст, без воды и канцелярита. Проверь орфографию.
{f'Видео {len(pack)}: в items верни {len(pack)} объектов в том же порядке, название каждого сохрани, если оно удачное.' if many else ''}
Ответь ТОЛЬКО JSON: {json.dumps({"items": [shape]} if many else shape, ensure_ascii=False)}"""
    try:
        data = O["_json_from"](O["_claude"](prompt, [], d, 300, light=True))
    except Exception as e:
        return f"Описание не получилось: {str(e)[:160]}"
    data = data if isinstance(data, list) else next((v for v in data.values() if many and isinstance(v, list)), [data]) if isinstance(data, dict) else []
    if len(data) != len(pack) or not all(isinstance(x, dict) and (x.get("title") or x.get("description")) for x in data):
        return "Описание не получилось — попробуй ещё раз"
    line = lambda v: " ".join(map(str, v)) if isinstance(v, list) else str(v or "")
    if any(old) and not (d / "publish_prev.json").exists():
        wj(d / "publish_prev.json", full if many else pack[0])
    it = item_get(wid, iid) or it
    out = []
    for n, (x, was) in enumerate(zip(data, pack, strict=True)):
        if was.get("title") and (many or auto and it.get("desc_ai")) or n == 0 and it.get("title_owner"):      # название уже есть или его выбрал владелец
            x["title"] = was.get("title") or it.get("title")
        got = x.get("nets") if isinstance(x.get("nets"), dict) else {}
        keep = {k: v for k, v in (was.get("nets") or {}).items() if isinstance(v, dict)}
        for k in nets:
            v = got.get(k)
            if isinstance(v, dict) and str(v.get("text") or "").strip():
                keep[k] = {"text": str(v["text"]).strip()[:4800], "hashtags": " ".join(clean_tags(line(v.get("hashtags"))))[:400]}
        out.append(dict(was, title=re.sub(r"\s*#\w+", "", str(x.get("title") or was.get("title") or "")).strip()[:100], description=str(x.get("description") or "")[:2000],
                        hashtags=" ".join(clean_tags(line(x.get("hashtags"))))[:400], nets=keep))
    wj(d / "publish.json", out if many else out[0])
    it = item_get(wid, iid) or it
    it["desc_ai"] = now()
    if not auto:
        it["desc_owner"] = False
    if out[0].get("title") and not many:
        it["title"] = out[0]["title"][:80]
    item_save(wid, it)
    log(f"{w['name']}: описание для «{it.get('title')}» написано")
    return "Агент написал новое описание"


def clean_tags(*src: str, limit: int = 30) -> list[str]:
    """Хэштеги без повторов и лишних знаков: «#кот-повар» соцсеть обрежет до «#кот»"""
    out: dict[str, str] = {}
    for t in " ".join(s or "" for s in src).replace("#", " #").replace(",", " ").split():
        t = re.sub(r"\W", "", t)
        if t and not t.isdigit():
            out.setdefault(t.lower(), "#" + t)
    return list(out.values())[:limit]


_YT, _TT, _IG = r"shorts|шортс|you\s?tube|ютуб|ютюб", r"tik\s?tok|тик[\s-]?ток|тікток", r"\breels?\b|рилс|instagram|инстаграм|інстаграм"
_FB = r"facebook|фейсбук"
FOREIGN_NET = {"tiktok": rf"{_YT}|{_IG}|{_FB}|колокольч|дзвіноч|на канал|шапк[еу] профил|описани[ие] под видео", "youtube": rf"{_TT}|{_IG}|{_FB}|шапк[еу] профил|подпис\w+ на (?:аккаунт|профиль)",
               "instagram": rf"{_YT}|{_TT}|{_FB}|колокольч|дзвіноч|на канал|описани[ие] под видео",
               "facebook": rf"{_YT}|{_TT}|instagram|инстаграм|інстаграм|колокольч|дзвіноч|на канал|шапк[еу] профил|описани[ие] под видео"}
FOREIGN_TAG = {"tiktok": r"shorts?|youtube\w*|ютуб\w*|шортс|reels?\w*|рилс\w*|insta\w*|инста\w*", "youtube": r"tiktok\w*|тикток\w*|fyp\w*|foryou\w*|рек|reels?\w*|рилс\w*|insta\w*|инста\w*",
               "instagram": r"shorts?|youtube\w*|ютуб\w*|шортс|tiktok\w*|тикток\w*|fyp\w*|foryou\w*",
               "facebook": r"shorts?|youtube\w*|ютуб\w*|шортс|tiktok\w*|тикток\w*|fyp\w*|foryou\w*|insta\w*|инста\w*"}
NET_TAGS = {"tiktok": 5, "instagram": 5, "youtube": 8, "facebook": 3}          # TikTok и Instagram больше пяти не принимают
NET_LEN = {"tiktok": 1900, "instagram": 2000, "youtube": 4500, "facebook": 2000}


def net_text(plat: str, pj: dict, title: str, own_tags: str = "", wide: bool = False, must: str = "") -> tuple[str, str]:
    """(текст, хэштеги) для одной соцсети. Есть текст, написанный под неё, — берём его; нет — собираем из общего описания.
    В обоих случаях убираем хэштеги из текста, повтор названия и слова про чужие соцсети."""
    mine = (pj.get("nets") or {}).get(plat) if isinstance(pj.get("nets"), dict) else None
    mine = mine if isinstance(mine, dict) and str(mine.get("text") or "").strip() else {}
    line = lambda v: " ".join(map(str, v)) if isinstance(v, list) else str(v or "")
    key = lambda s: re.sub(r"\W+", "", s).lower()
    src = str(mine.get("text") or "") or (str(pj.get("description") or "") if plat == "youtube" else f"{title}\n{pj.get('description') or ''}")
    body, seen = [], [key(title)] if plat == "youtube" else []       # у YouTube название — отдельное поле
    for ln in src.splitlines():
        ln = re.sub(r"[ \t]+", " ", re.sub(r"(?<!\w)#\w[\w-]*", "", ln)).strip()
        if not mine:                                                 # общий текст писали под все соцсети сразу
            ln = " ".join(x for x in re.split(r"(?<=[.!?…])\s+", ln) if not re.search(FOREIGN_NET[plat], x, re.I))
        k = key(ln)
        if not k:                                                    # пустая строка: одну между абзацами оставляем
            if mine and body and body[-1]:
                body.append("")
            continue
        if any(k == q or len(k) > 14 and k in q for q in seen):
            continue
        seen.append(k)
        body.append(ln)
    text = "\n".join(body).strip()
    if plat == "youtube":
        text = text.replace("<", "‹").replace(">", "›")              # угловые скобки YouTube не принимает
    bad = re.compile(FOREIGN_TAG[plat] if not (plat == "youtube" and wide) else FOREIGN_TAG[plat] + r"|shorts?|шортс", re.I)
    ok = lambda *q: [t for t in clean_tags(*q) if not bad.fullmatch(t[1:])]
    own, topic = ok(own_tags), ok(line(mine.get("hashtags")), "" if mine.get("hashtags") else line(pj.get("hashtags")))
    lim = NET_TAGS[plat]
    tags = topic[:lim] if mine and pj.get("_owner") else clean_tags(" ".join(own[:lim // 2 + 1]), " ".join(topic), " ".join(own), limit=lim)
    text = text[:NET_LEN[plat]].strip()
    if must and key(must) not in key(text) and not (mine and pj.get("_owner")):      # обязательная строка цеха; текст, который владелец правил сам, не трогаем
        text = f"{text[:NET_LEN[plat] - len(must) - 2].strip()}\n\n{must}".strip()
    return text, " ".join(tags)


def publish_meta(w: dict, it: dict, n: int) -> dict:
    d = item_dir(w["id"], it["id"])
    pj = rj(d / "publish.json", None)
    if isinstance(pj, list):
        pj = pj[n] if n < len(pj) else (pj[0] if pj else {})
    pj = dict(pj if isinstance(pj, dict) else {}, _owner=bool(it.get("desc_owner")))
    title = re.sub(r"\s*#\w+", "", str(pj.get("title") or it.get("title") or w["name"])).replace("<", "‹").replace(">", "›").strip()[:95]
    own = (w.get("publish") or {}).get("hashtags") or ""
    nets = {k: net_text(k, pj, title, own, fmt(w, it) == "16:9", (w.get("publish") or {}).get("must") or "") for k in NET_NAME}
    both = {k: f"{t}\n\n{h}".strip() for k, (t, h) in nets.items()}
    return {"title": title, "description": both["youtube"], "tags": [t.lstrip("#") for t in nets["youtube"][1].split()],
            "caption": both["instagram"], "tiktok": both["tiktok"], "facebook": both["facebook"], "nets": nets,
            "thumb": str(d / "cover.jpg") if (d / "cover.jpg").exists() else ""}


def nets_view(wid: str, iid: str) -> list[dict]:
    """Что именно уйдёт в каждую соцсеть — владелец видит и правит это до публикации"""
    w, it = ws_get(wid), item_get(wid, iid)
    if not w or not it:
        return []
    w = ws_for(w, it)
    m = publish_meta(w, it, 0)["nets"]
    return [{"id": k, "name": NET_NAME[k], "text": m[k][0], "hashtags": m[k][1], "max": NET_TAGS[k]} for k in nets_on(w)]


CLEAN_DIR = re.compile(r"^(\.3d_.*|\.job|frames?\d*|frames?[_-].*|.*[_-]frames?|tmp.*|temp.*|\.?cache|__pycache__|node_modules|footage|contact|segments?|parts?|proxy|render(s|ed)?|work|out)$", re.I)
CLEAN_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts", ".wav", ".flac", ".aif", ".aiff", ".npy", ".npz", ".pkl", ".zip", ".part", ".ytdl",
             ".tmp", ".blend1", ".blend2", ".raw", ".yuv", ".rgba"}


def item_clean(w: dict, it: dict) -> int:
    """Ролик опубликован — убираем то, что нужно было только для сборки: кадры рендера, скачанные исходники, черновые видео и звук.
    Остаются: готовые ролики, обложки, твои файлы (input), сценарий, голос, рисунки и movie.json — ролик можно пересобрать."""
    d, freed = item_dir(w["id"], it["id"]), 0
    if not d.is_dir() or d.is_symlink():
        return 0

    def size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())

    def drop(p: Path):
        nonlocal freed
        try:
            n = size(p) if p.is_dir() else p.stat().st_size
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            freed += n
        except OSError:
            pass                                        # файл занят (открыт в плеере) — уберём в следующий раз

    def walk(cur: Path, top: bool):
        for p in list(cur.iterdir()):
            if p.is_symlink() or (top and (p.name in ("input", "item.json") or re.match(r"(final|cover)", p.name, re.I) and p.is_file())):
                continue
            if p.is_dir():
                if CLEAN_DIR.match(p.name) or sum(1 for f in p.iterdir() if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".exr", ".bmp")) > 80:
                    drop(p)
                else:
                    walk(p, False)
            elif p.suffix.lower() in CLEAN_EXT and not (p.suffix.lower() == ".wav" and p.stat().st_size < 8_000_000):    # голос и музыка нужны для пересборки
                drop(p)
    walk(d, True)
    return freed


def published_ok(it: dict) -> bool:
    """Опубликован везде, куда собирались: повторной загрузки уже не будет."""
    pub = it.get("pub") or {}
    return it.get("status") == "done" and bool(pub) and all(v.get("ok") for v in pub.values())


def clean_published(force: bool = False) -> tuple[int, int]:
    """Проход по всем цехам: опубликованные ролики, которые ещё не почищены."""
    if not force and str(cfg().get("WS_CLEAN", "1")) == "0":
        return 0, 0
    n = total = 0
    for w in ws_list():
        for it in items(w["id"]):
            if published_ok(it) and not it.get("cleaned") and (force or (it.get("done_at") or "") < (dt.datetime.now() - dt.timedelta(minutes=30)).isoformat(timespec="minutes")):
                b = item_clean(w, it)
                with LOCK:
                    cur = item_get(w["id"], it["id"])
                    if cur:
                        cur["cleaned"] = {"at": now(), "mb": round(b / 1048576)}
                        wj(item_dir(w["id"], it["id"]) / "item.json", cur)      # не item_save: порядок роликов в списке не меняем
                n, total = n + 1, total + b
    if total > 1048576:
        log(f"автоочистка: опубликованных роликов {n}, освобождено {total / 1048576:.0f} МБ")
    return n, total


def login_fail(msg: str) -> bool:
    """Сломанный вход повтором не лечится — нужен владелец."""
    return bool(re.search(r"вход|войти|login|session|устар|не выполнен|не выбран|авториз|нет входа", str(msg), re.I))


def ig_auth(w: dict) -> tuple:
    """(python, файл сессии, ключ сессии, что мешает) — чем цех входит в Instagram."""
    p = w.get("publish") or {}
    own = p.get("instagram_agent") in ("self", None, "") and bool(O["ws_ig_sessionid"](w["id"])) or p.get("instagram_agent") == "self"   # свой аккаунт цеха
    ag = next((a for a in _agents() if a.get("id") == p.get("instagram_agent")), None)
    fld = Path(ag["folder"]) if ag else None
    py = O["ig_python"]() if own or fld else None
    sess = (ws_dir(w["id"]) / "instagram_session.json") if own else (fld / "data" / "instagram_session.json" if fld else None)
    sid = O["ws_ig_sessionid"](w["id"]) if own else ""
    err = ""
    if own and not sid and not sess.exists():
        err = "нет входа в Instagram цеха: настройки цеха → «Публикация» → Instagram → «Подключить»"
    elif not own and (not ag or not sess.exists()):
        err = "не выбран аккаунт Instagram: настройки цеха → «Публикация» → Instagram → «Подключить»"
    elif not py:
        err = "модуль Instagram не скачался — проверь интернет, офис повторит сам"
    return py, sess, sid, err


IG_LOCK = threading.Lock()          # в Instagram — по одному ролику: вместе они забивают интернет и не успевают в срок
UPLOADS: set = set()                # что прямо сейчас уходит в соцсети — обновление офиса ждёт конца


def ig_run(py, sid: str, args: list, timeout: int = 900) -> dict:
    out = subprocess.run([str(py), str(BASE / "ig_publish.py")] + [str(a) for a in args],
                         env=dict(os.environ, PYTHONIOENCODING="utf-8", IG_SESSIONID=sid), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                         creationflags=0x08000000 if os.name == "nt" else 0)
    return next((json.loads(x) for x in reversed(out.stdout.splitlines()) if x.startswith("{")), {"ok": False, "err": out.stderr[-200:]})


def ig_seen(w: dict, it: dict, x: dict) -> dict:
    """Вышел ли запланированный ролик: {"seen": True/False} или {"seen": None}, если посмотреть не получилось."""
    n = int(x["k"].split(":")[1])
    cf = item_dir(w["id"], it["id"]) / ".job" / f"ig_caption_{n}.txt"
    py, sess, sid, err = ig_auth(w)
    if err:
        return {"seen": None}
    try:
        if not cf.exists():                                     # автоочистка убрала рабочую папку опубликованного ролика
            cf.parent.mkdir(exist_ok=True)
            cf.write_text(publish_meta(w, it, n)["caption"], encoding="utf-8")
        r = ig_run(py, sid, ["seen", sess, cf, x.get("pk") or "-", dt.datetime.fromisoformat(x["slot"]).timestamp()])
    except Exception:
        return {"seen": None}
    return r if r.get("ok") else {"seen": None}


def publish_one(w: dict, it: dict, n: int, f: Path, plat: str, when: dt.datetime | None = None, locked: bool = False) -> dict:
    """Загрузка с отметкой «идёт»: пока она есть, офис не перезапускается на новую версию."""
    key = (w["id"], it["id"], plat, n)
    UPLOADS.add(key)
    try:
        return _publish_one(w, it, n, f, plat, when, locked)
    finally:
        UPLOADS.discard(key)


def _publish_one(w: dict, it: dict, n: int, f: Path, plat: str, when: dt.datetime | None = None, locked: bool = False) -> dict:
    """Одно видео в одну соцсеть. Ответ — запись для it["pub"]; maybe — кнопку нажали, но подтверждения не увидели.
    when — поставить в расписание самой соцсети (sched в ответе); не вышло — ошибка, а не публикация раньше времени.
    locked — браузер уже занят для этой загрузки."""
    meta, lock = publish_meta(w, it, n), contextlib.nullcontext() if locked else O["TT_LOCK"]
    jd = item_dir(w["id"], it["id"]) / ".job"
    jd.mkdir(exist_ok=True)

    def late() -> bool:          # пока ждали браузер, время подошло: загрузчик выложил бы ролик сразу
        return bool(when) and when < dt.datetime.now() + dt.timedelta(minutes=30)
    late_r = {"ok": False, "msg": "до выхода осталось мало времени", "late": True}
    if plat == "tiktok":
        cf = jd / f"tt_caption_{n}.txt"
        cf.write_text(meta["tiktok"], encoding="utf-8")
        with lock:
            try:
                at, kw = when.astimezone(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="minutes") if when else "now", {"allow": True} if when else {}
                r = late_r if late() else O["tt_run"](["upload", w["id"], str(f), str(cf), at], 900, cover=meta["thumb"], **kw)
                if r.get("cover_fail") and not late():          # окно обложки TikTok не поддалось — обложка идёт первым кадром самого ролика
                    f1 = O["cover_first"](meta["thumb"], str(f), jd / f"cover_first_{n}.mp4", w["name"])
                    if f1:
                        try:
                            r = O["tt_run"](["upload", w["id"], f1, str(cf), at], 900, cover=meta["thumb"], first=True, **kw)
                        finally:
                            Path(f1).unlink(missing_ok=True)
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200], "maybe_posted": isinstance(e, subprocess.TimeoutExpired)}
    elif plat == "youtube":
        mf = jd / f"yt_meta_{n}.json"
        wj(mf, {k: meta[k] for k in ("title", "description", "tags", "thumb")})
        with lock:
            try:
                r = late_r if late() else O["yt_run"](["upload", w["id"], str(f), str(mf), (when or dt.datetime.now()).isoformat(timespec="minutes")], 2400)
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200], "maybe_posted": isinstance(e, subprocess.TimeoutExpired)}
    elif plat == "facebook":
        cf = jd / f"fb_caption_{n}.txt"
        cf.write_text(meta["facebook"], encoding="utf-8")
        with lock:
            try:
                r = O["fb_run"](["upload", w["id"], str(f), str(cf)], 3000)
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200], "maybe_posted": isinstance(e, subprocess.TimeoutExpired)}
    else:
        py, sess, sid, err = ig_auth(w)
        if err:
            r = {"ok": False, "msg": err}
        else:
            cf = jd / f"ig_caption_{n}.txt"
            cf.write_text(meta["caption"], encoding="utf-8")
            t0 = time.time()
            try:
                with IG_LOCK:
                    t0 = time.time()
                    js = ig_run(py, sid, [sess, f, cf, meta["thumb"]] + ([int(when.timestamp())] if when else []), 2700)
                r = {"ok": bool(js.get("ok")), "msg": js.get("err") or (f"instagram.com/reel/{js['code']}" if js.get("code") else ""),
                     "scheduled": js.get("sched"), "pk": js.get("pk", "")}
            except subprocess.TimeoutExpired:                       # не дождались — сами смотрим в профиле, вышел ли ролик
                r = {"ok": False, "msg": "Instagram не ответил вовремя — непонятно, вышел ли ролик", "maybe_posted": True}
                try:
                    js = ig_run(py, sid, ["seen", sess, cf, "-", t0 + 1800], 300) if not when else {}
                    if js.get("seen"):
                        r = {"ok": True, "msg": f"instagram.com/reel/{js['code']}" if js.get("code") else ""}
                except Exception:
                    pass
            except Exception as e:
                r = {"ok": False, "msg": str(e)[:200]}
    rec = {"ok": bool(r.get("ok")), "msg": str(r.get("msg", ""))[:300], "at": now()}
    if plat == "youtube":
        rec["url"] = r.get("url") or (f"https://youtu.be/{r['video_id']}" if r.get("video_id") else "")
    elif plat == "facebook":
        rec["url"] = r.get("url") or ""
    if when:
        rec.update({k: r[k] for k in ("late", "limit", "pk") if r.get(k)})
        if r.get("scheduled"):
            rec["sched"] = True
    if not rec["ok"] and r.get("maybe_posted"):
        rec["maybe"] = True
    return rec


def pub_move(w: dict, it: dict) -> bool:
    """Выкладывать ли сейчас: да — False. Время давно прошло (ПК был выключен) или в этой соцсети только что вышел другой ролик —
    офис сам выбирает новое время: когда больше зрителей и с паузой между роликами. Соцсети, где ролик уже стоит в расписании, это не трогает."""
    import repost as R
    t = dt.datetime.now()
    if it.get("pub_now") == it.get("pub_at"):                   # владелец нажал «Опубликовать сейчас»
        return False
    try:
        ago = t - dt.datetime.fromisoformat(it["pub_at"])
    except (KeyError, ValueError):
        return False
    p = ws_for(w, it).get("publish") or {}
    nets = [k for k in R.NETS if p.get(k) and R.missing(w, it, k)]
    late = ago > dt.timedelta(minutes=R.LATE)
    if not nets or not late and (it.get("pub_fixed") and ago < dt.timedelta(minutes=15) or not any(R.near(w, k, it) for k in nets)):
        return False
    s = R.best(w, nets, it["id"])
    at, moved = s.isoformat(timespec="minutes"), []

    def fn(x):
        if x.get("status") == "pub_wait" and x.get("pub_at") == it["pub_at"]:      # владелец мог только что всё поменять
            x["pub_at"] = at
            moved.append(1)
    R.edit(w["id"], it["id"], fn)
    if moved:
        names = ", ".join(R.NETS[x] for x in nets)
        log(f"{w['name']}: «{it.get('title')}» — {names}: {'пропущено время выхода' if late else 'пауза между роликами'}, перенёс на {at.replace('T', ' ')}")
        if late:
            _notify(f"🕒 {w['name']}: «{it.get('title') or 'ролик'}» не вышел в срок в {names} — ПК был выключен или офис занят. "
                    f"Перенёс на {s:%d.%m в %H:%M}. Нужно, чтобы ПК в это время работал.")
    return True


def publish_item(w: dict, it: dict):
    """Выкладывает все final*.mp4 ролика в выбранные площадки. Вызывается в отдельном потоке."""
    key = f"{w['id']}/{it['id']}"
    if key in STATE["publishing"]:
        return
    STATE["publishing"].add(key)
    try:
        cur = item_get(w["id"], it["id"])                          # свежая карточка: пока поток стартовал, ролик мог встать в расписание соцсети
        if not cur or cur.get("status") != it.get("status"):
            return
        it, w = cur, ws_for(w, cur)
        p = w.get("publish") or {}
        fs = finals(w["id"], it["id"])
        pub = it.setdefault("pub", {})
        if not fs:
            it["status"], it["error"] = "failed", "нет final.mp4 — публиковать нечего"
            item_save(w["id"], it)
            return
        if it.get("ad_wait"):                                      # баннер сняли перед переделкой, а этап пропустили
            import adbanner as banners
            banners.apply(w, it)
        if not it.get("desc_owner"):     # текст под каждую соцсеть; уже написанный не переписывает
            _staff(w, it["stage"], "пишу название и описание…", 400)
            desc_auto(w["id"], it["id"])
            fresh = item_get(w["id"], it["id"]) or {}
            it.update({k: fresh[k] for k in ("title", "title_owner", "desc_ai", "desc_owner") if k in fresh})
        _staff(w, it["stage"], f"публикую «{it.get('title') or ''}»…", 1800)
        if not any(p.get(k) for k in NET_NAME):   # для этого формата площадок не выбрано
            it["status"], it["error"] = "ready", ""
            item_save(w["id"], it)
            return
        ok_all = True
        for n, f in enumerate(fs):
            for plat in NET_NAME:
                if p.get(plat) and not (pub.get(f"{plat}:{n}") or {}).get("ok"):
                    if ((it.get("more") or {}).get(plat) or {}).get("state") == "check":      # уже спросили владельца, вышел ли он
                        continue
                    r = publish_one(w, it, n, f, plat)
                    if r.pop("maybe", None):       # кнопка нажата, ответа нет: повтор выложил бы ролик второй раз — решает владелец
                        it.setdefault("more", {})[plat] = {"at": now()[:16], "state": "check", "msg": r["msg"]}
                        _notify(f"❓ {w['name']}: «{it.get('title') or 'ролик'}» — {NET_NAME[plat]}: {r['msg']}. Посмотри там и нажми «Уже там» или «Сейчас» — сам второй раз не выкладываю.")
                    pub[f"{plat}:{n}"] = r
                    ok_all &= r["ok"]
        # разбираем, что не прошло и почему: сломанный вход повтором не лечится — нужен владелец
        ask = [k for k in pub if not pub[k].get("ok") and ((it.get("more") or {}).get(k.split(":")[0]) or {}).get("state") == "check"]
        bad = {k: v for k, v in pub.items() if not v.get("ok") and k not in ask}
        good = [k for k, v in pub.items() if v.get("ok")]
        bad_login = bad and all(login_fail(v.get("msg", "")) for v in bad.values())
        if ok_all:
            it["status"], it["done_at"] = "done", now()
            it["error"] = ""
            _notify(f"📤 {w['name']}: «{it.get('title') or 'ролик'}» опубликован.")
        elif ask and not bad:
            it["status"], it["done_at"], it["error"] = "done", now(), ""
        elif good and bad_login:
            # где-то опубликовалось, остальное блокирует только сломанный вход — считаем ролик опубликованным,
            # но предупреждаем, что нужно войти. Больше не переносим по кругу.
            plat = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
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
            if it["status"] == "failed":
                _notify(f"⚠️ {w['name']}: «{it.get('title') or 'ролик'}» не вышел после трёх попыток. " + "; ".join(f"{NET_NAME.get(k.split(':')[0], k)}: {v['msg'][:160]}" for k, v in bad.items()))
        item_save(w["id"], it)
        log(f"{w['name']}: публикация «{it.get('title')}» — {'ок' if ok_all else (it.get('pub_note') or it.get('error') or '')[:150]}")
    finally:
        STATE["publishing"].discard(key)


# ======================================================================= конвейер

OFFLINE = False          # нет интернета — новые этапы не начинаем (офис включит обратно сам)


def rank(it: dict) -> tuple:
    """Место в очереди, больше — раньше: сперва те, кого владелец поставил первыми (последний нажатый — самый первый),
    затем начатые — чем ближе к концу, тем раньше: ролик доделывается, а не ждёт, пока начнутся все остальные."""
    return float(it.get("top") or 0), int(it.get("stage") or 0), int(it.get("prio") or 0)


def idea_rank(x: dict) -> tuple:
    """Порядок идей, меньше — раньше: поставленные первыми, затем идеи владельца, затем по дате."""
    return -float(x.get("top") or 0), x.get("by") != "owner", x.get("created", "")


def may_start(mine: list[dict], per_day: int, backlog: int, today: str) -> tuple[bool, bool]:
    """Пора ли цеху самому начать ролик: (по одобренной идее, по идее самого цеха). mine — ролики цеха этого формата.
    Одобренная идея не ждёт ни просмотра готовых роликов, ни завтрашнего дня: прошлые сняты — начинаем следующую.
    Свои идеи цех по-прежнему начинает по счёту в день и пока на просмотре не скопилось много."""
    if per_day <= 0:
        return False, False
    made = sum(1 for i in mine if i.get("source") in ("auto", "idea") and i.get("created", "").startswith(today))
    busy = sum(1 for i in mine if i.get("status") in ("queued", "working"))
    wait = sum(1 for i in mine if i.get("status") in ("review", "owner"))
    # ролик сорвался — следующую идею сразу не берём, иначе одна и та же поломка испортит все идеи подряд
    broken = any(i.get("status") in ("failed", "needs_login") and str(i.get("updated", "")).startswith(today) for i in mine)
    return (not busy and not broken) or (made < per_day and busy < backlog), made < per_day and busy + wait < backlog


def _finish_bg(key: str, w: dict, it: dict, res: dict):
    import adbanner as banners
    try:
        finish_stage(w, it, res)
    except Exception as e:
        log(f"{w['name']}: этап не закрылся — {e}")
    finally:
        banners.BUSY.discard(key)


def tick():
    cfgv = cfg()
    if cfgv.get("WS_ENGINE", "1") == "0" or cfgv.get("WS_PAUSE_ALL") == "1" or OFFLINE:
        return
    import adbanner as banners
    par = max(1, int(cfgv.get("WS_PARALLEL", "1") or 1))
    working = 0
    queue = []
    for w in ws_list():
        for it in items(w["id"]):
            stt = it.get("status")
            if stt == "working":
                job = Path(it.get("job") or "")
                rf = job / "result.json"
                if rf.exists() and banners.active(w) and stage_needs_video(w, it["stage"]):
                    working += 1                       # баннеры ставятся минуту-другую — остальные цеха не ждут
                    key = f"{w['id']}/{it['id']}"
                    if key not in banners.BUSY:
                        banners.BUSY.add(key)
                        threading.Thread(target=_finish_bg, args=(key, w, it, rj(rf, {}) or {}), daemon=True).start()
                elif rf.exists():
                    finish_stage(w, it, rj(rf, {}) or {})
                elif not pid_alive(it.get("pid", 0)):
                    if time.time() - it.get("started", 0) > 90:
                        finish_stage(w, it, {"ok": False, "text": "процесс этапа пропал (перезагрузка ПК?) — повторю"})
                    else:
                        working += 1
                elif time.time() - it.get("started", 0) > stage_timeout(ws_for(w, it)) + 600:
                    kill_tree(it.get("pid", 0))
                    finish_stage(w, it, {"ok": False, "text": "этап завис — остановил"})
                else:
                    working += 1
                stt = it.get("status")                 # этап только что закончился: ролик сразу снова в очереди, иначе его место займёт другой
            if stt == "failed" and not it.get("limit_requeued") and _limit_reset(it.get("error") or ""):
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
            stt = it.get("status")
            if stt == "queued" and w.get("active", True):
                if it.get("retry_at") and it["retry_at"] > dt.datetime.now().isoformat(timespec="minutes"):
                    continue                           # ждём сброса лимита ИИ
                if w["stages"][it["stage"]].get("type") == "publish":
                    if not any((ws_for(w, it).get("publish") or {}).get(k) for k in NET_NAME):
                        it["status"] = "ready"         # площадки не выбраны — лежит готовым, владелец скачает сам
                        item_save(w["id"], it)
                    else:
                        it["status"], it["pub_at"] = "pub_wait", next_slot(w, it).isoformat(timespec="minutes")
                        item_save(w["id"], it)
                        if not it.get("desc_owner"):     # SMM-агент дописывает описание
                            threading.Thread(target=desc_auto, args=(w["id"], it["id"]), daemon=True).start()
                else:
                    queue.append((rank(it), it.get("updated", ""), w, it))
            elif stt == "pub_wait" and w.get("active", True) and it.get("pub_at", "") <= dt.datetime.now().isoformat(timespec="minutes"):
                if f"{w['id']}/{it['id']}" in STATE["publishing"] or pub_move(w, it):
                    continue
                threading.Thread(target=publish_item, args=(w, it), daemon=True).start()
    import ahead
    import repost
    repost.tick(ws_list())
    ahead.tick(ws_list())
    # автоматические новые ролики (идеи) для цехов своего производства
    for w in ws_list():
        # цех делает и вертикальные, и горизонтальные — у каждого формата своё количество в день и свой запас
        plan = [("9:16", int(w.get("auto_per_day") or 0)), ("16:9", int(w.get("auto_wide") or 0))] if w.get("both") else [("", int(w.get("auto_per_day") or 0))]
        if not any(n for _, n in plan) or not w.get("active", True):
            continue
        its = items(w["id"])
        today = dt.date.today().isoformat()
        for f, n in plan:
            mine = [i for i in its if not f or (fmt(w, i) == "16:9") == (f == "16:9")]
            by_idea, by_self = may_start(mine, n, int(w.get("backlog") or 2), today)
            if not by_idea and not by_self:
                continue
            mode, lst = w.get("ideas_mode") or "auto", ideas(w["id"])
            ready = [x for x in lst if x["status"] == "approved" and (not f or not x.get("format") or (x["format"] == "16:9") == (f == "16:9"))]
            if ready and by_idea:                            # сначала одобренные идеи (владельца — первыми)
                x = sorted(ready, key=idea_rank)[0]
                idea_set(w["id"], x["id"], "start", auto=True, format=f)
                it = item_get(w["id"], [i for i in ideas(w["id"]) if i["id"] == x["id"]][0]["iid"])
                queue.append((rank(it), it["updated"], w, it))
            elif ready or not by_self:
                continue
            elif mode == "auto":
                it = item_new(w["id"], "", "auto")
                if f:
                    it["format"] = f
                    item_save(w["id"], it)
                queue.append((rank(it), it["updated"], w, it))
            elif mode == "approve" and sum(1 for x in lst if x["status"] == "proposed") < 3 \
                    and ((ws_get(w["id"]) or {}).get("ideas_gen_at") or "") < (dt.datetime.now() - dt.timedelta(hours=6)).isoformat(timespec="minutes"):
                w["ideas_gen_at"] = now()
                threading.Thread(target=ideas_generate, args=(w["id"],), daemon=True).start()
                break
    queue.sort(key=lambda x: (*(-v for v in x[0]), x[1]))
    import sklad
    slots = max(0, par - working)
    why = pcload.hold(working) if slots and queue else ""     # игра или занята вся память, выделенная офису
    STATE["hold"] = why
    if why:
        slots = 0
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
        wi = ws_for(w, it)
        heavy = style_engine(wi) in ("blender", "real") and bool(
            re.search(r"анимац|монтаж|сцен|рисуй|render|blender|рендер", (s.get("name", "") + " " + s.get("do", "")).lower()))
        if is_real(wi) and stage_kind(s) in ("art", "anim") and not blender_exe() and wait_blender(w):
            continue
        if sklad.wait(wi, s):                           # нужный инструмент ещё ставится — начнём сразу после установки
            continue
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


def wait_blender(w: dict) -> bool:
    """Реалистичному мультику нужен Blender: ставим и ждём. Не встал — не держим цех, ролик выйдет в рисованном виде."""
    import sklad
    if not sklad.JOBS.get("blender"):
        log(f"{w['name']}: для реалистичного 3D ставлю Blender — этап начнётся сразу после установки")
        sklad.install("blender")
    ok = sklad.JOBS.get("blender", {}).get("state") in ("queue", "work")
    if not ok and STATE.get("blender_note") != w["id"]:
        STATE["blender_note"] = w["id"]
        _notify(f"🏭 {w['name']}: Blender не поставился, поэтому ролик выйдет рисованным. Настройки → Склад → Blender → «Починить».")
    return ok


def ws_watch_add(wid: str, url: str) -> str:
    import streams
    return streams.add(wid, url)


def ws_watch_del(wid: str, url: str) -> str:
    with LOCK:
        w = ws_get(wid)
        if not w:
            return "Нет такого цеха"
        w["watch"] = [x for x in w.get("watch", []) if x.get("url") != (url or "").strip()]
        ws_save(w)
    return "Канал убран из отслеживания"


def watch_tick():
    """Отслеживаемые каналы цехов: новый выпуск или законченная трансляция → новый ролик в цехе (по ссылке)."""
    import streams
    with LOCK:
        jobs = [(w["id"], list(w.get("watch") or [])) for w in ws_list() if w.get("watch") and w.get("active", True)]
    for wid, watch in jobs:
        streams.check(wid, watch)


def loop():
    ensure_tools()
    try:
        migrate_styles()
    except Exception as e:
        log(f"стили цехов: {e}")
    import learn
    import streams
    streams.start()
    learn.start()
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
            import sklad
            sklad.auto()
        except Exception:
            pass
        try:
            import payouts
            payouts.tick()
        except Exception as e:
            log(f"выплаты: {str(e)[:150]}")
        if time.time() - STATE.get("clean_at", 0) > 1200:
            STATE["clean_at"] = time.time()
            try:
                clean_published()
            except Exception as e:
                log(f"автоочистка: {str(e)[:150]}")
        time.sleep(15)


def setup(ns: dict):
    O.clear()
    O.update(ns)


def start():
    if STATE["started"]:
        return
    STATE["started"] = True
    WS.mkdir(exist_ok=True)
    for w in ws_list():                                # офис закрыли, пока художник рисовал героя, — не ждём его вечно
        h = w.get("hero") or {}
        for x in [h, *(h.get("looks") or {}).values()]:
            if x.get("busy"):
                x.update(busy=False, status="none", note="Рисование прервалось — нажми «Нарисовать» ещё раз")
                ws_save(w)
    threading.Thread(target=loop, daemon=True).start()


# ======================================================================= действия владельца

def fix_notify(w: dict, it: dict, phase: str):
    try:
        O["notify_fix"](w, it, phase)
    except Exception:
        pass


def action(wid: str, iid: str, act: str, text: str = "", src: str = "office", ai: dict | None = None, style: str | None = None,
           first: bool = False, format: str = "") -> str:
    warn = ""
    if iid and act in ("pub_time", "publish_now", "redo", "back", "restart", "stop", "delete", "format"):
        import ahead
        warn = ahead.note(item_get(wid, iid) or {})
    return _action(wid, iid, act, text, src, ai, style, first, format) + warn


def _action(wid: str, iid: str, act: str, text: str, src: str, ai: dict | None, style: str | None, first: bool, format: str = "") -> str:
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
            if first:
                it["top"] = time.time()
            if ai is not None:
                it["ai"] = ai_clean(ai)
            if style in STYLE_IDS:
                it["style_preset"] = style
            if format in FORMATS:
                it["format"] = format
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
        if act in ("first", "first_off"):   # вперёд всей очереди и обратно; место держится до конца ролика
            if st_ in ("done", "ready", "pub_wait"):
                return "Ролик уже готов — очередь ему не нужна"
            it.pop("top", None)
            if act == "first":
                it["top"] = time.time()
            wj(item_dir(wid, iid) / "item.json", it)     # не item_save: «обновлён» решает порядок остальных
            if act == "first_off":
                return "Ролик снова в общей очереди"
            if not w.get("active", True):
                return "Ролик первый в очереди, но цех на паузе — включи цех"
            if st_ == "paused":
                return "Ролик первый в очереди, но остановлен — нажми «Продолжить»"
            if st_ in ("review", "owner", "failed", "needs_login"):
                return "После твоего решения ролик пойдёт первым"
            if it.get("retry_at") and it["retry_at"] > dt.datetime.now().isoformat(timespec="minutes"):
                return f"Ролик первый в очереди. Сейчас лимит ИИ — продолжит после {it['retry_at'][11:16]}"
            return "Ролик первый" + (" и уже в работе — следующие этапы тоже вне очереди" if st_ == "working"
                                     else " в очереди — начнётся, как только закончится текущий этап")
        if act == "style":              # свой стиль рисовки у этого ролика ("" — как в цехе)
            if st_ == "working":
                return "Сейчас идёт этап — поменяй стиль, когда он закончится, или поставь ролик на паузу"
            it.pop("style_preset", None)
            if style in STYLE_IDS:
                it["style_preset"] = style
            kinds = [stage_kind(s) for s in w["stages"]]
            si = next((i for i, k in enumerate(kinds) if k in ("art", "anim")), len(kinds))
            back = it["stage"] > si and st_ not in ("done", "ready", "pub_wait")
            if back:                                    # картинка уже нарисована по-старому — рисуем заново, сценарий остаётся
                it.update(stage=si, status="queued", tries=0, error="", prio=1)
                it.pop("qc_redo", None)
                it.pop("script_redo", None)
            item_save(wid, it)
            nm = f"Стиль ролика — «{style_name(style)}»" if style in STYLE_IDS else "Стиль ролика — как в цехе"
            return nm + (f". Вернул на этап «{w['stages'][si]['name']}», сценарий остаётся" if back else "")
        if act == "format":             # вертикальное ↔ горизонтальное у одного ролика
            if format not in FORMATS:
                return "Такого формата нет"
            if st_ == "working":
                return "Сейчас идёт этап — поменяй формат, когда он закончится, или поставь ролик на паузу"
            if any(v.get("ok") for v in (it.get("pub") or {}).values()):
                return "Ролик уже опубликован — для другого формата создай новый"
            if fmt(w, it) == format:
                return f"Видео и так {FORMATS[format][3]}"
            it["format"] = format
            it.pop("fmt_redo", None)
            kinds = [stage_kind(s) for s in w["stages"]]
            si = next((i for i, s in enumerate(w["stages"]) if kinds[i] in ("art", "anim") or stage_needs_video(w, i)), len(kinds))
            back = it["stage"] > si or it["stage"] == si and st_ in ("review", "failed")
            if back:                                    # кадр уже собран под прежний размер — собираем заново, сценарий и озвучка остаются
                it.update(stage=si, status="queued", tries=0, error="", prio=1)
                for k in ("qc_redo", "pub_at", "pub_fixed", "retry_at", "done_at"):
                    it.pop(k, None)
                d = item_dir(wid, iid)
                old = d / ".job" / "old_format"
                it.pop("ad", None)
                it.pop("cover_owner", None)
                for f in [*finals(wid, iid), *(d / "orig").glob("final*.mp4"), *d.glob("cover*.*")]:
                    if f.exists():                      # прежнее видео не теряем, но и за новое его не примут
                        old.mkdir(parents=True, exist_ok=True)
                        f.replace(old / f.name)
            item_save(wid, it)
            return f"Видео будет {FORMATS[format][3]}" + (f". Вернул на этап «{w['stages'][si]['name']}», сценарий остаётся" if back else "")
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
        if act == "ahead_now":          # поставить в расписание соцсетей, не дожидаясь очереди попыток
            import ahead
            return ahead.push(wid, iid)
        if act == "publish_now":
            if w["stages"][it["stage"]].get("type") != "publish" and st_ not in ("ready", "done"):
                return "Ролик ещё не дошёл до публикации"
            it.update(status="pub_wait", pub_at=now()[:16], pub_now=now()[:16], tries=0)
            item_save(wid, it)
            return "Публикую в ближайшую минуту"
        if act == "start":
            if text.strip():
                it["brief"] = text.strip()[:4000]
                if not it.get("title"):
                    it["title"] = it["brief"].split("\n")[0][:60]
            it.update(status="queued", tries=0, prio=1, error="")
            if first:
                it["top"] = time.time()
            if ai is not None:
                it["ai"] = ai_clean(ai)
            if style in STYLE_IDS:
                it["style_preset"] = style
            if format in FORMATS:
                it["format"] = format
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

def design(text: str, base: str = "", ws: str = "", ex: str = "") -> str:
    jid = uuid.uuid4().hex[:8]
    STATE["designs"][jid] = {"state": "working", "started": time.time()}
    w = ws_get(ws) if ws else None
    threading.Thread(target=_redesign if w else _design, args=(jid, text, w if w else base, ex), daemon=True).start()
    return jid


NET_RX = {"tiktok": r"тик[\s-]?ток|тікток|tik[\s-]?tok|\bтт\b|\btt\b", "youtube": r"ютуб|ютюб|youtube|\byt\b|shorts|шортс|\bют\b",
          "instagram": r"инст[аеуы]|інст[аеуи]|insta|reels|рилс|рілс|\biг\b|\big\b", "facebook": r"фейсбу[кц]|facebook|\bфб\b|\bfb\b"}
ALL_NETS_RX = r"(?:везде|всюду|усюди|(?:все|всех|всем|всі|всіх|усі|усіх)\s+(?:\w+\s+)?(?:площадк|соц|сет|мереж|платформ)|кажд\w+ (?:площадк|соц|платформ))"
NOT_RX = r"(?:\bне\b|\bбез\b|кроме|окрім|крім|убери|прибери|отключи|вимкни|удали|перестань|хватит)[^.,;\n]{0,25}$"


def nets_said(text: str) -> dict:
    """Что владелец сам сказал о площадках: {"instagram": True, "tiktok": False}. Чего нет в ответе — о том не говорил."""
    t, out = (text or "").lower(), {}
    for k, rx in NET_RX.items():
        for m in re.finditer(rx, t):
            head = re.split(r"[.,;\n]", t[:m.start()])[-1]          # «убери ютуб», «не в тикток»; «кроме тиктока и ютуба»
            neg = re.search(NOT_RX, t[:m.start()][-40:]) or re.search(r"(?:кроме|окрім|крім|убери|прибери|отключи|вимкни)\b", head)
            yes = re.search(r"\bтолько\b|\bлише\b|\bтільки\b", head)
            out[k] = not (neg and not yes)
    if re.search(ALL_NETS_RX, t):
        for k in NET_RX:
            out.setdefault(k, True)
    elif any(out.values()) and re.search(r"только|лише|тільки", t):
        for k in NET_RX:
            m = re.search(r"(?:только|лише|тільки)[^.;\n]{0,60}", t)
            if m and any(re.search(NET_RX[x], m[0]) for x in NET_RX):    # «только в Инстаграм» — остальные точно нет
                out.setdefault(k, False)
    return out


_FORMAT_DOC = """"format" — "9:16" вертикальные видео | "16:9" горизонтальные | "1:1" квадратные | "both" цех делает отдельно вертикальные и отдельно горизонтальные. Владелец о формате не сказал — "9:16".
При "both": "auto_per_day" — сколько вертикальных в день, "auto_wide" — сколько горизонтальных, "duration_wide" — длительность горизонтальных, если названа отдельно;
"publish.only" — {"youtube":"wide","tiktok":"tall"}, если соцсеть нужна только для одного формата; соцсеть, куда идут оба формата («вертикальные в TikTok и YouTube, горизонтальные только в YouTube» — это YouTube), сюда не пиши. "publish.times_wide" — ["HH:MM"], если время выхода горизонтальных названо отдельно («вертикальные в 18:00, горизонтальные в 19:00» — это "times":["18:00"], "times_wide":["19:00"]); иначе не указывай.
В "do" этапов размер кадра не пиши: его подставляет офис для каждого ролика."""
_BANNER_DOC = """"banners" — баннеры и рекламные вставки, если владелец о них говорит (не говорит — пустой список). Вставляет их сам офис после монтажа, ЭТАП ДЛЯ ЭТОГО НЕ НУЖЕН и
в "do" о них не пиши. Правило: {"name":"коротко","kind":"insert"|"overlay","on":true, …}.
 insert — картинка или клип на весь экран МЕЖДУ фрагментами основного видео: "at":"middle" (в середине; "count": сколько раз, равномерно) | "every" ("every": каждые N секунд) |
 "start" | "end" | "time" ("sec": секунда); "dur": сколько секунд показывать (картинка — обычно 3–5; 0 — клип целиком); "sound": звук клипа.
 overlay — баннер ПОВЕРХ видео: "pos":"top"|"bottom"|"center"|"tl"|"tr"|"bl"|"br"|"seam", "size": ширина в % кадра, "from": с какой секунды, "show": сколько секунд (0 — до конца).
 "text": если владелец назвал слова баннера, но не говорил про свою картинку или видео — офис сам нарисует табличку с этим текстом; иначе "" — файл владелец загрузит в настройках цеха.
 Числа, которых владелец не назвал, выбирай умеренно: одна вставка в середине, 4 секунды.
 Обязательная надпись в кадре (ник, ссылка на канал, «в видео должно быть указано …») — тоже overlay на весь ролик с этим текстом в "text": так она точно будет в каждом ролике.
 В вертикальных нарезках стримов (вебка сверху, игра снизу) ставь её "pos":"seam", "size":50 — аккуратная подпись на стыке вебки и игры."""
_TASK_DOC = """"publish.must" — строка, которая по словам владельца ОБЯЗАНА быть в описании каждого ролика («в описании указать „Twitch: ник“»), дословно; офис сам следит, чтобы она там была. Не требует — "".
"publish.hashtags" — обязательные хэштеги владельца, все, как он их написал.
"sources" — каналы Twitch или YouTube, которые владелец назвал как источник записей: полные ссылки (https://www.twitch.tv/ник, https://www.youtube.com/@имя). Офис сам следит за ними:
 закончилась трансляция или вышел выпуск — цех сразу берёт запись в работу. Назван источник — "inputs.watch" и "inputs.links" true. Каналов не называл — [].
"payout" — если владелец прислал задание с оплатой за просмотры: {"days": за сколько дней после публикации считают (нет срока — 0), "tiers":[{"views":50000,"pay":"1 800 UC"}, …] все пороги,
 "to":"кому писать за выплатой, @ник","send":["что прислать", …]}. Офис сам следит за просмотрами и напомнит забрать выплату, ЭТАП ДЛЯ ЭТОГО НЕ НУЖЕН. Нет оплаты — null.
"live" — true, ТОЛЬКО если владелец просит делать нарезки прямо во время эфира, не дожидаясь конца; false — просит перестать; не говорил об этом — null. Офис сам следит за эфиром Twitch и YouTube, ЭТАП ДЛЯ ЭТОГО НЕ НУЖЕН.
"cuts" — ТОЛЬКО если владелец просит несколько роликов с одной записи (стрима, выпуска) или список нарезанных стримов с возможностью сделать из них ещё: {"n": сколько роликов с одной записи, не назвал — 0}.
 Офис сам разложит ролики по отдельным карточкам, покажет вверху цеха список записей и кнопку «Ещё ролики», ЭТАП ДЛЯ ЭТОГО НЕ НУЖЕН. Просит убрать — {"off": true}. Не просил — null.
"tools" — id инструментов склада, без которых этот цех не сможет работать (в том числе из списка «поставлю сам»); только нужные, обычно 2–6.
 Запреты и условия задания (накрутка, перезаливы, чужие клипы, срок годности записи, что должно быть в кадре) запиши в "style" — их увидит каждый сотрудник."""


def _strict(text: str, data: dict, cur: dict | None = None) -> dict:
    """ИИ-архитектор любит добавить от себя — оставляем ровно то, о чём сказал владелец."""
    import cuts
    import payouts
    import streams
    said, p = nets_said(text), data.get("publish") if isinstance(data.get("publish"), dict) else {}
    old = (cur or {}).get("publish") or {}
    want, p = p, {k: v for k, v in p.items() if k in ("times", "times_wide", "window", "hashtags", "only", "must") and v}
    if cur is None and p.get("must") and not all(x in text.lower() for x in re.findall(r"[\w@.]{4,}", str(p["must"]).lower())):      # строку владелец не диктовал
        p.pop("must")
    for k in NET_RX:                               # площадку не назвали — она не появится и не пропадёт
        p[k] = bool(old.get(k)) if cur is not None and k not in said else bool(want.get(k)) and (cur is not None or said.get(k, False))
    if p["instagram"] and not old.get("instagram_agent"):
        p["instagram_agent"] = "self"
    data["publish"] = p
    st_ = [s for s in data.get("stages") or [] if isinstance(s, dict) and str(s.get("name") or "").strip()]
    pub = [s for s in st_ if s.get("type") == "publish"] or [dict(PUBLISH)]
    data["stages"] = [s for s in st_ if s.get("type") != "publish"] + pub[:1]           # публикация одна и последняя
    if data.get("ideas_mode") not in IDEAS_MODES:
        data.pop("ideas_mode", None)
    data["banners"] = data["banners"] if isinstance(data.get("banners"), list) else [] if cur is None else None
    if data["banners"] is None:
        data.pop("banners")
    src = [n["url"] for u in (data.get("sources") if isinstance(data.get("sources"), list) else []) if (n := streams.norm(str(u)))["kind"] in ("twitch", "youtube")
           and n["name"].lstrip("@").lower() in text.lower()]                  # канал, которого в описании нет, архитектор выдумал
    if not src and cur is None and (data.get("inputs") or {}).get("watch"):
        src = streams.said(text)
    data["sources"] = list(dict.fromkeys(src))[:5]
    if data["sources"]:
        data["inputs"] = {"links": True, "watch": True}
    data["payout"] = payouts.clean(data.get("payout")) if re.search(r"\d", text) else {}
    if cur is not None and not data["payout"]:
        data.pop("payout")                                                     # не просили — условия выплат остаются как были
    if not isinstance(data.get("live"), bool) or not streams.AIR_RX.search(text):
        data.pop("live", None)
    data["cuts"] = cuts.said(text, data.get("cuts"))
    if not data["cuts"]:
        data.pop("cuts")
    data["tools"] = [str(t) for t in data.get("tools") or [] if re.fullmatch(r"\w{2,30}", str(t))][:20] if isinstance(data.get("tools"), list) else []
    if cur is not None and not data["tools"]:
        data.pop("tools")
    for k in ("does", "skips", "changes", "missing"):
        data[k] = [x for x in data.get(k) or [] if x] if isinstance(data.get(k), list) else []
    return data


def _with_plan(w: dict) -> dict:
    """К ответу архитектора: что офис поставит со склада сразу после «Создать цех»"""
    import sklad
    w["install"] = [x for x in sklad.lack(w) if x["state"] != "ok"]
    ids = {x["id"] for x in w["install"]}
    w["missing"] = [m for m in w.get("missing") or [] if not (isinstance(m, dict) and str(m.get("name") or "").lower() in {i.lower() for i in ids})]
    try:                                                              # что будет работать и что ещё можно подключить — одним списком
        import shelf
        w["kitplan"] = shelf.plan(w)
    except Exception as e:
        log(f"склад: подсказка к новому цеху не вышла — {type(e).__name__}: {str(e)[:80]}")
    return w


def _more_tools() -> str:
    import sklad
    t = sklad.more_text()
    return f"""
Этого на складе ещё нет, но офис поставит сам сразу при создании цеха — смело закладывай, если цеху нужно (id впиши в "tools", в "missing" не пиши):
{t}
""" if t else ""


_NUM = re.compile(r"(\d+(?:[.,]\d+)?)\s*([^\W\d_]{2,})")


def _nums(text) -> set:
    """Числа с единицей: «5 дней» → ("5", "дн"). По ним видно, какое правило поменялось."""
    return {(n.replace(",", "."), "дн" if u.lower().startswith(("дн", "ден")) else u.lower()[:4]) for n, u in _NUM.findall(str(text or ""))}


def _rule_texts(w: dict) -> dict:
    return {("", k): str(w.get(k) or "") for k in ("goal", "style", "bible")} | {("stage", s.get("key") or str(i)): str(s.get("do") or "") for i, s in enumerate(w.get("stages") or []) if isinstance(s, dict)}


def _replaced(old: dict, new: dict) -> tuple[set, set]:
    """Что поменялось в правилах цеха: (прежние числа, вместо которых встали другие; единицы, у которых появилось новое число)"""
    a, b, gone, fresh = _rule_texts(old), _rule_texts(new), set(), set()
    for k in a.keys() & b.keys():
        was, now_ = _nums(a[k]), _nums(b[k])
        units = {u for _, u in now_ - was}
        gone |= {x for x in was - now_ if x[1] in units}
        fresh |= units
    return gone, fresh


def _leftover(old: dict, new: dict, exact: bool = False) -> list[tuple]:
    """Строки, где осталось прежнее число: правило поменяли в одном месте цеха, а в другом забыли. [(где, номер строки, строка)]"""
    gone, fresh = _replaced(old, new)
    a, out = _rule_texts(old), []
    newest = set().union(*(_nums(t) - _nums(a.get(k, "")) for k, t in _rule_texts(new).items() if k in a), set())
    for k, t in _rule_texts(new).items():
        for i, ln in enumerate(t.splitlines()):
            n = _nums(ln)
            if n & gone or not exact and any(u in fresh and (x, u) not in newest for x, u in n) and not n & newest:
                out.append((k, i, ln))
    return out


def _sync_rules(text: str, w: dict, data: dict):
    """Архитектор порой меняет правило в стиле, а в задаче этапа оставляет старое — и цех работает по старому. Находим такие строки, просим поправить,
    а что осталось — честно пишем в список изменений."""
    old = {**w, "bible": bible(w["id"])}
    view = lambda: {**old, **{k: data[k] for k in ("goal", "style", "bible", "stages") if k in data}}                      # noqa: E731
    left = _leftover(old, view())[:20]
    if left:
        try:
            ans = O["_json_from"](O["_claude"](f"""В цехе (конвейер видео) владелец попросил поменять настройку. Его слова:
{text[:2000]}

Уже поменяли: {json.dumps(data.get("changes") or [], ensure_ascii=False)[:1500]}
Стиль цеха теперь: {str(view().get("style") or "")[:3000]}

В этих строках могло остаться прежнее правило:
{chr(10).join(f"{i}. {x[2]}" for i, x in enumerate(left))}

Если строка противоречит новой настройке — исправь в ней только это, остальное слово в слово. Если она о другом — не трогай.
Ответь ТОЛЬКО JSON: {{"lines": [{{"i": номер, "text": "исправленная строка"}}]}} — только исправленные строки, нет таких — пустой список.""", [], BASE, 240, light=False))
            for x in (ans.get("lines") if isinstance(ans, dict) else None) or []:
                i, t = x.get("i"), " ".join(str(x.get("text") or "").split("\n")).strip()
                if not isinstance(i, int) or not 0 <= i < len(left) or not t:
                    continue
                (kind, key), n, _ = left[i]
                box = next((s for j, s in enumerate(data["stages"]) if (s.get("key") or str(j)) == key), None) if kind else data
                f = "do" if kind else key
                if box is None:
                    continue
                ls = str(box.get(f) if f in box else view().get(f) or "").splitlines()
                if n < len(ls):
                    ls[n] = t
                    box[f] = "\n".join(ls)
        except Exception as e:
            log(f"цех {w['id']}: сверка правил не вышла — {type(e).__name__}: {str(e)[:100]}")
    names = {s.get("key") or str(i): s.get("name") for i, s in enumerate(data.get("stages") or [])}
    for (kind, key), _, ln in _leftover(old, view(), exact=True)[:4]:
        data.setdefault("changes", []).append(f"⚠ Проверь, здесь осталось прежнее число{f' (этап «{names.get(key)}»)' if kind else ''}: {ln.strip()[:200]}")


def _redesign(jid: str, text: str, w: dict, ex: str = ""):
    """Доработка уже существующего цеха по описанию владельца: меняем только то, о чём просят."""
    import adbanner as banners
    import examples
    keys = ("name", "emoji", "goal", "style", "format", "duration", "duration_wide", "lang", "auto_per_day", "auto_wide", "ideas_mode", "stages", "publish", "inputs", "banners", "payout", "cuts", "tools")
    cur = {k: w.get(k) for k in keys}
    cur["format"] = "both" if w.get("both") else fmt(w)
    cur["publish"] = {k: v for k, v in (w.get("publish") or {}).items() if k != "instagram_agent"}
    cur["banners"] = [{k: v for k, v in b.items() if k not in ("where", "file", "video")} for b in banners.view(w)]
    cur["sources"] = [c.get("url") for c in w.get("watch") or []]
    prompt = f"""Ты — архитектор ИИ-студии. У владельца уже работает цех (конвейер видео). Он хочет его доработать.
Внеси ТОЛЬКО те изменения, о которых он просит (и то, что из них неизбежно следует) — остальное оставь как было,
слово в слово. Одно правило часто записано в нескольких местах (goal, style, "do" разных этапов, библия): меняешь число или
условие — поменяй его ВЕЗДЕ, этап работает по своему "do". Ничего не «улучшай» заодно: лишний этап, площадка или правило — ошибка. У существующих этапов сохраняй поле "key",
у существующих баннеров — "id". Новым этапам придумай новый key латиницей.
Этапы выполняет ИИ (Claude Code) на ПК владельца, пользуясь ТОЛЬКО этим складом инструментов:
{tools_text()}
{_more_tools()}Нельзя: платные сервисы, которых нет на складе; чужой контент без прав; нейросетевое видео — анимацию делаем кодом.
Если нужен инструмент, которого нет, — укажи его в "missing" (название и зачем). Последний этап — публикация (type "publish").

Текущий цех (JSON):
{json.dumps(cur, ensure_ascii=False)[:14000]}

Текущая библия цеха:
{bible(w["id"])[:3000]}

"inputs" — какие поля нужны владельцу в форме «Новый ролик»: {{"links": bool, "watch": bool}}. links — поле для ссылок
на чужие видео (YouTube и др.), только если цех режет/обрабатывает видео по ссылкам; watch — слежка за каналами Twitch и YouTube
(закончилась трансляция или вышел выпуск — цех сам берёт в работу). Если цех работает с СОБСТВЕННЫМИ видео/фото владельца (он загружает файлы) или
придумывает ролики сам — оба false. Файлы владелец может загрузить всегда.
"ideas_mode": "auto" цех придумывает и делает сам, "approve" предлагает владельцу, "mine" только идеи владельца, "off" идеи не нужны (нарезки, обработка).
{_FORMAT_DOC}
{_BANNER_DOC}
{_TASK_DOC}
{examples.design_prompt(ex)}
Что хочет владелец:
{text[:4000]}

Ответь ТОЛЬКО JSON того же вида, что текущий цех (все поля, включая неизменённые), плюс
"bible" (полная, если меняешь; иначе не указывай), "missing":[{{"name","why"}}] и
"changes": ["коротко {i18n.answer()}, что именно поменял — 1 строка на изменение"]."""
    try:
        out = O["_claude"](prompt, ["WebSearch"] + (["Read"] if examples.frames(ex) else []), BASE, 600, light=False)
        data = O["_json_from"](out)
        if not isinstance(data, dict) or not data.get("stages"):
            raise ValueError("архитектор вернул пустой ответ — попробуй описать по‑другому")
        look = str(data.get("look") or "")[:6000] if examples.frames(ex) else ""
        data = {k: v for k, v in _strict(text, data, w).items() if k in keys + ("bible", "missing", "changes", "sources")}      # героя и стиль рисовки меняют отдельно
        _sync_rules(text, w, data)
        if "banners" in data:                      # показываем владельцу, что и куда встанет, и чего не хватает
            bs = banners.clean(data["banners"], w.get("banners"))
            data["banners"] = [dict(b, where=banners.where(b), need=not (b["file"] or b["text"])) for b in bs]
        if look:
            data.update(ex=ex, look=look)
        data["install"] = _with_plan({**w, **data})["install"]
        STATE["designs"][jid] = {"state": "ok", "data": data}
    except Exception as e:
        STATE["designs"][jid] = {"state": "error", "msg": str(e)[:300]}


def _design(jid: str, text: str, base: str, ex: str = ""):
    import adbanner as banners
    import examples
    tpl = TEMPLATES.get(base)
    toon = base == "cartoon" or bool(re.search(r"мульт(?!и-?(?:язы|медиа|форм))|анимац|анімац|аниме|аніме|cartoon|anime|pixar|пиксар|стикман|3d|3д", text.lower()))
    if tpl:
        start = f"""Владелец выбрал основу — «{tpl['name']}». Возьми из неё только то, что подходит под описание; что описанию не нужно — выброси, чего не хватает — добавь.
Описание главнее основы. Основа:
{json.dumps({k: tpl[k] for k in ("name", "emoji", "goal", "format", "duration", "auto_per_day", "stages")}, ensure_ascii=False)[:5000]}"""
    else:
        start = """Готовой основы нет: собери цех с нуля под это описание, не под образец. Вид одного этапа (только форма, не содержание):
{"key":"латиницей","name":"…","who":"должность","emoji":"…","do":"подробная инструкция","approve":false,"type":"ai","persona":""}"""
    live_ = (" Самая красивая картинка — «живые кадры» (рисует ИИ-художник, движок оживляет; бери, когда владелец хочет красиво, как в большом мультфильме, картиной, войлоком или книжной иллюстрацией): "
             + ", ".join(x["id"] + "=" + x["name"].lower() for x in STYLE_PRESETS if x["engine"] == "live") + ".") if painter() else ""
    cartoon = f"""
"style_preset" — стиль мультиков.{live_} Рисованные, быстрый движок со склада (toon.py): {', '.join(x['id'] + '=' + x['name'].lower() for x in STYLE_PRESETS if x['engine'] == 'toon')}.
Объёмный мультик, «как в кино», «реалистичный», «3D», «Pixar» — "real" (движок film3d.py: Blender внутри, те же этапы, что у рисованных; рендер долгий, лучше с видеокартой).
Прочие 3D-стили (сцены Blender пишет сам ИИ; только если владелец прямо просит такой вид): {', '.join(x['id'] + '=' + x['name'].lower() for x in STYLE_PRESETS if x['engine'] == 'blender')}. По умолчанию classic.
Для мультиков (рисованных и real) обычно нужны этапы: идея, сценарий, персонажи и сцены, озвучка (если герои говорят), анимация и монтаж — рисует toon.py или film3d.py, а не Pillow/SVG и не свои сцены Blender.
Идею или сценарий даёт сам владелец — этап идеи не нужен.
"hero" — {{"on": true, "name": "…", "desc": "внешность, одежда, характер"}}, если владелец говорит о постоянном герое/маскоте; иначе {{"on": false}}.""" if toon else """
"style_preset" не указывай, "hero" — {"on": false}: это не мультики."""
    prompt = f"""Ты — архитектор ИИ-студии. Владелец описал, какой цех (производственный конвейер видео) ему нужен.
Собери цех РОВНО по описанию. Это не шаблон «для всех»: у другого описания был бы другой цех.

# Главное правило — ничего лишнего
- Каждый этап, площадка, настройка должны следовать из слов владельца. Не можешь показать, из каких слов, — не добавляй.
- Этапов столько, сколько нужно работе, не больше: просит только нарезки — значит скачать/взять видео, выбрать моменты, нарезать; без идей, сценария, озвучки, персонажей.
  Просит обработать свои видео — без поиска тем. Не просит озвучку, субтитры, музыку, обложку «в стиле» — не обещай их в инструкциях.
- Площадки — только названные. «Только в Инстаграм» — только instagram, и в целях, инструкциях, описаниях роликов ни слова про другие. Не названы — все false.
- Владелец может прислать чужое задание целиком (объявление, конкурс, условия выплат). Тогда цех делает то, что нужно исполнителю этого задания: каждое требование должно найти своё место в цехе.
- Не придумывай за владельца нишу, героев, частоту, время, хэштеги, стиль. Чего он не сказал и без чего можно работать — оставь пустым; коротко отметь в "skips".
- Инструкции "do" пиши под ЭТОТ цех: его тема, длина, язык, тон, площадка, — а не общими словами.

{start}

# Как устроен цех
Этапы идут по порядку, у каждого — сотрудник (имя-должность), эмодзи и подробная инструкция «do» (что сделать, из каких файлов прошлых этапов,
какие файлы оставить следующему; финальный этап монтажа делает final.mp4, cover.jpg и publish.json). Этапы выполняет ИИ (Claude Code) на ПК владельца, пользуясь ТОЛЬКО этим складом инструментов:
{tools_text()}
{_more_tools()}
Нельзя: платные сервисы, которых нет на складе; чужой контент без прав; нейросетевое видео (нет такой видеокарты) — мультики делают движки со склада, графику и титры — Remotion.
Если владельцу явно нужен инструмент, которого нет, — укажи его в "missing" (название и зачем), но цех спроектируй из того, что есть.
"approve": true — после этапа ждать владельца. Сказал, где хочет проверять, — ровно там; просил публиковать без него — нигде; не говорил — один раз, на готовом видео.
Каждому ИИ-этапу можно дать "persona" — id специалиста из библиотеки, если его методика правда нужна:
{'; '.join(a['id'] + ' — ' + a['name'] for a in agency_index())}
Последний этап — публикация: {{"key":"publish","name":"Публикация","who":"Публикатор","emoji":"📤","type":"publish"}}.
"auto_per_day" — сколько роликов в день цех начинает сам: число от владельца; не говорил о частоте — 0.
"publish.times" — точное время выхода, если владелец назвал; иначе не указывай.
"publish.window" — {{"from":"HH:MM","to":"HH:MM"}}, если владелец назвал промежуток («с 10 до 22») или просит, чтобы офис сам выбирал лучшее время (границ не назвал — с 09:00 до 23:00). Тогда times не указывай.
"inputs" — какие поля нужны владельцу в форме «Новый ролик»: {{"links": bool, "watch": bool}}. links — поле для ссылок
на чужие видео (YouTube и др.), только если цех режет/обрабатывает видео по ссылкам; watch — слежка за каналами Twitch и YouTube
(закончилась трансляция или вышел выпуск — цех сам берёт в работу), если владелец этого хочет или назвал канал, из которого делать нарезки. Работает с СОБСТВЕННЫМИ видео/фото или придумывает ролики сам — оба false. Файлы владелец может загрузить всегда.
"ideas_mode" — откуда берутся идеи: "auto" (цех придумывает и делает сам), "approve" (агенты предлагают, владелец одобряет — если хочет контролировать темы),
"mine" (только идеи владельца), "off" (идеи не нужны: нарезки, обработка готовых видео).
"style" — постоянные правила стиля, "bible" — стартовая библия (персонажи, мир, тон) — только из того, что описал владелец.{cartoon}
Озвучку этапы делают только через tts.py со склада (голоса владелец выберет на слух в «Голосах цеха»). Если по описанию в роликах должна звучать НОВАЯ речь (диктор, закадровый голос,
персонажи говорят) — отдельный этап: "name":"Озвучка", "who":"Актёр озвучки", "emoji":"🎙", в "do" — озвучить реплики через tts.py голосами цеха и сложить файлы для монтажа.
Речи нет или она уже есть в исходном видео — этапа озвучки быть не должно.
{_FORMAT_DOC}
{_BANNER_DOC}
{_TASK_DOC}

"lang" — язык роликов кодом: ru, uk (украинский), en… Владелец назвал язык — его; не назвал — "{i18n.ui_lang()}".
Поля name, goal, style, bible, does, skips, названия этапов и сотрудников и "do" пиши {i18n.answer()}.

{examples.design_prompt(ex)}
# Описание владельца
{text[:6000]}

Перед ответом перечитай описание и проверь: всё ли из него есть в цехе и нет ли в цехе того, о чём владелец не говорил. Лишнее убери.
Ответь ТОЛЬКО JSON: {{"name","emoji","goal","style","format","duration","duration_wide","lang","auto_per_day","auto_wide","inputs","ideas_mode","hero","stages":[…],
"style_preset","bible","banners":[…],"missing":[{{"name","why"}}],"publish":{{"tiktok":bool,"youtube":bool,"instagram":bool,"facebook":bool,"only":{{}},"times":["HH:MM"],"times_wide":["HH:MM"],"window":{{"from","to"}},"hashtags","must"}},
"sources":[…],"payout":{{…}}|null,"cuts":{{"n"}}|null,"live":bool|null,"tools":["id"],
"does":["что цех будет делать — короткими строками, словами владельца"],"skips":["чего в цехе нет, потому что об этом не просили, или что осталось уточнить — до 4 строк"]}}"""
    try:
        out = O["_claude"](prompt, ["WebSearch"] + (["Read"] if examples.frames(ex) else []), BASE, 600, light=False)
        data = O["_json_from"](out)
        if not isinstance(data, dict) or not data.get("stages"):
            raise ValueError("архитектор вернул пустой ответ — попробуй описать по‑другому")
        data = _strict(text, data)
        if not toon:
            data.pop("style_preset", None)
            data["hero"] = {"on": False}
        data["banners"] = [dict(b, where=banners.where(b), need=not b["text"]) for b in banners.clean(data["banners"])]
        data["look"] = str(data.get("look") or "")[:6000] if examples.frames(ex) else ""
        data["ex"] = ex if data["look"] or examples.frames(ex) else ""
        STATE["designs"][jid] = {"state": "ok", "data": _with_plan(data)}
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
    import streams
    import cuts
    import payouts
    import sklad
    out, tools = [], tools_all()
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
            bible_size=len(bible(w["id"])), style_now=style_preset_of(w)["id"] if _is_cartoon(w) else "",
            chan=O["chan_of"](w), lack=sklad.lack(w, tools), pay=payouts.view(w), cut=cuts.view(w), watch=streams.view(w)))
    agents = []
    for a in _agents():
        agents.append({"id": a["id"], "name": a["name"], "type": a.get("type"), "instagram": a.get("instagram", "")})
    return {"workshops": out, "agents": agents, "owner": (O["BASE"] / "license_private.key").exists(),
            "personas": [{"id": a["id"], "name": a["name"], "emoji": a["emoji"]} for a in agency_index()], "templates": {k: {x: v[x] for x in ("name", "emoji", "about")}
                                                              for k, v in TEMPLATES.items()},
            "setup": STATE["setup"], "msg": STATE["msg"], "tools": tools,
            "install": STATE.get("install", ""), "tooltest": STATE.get("tooltest", ""),
            "first_run": not out and not agents}


def ws_next(wid: str) -> dict:
    """Что сейчас в цехе и что нажать — для страницы цеха"""
    import nextstep
    import sklad
    w = ws_get(wid)
    return nextstep.of(w, [i for i in items(wid) if not i.get("draft")], sklad.lack(w), O["chan_of"](w), STATE.get("hold") or "") if w else {}


def ws_items_view(wid: str, limit: int = 60) -> list[dict]:
    import ahead
    import chan_stats
    out, w = [], ws_get(wid) or {}
    st, seen = ahead.state(wid), chan_stats.clip_views(wid)
    for i in items(wid)[:limit]:
        x = {k: i.get(k) for k in ("id", "title", "brief", "stage", "status", "created", "updated", "error", "source",
                                   "pub_at", "pub", "done_at", "retry_at", "top", "prio", "more")}
        x["format"] = fmt(w, i)
        x["nets"] = ahead.plan(w, i, st)
        x["finals"] = [f.name for f in finals(wid, i["id"])]
        x["cover"] = (item_dir(wid, i["id"]) / "cover.jpg").exists()
        x["last"] = (i.get("history") or [{}])[-1].get("text", "")[:300] if i.get("history") else ""
        x["views"] = seen.get(i["id"]) or {}               # {соцсеть: [просмотры, ссылка]}
        out.append(x)
    return out


def state_lite() -> list[dict]:
    """Короткая сводка по цехам: пульт каналов, Джарвис, отчёты."""
    c = STATE.get("lite")
    if c and time.time() - c[0] < 2:                    # страниц открыто несколько — считаем один раз
        return [dict(x) for x in c[1]]
    import nextstep
    import sklad
    out = []
    try:
        tools = tools_all()
        for w in ws_list():
            its = [i for i in items(w["id"]) if not i.get("draft")]
            out.append({"id": w["id"], "name": w["name"], "emoji": w.get("emoji", "🏭"), "active": w.get("active", True),
                        "color": w.get("color", "#74b9ff"),
                        "stages": [{"who": s["who"], "emoji": s.get("emoji", ""), "name": s["name"]} for s in w["stages"]],
                        "working": [{"stage": i["stage"], "title": i.get("title", "")} for i in its if i.get("status") == "working"],
                        "review": sum(1 for i in its if i.get("status") in ("review", "owner")),
                        "queued": sum(1 for i in its if i.get("status") in ("queued", "pub_wait")),
                        "done": sum(1 for i in its if i.get("status") == "done"), "total": len(its),
                        "next": nextstep.of(w, its, sklad.lack(w, tools), O["chan_of"](w), STATE.get("hold") or "")})
        STATE["lite"] = (time.time(), out)
    except Exception:
        pass
    return [dict(x) for x in out]
