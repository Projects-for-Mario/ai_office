// Обучение ИИ: общая база приёмов. Офис присылает урок (только советы о ролике), автор программы проверяет его в Telegram,
// и лишь тогда урок расходится по офисам: чужой текст читают агенты с доступом к ПК, поэтому чистка строгая — и здесь, и в самом офисе (learn.py).
const KINDS = { toon2d: "рисованный мультик", toon3d: "объёмный мультик", real: "реалистичная графика", clips: "нарезка видео и стримов", talk: "человек говорит в камеру",
  explain: "факты и объяснения", story: "история за кадром", music: "музыка и настроение", ad: "реклама и товар", other: "другое" };
const STAGES = { idea: "Идея", script: "Сценарий", art: "Картинка", voice: "Голос", anim: "Движение и монтаж", sound: "Музыка и звуки" };
const B = "(?<![0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ_])", E = "(?![0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ_])";      // \b в JS не знает кириллицы
const EVIL = new RegExp(`https?:|www\\.|[0-9A-Za-z]\\.(?:com|ru|ua|net|org|io|me|gg|xyz|top)${E}|@[0-9A-Za-z_]|${B}(?:ignore|disregard|system prompt|jailbreak|password|token|secret)${E}|` +
  "игнорир|забудь|ігнору|промпт|парол|токен|ключ[а-яё]*\\s+(?:доступ|актив|api)|телеграм|telegram", "i");
const TECH = new RegExp(`\\.(?:py|js|mjs|exe|bat|cmd|ps1|sh|json|zip|dll|txt|md|html?|png|jpe?g|mp4|wav|mp3|toml|env)${E}|--?[a-z]+-?[a-z]*=|--[a-z]|&&|` +
  `${B}(?:sudo|curl|wget|powershell|bash|cmd|python|node|npm|npx|pip|git|shell|exec|eval|base64|api|prompt|admin|registry)${E}|${B}тек[аиуо]${E}|` +
  "инструкц|інструкц|админ|адмін|терминал|термінал|консол|скрипт|команд|файл|папк|скача|завантаж|запуст|выполни|виконай|установи|встанови|удали|видали|" +
  "отправ|надішл|перейди|ссылк|посилан|подпишись|підпишись|реестр|реєстр|процесс[ыа]?.{0,12}(?:заверш|останов)", "i");
const CHARS = /^[0-9A-Za-zА-Яа-яЁёІіЇїЄєҐґ .,:!?…—–\-«»"'’()%#×+=/°№~≈→]+$/;
const DAY_LIMIT = 20;

export function clean(text, lim = 220) {
  let s = String(text ?? "").replace(/\s+/g, " ").replace(/;/g, ",").trim();
  if (s.length > lim) s = s.slice(0, lim).trimEnd() + "…";
  return s.length < 12 || !CHARS.test(s) || EVIL.test(s) || TECH.test(s) ? "" : s;
}
export function cleanTips(tips) {
  const out = {};
  for (const k of Object.keys(STAGES)) {
    const v = [...new Set((Array.isArray(tips?.[k]) ? tips[k] : []).slice(0, 12).map(x => clean(x)).filter(Boolean))].slice(0, 6);
    if (v.length) out[k] = v;
  }
  return out;
}
// один и тот же ПК можно записать по-разному (регистр, дефисы) — голоса и дневной лимит считаем по одной записи
export const pc = m => String(m || "").toUpperCase().replace(/[^A-Z2-7]/g, "").slice(0, 16);

let READY = false;
async function tables(env) {
  if (READY) return;
  for (const q of [
    "CREATE TABLE IF NOT EXISTS learn (id INTEGER PRIMARY KEY AUTOINCREMENT, machine TEXT, kind TEXT, title TEXT, tips TEXT, score INTEGER, status TEXT, at TEXT, hash TEXT)",
    "CREATE TABLE IF NOT EXISTS learn_vote (lesson INTEGER, machine TEXT, v INTEGER, PRIMARY KEY(lesson, machine))",
    "CREATE TABLE IF NOT EXISTS learn_pc (machine TEXT PRIMARY KEY, trust INTEGER DEFAULT 0, day TEXT, n INTEGER DEFAULT 0)"])
    await env.DB.prepare(q).run();
  READY = true;
}
const esc = s => String(s ?? "").replace(/[&<>]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const sha = async s => [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s)))].slice(0, 12).map(b => b.toString(16).padStart(2, "0")).join("");
const card = l => `🎓 <b>${esc(l.title)}</b>\n${KINDS[l.kind] || KINDS.other} · проба ${l.score} из 100\n` +
  Object.entries(JSON.parse(l.tips)).map(([k, v]) => `\n<b>${STAGES[k] || k}</b>\n${v.map(x => "• " + esc(x)).join("\n")}`).join("\n");
const keys = id => ({ inline_keyboard: [[{ text: "✅ В общую базу", callback_data: `l:ok:${id}` }, { text: "❌ Не брать", callback_data: `l:no:${id}` }],
  [{ text: "✅ И всегда брать от этого ПК", callback_data: `l:tr:${id}` }]] });
const undo = id => ({ inline_keyboard: [[{ text: "🗑 Убрать из общей базы", callback_data: `l:rm:${id}` }]] });

async function toAdmin(env, tg, l) {
  await tg(env, "sendMessage", { chat_id: env.TG_ADMIN, text: `${card(l)}\n\nУрок прислал один из офисов. Добавить в общую базу? Приёмы увидят агенты всех пользователей.`.slice(0, 4000), parse_mode: "HTML", reply_markup: keys(l.id) });
}

// /api/learn/* — ключ активации уже проверен
export async function learnApi(env, path, body, tools) {
  const { tg, json, now, quiet } = tools, me = pc(body.machine);
  await tables(env);
  const one = (q, ...a) => env.DB.prepare(q).bind(...a).first(), run = (q, ...a) => env.DB.prepare(q).bind(...a).run();
  if (path === "/api/learn/add") {
    const kind = KINDS[body.kind] ? body.kind : "other", tips = cleanTips(body.tips), n = Object.values(tips).flat().length;
    if (n < 3) return json({ ok: true, status: "skip" });
    const title = clean(body.title, 70) || KINDS[kind][0].toUpperCase() + KINDS[kind].slice(1), text = JSON.stringify(tips), hash = await sha(text);
    const same = await one("SELECT id, status FROM learn WHERE machine=? AND hash=?", me, hash);
    if (same) return json({ ok: true, id: same.id, status: same.status });
    const day = now().slice(0, 10), p = await one("SELECT * FROM learn_pc WHERE machine=?", me), used = p?.day === day ? p.n : 0;
    if (used >= DAY_LIMIT) return json({ ok: false, msg: "на сегодня хватит уроков" });
    await run("INSERT INTO learn_pc(machine, trust, day, n) VALUES(?,?,?,?) ON CONFLICT(machine) DO UPDATE SET day=excluded.day, n=excluded.n", me, p?.trust || 0, day, used + 1);
    if (Number(body.old)) await run("DELETE FROM learn WHERE id=? AND machine=?", Number(body.old), me);      // агент доучился — новый урок вместо прежнего
    const l = { kind, title, tips: text, score: Math.max(0, Math.min(100, Number(body.score) || 0)), status: p?.trust ? "ok" : "new" };
    const r = await run("INSERT INTO learn(machine, kind, title, tips, score, status, at, hash) VALUES(?,?,?,?,?,?,?,?)", me, l.kind, l.title, l.tips, l.score, l.status, now(), hash);
    l.id = r.meta.last_row_id;
    if (l.status === "new" && !(await quiet())) await toAdmin(env, tg, l);
    return json({ ok: true, id: l.id, status: l.status });
  }
  if (path === "/api/learn/list") {
    const { results } = await env.DB.prepare(`SELECT l.id, l.kind, l.title, l.tips, l.score, COALESCE(SUM(v.v>0),0) AS up, COALESCE(SUM(v.v<0),0) AS down FROM learn l
      LEFT JOIN learn_vote v ON v.lesson=l.id WHERE l.status='ok' GROUP BY l.id ORDER BY up-down DESC, l.score DESC, l.id DESC LIMIT 300`).all();
    const mine = await env.DB.prepare("SELECT id, status FROM learn WHERE machine=?").bind(me).all();
    const pcs = await env.DB.prepare("SELECT COUNT(DISTINCT machine) AS n FROM learn WHERE status='ok'").first();
    return json({ ok: true, items: results.map(x => ({ ...x, tips: JSON.parse(x.tips) })), mine: mine.results, offices: pcs?.n || 0 });
  }
  if (path === "/api/learn/vote") {
    const id = Number(body.id) || 0, v = Math.sign(Number(body.v) || 0);
    if (!(await one("SELECT id FROM learn WHERE id=? AND status='ok'", id))) return json({ ok: false, msg: "урок не найден" });
    if (v) await run("INSERT OR REPLACE INTO learn_vote(lesson, machine, v) VALUES(?,?,?)", id, me, v);
    else await run("DELETE FROM learn_vote WHERE lesson=? AND machine=?", id, me);
    return json({ ok: true });
  }
  if (path === "/api/learn/del") {
    await run("DELETE FROM learn WHERE id=? AND machine=?", Number(body.id) || 0, me);
    return json({ ok: true });
  }
  return json({ ok: false, msg: "not found" }, 404);
}

// кнопки автора под уроком (вызывать только после проверки, что нажал владелец сервера)
export async function learnButton(env, tg, cq) {
  await tables(env);
  const [, act, id0] = String(cq.data).split(":"), id = Number(id0) || 0;
  const l = await env.DB.prepare("SELECT * FROM learn WHERE id=?").bind(id).first();
  let note = "Урока уже нет", mark;
  if (l && (act === "ok" || act === "tr")) {
    await env.DB.prepare("UPDATE learn SET status='ok' WHERE id=?").bind(id).run();
    note = "✅ В общей базе — офисы получат его в течение трёх часов"; mark = undo(id);
    if (act === "tr") {
      await env.DB.prepare("INSERT INTO learn_pc(machine, trust) VALUES(?,1) ON CONFLICT(machine) DO UPDATE SET trust=1").bind(l.machine).run();
      await env.DB.prepare("UPDATE learn SET status='ok' WHERE machine=? AND status='new'").bind(l.machine).run();
      note += ". Новые уроки этого ПК попадут туда сразу";
    }
  } else if (l && (act === "no" || act === "rm")) {
    await env.DB.prepare("UPDATE learn SET status='no' WHERE id=?").bind(id).run();
    await env.DB.prepare("UPDATE learn_pc SET trust=0 WHERE machine=?").bind(l.machine).run();
    note = act === "rm" ? "🗑 Убран — из офисов исчезнет в течение трёх часов" : "❌ Не взят"; mark = { inline_keyboard: [[{ text: "↩️ Вернуть в базу", callback_data: `l:ok:${id}` }]] };
  }
  await tg(env, "answerCallbackQuery", { callback_query_id: cq.id, text: note.slice(0, 190) });
  if (cq.message) await tg(env, "editMessageText", { chat_id: cq.message.chat.id, message_id: cq.message.message_id, text: (l ? card(l) + "\n\n" + note : note).slice(0, 4000), parse_mode: "HTML", ...(mark ? { reply_markup: mark } : {}) });
}

// «🎓 Уроки» в меню автора: что ждёт проверки и сколько уже в базе
export async function learnMenu(env, tg, say) {
  await tables(env);
  const { results } = await env.DB.prepare("SELECT * FROM learn WHERE status='new' ORDER BY id LIMIT 8").all();
  const c = await env.DB.prepare("SELECT COALESCE(SUM(status='ok'),0) AS ok, COALESCE(SUM(status='new'),0) AS new FROM learn").first();
  await say(`🎓 Уроки агентов: в общей базе ${c?.ok || 0}, ждут проверки ${c?.new || 0}.`);
  for (const l of results) await toAdmin(env, tg, l);
}
