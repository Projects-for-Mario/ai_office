"use strict";
/* Общее для всех страниц офиса: меню слева, вкладки «Настроек», тема, лёгкий режим, полный экран, счётчики. */
window.UI = (() => {
  const P = {
    shops: '<path d="M3 21V10l6 4v-4l6 4V5l6-2v18z"/><path d="M8 17h.01M12 17h.01M16 17h.01"/>',
    learn: '<path d="M2 9l10-5 10 5-10 5z"/><path d="M6 11.5V16c0 1.4 2.7 3 6 3s6-1.6 6-3v-4.5"/><path d="M22 9v6"/>',
    settings: '<path d="M4 7h9M19 7h1M4 17h1M11 17h9"/><circle cx="16" cy="7" r="2.6"/><circle cx="8" cy="17" r="2.6"/>',
    load: '<path d="M4 18a9 9 0 1 1 16 0"/><path d="M12 14l4-5"/><circle cx="12" cy="14.5" r="1.4"/>',
    min: '<path d="M5 18h14"/>', x: '<path d="M6 6l12 12M18 6L6 18"/>',
    off: '<path d="M12 3v9"/><path d="M6.5 6.8a8 8 0 1 0 11 0"/>',
    full: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>', win: '<path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5"/>',
    general: '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 0 0 17z" fill="currentColor" stroke="none"/>',
    ai: '<rect x="6" y="6" width="12" height="12" rx="3"/><path d="M9.5 2.5V6M14.5 2.5V6M9.5 18v3.5M14.5 18v3.5M2.5 9.5H6M2.5 14.5H6M18 9.5h3.5M18 14.5h3.5"/>',
    tools: '<path d="M3.5 8L12 3.5 20.5 8v8L12 20.5 3.5 16z"/><path d="M3.5 8L12 12.5 20.5 8M12 12.5v8"/>',
    phone: '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/>',
    updates: '<path d="M20 12a8 8 0 1 1-2.4-5.7"/><path d="M20.5 3v4.5H16"/>',
    help: '<circle cx="12" cy="12" r="8.5"/><path d="M9.7 9.6a2.4 2.4 0 1 1 3.3 2.2c-.7.3-1 .8-1 1.6"/><path d="M12 16.6h.01"/>',
    admin: '<path d="M12 3l7.5 3v5.5c0 4.4-3 7.9-7.5 9.5-4.5-1.6-7.5-5.1-7.5-9.5V6z"/><path d="M9 12l2.2 2.2L15.2 10"/>',
    keys: '<circle cx="8" cy="15" r="4.2"/><path d="M11 12l8.5-8.5M16 7l3 3"/>'};
  const icon = k => `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${P[k]}</svg>`;
  const ls = (k, v) => { try { return v === undefined ? localStorage.getItem(k) : v === null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch (e) { return null; } };
  const root = document.documentElement, THEMES = ["purple", "red", "ocean", "emerald", "graphite", "yb_aqua", "yb_coral", "yk_orange", "yk_cyan"];
  const theme = id => { if (id !== undefined) ls("aio_theme", id); const t = ls("aio_theme"); root.setAttribute("data-theme", THEMES.includes(t) && t !== "purple" ? t : ""); return THEMES.includes(t) ? t : "purple"; };
  const lite = on => { if (on !== undefined) ls("aio_lite", on ? "1" : null); const l = ls("aio_lite") === "1"; l ? root.setAttribute("data-lite", "") : root.removeAttribute("data-lite"); return l; };
  theme(); lite();

  /* вкладки «Настроек»: одна полоса на страницах «/» и «/studio» */
  const TABS = [["general", "Общие", "/#settings"], ["ai", "Подключение ИИ", "/#settings/ai"], ["tools", "Склад", "/studio#tools"], ["phone", "Телефон и Telegram", "/#settings/phone"],
                ["updates", "Обновления", "/studio#office"], ["help", "Помощь", "/#settings/help"], ["keys", "Ключи и раздача", "/studio#office/keys"]];
  const NAV = [["shops", "Цеха", "/"], ["learn", "Обучение ИИ", "/studio#learn"]], FOOT = [["settings", "Настройки", "/#settings"], ["load", "Нагрузка ПК", "/#load"]];
  const ADM = ["admin", "Админ-панель", "/admin"];        // только у владельца офиса: так ответил сам офис, а права проверяет сервер
  let ST = {}; try { ST = JSON.parse(ls("aio_ui") || "{}"); } catch (e) {}
  function to(url){                              // на этой же странице — без перезагрузки
    const [p, h] = url.split("#"), here = location.pathname.replace(/^\/(home(\.html)?)?$/, "/").replace(/\.html$/, "");
    if (here === p && !new URLSearchParams(location.search).get("embed")) { if (h) location.hash = h; else if (window.showView) showView("shops"); else location.href = p; }
    else location.href = url;
  }
  const badge = (k, n) => `<i class="nbadge" data-b="${k}" style="font-style:normal;${n ? "" : "display:none"}">${n || ""}</i>`;
  const bv = k => k === "admin" ? ST.adm || 0 : k === "ai" ? (ST.ai === false ? "!" : 0) : k === "updates" ? ST.news || 0 : (ST.ai === false ? "!" : ST.news || 0);
  const btn = ([k, n, u]) => `<button class="nv" data-nav="${k}" title="${n}" onclick="UI.to('${u}')">${icon(k)}<span class="t">${n}</span>${k === "admin" ? badge("admin", ST.adm) : k === "settings" ? badge("settings", bv("settings")) : k === "load" ? "<em data-load></em>" : ""}</button>`;
  function side(){
    const s = document.getElementById("side"); if (!s) return;
    s.className = "side";
    s.innerHTML = `<div class="brand"><img src="/logo.png?v=2" alt=""><span><b>ИИ-офис</b><small id="ver">${ST.ver || ""}</small></span><button class="wb" id="wbFull" title="Полный экран (F11)" onclick="UI.full()">${icon("full")}</button></div>
      <div class="fbar"><button class="wb" title="Свернуть окно" onclick="UI.win('min')">${icon("min")}</button><button class="wb" title="Закрыть окно. Офис продолжит работать" onclick="UI.win('close')">${icon("x")}</button></div>
      ${NAV.map(btn).join("")}<span id="navAdm" style="display:contents">${ST.admin ? btn(ADM) : ""}</span><div class="gap"></div>
      <div class="usage"><h4>Сейчас в офисе</h4>${[["wait", "Ждут тебя", "--warn"], ["work", "В работе", "--accent2"], ["queue", "В очереди", "--muted"], ["done", "Готово", "--ok"], ["ch", "Каналов работает", "--accent"]].map(([k, n, c]) =>
        `<div class="urow" data-u="${k}"><span><span class="dot" style="background:var(${c})"></span>${n}</span><b>${(ST.n || {})[k] || 0}</b></div>`).join("")}</div>
      <span id="licBox" style="display:contents"></span><span id="setupMsg"></span><hr>${FOOT.map(btn).join("")}<button class="nv" title="Выключить офис" onclick="UI.off()">${icon("off")}<span class="t">Выключить</span></button>`;
    nums(ST);
  }
  const nav = k => document.querySelectorAll("#side [data-nav]").forEach(b => b.classList.toggle("on", b.dataset.nav === k));
  const tabs = on => `<div class="h1">Настройки</div><p class="sub">Всё, что касается самого офиса. Настройки каждого цеха — внутри цеха, кнопка «Настроить».</p>
    <div class="stabs" role="tablist">${TABS.filter(t => t[0] !== "keys" || ST.self).map(([k, n, u]) => `<button role="tab" class="${k === on ? "on" : ""}" aria-selected="${k === on}" onclick="UI.to('${u}')">${icon(k)}${n}${["ai", "updates"].includes(k) ? badge(k, bv(k)) : ""}</button>`).join("")}</div>`;
  function nums(d){                              // счётчики меню; то, чего нет в ответе, не трогаем
    ST = Object.assign(ST, d); ls("aio_ui", JSON.stringify(ST));
    for (const [k, v] of Object.entries(ST.n || {})) { const e = document.querySelector(`#side [data-u="${k}"]`); if (e) { e.querySelector("b").textContent = v; if (k === "ch") e.style.display = ST.chans ? "" : "none"; } }
    const v = document.getElementById("ver"); if (v && ST.ver) v.textContent = "версия " + ST.ver;
    document.querySelectorAll("[data-b]").forEach(b => { const n = bv(b.dataset.b); b.textContent = n || ""; b.style.display = n ? "" : "none"; });
    const a = document.getElementById("navAdm"); if (a && !!ST.admin !== !!a.firstChild) { a.innerHTML = ST.admin ? btn(ADM) : ""; if (location.pathname === "/admin") nav("admin"); }
    const l = document.querySelector("#side [data-load]"); if (l) l.textContent = ST.cpu == null ? "" : ST.cpu + "%";
    if (d.lite !== undefined && d.lite !== lite()) lite(d.lite);
    const q = document.getElementById("licBox"), L = ST.lic;
    if (q) q.innerHTML = !L ? "" : `<button class="nv" data-nav="lic" onclick="location.href='/license'" style="height:auto;white-space:normal;text-align:left;border:1px solid var(--accent)">${icon("keys")}<span class="t"><b style="display:block">${L.trial ? "Пробный период" : "Срок доступа"}</b><small>${L.left ? `осталось дней: ${L.left}` : "сегодня последний день"}</small></span></button>`;
  }
  /* личное сообщение от автора программы: видно на любой странице, пока не нажмут «Прочитано» */
  let dmId = 0;
  function letter(m){
    const was = document.getElementById("aioDm");
    if (!m) { dmId = 0; if (was) was.remove(); return; }
    if (m.id === dmId) return;
    dmId = m.id; if (was) was.remove();
    const b = document.createElement("div"); b.id = "aioDm"; b.setAttribute("role", "status");
    b.style.cssText = "position:fixed;top:18px;right:18px;z-index:8000;width:min(400px,calc(100vw - 36px));max-height:70vh;overflow:auto;background:var(--panel2,#222);color:var(--txt,#fff);border:1px solid var(--accent,#e11d2a);border-radius:14px;padding:16px 18px;box-shadow:0 12px 40px #000a;font-size:15px;line-height:1.45";
    b.innerHTML = '<b>✉️ Сообщение от автора офиса</b><div data-raw style="white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 14px"></div><button class="btn go" style="background:var(--accent);color:var(--on-accent,#fff);border-color:transparent">Прочитано</button>';
    b.querySelector("div").textContent = String(m.text || "").replace(/^✉️ Сообщение от автора офиса\n/, "");
    b.querySelector("button").onclick = async () => {
      b.remove();
      try { await fetch("/api/news/read", {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify({id: m.id})}); } catch (e) {}
      dmId = 0; poll();
    };
    document.body.appendChild(b);
  }
  /* офис обновился и перезапустился, а открытая страница ещё старая: обновляем её сами, но не поверх набранного текста, открытого окна или видео */
  const typed = new Set(); let run0;
  document.addEventListener("input", e => { if (e.target.matches && e.target.matches("input,textarea,select,[contenteditable]")) typed.add(e.target); }, true);
  function busy(){
    for (const e of typed) if (!e.isConnected) typed.delete(e);
    if (typed.size || document.querySelector("dialog[open],.modal.open,.ov.open")) return true;
    if ([...document.querySelectorAll("video,audio")].some(m => !m.paused && !m.ended)) return true;
    return [...document.querySelectorAll("iframe")].some(f => { try { return !!(f.contentWindow.UI && f.contentWindow.UI.busy()); } catch (e) { return false; } });
  }
  function fresh(run){
    if (run === undefined) return;
    if (run0 === undefined) run0 = run;
    else if (run !== run0 && !busy()) location.reload();
  }
  let timer = 0;
  async function poll(){                         // один лёгкий запрос на все счётчики; свёрнутое окно офис не дёргает
    clearTimeout(timer);
    if (!document.hidden) try { const r = await fetch("/api/ui", {cache: "no-store"}); if (r.ok) { const d = await r.json(); nums(d); letter(d.dm); fresh(d.run); } } catch (e) {}
    timer = setTimeout(poll, lite() ? 12000 : 6000);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden && timer) poll(); });

  /* полный экран: в окне офиса — через программу, в браузере — своими силами */
  const papi = () => window.pywebview && window.pywebview.api && window.pywebview.api.full ? window.pywebview.api : null;
  function fullMark(on){ on ? root.setAttribute("data-full", "") : root.removeAttribute("data-full"); const b = document.getElementById("wbFull"); if (b) { b.innerHTML = icon(on ? "win" : "full"); b.title = on ? "Выйти из полного экрана (F11)" : "Полный экран (F11)"; } window.dispatchEvent(new Event("aio-full")); }
  const isFull = () => root.hasAttribute("data-full");
  async function full(on){
    if (window.parent !== window && window.parent.UI) return window.parent.UI.full(on);
    const want = on === undefined ? !isFull() : !!on, a = papi();
    if (a) { try { fullMark(!!await a.full(want)); } catch (e) {} return; }
    try { want ? await root.requestFullscreen() : document.fullscreenElement && await document.exitFullscreen(); } catch (e) {}
    fullMark(!!document.fullscreenElement);
  }
  const win = a => { const p = papi(); if (p && p[a]) p[a](); };
  document.addEventListener("fullscreenchange", () => { if (!papi()) fullMark(!!document.fullscreenElement); });
  window.addEventListener("pywebviewready", async () => { root.setAttribute("data-app", ""); const a = papi(); if (a && a.is_full) try { fullMark(!!await a.is_full()); } catch (e) {} });
  document.addEventListener("keydown", e => {
    if (e.key === "F11") { e.preventDefault(); full(); }
    else if (e.key === "Escape" && papi() && isFull() && !document.querySelector(".modal.open,.ov.open") && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName)) full(false);
  });
  for (const k of ["confirm", "alert", "prompt"]) { const was = window[k].bind(window);         // пока открыт вопрос, страница «молчит» — сторож окна об этом знает
    window[k] = (...a) => { const p = papi(), say = on => { try { p && p.dialog && p.dialog(on); } catch (e) {} }; say(true); try { return was(...a); } finally { say(false); } }; }
  async function off(){
    if (!confirm("Выключить офис? Агенты, загрузки и рендеры роликов остановятся.\n\nВключить снова: ярлык, значок у часов или телефон.")) return;
    try { await fetch("/api/shutdown", {method: "POST", headers: {"content-type": "application/json"}, body: "{}"}); } catch (e) {}
    clearTimeout(timer); timer = 0; window.__aioOff = true;
    document.body.innerHTML = '<div style="padding:60px;width:100%;text-align:center;font-size:17px">Офис выключается…<div style="color:var(--muted);font-size:14px;margin-top:10px">Можно закрыть это окно. Чтобы снова запустить — ярлык офиса на рабочем столе.</div></div>';
  }
  return {busy, win, side, nav, tabs, to, nums, poll, icon, theme, lite, full, isFull, off, st: () => ST, THEMES};
})();
