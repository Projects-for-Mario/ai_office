// Пример: «рисуется рукой» — акварельное солнце, холмы и штриховка; анимация появления за 5 секунд
const CONFIG = { w: 1080, h: 1920, fps: 30, seconds: 5, seed: 7, bg: '#f5efe0' };

function draw(brush, t, i, W, H) {
  const k = Math.min(1, t / 4);                 // прогресс 0→1
  // небо — акварель
  brush.noStroke(); brush.noHatch();
  brush.fill('#9cc9e6', 70); brush.fillBleed(0.25); brush.fillTexture(0.4, 0.3);
  brush.rect(60, 120, W - 120, H * 0.55 * Math.max(0.05, k));
  // солнце
  brush.noFill();
  brush.fill('#f4a259', 110); brush.fillBleed(0.3);
  brush.circle(W * 0.68, H * 0.25, W * 0.15 * Math.min(1, k * 1.6));
  brush.noFill();
  // холмы карандашом + штриховка
  brush.set('2B', '#2b2b2b', 1.2);
  const n = Math.floor(8 * k);
  for (let j = 0; j < n; j++) {
    const y = H * 0.62 + j * H * 0.036;
    brush.spline([[40, y], [W * 0.35, y - 90], [W * 0.65, y + 40], [W - 40, y - 60]], 0.6);
  }
  // подпись тушью
  if (k > 0.6) { brush.set('marker', '#c0392b', 1.4); brush.line(160, H - 260, 160 + (W - 320) * Math.min(1, (k - 0.6) / 0.4), H - 260); }
}
