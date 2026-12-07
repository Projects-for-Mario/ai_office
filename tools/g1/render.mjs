// p5.brush → кадры PNG → видео MP4 (или одна картинка). Без p5.js, через Edge/Chrome без окна.
// node render.mjs <скетч.js> <выход.mp4|.png> [--w 1080 --h 1920 --fps 30 --seconds 6 --seed 7 --accumulate --bg "#f5f0e0"]
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { spawnSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const a = process.argv.slice(2);
if (a.length < 2) { console.log('node render.mjs sketch.js out.mp4|out.png [--w --h --fps --seconds --seed --accumulate --bg]'); process.exit(1); }
const [sketch, out] = a;
const opt = (k, d) => { const i = a.indexOf('--' + k); return i > 0 ? a[i + 1] : d; };
const src = fs.readFileSync(sketch, 'utf8');
const m = src.match(/const\s+CONFIG\s*=\s*(\{[\s\S]*?\})\s*;?\s*\n/);
let cfg = {};
try { cfg = m ? Function('return ' + m[1])() : {}; } catch { cfg = {}; }
cfg.w = +opt('w', cfg.w || 1080); cfg.h = +opt('h', cfg.h || 1920); cfg.fps = +opt('fps', cfg.fps || 30);
const fullSec = cfg.seconds ?? 6;
cfg.seconds = +opt('seconds', fullSec); cfg.seed = +opt('seed', cfg.seed || 1); cfg.bg = opt('bg', cfg.bg || '#f5f0e0');
if (a.includes('--accumulate')) cfg.accumulate = true;
const still = out.toLowerCase().endsWith('.png') || cfg.seconds <= 0;
const n = still ? 1 : Math.max(1, Math.round(cfg.fps * cfg.seconds));

function findBrowser() {
  const c = [process.env.CHROME_PATH,
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', 'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Google/Chrome/Application/chrome.exe', path.join(process.env.LOCALAPPDATA || '', 'Google/Chrome/Application/chrome.exe'),
    '/usr/bin/chromium', '/usr/bin/google-chrome'].filter(Boolean);
  return c.find(p => { try { return fs.existsSync(p); } catch { return false; } });
}
let puppeteer;
try { puppeteer = (await import('puppeteer-core')).default; }
catch { console.error('нет puppeteer-core: выполни «npm install» в папке ' + HERE); process.exit(2); }
const exe = findBrowser();
if (!exe) { console.error('не нашёл Edge/Chrome — укажи путь в переменной CHROME_PATH'); process.exit(3); }

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'p5brush-'));
fs.copyFileSync(path.join(HERE, 'brush.js'), path.join(tmp, 'brush.js'));
fs.writeFileSync(path.join(tmp, 'sketch.js'), src);
fs.writeFileSync(path.join(tmp, 'page.html'), fs.readFileSync(path.join(HERE, 'page.html'), 'utf8').replace('<script>', '<script src="sketch.js"></script><script>'));
const browser = await puppeteer.launch({ executablePath: exe, headless: true,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--allow-file-access-from-files', ...(process.platform === 'linux' ? ['--no-sandbox'] : [])] });
try {
  const page = await browser.newPage();
  const errs = [];
  page.on('pageerror', e => errs.push(String(e))); page.on('console', mm => { if (mm.type() === 'error') errs.push(mm.text()); });
  await page.setViewport({ width: cfg.w, height: cfg.h });
  await page.goto(pathToFileURL(path.join(tmp, 'page.html')).href);
  await page.evaluate(c => window.__init(c), cfg);
  const fdir = still ? tmp : path.join(tmp, 'frames');
  fs.mkdirSync(fdir, { recursive: true });
  for (let i = 0; i < n; i++) {
    const url = await page.evaluate(k => window.__frame(k), still ? Math.round(cfg.fps * (cfg.stillAt ?? fullSec)) : i);
    const file = still ? out : path.join(fdir, String(i).padStart(5, '0') + '.png');
    fs.writeFileSync(file, Buffer.from(url.split(',')[1], 'base64'));
    if (!still && i % Math.max(1, Math.round(n / 10)) === 0) console.log(`кадр ${i + 1}/${n}`);
  }
  if (errs.length) console.error('ошибки в скетче:\n' + errs.join('\n'));
  if (!still) {
    const r = spawnSync(process.env.FFMPEG || 'ffmpeg', ['-y', '-loglevel', 'error', '-framerate', String(cfg.fps), '-i', path.join(fdir, '%05d.png'),
      '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '18', '-preset', 'veryfast', out], { stdio: 'inherit' });
    if (r.status !== 0) { console.error('ffmpeg не собрал видео'); process.exit(4); }
  }
  console.log(`✅ готово: ${out} (${n} кадр., ${cfg.w}×${cfg.h})`);
} finally {
  await browser.close();
  fs.rmSync(tmp, { recursive: true, force: true });
}
