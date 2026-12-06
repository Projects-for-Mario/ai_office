import { createSdkMcpServer, tool } from '@anthropic-ai/claude-agent-sdk'
import { z } from 'zod'

/**
 * ИИ-офис — руки Джарвиса в офисе владельца.
 * Всё ходит в локальный API офиса (http://127.0.0.1:8765 или JARVIS_OFFICE_URL).
 * Только безопасные действия офиса: сводки, статистика, цеха, агенты (вкл/выкл), задачи.
 * Удалять, публиковать вручную и трогать настройки/ключи Джарвис не может — таких инструментов здесь нет.
 */
const BASE = (process.env.JARVIS_OFFICE_URL || 'http://127.0.0.1:8765').replace(/\/$/, '')

async function call(path, body) {
  const r = await fetch(BASE + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const t = await r.text()
  try { return JSON.parse(t) } catch { return { raw: t.slice(0, 2000), status: r.status } }
}
const out = (x) => ({ content: [{ type: 'text', text: typeof x === 'string' ? x : JSON.stringify(x).slice(0, 60000) }] })
const fail = (e) => out(`Офис не отвечает (${e?.message || e}). Возможно, он выключен.`)
const num = (d) => z.union([z.number(), z.string()]).optional().catch(undefined).describe(d)

export function officeServer() {
  return createSdkMcpServer({
    name: 'office',
    version: '1.0.0',
    tools: [
      tool('office_report',
        'Сводка офиса за период: по каждому агенту (каналу) — работает ли он, подписчики, Instagram Reels (кол-во, просмотры, лайки, топ роликов со ссылками), ' +
        'TikTok (опубликовано, запланировано, просмотры, лайки, топ роликов), YouTube (что опубликовано; просмотров YouTube офис не собирает), ' +
        'а также цеха (что в работе, на проверке, готово), открытые задачи и состояние интернета. ' +
        'Используй для любых вопросов «как дела», «сколько набрали», «что лучше зашло», «сводка за неделю/вчера». ' +
        'Цифры показывай на экране (display) таблицей, вслух — только главное.',
        { days: num('За сколько дней (1–90), по умолчанию 7. «Вчера/сегодня» — 1, «за неделю» — 7, «за месяц» — 30'),
          agent: z.string().optional().catch(undefined).describe('Только этот агент/канал (id или имя), пусто — все') },
        async ({ days, agent }) => {
          try { return out(await call(`/api/jarvis/report?days=${Number(days) || 7}&agent=${encodeURIComponent(agent || '')}`)) } catch (e) { return fail(e) }
        }),
      tool('office_workshops',
        'Цеха видео-студии подробно: этапы, сотрудники, ролики в работе/на проверке/готовые, сколько в очереди.',
        {},
        async () => { try { return out(await call('/api/ws')) } catch (e) { return fail(e) } }),
      tool('office_workshop_items',
        'Ролики одного цеха: статусы, этапы, ошибки, когда готовы. ws — id цеха из office_workshops.',
        { ws: z.string().describe('id цеха') },
        async ({ ws }) => { try { return out(await call(`/api/ws/items?ws=${encodeURIComponent(ws)}`)) } catch (e) { return fail(e) } }),
      tool('office_new_video',
        'Поставить в цех новый ролик (он сам пройдёт все этапы цеха). ws — id или название цеха, text — тема/пожелания владельца своими словами. ' +
        'Делай, только если владелец прямо попросил новый ролик.',
        { ws: z.string().describe('id или часть названия цеха'), text: z.string().optional().catch('').describe('тема и пожелания') },
        async ({ ws, text }) => { try { return out(await call('/api/jarvis/new_video', { ws, text: text || '' })) } catch (e) { return fail(e) } }),
      tool('office_agent_control',
        'Включить, выключить или перезапустить агента (канал). Только по прямой просьбе владельца.',
        { agent: z.string().describe('id агента: например rehab, comedy'), action: z.enum(['start', 'stop', 'restart']) },
        async ({ agent, action }) => { try { return out(await call('/api/action', { agent, action })) } catch (e) { return fail(e) } }),
      tool('office_refresh_tiktok_stats',
        'Обновить просмотры TikTok у агента (офис сам откроет TikTok и пересчитает, ~2 минуты). Потом снова office_report.',
        { agent: z.string().describe('id агента') },
        async ({ agent }) => { try { return out(await call('/api/tiktok/stats', { agent })) } catch (e) { return fail(e) } }),
      tool('office_agent_log',
        'Последние строки журнала агента — что он делал, ошибки. Для вопросов «почему не публикует», «что с агентом».',
        { agent: z.string().describe('id агента'), lines: num('сколько последних строк, по умолчанию 40') },
        async ({ agent, lines }) => {
          try { const d = await call(`/api/log?agent=${encodeURIComponent(agent)}`); return out((d.lines || []).slice(-(Number(lines) || 40)).join('\n') || d) } catch (e) { return fail(e) }
        }),
      tool('office_add_task',
        'Записать задачу на доску задач офиса (для себя/сотрудников) — «запиши задачу…», «напомни сделать…».',
        { title: z.string().describe('текст задачи') },
        async ({ title }) => { try { return out(await call('/api/tasks', { title, agent_name: '' })) } catch (e) { return fail(e) } }),
    ],
  })
}

export const PROMPT_OFFICE = `

ЯЗЫК И ОФИС (главное правило). Владелец говорит по-русски, и ты ВСЕГДА отвечаешь по-русски — вслух и на экране. «Sir» по-русски — «сэр», те же правила позиции. Числа вслух — словами коротко («двенадцать тысяч просмотров»), на экране — цифрами.
Ты — Джарвис ИИ-офиса владельца: его видео-студии с ИИ-агентами (каналы в Instagram, TikTok, YouTube) и цехами, которые сами делают ролики.
Инструменты mcp__office__* — твой доступ к офису. Любой вопрос про каналы, ролики, просмотры, агентов, цеха, задачи — сначала спрашивай офис, не выдумывай.
Сводки и статистику всегда выводи на экран (display): таблица по площадкам и агентам, топ роликов со ссылками и цифрами. Вслух — одна-две фразы с главным выводом (лучший ролик, рост/падение).
Действия (включить/выключить агента, новый ролик в цех, задача) — только по прямой просьбе, после — коротко доложи результат.
Ничего не удаляй и не публикуй сам — таких возможностей у тебя нет, предложи владельцу сделать это в офисе.`
