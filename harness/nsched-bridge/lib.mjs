// @ts-check
// Pure parts of the nsched-bridge plugin, unit-tested without a running DSH host.
import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { timingSafeEqual } from 'node:crypto'

export const INPUT_SCHEMA = 'nsched-tool-input/v1'
export const RESULT_SCHEMA = 'nsched-tool-result/v1'
const PENDING_MS = 30_000
export const TURN_FAILED = '（AI 助手这一轮没有完成，可能是模型返回出错。请重试，或换个说法。）'

/**
 * @typedef {{ name: string, description: string, parameters: Record<string, any> }} CatalogTool
 * @typedef {{ schema: string, status: 'ok' | 'error', items: any[], error?: { code: string, message: string }, trace_id: string }} ToolResult
 * @typedef {{ role: 'user' | 'assistant', text: string }} Message
 */

/** @param {string} path @returns {CatalogTool[]} */
export function loadCatalog(path) {
  const catalog = JSON.parse(readFileSync(path, 'utf8'))
  if (catalog.schema !== 'nsched-tool-catalog/v1') throw new Error(`unexpected catalog schema ${catalog.schema}`)
  return catalog.tools
}

/** @param {string} code @param {string} message @returns {ToolResult} */
export function errorResult(code, message) {
  return { schema: RESULT_SCHEMA, status: 'error', items: [], error: { code, message }, trace_id: '' }
}

/**
 * Forward one tool call to the business service (AC-18). Never throws: an
 * unreachable or failing service becomes a structured error the model can read.
 * @param {{ apiUrl: string, token: string, timeoutMs?: number, fetchImpl?: typeof fetch }} options
 */
export function makeForwarder({ apiUrl, token, timeoutMs = 20_000, fetchImpl = fetch }) {
  const base = apiUrl.replace(/\/+$/, '')
  /**
   * @param {string} name @param {string} sessionId @param {string} callId @param {unknown} input
   * @param {AbortSignal} [signal]
   * @returns {Promise<ToolResult>}
   */
  return async (name, sessionId, callId, input, signal) => {
    const timeout = AbortSignal.timeout(timeoutMs)
    try {
      const res = await fetchImpl(`${base}/api/internal/ai/tools/${encodeURIComponent(name)}`, {
        method: 'POST',
        headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
        body: JSON.stringify({ schema: INPUT_SCHEMA, session_id: sessionId, call_id: callId, input }),
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      })
      if (!res.ok) return errorResult('BRIDGE_UPSTREAM', `业务服务返回 HTTP ${res.status}，请稍后再试`)
      const body = /** @type {any} */ (await res.json())
      if (body?.schema !== RESULT_SCHEMA) return errorResult('BRIDGE_UPSTREAM', '业务服务返回的格式不对')
      return body
    } catch (err) {
      const reason = timeout.aborted ? '超时' : '无法连接'
      return errorResult('BRIDGE_UNREACHABLE', `业务服务${reason}，这次没有拿到结果，请稍后再试`)
    }
  }
}

/** Per-session context text, set by the business service with every prompt (AC-19). */
export class ContextCache {
  constructor() {
    /** @type {Map<string, string>} */
    this.bySession = new Map()
  }
  /** @param {string} sessionId @param {string} text */
  set(sessionId, text) {
    this.bySession.set(sessionId, text)
  }
  /** @param {string | undefined} sessionId */
  text(sessionId) {
    return (sessionId && this.bySession.get(sessionId)) || ''
  }
}

/**
 * The session a system-prompt assembly belongs to. The context callback gets the
 * turn's scope; the spike showed it carries the session.
 * @param {any} c
 * @returns {string | undefined}
 */
export function sessionOfScope(c) {
  const id = c?.scope?.session?.id ?? c?.session?.id ?? c?.scope?.id
  return typeof id === 'string' ? id : undefined
}

/** @param {any} message @returns {string} */
function textOf(message) {
  const content = message?.content
  if (typeof content === 'string') return content
  if (!Array.isArray(content)) return ''
  return content.filter((b) => b?.type === 'text' && typeof b.text === 'string').map((b) => b.text).join('')
}

/**
 * Conversation view from DSH session events: user and assistant text only.
 * ``pending`` marks a prompt queued after turn ``afterSeq`` started; until a later
 * turn starts (or 30 s pass, e.g. a deduplicated request id) the session counts
 * as busy.
 * @param {any[]} events
 * @param {{ at: number, afterSeq: number }} [pending]
 * @returns {{ busy: boolean, messages: Message[], lastStartSeq: number }}
 */
export function conversationOf(events, pending, now = Date.now()) {
  /** @type {Message[]} */
  const messages = []
  let lastStart = -1
  let lastEnd = -1
  for (const e of events) {
    const seq = typeof e?.seq === 'number' ? e.seq : -1
    if (e?.type === 'turn/start') lastStart = Math.max(lastStart, seq)
    else if (e?.type === 'turn/end') {
      lastEnd = Math.max(lastEnd, seq)
      // A turn that failed (e.g. a malformed model response) would otherwise just
      // stop with no answer; say so, so the head nurse knows to try again.
      if (e.data?.reason?.kind === 'error') messages.push({ role: 'assistant', text: TURN_FAILED })
    }
    else if (e?.type === 'user/message') {
      // DSH also records its own runtime-context snapshots as user messages; only
      // what was prompted through the control port has source kind "user".
      const message = e.data?.message ?? e.data
      const text = textOf(message).trim()
      if (text && message?.source?.kind === 'user') messages.push({ role: 'user', text })
    } else if (e?.type === 'assistant/message') {
      const text = textOf(e.data?.message ?? e.data).trim()
      if (text) messages.push({ role: 'assistant', text })
    }
  }
  const running = lastStart > lastEnd
  const waiting = pending !== undefined && lastStart <= pending.afterSeq && now - pending.at < PENDING_MS
  return { busy: running || waiting, messages, lastStartSeq: lastStart }
}

/** @param {string | undefined} header @param {string} token */
export function tokenMatches(header, token) {
  const given = Buffer.from((header ?? '').replace(/^Bearer\s+/i, '').trim())
  const expected = Buffer.from(token)
  return token.length > 0 && given.length === expected.length && timingSafeEqual(given, expected)
}

/**
 * Loopback control port for the business service (plan §8). Every request needs
 * the service token.
 * @param {{
 *   token: string,
 *   create: () => Promise<string>,
 *   prompt: (sessionId: string, requestId: string, text: string, context: string) => Promise<void>,
 *   conversation: (sessionId: string) => Promise<{ busy: boolean, messages: Message[] }>,
 *   health: () => unknown,
 * }} deps
 */
export function createControlServer(deps) {
  return createServer(async (req, res) => {
    /** @param {number} code @param {unknown} value */
    const send = (code, value) => {
      res.writeHead(code, { 'content-type': 'application/json; charset=utf-8' })
      res.end(JSON.stringify(value))
    }
    if (!tokenMatches(req.headers.authorization, deps.token)) return send(401, { error: 'unauthenticated' })
    try {
      let raw = ''
      for await (const chunk of req) raw += chunk
      const body = raw ? JSON.parse(raw) : {}
      const url = new URL(req.url ?? '/', 'http://localhost')
      const m = /^\/sessions\/([^/]+)\/(prompt|messages)$/.exec(url.pathname)
      if (req.method === 'GET' && url.pathname === '/health') return send(200, deps.health())
      if (req.method === 'POST' && url.pathname === '/sessions') return send(200, { sessionId: await deps.create() })
      if (m && req.method === 'POST' && m[2] === 'prompt') {
        const { requestId, text, context } = body
        if (typeof requestId !== 'string' || typeof text !== 'string' || typeof context !== 'string') {
          return send(400, { error: 'requestId, text and context are required strings' })
        }
        await deps.prompt(decodeURIComponent(m[1]), requestId, text, context)
        return send(200, { accepted: true })
      }
      if (m && req.method === 'GET' && m[2] === 'messages') return send(200, await deps.conversation(decodeURIComponent(m[1])))
      return send(404, { error: 'not found' })
    } catch (err) {
      return send(500, { error: String(/** @type {any} */ (err)?.message ?? err) })
    }
  })
}
