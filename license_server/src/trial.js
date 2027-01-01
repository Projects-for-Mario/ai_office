// Пробный период для тех, кто ставит офис впервые, и заявки на продление из формы в самом офисе.
// Код открыт всем, поэтому «впервые» решает только сервер: у компьютера не было ни ключа, ни прошлого пробного периода, ни отметок в сети.
// Переустановка Windows меняет код ПК, но не отпечаток железа (hw), а с одного адреса за сутки включается лишь несколько пробных периодов.
import { pc } from "./learn.js";

const DAY = 86400000, IP_TRIAL = 5, IP_RENEW = 10, ALL_TRIAL = 100;      // в сутки; общий предел бережёт номера ключей (их 65 тысяч)
export const TERMS = [[30, "1 месяц"], [90, "3 месяца"], [365, "1 год"]];      // «навсегда» владелец решил не предлагать (01.01.2027)
const DEF = { on: true, days: 3, price: {}, pay: "" };      // цены владелец ставит в админ-панели; пока их нет, форма предлагает сроки без цен
const line = (s, n) => String(s ?? "").replace(/\s+/g, " ").trim().slice(0, n);
const esc = s => String(s ?? "").replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const today = () => new Date().toISOString().slice(0, 10);
const dmy = s => String(s || "").split("-").reverse().join(".");
export const termName = d => (TERMS.find(t => t[0] === Number(d)) || [0, Number(d) ? `${Number(d)} дн.` : "без срока"])[1];

let READY = false;
export async function trialTables(env) {
  if (READY) return;
  for (const q of ["CREATE TABLE IF NOT EXISTS trials (pc TEXT PRIMARY KEY, hw TEXT, at INTEGER, lid INTEGER)", "CREATE INDEX IF NOT EXISTS trials_hw ON trials(hw)",
    "CREATE TABLE IF NOT EXISTS hits (k TEXT, day TEXT, n INTEGER, PRIMARY KEY(k, day))"]) await env.DB.prepare(q).run();
  for (const c of ["kind TEXT", "plan INTEGER", "note TEXT"]) try { await env.DB.prepare(`ALTER TABLE reqs ADD COLUMN ${c}`).run(); } catch (e) {}      // столбец уже есть
  READY = true;
}

export async function plans(env) {
  let v = {};
  try { v = JSON.parse((await env.DB.prepare("SELECT v FROM opts WHERE k='plans'").first())?.v || "{}"); } catch (e) {}
  return { ...DEF, ...v };
}
export async function savePlans(env, b) {
  const days = Math.floor(Number(b.days)), price = {};
  if (!(days >= 1 && days <= 30)) return { ok: false, msg: "Пробный период бывает от 1 до 30 дней" };
  for (const [d] of TERMS) { const s = line(b.price?.[d], 24); if (s) price[d] = s; }
  await env.DB.prepare("INSERT OR REPLACE INTO opts(k, v) VALUES('plans', ?)").bind(JSON.stringify({ on: b.on !== false, days, price, pay: line(b.pay, 300) })).run();
  return { ok: true, msg: "Сохранено. Новые цены сразу видны в форме продления" };
}
// что видит человек в форме: если цены заданы, то только сроки с ценой
async function offer(env) {
  const p = await plans(env), all = TERMS.map(([days]) => ({ days, price: p.price[days] || "" })), paid = all.filter(t => t.price);
  return { terms: paid.length ? paid : all, pay: p.pay, trial: p.on ? p.days : 0 };
}

// Адрес хранится только отпечатком и только сутки.
async function hit(env, kind, who, max) {
  const h = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`${env.SETUP_KEY || ""}:${who}`)))].slice(0, 12).map(b => b.toString(16).padStart(2, "0")).join("");
  await env.DB.prepare("DELETE FROM hits WHERE day<?").bind(today()).run();
  const r = await env.DB.prepare("INSERT INTO hits(k, day, n) VALUES(?,?,1) ON CONFLICT(k, day) DO UPDATE SET n=n+1 RETURNING n").bind(`${kind}:${h}`, today()).first();
  return r.n <= max;
}
const ipOf = request => request.headers.get("cf-connecting-ip") || "-";
const licOf = async (env, id) => (await env.DB.prepare("SELECT * FROM licenses WHERE REPLACE(machine, '-', '')=? ORDER BY id DESC").bind(id).all()).results;

async function trial(env, request, body, D) {
  const id = pc(body.machine), P = await plans(env), no = (reason, msg) => D.json({ ok: false, reason, msg });
  if (id.length !== 16) return no("bad", "неверный код ПК");
  const machine = id.match(/.{4}/g).join("-"), was = await env.DB.prepare("SELECT * FROM trials WHERE pc=?").bind(id).first(), lics = await licOf(env, id);
  const USED = "Пробный период на этом компьютере уже был";
  if (was?.lid) {                              // офис переустановили, пока пробный период ещё идёт: возвращаем тот же ключ
    const l = lics.find(x => x.id === was.lid);
    return l && !l.revoked && l.until >= today() ? D.json({ ok: true, key: l.key, until: l.until, lid: l.id }) : no("used", USED);
  }
  if (lics.length || (await D.known(env, id))) return no("known", "На этом компьютере офис уже работал: пробный период только для новых");
  if (!P.on) return no("off", "Пробный период сейчас не выдаётся");
  const hw = /^[0-9a-f]{32}$/.test(String(body.hw || "")) ? body.hw : "";
  if (hw && (await env.DB.prepare("SELECT 1 AS x FROM trials WHERE hw=? AND pc<>?").bind(hw, id).first())) return no("used", USED);
  if (!was && !((await hit(env, "t", ipOf(request), IP_TRIAL)) && (await hit(env, "all", "trial", ALL_TRIAL)))) return no("limit", "Сегодня отсюда уже включили несколько пробных периодов. Попробуй завтра или отправь заявку");
  await env.DB.prepare("INSERT OR IGNORE INTO trials(pc, hw, at) VALUES(?,?,?)").bind(id, hw, Date.now()).run();
  const k = await D.issueLicense(env, null, machine, P.days);
  await env.DB.prepare("UPDATE trials SET lid=? WHERE pc=?").bind(k.lid, id).run();
  if (!(await D.quiet())) await D.tg(env, "sendMessage", { chat_id: env.TG_ADMIN, parse_mode: "HTML", disable_notification: true,
    text: `🆕 <b>Новый офис</b>\n💻 <code>${machine}</code> ${esc(line(body.pc, 60))}\nПробный период до ${dmy(k.until)}. Делать ничего не нужно.` });
  return D.json({ ok: true, key: k.key, until: k.until, lid: k.lid });
}

async function renew(env, request, body, D) {
  const id = pc(body.machine), no = msg => D.json({ ok: false, msg }), days = Number(body.days);
  if (id.length !== 16) return no("неверный код ПК");
  const name = line(body.name, 60).replace(/\|/g, "/"), contact = line(body.contact, 80).replace(/\|/g, "/"), note = line(body.note, 500), O = await offer(env);
  if (contact.length < 3) return no("Напиши, как с тобой связаться: Telegram, телефон или почта");
  const t = O.terms.find(x => x.days === days);
  if (body.days === null || body.days === undefined || !t) return no("Выбери срок");
  const lics = await licOf(env, id), cur = lics.find(l => !l.revoked);
  if (cur && !cur.until) return no("У этого офиса доступ без срока, продлевать не нужно");
  if (!(await hit(env, "r", ipOf(request), IP_RENEW))) return no("Слишком много заявок за сегодня. Попробуй завтра или напиши автору");
  const machine = lics[0]?.machine || id.match(/.{4}/g).join("-"), user = lics.find(l => l.user_id)?.user_id || null, who = `${name} | ${contact}`;
  const old = await env.DB.prepare("SELECT id FROM reqs WHERE REPLACE(machine, '-', '')=? AND status='pending' ORDER BY created DESC").bind(id).first(), rid = old?.id || D.rid();
  if (old) await env.DB.prepare("UPDATE reqs SET contact=?, plan=?, note=?, kind='renew' WHERE id=?").bind(who, days, note, rid).run();
  else await env.DB.prepare("INSERT INTO reqs(id, user_id, machine, pc, contact, status, created, kind, plan, note) VALUES(?,?,?,?,?,'pending',?,'renew',?,?)")
    .bind(rid, user, machine, line(body.pc, 60), who, D.now(), days, note).run();
  const tr = await env.DB.prepare("SELECT lid FROM trials WHERE pc=?").bind(id).first(), l = lics[0];
  const now = !l ? "ключа ещё не было" : l.revoked ? "доступ отключён" : `${tr?.lid === l.id ? "пробный период" : "доступ"} ${l.until < today() ? "закончился" : "до"} ${dmy(l.until)}`;
  const btn = (d, pre = "") => ({ text: `✅ ${pre}${termName(d)}`, callback_data: `ok:${rid}:${d}` }), rest = TERMS.map(x => x[0]).filter(d => d !== days);
  const r = (await D.quiet()) ? {} : await D.tg(env, "sendMessage", { chat_id: env.TG_ADMIN, parse_mode: "HTML", disable_web_page_preview: true,
    text: [`💳 <b>${old ? "Заявка на продление изменена" : "Заявка на продление"}</b>`, `👤 ${esc(name || "—")}`, `📞 ${esc(contact)}`, `🗓 Просит: <b>${termName(days)}</b>${t.price ? `, ${esc(t.price)}` : ""}`,
      `💻 ПК: <code>${esc(machine)}</code> ${esc(line(body.pc, 60))}`, `🔑 Сейчас: ${now}`, ...(note ? [`💬 ${esc(note)}`] : []), "", "Кнопка сразу открывает доступ, поэтому сначала договорись об оплате."].join("\n"),
    reply_markup: { inline_keyboard: [[btn(days, "Выдать: ")], rest.map(d => btn(d)), [{ text: "❌ Отклонить", callback_data: `no:${rid}` }]] } });
  if (r?.result?.message_id) await env.DB.prepare("UPDATE reqs SET tg_msg=? WHERE id=?").bind(r.result.message_id, rid).run();
  return D.json({ ok: true, msg: "Заявка отправлена автору" });
}

export async function trialApi(env, path, request, body, D) {
  await trialTables(env);
  return path === "/api/plans" ? D.json({ ok: true, ...(await offer(env)) }) : path === "/api/trial" ? await trial(env, request, body, D) : await renew(env, request, body, D);
}

// Оплатили раньше, чем закончился срок: оставшиеся дни не сгорают.
export async function leftDays(env, req) {
  if (req.kind !== "renew") return 0;
  const l = (await licOf(env, pc(req.machine))).find(x => !x.revoked && x.until);
  return l ? Math.max(0, Math.round((Date.parse(l.until) - Date.parse(today())) / DAY)) : 0;
}
// Часы на ПК можно перевести назад, поэтому конец пробного периода подтверждает сервер. Обычных ключей это не касается.
export async function trialOver(env, lic) {
  if (!lic.until || lic.until >= today()) return false;
  await trialTables(env);
  return !!(await env.DB.prepare("SELECT 1 AS x FROM trials WHERE lid=?").bind(lic.id).first());
}
