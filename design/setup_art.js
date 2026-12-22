// Картинки окна установщика (design/setup_ui/*.bmp) и значки (logo.ico и др.) — рисуются отсюда, руками не правятся.
// Запуск: node design/setup_art.js <папка для png>, затем python design/setup_art.py <та же папка>
const { chromium } = require('playwright'), path = require('path');
const OUT = process.argv[2] || '.', RED = ['#dc0f2b', '#f43f4b'], BG = '#0e0e10';

// знак: красный квадрат со скруглением и белый треугольник. kind: app | setup (стрелка вниз) | phone (без скругления — углы режет сам телефон)
function sign(n, kind = 'app') {
  const small = n <= 24, p = v => (v * n / 100).toFixed(2), r = kind === 'phone' ? 0 : n * (small ? .2 : .235);
  const tri = small ? [[37, 27], [37, 73], [76, 50]] : [[39.5, 31.5], [39.5, 68.5], [70, 50]];
  const body = kind === 'setup'
    ? `<g fill="none" stroke="#fff" stroke-width="${p(small ? 12 : 9.5)}" stroke-linecap="round" stroke-linejoin="round"><path d="M${p(50)} ${p(24)}V${p(57)}M${p(34)} ${p(43)}L${p(50)} ${p(59)}L${p(66)} ${p(43)}M${p(28)} ${p(76)}H${p(72)}"/></g>`
    : `<path d="M${tri.map(a => p(a[0]) + ' ' + p(a[1])).join('L')}Z" fill="#fff" stroke="#fff" stroke-width="${p(small ? 4 : 9)}" stroke-linejoin="round"/>`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${n}" height="${n}" viewBox="0 0 ${n} ${n}"><defs><linearGradient id="g${n}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="${RED[0]}"/><stop offset="1" stop-color="${RED[1]}"/></linearGradient></defs><rect width="${n}" height="${n}" rx="${r}" fill="url(#g${n})"/>${body}</svg>`;
}

const T = {
  ru: { name: 'ИИ-офис', tag: 'Студия видео на твоём ПК', f: ['Идеи и сценарии', 'Озвучка и монтаж', 'Публикация в соцсети'], steps: ['Папка', 'Установка', 'Готово'],
    h1: 'Установка', s1: 'Выбери папку или оставь как есть.', dir: 'Куда установить', desk: 'Ярлык на рабочем столе', menu: 'Ярлык в меню «Пуск»', net: 'Ещё около 250 МБ скачается во время установки. Нужен интернет.',
    h2: 'Устанавливаю', rows: ['Файлы программы', 'Python для офиса', 'Окно программы', 'Монтаж и анимация'], wait: 'Не закрывай окно: обычно это 1–3 минуты.',
    h3: 'Готово', s3: 'ИИ-офис установлен.', l3: ['Офис откроется в своём окне', 'При первом запуске поможет мастер', 'В нём подключишь ИИ и свои каналы'], install: 'Установить', open: 'Открыть ИИ-офис', change: 'Изменить' },
  uk: { name: 'ШІ-офіс', tag: 'Студія відео на твоєму ПК', f: ['Ідеї та сценарії', 'Озвучення та монтаж', 'Публікація в соцмережі'], steps: ['Папка', 'Встановлення', 'Готово'],
    h1: 'Встановлення', s1: 'Вибери папку або залиш як є.', dir: 'Куди встановити', desk: 'Ярлик на робочому столі', menu: 'Ярлик у меню «Пуск»', net: 'Ще близько 250 МБ завантажиться під час встановлення. Потрібен інтернет.',
    h2: 'Встановлюю', rows: ['Файли програми', 'Python для офісу', 'Вікно програми', 'Монтаж і анімація'], wait: 'Не закривай вікно: зазвичай це 1–3 хвилини.',
    h3: 'Готово', s3: 'ШІ-офіс встановлено.', l3: ['Офіс відкриється у своєму вікні', 'Перший запуск почне майстер', 'У ньому підключиш ШІ та свої канали'], install: 'Встановити', open: 'Відкрити ШІ-офіс', change: 'Змінити' },
};
const css = `*{margin:0;box-sizing:border-box}body{font:400 14px/1.45 Inter,"Segoe UI",sans-serif;color:#fff;background:${BG}}svg{display:block}
.L{width:436px;height:544px;position:relative;overflow:hidden;background:linear-gradient(155deg,#26060c 0%,#6d0a1a 52%,#c8142c 100%)}
.L .big{position:absolute;left:128px;top:-46px;opacity:.13}
.L .in{position:absolute;left:44px;right:36px;bottom:44px}.L h1{font-size:40px;line-height:1.1;letter-spacing:-.6px;font-weight:800;margin:22px 0 6px}
.L .tag{font-size:16px;color:#ffdfe2}.L ul{list-style:none;padding:18px 0 0;margin-top:20px;border-top:1px solid #ffffff2e;display:grid;gap:7px;color:#ffe9eb;font-size:14px}
.R{width:444px;height:544px;position:relative;background:${BG}}.R>*{position:absolute}
.st{left:40px;right:40px;top:62px;display:flex;gap:8px}.st div{flex:1;font-size:12px;color:#8d8d95;padding-top:9px;border-top:3px solid #2b2b31}.st .d{border-color:${RED[1]};color:#c9c9d0}.st .a{border-color:${RED[1]};color:#fff;font-weight:600}
.R h2{left:40px;top:122px;font-size:32px;line-height:1.1;letter-spacing:-.5px;font-weight:800}.R .s{left:40px;right:40px;top:166px;color:#a3a3ac}
.box{left:40px;width:364px;border-radius:12px;background:#18181c;border:1px solid #2b2b31}.m{color:#a3a3ac}
.ck{left:70px;font-size:14px}.row{left:62px;font-size:14px}`;
const steps = (t, i) => `<div class="st">${t.steps.map((s, k) => `<div class="${k < i ? 'd' : k === i ? 'a' : ''}">${s}</div>`).join('')}</div>`;
const li = s => `<li style="display:flex;gap:10px;align-items:center"><svg width="7" height="8"><path d="M0 0L7 4L0 8Z" fill="#fff"/></svg>${s}</li>`;
const PG = {
  left: t => [436, 544, `<div class="L"><svg class="big" width="430" height="500" viewBox="0 0 430 500"><path d="M30 40V460L400 250Z" fill="#fff" stroke="#fff" stroke-width="50" stroke-linejoin="round"/></svg><div class="in">${sign(92)}<h1>${t.name}</h1><div class="tag">${t.tag}</div><ul>${t.f.map(li).join('')}</ul></div></div>`],
  r1: t => [444, 544, `<div class="R">${steps(t, 0)}<h2>${t.h1}</h2><div class="s">${t.s1}</div><div class="m" style="left:40px;top:218px;font-size:13px">${t.dir}</div><div class="box" style="top:242px;height:52px"></div><div class="ck" style="top:318px">${t.desk}</div><div class="ck" style="top:350px">${t.menu}</div><div class="m" style="left:40px;right:40px;top:396px;font-size:13px">${t.net}</div></div>`],
  r2: t => [444, 544, `<div class="R">${steps(t, 1)}<h2>${t.h2}</h2><div class="box" style="top:270px;height:158px"></div>${t.rows.map((s, k) => `<div class="row" style="top:${286 + k * 34}px;left:86px">${s}</div>`).join('')}<div class="m" style="left:40px;right:40px;top:448px;font-size:13px">${t.wait}</div></div>`],
  r3: t => [444, 544, `<div class="R">${steps(t, 2)}<h2>${t.h3}</h2><div class="s">${t.s3}</div><div class="box" style="top:214px;padding:18px 20px;display:grid;gap:12px;font-size:14px">${t.l3.map(s => `<div style="display:flex;gap:12px;align-items:center"><svg width="16" height="16" viewBox="0 0 16 16"><circle cx="8" cy="8" r="8" fill="${RED[1]}"/><path d="M4.6 8.3l2.3 2.3 4.5-4.8" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>${s}</div>`).join('')}</div></div>`],
  btn_install: t => [364, 56, btn(t.install)], btn_open: t => [364, 56, btn(t.open)],
  btn_change: t => [96, 34, `<div style="background:#18181c;height:34px"><div style="height:34px;border-radius:9px;background:#2b2b31;display:grid;place-items:center;font-size:13px;font-weight:600">${t.change}</div></div>`],
};
const btn = s => `<div style="height:56px;border-radius:13px;background:linear-gradient(90deg,${RED[0]},${RED[1]});display:grid;place-items:center;font-size:17px;font-weight:700">${s}</div>`;
const ico = (bg, b) => `<div style="width:32px;height:32px;background:${bg};display:grid;place-items:center">${b}</div>`;
const CH = `<svg width="22" height="22" viewBox="0 0 22 22">`, dot = b => `<div style="width:18px;height:18px;background:#18181c"><svg width="18" height="18" viewBox="0 0 18 18">${b}</svg></div>`;
const ONE = {
  chk_on: [22, 22, `${CH}<rect width="22" height="22" rx="6" fill="${RED[1]}"/><path d="M6 11.4l3.4 3.4L16 8" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`],
  chk_off: [22, 22, `${CH}<rect x=".75" y=".75" width="20.5" height="20.5" rx="5.5" fill="#18181c" stroke="#5a5a63" stroke-width="1.5"/></svg>`],
  w_close: [32, 32, ico(BG, `<svg width="12" height="12"><path d="M1 1L11 11M11 1L1 11" stroke="#a3a3ac" stroke-width="1.6" stroke-linecap="round"/></svg>`)],
  w_min: [32, 32, ico(BG, `<svg width="12" height="12"><path d="M1 6H11" stroke="#a3a3ac" stroke-width="1.6" stroke-linecap="round"/></svg>`)],
  bar_bg: [364, 8, `<div style="height:8px;border-radius:4px;background:#2b2b31"></div>`],
  bar_fg: [364, 8, `<div style="height:8px;border-radius:4px;background:linear-gradient(90deg,${RED[0]},${RED[1]})"></div>`],
  s_wait: [18, 18, dot('<circle cx="9" cy="9" r="7.2" fill="none" stroke="#4a4a52" stroke-width="1.6"/>')],
  s_work: [18, 18, dot(`<circle cx="9" cy="9" r="7.2" fill="none" stroke="#4a4a52" stroke-width="1.6"/><path d="M9 1.8A7.2 7.2 0 0 1 16.2 9" fill="none" stroke="${RED[1]}" stroke-width="2.2" stroke-linecap="round"/>`)],
  s_ok: [18, 18, dot(`<circle cx="9" cy="9" r="8" fill="${RED[1]}"/><path d="M5.3 9.3l2.5 2.5 4.9-5.2" fill="none" stroke="#fff" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>`)],
  s_warn: [18, 18, dot('<circle cx="9" cy="9" r="8" fill="#f6c652"/><path d="M9 4.8V9.8M9 12.8V13" stroke="#1a1400" stroke-width="2" stroke-linecap="round"/>')],
};
(async () => {
  const b = await chromium.launch(), hi = await b.newPage({ deviceScaleFactor: 2 }), lo = await b.newPage();
  const shot = async (p, w, h, html, name, clear) => { await p.setViewportSize({ width: w, height: h }); await p.setContent(`<style>${css}${clear ? 'body{background:transparent}' : ''}</style>${html}`); await p.screenshot({ path: path.join(OUT, name + '.png'), omitBackground: !!clear }); };
  for (const [l, t] of Object.entries(T)) for (const [k, f] of Object.entries(PG)) await shot(hi, ...f(t), 'ui_' + k + (l === 'uk' ? '_uk' : ''));
  for (const [k, a] of Object.entries(ONE)) await shot(hi, ...a, 'ui_' + k);
  for (const [k, ns] of [['app', [16, 20, 24, 32, 40, 48, 64, 128, 256]], ['setup', [16, 20, 24, 32, 40, 48, 64, 128, 256]], ['phone', [192, 512]]]) for (const n of ns) await shot(lo, n, n, sign(n, k), `ic_${k}_${n}`, true);
  await b.close();
})();
