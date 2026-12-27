// Собирает русские надписи со страниц офиса: текст и подсказки из HTML, строки и шаблоны из скриптов. Подстановки — {0}, {1}…
import fs from "fs"; import path from "path"; import {createRequire} from "module";
const [,, root, out] = process.argv, req = createRequire(path.resolve(process.env.UK_MODULES || ".", "x.js"));
const acorn = req("acorn"), CY = /[а-яё]{2}/i, H = "\u0001", res = [];
const ent = s => s.replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&laquo;/g, "«").replace(/&raquo;/g, "»").replace(/&mdash;/g, "—");
const add = (f, line, s, kind) => { s = ent(s).replace(/[\s\u00a0]+/g, " ").trim(); if (CY.test(s)) res.push({ f, line, kind, s }); };
function markup(f, line, s) {          // кусок разметки: отдельно текст между тегами и подсказки
  s = s.replace(/<!--[\s\S]*?-->/g, m => m.replace(/[^\n]/g, ""));
  let last = 0; const ln = i => line + (s.slice(0, i).match(/\n/g) || []).length;
  for (const m of s.matchAll(/<(\/?[a-zA-Z!][^\s>\/]*)((?:"[^"]*"|'[^']*'|[^>"'])*)>/g)) {
    add(f, ln(last), s.slice(last, m.index), "text"); last = m.index + m[0].length;
    for (const a of m[2].matchAll(/\s(title|placeholder|aria-label|alt)=("([^"]*)"|'([^']*)')/g)) add(f, ln(m.index), a[3] ?? a[4], a[1]);
    for (const a of m[2].matchAll(/\son\w+=("([^"]*)"|'([^']*)')/g)) for (const q of (a[2] ?? a[3]).matchAll(/'([^']*)'|`([^`]*)`/g)) if (!(q[1] ?? q[2]).includes(H)) add(f, ln(m.index), q[1] ?? q[2], "handler");
  }
  let tail = s.slice(last); const cut = tail.search(/<[a-zA-Z\/!]/); if (cut >= 0) { for (const a of tail.slice(cut).matchAll(/\s(title|placeholder|aria-label|alt)="([^"]*)/g)) add(f, ln(last), a[2], a[1]); tail = tail.slice(0, cut); }
  add(f, ln(last), tail, "text");
}
function js(f, line, src) {
  const cs = [], ast = acorn.parse(src, { ecmaVersion: "latest", locations: true, allowReturnOutsideFunction: true, allowAwaitOutsideFunction: true, onComment: cs });
  const seen = new Set(), flat = n => n.type === "Literal" ? (n.regex ? H : String(n.value)) : n.type === "TemplateLiteral" ? n.quasis.map((q, i) => q.value.cooked + (i < n.expressions.length ? flatX(n.expressions[i]) : "")).join("")
    : n.type === "BinaryExpression" && n.operator === "+" ? flat(n.left) + flat(n.right) : H;
  const flatX = e => e.type === "Literal" && typeof e.value === "string" ? e.value : H;
  const go = n => { if (!n || typeof n !== "object") return; if (Array.isArray(n)) return n.forEach(go); if (!n.type) return;
    if (n.type === "BinaryExpression" && ["===", "==", "!==", "!="].includes(n.operator)) { [n.left, n.right].forEach(x => x.type !== "Literal" && go(x)); return; }
    if (n.type === "CallExpression" && ["includes", "startsWith", "test", "querySelector", "log", "warn", "error"].includes(n.callee.property?.name) && !/toast/.test(src.slice(n.callee.start, n.callee.end))) { go(n.callee); n.arguments.forEach(x => x.type !== "Literal" && go(x)); return; }
    if (n.type === "TemplateLiteral" || n.type === "Literal" && typeof n.value === "string" || n.type === "BinaryExpression" && n.operator === "+") {
      markup(f, line + n.loc.start.line - 1, flat(n));
      const kids = x => { if (x.type === "TemplateLiteral") x.expressions.forEach(e => flatX(e) === H && go(e)); else if (x.type === "BinaryExpression" && x.operator === "+") { kids(x.left); kids(x.right); } else if (x.type !== "Literal") go(x); }; kids(n); return; }
    for (const k in n) if (!["loc", "start", "end", "key"].includes(k) || k === "key" && n.computed) go(n[k]); };
  go(ast);
}
for (const f of fs.readdirSync(root).filter(x => /\.(html|js)$/.test(x) && !["i18n.js", "qrcode.js"].includes(x)).sort()) {
  const src = fs.readFileSync(path.join(root, f), "utf8").replace(/\r/g, "").replace(/__[A-Z0-9_]+__/g, m => /\.js$/.test(f) ? m : "0");
  if (/\.js$/.test(f)) { js(f, 1, src); continue; }
  let body = src; for (const m of src.matchAll(/<(script|style)([^>]*)>([\s\S]*?)<\/\1>/g)) {
    if (m[1] === "script" && m[3].trim() && !/type="(?!text\/javascript|module)/.test(m[2])) js(f, src.slice(0, m.index + m[0].indexOf(m[3])).split("\n").length, m[3]);
    body = body.replace(m[0], m[0].replace(/[^\n]/g, "")); }
  markup(f, 1, body);
}
let n; for (const r of res) { n = 0; r.s = r.s.replace(/\u0001/g, () => `{${n++}}`); }
fs.writeFileSync(out, JSON.stringify(res));
console.log("надписей на страницах:", res.length);
