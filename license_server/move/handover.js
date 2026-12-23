// Передача секретов на новый сервер. Cloudflare не показывает их даже владельцу, поэтому их читает сам сервер: эта версия
// живёт только на отдельном адресе предпросмотра (пользователи её не видят), отвечает до EXP и отдаёт секреты
// зашифрованными ключом PUB. Закрытая половина ключа есть только у запущенного переноса и пропадает вместе с ним.
const PUB = "__PUB__", EXP = __EXP__, PASS = "__PASS__", NAMES = __NAMES__;
export default {
  async fetch(request, env) {
    if (Date.now() > EXP || request.method !== "POST" || request.headers.get("x-move") !== PASS) return new Response("", { status: 404 });
    const key = await crypto.subtle.importKey("spki", Uint8Array.from(atob(PUB), c => c.charCodeAt(0)), { name: "RSA-OAEP", hash: "SHA-256" }, false, ["encrypt"]);
    const out = {};
    for (const n of NAMES) {
      const b = new Uint8Array(await crypto.subtle.encrypt({ name: "RSA-OAEP" }, key, new TextEncoder().encode(String(env[n] ?? ""))));
      out[n] = btoa(String.fromCharCode(...b));
    }
    return Response.json(out, { headers: { "cache-control": "no-store" } });
  },
};
