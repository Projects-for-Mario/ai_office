"use strict";
/* Страница «Нагрузка ПК»: сколько ресурсов можно брать офису, что занято сейчас и что посоветовать этому ПК. */
window.PcLoad = (() => {
  const CSS = `
  .pl{max-width:1080px} .pl-top{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px} .pl-top button{flex:1 1 190px;text-align:left;border:1px solid var(--line);border-radius:12px;background:var(--panel);color:var(--txt);padding:12px 15px;font:inherit;cursor:pointer}
  .pl-top button b{display:block;font-size:15px} .pl-top button span{color:var(--muted);font-size:12.5px;line-height:1.35;display:block;margin-top:2px} .pl-top button:hover{border-color:var(--muted)} .pl-top button.on{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
  .pl-key{display:flex;flex-wrap:wrap;gap:6px 18px;color:var(--muted);font-size:12.5px;margin:0 0 10px} .pl-key i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:7px;vertical-align:-1px}
  .pl-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:12px} .pl-c{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px 17px 15px;min-width:0}
  .pl-h{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap} .pl-h b{font-size:15px;flex:1} .pl-v{font-size:22px;font-weight:700} .pl-v small{font-size:13px;font-weight:400;color:var(--muted)}
  .pl-m{position:relative;height:10px;border-radius:5px;background:var(--bg);margin:12px 0 6px;display:flex;gap:2px} .pl-m i{height:100%;border-radius:4px;min-width:0} .pl-m .o{background:var(--accent)} .pl-m .p{background:color-mix(in srgb,var(--muted) 55%,var(--panel))}
  .pl-m .l{position:absolute;top:-4px;bottom:-4px;width:3px;border-radius:2px;background:var(--txt);transform:translateX(-1px)}
  .pl-s{position:relative;height:44px;margin:6px 0 10px} .pl-s svg{width:100%;height:100%;display:block;overflow:visible} .pl-s path{fill:none;stroke-width:2;vector-effect:non-scaling-stroke;stroke-linejoin:round} .pl-s .x{position:absolute;top:0;bottom:0;width:1px;background:var(--muted);display:none;pointer-events:none}
  .pl-t{position:absolute;bottom:100%;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:5px 9px;font-size:12px;white-space:nowrap;display:none;pointer-events:none;z-index:3;transform:translateX(-50%)}
  .pl-r{display:flex;align-items:center;gap:12px;margin-top:8px} .pl-r input[type=range]{flex:1;min-width:0;accent-color:var(--accent);height:24px;cursor:pointer} .pl-r output{min-width:118px;text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
  .pl-n{color:var(--muted);font-size:13px;margin:8px 0 0;max-width:68ch} .pl-a{border:0;background:none;color:var(--accent2);font:inherit;font-size:13px;font-weight:600;cursor:pointer;padding:4px 0} .pl-a:hover{text-decoration:underline} .pl-a[disabled]{color:var(--muted);cursor:default;text-decoration:none}
  .pl-hard{display:flex;gap:12px;align-items:center;margin-top:10px;padding-top:10px;border-top:1px solid var(--line)} .pl-hard div{flex:1;font-size:13.5px} .pl-hard span{display:block;color:var(--muted);font-size:12.5px}
  .pl-w{width:100%;border-collapse:collapse;font-size:14px} .pl-w th{color:var(--muted);font-weight:600;font-size:12.5px;text-align:right;padding:4px 0 8px} .pl-w th:first-child,.pl-w td:first-child{text-align:left;overflow-wrap:anywhere} .pl-w td{padding:8px 0;border-top:1px solid var(--line);text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap} .pl-w td:first-child{white-space:normal} .pl-w th+th,.pl-w td+td{width:92px}
  .pl-warn{border:1px solid var(--warn);border-radius:12px;padding:11px 15px;margin:0 0 14px;font-size:14px}`;
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const num = v => String(v).replace(".", ",");
  let D = null, BOX = null, T = 0, DRAG = "", SEND = 0;
  const MODES = [["quiet", "Тихо", "Ты работаешь или играешь — офис почти не заметен"], ["normal", "Обычно", "Подобрано под этот ПК, хватает и офису, и тебе"], ["full", "На полную", "Без ограничений: ролики готовятся быстрее всего"]];

  /* ползунки: интернет — удобная шкала, а не ровная */
  const NET = [1, 2, 3, 5, 8, 10, 15, 20, 30, 50, 75, 100, 150, 200, 300, 500, 0];
  const near = v => v ? NET.slice(0, -1).reduce((b, x, i) => Math.abs(x - v) < Math.abs(NET[b] - v) ? i : b, 0) : NET.length - 1;
  const R = {
    ram: {min: () => 2, max: () => Math.max(3, D.pc.ram), pos: v => v || D.pc.ram, val: p => p >= D.pc.ram ? 0 : p, txt: v => v ? `${num(v)} ГБ` : "без лимита"},
    cpu: {min: () => 10, max: () => 100, step: 5, pos: v => v, val: p => p, txt: v => v < 100 ? v + "%" : "без лимита"},
    gpu: {min: () => 0, max: () => 100, step: 5, pos: v => v, val: p => p, txt: v => v <= 0 ? "не использовать" : v < 100 ? v + "%" : "без лимита"},
    down: {min: () => 0, max: () => NET.length - 1, pos: near, val: p => NET[p], txt: v => v ? `${num(v)} Мбит/с` : "без лимита"},
    up: {min: () => 0, max: () => NET.length - 1, pos: near, val: p => NET[p], txt: v => v ? `${num(v)} Мбит/с` : "без лимита"}};
  /* что изменится — словами, пока двигаешь ползунок */
  function effect(k, v){
    const r = D.rec[k], pc = D.pc;
    if (k === "ram") return !v ? "Офис возьмёт столько, сколько нужно роликам." : v < 4 ? "Хватит на нарезку и простой монтаж по одному ролику. Мультики и 3D будут делаться заметно дольше." : v < 8 ? "Хватит на один ролик за раз, в том числе мультик. Второй подождёт своей очереди." : "Хватит на два ролика сразу или на тяжёлый 3D-мультик.";
    if (k === "cpu") return v >= 100 ? "Все ядра доступны офису, но при нехватке Windows всё равно сначала отдаст их твоим программам." : `Монтаж и рендер займут не больше ${Math.max(1, Math.round(pc.threads * v / 100))} из ${pc.threads} потоков` + (v < 45 ? " и будут идти примерно вдвое дольше." : ".");
    if (k === "gpu") return v <= 0 ? "Видеокарта полностью свободна. Монтаж и расшифровка речи пойдут на процессоре — это в несколько раз дольше." : v >= 100 ? "Видеокарта работает на полной скорости." : "Офис делает короткие паузы в рендере, поэтому игра или видео на экране остаются плавными.";
    if (k === "down") return v ? `Час записи стрима скачается примерно за ${Math.max(1, Math.round(2.7 * 8000 / v / 60))} мин.` : "Записи и ролики качаются на полной скорости.";
    return v ? `Ролик 50 МБ уйдёт в соцсеть примерно за ${Math.max(1, Math.round(400 / v))} сек.` : "Готовые ролики уходят в соцсети на полной скорости.";
  }
  const meter = (off, pc, max, lim) => { const w = v => Math.max(0, Math.min(100, v / max * 100)); return `<i class="o" style="width:${w(off)}%"></i><i class="p" style="width:${Math.max(0, w(pc) - w(off))}%"></i>${lim ? `<span class="l" style="left:${w(lim)}%" title="Лимит"></span>` : ""}`; };
  const rng = k => { const x = R[k], v = D.lim[k], rec = D.rec[k], has = k === "ram" || k === "cpu" || k === "gpu" ? true : rec > 0; const val = x.val(x.pos(rec));
    return `<div class="pl-r"><input type="range" data-k="${k}" aria-label="${k}" min="${x.min()}" max="${x.max()}" step="${x.step || 1}" value="${x.pos(v)}"><output data-o="${k}">${x.txt(v)}</output></div>
      <p class="pl-n" data-e="${k}">${effect(k, v)}</p>${has ? `<button class="pl-a" data-r="${k}" ${val === v ? "disabled" : ""} title="${esc(D.rec.why[k])}">${val === v ? "Стоит как рекомендуется" : `Поставить рекомендуемое: ${x.txt(val)}`}</button>` : ""}<p class="pl-n">${esc(D.rec.why[k])}</p>`; };
  const spark = id => `<div class="pl-s" data-s="${id}"><svg viewBox="0 0 100 40" preserveAspectRatio="none" aria-hidden="true"><path class="b"></path><path class="a"></path></svg><span class="x"></span><span class="pl-t"></span></div>`;
  function draw(){
    const p = D.pc;
    BOX.innerHTML = `<div class="pl"><div class="h1">Нагрузка ПК</div><p class="sub">${esc([p.cpu, p.threads + " потоков", p.ram + " ГБ памяти", p.gpu && p.gpu + (p.vram ? ` ${p.vram} ГБ` : ""), p.laptop && "ноутбук"].filter(Boolean).join(" · "))}</p>
      <div id="plNote"></div>
      <div class="pl-top">${MODES.map(([k, n, h]) => `<button data-m="${k}" class="${D.lim.mode === k ? "on" : ""}" aria-pressed="${D.lim.mode === k}"><b>${n}${k === "normal" ? " — рекомендуем" : ""}</b><span>${h}</span></button>`).join("")}</div>
      <div class="pl-key"><span><i style="background:var(--accent)"></i>Офис</span><span><i style="background:color-mix(in srgb,var(--muted) 55%,var(--panel))"></i>Другие программы</span><span><i style="background:var(--txt);width:3px"></i>Лимит офиса</span><span>${D.lim.mode === "own" ? "Сейчас твои собственные значения" : ""}</span></div>
      <div class="pl-grid">
        <div class="pl-c"><div class="pl-h"><b>Память</b><span class="pl-v" data-v="ram"></span></div><div class="pl-m" data-mt="ram"></div>${spark("ram")}${rng("ram")}
          <div class="pl-hard"><div>Жёсткое ограничение<span>${D.lim.ram ? "Windows не даст офису ни байта сверх лимита. Если ролику не хватит, этап остановится и повторится" : "Сначала выбери лимит памяти"}</span></div><label class="swt"><input type="checkbox" id="plHard" ${D.lim.hard ? "checked" : ""} ${D.lim.ram ? "" : "disabled"}><i></i></label></div></div>
        <div class="pl-c"><div class="pl-h"><b>Процессор</b><span class="pl-v" data-v="cpu"></span></div><div class="pl-m" data-mt="cpu"></div>${spark("cpu")}${rng("cpu")}</div>
        <div class="pl-c"><div class="pl-h"><b>Видеокарта</b><span class="pl-v" data-v="gpu"></span></div><div class="pl-m" data-mt="gpu"></div>${spark("gpu")}${p.gpu ? rng("gpu") : `<p class="pl-n">${esc(D.rec.why.gpu)}</p>`}</div>
        <div class="pl-c"><div class="pl-h"><b>Интернет</b><span class="pl-v" data-v="net"></span></div>
          <p class="pl-n" style="margin:4px 0 0">Скорость всего ПК</p>${spark("net")}
          <b style="font-size:13.5px">Скачивание</b>${rng("down")}<b style="font-size:13.5px;display:block;margin-top:14px">Отдача</b>${rng("up")}</div>
      </div>
      <div class="pl-c" style="margin-top:12px"><div class="pl-hard" style="margin:0;padding:0;border:0"><div><b>Притихнуть, когда запущена игра</b><span>Офис сам заметит игру на весь экран, возьмёт не больше четверти процессора и не будет начинать новые этапы. После игры всё вернётся</span></div><label class="swt"><input type="checkbox" id="plGame" ${D.lim.game ? "checked" : ""}><i></i></label></div></div>
      <div class="pl-c" style="margin-top:12px"><b style="font-size:15px">Что сейчас работает в офисе</b><div id="plWho" style="margin-top:8px"></div></div></div>`;
    live();
  }
  function line(id, a, b, max){
    const box = BOX.querySelector(`[data-s="${id}"]`); if (!box) return;
    const n = D.hist.length, pt = arr => arr.map((v, i) => `${i ? "L" : "M"}${(n < 2 ? 100 : i / (n - 1) * 100).toFixed(2)} ${(39 - Math.min(1, v / max) * 37).toFixed(2)}`).join("");
    const [pa, pb] = [box.querySelector(".a"), box.querySelector(".b")];
    pa.setAttribute("d", pt(a)); pa.style.stroke = "var(--accent)"; pb.setAttribute("d", pt(b)); pb.style.stroke = "color-mix(in srgb,var(--muted) 70%,var(--panel))";
  }
  function live(){
    const n = D.now, l = D.lim, H = D.hist, c = i => H.map(r => r[i]);
    const set = (k, h) => { const e = BOX.querySelector(`[data-v="${k}"]`); if (e) e.innerHTML = h; }, mt = (k, h) => { const e = BOX.querySelector(`[data-mt="${k}"]`); if (e) e.innerHTML = h; };
    set("ram", `${num((n.ram || 0).toFixed(1))} ГБ <small>${l.ram ? `из ${l.ram}, всего` : "всего"} на ПК занято ${num((n.ram_pc || 0).toFixed(1))}</small>`); mt("ram", meter(n.ram, n.ram_pc, n.ram_all || D.pc.ram, l.ram));
    set("cpu", `${n.cpu || 0}% <small>весь ПК ${n.cpu_pc || 0}%</small>`); mt("cpu", meter(n.cpu, n.cpu_pc, 100, l.cpu < 100 ? l.cpu : 0));
    set("gpu", `${n.gpu || 0}% <small>весь ПК ${n.gpu_pc || 0}%</small>`); mt("gpu", meter(n.gpu, n.gpu_pc, 100, l.gpu < 100 ? l.gpu : 0));
    set("net", `<small>↓</small> ${num(n.down || 0)} <small>↑</small> ${num(n.up || 0)} <small>Мбит/с</small>`);
    line("ram", c(3), c(4), n.ram_all || D.pc.ram); line("cpu", c(1), c(2), 100); line("gpu", c(5), c(6), 100); line("net", c(7), c(8), Math.max(5, ...c(7), ...c(8)));
    BOX.querySelector("#plNote").innerHTML = D.note ? `<div class="pl-warn">${esc(D.note)}</div>` : "";
    BOX.querySelector("#plWho").innerHTML = `<table class="pl-w"><tr><th>Задача</th><th>Процессор</th><th>Память</th><th>Видеокарта</th></tr>${D.who.map(w => `<tr><td>${esc(w.name)}</td><td>${num(w.cpu)}%</td><td>${w.ram < 1 ? Math.round(w.ram * 1024) + " МБ" : num(w.ram.toFixed(1)) + " ГБ"}</td><td>${w.gpu ? w.gpu + "%" : "—"}</td></tr>`).join("")}</table>`;
  }
  const get = async () => { const r = await fetch("/api/load", {cache: "no-store"}); return r.json(); };
  async function send(b){ clearTimeout(SEND); const r = await (await fetch("/api/load", {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(b)})).json(); if (r.view) { D = r.view; draw(); } const t = document.getElementById("toast"); if (t && r.msg) { t.textContent = r.msg; t.style.display = "block"; clearTimeout(t._h); t._h = setTimeout(() => t.style.display = "none", 3000); } }
  function wire(){
    BOX.oninput = e => { const k = e.target.dataset.k; if (!k) return; DRAG = k; const v = R[k].val(+e.target.value); BOX.querySelector(`[data-o="${k}"]`).textContent = R[k].txt(v); BOX.querySelector(`[data-e="${k}"]`).textContent = effect(k, v); };
    BOX.onchange = e => { const k = e.target.dataset.k; DRAG = ""; if (k) send({[k]: R[k].val(+e.target.value)}); else if (e.target.id === "plHard") send({hard: e.target.checked ? 1 : 0}); else if (e.target.id === "plGame") send({game: e.target.checked ? 1 : 0}); };
    BOX.onclick = e => { const m = e.target.closest("[data-m]"), r = e.target.closest("[data-r]"); if (m) send({mode: m.dataset.m}); else if (r) { const k = r.dataset.r; send({[k]: R[k].val(R[k].pos(D.rec[k]))}); } };
    BOX.onpointermove = e => { const s = e.target.closest(".pl-s"); BOX.querySelectorAll(".pl-s").forEach(x => { if (x !== s) x.querySelector(".x").style.display = x.querySelector(".pl-t").style.display = "none"; }); if (!s || D.hist.length < 2) return;
      const b = s.getBoundingClientRect(), i = Math.max(0, Math.min(D.hist.length - 1, Math.round((e.clientX - b.left) / b.width * (D.hist.length - 1)))), h = D.hist[i], x = i / (D.hist.length - 1) * 100, ago = Math.round(D.hist[D.hist.length - 1][0] - h[0]);
      const id = s.dataset.s, f = {ram: () => `офис ${num(h[3])} ГБ, весь ПК ${num(h[4])} ГБ`, cpu: () => `офис ${h[1]}%, весь ПК ${h[2]}%`, gpu: () => `офис ${h[5]}%, весь ПК ${h[6]}%`, net: () => `скачивание ${num(h[7])}, отдача ${num(h[8])} Мбит/с`}[id];
      const l = s.querySelector(".x"), t = s.querySelector(".pl-t"); l.style.cssText = `display:block;left:${x}%`; t.style.cssText = `display:block;left:${Math.max(22, Math.min(78, x))}%`; t.textContent = (ago ? `${ago} с назад: ` : "сейчас: ") + f(); };
  }
  async function tick(){
    clearTimeout(T); if (!BOX || BOX.closest(".hide")) return;
    if (!document.hidden) try { const d = await get(); if (!DRAG) { d.hist = d.hist || []; D = d; live(); } } catch (e) {}
    T = setTimeout(tick, window.UI && UI.lite() ? 5000 : 2500);
  }
  async function open(box){
    BOX = box; if (!document.getElementById("plCss")) { const s = document.createElement("style"); s.id = "plCss"; s.textContent = CSS; document.head.appendChild(s); }
    if (!D) box.innerHTML = '<div class="h1">Нагрузка ПК</div><p class="sub">Измеряю…</p>';
    try { D = await get(); } catch (e) { box.innerHTML = '<div class="h1">Нагрузка ПК</div><p class="sub">Офис не ответил. Попробуй ещё раз через минуту.</p>'; return; }
    draw(); wire(); clearTimeout(T); T = setTimeout(tick, 2000);
  }
  return {open};
})();
