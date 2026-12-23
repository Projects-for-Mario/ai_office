// Сервер лицензий переехал в другой аккаунт Cloudflare. На старом адресе остаётся этот переадресатор: офисы, которые ещё
// не обновились, и сохранённые ссылки на телефон работают как раньше. TO пусто — идёт перенос базы: минуту просим подождать.
export default {
  async fetch(request, env) {
    if (!env.TO) {
      return new Response(JSON.stringify({ ok: false, msg: "сервер переезжает, повтори через пару минут" }),
        { status: 503, headers: { "content-type": "application/json; charset=utf-8", "retry-after": "60", "cache-control": "no-store" } });
    }
    const u = new URL(request.url), body = request.method === "GET" || request.method === "HEAD" ? undefined : request.body;
    const r = await fetch(env.TO + u.pathname + u.search, { method: request.method, headers: request.headers, body, redirect: "manual" });
    return new Response(r.body, r);
  },
  async scheduled() {},        // расписание осталось от прежней версии, работает теперь новый сервер
};
