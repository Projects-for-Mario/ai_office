"""Установка озвучки (Chatterbox, лицензия MIT) для ИИ-офиса.
Ставит всё в F:\\ai_office\\tts: свой Python 3.11 (через uv), PyTorch с поддержкой NVIDIA, chatterbox-tts,
скачивает модель и делает пробную озвучку на русском. Ход работы — tts/setup.log, итог — tts/status.json.
Запуск: python tts_setup.py"""
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
D = BASE / "tts"
D.mkdir(exist_ok=True)
LOG = D / "setup.log"
NOWIN = 0x08000000 if os.name == "nt" else 0


def log(msg: str):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%d.%m %H:%M:%S ") + msg + "\n")


def status(**k):
    (D / "status.json").write_text(json.dumps(k, ensure_ascii=False, indent=1), encoding="utf-8")


def run(cmd, timeout=3600, env=None) -> subprocess.CompletedProcess:
    log("$ " + " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, creationflags=NOWIN, env=env, stdin=subprocess.DEVNULL)
    tail = ((r.stdout or "") + (r.stderr or "")).strip()[-1500:]
    if tail:
        log(tail)
    log(f"-> код {r.returncode}")
    return r


def specs():
    out = [f"ОС: {platform.platform()}", f"Python офиса: {sys.version.split()[0]}"]
    try:
        out.append("Видеокарта: " + run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
                                         "--format=csv,noheader"], 60).stdout.strip())
    except Exception as e:
        out.append(f"nvidia-smi: {e}")
    if os.name == "nt":
        ps = ("$c=Get-CimInstance Win32_Processor; $m=Get-CimInstance Win32_ComputerSystem;"
              "'Процессор: '+$c.Name+' ('+$c.NumberOfCores+' ядер / '+$c.NumberOfLogicalProcessors+' потоков)';"
              "'Память: '+[math]::Round($m.TotalPhysicalMemory/1GB,1)+' ГБ'")
        try:
            out.append(run(["powershell", "-NoProfile", "-Command", ps], 120).stdout.strip())
        except Exception as e:
            out.append(f"powershell: {e}")
    du = shutil.disk_usage(BASE)
    out.append(f"Диск {BASE.anchor}: свободно {du.free / 1e9:.0f} ГБ из {du.total / 1e9:.0f} ГБ")
    (D / "specs.txt").write_text("\n".join(out), encoding="utf-8")
    log("\n".join(out))
    return du.free


TEST = ("Это была самая жёсткая неделя в рехабе. Ссоры, признания и решения, о которых потом пожалеют. "
        "Смотри до конца.")

TEST_PY = r'''
import sys, time, torch, torchaudio
import perth
if getattr(perth, "PerthImplicitWatermarker", None) is None:
    perth.PerthImplicitWatermarker = perth.DummyWatermarker
from chatterbox.mtl_tts import ChatterboxMultilingualTTS
print("cuda", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else "")
dev = "cuda" if torch.cuda.is_available() else "cpu"
t = time.time()
m = ChatterboxMultilingualTTS.from_pretrained(device=dev)
print("model", round(time.time() - t, 1))
t = time.time()
wav = m.generate(sys.argv[2], language_id="ru")
torchaudio.save(sys.argv[1], wav, m.sr)
print("gen", round(time.time() - t, 1), "sec_audio", round(wav.shape[-1] / m.sr, 1))
'''


def main():
    log("=== установка озвучки Chatterbox ===")
    status(state="installing", step="проверяю ПК")
    free = specs()
    if free < 12e9:
        status(state="failed", step="мало места на диске (нужно ~12 ГБ свободно)")
        return
    # 1) uv — менеджер Python-окружений (ставим в папку tts, систему не трогаем)
    status(state="installing", step="ставлю uv")
    uvdir = D / "uvpkg"
    if run([sys.executable, "-m", "pip", "install", "--upgrade", "--target", uvdir, "uv"], 900).returncode:
        status(state="failed", step="не удалось поставить uv")
        return
    uv = next((p for p in [uvdir / "bin" / "uv.exe", uvdir / "bin" / "uv", uvdir / "uv" / "uv.exe"] if p.exists()), None)
    if uv is None:
        found = list(uvdir.rglob("uv.exe")) + list(uvdir.rglob("uv"))
        uv = next((p for p in found if p.is_file()), None)
    if uv is None:
        status(state="failed", step="uv не найден после установки")
        return
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(D / "python"), UV_CACHE_DIR=str(D / "uv_cache"),
               HF_HOME=str(D / "hf"), PYTHONIOENCODING="utf-8")
    venv = D / "venv"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # 2) отдельный Python 3.11
    status(state="installing", step="ставлю Python 3.11 для озвучки")
    if not py.exists() and run([uv, "venv", "--python", "3.11", venv], 1800, env).returncode:
        status(state="failed", step="не удалось создать окружение Python 3.11")
        return
    # 3) PyTorch с CUDA, потом chatterbox
    status(state="installing", step="качаю PyTorch для видеокарты (~2.5 ГБ)")
    if run([uv, "pip", "install", "--python", py, "torch==2.6.0", "torchaudio==2.6.0",
            "--index-url", "https://download.pytorch.org/whl/cu124"], 3600, env).returncode:
        status(state="failed", step="не удалось поставить PyTorch")
        return
    status(state="installing", step="ставлю Chatterbox")
    if run([uv, "pip", "install", "--python", py, "chatterbox-tts"], 3600, env).returncode:
        status(state="failed", step="не удалось поставить chatterbox-tts")
        return
    # perth (водяной знак Resemble) без pkg_resources молча не загружается — нужен setuptools
    run([uv, "pip", "install", "--python", py, "setuptools<80"], 1800, env)
    # 4) модель + пробная озвучка
    status(state="installing", step="качаю модель голоса и делаю пробную озвучку")
    tp = D / "test_tts.py"
    tp.write_text(TEST_PY, encoding="utf-8")
    out = D / "test_ru.wav"
    env.update(HF_HUB_DOWNLOAD_TIMEOUT="120", HF_HUB_ETAG_TIMEOUT="60", HF_HUB_DISABLE_XET="1")
    for k in range(8):          # связь с Hugging Face рвётся (WinError 10054) — повторяем, докачка продолжается
        r = run([py, tp, out, TEST], 3600, env)
        if r.returncode == 0 and out.exists():
            break
        status(state="installing", step=f"модель качается с обрывами связи — попытка {k + 2} из 8")
        time.sleep(60)
    if r.returncode or not out.exists():
        status(state="failed", step="пробная озвучка не получилась", detail=((r.stderr or "")[-600:]))
        return
    (D / "installed.ok").write_text(time.strftime("%Y-%m-%d %H:%M"), encoding="utf-8")
    status(state="ok", step="готово", test=str(out), info=(r.stdout or "").strip()[-300:],
           specs=(D / "specs.txt").read_text(encoding="utf-8"))
    log("=== готово ===")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"ОШИБКА: {type(e).__name__}: {e}")
        status(state="failed", step=f"{type(e).__name__}: {str(e)[:300]}")
