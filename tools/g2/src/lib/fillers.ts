/**
 * Filler speech.
 *
 * A tool call can take ten seconds, and silence that long reads as a crash. So
 * JARVIS says something the instant work starts — then goes quiet until he has
 * an answer. One acknowledgement, no progress chatter.
 *
 * The phrasing follows the character's actual grammar rather than generic
 * assistant-speak, which matters more than it sounds:
 *
 *   - Working lines are subjectless present participles: "Compiling.",
 *     "Cross-referencing." Not "I'm now checking" and never "let me".
 *   - There is no snap-to compliance formula. "Right away" and "At once" are
 *     not in his vocabulary; acknowledgement is deferential, not eager.
 *   - No filler words, no enthusiasm, no apology, no exclamation marks.
 *   - "Sir" fronted means urgency; final means routine. These are all routine,
 *     so it goes at the end, and only sometimes.
 */

/** Said as soon as the first tool fires, before any answer exists. */
const WORKING = [
  'Работаю, сэр.',
  'Смотрю.',
  'Собираю данные.',
  'Проверяю офис.',
  'Сверяю цифры.',
  'Минуту, сэр.',
  'Уже ищу.',
]

/** Acknowledging an order where no tool is involved. */
const ACKNOWLEDGE = [
  'Как скажете, сэр.',
  'Хорошо, сэр.',
  'Конечно.',
  'Понял.',
  'Будет сделано.',
  'Сейчас, сэр.',
]

/** Answering to his name, before the user has said what they want. */
const ATTENTION = [
  'Да, сэр?',
  'Сэр?',
  'Слушаю, сэр.',
  'На связи.',
  'Я здесь, сэр.',
]

/**
 * Avoids repeating the same phrase twice running, which is what makes canned
 * lines sound canned. Keeps one slot of history per pool.
 */
function makePicker(pool: string[]) {
  let last = -1
  return () => {
    if (pool.length < 2) return pool[0] ?? ''
    let i = last
    while (i === last) i = Math.floor(Math.random() * pool.length)
    last = i
    return pool[i]
  }
}

export const working = makePicker(WORKING)
export const acknowledge = makePicker(ACKNOWLEDGE)
export const attention = makePicker(ATTENTION)

/**
 * Naming the task is warmer than a generic acknowledgement and shows the
 * integration off on camera. Still participial, still under five words.
 *
 * MCP tool names are `mcp__<server>__<tool>`, and the two halves say different
 * things: the server is who is being asked, the tool is what is being asked
 * for. Matching one flat substring against the whole string gets both wrong —
 * `mcp__playwright__browser_click` announced a web search because "browse"
 * appeared earlier in the table than "browser", `Get-Report` looked like a code
 * repository, `Get-Events` like a calendar entry, and "highlight" like a lamp.
 *
 * So: split the name, match the halves separately, order the table so the
 * specific beats the general, and put word boundaries on the short words that
 * hide inside longer ones. Either half matching is enough — the server is the
 * better signal when a name gives one, but plenty of them don't.
 */
type Rule = {
  /** Matched against the server segment, if there is one. */
  server?: RegExp
  /** Matched against the tool segment, or the whole name for a built-in. */
  tool?: RegExp
  lines: string[]
}

const FOOTAGE = ['Собираю видео.', 'Монтирую.']

const BY_TOOL: Rule[] = [
  // ИИ-офис: свои инструменты офиса — первыми
  { server: /office/, tool: /report|stats|videos|summary/, lines: ['Поднимаю статистику.', 'Считаю просмотры.'] },
  { server: /office/, tool: /workshop|item/, lines: ['Смотрю цеха.', 'Проверяю цеха.'] },
  { server: /office/, tool: /agent/, lines: ['Связываюсь с агентом.', 'Даю команду агенту.'] },
  { server: /office/, lines: ['Обращаюсь к офису.', 'Проверяю офис.'] },
  { tool: /video|footage|\bclip\b|\breel\b|talking_head/, lines: FOOTAGE },
  { tool: /image|photo|thumbnail|render/, lines: ['Рисую.', 'Создаю картинку.'] },
  { server: /playwright|puppeteer|browserbase|chrome/, tool: /\bbrowser\b|navigate/, lines: ['Открываю браузер.', 'Перехожу.'] },
  { tool: /calendar|\bmeeting\b/, lines: ['Смотрю календарь.'] },
  { tool: /search|\bweb\b|\bfetch\b|crawl|research/, lines: ['Ищу.', 'Смотрю в интернете.'] },
]

const pickers = BY_TOOL.map((r) => ({ ...r, pick: makePicker(r.lines) }))

/**
 * `mcp__<server>__<tool>`, split on the first separator so tool names keep
 * their own underscores (`browser_click`, `text_to_speech`). A built-in like
 * WebSearch or Bash has no server half.
 *
 * The second form matters more than it looks: the bridge client prettifies
 * names for the HUD badge before handing them on, so what actually arrives
 * here is `higgsfield · generate image`. Parsing only the raw form meant every
 * rule below silently missed and every tool got the generic line.
 */
function split(toolName: string): { server: string; tool: string } {
  const raw = /^mcp__(.+?)__(.+)$/.exec(toolName)
  if (raw) return { server: raw[1].toLowerCase(), tool: raw[2].toLowerCase() }

  const pretty = toolName.split(' · ')
  if (pretty.length === 2) {
    return { server: pretty[0].toLowerCase(), tool: pretty[1].toLowerCase() }
  }

  return { server: '', tool: toolName.toLowerCase() }
}

/** A phrase suited to the tool that just fired. */
export function forTool(toolName: string): string {
  const { server, tool } = split(toolName)
  for (const r of pickers) {
    const hit =
      (r.server !== undefined && server !== '' && r.server.test(server)) ||
      (r.tool !== undefined && r.tool.test(tool))
    if (hit) return r.pick()
  }
  // Read, Bash, Grep and anything unrecognised: better a neutral line than a
  // confident wrong one.
  return working()
}
