"""Запикивание мата для YouTube: распознаём речь (faster-whisper из агента Рехаба), находим нецензурные слова
и глушим их с писком 1 кГц. Видео копируется без перекодирования.
    python bleep.py <вход.mp4> <выход.mp4> <папка агента>      → последняя строка: JSON {"ok", "bleeped", "words"}
"""
import json, os, re, subprocess, sys
from pathlib import Path

src, dst, agent = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, agent)
os.environ["SUBS_MIN_CONF"] = "0.05"          # мат часто проговаривают неразборчиво — берём и сомнительные места
import subtitles as st  # noqa: E402

BAD = re.compile(
    r"(пизд|п[иі]зж|^(ни|на|по|до|о|при|за)?ху[йеёяию]|"
    r"^(за|на|по|вы|от|у|раз|до|под|при|про|съ|из|в|о|долбо|ото)?[еёe][бb](а|у|л|ну|ан|ен|ин|и|ы|о|ё|$)|"
    r"[её]бан|[её]бн|^бля(дь|д|ть|т|$)|^сук(а|и|у|ой|е)?$|^мудак|^мудил|^пид[оа]р|^залуп|^гандон|^шлюх|^манд[аеуы]$)",
    re.I)


def clean(w: str) -> str:
    return re.sub(r"[^а-яёa-z]", "", w.lower())


words = st.transcribe(src)
hits = [w for w in words if BAD.search(clean(w["word"]))]
if not hits:
    print(json.dumps({"ok": True, "bleeped": 0, "words": []}))
    sys.exit(0)
spans = []
for w in hits:
    a, b = max(0.0, w["start"] - 0.05), w["end"] + 0.05
    if spans and a <= spans[-1][1]:
        spans[-1][1] = max(spans[-1][1], b)
    else:
        spans.append([a, b])
cond = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in spans)
fc = (f"[0:a]volume=volume=0:enable='{cond}'[m];"
      f"sine=frequency=1000:sample_rate=48000[s0];[s0]volume=volume='if({cond},0.35,0)':eval=frame[s];"
      f"[m][s]amix=inputs=2:duration=first:normalize=0[a]")
r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter_complex", fc, "-map", "0:v",
                    "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dst)],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   creationflags=0x08000000 if os.name == "nt" else 0)
ok = r.returncode == 0 and dst.exists() and dst.stat().st_size > 10000
print(json.dumps({"ok": ok, "bleeped": len(spans), "words": len(hits), "err": (r.stderr or "")[-200:]}))
