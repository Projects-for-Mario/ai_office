// Админ-панель владельца: заявки, кто в сети, статистика, выпуск обновлений. Код офиса у всех одинаковый, поэтому право проверяется здесь:
// компьютер получает его только после кнопки «Разрешить» в Telegram владельца, а каждый запрос несёт длинный секрет этого компьютера
// (на сервере лежит только его отпечаток). Ключ активации сам по себе права не даёт.
// О работе офисов хранятся одни числа: ни названий, ни текстов, ни файлов.
import { pc } from "./learn.js";
import { plans, savePlans, trialTables } from "./trial.js";

const ONLINE = 15 * 60000;                    // офис отмечается раз в 10 минут
const LINK_MS = 15 * 60000;
const STAT = ["v", "ws", "work", "queue", "wait", "day", "done", "fail", "ch", "ui"];
const WHY = ["pub", "noai", "login", "limit", "access", "mem", "tool", "quality", "nofile", "gone", "hung", "net", "start", "other"], WHY_ST = ["idea", "script", "art", "voice", "anim", "pub"];      // вид ошибки и этап: только слова из списка
const day = (t = Date.now()) => new Date(t).toLocaleDateString("sv-SE", { timeZone: "Europe/Berlin" });
const parse = (s, d) => { try { return JSON.parse(s) ?? d; } catch (e) { return d; } };
const ver = n => `1.${Math.floor(n / 100)}.${n % 100}`;
const esc = s => String(s ?? "").replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const line = (s, n) => String(s ?? "").trim().slice(0, n);
async function sha(t) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(String(t))))].map(b => b.toString(16).padStart(2, "0")).join("");
}

let READY = false;
async function tables(env) {
  if (READY) return;
  for (const q of [
    "CREATE TABLE IF NOT EXISTS opts (k TEXT PRIMARY KEY, v TEXT)",
    "CREATE TABLE IF NOT EXISTS seen (pc TEXT PRIMARY KEY, machine TEXT, at INTEGER, first INTEGER, lid INTEGER, key TEXT, stat TEXT)",
    "CREATE TABLE IF NOT EXISTS act_day (day TEXT, pc TEXT, secs INTEGER DEFAULT 0, done INTEGER DEFAULT 0, PRIMARY KEY(day, pc))",
    "CREATE TABLE IF NOT EXISTS people (pc TEXT PRIMARY KEY, note TEXT, tester INTEGER DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS dm (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, pc TEXT, text TEXT)",
    "CREATE TABLE IF NOT EXISTS adm_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, text TEXT)"])
    await env.DB.prepare(q).run();
  for (const c of ["got INTEGER", "seen INTEGER", "chat TEXT", "tg INTEGER", "tgr INTEGER"]) try { await env.DB.prepare(`ALTER TABLE dm ADD COLUMN ${c}`).run(); } catch (e) {}      // столбец уже есть
  await env.DB.prepare("CREATE INDEX IF NOT EXISTS dm_pc ON dm(pc)").run();
  READY = true;
}
const get = async (env, k, d = null) => parse((await env.DB.prepare("SELECT v FROM opts WHERE k=?").bind(k).first())?.v, d);
const put = (env, k, v) => env.DB.prepare("INSERT OR REPLACE INTO opts(k, v) VALUES(?,?)").bind(k, JSON.stringify(v)).run();
const drop = (env, k) => env.DB.prepare("DELETE FROM opts WHERE k=?").bind(k).run();
const rel = async (env, k) => (env.REL ? parse(await env.REL.get(k), {}) : {});

// ---------------------------------------------------------------- офис отметился (вместе с проверкой обновлений)
export function cleanStat(s) {
  const out = {};
  for (const k of STAT) { const n = Math.floor(Number(s?.[k])); if (Number.isFinite(n)) out[k] = Math.max(0, Math.min(999999, n)); }
  if (Array.isArray(s?.why)) out.why = s.why.slice(0, 5).filter(x => Array.isArray(x) && WHY.includes(x[0])).map(x => [x[0], WHY_ST.includes(x[1]) ? x[1] : "", Math.max(1, Math.min(999, Math.floor(Number(x[2])) || 1))]);
  return out;
}
export async function touch(env, body, lid) {
  try {
    await tables(env);
    const id = pc(body.machine), t = Date.now(), stat = cleanStat(body.stat);
    const was = await env.DB.prepare("SELECT at FROM seen WHERE pc=?").bind(id).first();
    const known = await env.DB.prepare("SELECT 1 AS x FROM licenses WHERE id=?").bind(lid).first();
    const secs = was && t - was.at < 25 * 60000 ? Math.max(0, Math.round((t - was.at) / 1000)) : 0;     // дольше — офис был выключен
    await env.DB.prepare("INSERT INTO seen(pc, machine, at, first, lid, key, stat) VALUES(?1,?2,?3,?3,?4,?5,?6) ON CONFLICT(pc) DO UPDATE SET machine=?2, at=?3, lid=?4, key=?5, stat=?6")
      .bind(id, String(body.machine).toUpperCase().slice(0, 24), t, lid, known ? null : String(body.key || "").slice(0, 300), JSON.stringify(stat)).run();
    await env.DB.prepare("INSERT INTO act_day(day, pc, secs, done) VALUES(?1,?2,?3,?4) ON CONFLICT(day, pc) DO UPDATE SET secs=secs+?3, done=MAX(done, ?4)")
      .bind(day(t), id, secs, stat.day || 0).run();
  } catch (e) {}                               // статистика не должна мешать обновлениям
}

// офис с этим кодом ПК уже выходил в сеть (например, с ключом, выданным вручную): для пробного периода он не новый
export async function seenPc(env, id) {
  await tables(env);
  return !!(await env.DB.prepare("SELECT 1 AS x FROM seen WHERE pc=?").bind(id).first());
}

// ---------------------------------------------------------------- какая версия кому положена
// Новая сборка сначала лежит как beta: её видят только компьютеры владельца и отмеченные им «первыми». Кнопка «Выпустить» отдаёт всем тот же самый файл.
async function early(env, id) {
  if (await get(env, `admin:${id}`)) return true;
  if ((await env.DB.prepare("SELECT tester FROM people WHERE pc=?").bind(id).first())?.tester) return true;
  // ключ, полученный с Telegram самого владельца: первую сборку с админ-панелью он должен получить ещё до того, как её откроет
  const { results } = await env.DB.prepare("SELECT l.machine FROM licenses l JOIN users u ON u.id=l.user_id WHERE u.email=? AND l.revoked=0").bind(`tg:${env.TG_ADMIN}`).all();
  return results.some(l => pc(l.machine) === id);
}
export async function releaseFor(env, machine) {
  const L = await rel(env, "latest.json");
  try {
    await tables(env);
    if (await early(env, pc(machine))) {
      const B = await rel(env, "beta.json");
      if (B.file && Number(B.version) > Number(L.version || 0)) return { meta: { version: B.version, date: B.date, notes: B.notes }, file: B.file };
    } else if (await get(env, "rel_paused", false)) return { meta: {}, file: "" };
  } catch (e) {}
  return { meta: L, file: "latest.zip" };
}
// Личные сообщения офиса. Раз офис их забрал, отмечаем «доставлено»; прочитанные он называет сам (это умеют офисы с 1.1.23).
export async function personalNews(env, machine, read) {
  try {
    await tables(env);
    const ids = (Array.isArray(read) ? read : []).slice(0, 20).map(x => Number(x) - 1000000).filter(x => Number.isInteger(x) && x > 0);
    for (const x of ids) await env.DB.prepare("UPDATE dm SET seen=?1, got=COALESCE(got, ?1) WHERE id=?2 AND pc=?3 AND seen IS NULL").bind(Date.now(), x, pc(machine)).run();
    const { results } = await env.DB.prepare("SELECT id + 1000000 AS id, at, text FROM dm WHERE pc=? ORDER BY id DESC LIMIT 10").bind(pc(machine)).all();
    if (results.length) await env.DB.prepare("UPDATE dm SET got=? WHERE pc=? AND got IS NULL AND id<=?").bind(Date.now(), pc(machine), results[0].id - 1000000).run();
    return results.map(x => ({ ...x, text: "✉️ Сообщение от автора офиса\n" + x.text }));
  } catch (e) { return []; }
}

// «Принудительное обновление»: офис получает номер команды вместе с письмами или проверкой обновлений и сам говорит, на каком он этапе.
const FORCE_V = 127, FORCE_ST = ["get", "wait", "done", "err"];      // с какой версии офис понимает команду
export async function forceFor(env, machine, rep) {
  try {
    await tables(env);
    const k = `force:${pc(machine)}`, f = await get(env, k);
    if (!f) return undefined;
    if (rep && rep.id === f.id && FORCE_ST.includes(rep.st) && rep.st !== f.st) { f.st = rep.st; f.t = Date.now(); await put(env, k, f); }
    return f.st === "done" || f.st === "err" ? undefined : f.id;
  } catch (e) { return undefined; }
}

// ---------------------------------------------------------------- подключение компьютера владельца
async function link(env, body, D) {
  const id = pc(body.machine), was = await get(env, `adreq:${id}`, {}), t = Date.now();
  if (String(body.admin || "").length < 32) return D.json({ ok: false, msg: "обнови офис" }, 400);
  if (was.st === "no" && t - was.at < 86400000) return D.json({ ok: false, msg: "Владелец отказал этому компьютеру. Повторить можно через сутки" });
  const n = was.day === day() ? was.n + 1 : 1;
  if (n > 5) return D.json({ ok: false, msg: "Слишком много попыток, попробуй завтра" });
  const code = String(1000 + (crypto.getRandomValues(new Uint32Array(1))[0] % 9000)), rid = String(crypto.getRandomValues(new Uint32Array(1))[0]);
  await put(env, `adreq:${id}`, { h: await sha(body.admin), code, rid, at: t, st: "wait", day: day(), n });
  const r = await D.tg(env, "sendMessage", { chat_id: env.TG_ADMIN, parse_mode: "HTML",
    text: `🛡 <b>Компьютер просит доступ к админ-панели</b>\n💻 ${esc(line(body.pc, 60))} <code>${esc(body.machine)}</code>\n\nКод на экране офиса: <b>${code}</b>\n\nРазрешай, только если сейчас сам открыл админ-панель и код совпадает.`,
    reply_markup: { inline_keyboard: [[{ text: "✅ Разрешить", callback_data: `ad:ok:${id}:${rid}` }, { text: "⛔ Нет", callback_data: `ad:no:${id}:${rid}` }]] } });
  return D.json({ ok: !!r?.ok, code, msg: r?.ok ? "Нажми «Разрешить» в Telegram" : "Не получилось написать тебе в Telegram, попробуй ещё раз" });
}
export async function adminButton(env, tg, cq) {               // вызывается только для сообщений самого владельца
  await tables(env);
  const [, act, id, rid] = String(cq.data).split(":"), q = await get(env, `adreq:${id}`, {});
  let note = "Запрос устарел, открой админ-панель ещё раз";
  if (q.rid === rid && q.st === "wait" && Date.now() - q.at < LINK_MS) {
    if (act === "ok") {
      await put(env, `admin:${id}`, { h: q.h, at: Date.now() });
      await drop(env, `adreq:${id}`);
      note = "✅ Админ-панель на этом компьютере открыта";
    } else { await put(env, `adreq:${id}`, { ...q, st: "no", at: Date.now() }); note = "⛔ Отказано"; }
    await log(env, `${act === "ok" ? "Админ-панель разрешена" : "Админ-панели отказано"}: ПК ${id}`);
  }
  await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: note });
  if (cq.message) await tg(env, "editMessageText", { chat_id: cq.message.chat.id, message_id: cq.message.message_id, text: `${cq.message.text || ""}\n\n${note}` });
}
// Кнопку «Прочитано» под письмами автора владелец попросил убрать (сам Telegram ботам о прочтении не сообщает). У писем, ушедших с ней, снимаем.
const noButton = (tg, chat, msg) => tg("editMessageReplyMarkup", { chat_id: chat, message_id: msg, reply_markup: { inline_keyboard: [] } });
export async function readButton(env, tg, cq) {
  await tg(env, "answerCallbackQuery", { callback_query_id: cq.id });
  if (cq.message) await noButton((m, b) => tg(env, m, b), cq.message.chat.id, cq.message.message_id);
}
async function dropButtons(env, tg) {
  const { results } = await env.DB.prepare("SELECT id, chat, tg FROM dm WHERE tgr=0 LIMIT 20").all();
  for (const m of results) {
    if (m.chat && m.tg) await noButton((k, b) => tg(env, k, b), m.chat, m.tg);
    await env.DB.prepare("UPDATE dm SET tgr=NULL WHERE id=? AND tgr=0").bind(m.id).run();
  }
}
// Telegram человека: у владельца — его чат с ботом, дальше — вход через бота, а у ключа, выданного вручную, — чат, куда офис шлёт уведомления цехов.
// Только личные чаты: у групп номер отрицательный.
function chatOf(env, id, isAdmin, email, links) {
  const c = isAdmin ? String(env.TG_ADMIN || "") : String(email || "").startsWith("tg:") ? email.slice(3) : links.find(x => pc(x.machine) === id)?.chat || "";
  return /^\d+$/.test(c) ? c : "";
}
const notifLinks = async env => { try { return (await env.DB.prepare("SELECT machine, chat FROM notif").all()).results; } catch (e) { return []; } };      // таблицы ещё нет

const log = (env, text) => env.DB.prepare("INSERT INTO adm_log(at, text) VALUES(?,?)").bind(new Date().toISOString().slice(0, 16), line(text, 300)).run();

// ---------------------------------------------------------------- всё для страницы
async function state(env) {
  await trialTables(env);
  const all = async (q, ...a) => (await env.DB.prepare(q).bind(...a).all()).results, t = Date.now(), from = day(t - 13 * 86400000), week = day(t - 6 * 86400000);
  const [lic, seen, ppl, acts, reqs, pend, news, logs, adm, dms] = await Promise.all([
    all("SELECT l.id, l.machine, l.until, l.revoked, l.created, l.last_check, u.email, u.name FROM licenses l LEFT JOIN users u ON u.id=l.user_id ORDER BY l.id"),
    all("SELECT pc, machine, at, first, stat FROM seen"), all("SELECT * FROM people"), all("SELECT * FROM act_day WHERE day>=?", from),
    all("SELECT machine, pc, contact FROM reqs WHERE status<>'new' ORDER BY created DESC LIMIT 2000"),
    all("SELECT r.id, r.machine, r.pc, r.contact, r.created, r.kind, r.plan, r.note, u.email, u.name FROM reqs r LEFT JOIN users u ON u.id=r.user_id WHERE r.status='pending' ORDER BY r.created DESC LIMIT 100"),
    all("SELECT id, at, text FROM news ORDER BY id DESC LIMIT 15"), all("SELECT at, text FROM adm_log ORDER BY id DESC LIMIT 60"),
    all("SELECT k, v FROM opts WHERE k LIKE 'admin:%'"), all("SELECT id, pc, at, text, got, seen, chat, tg, tgr FROM dm ORDER BY id DESC LIMIT 200")]);
  const P = new Map(), of = (id, machine) => P.get(id) || P.set(id, { pc: id, machine, secs7: 0, done7: 0, today: 0 }).get(id);
  for (const l of lic) {                       // у ПК может быть несколько ключей: показываем последний действующий
    const p = of(pc(l.machine), l.machine);
    if (p.lid && !p.revoked && l.revoked) continue;
    Object.assign(p, { lid: l.id, until: l.until || "", revoked: !!l.revoked, created: l.created, check: l.last_check || "", email: l.email || p.email || "", name: l.name || p.name || "" });
  }
  for (const x of await all("SELECT pc, lid FROM trials WHERE lid IS NOT NULL")) { const p = P.get(x.pc); if (p && p.lid === x.lid) p.trial = true; }
  for (const s of seen) Object.assign(of(s.pc, s.machine), { at: s.at, first: s.first, online: t - s.at < ONLINE, stat: parse(s.stat, {}) });
  for (const x of ppl) if (P.has(x.pc)) Object.assign(P.get(x.pc), { note: x.note || "", tester: !!x.tester });
  for (const r of reqs) { const p = P.get(pc(r.machine)); if (p) { p.host ||= r.pc || ""; p.contact ||= (r.contact || "").split(" | ")[1] || ""; p.name ||= (r.contact || "").split(" | ")[0]; } }
  for (const m of dms) { const p = P.get(m.pc); if (p && (p.dms ||= []).length < 5) p.dms.push({ id: m.id, tg: m.chat === null ? "old" : !m.chat ? "" : m.tg ? "ok" : "no", tgr: m.tgr, at: m.at, text: m.text, got: m.got || 0, seen: m.seen || 0 }); }
  const days = {};
  for (const a of acts) {
    const d = days[a.day] ||= { n: 0, done: 0 }; d.n++; d.done += a.done;
    const p = P.get(a.pc); if (!p) continue;
    if (a.day >= week) { p.secs7 += a.secs; p.done7 += a.done; }
    if (a.day === day(t)) { p.today = a.secs; p.doneToday = a.done; }
  }
  for (const a of adm) { const p = P.get(a.k.slice(6)); if (p) p.admin = true; }
  for (const f of await all("SELECT k, v FROM opts WHERE k LIKE 'force:%'")) { const p = P.get(f.k.slice(6)), v = parse(f.v, {}); if (p) p.force = { at: v.id, st: v.st, t: v.t || 0 }; }
  const links = await notifLinks(env);
  for (const p of P.values()) p.tg = !!chatOf(env, p.pc, p.admin, p.email, links);
  const [B, L] = [await rel(env, "beta.json"), await rel(env, "latest.json")], pub = await get(env, "rel_pub", null);
  const latest = pub && pub.version > Number(L.version || 0) ? pub : L;      // хранилище обновляет ответ до минуты, а запись о выпуске видна сразу
  return { ok: true, now: t, people: [...P.values()], pending: pend, days, news, log: logs, plans: await plans(env), admins: adm.map(a => ({ pc: a.k.slice(6), at: parse(a.v, {}).at })),
    release: { latest: { version: latest.version || 0, date: latest.date || "", notes: latest.notes || "" }, paused: !!(await get(env, "rel_paused", false)),
      beta: B.file && Number(B.version) > Number(latest.version || 0) ? { version: B.version, date: B.date, notes: B.notes || "" } : null },
    notify: (await env.DB.prepare("SELECT v FROM opts WHERE k='notify'").first())?.v !== "off" };
}

// бот: /first КОД-ПК — этот компьютер получает сборки первым (если ключ владельца выдан вручную и сервер его не узнал)
export async function firstPc(env, code) {
  await tables(env);
  const id = pc(code);
  if (id.length !== 16) return "Нужен код ПК: /first ABCD-EFGH-IJKL-MNOP";
  await env.DB.prepare("INSERT INTO people(pc, tester) VALUES(?1,1) ON CONFLICT(pc) DO UPDATE SET tester=1").bind(id).run();
  await log(env, `ПК ${id} получает обновления первым`);
  return "✅ Этот компьютер будет получать новые сборки первым";
}

async function publish(env, body) {
  const B = await rel(env, "beta.json"), L = await rel(env, "latest.json"), pub = await get(env, "rel_pub", {});
  const top = Math.max(Number(L.version || 0), Number(pub.version || 0));
  if (!B.file || Number(B.version) !== Number(body.version)) return { ok: false, msg: "Сборка сменилась, обнови страницу и посмотри ещё раз" };
  if (Number(B.version) <= top) return { ok: false, msg: "Эта версия уже выпущена" };
  const z = await env.REL.get(B.file, "arrayBuffer");
  if (!z || (B.size && z.byteLength !== B.size)) return { ok: false, msg: "Файл сборки на сервере не целый, выпускать нельзя. Нужна новая сборка" };
  const meta = { version: B.version, date: B.date, notes: B.notes || "" };
  await env.REL.put("latest.zip", z);          // сначала файл, потом номер: иначе офисы пришли бы за ещё не готовым
  await env.REL.put("latest.json", JSON.stringify(meta));
  await put(env, "rel_pub", meta);
  await put(env, "rel_paused", false);
  await log(env, `Обновление ${ver(B.version)} выпущено всем`);
  return { ok: true, msg: `Версия ${ver(B.version)} выпущена. Офисы поставят её сами в течение 10–15 минут` };
}

// ключ, который программа заберёт сама с экрана активации
async function handKey(env, D, machine, k, contact = "") {
  await env.DB.prepare("INSERT INTO reqs(id, machine, pc, contact, status, created, key, license_id) VALUES(?,?,'',?,'approved',?,?,?)")
    .bind(D.rid(), machine, contact, D.now(), k.key, k.lid).run();
}

export async function adminApi(env, path, body, D) {
  await tables(env);
  const op = path.slice(11), self = pc(body.machine);
  if (op === "link") return await link(env, body, D);
  const me = await get(env, `admin:${self}`);
  if (!me || String(body.admin || "").length < 32 || (await sha(body.admin)) !== me.h) {
    const q = await get(env, `adreq:${self}`, {}), mine = q.h && q.h === (await sha(body.admin || ""));
    return D.json({ ok: false, need: "link", link: !mine ? "" : q.st === "wait" && Date.now() - q.at > LINK_MS ? "" : q.st, code: mine && q.st === "wait" ? q.code : "", msg: "нет доступа" });
  }
  const say = (msg, ok = true, more = {}) => D.json({ ok, msg, ...more });
  if (op === "state") { await dropButtons(env, D.tg); return D.json(await state(env)); }
  if (op === "publish") return D.json(await publish(env, body));
  if (op === "pause") {
    await put(env, "rel_paused", !!body.on);
    await log(env, body.on ? "Раздача обновления остановлена" : "Раздача обновления включена");
    return say(body.on ? "Раздача остановлена: кто ещё не обновился, останется на своей версии" : "Раздача снова идёт");
  }
  if (op === "req") {
    const days = Number(body.days), no = body.no === true;
    if (!no && !(days >= 0 && days <= 3650)) return say("Непонятный срок", false);
    const note = await D.decide(env, String(body.id || ""), no ? null : days);
    await log(env, `Заявка: ${note}`);
    return say(note);
  }
  if (op === "issue") {
    const m = String(body.code || "").toUpperCase().replace(/\s+/g, ""), days = Math.max(0, Math.min(3650, Number(body.days) || 0));
    if (pc(m).length !== 16) return say("Это не код ПК. Он выглядит так: ABCD-EFGH-IJKL-MNOP", false);
    const code = pc(m).match(/.{4}/g).join("-"), k = await D.issueLicense(env, null, code, days);
    await handKey(env, D, code, k, `${line(body.name, 60)} | `);
    if (line(body.name, 80)) await env.DB.prepare("INSERT INTO people(pc, note) VALUES(?1,?2) ON CONFLICT(pc) DO UPDATE SET note=?2").bind(pc(m), line(body.name, 80)).run();
    await log(env, `Выдан ключ #${k.lid} для ПК ${code} ${k.until ? "до " + k.until : "навсегда"}`);
    return say("Ключ готов. Программа на том компьютере включится сама", true, { key: k.key });
  }
  if (op === "plans") {
    const r = await savePlans(env, body);
    if (r.ok) await log(env, `Пробный период и цены изменены: ${body.on === false ? "выключен" : `${Number(body.days)} дн.`}`);
    return D.json(r);
  }
  if (op === "news") {
    const text = line(body.text, 3000);
    if (!text) return say("Напиши текст", false);
    await env.DB.prepare("INSERT INTO news(at, text) VALUES(?,?)").bind(D.now(), text).run();
    await log(env, `Новость всем: ${text}`);
    return say("Новость отправлена, офисы покажут её в течение 10 минут");
  }
  if (op === "news_del") {
    await env.DB.prepare("DELETE FROM news WHERE id=?").bind(Number(body.id) || 0).run();
    await log(env, "Новость убрана");
    return say("Новость убрана");
  }
  if (op === "notify") { await D.opt(env, "notify", body.on ? "on" : "off"); return say(body.on ? "Заявки снова приходят в Telegram" : "Заявки видны только здесь и в боте по кнопке"); }
  if (op === "admin_del") {
    const id = pc(body.pc);
    if (id === self) return say("Это компьютер, за которым ты сидишь", false);
    await drop(env, `admin:${id}`);
    await log(env, `Доступ к админ-панели снят: ПК ${id}`);
    return say("Доступ снят");
  }

  // ---- действия с человеком
  const id = pc(body.pc), { results } = await env.DB.prepare("SELECT l.*, u.email, u.name FROM licenses l LEFT JOIN users u ON u.id=l.user_id ORDER BY l.id DESC").all();
  const lics = results.filter(l => pc(l.machine) === id), seen = await env.DB.prepare("SELECT * FROM seen WHERE pc=?").bind(id).first();
  if (!["revoke", "restore", "extend", "note", "tester", "dm", "dm_del", "force"].includes(op)) return D.json({ ok: false, msg: "not found" }, 404);
  if (!lics.length && !seen) return say("Такого компьютера нет", false);
  const machine = lics[0]?.machine || seen.machine, who = lics[0]?.name || id;
  if (op === "note") {
    await env.DB.prepare("INSERT INTO people(pc, note) VALUES(?1,?2) ON CONFLICT(pc) DO UPDATE SET note=?2").bind(id, line(body.text, 80)).run();
    return say("Записал");
  }
  if (op === "tester") {
    await env.DB.prepare("INSERT INTO people(pc, tester) VALUES(?1,?2) ON CONFLICT(pc) DO UPDATE SET tester=?2").bind(id, body.on ? 1 : 0).run();
    await log(env, `${who}: ${body.on ? "получает обновления первым" : "получает обновления вместе со всеми"}`);
    return say(body.on ? "Теперь получает обновления вместе с тобой, до общего выпуска" : "Теперь получает обновления вместе со всеми");
  }
  if (op === "force") {
    const k = `force:${id}`, f = await get(env, k);
    if (body.on === false) {
      if (f && f.st !== "sent") return say("Офис уже получил команду, отменить нельзя", false);
      await drop(env, k); await log(env, `Принудительное обновление отменено: ${who}`);
      return say("Отменено");
    }
    if (lics.length && lics.every(l => l.revoked)) return say("Доступ у офиса отключён, обновить его нельзя", false);
    if (!((parse(seen?.stat, {}).v || 0) >= FORCE_V)) return say("Этот офис ещё не понимает такую команду: она работает с версии 1.1.27", false);
    if (f && !["done", "err"].includes(f.st) && Date.now() - f.id < 86400000) return say("Команда уже отправлена, жду офис", false);
    await put(env, k, { id: Date.now(), st: "sent" });
    await log(env, `Принудительное обновление: ${who}`);
    return say(Date.now() - seen.at < ONLINE ? "Команда отправлена. Офис получит её за минуту, если его окно открыто, иначе в течение 10 минут" : "Офис сейчас выключен, обновится, когда включится");
  }
  if (op === "dm") {
    const text = line(body.text, 2000);
    if (!text) return say("Напиши текст", false);
    const chat = chatOf(env, id, !!(await get(env, `admin:${id}`)), lics.find(l => l.email)?.email, await notifLinks(env));
    const mid = (await env.DB.prepare("INSERT INTO dm(at, pc, text, chat, tg) VALUES(?,?,?,?,0)").bind(D.now(), id, text, chat).run()).meta.last_row_id;
    const r = chat ? await D.tg(env, "sendMessage", { chat_id: chat, text: `✉️ Сообщение от автора ИИ-офиса:\n\n${text}` }) : null;
    if (r?.ok) await env.DB.prepare("UPDATE dm SET tg=? WHERE id=?").bind(r.result?.message_id || 0, mid).run();
    await log(env, `Сообщение для ${who}`);
    const on = seen && Date.now() - seen.at < ONLINE, tgm = r?.ok ? "В Telegram доставлено. " : chat ? (r?.error_code === 403 ? "В Telegram не дошло: человек закрыл чат с ботом. " : "В Telegram не дошло. ") : "Telegram у этого офиса не привязан. ";
    if (lics.length && lics.every(l => l.revoked)) return say(tgm + "Доступ у офиса отключён: сообщение он получит, только если вернуть доступ");
    return say(tgm + (!on ? "Офис сейчас выключен, получит сообщение, когда включится" : parse(seen.stat, {}).v >= 123 ? "Офис получит сообщение за минуту-две, если его окно открыто, иначе в течение 10 минут" : "Офис получит сообщение в течение 10 минут"));
  }
  if (op === "dm_del") {
    const m = await env.DB.prepare("SELECT * FROM dm WHERE id=? AND pc=?").bind(Number(body.id) || 0, id).first();
    if (!m) return say("Этого сообщения уже нет");
    const r = m.chat && m.tg ? await D.tg(env, "deleteMessage", { chat_id: m.chat, message_id: m.tg }) : null;      // бот может удалить своё сообщение в течение двух суток
    await env.DB.prepare("DELETE FROM dm WHERE id=?").bind(m.id).run();
    await log(env, `Сообщение для ${who} удалено`);
    if (m.chat === null) return say("Удалено из офиса. Если оно успело прийти в Telegram, там останется: это письмо отправлено до обновления");
    return say(!r ? "Удалено. Из офиса пропадёт при следующей связи" : r.ok ? "Удалено, и в Telegram тоже" : "Удалено из офиса, а в Telegram осталось: бот может удалять только за последние двое суток");
  }
  if (op === "revoke") {
    if (id === self || (await get(env, `admin:${id}`))) return say("Это компьютер владельца, его отключить нельзя", false);
    for (const l of lics) await env.DB.prepare("UPDATE licenses SET revoked=1 WHERE id=?").bind(l.id).run();
    if (!lics.length && seen.key)              // ключ выдавали вручную, в базе его ещё нет
      await env.DB.prepare("INSERT OR IGNORE INTO licenses(id, machine, key, until, revoked, created) VALUES(?,?,?,'',1,?)").bind(seen.lid, machine, seen.key, D.now()).run();
    await log(env, `Доступ отключён: ${who}`);
    return say("Доступ отключён. Офис у человека закроется в течение 12 часов");
  }
  if (op === "restore") {
    const l = lics[0];
    if (!l) return say("Доступ и так открыт");
    if (l.until && l.until < day()) return say("Срок ключа закончился, выбери новый срок", false);
    await env.DB.prepare("UPDATE licenses SET revoked=0 WHERE id=?").bind(l.id).run();
    await handKey(env, D, machine, { key: l.key, lid: l.id });
    await log(env, `Доступ возвращён: ${who}`);
    return say("Доступ возвращён, офис включится сам");
  }
  // extend: срок зашит в самом ключе, поэтому выпускаем новый, а офис забирает его сам
  const days = Number(body.days);
  if (!(days >= 0 && days <= 3650)) return say("Непонятный срок", false);
  const k = await D.issueLicense(env, lics[0]?.user_id || null, machine, days);
  await handKey(env, D, machine, k);
  await log(env, `Новый срок для ${who}: ${k.until ? "до " + k.until : "навсегда"}`);
  return say(`Доступ ${k.until ? "до " + k.until.split("-").reverse().join(".") : "без срока"}`);
}
