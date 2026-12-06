"""
Работа с видео: ffprobe/ffmpeg, перевод в формат Reels, кадры, сравнение роликов.
Нужен установленный ffmpeg (ffmpeg и ffprobe должны находиться в PATH).
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np

REELS_W, REELS_H = 1080, 1920

# На Windows не открываем лишнее консольное окно для каждого вызова ffmpeg
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def check_ffmpeg() -> None:
    missing = [b for b in ("ffmpeg", "ffprobe") if shutil.which(b) is None]
    if missing:
        raise RuntimeError(
            "Не найден " + ", ".join(missing) + ". Установи ffmpeg "
            "(Windows: winget install Gyan.FFmpeg) и перезапусти терминал."
        )


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    res = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATE_NO_WINDOW, cwd=str(cwd) if cwd else None,
    )
    if res.returncode != 0:
        tail = "\n".join(res.stderr.strip().splitlines()[-15:])
        raise RuntimeError(f"Команда завершилась с ошибкой: {' '.join(cmd[:3])}...\n{tail}")
    return res


def probe(path: Path) -> dict:
    """Возвращает {'duration', 'width', 'height', 'has_audio'} с учётом поворота видео."""
    res = _run([
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ])
    info = json.loads(res.stdout)
    vstream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if vstream is None:
        raise RuntimeError(f"В файле нет видеодорожки: {path}")
    w, h = int(vstream.get("width", 0)), int(vstream.get("height", 0))

    rotation = 0
    tags = vstream.get("tags") or {}
    if "rotate" in tags:
        rotation = int(float(tags["rotate"]))
    for sd in vstream.get("side_data_list") or []:
        if "rotation" in sd:
            rotation = int(float(sd["rotation"]))
    if abs(rotation) % 180 == 90:
        w, h = h, w

    duration = float(info.get("format", {}).get("duration") or vstream.get("duration") or 0)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return {"duration": duration, "width": w, "height": h, "has_audio": has_audio}


# Улучшение картинки: лёгкое шумоподавление, контраст/насыщенность, резкость
ENHANCE_VIDEO = "hqdn3d=1.5:1.5:4:4,eq=contrast=1.06:saturation=1.12:gamma=0.98"
SHARPEN = "unsharp=5:5:0.7:5:5:0.0"
# Выравнивание громкости под Reels (около -14 LUFS, как у большинства роликов в ленте)
LOUDNORM = "loudnorm=I=-14:TP=-1.5:LRA=11"


def convert_to_reels(src: Path, dst: Path, fit_mode: str = "blur",
                     max_duration: float | None = None, enhance: bool = False,
                     ass_file: Path | None = None, start: float = 0.0) -> Path:
    """
    Переводит видео в 1080x1920 (9:16), H.264 + AAC, 30 fps — формат, который Instagram
    принимает для Reels без проблем.

    fit_mode:
      blur — видео целиком по центру, сверху и снизу размытый фон из этого же видео
      crop — видео увеличивается и обрезается по краям до 9:16
      pad  — видео целиком, сверху и снизу чёрные полосы
    """
    info = probe(src)
    W, H = REELS_W, REELS_H
    sharpen = f",{SHARPEN}" if enhance else ""

    if fit_mode == "crop":
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
              f"crop={W}:{H}{sharpen},setsar=1,fps=30,format=yuv420p[v]")
    elif fit_mode == "pad":
        vf = (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black{sharpen},setsar=1,fps=30,format=yuv420p[v]")
    else:  # blur
        vf = (
            "[0:v]split=2[a][b];"
            # фон: уменьшаем, размываем, растягиваем обратно — так быстрее, чем размывать 1080x1920
            f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            f"boxblur=10:2,scale={W}:{H},eq=brightness=-0.08[bg];"
            f"[b]scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos{sharpen}[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30,format=yuv420p[v]"
        )

    if enhance:
        vf = f"[0:v]{ENHANCE_VIDEO}[src];" + vf.replace("[0:v]", "[src]", 1)
    if ass_file is not None:
        # субтитры и текст накладываются на готовый кадр 1080x1920; ffmpeg запускается из папки
        # с .ass-файлом, чтобы путь не ломался на Windows (двоеточие в «F:\»)
        vf = vf.replace("format=yuv420p[v]", f"ass={ass_file.name},format=yuv420p[v]")

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", str(src)]
    if max_duration:
        cmd += ["-t", f"{max_duration:.2f}"]
    cmd += ["-filter_complex", vf, "-map", "[v]"]
    if info["has_audio"]:
        cmd += ["-map", "0:a:0"]
        if enhance:
            cmd += ["-af", LOUDNORM]
        cmd += ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2"]
    else:
        # Instagram иногда отклоняет ролики без звука — добавляем тихую дорожку
        cmd = cmd[:cmd.index("-filter_complex")] + [
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        ] + cmd[cmd.index("-filter_complex"):]
        cmd += ["-map", "1:a:0", "-shortest", "-c:a", "aac", "-b:a", "128k"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high",
        "-level", "4.1", "-maxrate", "6M", "-bufsize", "12M", "-g", "60",
        "-movflags", "+faststart", str(Path(dst).resolve()),
    ]
    if ass_file is not None:
        cmd = [str(Path(c).resolve()) if c == str(src) else c for c in cmd]
    _run(cmd, cwd=ass_file.parent if ass_file is not None else None)
    return dst


def to_feed_4x5(src: Path, dst: Path) -> Path:
    """Вертикальный ролик 9:16 → 4:5 (1080x1350) для карусели: кадр целиком, по бокам размытый фон.
    Без этого Instagram обрежет верх и низ — пропадут заголовок и субтитры."""
    vf = ("[0:v]split[a][b];[a]scale=1080:1350:force_original_aspect_ratio=increase,crop=1080:1350,"
          "boxblur=30:3,eq=brightness=-0.08[bg];[b]scale=-2:1350[fg];[bg][fg]overlay=(W-w)/2:0,format=yuv420p")
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-filter_complex", vf,
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-b:a", "128k",
          "-movflags", "+faststart", str(dst)])
    return dst


def extract_frame(video: Path, t: float, out: Path) -> Path | None:
    try:
        _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(t, 0):.2f}",
              "-i", str(video), "-frames:v", "1", "-q:v", "3", str(out)])
    except RuntimeError:
        return None
    return out if out.exists() and out.stat().st_size > 0 else None


def make_thumbnail(video: Path, out: Path) -> Path:
    dur = probe(video)["duration"]
    frame = extract_frame(video, min(1.0, dur / 2), out)
    if frame is None:
        raise RuntimeError("Не удалось сделать обложку для видео")
    return frame


# ---------------------------------------------------------------- сравнение роликов

_orb = None


def _orb_detector():
    global _orb
    if _orb is None:
        _orb = cv2.ORB_create(nfeatures=1500)
    return _orb


def _load_gray(path: Path, target_h: int = 720) -> np.ndarray | None:
    data = np.fromfile(str(path), dtype=np.uint8)  # работает и с кириллицей в пути на Windows
    img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    scale = target_h / img.shape[0]
    return cv2.resize(img, (max(1, int(img.shape[1] * scale)), target_h))


def frames_match(img_a: Path, img_b: Path, min_inliers: int = 25) -> bool:
    """
    Один ли это кадр, даже если один вариант обрезан, уменьшен или лежит на размытом фоне.
    Ищем общие точки (ORB) и проверяем, что они согласуются через сдвиг + масштаб.
    """
    a, b = _load_gray(img_a), _load_gray(img_b)
    if a is None or b is None:
        return False
    orb = _orb_detector()
    kp1, d1 = orb.detectAndCompute(a, None)
    kp2, d2 = orb.detectAndCompute(b, None)
    if d1 is None or d2 is None or len(kp1) < 10 or len(kp2) < 10:
        # почти однотонный кадр — сравниваем просто по картинке
        return _small_similarity(a, b) > 0.9
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(d1, d2, k=2)
    good = [m for m, *rest in (p for p in pairs if len(p) == 2) if m.distance < 0.75 * rest[0].distance]
    if len(good) < min_inliers:
        return False
    src = np.float32([kp1[m.queryIdx].pt for m in good])
    dst = np.float32([kp2[m.trainIdx].pt for m in good])
    _, mask = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=6.0)
    return mask is not None and int(mask.sum()) >= min_inliers


def _small_similarity(a: np.ndarray, b: np.ndarray) -> float:
    a = cv2.resize(a, (32, 32)).astype(np.float32).ravel()
    b = cv2.resize(b, (32, 32)).astype(np.float32).ravel()
    a -= a.mean(); b -= b.mean()
    denom = float(np.linalg.norm(a) * np.linalg.norm(b)) or 1.0
    return float(a @ b) / denom


def videos_match(video_a: Path, dur_a: float, video_b: Path, dur_b: float, workdir: Path,
                 points=(0.2, 0.5, 0.8)) -> bool:
    """Сравнивает 3 кадра в одних и тех же местах роликов. Совпали 2 из 3 — это одно видео."""
    workdir.mkdir(parents=True, exist_ok=True)
    dur = min(dur_a, dur_b)
    hits = 0
    for i, p in enumerate(points):
        t = dur * p
        fa = extract_frame(video_a, t, workdir / f"a_{i}.jpg")
        fb = extract_frame(video_b, t, workdir / f"b_{i}.jpg")
        if fa and fb and frames_match(fa, fb):
            hits += 1
    for f in workdir.glob("*.jpg"):
        f.unlink(missing_ok=True)
    return hits >= 2


# ---------------------------------------------------------------- фирменный кружок

def _rounded_rect(img, x0, y0, x1, y1, r, color, thickness):
    """Скруглённый прямоугольник (заливка при thickness=-1) с гладкими краями."""
    if thickness < 0:
        cv2.rectangle(img, (x0 + r, y0), (x1 - r, y1), color, -1, cv2.LINE_AA)
        cv2.rectangle(img, (x0, y0 + r), (x1, y1 - r), color, -1, cv2.LINE_AA)
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r), (x0 + r, y1 - r), (x1 - r, y1 - r)):
            cv2.circle(img, (cx, cy), r, color, -1, cv2.LINE_AA)
    else:
        h = thickness // 2
        for (a, b) in (((x0 + r, y0 + h), (x1 - r, y0 + h)), ((x0 + r, y1 - h), (x1 - r, y1 - h)),
                       ((x0 + h, y0 + r), (x0 + h, y1 - r)), ((x1 - h, y0 + r), (x1 - h, y1 - r))):
            cv2.line(img, a, b, color, thickness, cv2.LINE_AA)
        for (cx, cy), ang in (((x0 + r, y0 + r), 180), ((x1 - r, y0 + r), 270), ((x0 + r, y1 - r), 90),
                              ((x1 - r, y1 - r), 0)):
            cv2.ellipse(img, (cx, cy), (r - h, r - h), ang, 0, 90, color, thickness, cv2.LINE_AA)


def _round_assets(folder: Path, d: int = 940, ring: int = 12, shape: str = "circle") -> tuple[Path, Path]:
    """Маска (круг или квадрат со скруглёнными углами) и белая рамка (PNG), создаются один раз."""
    folder.mkdir(parents=True, exist_ok=True)
    mask, ringp = folder / f"mask_{shape}_{d}.png", folder / f"ring_{shape}_{d}_{ring}.png"
    radius = max(24, d // 18)
    if not mask.exists():
        m = np.zeros((d, d), np.uint8)
        if shape == "circle":
            cv2.circle(m, (d // 2, d // 2), d // 2 - 1, 255, -1, lineType=cv2.LINE_AA)
        else:
            _rounded_rect(m, 0, 0, d - 1, d - 1, radius, 255, -1)
        cv2.imencode(".png", m)[1].tofile(str(mask))
    if not ringp.exists():
        D = d + ring * 2
        r = np.zeros((D, D, 4), np.uint8)
        if shape == "circle":
            cv2.circle(r, (D // 2, D // 2), D // 2 - 2, (255, 255, 255, 255), ring, lineType=cv2.LINE_AA)
        else:
            _rounded_rect(r, 1, 1, D - 2, D - 2, radius + ring, (255, 255, 255, 255), ring)
        cv2.imencode(".png", r)[1].tofile(str(ringp))
    return mask, ringp


def render_round(src: Path, dst: Path, assets: Path, ass_file: Path | None = None,
                 start: float = 0.0, duration: float | None = None, center_y: int = 900,
                 shape: str = "square") -> Path:
    """
    Кружок в своём оформлении: круглое окно с белой рамкой по центру, фон — размытое и затемнённое
    это же видео. Субтитры и крючок (ass_file) поверх. Громкость выравнивается.
    """
    info = probe(src)
    W, H, RING = REELS_W, REELS_H, 10
    D = 940 if shape == "circle" else 1000  # квадрат — почти во всю ширину, кадр виден целиком
    mask, ring = _round_assets(assets, D, RING, shape)
    x, y = (W - D) // 2, center_y - D // 2
    rx, ry = x - RING, y - RING
    vf = (
        "[0:v]split=2[a][b];"
        f"[a]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=14:3,"
        f"scale={W}:{H},eq=brightness=-0.18:saturation=0.8[bg];"
        f"[b]crop='min(iw,ih)':'min(iw,ih)',scale={D}:{D}:flags=lanczos,eq=contrast=1.05:saturation=1.1,format=yuva420p[fg0];"
        f"[1:v]format=gray,scale={D}:{D}[m];[fg0][m]alphamerge[fg];"
        f"[bg][fg]overlay={x}:{y}:shortest=1[v1];[v1][2:v]overlay={rx}:{ry}"
        + (f",ass={ass_file.name}" if ass_file is not None else "")
        + ",setsar=1,fps=30,format=yuv420p[v]"
    )
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.2f}"]
    if duration:
        cmd += ["-t", f"{duration:.2f}"]
    cmd += ["-i", str(Path(src).resolve()), "-loop", "1", "-i", str(mask.resolve()),
            "-loop", "1", "-i", str(ring.resolve())]
    if not info["has_audio"]:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
    cmd += ["-filter_complex", vf, "-map", "[v]"]
    if info["has_audio"]:
        cmd += ["-map", "0:a:0", "-af", LOUDNORM]
    else:
        cmd += ["-map", "3:a:0"]
    cmd += ["-shortest", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-profile:v", "high",
            "-level", "4.1", "-maxrate", "6M", "-bufsize", "12M", "-g", "60",
            "-movflags", "+faststart", str(Path(dst).resolve())]
    _run(cmd, cwd=ass_file.parent if ass_file is not None else None)
    return dst


def concat_videos(parts: list[Path], dst: Path) -> Path:
    """Склейка готовых роликов одного формата (1080x1920, H.264/AAC) с коротким переходом-вспышкой."""
    if len(parts) == 1:
        Path(parts[0]).replace(dst)
        return dst
    n = len(parts)
    inputs, chains, labels = [], [], []
    for i, p in enumerate(parts):
        inputs += ["-i", str(Path(p).resolve())]
        # короткое «затемнение-появление» на стыках делает склейку живой
        fade = f"fade=t=in:st=0:d=0.15" if i else "null"
        chains.append(f"[{i}:v]{fade},setsar=1[v{i}];[{i}:a]aresample=44100[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    fc = ";".join(chains) + ";" + "".join(labels) + f"concat=n={n}:v=1:a=1[v][a]"
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", fc,
           "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
           "-profile:v", "high", "-level", "4.1", "-maxrate", "6M", "-bufsize", "12M", "-g", "60",
           "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(Path(dst).resolve())]
    _run(cmd)
    return dst
