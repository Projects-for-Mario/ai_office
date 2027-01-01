import { PHONE_ICON } from "./icon.js";
import { learnApi, learnButton, learnMenu } from "./learn.js";
import { leftDays, termName, trialApi, trialOver, trialTables } from "./trial.js";
import { adminApi, adminButton, firstPc, forceFor, personalNews, readButton, releaseFor, seenPc, touch } from "./admin.js";
// Сервер лицензий ИИ-офиса (Cloudflare Worker + D1).
// Регистрация: код на почту или вход через Google → заявка владельцу в Telegram → он жмёт «выдать» →
// сервер подписывает ключ (Ed25519, тот же формат, что office_license.py) → программа забирает ключ сама.
// Один аккаунт = один компьютер; программа раз в сутки сверяется (/api/check), отзыв действует сразу.

const SRV = 11;                                    // номер версии сервера, виден в /api/info: так понятно, что на сервере уже развёрнут новый код
const EPOCH = Date.UTC(2026, 0, 1);
const B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

function b32enc(bytes) {
  let bits = 0, val = 0, out = "";
  for (const b of bytes) { val = (val << 8) | b; bits += 8; while (bits >= 5) { out += B32[(val >>> (bits - 5)) & 31]; bits -= 5; } }
  if (bits > 0) out += B32[(val << (5 - bits)) & 31];
  return out;
}
function b32dec(s) {
  s = s.toUpperCase().replace(/[^A-Z2-7]/g, "");
  let bits = 0, val = 0; const out = [];
  for (const c of s) { val = (val << 5) | B32.indexOf(c); bits += 5; if (bits >= 8) { out.push((val >>> (bits - 8)) & 255); bits -= 8; } }
  return new Uint8Array(out);
}
const json = (o, status = 200) => new Response(JSON.stringify(o), { status, headers: { "content-type": "application/json; charset=utf-8", "access-control-allow-origin": "*" } });
const html = (body, status = 200) => new Response(body, { status, headers: { "content-type": "text/html; charset=utf-8" } });
const now = () => new Date().toISOString().slice(0, 16);
const rid = (n = 20) => [...crypto.getRandomValues(new Uint8Array(n))].map(b => "abcdefghijkmnpqrstuvwxyz23456789"[b % 32]).join("");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function signKey(env, machineCode, days, lid) {
  const seed = Uint8Array.from(atob(env.SIGN_KEY), c => c.charCodeAt(0));
  const pkcs8 = new Uint8Array([0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20, ...seed]);
  const key = await crypto.subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, false, ["sign"]);
  const mb = b32dec(machineCode).slice(0, 10);
  if (mb.length !== 10) throw new Error("bad machine code");
  const exp = days > 0 ? Math.floor((Date.now() + days * 86400000 - EPOCH) / 86400000) : 0;
  const payload = new Uint8Array([1, ...mb, exp >> 8, exp & 255, (lid >> 8) & 255, lid & 255]);
  const sig = new Uint8Array(await crypto.subtle.sign({ name: "Ed25519" }, key, payload));
  const k = b32enc(new Uint8Array([...payload, ...sig]));
  const until = exp ? new Date(EPOCH + exp * 86400000).toISOString().slice(0, 10) : "";
  return { key: "AIO-" + k.match(/.{1,6}/g).join("-"), until };
}

// проверка ключа по подписи (ключи, выданные вручную офлайн, сервер в базе не знает)
async function keyValid(env, key, machine) {
  try {
    const raw = b32dec(String(key).replace(/^AIO-/, ""));
    const payload = raw.slice(0, 15), sig = raw.slice(15, 79);
    const seed = Uint8Array.from(atob(env.SIGN_KEY), c => c.charCodeAt(0));
    const pkcs8 = new Uint8Array([0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20, ...seed]);
    const priv = await crypto.subtle.importKey("pkcs8", pkcs8, { name: "Ed25519" }, true, ["sign"]);
    const jwk = await crypto.subtle.exportKey("jwk", priv);
    const pub = await crypto.subtle.importKey("jwk", { kty: "OKP", crv: "Ed25519", x: jwk.x }, { name: "Ed25519" }, false, ["verify"]);
    if (!(await crypto.subtle.verify({ name: "Ed25519" }, pub, sig, payload))) return false;
    const mb = b32dec(String(machine)).slice(0, 10);
    if (mb.length !== 10 || mb.some((b, i) => b !== payload[1 + i])) return false;
    const exp = (payload[11] << 8) | payload[12];
    if (exp && Date.now() > EPOCH + (exp + 1) * 86400000) return false;
    const lid = (payload[13] << 8) | payload[14];
    const lic = await env.DB.prepare("SELECT revoked FROM licenses WHERE id=?").bind(lid).first();
    return !(lic && lic.revoked);
  } catch (e) { return false; }
}

async function tg(env, method, body) {
  try {
    const r = await fetch(`${env.TG_API || "https://api.telegram.org"}/bot${env.TG_TOKEN}/${method}`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
    return await r.json();
  } catch (e) { return {}; }
}
async function opt(env, k, v) {
  if (v === undefined) return (await env.DB.prepare("SELECT v FROM opts WHERE k=?").bind(k).first())?.v;
  await env.DB.prepare("INSERT OR REPLACE INTO opts(k, v) VALUES(?,?)").bind(k, String(v)).run();
}
const KB = id => ({ inline_keyboard: [[{ text: "✅ 30 дней", callback_data: `ok:${id}:30` }, { text: "✅ 90 дней", callback_data: `ok:${id}:90` }],
  [{ text: "✅ Навсегда", callback_data: `ok:${id}:0` }, { text: "❌ Отклонить", callback_data: `no:${id}` }]] });
async function issueLicense(env, userId, machine, days) {
  if (userId) await env.DB.prepare("UPDATE licenses SET revoked=1 WHERE user_id=? AND machine<>?").bind(userId, machine).run();   // 1 аккаунт = 1 ПК
  const last = await env.DB.prepare("SELECT MAX(id) AS m FROM licenses").first();
  const lid = Math.max(1000, last?.m || 0) + 1;
  const k = await signKey(env, machine, Number(days) || 0, lid);
  await env.DB.prepare("INSERT INTO licenses(id, user_id, machine, key, until, created) VALUES(?,?,?,?,?,?)").bind(lid, userId || null, machine, k.key, k.until, now()).run();
  return { lid, ...k };
}

// решение по заявке: days — срок (0 — навсегда), null — отказ. Одно и то же для кнопок в Telegram и для админ-панели
async function decide(env, reqId, days) {
  const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=?").bind(reqId).first();
  if (!req) return "Заявка не найдена";
  if (req.status !== "pending") return `Уже обработана: ${req.status}`;
  const u = await env.DB.prepare("SELECT email FROM users WHERE id=?").bind(req.user_id || null).first();
  const chat = u && String(u.email).startsWith("tg:") ? u.email.slice(3) : "";
  if (days === null) {
    await env.DB.prepare("UPDATE reqs SET status='rejected', msg='Владелец отклонил заявку' WHERE id=?").bind(reqId).run();
    if (chat) await tg(env, "sendMessage", { chat_id: chat, text: "Автор пока не выдал доступ. Если есть вопрос — напиши сюда." });
    return "❌ Отклонено";
  }
  if (Number(days) > 0) days = Number(days) + await leftDays(env, req);
  const k = await issueLicense(env, req.user_id || null, req.machine, days);
  await env.DB.prepare("UPDATE reqs SET status='approved', key=?, license_id=? WHERE id=?").bind(k.key, k.lid, reqId).run();
  if (chat) await tg(env, "sendMessage", { chat_id: chat,
    text: `✅ Доступ к ИИ-офису выдан ${k.until ? "до " + k.until : "без срока"}. Программа активируется сама в течение минуты.\n\nЕсли не активировалась — вставь этот ключ в поле на экране активации:\n\n${k.key}` });
  return `✅ Выдан ключ #${k.lid} ${k.until ? "до " + k.until : "навсегда"} — программа активируется сама`;
}
// ключ из заявки отдаём, только пока он действует: иначе отключённый офис забирал бы его снова и снова
async function keyAlive(env, r) {
  return r.status === "approved" && !(await env.DB.prepare("SELECT revoked FROM licenses WHERE key=?").bind(r.key || "").first())?.revoked;
}

async function sendMail(env, to, subject, text) {
  if (env.BREVO_KEY && env.MAIL_FROM) {          // Brevo: без своего домена — отправитель подтверждается письмом
    const r = await fetch("https://api.brevo.com/v3/smtp/email", { method: "POST",
      headers: { "api-key": env.BREVO_KEY, "content-type": "application/json", accept: "application/json" },
      body: JSON.stringify({ sender: { name: "ИИ-офис", email: env.MAIL_FROM }, to: [{ email: to }], subject, textContent: text }) });
    if (!r.ok) throw new Error("письмо не отправилось");
    return;
  }
  if (!env.RESEND_KEY || !env.MAIL_FROM) throw new Error("почта не настроена");
  const r = await fetch("https://api.resend.com/emails", {
    method: "POST", headers: { authorization: `Bearer ${env.RESEND_KEY}`, "content-type": "application/json" },
    body: JSON.stringify({ from: env.MAIL_FROM, to: [to], subject, text }) });
  if (!r.ok) throw new Error("письмо не отправилось");
}

// ---------------------------------------------------------------- заявка владельцу
async function toOwner(env, req, user, other) {
  const ident = String(user.email).startsWith("tg:") ? `✈️ Telegram id ${esc(user.email.slice(3))}` : `✉️ ${esc(user.email)}${user.google ? " (Google)" : ""}`;
  const lines = [`🔑 <b>Заявка на ИИ-офис</b>`, `👤 ${esc(user.name || "—")}`, ident,
    `📞 ${esc(req.contact || "—")}`, `💻 ПК: <code>${esc(req.machine)}</code> ${esc(req.pc || "")}`];
  if (other) lines.push(`⚠️ Аккаунт уже привязан к другому ПК (<code>${esc(other.machine)}</code>, ключ #${other.id}). Выдача перенесёт его сюда, старый ПК отключится.`);
  const quiet = (await opt(env, "notify")) === "off";
  const r = quiet ? {} : await tg(env, "sendMessage", { chat_id: env.TG_ADMIN, text: lines.join("\n"), parse_mode: "HTML", reply_markup: KB(req.id) });
  await env.DB.prepare("UPDATE reqs SET status='pending', tg_msg=? WHERE id=?").bind(r?.result?.message_id || null, req.id).run();
}

async function verified(env, reqId, email, name, google) {
  email = email.trim().toLowerCase();
  let user = await env.DB.prepare("SELECT * FROM users WHERE email=?").bind(email).first();
  if (!user) {
    await env.DB.prepare("INSERT INTO users(email, name, google, created) VALUES(?,?,?,?)").bind(email, name || "", google ? 1 : 0, now()).run();
    user = await env.DB.prepare("SELECT * FROM users WHERE email=?").bind(email).first();
  } else if (name && !user.name) {
    await env.DB.prepare("UPDATE users SET name=? WHERE id=?").bind(name, user.id).run();
    user.name = name;
  }
  await env.DB.prepare("UPDATE reqs SET user_id=?, status='verified' WHERE id=?").bind(user.id, reqId).run();
  const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=?").bind(reqId).first();
  const lic = await env.DB.prepare("SELECT * FROM licenses WHERE user_id=? AND revoked=0 ORDER BY id DESC").bind(user.id).first();
  if (lic && lic.machine === req.machine && (!lic.until || lic.until >= now().slice(0, 10))) {     // переустановка на том же ПК
    await env.DB.prepare("UPDATE reqs SET status='approved', key=?, license_id=? WHERE id=?").bind(lic.key, lic.id, reqId).run();
    return "Готово — ключ уже был выдан этому компьютеру, программа активируется сама.";
  }
  await toOwner(env, req, user, lic && lic.machine !== req.machine ? lic : null);
  return "Почта подтверждена. Заявка отправлена владельцу — как только он одобрит, программа активируется сама (окно можно закрыть).";
}

// ---------------------------------------------------------------- страница входа
function loginPage(env, req, msg = "") {
  const g = env.GOOGLE_ID ? `<a class="g" href="/auth/google?req=${req.id}">Войти через Google</a><div class="or">или по почте</div>` : "";
  return html(`<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ИИ-офис — вход</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#17151f;font:15px/1.5 "Segoe UI",system-ui,sans-serif;color:#1e1e2a;padding:16px;box-sizing:border-box}
.c{background:#fff;border-radius:18px;padding:26px;width:min(440px,100%);box-shadow:0 20px 60px #0008}.l{display:inline-block;background:#6c5ce7;color:#fff;font-weight:900;padding:6px 12px;border-radius:9px}
h1{font-size:21px;margin:12px 0}input{width:100%;box-sizing:border-box;border:1px solid #ddd;border-radius:10px;padding:11px;font:inherit;margin:6px 0}
button,.g{display:block;width:100%;box-sizing:border-box;border:0;border-radius:10px;padding:12px;font-weight:700;cursor:pointer;background:#6c5ce7;color:#fff;font-size:15px;text-align:center;text-decoration:none;margin-top:8px}
.g{background:#fff;color:#1e1e2a;border:1px solid #ddd}.or{text-align:center;color:#888;margin:12px 0 4px;font-size:13px}.m{margin-top:12px;font-weight:700}.mu{color:#6b6b80;font-size:13px}</style></head>
<body><div class="c"><span class="l">ИИ-ОФИС</span><h1>Регистрация и вход</h1>
<p class="mu">Компьютер: <b>${esc(req.machine)}</b>. Аккаунт привязывается к одному компьютеру.</p>
${msg ? `<div class="m">${esc(msg)}</div>` : `
<input id="name" placeholder="Как тебя зовут">
<input id="contact" placeholder="Telegram или телефон для связи">
${g}
<div id="s1"><input id="email" type="email" placeholder="Почта"><button onclick="start()">Получить код</button></div>
<div id="s2" style="display:none"><input id="code" placeholder="Код из письма" inputmode="numeric"><button onclick="verify()">Подтвердить</button></div>
<div class="m" id="m"></div>`}</div>
<script>
const R=${JSON.stringify(req.id)};
async function p(u,b){const r=await fetch(u,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(b)});return r.json()}
const who=()=>({name:document.getElementById('name').value,contact:document.getElementById('contact').value});
document.querySelectorAll('.g').forEach(a=>a.onclick=e=>{e.preventDefault();const w=who();location.href=a.href+'&name='+encodeURIComponent(w.name)+'&contact='+encodeURIComponent(w.contact)});
async function start(){const r=await p('/auth/email/start',{req:R,email:document.getElementById('email').value,...who()});document.getElementById('m').textContent=r.msg;if(r.ok){s1.style.display='none';s2.style.display='block'}}
async function verify(){const r=await p('/auth/email/verify',{req:R,code:document.getElementById('code').value});document.getElementById('m').textContent=r.msg;if(r.ok)s2.style.display='none'}
</script></body></html>`);
}

// ---------------------------------------------------------------- роутер
// Ежедневная сводка (cron, 19:00 по Берлину): если админ сохранил /digest — шлём всем с активной подпиской один раз.
async function dailyDigest(env) {
  if (String(await opt(env, "digest_pending")) !== "1") return;
  const text = await opt(env, "digest_text");
  if (!text) return;
  const today = new Date().toISOString().slice(0, 10);
  const { results: subs } = await env.DB.prepare(
    "SELECT DISTINCT u.email AS email FROM users u JOIN licenses l ON l.user_id = u.id " +
    "WHERE u.email LIKE 'tg:%' AND l.revoked = 0 AND (l.until = '' OR l.until IS NULL OR l.until >= ?)").bind(today).all();
  for (const s of subs) {
    await tg(env, "sendMessage", { chat_id: s.email.slice(3), text: "📰 " + text });
    await new Promise(r => setTimeout(r, 60));    // не чаще ~15 сообщений в секунду
  }
  await opt(env, "digest_pending", 0);
}

// ---------- уведомления цехов в Telegram (общий бот) ----------
let NOTIF_READY = false;
async function notifTables(env) {
  if (NOTIF_READY) return;
  for (const q of [
    "CREATE TABLE IF NOT EXISTS notif (machine TEXT PRIMARY KEY, chat TEXT, status_msg INTEGER, status_text TEXT, linked TEXT)",
    "CREATE TABLE IF NOT EXISTS notif_link (token TEXT PRIMARY KEY, machine TEXT, expires INTEGER)",
    "CREATE TABLE IF NOT EXISTS notif_msg (id INTEGER PRIMARY KEY AUTOINCREMENT, machine TEXT, chat TEXT, wid TEXT, iid TEXT, created TEXT)",
    "CREATE TABLE IF NOT EXISTS notif_act (id INTEGER PRIMARY KEY AUTOINCREMENT, machine TEXT, act TEXT, wid TEXT, iid TEXT, at TEXT, done INTEGER DEFAULT 0)"])
    await env.DB.prepare(q).run();
  try { await env.DB.prepare("ALTER TABLE notif_act ADD COLUMN text TEXT").run(); } catch (e) {}     // уже есть
  NOTIF_READY = true;
}
async function botName(env) {
  let n = await opt(env, "bot_username");
  if (!n) { const me = await tg(env, "getMe", {}); n = me?.result?.username || ""; if (n) await opt(env, "bot_username", n); }
  return n;
}

async function notifButtons(env, machine, chat, wid, iid) {
  const row = [];
  for (const act of ["approve", "redo"]) {
    const r = await env.DB.prepare("INSERT INTO notif_msg(machine, chat, wid, iid, created) VALUES(?,?,?,?,?)")
      .bind(machine, chat, String(wid || "").slice(0, 80), String(iid || "").slice(0, 80), now()).run();
    row.push(act === "approve" ? { text: "✅ Одобрить", callback_data: `w:a:${r.meta?.last_row_id}` }
                               : { text: "🔁 Переделать", callback_data: `w:r:${r.meta?.last_row_id}` });
  }
  return { inline_keyboard: [row] };
}
async function notifyVideo(request, env) {
  let f;
  try { f = await request.formData(); } catch (e) { return json({ ok: false, msg: "плохой запрос" }, 400); }
  const key = f.get("key"), machine = String(f.get("machine") || "");
  if (!(await keyValid(env, key, machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
  await notifTables(env);
  const link = await env.DB.prepare("SELECT * FROM notif WHERE machine=?").bind(machine).first();
  if (!link) return json({ ok: false, linked: false, msg: "Telegram не подключён" });
  const video = f.get("file");
  if (!video || typeof video === "string" || video.size > 49 * 1024 * 1024) return json({ ok: false, msg: "видео не пришло или больше 49 МБ" });
  const fd = new FormData();
  fd.append("chat_id", link.chat);
  fd.append("caption", String(f.get("text") || "").slice(0, 1000));
  fd.append("parse_mode", "HTML");
  fd.append("supports_streaming", "true");
  fd.append("reply_markup", JSON.stringify(await notifButtons(env, machine, link.chat, f.get("wid"), f.get("iid"))));
  fd.append("video", video, video.name || "video.mp4");
  let r = {};
  try { r = await (await fetch(`https://api.telegram.org/bot${env.TG_TOKEN}/sendVideo`, { method: "POST", body: fd })).json(); } catch (e) {}
  return json({ ok: !!r.ok, message_id: r.result?.message_id, msg: r.ok ? "видео отправлено" : (r.description || "Telegram не принял видео") });
}

// ---------- телефон: постоянный адрес офиса. Туннель на ПК после перезагрузки получает новое имя, а значок на экране телефона
// всегда открывает /p/<id>: эта страница узнаёт текущий адрес и показывает офис в рамке. Токен входа лежит только в телефоне
// (в хранилище этой страницы) и отдаётся только рамке с адресом, который зарегистрировал сам офис.
const PHONE_ID = /^[0-9a-f]{24}$/, PHONE_URL = /^https:\/\/[a-z0-9-]+\.trycloudflare\.com$/;
async function phoneRegister(env, body) {
  const id = String(body.id || ""), url = String(body.url || ""), machine = String(body.machine || "").toUpperCase();
  if (!PHONE_ID.test(id) || !PHONE_URL.test(url)) return json({ ok: false, msg: "неверный адрес" }, 400);
  const old = JSON.parse((await opt(env, `phone:${id}`)) || "null");
  if (old && old.machine !== machine) return json({ ok: false, msg: "адрес занят другим ПК" }, 403);
  await opt(env, `phone:${id}`, JSON.stringify({ machine, url, at: Date.now() }));
  return json({ ok: true, phone: 1 });
}
function phonePage(id) {
  const csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self'; connect-src 'self'; manifest-src 'self'; frame-src https://*.trycloudflare.com; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
  return new Response(`<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>ИИ-офис</title>
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#0e0c15">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"><meta name="apple-mobile-web-app-title" content="ИИ-офис">
<style>html,body{margin:0;height:100%;background:#0e0c15;color:#eceaf3;font:16px/1.5 system-ui,-apple-system,sans-serif;overflow:hidden}
iframe{position:fixed;inset:0;width:100%;height:100%;border:0;display:none}#w{position:fixed;inset:0;display:grid;place-content:center;text-align:center;padding:30px;gap:12px}
#w p{margin:0;color:#9a93b5}button{font:inherit;font-weight:700;color:#fff;background:#8b5cf6;border:0;border-radius:14px;padding:13px 22px}</style></head><body>
<div id="w"><img src="/p/${id}/icon.png?v=2" alt="" width="72" height="72" style="border-radius:17px;justify-self:center"><b id="t">Ищу офис…</b><p id="d"></p></div><script>
(function(){
var ID=${JSON.stringify(id)},K="office:"+ID,F=null,O="",alive=0,code=location.hash.slice(1),bip=null;
var UK={"Ищу офис…":"Шукаю офіс…","Офис не найден":"Офіс не знайдено","Включи доступ с телефона на ПК: Настройки → Телефон":"Увімкни доступ із телефона на ПК: Налаштування → Телефон","Нет интернета на телефоне":"Немає інтернету на телефоні","Подключусь сам, как только появится":"Під’єднаюся сам, щойно з’явиться","ПК не отвечает":"ПК не відповідає","Проверь, что компьютер включён и в сети. Подключусь сам":"Перевір, що комп’ютер увімкнено і він у мережі. Під’єднаюся сам"};
function uk(){var l="";try{l=localStorage.getItem("lang")||""}catch(e){}return l?l==="uk":/^uk/i.test(navigator.language||"")}
function tr(s){return uk()&&UK[s]||s}
var ios=/iPhone|iPad|iPod/.test(navigator.userAgent)||(navigator.platform==="MacIntel"&&navigator.maxTouchPoints>1);
if(!ios){var l=document.createElement("link");l.rel="manifest";l.href="/p/"+ID+"/manifest.json";document.head.appendChild(l)}
if(navigator.standalone===true&&/iPhone|iPod/.test(navigator.userAgent)){var fit=function(){var a=screen.width,b=screen.height,H=innerWidth<innerHeight?Math.max(a,b):Math.min(a,b),h=(H>innerHeight&&H-innerHeight<100?H:innerHeight)+"px",s=document.getElementById("fs")||document.head.appendChild(Object.assign(document.createElement("style"),{id:"fs"}));s.textContent="html,body{height:"+h+"}iframe{position:absolute;height:"+h+"}"};fit();addEventListener("resize",fit)}
var ic=document.createElement("link");ic.rel="apple-touch-icon";ic.href="/p/"+ID+"/icon.png";document.head.appendChild(ic);
function get(){try{return localStorage.getItem(K)||""}catch(e){return""}}
function say(t,d){document.getElementById("t").textContent=tr(t);document.getElementById("d").textContent=tr(d||"");document.getElementById("w").style.display="grid";if(F)F.style.display="none"}
function open_(u){if(F)F.remove();O=u;alive=Date.now()+60000;F=document.createElement("iframe");F.allow="fullscreen; autoplay; clipboard-write; web-share; microphone";F.allowFullscreen=true;F.src=u+"/";document.body.appendChild(F)}
function find(){fetch("/p/"+ID+"/where",{cache:"no-store"}).then(function(r){return r.json()}).then(function(r){
 if(!r.url)return say("Офис не найден","Включи доступ с телефона на ПК: Настройки → Телефон");
 if(r.url!==O||Date.now()>alive)open_(r.url)}).catch(function(){say("Нет интернета на телефоне","Подключусь сам, как только появится")})}
addEventListener("beforeinstallprompt",function(e){e.preventDefault();bip=e;if(F&&O)F.contentWindow.postMessage({t:"bip"},O)});
addEventListener("message",function(e){if(!F||e.source!==F.contentWindow||e.origin!==O||!e.data)return;var m=e.data;
 alive=Date.now()+45000;
 if(m.t==="lang"){try{localStorage.setItem("lang",m.l==="uk"?"uk":"ru")}catch(x){}}
 if(m.t==="hello"){document.getElementById("w").style.display="none";F.style.display="block";F.contentWindow.postMessage({t:"init",token:get(),code:code,standalone:navigator.standalone===true||matchMedia("(display-mode: standalone)").matches},O);code="";if(bip)F.contentWindow.postMessage({t:"bip"},O)}
 if(m.t==="install"&&bip){bip.prompt();bip=null}
 if(m.t==="save"){try{m.token?localStorage.setItem(K,String(m.token).slice(0,200)):localStorage.removeItem(K)}catch(x){}history.replaceState(null,"",location.pathname)}
 if(m.t==="code"&&/^[\\w-]{8,64}$/.test(m.code||""))history.replaceState(null,"",location.pathname+"#"+m.code)});
setInterval(function(){if(document.hidden)return;if(Date.now()>alive){say("ПК не отвечает","Проверь, что компьютер включён и в сети. Подключусь сам");find()}},8000);
document.addEventListener("visibilitychange",function(){if(!document.hidden){alive=Math.max(alive,Date.now()+12000);find()}});
document.getElementById("t").textContent=tr("Ищу офис…");find()})()</script></body></html>`, { headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "content-security-policy": csp, "referrer-policy": "no-referrer", "x-content-type-options": "nosniff" } });
}
async function phoneRoute(env, path) {
  const [, , id, sub] = path.split("/");
  if (!PHONE_ID.test(id || "")) return html("Такой страницы нет.", 404);
  if (!sub) return phonePage(id);
  if (sub === "where") { const x = JSON.parse((await opt(env, `phone:${id}`)) || "null"); return json({ url: x ? x.url : "" }); }
  if (sub === "manifest.json") return new Response(JSON.stringify({ name: "ИИ-офис", short_name: "ИИ-офис", lang: "ru", start_url: `/p/${id}`, scope: `/p/${id}`,
    display: "standalone", background_color: "#0e0c15", theme_color: "#0e0c15", icons: [{ src: `/p/${id}/icon.png`, sizes: "192x192", type: "image/png" }] }),
    { headers: { "content-type": "application/manifest+json" } });
  if (sub === "icon.png") return new Response(Uint8Array.from(atob(PHONE_ICON), c => c.charCodeAt(0)), { headers: { "content-type": "image/png", "cache-control": "public, max-age=86400" } });
  return html("Такой страницы нет.", 404);
}

export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dailyDigest(env));
  },
  async fetch(request, env) {
    const url = new URL(request.url), path = url.pathname;
    if (path === "/api/notify/video" && request.method === "POST") return await notifyVideo(request, env);
    const body = request.method === "POST" ? await request.json().catch(() => ({})) : {};
    try {
      // программа: начать вход
      if (path === "/api/start" && request.method === "POST") {
        const m = String(body.machine || "").toUpperCase();
        if (b32dec(m).length < 10) return json({ ok: false, msg: "неверный код ПК" }, 400);
        const id = rid();
        await env.DB.prepare("INSERT INTO reqs(id, machine, pc, status, created) VALUES(?,?,?,'new',?)").bind(id, m, String(body.pc || "").slice(0, 80), now()).run();
        const bot = await opt(env, "bot_username");
        return json({ ok: true, req: id, url: bot ? `https://t.me/${bot}?start=${id}` : `${url.origin}/login?req=${id}`, bot: bot || "" });
      }
      // программа: имя бота для экрана активации
      if (path === "/api/info") return json({ ok: true, bot: (await opt(env, "bot_username")) || "", srv: SRV });
      // программа ждёт ключ по коду своего ПК (человек отправил код боту)
      if (path.startsWith("/api/bymachine/")) {
        const m = decodeURIComponent(path.slice(15)).toUpperCase();
        const r = await env.DB.prepare("SELECT status, key, msg FROM reqs WHERE machine=? ORDER BY created DESC, rowid DESC LIMIT 1").bind(m).first();
        if (r && r.status === "approved" && !(await keyAlive(env, r))) return json({ ok: true, status: "none" });
        return json(r ? { ok: true, status: r.status, key: r.status === "approved" ? r.key : "", msg: r.msg || "" } : { ok: true, status: "none" });
      }
      // программа: ждёт результат
      if (path.startsWith("/api/req/")) {
        const r = await env.DB.prepare("SELECT status, key, msg FROM reqs WHERE id=?").bind(path.slice(9)).first();
        if (r && r.status === "approved" && !(await keyAlive(env, r))) return json({ ok: true, status: "rejected", key: "", msg: "доступ отключён владельцем" });
        return json(r ? { ok: true, status: r.status, key: r.status === "approved" ? r.key : "", msg: r.msg || "" } : { ok: false, status: "unknown" });
      }
      // программа: ежедневная проверка
      if (path === "/api/check" && request.method === "POST") {
        const lic = await env.DB.prepare("SELECT * FROM licenses WHERE key=?").bind(String(body.key || "")).first();
        if (!lic) return json({ ok: true, known: false });          // ключ выдан вручную (офлайн) — сервер его не знает
        if (lic.revoked) return json({ ok: false, known: true, msg: "ключ отозван владельцем" });
        if (lic.machine !== String(body.machine || "").toUpperCase()) return json({ ok: false, known: true, msg: "ключ привязан к другому компьютеру" });
        await env.DB.prepare("UPDATE licenses SET last_check=? WHERE id=?").bind(now(), lic.id).run();
        const fresh = await env.DB.prepare("SELECT key FROM licenses WHERE machine=? AND revoked=0 AND id>? ORDER BY id DESC").bind(lic.machine, lic.id).first();
        if (!fresh && (await trialOver(env, lic))) return json({ ok: false, known: true, msg: "пробный период закончился" });
        return json({ ok: true, known: true, until: lic.until, ...(fresh ? { key: fresh.key } : {}) });      // владелец сменил срок: офис сам возьмёт новый ключ
      }
      // пробный период для новых компьютеров, сроки с ценами и форма продления: ключа у человека ещё или уже нет
      if (path === "/api/plans" || ((path === "/api/trial" || path === "/api/renew") && request.method === "POST"))
        return await trialApi(env, path, request, body, { tg, json, now, rid, issueLicense, known: seenPc, quiet: async () => (await opt(env, "notify")) === "off" });
      // обновления и новости — только для действующих ключей
      // уведомления цехов: привязка офиса к Telegram, отправка, нажатые кнопки, живая сводка
      if (path === "/api/phone/register" && request.method === "POST") {
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        return await phoneRegister(env, body);
      }
      if (path.startsWith("/p/")) return await phoneRoute(env, path);
      if (path.startsWith("/api/notify/") && request.method === "POST") {
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        await notifTables(env);
        const machine = String(body.machine || "");
        const link = await env.DB.prepare("SELECT * FROM notif WHERE machine=?").bind(machine).first();
        if (path === "/api/notify/link") {
          const token = rid();
          await env.DB.prepare("INSERT INTO notif_link(token, machine, expires) VALUES(?,?,?)").bind(token, machine, Date.now() + 30 * 60000).run();
          const bn = await botName(env);
          return json({ ok: true, url: `https://t.me/${bn}?start=n_${token}`, linked: !!link });
        }
        if (path === "/api/notify/status") return json({ ok: true, linked: !!link });
        if (!link) return json({ ok: false, linked: false, msg: "Telegram не подключён — нажми «Подключить Telegram» в настройках цеха" });
        if (path === "/api/notify/send") {
          const b0 = (Array.isArray(body.buttons) ? body.buttons : [])[0];
          const op = body.open && /^https:\/\/[a-z0-9.-]+\/[^\s"<>]*$/i.test(String(body.open.url || "")) ? body.open : null;      // «Открыть ИИ-офис»: вход с телефона одной кнопкой
          const markup = b0 ? await notifButtons(env, machine, link.chat, b0.wid, b0.iid)
            : op ? { inline_keyboard: [[{ text: String(op.text || "Открыть").slice(0, 40), url: String(op.url).slice(0, 500) }]] } : null;
          const r = await tg(env, "sendMessage", { chat_id: link.chat, text: String(body.text || "").slice(0, 4000), parse_mode: "HTML",
            disable_web_page_preview: true, ...(markup ? { reply_markup: markup } : {}) });
          return json({ ok: !!r.ok, message_id: r.result?.message_id, msg: r.ok ? "отправлено" : (r.description || "Telegram не принял сообщение") });
        }
        if (path === "/api/notify/poll") {
          const { results } = await env.DB.prepare("SELECT id, act, wid, iid, text FROM notif_act WHERE machine=? AND done=0 ORDER BY id").bind(machine).all();
          if (results.length) await env.DB.prepare(`UPDATE notif_act SET done=1 WHERE id IN (${results.map(() => "?").join(",")})`).bind(...results.map(x => x.id)).run();
          return json({ ok: true, actions: results });
        }
        if (path === "/api/notify/summary") {         // одно сообщение-сводка цехов, которое офис обновляет
          const text = String(body.text || "").slice(0, 4000);
          if (!text || text === link.status_text) return json({ ok: true, same: true });
          let ok = false;
          if (link.status_msg) {
            const r = await tg(env, "editMessageText", { chat_id: link.chat, message_id: link.status_msg, text, parse_mode: "HTML", disable_web_page_preview: true });
            ok = !!r.ok || /not modified/i.test(r.description || "");
          }
          if (!ok) {
            const r = await tg(env, "sendMessage", { chat_id: link.chat, text, parse_mode: "HTML", disable_web_page_preview: true, disable_notification: true });
            if (!r.ok) return json({ ok: false, msg: r.description || "Telegram не принял сообщение" });
            await env.DB.prepare("UPDATE notif SET status_msg=? WHERE machine=?").bind(r.result.message_id, machine).run();
            await tg(env, "pinChatMessage", { chat_id: link.chat, message_id: r.result.message_id, disable_notification: true });
          }
          await env.DB.prepare("UPDATE notif SET status_text=? WHERE machine=?").bind(text, machine).run();
          return json({ ok: true });
        }
        if (path === "/api/notify/delete") {        // старое уведомление по ролику — убрать, когда пришла новая версия
          const r = await tg(env, "deleteMessage", { chat_id: link.chat, message_id: Number(body.message_id) || 0 });
          return json({ ok: !!r.ok });
        }
        if (path === "/api/notify/unlink") {
          await env.DB.prepare("DELETE FROM notif WHERE machine=?").bind(machine).run();
          return json({ ok: true });
        }
        return json({ ok: false, msg: "not found" }, 404);
      }
      if (path.startsWith("/api/learn/") && request.method === "POST") {      // обучение ИИ: общая база приёмов
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        return await learnApi(env, path, body, { tg, json, now, quiet: async () => (await opt(env, "notify")) === "off" });
      }
      if (path.startsWith("/api/admin/") && request.method === "POST") {      // админ-панель владельца: право проверяет admin.js
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        return await adminApi(env, path, body, { tg, json, now, rid, opt, issueLicense, decide });
      }
      if (path === "/api/update/latest" && request.method === "POST") {
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        const lb = b32dec(String(body.key).replace(/^AIO-/, ""));
        await touch(env, body, (lb[13] << 8) | lb[14]);              // «в сети»: когда офис был на связи и сколько у него работы (только числа)
        const latest = (await releaseFor(env, body.machine)).meta;
        const { results: common } = await env.DB.prepare("SELECT id, at, text FROM news ORDER BY id DESC LIMIT 30").all();
        const results = [...(await personalNews(env, body.machine)), ...common].sort((a, b) => String(b.at).localeCompare(String(a.at)));
        // ключ(и) шифрования бандла — только действующим лицензиям (для ротации ключа; выставляется в KV REL/bundle_keys.json)
        const pk_keys = env.REL ? JSON.parse((await env.REL.get("bundle_keys.json")) || "[]") : [];
        return json({ ok: true, latest, news: results, pk_keys, force: await forceFor(env, body.machine, body.force) });
      }
      if (path === "/api/inbox" && request.method === "POST") {      // только личные сообщения: лёгкий запрос, пока открыто окно офиса
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        return json({ ok: true, dm: await personalNews(env, body.machine, body.read), force: await forceFor(env, body.machine, body.force) });
      }
      if (path === "/api/update/zip" && request.method === "POST") {
        if (!(await keyValid(env, body.key, body.machine))) return json({ ok: false, msg: "ключ не действует" }, 403);
        const file = (await releaseFor(env, body.machine)).file;
        const z = env.REL && file ? await env.REL.get(file, "arrayBuffer") : null;
        if (!z) return json({ ok: false, msg: "обновления нет" }, 404);
        return new Response(z, { headers: { "content-type": "application/zip" } });
      }
      if (path === "/api/news/add" && request.method === "POST" && url.searchParams.get("key") === env.SETUP_KEY) {
        const text = String(body.text || "").trim().slice(0, 3000);
        if (text) await env.DB.prepare("INSERT INTO news(at, text) VALUES(?,?)").bind(now(), text).run();
        return json({ ok: true });
      }
      if (path === "/login") {
        const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=?").bind(url.searchParams.get("req") || "").first();
        if (!req) return html("Ссылка устарела — нажми «Войти» в программе ещё раз.", 404);
        if (req.status === "pending") return loginPage(env, req, "Заявка у владельца — как только он одобрит, программа активируется сама.");
        if (req.status === "approved") return loginPage(env, req, "Готово — программа активирована, окно можно закрыть.");
        return loginPage(env, req);
      }
      if (path === "/auth/email/start" && request.method === "POST") {
        const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=? AND status IN ('new','verified')").bind(body.req || "").first();
        const email = String(body.email || "").trim().toLowerCase();
        if (!req || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return json({ ok: false, msg: "Проверь почту" });
        const code = String(100000 + (crypto.getRandomValues(new Uint32Array(1))[0] % 900000));
        await env.DB.prepare("INSERT OR REPLACE INTO codes(req, email, code, expires, tries) VALUES(?,?,?,?,0)").bind(req.id, email, code, Date.now() + 15 * 60000).run();
        await env.DB.prepare("UPDATE reqs SET contact=? WHERE id=?").bind(`${String(body.name || "").slice(0, 60)} | ${String(body.contact || "").slice(0, 80)}`, req.id).run();
        await sendMail(env, email, "Код для ИИ-офиса", `Твой код подтверждения: ${code}\n\nЕсли ты не регистрировался в ИИ-офисе — просто удали это письмо.`);
        return json({ ok: true, msg: "Код отправлен — проверь почту (и папку «Спам»)" });
      }
      if (path === "/auth/email/verify" && request.method === "POST") {
        const c = await env.DB.prepare("SELECT * FROM codes WHERE req=?").bind(body.req || "").first();
        if (!c || c.expires < Date.now() || c.tries >= 5) return json({ ok: false, msg: "Код устарел — запроси новый" });
        if (String(body.code || "").trim() !== c.code) {
          await env.DB.prepare("UPDATE codes SET tries=tries+1 WHERE req=?").bind(c.req).run();
          return json({ ok: false, msg: "Неверный код" });
        }
        await env.DB.prepare("DELETE FROM codes WHERE req=?").bind(c.req).run();
        const req = await env.DB.prepare("SELECT contact FROM reqs WHERE id=?").bind(c.req).first();
        return json({ ok: true, msg: await verified(env, c.req, c.email, (req?.contact || "").split(" | ")[0], false) });
      }
      if (path === "/auth/google") {
        const req = url.searchParams.get("req") || "";
        await env.DB.prepare("UPDATE reqs SET contact=? WHERE id=?").bind(`${(url.searchParams.get("name") || "").slice(0, 60)} | ${(url.searchParams.get("contact") || "").slice(0, 80)}`, req).run();
        const q = new URLSearchParams({ client_id: env.GOOGLE_ID, redirect_uri: `${url.origin}/auth/google/callback`, response_type: "code",
          scope: "openid email profile", state: req, prompt: "select_account" });
        return Response.redirect(`https://accounts.google.com/o/oauth2/v2/auth?${q}`, 302);
      }
      if (path === "/auth/google/callback") {
        const reqId = url.searchParams.get("state") || "";
        const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=?").bind(reqId).first();
        if (!req) return html("Ссылка устарела — нажми «Войти» в программе ещё раз.", 404);
        const t = await fetch("https://oauth2.googleapis.com/token", { method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ code: url.searchParams.get("code") || "", client_id: env.GOOGLE_ID, client_secret: env.GOOGLE_SECRET,
            redirect_uri: `${url.origin}/auth/google/callback`, grant_type: "authorization_code" }) }).then(r => r.json());
        if (!t.access_token) return loginPage(env, req, "Google не подтвердил вход — попробуй ещё раз или войди по почте.");
        const u = await fetch("https://openidconnect.googleapis.com/v1/userinfo", { headers: { authorization: `Bearer ${t.access_token}` } }).then(r => r.json());
        if (!u.email || !u.email_verified) return loginPage(env, req, "У этого Google-аккаунта не подтверждена почта.");
        const msg = await verified(env, reqId, u.email, (req.contact || "").split(" | ")[0] || u.name || "", true);
        return loginPage(env, { ...req, status: "x" }, msg);
      }
      // Telegram: всё управление — кнопками под чатом (и старые /команды тоже работают)
      if (path === `/tg/${env.SETUP_KEY}` && request.method === "POST") {
        const cq = body.callback_query, msg = body.message;
        const from = String((cq || msg)?.from?.id || "");
        const ut = String(msg?.text || "").trim();
        // ждём замечание после «🔁 Переделать» — следующее сообщение из этого чата уходит в цех
        if (msg && msg.text && !ut.startsWith("/")) {
          const w = await opt(env, `notif_wait:${msg.chat.id}`);
          if (w) {
            const x = JSON.parse(w);
            await opt(env, `notif_wait:${msg.chat.id}`, "");
            if (x.until > Date.now()) {
              await notifTables(env);
              const text = ut === "-" ? "" : ut.slice(0, 1500);
              await env.DB.prepare("INSERT INTO notif_act(machine, act, wid, iid, at, text) VALUES(?,?,?,?,?,?)").bind(x.machine, "redo", x.wid, x.iid, now(), text).run();
              if (x.msg) await tg(env, "editMessageReplyMarkup", { chat_id: msg.chat.id, message_id: x.msg, reply_markup: { inline_keyboard: [[{ text: "🔁 Отправлено на переделку", callback_data: "w:x:0" }]] } });
              await tg(env, "sendMessage", { chat_id: msg.chat.id, text: text ? `🔁 Отправил на переделку с замечанием:\n«${text}»\nОфис возьмётся в течение минуты.` : "🔁 Отправил на переделку. Офис возьмётся в течение минуты." });
              return json({ ok: true });
            }
          }
        }
        // уведомления цехов: привязка офиса по одноразовой ссылке и кнопки «Одобрить / Переделать»
        if (msg && ut.startsWith("/start n_")) {
          await notifTables(env);
          const l = await env.DB.prepare("SELECT * FROM notif_link WHERE token=?").bind(ut.slice(9).trim()).first();
          let reply;
          if (!l || l.expires < Date.now()) reply = "Ссылка устарела — нажми «Подключить Telegram» в настройках цеха ещё раз.";
          else {
            await env.DB.prepare("INSERT OR REPLACE INTO notif(machine, chat, status_msg, status_text, linked) VALUES(?,?,NULL,NULL,?)").bind(l.machine, String(msg.chat.id), now()).run();
            await env.DB.prepare("DELETE FROM notif_link WHERE token=?").bind(l.token).run();
            reply = "🔔 Готово! Сюда будут приходить уведомления цехов твоего ИИ-офиса: когда ролик ждёт твоей проверки — с кнопками «Одобрить» и «Переделать». Сводка цехов появится отдельным закреплённым сообщением и будет обновляться сама.";
          }
          await tg(env, "sendMessage", { chat_id: msg.chat.id, text: reply });
          return json({ ok: true });
        }
        if (cq && String(cq.data || "").startsWith("dm:")) { await readButton(env, tg, cq); return json({ ok: true }); }
        if (cq && String(cq.data || "").startsWith("w:")) {
          await notifTables(env);
          const [, a, id] = String(cq.data).split(":");
          const m = await env.DB.prepare("SELECT * FROM notif_msg WHERE id=?").bind(Number(id) || 0).first();
          const chat = String(cq.message?.chat?.id || "");
          let note;
          if (!m || m.chat !== chat) note = "Эта кнопка больше не действует";
          else if (a === "r") {
            await opt(env, `notif_wait:${chat}`, JSON.stringify({ machine: m.machine, wid: m.wid, iid: m.iid, msg: cq.message?.message_id, until: Date.now() + 30 * 60000 }));
            await env.DB.prepare("DELETE FROM notif_msg WHERE machine=? AND wid=? AND iid=?").bind(m.machine, m.wid, m.iid).run();
            note = "✏️ Напиши, что исправить";
            if (cq.message) await tg(env, "editMessageReplyMarkup", { chat_id: chat, message_id: cq.message.message_id, reply_markup: { inline_keyboard: [[{ text: "✏️ жду замечание…", callback_data: "w:x:0" }]] } });
            await tg(env, "sendMessage", { chat_id: chat, text: "✏️ Напиши одним сообщением, что исправить в ролике — цех переделает по твоим словам.\nБез замечаний — отправь «-»." });
          }
          else {
            const act = a === "a" ? "approve" : "redo";
            await env.DB.prepare("INSERT INTO notif_act(machine, act, wid, iid, at) VALUES(?,?,?,?,?)").bind(m.machine, act, m.wid, m.iid, now()).run();
            await env.DB.prepare("DELETE FROM notif_msg WHERE machine=? AND wid=? AND iid=?").bind(m.machine, m.wid, m.iid).run();
            note = act === "approve" ? "✅ Одобрено — офис продолжит в течение минуты" : "🔁 Отправлено на переделку — офис возьмётся в течение минуты";
            if (cq.message) await tg(env, "editMessageReplyMarkup", { chat_id: chat, message_id: cq.message.message_id, reply_markup: { inline_keyboard: [[{ text: note, callback_data: "w:x:0" }]] } });
          }
          await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: note.slice(0, 190) });
          return json({ ok: true });
        }
        // регистрация пользователя: программа открыла t.me/бот?start=<заявка> — Telegram сам подтверждает, кто это
        if (msg && ut.startsWith("/start ") && ut.length > 8) {
          const reqId = ut.slice(7).trim();
          const req = await env.DB.prepare("SELECT * FROM reqs WHERE id=?").bind(reqId).first();
          const fu = msg.from || {};
          const nm = [fu.first_name, fu.last_name].filter(Boolean).join(" ") + (fu.username ? ` (@${fu.username})` : "");
          let reply;
          if (!req) reply = "Ссылка устарела — нажми «Зарегистрироваться» в программе ещё раз.";
          else if (req.status === "approved") reply = "✅ Доступ уже выдан — программа активирована.";
          else if (req.status === "pending") reply = "⏳ Заявка уже у автора — как только он одобрит, программа активируется сама, а я напишу сюда.";
          else {
            await env.DB.prepare("UPDATE reqs SET contact=? WHERE id=?").bind(`${nm} | ${fu.username ? "@" + fu.username : "id " + fu.id}`, reqId).run();
            reply = await verified(env, reqId, `tg:${fu.id}`, nm, false);
            reply = reply.replace("Почта подтверждена. ", "Telegram подтверждён. ").replace(" (окно можно закрыть)", "");
          }
          await tg(env, "sendMessage", { chat_id: msg.chat.id, text: reply });
          return json({ ok: true });
        }
        const codeRe = /^[A-Z2-7]{4}-?[A-Z2-7]{4}-?[A-Z2-7]{4}-?[A-Z2-7]{4}$/;
        const asCode = ut.toUpperCase().replace(/\s+/g, "");
        if (msg && codeRe.test(asCode) && (from !== String(env.TG_ADMIN) || (await opt(env, "await")) !== "key")) {   // человек прислал код ПК из программы
          const code = asCode.replace(/-/g, "").match(/.{4}/g).join("-");
          const fu = msg.from || {};
          const nm = [fu.first_name, fu.last_name].filter(Boolean).join(" ") + (fu.username ? ` (@${fu.username})` : "");
          const last = await env.DB.prepare("SELECT * FROM reqs WHERE machine=? ORDER BY created DESC LIMIT 1").bind(code).first();
          let reply;
          if (last && last.status === "pending") reply = "⏳ Заявка на этот компьютер уже у автора — как только он одобрит, программа активируется сама, а я пришлю ключ сюда.";
          else {
            const id = rid();
            await env.DB.prepare("INSERT INTO reqs(id, machine, pc, contact, status, created) VALUES(?,?,?,?,'new',?)")
              .bind(id, code, "", `${nm} | ${fu.username ? "@" + fu.username : "id " + fu.id}`, now()).run();
            reply = (await verified(env, id, `tg:${fu.id}`, nm, false)).replace("Почта подтверждена. ", "✅ Код принят. ").replace(" (окно можно закрыть)", "");
          }
          await tg(env, "sendMessage", { chat_id: msg.chat.id, text: reply });
          return json({ ok: true });
        }
        if (from !== String(env.TG_ADMIN)) {               // обычный пользователь пишет боту
          if (msg) {
            const fu = msg.from || {};
            if (ut === "/start") await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "👋 Это бот ИИ-офиса.\n\nЧтобы получить доступ, открой программу — на экране активации будет «код ПК» (например ABCD-EFGH-IJKL-MNOP). Пришли его сюда одним сообщением.\n\nВопрос автору — просто напиши сюда." });
            else if (/^[A-Za-z0-9\- ]{12,24}$/.test(ut)) await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "Не похоже на код ПК. Он выглядит так: ABCD-EFGH-IJKL-MNOP (4 группы по 4 знака) — скопируй его кнопкой «Копировать» в программе." });
            else if (ut) {
              await tg(env, "sendMessage", { chat_id: env.TG_ADMIN, text: `💬 Сообщение от ${[fu.first_name, fu.last_name].filter(Boolean).join(" ")}${fu.username ? " @" + fu.username : ""} (id ${fu.id}):\n\n${ut.slice(0, 3000)}` });
              await tg(env, "sendMessage", { chat_id: msg.chat.id, text: "✉️ Передал автору — он ответит тебе в Telegram." });
            }
          }
          return json({ ok: true });
        }
        const chat = env.TG_ADMIN;
        const menu = async () => ({ keyboard: [[{ text: "📥 Заявки" }, { text: "🔑 Выдать ключ" }], [{ text: "📋 Ключи" }, { text: "⛔ Отозвать ключ" }],
          [{ text: "👤 Найти человека" }, { text: "📰 Новость всем" }], [{ text: "🎓 Уроки" }],
          [{ text: (await opt(env, "notify")) === "off" ? "🔕 Уведомления: выкл" : "🔔 Уведомления: вкл" }]], resize_keyboard: true, is_persistent: true });
        const say = async (text, extra = {}) => tg(env, "sendMessage", { chat_id: chat, text, ...extra });
        const DAYS = code => ({ inline_keyboard: [[{ text: "30 дней", callback_data: `mk:${code}:30` }, { text: "90 дней", callback_data: `mk:${code}:90` }],
          [{ text: "1 год", callback_data: `mk:${code}:365` }, { text: "Навсегда", callback_data: `mk:${code}:0` }], [{ text: "Отмена", callback_data: "cancel" }]] });
        const issueText = (k, code) => `✅ Ключ #${k.lid} для ПК ${code} · ${k.until ? "до " + k.until : "навсегда"}\n\n${k.key}\n\nОтправь его человеку — он вставит ключ на экране активации.`;
        if (cq && String(cq.data || "").startsWith("l:")) { await learnButton(env, tg, cq); return json({ ok: true }); }
        if (cq && String(cq.data || "").startsWith("ad:")) { await adminButton(env, tg, cq); return json({ ok: true }); }
        if (cq) {
          const d = String(cq.data || ""), [act, a1, a2] = d.split(":");
          let note = "", edit = null;
          if (act === "ok" || act === "no") {
            note = await decide(env, a1, act === "ok" ? a2 : null);
            edit = (cq.message?.text || "") + "\n\n" + note;
          } else if (act === "mk") {
            const k = await issueLicense(env, null, a1, Number(a2) || 0);
            await opt(env, "await", "");
            edit = issueText(k, a1); note = "Ключ выдан";
          } else if (act === "rv") {
            await env.DB.prepare("UPDATE licenses SET revoked=1 WHERE id=?").bind(Number(a1)).run();
            edit = `⛔ Ключ #${a1} отозван — программа у человека закроется при ближайшей проверке (до суток)`; note = "Отозван";
          } else if (act === "news") {
            const draft = await opt(env, "draft");
            if (draft) await env.DB.prepare("INSERT INTO news(at, text) VALUES(?,?)").bind(now(), draft).run();
            await opt(env, "draft", "");
            edit = "📰 Новость опубликована — пользователи увидят её в офисе в течение пары часов:\n\n" + (draft || ""); note = "Опубликовано";
          } else if (act === "cancel") {
            await opt(env, "await", ""); await opt(env, "draft", "");
            edit = "Отменено"; note = "Отменено";
          }
          await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: note.slice(0, 190) });
          if (cq.message && edit) await tg(env, "editMessageText", { chat_id: cq.message.chat.id, message_id: cq.message.message_id, text: edit.slice(0, 4000) });
          return json({ ok: true });
        }
        const t = String(msg?.text || "").trim();
        const waiting = await opt(env, "await");
        const listKeys = async (onlyActive) => (await env.DB.prepare(`SELECT l.id, l.machine, l.until, l.revoked, l.last_check, u.email, u.name FROM licenses l
          LEFT JOIN users u ON u.id=l.user_id ${onlyActive ? "WHERE l.revoked=0" : ""} ORDER BY l.id DESC LIMIT 20`).all()).results;
        // кнопки меню
        if (t === "📥 Заявки" || t.startsWith("/pending")) {
          await trialTables(env);
          const { results } = await env.DB.prepare("SELECT r.id, r.machine, r.contact, r.created, r.kind, r.plan, u.email FROM reqs r LEFT JOIN users u ON u.id=r.user_id WHERE r.status='pending' ORDER BY r.created DESC LIMIT 10").all();
          if (!results.length) await say("Заявок нет 👌", { reply_markup: await menu() });
          for (const r of results) await say(`${r.kind === "renew" ? `💳 Продление: ${termName(r.plan)}` : `🔑 ${r.email || "—"}`} · ${(r.contact || "").replace(" | ", " · ")}\n💻 ПК ${r.machine} · ${r.created}`, { reply_markup: KB(r.id) });
          return json({ ok: true });
        }
        if (t === "🎓 Уроки") { await learnMenu(env, tg, async text => say(text, { reply_markup: await menu() })); return json({ ok: true }); }
        if (t === "🔑 Выдать ключ") {
          await opt(env, "await", "key");
          await say("Пришли код ПК из программы (он на экране активации, например ABCD-EFGH-IJKL-MNOP):", { reply_markup: { inline_keyboard: [[{ text: "Отмена", callback_data: "cancel" }]] } });
          return json({ ok: true });
        }
        if (t === "📋 Ключи" || t.startsWith("/keys")) {
          const rows = await listKeys(false);
          await say(rows.map(r => `#${r.id} ${r.revoked ? "⛔" : "✅"} ${r.name || (r.email ? "" : "(выдан вручную)")}\n   ПК ${r.machine} · ${r.until || "навсегда"} · был в сети ${r.last_check || "—"}`).join("\n") || "Ключей пока нет", { reply_markup: await menu() });
          return json({ ok: true });
        }
        if (t === "⛔ Отозвать ключ") {
          const rows = await listKeys(true);
          if (!rows.length) await say("Действующих ключей нет", { reply_markup: await menu() });
          else await say("Какой ключ отозвать?", { reply_markup: { inline_keyboard: [...rows.slice(0, 15).map(r => [{ text: `⛔ #${r.id} ${r.name || r.email || r.machine}`.slice(0, 60), callback_data: `rv:${r.id}` }]),
            [{ text: "Отмена", callback_data: "cancel" }]] } });
          return json({ ok: true });
        }
        if (t === "👤 Найти человека") {
          await opt(env, "await", "user");
          await say("Пришли @username человека в Telegram (или его id):", { reply_markup: { inline_keyboard: [[{ text: "Отмена", callback_data: "cancel" }]] } });
          return json({ ok: true });
        }
        if (t === "📰 Новость всем") {
          await opt(env, "await", "news");
          await say("Напиши текст новости — её увидят все пользователи офиса:", { reply_markup: { inline_keyboard: [[{ text: "Отмена", callback_data: "cancel" }]] } });
          return json({ ok: true });
        }
        if (t.startsWith("🔔 Уведомления") || t.startsWith("🔕 Уведомления") || t.startsWith("/notify")) {
          const cur = (await opt(env, "notify")) === "off";
          const v = t.startsWith("/notify") ? ((t.split(/\s+/)[1] || "").toLowerCase() === "off" ? "off" : "on") : (cur ? "on" : "off");
          await opt(env, "notify", v);
          await say(v === "off" ? "🔕 Уведомления о новых заявках выключены — смотри их кнопкой «📥 Заявки»" : "🔔 Уведомления о новых заявках включены", { reply_markup: await menu() });
          return json({ ok: true });
        }
        // ответы на вопросы бота
        if (waiting === "key" && t && !t.startsWith("/")) {
          const code = t.toUpperCase().replace(/\s+/g, "");
          if (b32dec(code).length < 10) await say("Не похоже на код ПК. Он выглядит так: ABCD-EFGH-IJKL-MNOP. Пришли ещё раз:");
          else await say(`ПК ${code}. На какой срок выдать ключ?`, { reply_markup: DAYS(code) });
          return json({ ok: true });
        }
        if (waiting === "user" && t && !t.startsWith("/")) {
          await opt(env, "await", "");
          const q = t.trim().replace(/^@/, "");
          const u = /^\d+$/.test(q) ? await env.DB.prepare("SELECT * FROM users WHERE email=?").bind("tg:" + q).first()
            : await env.DB.prepare("SELECT * FROM users WHERE lower(name) LIKE ? OR email=? ORDER BY id DESC").bind(`%@${q.toLowerCase()})%`, q.toLowerCase()).first();
          if (!u) { await say("Такого нет", { reply_markup: await menu() }); return json({ ok: true }); }
          const { results } = await env.DB.prepare("SELECT id, machine, until, revoked, last_check FROM licenses WHERE user_id=?").bind(u.id).all();
          await say(`👤 ${u.name || ""} ${String(u.email).startsWith("tg:") ? "· Telegram id " + u.email.slice(3) : u.email}\nс ${u.created}\n\n` + (results.map(r => `#${r.id} ${r.revoked ? "⛔" : "✅"} ПК ${r.machine} · ${r.until || "навсегда"} · был ${r.last_check || "—"}`).join("\n") || "ключей нет"),
            { reply_markup: { inline_keyboard: results.filter(r => !r.revoked).map(r => [{ text: `⛔ Отозвать #${r.id}`, callback_data: `rv:${r.id}` }]) } });
          return json({ ok: true });
        }
        if (waiting === "news" && t && !t.startsWith("/")) {
          await opt(env, "await", ""); await opt(env, "draft", t.slice(0, 3000));
          await say(`Опубликовать для всех?\n\n${t.slice(0, 3000)}`, { reply_markup: { inline_keyboard: [[{ text: "📰 Опубликовать", callback_data: "news" }, { text: "Отмена", callback_data: "cancel" }]] } });
          return json({ ok: true });
        }
        // старые команды
        const arg = t.split(/\s+/).slice(1);
        if (t.startsWith("/key ")) {
          const code = (arg[0] || "").toUpperCase();
          if (b32dec(code).length < 10) await say("Нужен код ПК из программы: /key ABCD-EFGH-IJKL-MNOP 30");
          else await say(issueText(await issueLicense(env, null, code, Number(arg[1] || 0)), code), { reply_markup: await menu() });
          return json({ ok: true });
        }
        if (t.startsWith("/revoke")) {
          await env.DB.prepare("UPDATE licenses SET revoked=1 WHERE id=?").bind(Number(arg[0] || 0)).run();
          await say(`⛔ Ключ #${arg[0]} отозван`, { reply_markup: await menu() });
          return json({ ok: true });
        }
        if (t.startsWith("/first")) { await say(await firstPc(env, arg[0] || ""), { reply_markup: await menu() }); return json({ ok: true }); }
        if (t.startsWith("/digest ")) {
          await opt(env, "digest_text", t.slice(8).trim().slice(0, 3000));
          await opt(env, "digest_pending", 1);
          await say("🗓 Сводка сохранена — уйдёт подписчикам сегодня в 19:00 по Берлину", { reply_markup: await menu() });
          return json({ ok: true });
        }
        if (t.startsWith("/news ")) {
          await env.DB.prepare("INSERT INTO news(at, text) VALUES(?,?)").bind(now(), t.slice(6).trim().slice(0, 3000)).run();
          await say("📰 Новость опубликована", { reply_markup: await menu() });
          return json({ ok: true });
        }
        await say("ИИ-офис · управление ключами. Пользуйся кнопками внизу 👇", { reply_markup: await menu() });
        return json({ ok: true });
      }
      // настройка: схема базы и webhook бота
      if (path === "/setup" && url.searchParams.get("key") === env.SETUP_KEY) {
        const sql = ["CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE, name TEXT, google INTEGER DEFAULT 0, created TEXT)",
          "CREATE TABLE IF NOT EXISTS reqs (id TEXT PRIMARY KEY, user_id INTEGER, machine TEXT, pc TEXT, contact TEXT, status TEXT, created TEXT, license_id INTEGER, key TEXT, msg TEXT, tg_msg INTEGER)",
          "CREATE TABLE IF NOT EXISTS codes (req TEXT PRIMARY KEY, email TEXT, code TEXT, expires INTEGER, tries INTEGER DEFAULT 0)",
          "CREATE TABLE IF NOT EXISTS licenses (id INTEGER PRIMARY KEY, user_id INTEGER, machine TEXT, key TEXT, until TEXT, revoked INTEGER DEFAULT 0, created TEXT, last_check TEXT)",
          "CREATE TABLE IF NOT EXISTS opts (k TEXT PRIMARY KEY, v TEXT)",
          "CREATE TABLE IF NOT EXISTS news (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, text TEXT)"];
        for (const s of sql) await env.DB.prepare(s).run();
        const w = await tg(env, "setWebhook", { url: `${url.origin}/tg/${env.SETUP_KEY}`, allowed_updates: ["message", "callback_query"] });
        const me = await tg(env, "getMe", {});
        if (me?.result?.username) await opt(env, "bot_username", me.result.username);
        await tg(env, "sendMessage", { chat_id: env.TG_ADMIN, text: "🔑 Сервер лицензий ИИ-офиса подключён. Сюда будут приходить заявки. Кнопки управления — внизу 👇",
          reply_markup: { keyboard: [[{ text: "📥 Заявки" }, { text: "🔑 Выдать ключ" }], [{ text: "📋 Ключи" }, { text: "⛔ Отозвать ключ" }],
            [{ text: "👤 Найти человека" }, { text: "📰 Новость всем" }], [{ text: "🎓 Уроки" }], [{ text: "🔔 Уведомления: вкл" }]], resize_keyboard: true, is_persistent: true } });
        return json({ ok: true, webhook: w.ok, bot: me?.result?.username || "", google: !!env.GOOGLE_ID, mail: !!((env.RESEND_KEY || env.BREVO_KEY) && env.MAIL_FROM) });
      }
      if (path === "/") return html("ИИ-офис — сервер лицензий работает.");
      return json({ ok: false, msg: "not found" }, 404);
    } catch (e) {
      return json({ ok: false, msg: String(e.message || e) }, 500);
    }
  },
};
