// Есть ли русские надписи без украинского перевода. Запуск: python build/uk_check/run.py (из папки офиса).
// Проверяет настоящим i18n.js: надпись считается переведённой, если после него в ней остались только слова из украинской части словаря.
import fs from "fs"; import vm from "vm"; import path from "path";
const [,, root, ...rest] = process.argv, inputs = rest.filter(x => x !== "--list"), here = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const D = JSON.parse(fs.readFileSync(path.join(root, "uk.json"), "utf8")), nl = s => s.replace(/\r/g, "").split("\n").filter(Boolean);
const same = new Set(nl(fs.readFileSync(path.join(decodeURI(here), "same.txt"), "utf8")));
const win = { alert() {}, confirm() {}, prompt() {} };
vm.runInNewContext(fs.readFileSync(path.join(root, "i18n.js"), "utf8").replace("__DICT__", () => JSON.stringify(D)), { window: win, document: { nodeType: 9, firstChild: null, documentElement: {} }, MutationObserver: class { observe() {} } });
const WORD = /[а-яёіїєґ'’]{2,}/g, words = s => (s.toLowerCase().match(WORD) || []).map(w => w.replace(/’/g, "'")), vocab = new Set(Object.values(D).flatMap(words)), bad = [], seen = new Set();
for (const [k, v] of Object.entries(D)) { const h = s => (s.match(/\{\d+\}/g) || []).sort().join(); if (h(k) !== h(v)) bad.push({ f: "uk.json", line: 0, s: k + "   ← подстановки в переводе не совпадают" }); if (!v.trim() && k.trim()) bad.push({ f: "uk.json", line: 0, s: k + "   ← пустой перевод" }); }
for (const f of inputs) for (const r of JSON.parse(fs.readFileSync(f, "utf8"))) {
  if (seen.has(r.s) || same.has(r.s) || r.s in D) continue; seen.add(r.s);
  const ok = ["7", "Xyz", ""].some(x => { const a = r.s.replace(/\{\d+\}/g, x).trim(), b = win.T(a); return /[а-яё]{2}/i.test(a) && b !== a && words(b).every(w => vocab.has(w)); });
  if (!ok) bad.push(r);
}
if (process.argv.includes("--list")) for (const r of bad) console.log(r.s); else for (const r of bad) console.log(`${r.f}:${r.line}  ${r.s.slice(0, 220)}`);
console.log(bad.length ? `Без украинского перевода: ${bad.length}. Добавь перевод в uk.json, а если слово на обоих языках одинаковое — строку в build/uk_check/same.txt.` : `Перевод полный: проверено ${seen.size + same.size} надписей и ${Object.keys(D).length} строк словаря.`);
process.exit(bad.length ? 1 : 0);
