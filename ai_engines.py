"""ИИ-движки офиса: любой ИИ вместо «только Claude».

Два вида:
  • агенты (CLI): Claude Code, ChatGPT/Codex CLI, Gemini CLI, Qwen Code — сами работают с файлами и командами,
    поэтому тянут всё: цеха (монтаж, озвучка, публикация), задачи программисту, сотрудников;
  • API-ключ (OpenAI, Gemini, DeepSeek, OpenRouter, Ollama, свой адрес) — только текст: подписи, идеи, сценарии, совещания.

Выбор — мастер в офисе (кнопка 🧠). Настройки в settings.txt офиса:
  AI_ENGINE=claude|codex|gemini|qwen     — основной агент
  AI_TEXT=agent|api                      — кто пишет тексты (по умолчанию тот же агент)
  AI_API_PROVIDER / AI_API_BASE / AI_API_MODEL / AI_API_KEY (ключ хранится зашифрованным, см. secure.py)
"""
import json
import re
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import i18n
import pcload

IS_WIN = os.name == "nt"
NOWIN = 0x08000000 if IS_WIN else 0
HOME = Path.home()

ENGINES = {
    "claude": {"name": "Claude Code", "emoji": "🟠", "vendor": "Anthropic",
               "about": "Лучше всех справляется с цехами и монтажом. Нужна подписка Claude (Pro/Max) или ключ Anthropic.",
               "npm": "@anthropic-ai/claude-code", "bins": ["claude"],
               "extra": [HOME / ".local" / "bin" / "claude.exe"],
               "login": ["claude"], "login_hint": "В открывшемся окне введи /login и войди в свой аккаунт Claude, потом закрой окно.",
               "auth_files": [HOME / ".claude" / ".credentials.json"], "settings_key": "CLAUDE_PATH"},
    "codex": {"name": "ChatGPT (Codex CLI)", "emoji": "🟢", "vendor": "OpenAI",
              "about": "Агент OpenAI. Входит в подписку ChatGPT Plus/Pro — отдельный ключ не нужен.",
              "npm": "@openai/codex", "bins": ["codex"], "extra": [],
              "login": ["codex", "login"], "login_hint": "Откроется браузер — войди в аккаунт ChatGPT. Окно можно закрыть, когда напишет, что вход выполнен.",
              "auth_files": [HOME / ".codex" / "auth.json"]},
    "gemini": {"name": "Gemini CLI", "emoji": "🔵", "vendor": "Google",
               "about": "Агент Google. Вход через Google-аккаунт или бесплатный ключ AI Studio (есть дневной лимит запросов).",
               "npm": "@google/gemini-cli", "bins": ["gemini"], "extra": [],
               "login": ["gemini"], "login_hint": "В окне выбери «Login with Google» и войди в браузере. Потом закрой окно.",
               "auth_files": [HOME / ".gemini" / "oauth_creds.json"],
               "key": {"env": "GEMINI_API_KEY", "url": "https://aistudio.google.com/apikey",
                       "file": HOME / ".gemini" / ".env", "settings": HOME / ".gemini" / "settings.json",
                       "auth_type": "gemini-api-key",
                       "hint": "Бесплатный ключ: открой ссылку, Create API key, скопируй и вставь сюда."}},
    "qwen": {"name": "Qwen Code", "emoji": "🟣", "vendor": "Alibaba",
             "about": "Агент Qwen. Бесплатный вход (Qwen OAuth) закрыт с 15.04.2026 — нужен ключ Alibaba ModelStudio. Слабее Claude.",
             "npm": "@qwen-code/qwen-code", "bins": ["qwen"], "extra": [],
             "login": ["qwen"], "login_hint": "В окне выбери вход Qwen OAuth и войди в браузере. Потом закрой окно.",
             "auth_files": [HOME / ".qwen" / "oauth_creds.json"]},
}

API_PROVIDERS = {
    "openai": {"name": "OpenAI (ChatGPT API)", "base": "https://api.openai.com/v1", "model": "gpt-4.1-mini", "key": True},
    "gemini": {"name": "Google Gemini API", "base": "https://generativelanguage.googleapis.com/v1beta/openai", "model": "gemini-3.5-flash", "key": True},
    "nvidia": {"name": "NVIDIA (бесплатно)", "base": "https://integrate.api.nvidia.com/v1", "model": "meta/llama-3.3-70b-instruct", "key": True,
               "url": "https://build.nvidia.com", "hint": "Бесплатный ключ: build.nvidia.com → войди → любой модели → Get API Key. Модель можно сменить (например nvidia/llama-3.1-nemotron-70b-instruct)."},
    "freellmapi": {"name": "FreeLLMAPI (свой шлюз)", "base": "http://localhost:3001/v1", "model": "free", "key": True,
                   "url": "https://github.com/tashfeenahmed/freellmapi", "hint": "Нужен запущенный свой сервер FreeLLMAPI (localhost:3001). Для опытных."},
    "deepseek": {"name": "DeepSeek", "base": "https://api.deepseek.com/v1", "model": "deepseek-chat", "key": True},
    "openrouter": {"name": "OpenRouter (любые модели)", "base": "https://openrouter.ai/api/v1", "model": "openai/gpt-4.1-mini", "key": True},
    "ollama": {"name": "Ollama (локально, бесплатно)", "base": "http://localhost:11434/v1", "model": "qwen2.5:7b", "key": False},
    "custom": {"name": "Свой адрес (OpenAI-совместимый)", "base": "", "model": "", "key": True},
}

# Модели: что выбрать. cost — относительный расход токенов ($ дешевле, $$$ дороже). rec — рекомендуемая.
MODELS = {
    "claude": [
        {"id": "", "name": "Авто (по умолчанию)", "cost": "$$", "rec": True,
         "for": "Claude Code сам выбирает модель под аккаунт и задачу"},
        {"id": "opus", "name": "Opus 5.6 — новая", "cost": "$$$",
         "for": "мультики, сценарии, монтаж, сложные задачи — новая модель, лучшая для цехов"},
        {"id": "fable", "name": "Fable 5.2 — новая, самая умная", "cost": "$$$$",
         "for": "самая сильная модель Claude: лучшие сценарии и режиссура, но лимит уходит вдвое быстрее Opus"},
        {"id": "sonnet", "name": "Sonnet 5.6 — новая", "cost": "$$",
         "for": "ежедневная работа — лучший баланс цены и качества"},
        {"id": "haiku", "name": "Haiku 5.5", "cost": "$",
         "for": "простые правки, статусы, короткие ответы — экономит лимит"},
        {"id": "claude-opus-5-5", "name": "Opus 5.5 (прошлая)", "cost": "$$$", "for": "предыдущий выпуск Opus"},
        {"id": "claude-sonnet-5-5", "name": "Sonnet 5.5 (прошлая)", "cost": "$$", "for": "предыдущий выпуск Sonnet"},
    ],
    "codex": [
        {"id": "", "name": "Авто (выбор Codex)", "cost": "—", "rec": True,
         "for": "Codex берёт выбранную в своём /model, но ролики самой дешёвой моделью офис не делает — берёт Sol"},
        {"id": "gpt-6.3-astra", "name": "GPT-6.3 Astra — новая", "cost": "$$$$",
         "for": "самая сильная модель OpenAI: сценарии и сложная работа — токенов уходит больше всего"},
        {"id": "gpt-6.2-sol", "name": "GPT-6.2 Sol", "cost": "$$",
         "for": "сложный код и агентные задачи — цена и качество"},
        {"id": "gpt-6.2-astra", "name": "GPT-6.2 Astra", "cost": "$$$$", "for": "прошлая Astra"},
        {"id": "gpt-6.1-terra", "name": "GPT-6.1 Terra", "cost": "$",
         "for": "рутинные правки — баланс скорости и цены"},
        {"id": "gpt-6.1-sol", "name": "GPT-6.1 Sol", "cost": "$$", "for": "сложный код, прошлый выпуск"},
        {"id": "gpt-6-astra", "name": "GPT-6 Astra", "cost": "$$$$", "for": "флагман предыдущего выпуска"},
        {"id": "gpt-6-sol", "name": "GPT-6 Sol", "cost": "$$", "for": "повседневный код"},
        {"id": "gpt-6-luna", "name": "GPT-6 Luna", "cost": "$", "for": "лёгкие правки, высокая скорость — дёшево"},
        {"id": "gpt-5.6-luna", "name": "GPT-5.6 Luna", "cost": "$", "for": "самый дешёвый, простые задачи"},
    ],
    "gemini": [
        {"id": "", "name": "Авто (по умолчанию)", "cost": "$$", "rec": True,
         "for": "CLI сам выбирает Pro или Flash под задачу"},
        {"id": "gemini-3.1-pro-preview", "name": "3.1 Pro", "cost": "$$$",
         "for": "сценарии, исследования, сложный разбор"},
        {"id": "gemini-3.8-flash", "name": "3.8 Flash — новая", "cost": "$$",
         "for": "быстрая и сильная — ежедневная работа"},
        {"id": "gemini-3.5-flash", "name": "3.5 Flash", "cost": "$", "for": "тексты, подписи, идеи"},
        {"id": "gemini-3.5-flash-lite", "name": "3.5 Flash-Lite", "cost": "$", "for": "самая дешёвая, простые задачи"},
        {"id": "gemini-2.5-pro", "name": "2.5 Pro (прошлая)", "cost": "$$$", "for": "предыдущее поколение"},
        {"id": "gemini-2.5-flash", "name": "2.5 Flash (прошлая)", "cost": "$", "for": "предыдущее поколение, есть бесплатный лимит"},
    ],
    "qwen": [
        {"id": "", "name": "Авто (выбор Qwen)", "cost": "—", "rec": True,
         "for": "офис не навязывает модель — Qwen берёт выбранную в своём /model"},
        {"id": "qwen3-coder-plus", "name": "Qwen3-Coder Plus", "cost": "$$",
         "for": "код и правки; нужен ключ Alibaba ModelStudio (бесплатный вход закрыт с 15.04.2026)"},
        {"id": "qwen3-coder-flash", "name": "Qwen3-Coder Flash", "cost": "$",
         "for": "быстрые и дешёвые правки"},
    ],
}
API_MODELS = {
    "nvidia": [
        {"id": "meta/llama-3.3-70b-instruct", "name": "Llama 3.3 70B", "cost": "бесплатно", "rec": True,
         "for": "тексты, подписи, идеи — стабильная модель на бесплатном ключе"},
        {"id": "nvidia/llama-3.1-nemotron-70b-instruct", "name": "Nemotron 70B", "cost": "бесплатно",
         "for": "тексты и сценарии, другой стиль"},
    ],
    "openai": [
        {"id": "gpt-4.1-mini", "name": "GPT-4.1 mini", "cost": "$", "rec": True, "for": "тексты и подписи, дёшево"},
        {"id": "gpt-4.1", "name": "GPT-4.1", "cost": "$$", "for": "сложнее и точнее, дороже"},
    ],
    "gemini": [
        {"id": "gemini-3.5-flash", "name": "3.5 Flash", "cost": "$", "rec": True, "for": "тексты и подписи — дёшево"},
        {"id": "gemini-3.8-flash", "name": "3.8 Flash — новая", "cost": "$$", "for": "умнее, для сценариев"},
        {"id": "gemini-3.1-pro-preview", "name": "3.1 Pro", "cost": "$$$", "for": "сложные тексты и разбор"},
        {"id": "gemini-2.5-flash", "name": "2.5 Flash (прошлая)", "cost": "$", "for": "есть бесплатный лимит"},
    ],
    "deepseek": [
        {"id": "deepseek-chat", "name": "DeepSeek Chat", "cost": "$", "rec": True,
         "for": "тексты и идеи — очень дёшево"},
        {"id": "deepseek-reasoner", "name": "DeepSeek Reasoner", "cost": "$$",
         "for": "думает дольше — больше токенов, для сложных задач"},
    ],
    "openrouter": [
        {"id": "openai/gpt-4.1-mini", "name": "GPT-4.1 mini", "cost": "$", "rec": True, "for": "тексты и подписи"},
        {"id": "google/gemini-2.5-flash", "name": "Gemini 2.5 Flash", "cost": "$", "for": "тексты и идеи"},
        {"id": "deepseek/deepseek-chat", "name": "DeepSeek Chat", "cost": "$", "for": "очень дёшево"},
    ],
    "ollama": [
        {"id": "qwen2.5:7b", "name": "Qwen2.5 7B", "cost": "бесплатно (на ПК)", "rec": True,
         "for": "локально, без интернета — слабее облачных"},
    ],
}

# Насколько глубоко ИИ думает. Codex без этой настройки берёт уровень самой модели, а у новых Astra/Sol он «low» —
# поэтому сценарии и мультики у ChatGPT получались поверхностными. Цеха всегда просят «high», если владелец не выбрал другое.
EFFORTS = {"low": "Экономно", "high": "Высокое", "max": "Максимум"}

STATE = {"busy": {}, "msg": {}, "ver": {}, "latest": {}}
_lock = threading.Lock()
CFG = {"read": None, "write": None}      # офис подставляет read_settings()/settings_set() при импорте


def cfg() -> dict:
    try:
        return CFG["read"]() if CFG["read"] else {}
    except Exception:
        return {}


def _which(e: dict) -> str | None:
    c = cfg()
    if e.get("settings_key") and c.get(e["settings_key"]) and Path(c[e["settings_key"]]).exists():
        return c[e["settings_key"]]
    for b in e["bins"]:
        p = shutil.which(b)
        if p:
            return p
    npm_dir = Path(os.environ.get("APPDATA", "")) / "npm"
    for b in e["bins"]:
        for ext in (".cmd", ".exe", ""):
            if (npm_dir / (b + ext)).exists():
                return str(npm_dir / (b + ext))
    for x in e.get("extra", []):
        if Path(x).exists():
            return str(x)
    return None


def exe_of(eid: str) -> str | None:
    e = ENGINES.get(eid)
    return _which(e) if e else None


def _wrap(exe: str) -> list[str]:
    return ["cmd", "/c", exe] if exe.lower().endswith((".cmd", ".bat")) else [exe]


def current() -> str:
    """Основной агент: из настроек, иначе первый установленный (Claude приоритетнее — так работают старые офисы)."""
    want = cfg().get("AI_ENGINE", "").strip()
    if want in ENGINES and exe_of(want):
        return want
    for k in ENGINES:
        if exe_of(k):
            return k
    return want if want in ENGINES else ""


def api_conf() -> dict:
    c = cfg()
    p = c.get("AI_API_PROVIDER", "")
    d = API_PROVIDERS.get(p, {})
    return {"provider": p, "base": c.get("AI_API_BASE") or d.get("base", ""), "model": c.get("AI_API_MODEL") or d.get("model", ""),
            "key": c.get("AI_API_KEY", ""), "needs_key": d.get("key", True)}


def engine_model(eid: str) -> str:
    """Модель агента, которую выбрал пользователь ('' — по умолчанию самого CLI)."""
    return cfg().get(f"AI_MODEL_{eid}", "")


def effort_default() -> str:
    e = cfg().get("AI_EFFORT", "")
    return e if e in EFFORTS else "high"


def fit_model(eid: str, model: str) -> str:
    """Модель чужого ИИ агенту не передаём: раньше «экономная» haiku уходила в Codex, тот отвечал ошибкой, и идеи не получались."""
    m = (model or "").lower()
    own = ("claude" if m in ("haiku", "sonnet", "opus", "fable") or m.startswith("claude") else
           "codex" if m.startswith(("gpt-", "codex", "o3", "o4")) else "gemini" if m.startswith("gemini") else
           "qwen" if m.startswith("qwen") else "")
    return engine_model(eid) if own and own != eid else model


def codex_live_models() -> list[dict]:
    """Список моделей, который Codex сам получил для аккаунта владельца (новые модели появляются без обновления офиса)."""
    try:
        d = json.loads((HOME / ".codex" / "models_cache.json").read_text(encoding="utf-8"))
        out = []
        for m in d.get("models") or []:
            if m.get("slug") and m.get("visibility", "list") == "list":
                out.append({"id": str(m["slug"]), "name": str(m.get("display_name") or m["slug"]).replace("-", " ").replace("GPT ", "GPT-"),
                            "cost": "—", "for": "доступна в твоём аккаунте ChatGPT"})
        return out
    except Exception:
        return []


def strong_model(eid: str) -> str:
    """Модель для роликов, когда владелец оставил «Авто». Codex тогда берёт модель из своих настроек, а там бывает самая дешёвая
    (Luna, «простые задачи»), и мультики выходили слабыми. Дешёвую заменяем на Sol; сильную, выбранную в Codex, не трогаем."""
    if eid != "codex" or engine_model(eid):
        return engine_model(eid)
    try:
        t = re.split(r"(?m)^\s*\[", (Path(os.environ.get("CODEX_HOME") or HOME / ".codex") / "config.toml").read_text(encoding="utf-8-sig", errors="replace"))[0]
        m = re.search(r"(?m)^\s*model\s*=\s*[\"']([^\"']+)", t)
    except OSError:
        m = None
    if m and re.search(r"astra|sol", m[1], re.I):
        return ""
    return next((x["id"] for x in codex_live_models() if re.search(r"-sol$", x["id"])), "")


def models_of(eid: str) -> list[dict]:
    base = MODELS.get(eid, [])
    if eid != "codex":
        return base
    live = codex_live_models()
    if not live:
        return base
    known = {m["id"]: m for m in base}
    return [base[0]] + [known.get(m["id"], m) for m in live]


_flags: dict = {}


def _supports(exe: str, flag: str) -> bool:
    """Знает ли установленный CLI этот ключ (старые версии падают на незнакомом)."""
    try:
        k = (exe, flag, os.path.getmtime(exe))
    except OSError:
        return False
    if k not in _flags:
        try:
            r = subprocess.run(_wrap(exe) + ["--help"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=40, stdin=subprocess.DEVNULL, creationflags=NOWIN)
            if not r.stdout:
                return False
            _flags[k] = flag in r.stdout
        except Exception:
            return False
    return _flags[k]


def _vt(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


def _versions():
    """Раз в 6 часов в фоне: какая версия CLI стоит и какая последняя — чтобы предложить «Обновить» (новые модели требуют свежий CLI)."""
    for eid, e in ENGINES.items():
        ex = exe_of(eid)
        if not ex:
            STATE["ver"].pop(eid, None)
            continue
        try:
            r = subprocess.run(_wrap(ex) + ["--version"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=40, stdin=subprocess.DEVNULL, creationflags=NOWIN)
            m = re.search(r"\d+\.\d+\.\d+", r.stdout or "")
            STATE["ver"][eid] = m.group(0) if m else ""
        except Exception:
            pass
        try:
            req = urllib.request.Request(f"https://registry.npmjs.org/{e['npm']}/latest", headers={"User-Agent": "ai-office"})
            STATE["latest"][eid] = str(json.loads(urllib.request.urlopen(req, timeout=15).read().decode()).get("version") or "")
        except Exception:
            pass


_ver_at = [0.0]


def versions_refresh(force: bool = False):
    if force or time.time() - _ver_at[0] > 6 * 3600:
        _ver_at[0] = time.time()
        threading.Thread(target=_versions, daemon=True).start()


def api_conf_for(prov: str) -> dict:
    """Настройки API-провайдера с его собственным ключом (AI_API_KEY_<провайдер>)."""
    c = cfg()
    d = API_PROVIDERS.get(prov, {})
    primary = c.get("AI_API_PROVIDER", "")
    key = c.get(f"AI_API_KEY_{prov}", "") or (c.get("AI_API_KEY", "") if prov == primary else "")
    base = (c.get("AI_API_BASE", "") if prov == primary else "") or d.get("base", "")
    model = c.get(f"AI_API_MODEL_{prov}", "") or (c.get("AI_API_MODEL", "") if prov == primary else "") or d.get("model", "")
    return {"provider": prov, "base": base, "model": model, "key": key, "needs_key": d.get("key", True)}


def api_chain() -> list[dict]:
    """Все готовые API-провайдеры по порядку: сначала основной, потом остальные, у которых есть ключ."""
    order = [cfg().get("AI_API_PROVIDER", "")] + [p for p in API_PROVIDERS if p != cfg().get("AI_API_PROVIDER", "")]
    out = []
    for p in order:
        if not p or p not in API_PROVIDERS:
            continue
        a = api_conf_for(p)
        if a["base"] and a["model"] and (a["key"] or not a["needs_key"]):
            out.append(a)
    return out


def api_ready() -> bool:
    return bool(api_chain())



def agent_ready() -> bool:
    return bool(current())


def ready() -> bool:
    """Есть хоть какой-то ИИ (агент или API)."""
    return agent_ready() or api_ready()


def logged_hint(eid: str) -> bool | None:
    """Похоже ли, что вход выполнен (по файлам входа). None — не знаем (точно скажет «Проверить»)."""
    e = ENGINES[eid]
    files = e.get("auth_files", [])
    if any(Path(f).exists() for f in files):
        return True
    k = e.get("key")
    if k:
        try:
            if Path(k["file"]).exists() and (k["env"] + "=") in Path(k["file"]).read_text(encoding="utf-8"):
                return True
        except Exception:
            pass
    return None


# ----------------------------------------------------------------------------- запуск агента

def codex_rules(edit: bool) -> str:
    """Правила именно для Codex. Одной строкой, без кавычек, процентов и знаков < > | & ^: текст проходит через codex.cmd.
    Codex на Windows работает через PowerShell 5: тот читает UTF-8 без метки как ANSI, и русские инструкции, библия цеха и сценарий
    превращались в набор знаков. А вывод одной команды длиннее 10 тысяч токенов Codex вырезает посередине."""
    t = f"Отвечай {i18n.answer()}, если в задании не указан другой язык."
    return t if not edit else t + (
        " Настройки, правила и порядок шагов в задании заданы владельцем: выполняй их буквально, не заменяй названные программы, стиль, голоса и длительность своими и не сокращай шаги проверки."
        " Все текстовые файлы здесь в UTF-8. В PowerShell читай их так: Get-Content -Raw -Encoding UTF8 -LiteralPath путь. Вместо русских букв видны непонятные знаки - прочитай файл заново этим способом."
        " Записывай текст только через apply_patch или Python с encoding=utf-8, а не через Set-Content, Out-File или перенаправление вывода."
        " Инструкции читай целиком, по одному файлу за команду: длинный вывод обрезается посередине. Увидел truncated - дочитай пропущенное частями."
        " Где велено открыть или посмотреть картинку - открой её инструментом view_image и исправь то, что увидел."
        " Долгую команду дождись до конца, не запускай её второй раз.")


def agent_cmd(eid: str, tools: list[str] | None, cwd: Path, edit: bool, model: str = "", add_dirs: list[Path] | None = None,
              out_file: Path | None = None, effort: str = "") -> tuple[list[str], str, dict]:
    """Команда для одного задания (текст задания — через stdin). Возвращает (cmd, parse, env_extra).
    parse: claude_json | gemini_json | file:<путь> | text."""
    exe = exe_of(eid)
    if not exe:
        raise RuntimeError(f"{ENGINES.get(eid, {}).get('name', eid)} не установлен — поставь его в «Настройки → Подключение ИИ»")
    add_dirs = add_dirs or []
    env = {}
    model = fit_model(eid, model)
    if eid == "claude":
        args = ["-p", "Выполни задание из входных данных.", "--output-format", "json"]
        if tools:
            args += ["--allowedTools", *tools]
        if edit:
            args += ["--permission-mode", "acceptEdits"]
        for d in add_dirs:
            args += ["--add-dir", str(d)]
        if model:
            args += ["--model", model]
        if effort in EFFORTS and _supports(exe, "--effort"):
            args += ["--effort", effort]
        return _wrap(exe) + args, "claude_json", env
    if eid == "codex":
        of = out_file or Path(tempfile.gettempdir()) / f"codex_{int(time.time() * 1000)}.txt"
        args = ["exec", "--skip-git-repo-check", "--cd", str(cwd), "-o", str(of)]
        # Запуск без окна: спросить подтверждение некому, поэтому запросы отключены. Раньше была песочница «запись в папке»:
        # на Windows она не пускала даже читать папку ролика, Codex просил разрешение → «approval request failed», и этап
        # заканчивался без файлов. Правки — как у Gemini/Qwen (--yolo) и Claude (Bash): без песочницы, в папке ролика.
        args += ["--dangerously-bypass-approvals-and-sandbox"] if edit else ["--sandbox", "read-only", "-c", "approval_policy=never"]
        for d in add_dirs:
            args += ["--add-dir", str(d)]
        if model:
            args += ["-m", model]
        if effort in EFFORTS or effort == "medium":       # без этой настройки новые модели OpenAI берут «low»: так шла вся озвучка
            args += ["-c", f"model_reasoning_effort={'xhigh' if effort == 'max' else effort}"]
        # Само задание идёт через stdin целиком («-»), а не приложением к короткой фразе: для Codex это прямые слова владельца.
        args += ["-c", "developer_instructions=" + codex_rules(edit), "-"]
        return _wrap(exe) + args, f"file:{of}", env
    if eid in ("gemini", "qwen"):
        args = ["-p", f"Выполни задание из входных данных выше. Отвечай {i18n.answer()}, если в задании не указан другой язык.", "--output-format", "json"]
        if edit or (tools and any(t in tools for t in ("Bash", "Write", "Edit"))):
            args += ["--yolo"]
        if add_dirs:
            args += ["--include-directories", ",".join(str(d) for d in add_dirs)]
        if model:
            args += ["-m", model]
        env = {"GEMINI_CLI_TRUST_WORKSPACE": "true", "QWEN_CLI_TRUST_WORKSPACE": "true"}
        k = ENGINES[eid].get("key")
        if k and Path(k["file"]).exists():
            try:
                for line in Path(k["file"]).read_text(encoding="utf-8").splitlines():
                    if line.strip().startswith(k["env"] + "="):
                        env[k["env"]] = line.split("=", 1)[1].strip().strip('"').strip("'")
            except Exception:
                pass
        return _wrap(exe) + args, "gemini_json", env
    raise RuntimeError(f"неизвестный ИИ: {eid}")


def parse_out(parse: str, stdout: str, stderr: str, rc: int) -> tuple[bool, str, float | None]:
    """→ (ok, text, cost)"""
    if parse == "claude_json":
        try:
            d = json.loads(stdout)
            return (not d.get("is_error")), str(d.get("result", "")), d.get("total_cost_usd")
        except Exception:
            return rc == 0, (stdout or stderr or "")[-4000:], None
    if parse == "gemini_json":
        try:
            i = stdout.find("{")
            d = json.loads(stdout[i:]) if i >= 0 else {}
            if d.get("error"):
                return False, str(d["error"].get("message", d["error"]))[:600], None
            return True, str(d.get("response", "")), None
        except Exception:
            return rc == 0, (stdout or stderr or "")[-4000:], None
    if parse.startswith("file:"):
        f = Path(parse[5:])
        try:
            t = f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
            f.unlink(missing_ok=True)
        except Exception:
            t = ""
        return (rc == 0 and bool(t.strip())), (t or stdout or stderr or "")[-6000:], None
    return rc == 0, stdout or stderr, None


def _kill_tree(pid: int):
    pcload.kill_tree(pid)


_LIMIT_RX = re.compile(r"(usage.limit|hit your (?:usage |session |weekly |daily )?limit|limit reached|rate.?limit|5-hour limit|"
                       r"out of (?:extra )?usage|usage_limit_reached|usage_not_included|insufficient_quota|quota.exceeded|"
                       r"exceeded (?:your )?(?:current )?quota|resource.exhausted|too many requests|exceeded retry limit|out of credits)", re.I)
LIMITED: dict[str, float] = {}      # агент → до какого времени не трогаем (упёрся в лимит)


def agent_order(role: str = "") -> list[str]:
    """Порядок агентов для задачи: кому она назначена (ai_team), затем остальные; без роли — основной первым."""
    if role:
        import ai_team
        if t := ai_team.order(role):
            return t
    first = current()
    rest = [e for e in ENGINES if e != first and exe_of(e) and logged_hint(e) is not False]
    return [x for x in [first, *rest] if x]


def run_agent(prompt: str, tools: list[str] | None, cwd: Path, timeout: int = 1200, edit: bool = False, model: str = "",
              eid: str = "", add_dirs: list[Path] | None = None, effort: str = "", role: str = "") -> str:
    """Запуск агента. Если явно не выбран другой — при лимите основного берём следующего установленного агента,
    чтобы офис не вставал. Если все упёрлись в лимит — вернём текст последнего (там его поймает очередь студии)."""
    if eid:
        return _run_one(prompt, tools, cwd, timeout, edit, model, eid, add_dirs, effort)
    last = ""
    for cand in agent_order(role):
        if LIMITED.get(cand, 0) > time.time():
            continue
        try:
            out = _run_one(prompt, tools, cwd, timeout, edit, model, cand, add_dirs, effort)
        except Exception as e:
            last = str(e)
            continue
        if _LIMIT_RX.search(out or ""):
            LIMITED[cand] = time.time() + 30 * 60        # на 30 минут отдыхает, дальше пробуем снова
            last = out
            continue
        return out
    return last or "нет готового ИИ: подключи агента или API-ключ"


WATCH = threading.local()            # .cb(процесс) — тот, кто ждёт ответа, может остановить ИИ (отмена нарезки): до и после ответа


def _run_one(prompt: str, tools: list[str] | None, cwd: Path, timeout: int, edit: bool, model: str,
             eid: str, add_dirs: list[Path] | None, effort: str = "") -> str:
    eid = eid or current()
    if not eid:
        raise RuntimeError("ИИ не подключён — подключи его в «Настройки → Подключение ИИ»")
    cmd, parse, env_x = agent_cmd(eid, tools, cwd, edit, fit_model(eid, model) or engine_model(eid), add_dirs, effort=effort)
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", cwd=str(cwd), creationflags=NOWIN, env=dict(os.environ, **env_x))
    seen = getattr(WATCH, "cb", None)
    if seen:
        seen(p)
    try:
        out, err = p.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(p.pid)                                  # node-агент мог зависнуть (нет ключа/ждёт ввода) — валим дерево
        try:
            out, err = p.communicate(timeout=10)
        except Exception:
            out, err = "", ""
        nm = ENGINES.get(eid, {}).get("name", eid)
        raise RuntimeError(f"{nm} не ответил за {max(1, timeout // 60)} мин — похоже, не выполнен вход или не принят ключ. "
                           f"Нажми «Войти по ключу» и вставь ключ заново.")
    if seen:
        seen(p)
    ok, text, _ = parse_out(parse, out or "", err or "", p.returncode)
    if not ok:
        raise RuntimeError((text or err or "ИИ вернул ошибку").strip()[-400:])
    return text


# ----------------------------------------------------------------------------- текст через API

def api_chat(prompt: str, timeout: int = 300, conf: dict | None = None) -> str:
    a = conf or (api_chain() or [api_conf()])[0]
    if not a.get("base") or not a.get("model"):
        raise RuntimeError("API-ключ ИИ не настроен")
    body = {"model": a["model"], "messages": [{"role": "user", "content": prompt}], "temperature": 0.7}
    h = {"Content-Type": "application/json", "User-Agent": "ai-office"}
    if a["key"]:
        h["Authorization"] = f"Bearer {a['key']}"
    req = urllib.request.Request(a["base"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(), headers=h)
    try:
        d = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"API {a['provider']}: {e.code} {e.read().decode(errors='replace')[:300]}")
    return d["choices"][0]["message"]["content"]


def text(prompt: str, cwd: Path, timeout: int = 600, web: bool = False, model: str = "", role: str = "text") -> str:
    """Текстовая задача (подписи, идеи, сценарии). Цепочка: сначала дешёвые API (экономия токенов Claude),
    потом основной агент. Если один ИИ упёрся в лимит или не ответил — берём следующий, офис не встаёт."""
    steps = []
    if not web:
        if cfg().get("AI_TEXT") == "api" or not agent_ready():
            steps = [("api", a) for a in api_chain()] + ([("agent", None)] if agent_ready() else [])
        else:
            steps = [("agent", None)] + [("api", a) for a in api_chain()]
    else:
        steps = [("agent", None)]
    errors = []
    for kind, conf in steps:
        try:
            if kind == "api":
                return api_chat(prompt, timeout, conf)
            return run_agent(prompt, ["WebSearch", "WebFetch"] if web else [], cwd, timeout, edit=False, model=model, role=role)
        except Exception as e:
            errors.append(f"{conf['provider'] if conf else 'агент'}: {str(e)[:160]}")
    raise RuntimeError("ни один ИИ не ответил — " + " | ".join(errors) if errors else "нет готового ИИ: подключи агента или API-ключ")


# ----------------------------------------------------------------------------- мастер: установка, вход, проверка

def status() -> dict:
    import ai_team
    out = []
    cur = current()
    versions_refresh()
    for k, e in ENGINES.items():
        ex = exe_of(k)
        out.append({"id": k, "name": e["name"], "emoji": e["emoji"], "vendor": e["vendor"], "about": e["about"],
                    "installed": bool(ex), "logged": logged_hint(k) if ex else False, "current": k == cur,
                    "busy": STATE["busy"].get(k, False), "msg": STATE["msg"].get(k, ""), "login_hint": e["login_hint"],
                    "supports_key": bool(e.get("key")), "key_url": (e.get("key") or {}).get("url", ""),
                    "key_hint": (e.get("key") or {}).get("hint", ""),
                    "models": models_of(k), "model": engine_model(k), "version": STATE["ver"].get(k, ""), "latest": STATE["latest"].get(k, ""),
                    "update": bool(ex and STATE["ver"].get(k) and _vt(STATE["latest"].get(k, "")) > _vt(STATE["ver"][k]))})
    a = api_conf()
    node = shutil.which("node") or shutil.which("node.exe")
    return {"engines": out, "current": cur, "effort": effort_default(), "efforts": EFFORTS, "text_mode": cfg().get("AI_TEXT", "agent"),
            "api": {"provider": a["provider"], "base": a["base"], "model": a["model"], "has_key": bool(a["key"]),
                    "ready": api_ready(), "msg": STATE["msg"].get("api", "")},
            "providers": [{"id": k, **{x: v[x] for x in ("name", "base", "model", "key")}, "url": v.get("url", ""), "hint": v.get("hint", ""),
                           "models": API_MODELS.get(k, []), "cur_model": api_conf_for(k)["model"]} for k, v in API_PROVIDERS.items()], "team": ai_team.view(),
            "node": bool(node), "ready": ready()}


def _npm() -> str | None:
    for c in (shutil.which("npm.cmd"), shutil.which("npm"), r"C:\Program Files\nodejs\npm.cmd"):
        if c and Path(c).exists():
            return c
    return None


def install(eid: str) -> str:
    e = ENGINES.get(eid)
    if not e:
        return "?"
    if STATE["busy"].get(eid):
        return "Уже ставлю…"
    npm = _npm()
    if not npm:
        return "Нет Node.js — поставь Node.js LTS (nodejs.org) или переустанови офис свежим установщиком"

    def run():
        STATE["busy"][eid] = True
        STATE["msg"][eid] = "⏳ ставлю (1–3 минуты)…"
        try:
            r = subprocess.run(_wrap(npm) + ["install", "-g", e["npm"] + "@latest"], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=900, creationflags=NOWIN, stdin=subprocess.DEVNULL)
            had = logged_hint(eid)
            STATE["msg"][eid] = ("✅ обновлён до последней версии" if had else "✅ установлен — теперь «Войти»") if r.returncode == 0 and exe_of(eid) else "⚠️ не поставился: " + (r.stderr or r.stdout)[-200:]
        except Exception as ex:
            STATE["msg"][eid] = f"⚠️ {ex}"
        finally:
            STATE["busy"][eid] = False
            versions_refresh(True)
    threading.Thread(target=run, daemon=True).start()
    return f"Ставлю {e['name']}…"


def set_key(eid: str, key: str) -> str:
    """Сохранить API-ключ выбранного ИИ на этом ПК (ключ вводит пользователь; офис его не передаёт наружу)."""
    e = ENGINES.get(eid)
    if not e or not e.get("key"):
        return "этот ИИ не поддерживает вход по ключу"
    key = (key or "").strip()
    if len(key) < 10:
        return "впиши ключ целиком"
    k = e["key"]
    try:
        f = Path(k["file"])
        f.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        if f.exists():
            lines = [l for l in f.read_text(encoding="utf-8").splitlines() if not l.strip().startswith(k["env"] + "=")]
        lines.append(f'{k["env"]}={key}')
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if k.get("settings") and k.get("auth_type"):      # чтобы CLI не спрашивал способ входа
            sp = Path(k["settings"])
            cur = {}
            if sp.exists():
                try:
                    cur = json.loads(sp.read_text(encoding="utf-8"))
                except Exception:
                    cur = {}
            cur["selectedAuthType"] = k["auth_type"]
            cur.setdefault("security", {}).setdefault("auth", {})["selectedType"] = k["auth_type"]
            sp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        return "ok"
    except Exception as ex:
        return f"не вышло сохранить ключ: {str(ex)[:150]}"


def uninstall(eid: str) -> str:
    """Удалить ИИ-агента с ПК (npm uninstall), сбросить вход и ключ. Аккаунт в сервисе не трогаем."""
    e = ENGINES.get(eid)
    if not e:
        return "?"
    if STATE["busy"].get(eid):
        return "Подожди, идёт операция…"
    npm = _npm()
    if not npm:
        return "Нет Node.js — нечем удалять"
    if eid == current():
        try:
            CFG["write"] and CFG["write"]("AI_ENGINE", "")
        except Exception:
            pass

    def run():
        STATE["busy"][eid] = True
        STATE["msg"][eid] = "🗑 удаляю с ПК…"
        try:
            logout(eid)                                    # сбросить вход (OAuth-файлы)
            k = e.get("key")                               # убрать сохранённый ключ
            if k:
                try:
                    f = Path(k["file"])
                    if f.exists():
                        rest = [l for l in f.read_text(encoding="utf-8").splitlines() if not l.strip().startswith(k["env"] + "=")]
                        f.write_text("\n".join(rest) + "\n", encoding="utf-8") if rest else f.unlink()
                except Exception:
                    pass
            r = subprocess.run(_wrap(npm) + ["uninstall", "-g", e["npm"]], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=600, creationflags=NOWIN, stdin=subprocess.DEVNULL)
            STATE["msg"][eid] = "удалён с ПК" if not exe_of(eid) else "⚠️ не удалился: " + (r.stderr or r.stdout)[-160:]
        except Exception as ex:
            STATE["msg"][eid] = f"⚠️ {str(ex)[:200]}"
        finally:
            STATE["busy"][eid] = False
    threading.Thread(target=run, daemon=True).start()
    return f"Удаляю {e['name']}…"


def logout(eid: str) -> str:
    """Сбросить вход: удаляем файлы входа этого ИИ (сам аккаунт не трогаем, можно войти заново)."""
    e = ENGINES.get(eid)
    if not e:
        return "?"
    n = 0
    for f in e.get("auth_files", []):
        try:
            if Path(f).exists():
                Path(f).unlink()
                n += 1
        except Exception:
            pass
    if eid == current():
        try:
            CFG["write"] and CFG["write"]("AI_ENGINE", "")
        except Exception:
            pass
    STATE["msg"][eid] = "отключён — вход сброшен" if n else "вход уже сброшен"
    return STATE["msg"][eid]


def login(eid: str) -> str:
    """Открывает обычное окно консоли с входом — пароль вводит сам пользователь, офис его не видит."""
    e = ENGINES.get(eid)
    ex = exe_of(eid) if e else None
    if not ex:
        return "Сначала «Установить»"
    args = [ex] + e["login"][1:]
    if IS_WIN:
        line = " ".join(f'"{a}"' if " " in a else a for a in args)
        subprocess.Popen(f'start "Вход: {e["name"]}" cmd /k {line}', shell=True, cwd=str(HOME))
    else:
        subprocess.Popen(args, cwd=str(HOME))
    return e["login_hint"]


def test(eid: str, work: Path) -> str:
    """Короткая проверка: ИИ отвечает и вход выполнен."""
    if eid == "api":
        try:
            t = api_chat("Это проверка связи. Ответь ровно одним словом: готово", 60)
            STATE["msg"]["api"] = "✅ работает: " + t.strip()[:40]
        except Exception as ex:
            STATE["msg"]["api"] = f"⚠️ {str(ex)[:200]}"
        return STATE["msg"]["api"]
    try:
        work.mkdir(parents=True, exist_ok=True)
        t = run_agent("Это проверка связи с офисом. Задание: ответь ровно одним словом «готово».", [], work, 180, eid=eid)
        STATE["msg"][eid] = "✅ работает: " + t.strip()[:40]
    except Exception as ex:
        m = str(ex)
        if any(w in m.lower() for w in ("login", "auth", "credential", "unauthor", "api key", "войд")):
            m = "не выполнен вход — нажми «Войти». " + m[:150]
        STATE["msg"][eid] = f"⚠️ {m[:240]}"
    return STATE["msg"][eid]
