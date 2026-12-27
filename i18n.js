// Українська мова інтерфейсу. Страницы и ответы офиса написаны по-русски; здесь текст на экране заменяется по словарю uk.json,
// когда он уже на странице, — логика страниц работает с исходными строками и ничего не замечает.
// Строка словаря — целая надпись; {0}, {1}… — подстановки. То, чего в словаре нет (названия роликов, тексты владельца), не трогаем.
(function (D) {
  "use strict";
  const CY = /[а-яёА-ЯЁ]/, W = /[а-яёА-ЯЁa-zA-Z]{2,}/g, exact = new Map(), byWord = new Map(), cache = new Map();
  const esc = s => s.replace(/[.*+?^${}()|[\]\\\/]/g, "\\$&"), norm = s => s.replace(/[\s\u00a0]+/g, " ").trim();
  for (const [ru, uk] of Object.entries(D)) {
    if (!/\{\d+\}/.test(ru)) { exact.set(ru, uk); if (ru.includes("**")) exact.set(ru.replace(/\*\*/g, ""), uk.replace(/\*\*/g, "")); continue; }
    const lit = ru.replace(/\{\d+\}/g, "\n"), words = lit.match(W) || [], letters = (lit.match(/[а-яё]/gi) || []).length;
    if (!words.length) continue;
    const key = words.reduce((a, b) => b.length > a.length ? b : a).toLowerCase();
    // мало своих букв («{0} с») — подставить можно только число или короткое слово, иначе совпадёт любой текст
    const hole = letters < 6 ? "([\\d.,:×x%+\\- ]{0,14}|\\S{1,10})" : "([\\s\\S]*?)";
    if (!byWord.has(key)) byWord.set(key, []);
    // пробел у подстановки необязателен (она бывает пустой); вплотную к букве — только окончание или знак, не новое слово
    let src = "", at = 0;
    for (const m of ru.matchAll(/( ?)\{\d+\}( ?)/g)) {
      const glued = !m[1] && /[а-яё]/i.test(ru[m.index - 1] || "");
      src += esc(ru.slice(at, m.index)) + (m[1] ? " ?" : "") + (glued ? "(|[а-яё]{1,4}|[^\\s\\p{L}][\\s\\S]*?)" : hole) + (m[2] ? " ?" : ""); at = m.index + m[0].length;
    }
    byWord.get(key).push({ n: lit.length, re: null, src: "^" + src + esc(ru.slice(at)) + "$", ru, uk });
  }
  for (const l of byWord.values()) l.sort((a, b) => b.n - a.n);
  function core(t, deep) {
    let first = "";
    if (!CY.test(t)) return t;
    if (exact.has(t)) return exact.get(t);
    const mark = /^([^\p{L}\d«(]+)([\s\S]+)$/u.exec(t); if (mark && exact.has(mark[2])) return mark[1] + exact.get(mark[2]);      // «• пункт списка» целиком есть в словаре
    if (t.length < 1200) {
      const seen = new Set(), list = [];
      for (const w of t.toLowerCase().match(W) || []) if (!seen.has(w)) { seen.add(w); const l = byWord.get(w); if (l) list.push(...l); }
      list.sort((a, b) => b.n - a.n);
      for (const p of list) {
        const m = (p.re = p.re || new RegExp(p.src, "u")).exec(t); if (!m) continue;
        let out = p.uk, i = 0, clean = true;      // лучший шаблон — тот, после которого в подстановках не осталось русского
        const gaps = [...p.ru.matchAll(/(\s?)\{\d+\}(\s?)/g)];
        gaps.forEach(g => { i++; const v = (m[i] || "").trim(), x = v && deep < 3 ? core(v, deep + 1) : v; if ((x === v && /[а-яё]{3}/i.test(v)) || /[.!?…]\s+[А-ЯЁІЇЄ]/.test(v)) clean = false; out = out.replace("{" + (i - 1) + "}", () => x); });
        out = out.replace(/ {2,}/g, " ").trim(); if (clean) return out; first = first || out;
      }
      if (first && deep < 3 && /[.!?…]\s+[А-ЯЁІЇЄ]/.test(t)) { const a = t.split(/(?<=[.!?…])\s+/), b = a.map(x => core(x, deep + 1)); if (b.every((x, i) => x !== a[i])) return b.join(" "); }
      if (first) return first;
    }
    if (deep < 3) {
      let m = /^([^\p{L}\d«(]+)([\s\S]+)$/u.exec(t); if (m) { const r = core(m[2], deep + 1); if (r !== m[2]) return m[1] + r; }
      m = /^([\s\S]*[\p{L}»)])([^\p{L}\d»)]+)$/u.exec(t); if (m) { const r = core(m[1], deep + 1); if (r !== m[1]) return r + m[2]; }
      m = /^([^а-яёА-ЯЁ]{1,40}?): ([\s\S]*: [\s\S]*)$/.exec(t); if (m) { const r = core(m[2], deep + 1); if (r !== m[2]) return m[1] + ": " + r; }      // «TikTok: причина: подробности»
      for (const s of [" · ", " — ", ". ", ": ", ", "]) if (t.includes(s)) {
        const a = t.split(s), b = a.map(x => core(x, deep + 1)); if (s === " · " ? b.some((x, i) => x !== a[i]) : b.every((x, i) => x !== a[i] || !CY.test(x))) return b.join(s);      // половину фразы не переводим: выйдет смесь языков
      }
    }
    return t;
  }
  function tr(s) {
    s = String(s ?? ""); if (!CY.test(s)) return s;
    if (cache.has(s)) return cache.get(s);
    const a = /^[\s\u00a0]*/.exec(s)[0], z = /[\s\u00a0]*$/.exec(s)[0], whole = norm(s);
    let r = core(whole, 0);
    if (r === whole) r = /\n/.test(s.trim()) ? s.trim().split("\n").map(x => { const q = norm(x); return q ? core(q, 1) : x; }).join("\n") : s.trim();
    r = a + r + z; if (cache.size > 6000) cache.clear(); cache.set(s, r); return r;
  }
  const SKIP = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, NOSCRIPT: 1 }, ATTR = ["title", "placeholder", "aria-label", "alt"];
  const text = n => { const p = n.parentNode; if (p && (SKIP[p.nodeName] || p.isContentEditable || (p.closest && p.closest("[data-raw]")))) return; const v = n.nodeValue; if (v && CY.test(v)) { const r = tr(v); if (r !== v) n.nodeValue = r; } };
  // у <option> без value значение — это его текст: закрепляем исходное, чтобы офис получил то, что ждёт
  const opt = e => { if (!e.hasAttribute("value") && CY.test(e.textContent)) e.setAttribute("value", e.textContent.trim()); };
  const attrs = e => { for (const k of ATTR) { const v = e.getAttribute(k); if (v && CY.test(v)) { const r = tr(v); if (r !== v) e.setAttribute(k, r); } } };
  function walk(n) {
    if (n.nodeType === 3) { if (n.parentNode && n.parentNode.nodeName === "OPTION") opt(n.parentNode); return text(n); }
    if (n.nodeType !== 1 && n.nodeType !== 9 && n.nodeType !== 11) return;
    if (n.nodeType === 1) { if (SKIP[n.nodeName]) { attrs(n); return; } if (n.nodeName === "OPTION") opt(n); attrs(n); }
    for (let c = n.firstChild; c; c = c.nextSibling) walk(c);
  }
  new MutationObserver(l => { for (const m of l) m.type === "childList" ? m.addedNodes.forEach(walk) : m.type === "attributes" ? attrs(m.target) : text(m.target); })
    .observe(document, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTR });
  walk(document); document.documentElement.lang = "uk";
  for (const f of ["alert", "confirm", "prompt"]) { const o = window[f].bind(window); window[f] = (m, ...a) => o(tr(m), ...a); }
  window.UIL = "uk"; window.T = tr;
})(__DICT__);
