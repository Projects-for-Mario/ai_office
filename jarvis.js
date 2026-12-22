/* Джарвис внутри офиса: кнопка и панель на каждой странице. Микрофон → свой сервер (127.0.0.1) → ответ голосом.
   Одна копия на окно: в панелях-iframe не запускается. Стили изолированы (Shadow DOM), цвета берёт из темы страницы. */
(() => {
  if (window.top !== window || window.Jarvis) return;
  const LS = (k, v) => { try { if (v === undefined) return localStorage.getItem('jrv_' + k); localStorage.setItem('jrv_' + k, v); } catch { return null; } };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const api = async (u, body) => (await fetch(u, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {cache:'no-store'})).json();
  let log = []; try { log = JSON.parse(sessionStorage.getItem('jrv_log') || '[]'); } catch { /* пусто */ }
  let INFO = null, busy = false, isOpen = false, audio = null, gen = 0;
  let live = false, speaking = false, nextText = '', lastTalk = 0, lang = window.UIL === 'uk' ? 'uk' : 'ru';      // живой разговор: микрофон открыт, можно перебивать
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
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(64px,1fr));gap:6px;margin-top:8px}
  .cd{background:var(--p);border:1px solid var(--ln);border-radius:10px;padding:6px 8px;font-size:11.5px;color:var(--mu)} .cd b{display:block;font-size:17px;color:var(--tx);white-space:nowrap}
  .sh{margin-top:8px;font-size:13px;border-top:1px solid var(--ln);padding-top:4px} .sh div{padding:3px 0}
  .ok{margin-top:6px;font-size:13px;color:#34d399} .lk{margin-top:8px}
  .chips{display:flex;gap:6px;flex-wrap:wrap;padding:0 14px 10px}
  .chip{border:1px solid var(--ln);background:var(--p2);border-radius:999px;padding:6px 11px;font-size:12.5px;cursor:pointer}
  .ft{display:flex;gap:8px;padding:10px 12px 12px;border-top:1px solid var(--ln)}
  .ft input{flex:1;min-width:0;height:42px;border:1px solid var(--ln);background:var(--p2);border-radius:12px;padding:0 12px;outline:none} .ft input:focus{border-color:var(--ac)}
  .ft .ic{width:42px;height:42px;border-radius:12px;font-size:18px} .ft .mic{background:var(--ac);border-color:var(--ac);color:var(--on)}
  .listen .mic{background:#e5484d;border-color:#e5484d;color:#fff}
  .lv{display:flex;align-items:center;gap:8px;flex:1;min-height:42px;border:1px solid var(--ac);border-radius:12px;background:var(--p2);cursor:pointer;justify-content:center;font-weight:700}
  .lv:hover{background:color-mix(in srgb,var(--ac) 18%,var(--p2))} .lvrow{padding:10px 12px 0;display:flex}
  .live .lv{background:#e5484d;border-color:#e5484d;color:#fff} .live .orb{box-shadow:0 0 0 4px color-mix(in srgb,var(--ac) 35%,transparent)}
  .job{color:var(--mu);font-size:13px;margin-top:6px}
  .set{padding:12px 14px;border-bottom:1px solid var(--ln);display:grid;gap:10px;font-size:13.5px} .set label{display:flex;gap:9px;align-items:flex-start;cursor:pointer}
  .set small{display:block;color:var(--mu)} .set select{width:100%;height:36px;border:1px solid var(--ln);background:var(--p2);border-radius:10px;padding:0 8px} .set option{background:var(--p)}
  </style>
  <button class="fab" title="Джарвис — голосовой помощник (Alt+J)" aria-label="Открыть Джарвиса">🎙</button>
  <section class="box" role="dialog" aria-label="Джарвис" hidden>
    <div class="hd"><div class="orb"></div><div><b>Джарвис</b><span class="st" aria-live="polite">готов</span></div><span class="sp"></span>
      <button class="ic b-v" title="Голос ответа">🔊</button><button class="ic b-s" title="Настройки Джарвиса">⚙</button><button class="ic b-x" title="Свернуть" aria-label="Свернуть">✕</button></div>
    <div class="set" hidden>
      <label><input type="checkbox" class="s-h"><span>Отзываться на имя «Джарвис»<small>Микрофон включён, пока открыт офис. Речь разбирается на этом ПК — это немного нагружает процессор.</small></span></label>
      <div>Язык речи<select class="s-l" style="margin-top:5px"></select></div>
      <div>Голос<select class="s-v" style="margin-top:5px"></select></div>
      <button class="chip s-c" style="justify-self:start">🧹 Очистить разговор</button></div>
    <div class="log"></div><div class="chips"></div>
    <div class="lvrow"><button type="button" class="lv" title="Разговор без кнопок: говори, слушай, перебивай">🎧 Живой разговор</button></div>
    <form class="ft"><input placeholder="Скажи или напиши…" autocomplete="off" maxlength="2000"><button type="submit" class="ic" title="Отправить">➤</button><button type="button" class="ic mic" title="Говорить">🎤</button></form>
  </section>`;
  const q = s => root.querySelector(s);
  const box = q('.box'), fab = q('.fab'), inp = q('.ft input'), logEl = q('.log');

  function mode(m, txt){ box.classList.remove('listen', 'think', 'speak'); if (m) box.classList.add(m); if (m !== 'listen') q('.orb').style.removeProperty('--lv');
    q('.st').textContent = txt || (live ? 'слушаю тебя — просто говори' : hands && mic ? 'жду «Джарвис, …»' : 'готов'); }
  function draw(){
    logEl.innerHTML = log.map((m, i) => m.who === 'me' ? `<div class="m me">${esc(m.text)}</div>` : `<div class="m he">${esc(m.text)}`
      + (m.cards && m.cards.length ? `<div class="cards">${m.cards.map(c => `<div class="cd"><b>${esc(c[1])}</b>${esc(c[0])}</div>`).join('')}</div>` : '')
      + (m.show && m.show.length ? `<div class="sh">${m.show.map(x => `<div>${esc(x)}</div>`).join('')}</div>` : '')
      + (m.done || []).map(x => `<div class="ok">${esc(x)}</div>`).join('')
      + (m.ask ? `<div class="lk">${m.ask.map(x => `<button class="chip" data-ask="${esc(x)}">${esc(x)}</button>`).join(' ')}</div>` : '')
      + (m.links && m.links.length ? `<div class="lk">${m.links.map((l, k) => `<button class="chip" data-l="${i}:${k}">${esc(l.label)} →</button>`).join(' ')}</div>` : '') + '</div>').join('');
    logEl.scrollTop = logEl.scrollHeight;
  }
  function add(m){ log.push(m); log = log.slice(-30); try { sessionStorage.setItem('jrv_log', JSON.stringify(log)); } catch { /* переполнено */ } draw(); }
  function goTo(url){
    const u = new URL(url, location.href);
    if (u.pathname === location.pathname){ if (u.hash !== location.hash) { location.hash = u.hash || (u.pathname === '/' ? '#shops' : ''); } return; }
    location.href = url;
  }

  // ---------- ответ голосом
  function hush(){ gen++; speaking = false; if (audio) { audio.pause(); audio = null; } try { speechSynthesis.cancel(); } catch { /* нет голосов */ } }
  function sysVoice(text, my){
    return new Promise(res => {
      try {
        const u = new SpeechSynthesisUtterance(text), l = lang === 'uk' ? 'uk' : 'ru'; u.lang = l === 'uk' ? 'uk-UA' : 'ru-RU'; u.rate = 1.08;
        const v = speechSynthesis.getVoices().find(x => x.lang.startsWith(l)); if (!v || my !== gen) return res(); u.voice = v;
        u.onend = u.onerror = () => res(); speechSynthesis.speak(u); setTimeout(res, 40000);
      } catch { res(); }
    });
  }
  // говорим по предложениям: первое звучит сразу, следующее готовится, пока звучит текущее
  function parts(text){
    const out = []; for (const x of String(text).match(/[^.!?…]+[.!?…]*\s*/g) || [text]) { if (out.length && (out[out.length - 1].length < 40 || x.trim().length < 12)) out[out.length - 1] += x; else out.push(x); }
    return out.map(x => x.trim()).filter(Boolean);
  }
  const voice = text => fetch('/api/jarvis/say', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text, lang})})
    .then(async r => (r.headers.get('Content-Type') || '').startsWith('audio') ? r.blob() : null).catch(() => null);
  async function say(text){
    hush(); if (!voiceOn || !text) return;
    if (lang === 'uk' && window.T) text = window.T(text);
    const my = gen, ps = parts(text); let next = voice(ps[0]);
    for (let i = 0; i < ps.length; i++) {
      const b = await next; if (my !== gen) return;
      if (i + 1 < ps.length) next = voice(ps[i + 1]);
      mode('speak', live ? 'говорю… (можно перебить)' : 'говорю…'); speaking = true;
      if (b) {
        const url = URL.createObjectURL(b), a = audio = new Audio(url);
        await new Promise(res => { a.onended = a.onerror = a.onpause = res; a.play().catch(res); });
        URL.revokeObjectURL(url);
      } else await sysVoice(ps[i], my);
      if (my !== gen) return;
    }
    speaking = false; audio = null;
  }

  async function ask(text){
    text = String(text || '').trim(); if (!text) return;
    if (busy) { if (live) nextText = (nextText + ' ' + text).trim(); return; }      // договорил, пока Джарвис думал, — ответит следом
    hush(); busy = true; const hist = log.slice(-8).map(m => ({who: m.who, text: m.text}));
    add({who:'me', text}); mode('think', 'думаю…'); let r;
    try { r = await api('/api/jarvis/ask', {text, history: hist, page: document.title + ' ' + location.pathname + location.hash}); }
    catch { r = {say:'Офис не ответил. Попробуй ещё раз.'}; }
    if (!r.say) r.say = r.msg || 'Готово.';
    lang = r.lang || lang; busy = false; lastTalk = Date.now();
    add({who:'he', text:r.say, show:r.show, cards:r.cards, done:r.done, links:r.links, ask:r.ask});
    if (r.theme) setTheme(r.theme);
    if (r.job) watchJob(r.job);
    if (r.end && live) { const p = say(r.say); setLive(false, true); await p; mode(); return; }
    if (nextText) { const t = nextText; nextText = ''; return ask(t); }
    const my = gen + 1; await say(r.say); if (voiceOn && gen !== my) return;           // перебили — дальше ведёт новая фраза
    if (!busy) mode();
    lastTalk = Date.now();
    if (r.go) goTo(r.go);
  }
  function setTheme(id){ try { localStorage.setItem('aio_theme', id); } catch { /* нет хранилища */ } if (typeof window.applyTheme === 'function') window.applyTheme(id); else document.documentElement.setAttribute('data-theme', id === 'purple' ? '' : id); }
  // долгое дело (новый цех): спрашиваем итог, пока не готово; переживает переход на другую страницу
  async function watchJob(id){
    try { sessionStorage.setItem('jrv_job', id); } catch { /* нет хранилища */ }
    let r = null, miss = 0;
    while (!r || r.state === 'working') { await new Promise(ok => setTimeout(ok, 3000)); try { r = await api('/api/jarvis/job', {id}); miss = 0; } catch { if (++miss > 40) return; } }
    try { sessionStorage.removeItem('jrv_job'); } catch { /* нет хранилища */ }
    add({who:'he', text:r.say, show:r.show, links:r.links});
    if (!isOpen) open(true);
    if (!busy && !speaking) { await say(r.say); if (!busy) mode(); }
  }

  // ---------- микрофон: WAV 16 кГц, конец фразы по тишине
  let mic = null;
  async function micOn(){
    if (mic) return true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true, noiseSuppression:true, autoGainControl:true}});
      const ctx = new AudioContext({sampleRate:16000}); await ctx.resume();
      const src = ctx.createMediaStreamSource(stream), pr = ctx.createScriptProcessor(1024, 1, 1);
      mic = {stream, ctx, pr, rec:null, pre:[], noise:.006, over:0, manual:false, sending:false};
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
    const v = Math.sqrt(s / d.length), sec = 1024 / 16000;
    // шум комнаты: вниз быстро, вверх очень медленно — вентилятор или музыка не принимаются за речь, а речь — за шум
    m.noise = Math.min(.05, Math.max(.0015, m.noise + (v - m.noise) * (v < m.noise ? .15 : speaking ? 0 : .0015)));
    const loud = v > Math.max(.011, m.noise * 3);
    if (live && speaking) {                                                     // перебить можно голосом: заметно громче эха и дольше 0,25 с
      m.pre.push(d); if (m.pre.length > 12) m.pre.shift();
      m.over = v > Math.max(.035, m.noise * 6) ? m.over + 1 : Math.max(0, m.over - 1);
      if (m.over >= 4) { m.over = 0; hush(); m.rec = {b: m.pre.splice(0), quiet: 0, voiced: 4, n: 4}; mode('listen', 'слушаю…'); }
      return;
    }
    if (!live && (busy || speaking || m.sending)) { m.rec = null; m.pre = []; return; }         // пока отвечает — себя не слушает
    if (!m.rec) {
      m.pre.push(d); if (m.pre.length > 8) m.pre.shift();
      if (m.manual || ((hands || live) && loud)) m.rec = {b: m.pre.splice(0), quiet: 0, voiced: loud ? 1 : 0, n: 0};
      return;
    }
    const r = m.rec; r.b.push(d); r.n++; if (loud) { r.voiced++; r.quiet = 0; } else r.quiet++;
    if (live && r.voiced === 4 && !busy) mode('listen', 'слушаю…');
    if (m.manual || live) q('.orb').style.setProperty('--lv', (1 + Math.min(.35, v * 5)).toFixed(2));
    const quiet = r.quiet * sec, len = r.n * sec, spoke = r.voiced > 4;
    const stop = m.manual ? 1.3 : live ? (len < 2 ? .95 : .75) : .8;             // короткую фразу ждём чуть дольше: человек мог задуматься
    if ((spoke && quiet > stop) || len > (m.manual || live ? 40 : 14) || (m.manual && !spoke && len > 7) || (!m.manual && !spoke && quiet > .5)) endPhrase();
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
    if (r.voiced <= 4) { if (manual) { mode(); if (!hands) micOff(); } return; }
    m.sending = true; if ((manual || live) && !busy) mode('think', INFO && INFO.first ? 'первый раз скачиваю распознавание речи (~500 МБ), подожди…' : 'разбираю речь…');
    let t = ''; try { const x = await (await fetch('/api/jarvis/listen', {method:'POST', headers:{'Content-Type':'audio/wav'}, body:wav(r.b)})).json();
      if (x.ok) { t = x.text; lang = x.lang || lang; if (INFO) INFO.first = false; } else if (manual || live) add({who:'he', text:x.msg || 'Не расслышал.'}); } catch { if (manual) add({who:'he', text:'Офис не ответил.'}); }
    m.sending = false; if (manual && !hands && !live) micOff();
    const named = /^[^a-zа-яёіїєґ]*((эй|гей|хей),?\s*)?(джарв[иі][сз]|жарв[иі][сз]|jarvis)/i.test(t);
    if (live) { if (t) { lastTalk = Date.now(); ask(named && t.replace(/[^a-zа-яёіїєґ]/gi, '').length < 10 ? 'алло' : t); } else if (!busy && !speaking && !m.rec) mode(); return; }
    if (!t || (!manual && !named)) { if (manual) mode(null, 'не расслышал — повтори'); return; }
    if (!manual) open(true);
    if (named && t.replace(/[^a-zа-яёіїєґ]/gi, '').length < 10) { await say(lang === 'uk' ? 'Слухаю.' : 'Слушаю.'); return listen(); }   // позвали по имени без просьбы
    ask(t);
  }
  // живой разговор: включается кнопкой, сам продолжается на следующей странице, выключается словом «хватит», кнопкой или через 4 минуты тишины
  async function setLive(on, quiet){
    if (on && !await micOn()) return;
    live = on; lastTalk = Date.now(); nextText = ''; try { sessionStorage.setItem('jrv_live', on ? '1' : ''); } catch { /* нет хранилища */ }
    box.classList.toggle('live', on); q('.lv').textContent = on ? '■ Закончить разговор' : '🎧 Живой разговор';
    if (mic) { mic.rec = null; mic.manual = false; }
    if (on) { if (!voiceOn) { voiceOn = true; LS('voice', '1'); paint(); } if (!quiet) { await say(lang === 'uk' ? 'Я на зв\'язку. Слухаю.' : 'Я на связи. Слушаю.'); } if (!busy) mode(); }
    else { if (!quiet) hush(); if (!hands) micOff(); if (!busy) mode(); }
  }
  setInterval(() => { if (live && !busy && !speaking && Date.now() - lastTalk > 240000 && !(mic && mic.rec)) setLive(false); }, 5000);
  async function listen(){
    if (live) return setLive(false);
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
    q('.s-l').innerHTML = Object.entries(INFO.langs || {}).map(([k, v]) => `<option value="${k}" ${k === INFO.lang ? 'selected' : ''}>${esc(v)}</option>`).join('');
    if (!log.length && !quiet) add({who:'he', text:'Привет! ' + INFO.say, cards:INFO.cards, links:INFO.links});
  }
  function close(){ isOpen = false; box.hidden = true; fab.hidden = false; hush(); if (mic) { mic.manual = false; mic.rec = null; if (!hands && !live) micOff(); } if (live) setLive(false); if (!busy) mode(); }
  function paint(){ fab.classList.toggle('hands', hands); q('.s-h').checked = hands; q('.b-v').textContent = voiceOn ? '🔊' : '🔇'; q('.b-v').title = voiceOn ? 'Отвечает голосом — выключить' : 'Голос выключен — включить'; }

  fab.onclick = () => open(); q('.b-x').onclick = close; q('.mic').onclick = listen; q('.lv').onclick = () => setLive(!live);
  q('.s-l').onchange = e => { api('/api/jarvis/lang', {lang:e.target.value}); if (e.target.value !== 'auto') lang = e.target.value; };
  q('.b-s').onclick = () => { q('.set').hidden = !q('.set').hidden; };
  q('.b-v').onclick = () => { voiceOn = !voiceOn; LS('voice', voiceOn ? '1' : '0'); if (!voiceOn) hush(); paint(); };
  q('.s-v').onchange = async e => { await api('/api/jarvis/voice', {voice:e.target.value}); if (!busy) { await say('Привет, теперь я говорю так.'); mode(); } };
  q('.s-c').onclick = () => { log = []; try { sessionStorage.removeItem('jrv_log'); } catch { /* нет хранилища */ } draw(); };
  q('.s-h').onchange = async e => { hands = e.target.checked; if (hands && !await micOn()) hands = false; if (!hands) micOff(); LS('hands', hands ? '1' : '0'); paint(); mode(); };
  q('.ft').onsubmit = e => { e.preventDefault(); if (busy && !live) return; const t = inp.value; inp.value = ''; ask(t); };
  q('.chips').onclick = e => { if (e.target.classList.contains('chip')) ask(e.target.textContent); };
  logEl.onclick = e => { const y = e.target.dataset && e.target.dataset.ask; if (y) return ask(y); const l = e.target.dataset && e.target.dataset.l; if (l) { const [i, k] = l.split(':'); goTo(log[i].links[k].url); } };
  root.addEventListener('keydown', e => { e.stopPropagation(); if (e.key === 'Escape') close(); });   // горячие клавиши страницы не срабатывают, пока печатают Джарвису
  addEventListener('keydown', e => { if (e.altKey && e.code === 'KeyJ') { e.preventDefault(); if (isOpen) listen(); else open(); } });
  const pad = document.createElement('style'); pad.textContent = 'main:not(.flush){padding-bottom:92px!important}';     // кнопка не закрывает низ страницы
  document.head.appendChild(pad); document.body.appendChild(host); paint();
  try { const j = sessionStorage.getItem('jrv_job'); if (j) watchJob(j); if (sessionStorage.getItem('jrv_live')) open(true).then(() => setLive(true, true)); } catch { /* нет хранилища */ }
  if (hands) micOn().then(ok => { if (!ok) { hands = false; paint(); } });        // имя слышит и после перехода на другую страницу
  window.Jarvis = {open: () => open(), close, ask, live: () => open(true).then(() => setLive(true))};
})();
