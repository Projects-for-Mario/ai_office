"""
Поиск текста, уже вшитого в видео (субтитры, заголовки, логотипы).
Модель — детектор текста PP-OCRv3 (Apache 2.0), файл text_det.onnx рядом со скриптом, ~2,4 МБ.
Работает на любом языке: ищет «где текст», а не «какой текст».
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import cv2
import numpy as np

MODEL = Path(__file__).resolve().parent / "text_det.onnx"
_sess = None


def _session():
    global _sess
    if _sess is None:
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        _sess = ort.InferenceSession(str(MODEL), opts, providers=["CPUExecutionProvider"])
    return _sess


def detect_boxes(img: np.ndarray, side: int = 736) -> list[tuple[float, float, float, float]]:
    """Возвращает рамки текста (x0, y0, x1, y1) в долях кадра."""
    h, w = img.shape[:2]
    k = side / max(h, w)
    nh, nw = max(32, int(round(h * k / 32)) * 32), max(32, int(round(w * k / 32)) * 32)
    x = cv2.resize(img, (nw, nh)).astype(np.float32) / 255.0
    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) / np.array([0.229, 0.224, 0.225], np.float32)
    x = x.transpose(2, 0, 1)[None]
    sess = _session()
    prob = sess.run(None, {sess.get_inputs()[0].name: x})[0][0, 0]
    mask = (prob > 0.3).astype(np.uint8)
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    boxes = []
    cnts, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for c in cnts:
        bx, by, bw, bh = cv2.boundingRect(c)
        if bw < 6 or bh < 5:
            continue
        if float(prob[by:by + bh, bx:bx + bw].mean()) < 0.45:
            continue
        pad = bh * 0.4  # рамка детектора «внутри» букв — расширяем
        boxes.append((max(0, bx - pad) / nw, max(0, by - pad) / nh,
                      min(nw, bx + bw + pad) / nw, min(nh, by + bh + pad) / nh))
    return boxes


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def _frame(video: Path, t: float) -> np.ndarray | None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=-2:720", "-f", "image2pipe", "-vcodec", "png", "-"],
                       capture_output=True)
    if r.returncode != 0 or not r.stdout:
        return None
    return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)


def analyze_video(video: Path, duration: float, samples: int = 16) -> dict:
    """
    Смотрит кадры по всему ролику и решает:
      subs  — в видео уже есть субтитры (текст по центру, который меняется от кадра к кадру);
      title — сверху висит постоянная надпись/заголовок (тогда свой «крючок» не ставим);
      text_frac — доля кадров с меняющимся текстом.
    """
    frames, edges = [], []
    for i in range(samples):
        t = duration * (0.06 + 0.88 * i / max(1, samples - 1))
        f = _frame(video, t)
        if f is not None:
            frames.append(detect_boxes(f))
            edges.append(cv2.Canny(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), 80, 200))
    if not frames:
        return {"subs": False, "title": False, "text_frac": 0.0}
    n = len(frames)
    k3 = np.ones((3, 3), np.uint8)

    def same_pixels(box, i, j) -> bool:
        """Тот же текст в том же месте? Сравниваем контуры букв в рамке на двух кадрах."""
        h, w = edges[i].shape
        x0, y0, x1, y1 = int(box[0] * w), int(box[1] * h), int(box[2] * w) + 1, int(box[3] * h) + 1
        a, b = edges[i][y0:y1, x0:x1], edges[j][y0:y1, x0:x1]
        na = int(np.count_nonzero(a))
        if na < 15:
            return False
        overlap = np.count_nonzero(cv2.bitwise_and(a, cv2.dilate(b, k3)))
        # постоянная надпись совпадает почти полностью (0.92–0.99); разные фразы субтитров в той же строке
        # дают 0.7–0.85 — у плотного текста контуры букв частично ложатся друг на друга
        return overlap / na > 0.88

    def is_static(box, fi):
        hits = sum(1 for j in range(n) if j != fi and same_pixels(box, fi, j))
        return hits >= 0.5 * (n - 1)

    sub_frames = 0
    title = False
    for fi, bs in enumerate(frames):
        has_sub = False
        for b in bs:
            bw, bh, cx = b[2] - b[0], b[3] - b[1], (b[0] + b[2]) / 2
            static = is_static(b, fi)
            if static:
                # постоянная крупная надпись в верхней трети — чужой заголовок
                if b[1] < 0.35 and bw > 0.3 and bh > 0.02:
                    title = True
                continue
            # меняющийся текст по центру по горизонтали, строкой (не огромный блок на весь кадр)
            if 0.3 < cx < 0.7 and bh < 0.2 and bw > 0.08:
                has_sub = True
        sub_frames += has_sub
    frac = sub_frames / n
    return {"subs": frac >= 0.3, "title": title, "text_frac": round(frac, 2)}


if __name__ == "__main__":  # быстрая проверка: python text_detect.py видео.mp4  или  картинка.png
    import sys
    p = Path(sys.argv[1])
    if p.suffix.lower() in (".png", ".jpg", ".jpeg"):
        print(detect_boxes(cv2.imread(str(p))))
    else:
        import json
        d = float(json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                             "json", str(p)], capture_output=True, text=True).stdout)["format"]["duration"])
        print(analyze_video(p, d))
