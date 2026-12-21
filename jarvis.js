/* Джарвис внутри офиса: кнопка и панель на каждой странице. Микрофон → свой сервер (127.0.0.1) → ответ голосом.
   Одна копия на окно: в панелях-iframe не запускается. Стили изолированы (Shadow DOM), цвета берёт из темы страницы. */
(() => {
  if (window.top !== window || window.Jarvis) return;
  const LS = (k, v) => { try { if (v === undefined) return localStorage.getItem('jrv_' + k); localStorage.setItem('jrv_' + k, v); } catch { return null; } };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const api = async (u, body) => (await fetch(u, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {cache:'no-store'})).json();
  let log = []; try { log = JSON.parse(sessionStorage.getItem('jrv_log') || '[]'); } catch { /* пусто */ }
  let INFO = null, busy = false, isOpen = false, audio = null, gen = 0;
  let hands = LS('hands') === '1', voiceOn = LS('voice') !== '0';

  const host = document.createElement('div');
  host.style.cssText = 'position:fixed;right:0;bottom:0;z-index:9000';
  const root = host.attachShadow({mode:'open'});
  root.innerHTML = `<style>
  :host{--p:var(--panel,#1a1626);--p2:var(--panel2,var(--card2,#211c30));--ln:var(--line,#3a3553);--tx:var(--txt,var(--ink,#ECEAF3));--mu:var(--muted,#9a96b0);--ac:var(--accent,#8b5cf6);--ac2:var(--accent2,#a78bfa);--on:var(--on-accent,#fff);
    font:14px/1.45 "Segoe UI",system-ui,sans-serif;color:var(--tx)}
  *{box-sizing:border-box} button,input,select{font:inherit;color:inherit}
  .fab{position:fixed;right:18px;bottom:18px;width:54px;height:54px;border-radius:50%;border:0;cursor:pointer;font-size:23px;color:var(--on);
    background:radial-gradient(circle at 32% 28%,var(--ac2),var(--ac) 70%);box-shadow:0 8px 22px #0007;transition:transform .15s}
  .fab:hover{transform:scale(1.06)} .fab[hidden],.box[hidden],[hidden]{display:none!important}
  .fab.hands::after{content:"";position:absolute;right:2px;top:2px;width:13px;height:13px;border-radius:50%;background:#34d399;border:2px solid var(--p)}
  .box{position:fixed;right:18px;bottom:18px;width:min(390px,calc(100vw - 24px));height:min(620px,calc(100vh - 36px));display:flex;flex-direction:column;
    background:var(--p);border:1px solid var(--ln);border-radius:18px;box-shadow:0 18px 50px #000a;overflow:hidden}
  .hd{display:flex;align-items:center;gap:10px;padding:12px 12px 10px 14px;border-bottom:1px solid var(--ln)}
  .hd b{font-size:15px;display:block;line-height:1.2} .st{font-size:12px;color:var(--mu)} .sp{flex:1}
  .ic{width:34px;height:34px;flex:none;border:1px solid var(--ln);border-radius:10px;background:var(--p2);cursor:pointer;font-size:15px;padding:0;display:grid;place-items:center}
  .ic:hover,.chip:hover{border-color:var(--ac)}
  .orb{width:36px;height:36px;border-radius:50%;flex:none;background:radial-gradient(circle at 32% 28%,var(--ac2),var(--ac) 65%);transform:scale(var(--lv,1));transition:transform .09s linear}
  .listen .orb{box-shadow:0 0 0 5px color-mix(in srgb,var(--ac) 30%,transparent)}
  .think .orb{animation:sp 1.1s ease-in-out infinite alternate} .speak .orb{animation:sp .45s ease-in-out infinite alternate}
  @keyframes sp{from{transform:scale(.86);opacity:.75}to{transform:scale(1.08);opacity:1}}
  @media (prefers-reduced-motion:reduce){.orb{animation:none!important}}
  .log{flex:1;overflow:auto;padding:14px;display:flex;flex-direction:column;gap:10px}
  .m{max-width:92%;padding:9px 12px;border-radius:14px;overflow-wrap:anywhere}
  .me{align-self:flex-end;background:var(--ac);color:var(--on);border-bottom-right-radius:5px}
  .he{align-self:flex-start;background:var(--p2);border:1px solid var(--ln);border-bottom-left-radius:5px}
  .left{--p:#1a1626;--p2:#262036;--ln:#3a3553;--tx:#ECEAF3;--mu:#a29cb8;--ac:#8b5cf6;--ac2:#a78bfa;--on:#fff;color:var(--tx)} .left .fab,.left .box{right:auto;left:18px}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(64px,1fr));gap:6px;margin-top:8px}
  .cd{background:var(--p);border:1px solid var(--ln);border-radius:10px;padding:6px 8px;font-size:11.5px;color:var(--mu)} .cd b{display:block;font-size:17px;color:var(--tx);white-space:nowrap}
  .sh{margin-top:8px;font-size:13px;border-top:1px solid var(--ln);padding-top:4px} .sh div{padding:3px 0}
  .ok{margin-top:6px;font-size:13px;color:#34d399} .lk{margin-top:8px}
  .chips{display:flex;gap:6px;flex-wrap:wrap;padding:0 14px 10px}
  .chip{border:1px solid var(--ln);background:var(--p2);border-radius:999px;padding:6px 11px;font-size:12.5px;cursor:pointer}
  .ft{display:flex;gap:8px;padding:10px 12px 12px;border-top:1px solid var(--ln)}
  .ft input{flex:1;min-width:0;height:42px;border:1px solid var(--ln);background:var(--p2);border-radius:12px;padding:0 12px;outline:none} .ft input:focus{border-color:var(--ac)}
  .ft .ic{width:42px;height:42px;border-radius:12px;font-size:18px} .ft .mic{background:var(--ac);border-color:var(--ac);color:var(--on)}
  .listen .mic{background:#e5484d;border-color:#e5484d}
  .set{padding:12px 14px;border-bottom:1px solid var(--ln);display:grid;gap:10px;font-size:13.5px} .set label{display:flex;gap:9px;align-items:flex-start;cursor:pointer}
  .set small{display:block;color:var(--mu)} .set select{width:100%;height:36px;border:1px solid var(--ln);background:var(--p2);border-radius:10px;padding:0 8px} .set option{background:var(--p)}
  </style>
  <button class="fab" title="Джарвис — голосовой помощник (Alt+J)" aria-label="Открыть Джарвиса">🎙</button>
  <section class="box" role="dialog" aria-label="Джарвис" hidden>
    <div class="hd"><div class="orb"></div><div><b>Джарвис</b><span class="st" aria-live="polite">готов</span></div><span class="sp"></span>
      <button class="ic b-v" title="Голос ответа">🔊</button><button class="ic b-s" title="Настройки Джарвиса">⚙</button><button class="ic b-x" title="Свернуть" aria-label="Свернуть">✕</button></div>
    <div class="set" hidden>
      <label><input type="checkbox" class="s-h"><span>Отзываться на имя «Джарвис»<small>Микрофон включён, пока открыт офис. Речь разбирается на этом ПК — это немного нагружает процессор.</small></span></label>
      <div>Голос<select class="s-v" style="margin-top:5px"></select></div>
      <button class="chip s-c" style="justify-self:start">🧹 Очистить разговор</button></div>
    <div class="log"></div><div class="chips"></div>
    <form class="ft"><input placeholder="Скажи или напиши…" autocomplete="off" maxlength="2000"><button type="submit" class="ic" title="Отправить">➤</button><button type="button" class="ic mic" title="Говорить">🎤</button></form>
  </section>`;
  if (location.pathname.startsWith('/3d') || location.pathname.startsWith('/office3d')) { const w = document.createElement('div'); w.className = 'left'; w.append(...root.querySelectorAll('.fab,.box')); root.append(w); }   // справа внизу там карточка цеха
  const q = s => root.querySelector(s);
  const box = q('.box'), fab = q('.fab'), inp = q('.ft input'), logEl = q('.log');

  function mode(m, txt){ box.classList.remove('listen', 'think', 'speak'); if (m) box.classList.add(m); if (m !== 'listen') q('.orb').style.removeProperty('--lv');
    q('.st').textContent = txt || (hands && mic ? 'жду «Джарвис, …»' : 'готов'); }
  function draw(){
    logEl.innerHTML = log.map((m, i) => m.who === 'me' ? `<div class="m me">${esc(m.text)}</div>` : `<div class="m he">${esc(m.text)}`
      + (m.cards && m.cards.length ? `<div class="cards">${m.cards.map(c => `<div class="cd"><b>${esc(c[1])}</b>${esc(c[0])}</div>`).join('')}</div>` : '')
      + (m.show && m.show.length ? `<div class="sh">${m.show.map(x => `<div>${esc(x)}</div>`).join('')}</div>` : '')
      + (m.done || []).map(x => `<div class="ok">${esc(x)}</div>`).join('')
      + (m.links && m.links.length ? `<div class="lk">${m.links.map((l, k) => `<button class="chip" data-l="${i}:${k}">${esc(l.label)} →</button>`).join(' ')}</div>` : '') + '</div>').join('');
    logEl.scrollTop = logEl.scrollHeight;
  }
  function add(m){ log.push(m); log = log.slice(-30); try { sessionStorage.setItem('jrv_log', JSON.stringify(log)); } catch { /* переполнено */ } draw(); }
  function goTo(url){
    if (window.openPanel && url.startsWith('/studio')) return window.openPanel(url.replace('/studio', '/studio?embed=1'));   // в 3D-офисе — в боковой панели
    const u = new URL(url, location.href);
    if (u.pathname === location.pathname){ if (u.hash !== location.hash) { location.hash = u.hash || (u.pathname === '/' ? '#shops' : ''); } return; }
    location.href = url;
  }

  // ---------- ответ голосом
  function hush(){ gen++; if (audio) { audio.pause(); audio = null; } try { speechSynthesis.cancel(); } catch { /* нет голосов */ } }
  function sysVoice(text, my){
    return new Promise(res => {
      try {
        const u = new SpeechSynthesisUtterance(text); u.lang = 'ru-RU'; u.rate = 1.08;
        const v = speechSynthesis.getVoices().find(x => x.lang.startsWith('ru')); if (!v || my !== gen) return res(); u.voice = v;
        u.onend = u.onerror = () => res(); speechSynthesis.speak(u); setTimeout(res, 40000);
      } catch { res(); }
    });
  }
  async function say(text){
    hush(); if (!voiceOn || !text) return;
    const my = gen;
    try {
      const r = await fetch('/api/jarvis/say', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text})});
      if (my !== gen) return;
      mode('speak', 'говорю…');
      if ((r.headers.get('Content-Type') || '').startsWith('audio')) {
        const url = URL.createObjectURL(await r.blob());
        if (my !== gen) return URL.revokeObjectURL(url);
        const a = audio = new Audio(url);
        await new Promise(res => { a.onended = a.onerror = a.onpause = res; a.play().catch(res); });
        URL.revokeObjectURL(url);
      } else await sysVoice(text, my);
    } catch { /* без голоса — текст на экране */ }
    if (my === gen) audio = null;
  }

  async function ask(text){
    text = String(text || '').trim(); if (!text || busy) return;
    hush(); busy = true; const hist = log.slice(-8).map(m => ({who: m.who, text: m.text}));
    add({who:'me', text}); mode('think', 'думаю…'); let r;
    try { r = await api('/api/jarvis/ask', {text, history: hist, page: document.title + ' ' + location.pathname + location.hash}); }
    catch { r = {say:'Офис не ответил. Попробуй ещё раз.'}; }
    if (!r.say) r.say = r.msg || 'Готово.';
    add({who:'he', text:r.say, show:r.show, cards:r.cards, done:r.done, links:r.links});
    await say(r.say); busy = false; mode();
    if (r.go) goTo(r.go);
  }

  // ---------- микрофон: WAV 16 кГц, конец фразы по тишине
  let mic = null;
  async function micOn(){
    if (mic) return true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true, noiseSuppression:true, autoGainControl:true}});
      const ctx = new AudioContext({sampleRate:16000}); await ctx.resume();
      const src = ctx.createMediaStreamSource(stream), pr = ctx.createScriptProcessor(2048, 1, 1);
      mic = {stream, ctx, pr, rec:null, pre:[], noise:.006, manual:false, sending:false};
      pr.onaudioprocess = onAudio; src.connect(pr); pr.connect(ctx.destination);
      stream.getAudioTracks()[0].onended = () => micOff();
      return true;
    } catch (e) {
      const no = e && e.name === 'NotAllowedError';
      if (isOpen) add({who:'he', text: no ? 'Нет доступа к микрофону. Разреши его: Параметры Windows → Конфиденциальность → Микрофон → «Разрешить классическим приложениям», потом нажми 🎤 ещё раз.' : 'Микрофон не найден. Подключи его или напиши мне текстом.'});
      return false;
    }
  }
  function micOff(){ if (!mic) return; mic.pr.onaudioprocess = null; mic.stream.getTracks().forEach(t => t.stop()); mic.ctx.close().catch(() => {}); mic = null; if (!busy) mode(); }
  function onAudio(e){
    const m = mic; if (!m) return;
    const d = new Float32Array(e.inputBuffer.getChannelData(0)); let s = 0; for (let i = 0; i < d.length; i++) s += d[i] * d[i];
    const v = Math.sqrt(s / d.length), loud = v > Math.max(.012, m.noise * 3);
    if (busy || m.sending) { m.rec = null; m.pre = []; return; }                 // пока отвечает — себя не слушает
    if (!m.rec) {
      if (!loud) m.noise = m.noise * .97 + v * .03;
      m.pre.push(d); if (m.pre.length > 5) m.pre.shift();
      if (m.manual || (hands && loud)) m.rec = {b: m.pre.splice(0), quiet: 0, voiced: loud ? 1 : 0, n: 0};
      return;
    }
    const r = m.rec; r.b.push(d); r.n++; if (loud) { r.voiced++; r.quiet = 0; } else r.quiet++;
    if (m.manual) q('.orb').style.setProperty('--lv', (1 + Math.min(.35, v * 5)).toFixed(2));
    const sec = 2048 / 16000, quiet = r.quiet * sec;
    if ((r.voiced > 2 && quiet > (m.manual ? 1.3 : .8)) || r.n * sec > (m.manual ? 40 : 14) || (m.manual && r.voiced <= 2 && r.n * sec > 7) || (!m.manual && r.voiced <= 2 && quiet > .5)) endPhrase();
  }
  function wav(b){
    const n = b.reduce((a, x) => a + x.length, 0), v = new DataView(new ArrayBuffer(44 + n * 2)), str = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
    str(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); str(8, 'WAVEfmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, n * 2, true);
    let o = 44; for (const x of b) for (let i = 0; i < x.length; i++, o += 2) v.setInt16(o, Math.max(-1, Math.min(1, x[i])) * 32767, true);
    return new Blob([v], {type:'audio/wav'});
  }
  async function endPhrase(){
    const m = mic, r = m && m.rec; if (!r) return;
    const manual = m.manual; m.rec = null; m.manual = false; m.pre = [];
    if (r.voiced <= 2) { if (manual) { mode(); if (!hands) micOff(); } return; }
    m.sending = true; if (manual) mode('think', INFO && INFO.first ? 'первый раз скачиваю распознавание речи (~500 МБ), подожди…' : 'разбираю речь…');
    let t = ''; try { const x = await (await fetch('/api/jarvis/listen', {method:'POST', headers:{'Content-Type':'audio/wav'}, body:wav(r.b)})).json();
      if (x.ok) { t = x.text; if (INFO) INFO.first = false; } else if (manual) add({who:'he', text:x.msg || 'Не расслышал.'}); } catch { if (manual) add({who:'he', text:'Офис не ответил.'}); }
    m.sending = false; if (manual && !hands) micOff();
    const named = /^[^a-zа-яё]*(эй,?\s*)?(джарви[сз]|жарви[сз]|jarvis)/i.test(t);
    if (!t || (!manual && !named)) { if (manual) mode(null, 'не расслышал — повтори'); return; }
    if (!manual) open(true);
    if (named && t.replace(/[^a-zа-яё]/gi, '').length < 9) { await say('Слушаю.'); return listen(); }   // позвали по имени без просьбы
    ask(t);
  }
  async function listen(){
    if (mic && mic.manual) return endPhrase();                                    // повторное нажатие — «я договорил»
    hush(); if (busy) return;
    if (!await micOn()) return;
    mic.rec = null; mic.pre = []; mic.manual = true; mode('listen', 'слушаю… (нажми ещё раз — закончить)');
  }

  // ---------- панель
  async function open(quiet){
    isOpen = true; box.hidden = false; fab.hidden = true; draw(); if (!quiet) inp.focus();
    q('.chips').innerHTML = ['Что сейчас делают цеха?', 'Сводка за неделю', 'Что ты умеешь?'].map(x => `<button class="chip">${x}</button>`).join('');
    try { INFO = await api('/api/jarvis/state'); } catch { return; }
    if (!INFO.voices) return;
    q('.s-v').innerHTML = INFO.voices.map(v => `<option value="${esc(v[0])}" ${v[0] === INFO.voice ? 'selected' : ''}>${esc(v[1])}</option>`).join('');
    if (!log.length && !quiet) add({who:'he', text:'Привет! ' + INFO.say, cards:INFO.cards, links:INFO.links});
  }
  function close(){ isOpen = false; box.hidden = true; fab.hidden = false; hush(); if (mic) { mic.manual = false; mic.rec = null; if (!hands) micOff(); } if (!busy) mode(); }
  function paint(){ fab.classList.toggle('hands', hands); q('.s-h').checked = hands; q('.b-v').textContent = voiceOn ? '🔊' : '🔇'; q('.b-v').title = voiceOn ? 'Отвечает голосом — выключить' : 'Голос выключен — включить'; }

  fab.onclick = () => open(); q('.b-x').onclick = close; q('.mic').onclick = listen;
  q('.b-s').onclick = () => { q('.set').hidden = !q('.set').hidden; };
  q('.b-v').onclick = () => { voiceOn = !voiceOn; LS('voice', voiceOn ? '1' : '0'); if (!voiceOn) hush(); paint(); };
  q('.s-v').onchange = async e => { await api('/api/jarvis/voice', {voice:e.target.value}); if (!busy) { await say('Привет, теперь я говорю так.'); mode(); } };
  q('.s-c').onclick = () => { log = []; try { sessionStorage.removeItem('jrv_log'); } catch { /* нет хранилища */ } draw(); };
  q('.s-h').onchange = async e => { hands = e.target.checked; if (hands && !await micOn()) hands = false; if (!hands) micOff(); LS('hands', hands ? '1' : '0'); paint(); mode(); };
  q('.ft').onsubmit = e => { e.preventDefault(); if (busy) return; const t = inp.value; inp.value = ''; ask(t); };
  q('.chips').onclick = e => { if (e.target.classList.contains('chip')) ask(e.target.textContent); };
  logEl.onclick = e => { const l = e.target.dataset && e.target.dataset.l; if (l) { const [i, k] = l.split(':'); goTo(log[i].links[k].url); } };
  root.addEventListener('keydown', e => { e.stopPropagation(); if (e.key === 'Escape') close(); });   // горячие клавиши страницы не срабатывают, пока печатают Джарвису
  addEventListener('keydown', e => { if (e.altKey && e.code === 'KeyJ') { e.preventDefault(); if (isOpen) listen(); else open(); } });
  const pad = document.createElement('style'); pad.textContent = 'main:not(.flush){padding-bottom:92px!important}';     // кнопка не закрывает низ страницы
  document.head.appendChild(pad); document.body.appendChild(host); paint();
  if (hands) micOn().then(ok => { if (!ok) { hands = false; paint(); } });        // имя слышит и после перехода на другую страницу
  window.Jarvis = {open: () => open(), close, ask};
})();
