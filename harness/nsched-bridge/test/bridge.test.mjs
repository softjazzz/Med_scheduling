// @ts-check
// Unit tests for nsched-bridge (S05 AC-17 .. AC-19). No model, no DSH host:
// the plugin is applied to a fake context that records what it registers.
import assert from 'node:assert/strict'
import { readdirSync, readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  ContextCache,
  TURN_FAILED,
  conversationOf,
  createControlServer,
  makeForwarder,
  sessionOfScope,
  tokenMatches,
} from '../lib.mjs'

const here = fileURLToPath(new URL('..', import.meta.url))
const catalogPath = fileURLToPath(new URL('../../tool-catalog.json', import.meta.url))
const catalog = JSON.parse(readFileSync(catalogPath, 'utf8'))
const EXPECTED_TOOLS = [
  'proposal_status',
  'propose_rule_change',
  'rule_draft_compile',
  'rule_search',
  'staff_lookup',
  'ward_profile_get',
]

/** Start a throwaway HTTP server; returns its base URL and the requests it saw. */
async function upstream(/** @type {(req: any, body: any, res: any) => void} */ handler) {
  /** @type {any[]} */
  const seen = []
  const server = createServer(async (req, res) => {
    let raw = ''
    for await (const c of req) raw += c
    const body = raw ? JSON.parse(raw) : null
    seen.push({ url: req.url, auth: req.headers.authorization, body })
    handler(req, body, res)
  })
  await new Promise((r) => server.listen(0, '127.0.0.1', () => r(undefined)))
  const port = /** @type {any} */ (server.address()).port
  return { url: `http://127.0.0.1:${port}`, seen, close: () => server.close() }
}

test('tool calls are forwarded with the session and call id, results unchanged (AC-18)', async () => {
  const result = { schema: 'nsched-tool-result/v1', status: 'ok', items: [{ a: 1 }], trace_id: 't1' }
  const up = await upstream((_req, _body, res) => {
    res.writeHead(200, { 'content-type': 'application/json' })
    res.end(JSON.stringify(result))
  })
  try {
    const forward = makeForwarder({ apiUrl: up.url + '/', token: 'tok' })
    assert.deepEqual(await forward('rule_search', 'sess-1', 'call-9', { query: 'x' }), result)
    assert.equal(up.seen[0].url, '/api/internal/ai/tools/rule_search')
    assert.equal(up.seen[0].auth, 'Bearer tok')
    assert.deepEqual(up.seen[0].body, {
      schema: 'nsched-tool-input/v1',
      session_id: 'sess-1',
      call_id: 'call-9',
      input: { query: 'x' },
    })
  } finally {
    up.close()
  }
})

test('an unreachable, failing or slow service gives a structured error, not a hang (AC-18)', async () => {
  const dead = makeForwarder({ apiUrl: 'http://127.0.0.1:9', token: 'tok' })
  const r1 = await dead('rule_search', 's', 'c', {})
  assert.equal(r1.status, 'error')
  assert.equal(r1.error?.code, 'BRIDGE_UNREACHABLE')

  const failing = await upstream((_req, _body, res) => {
    res.writeHead(500)
    res.end('boom')
  })
  const slow = await upstream(() => {}) // never answers
  try {
    const r2 = await makeForwarder({ apiUrl: failing.url, token: 'tok' })('rule_search', 's', 'c', {})
    assert.equal(r2.error?.code, 'BRIDGE_UPSTREAM')
    const started = Date.now()
    const r3 = await makeForwarder({ apiUrl: slow.url, token: 'tok', timeoutMs: 200 })('x', 's', 'c', {})
    assert.equal(r3.error?.code, 'BRIDGE_UNREACHABLE')
    assert.ok(Date.now() - started < 5000)
  } finally {
    failing.close()
    slow.close()
  }
})

test('injected status is per session (AC-19)', () => {
  const cache = new ContextCache()
  cache.set('a', 'A-STATUS')
  cache.set('b', 'B-STATUS')
  assert.equal(cache.text(sessionOfScope({ scope: { session: { id: 'a' } } })), 'A-STATUS')
  assert.equal(cache.text(sessionOfScope({ scope: { session: { id: 'b' } } })), 'B-STATUS')
  assert.equal(cache.text(sessionOfScope({ scope: {} })), '')
  cache.set('a', 'A-NEWER')
  assert.equal(cache.text('a'), 'A-NEWER')
})

test('conversation keeps user and assistant text and reports a running turn', () => {
  // Shapes as recorded by DSH 0.2.0-rc.2: user messages carry content directly,
  // assistant messages inside `message`.
  const msg = (/** @type {string} */ role, /** @type {any} */ content) => ({ message: { role, content } })
  const user = (/** @type {string} */ text, kind = 'user') => ({
    role: 'user',
    content: [{ type: 'text', text }],
    source: { kind, rpcId: 'r1' },
  })
  const events = [
    { type: 'turn/start', seq: 1 },
    { type: 'user/message', seq: 2, data: user('S005 不上夜班') },
    { type: 'user/message', seq: 2.5, data: user('Current runtime context. ...', 'runtime-context') },
    { type: 'assistant/message', seq: 3, data: msg('assistant', [{ type: 'tool_use', id: 'x' }]) },
    { type: 'tool/result', seq: 4, data: {} },
    { type: 'assistant/message', seq: 5, data: msg('assistant', [{ type: 'text', text: '好的' }]) },
    { type: 'turn/end', seq: 6, data: { turn: 1, reason: { kind: 'completed' } } },
  ]
  const done = conversationOf(events)
  assert.deepEqual(done.messages, [
    { role: 'user', text: 'S005 不上夜班' },
    { role: 'assistant', text: '好的' },
  ])
  assert.equal(done.busy, false)
  assert.equal(conversationOf(events.slice(0, 3)).busy, true)
  // A prompt queued after turn 1 keeps the session busy until a later turn starts.
  assert.equal(conversationOf(events, { at: Date.now(), afterSeq: 1 }).busy, true)
  assert.equal(conversationOf([...events, { type: 'turn/start', seq: 7 }], { at: Date.now(), afterSeq: 1 }).busy, true)
  assert.equal(conversationOf(events, { at: Date.now() - 60_000, afterSeq: 1 }).busy, false)
  // A failed turn is reported instead of leaving the user waiting.
  const failed = conversationOf([
    { type: 'turn/start', seq: 10 },
    // as recorded by DSH 0.2.0-rc.2
    { type: 'turn/end', seq: 11, data: { turn: 3, reason: { kind: 'error', error: { code: 'MALFORMED_RESPONSE' } } } },
  ])
  assert.deepEqual(failed.messages, [{ role: 'assistant', text: TURN_FAILED }])
  assert.equal(failed.busy, false)
})

test('the control port needs the service token and queues prompts with their context', async () => {
  /** @type {any[]} */
  const prompts = []
  const server = createControlServer({
    token: 'secret',
    create: async () => 'sess-new',
    prompt: async (...args) => {
      prompts.push(args)
    },
    conversation: async () => ({ busy: false, messages: [{ role: 'assistant', text: 'hi' }] }),
    health: () => ({ ok: true }),
  })
  await new Promise((r) => server.listen(0, '127.0.0.1', () => r(undefined)))
  const base = `http://127.0.0.1:${/** @type {any} */ (server.address()).port}`
  const call = (/** @type {string} */ path, /** @type {any} */ init = {}) => fetch(base + path, init)
  try {
    assert.equal((await call('/health')).status, 401)
    assert.equal((await call('/health', { headers: { authorization: 'Bearer wrong!' } })).status, 401)
    const auth = { authorization: 'Bearer secret' }
    assert.deepEqual(await (await call('/sessions', { method: 'POST', headers: auth })).json(), { sessionId: 'sess-new' })
    const body = JSON.stringify({ requestId: 'proposal_1_accepted', text: '<nsched-event/v1 ...>', context: 'CTX' })
    assert.equal((await call('/sessions/sess-new/prompt', { method: 'POST', headers: auth, body })).status, 200)
    assert.deepEqual(prompts, [['sess-new', 'proposal_1_accepted', '<nsched-event/v1 ...>', 'CTX']])
    assert.equal((await call('/sessions/sess-new/prompt', { method: 'POST', headers: auth, body: '{}' })).status, 400)
    const convo = /** @type {any} */ (await (await call('/sessions/sess-new/messages', { headers: auth })).json())
    assert.equal(convo.messages[0].text, 'hi')
  } finally {
    server.close()
  }
  assert.equal(tokenMatches('Bearer secret', 'secret'), true)
  assert.equal(tokenMatches('Bearer secret', ''), false)
})

test('the plugin restricts tools and injects the current privacy instructions (AC-17, S19)', async () => {
  process.env.NSCHED_BRIDGE_TOKEN = 'tok'
  process.env.NSCHED_API_URL = 'http://127.0.0.1:9'
  process.env.NSCHED_BRIDGE_PORT = '0'
  const { apply, INSTRUCTIONS } = await import('../index.mjs')
  /** @type {any[]} */
  const registered = []
  /** @type {any[]} */
  const restrictions = []
  /** @type {any[]} */
  const guards = []
  /** @type {any[]} */
  const contexts = []
  /** @type {any[]} */
  const queued = []
  /** @type {Record<string, ((...args: any[]) => void)[]>} */
  const listeners = {}
  const ctx = {
    tools: {
      register: (/** @type {any} */ d) => registered.push(d),
      restrict: () => {
        throw new Error('tools.restrict() requires a scoped context (agent.ctx)') // as in DSH
      },
      guard: (/** @type {any} */ g) => guards.push(g),
      schemas: () => registered.map((d) => ({ name: d.name })),
    },
    systemPrompt: {
      section: (/** @type {any} */ s) => contexts.push(s),
      context: (/** @type {any} */ c) => contexts.push(c),
    },
    sessionController: {
      create: async () => ({ sessionId: 's1' }),
      resolveAgent: async () => ({ agent: { session: { id: 's1', snapshotEvents: () => [] } } }),
      prompt: async (/** @type {any} */ p) => queued.push(p),
    },
    on: (/** @type {string} */ event, /** @type {(...args: any[]) => void} */ fn) => {
      ;(listeners[event] ??= []).push(fn)
    },
  }
  apply(ctx)
  // Each agent gets the mask in its own scope, the only place DSH allows it.
  const agentCtx = {
    inject: (/** @type {string[]} */ deps, /** @type {(c: any) => void} */ fn) => {
      assert.deepEqual(deps, ['tools'])
      fn({
        tools: {
          restrict: (/** @type {any} */ f) => restrictions.push(f),
          schemas: () => restrictions.at(-1).allow.map((/** @type {string} */ name) => ({ name })),
        },
      })
    },
  }
  for (const fn of listeners['agent/created'] ?? []) fn({ agent: { ctx: agentCtx, session: { id: 'dsh-a' } } })
  try {
    const names = registered.map((d) => d.name).sort()
    assert.deepEqual(names, EXPECTED_TOOLS)
    assert.deepEqual(catalog.tools.map((/** @type {any} */ t) => t.name).sort(), EXPECTED_TOOLS)
    assert.deepEqual(restrictions, [{ allow: catalog.tools.map((/** @type {any} */ t) => t.name) }])
    assert.equal(guards[0]({ name: 'bash' }), 'nsched: tool bash is not available')
    assert.equal(guards[0]({ name: 'rule_search' }), undefined)
    const [section, status] = contexts
    const injected = section.text()
    assert.equal(injected, INSTRUCTIONS)
    assert.match(injected, /不能直接修改规则/)
    assert.match(injected, /已识别的本科室人员/)
    assert.match(injected, /〔待确认人员：S001、S002〕/)
    assert.match(injected, /〔待确认人员组：[a-f0-9]{64}〕/)
    assert.match(injected, /完整的候选标记作为 query 传给 staff_lookup/)
    assert.match(injected, /不得猜测或自行选定单人/)
    assert.match(injected, /保留现有的 reason_sensitive 标记/)
    assert.match(injected, /私密备注和拒绝理由只在业务侧保存，模型看不到/)
    assert.match(injected, /不得据此捏造原因/)
    assert.match(injected, /不要追问疾病或家庭详情/)
    assert.doesNotMatch(injected, /〔待确认：/)
    assert.doesNotMatch(injected, /用户消息里的人名已被系统换成代号/)
    assert.equal(status.text({ scope: { session: { id: 'unknown' } } }), '')
  } finally {
    for (const fn of listeners.dispose ?? []) fn()
  }
})

test('the bridge never writes custom session records (AC-19)', () => {
  for (const file of readdirSync(here).filter((f) => f.endsWith('.mjs'))) {
    const src = readFileSync(here + file, 'utf8')
    assert.doesNotMatch(src, /session\.append\s*\(/, file)
  }
})

test('a tool call sends only its own session and call id; none means no call', async () => {
  const { toolBody } = await import('../index.mjs')
  /** @type {any[]} */
  const calls = []
  const forward = async (/** @type {any[]} */ ...args) => {
    calls.push(args)
    return { schema: 'nsched-tool-result/v1', status: 'ok', items: [], trace_id: 't' }
  }
  const body = toolBody('rule_search', /** @type {any} */ (forward))
  const signal = AbortSignal.timeout(1000)
  await body({ query: 'x' }, { callId: 'call-1', signal, agent: { session: { id: 'dsh-1' } } })
  assert.deepEqual(calls, [['rule_search', 'dsh-1', 'call-1', { query: 'x' }, signal]])
  const none = await body({}, { callId: 'call-2', signal })
  assert.equal(none.error?.code, 'BRIDGE_NO_SESSION')
  assert.equal(calls.length, 1)
})
