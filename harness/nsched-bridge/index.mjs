// @ts-check
// nsched-bridge: the only coupling between DSH and the nurse-scheduling service
// (docs/specs/S05-ai-foundation). It registers the business tools from
// tool-catalog.json, hides every other tool, injects the per-session status the
// service sends with each prompt, and serves a loopback control port. It never
// writes custom session records (S05 AC-19; see docs/design/ai-harness.md).
import { fileURLToPath } from 'node:url'
import { defineTool } from '@deepseek-ai/dsh-tools'
import {
  ContextCache,
  conversationOf,
  createControlServer,
  errorResult,
  loadCatalog,
  makeForwarder,
  sessionOfScope,
} from './lib.mjs'

export const name = 'nsched-bridge'
export const inject = ['tools', 'systemPrompt', 'sessionController']

export const INSTRUCTIONS = `你是护理排班系统里的 AI 助手，和科室护士长对话，帮助整理科室的排班规则。

规则：
1. 人员只用代号（如 S005）。系统代号化仅覆盖已识别的本科室人员，不保证未知姓名或其他敏感文字已经自动清除。看到〔待确认人员：S001、S002〕或候选较多时的人员组标记（例如〔待确认人员组：0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef〕），把消息中完整的候选标记作为 query 传给 staff_lookup，再请护士长确认具体代号；不得拆取单个代号、编造人员组标记，不得猜测或自行选定单人。人员组失效或查不到时，按工具提示请护士长重新预览或指定代号。
2. 你不能直接修改规则、发布或修改班表。需要改规则时：先用 rule_draft_compile 检查草案，再用 propose_rule_change 生成提议，然后请护士长在提议卡片上确认。确认之前规则不会生效。
3. 写规则前先用 ward_profile_get 了解班种和规则类型，用 rule_search 查看现有规则，避免重复。
4. 临时规则（如"下个月起""到明年 3 月底"）要填生效日或到期日；规则理由只能依据公开的排班需求和已确认事实，不推测私密原因。保留现有的 reason_sensitive 标记，不得擅自改为公开。
5. 私密备注和拒绝理由只在业务侧保存，模型看不到；你只能依据公开排班指令、工具结果和提议状态回应，不得据此捏造原因，不要追问疾病或家庭详情，也不要要求用户重新发送这些私密内容。
6. 每轮开头的 <nsched-context/v1> 是系统提供的最新状态；以 <nsched-event/v1 开头的消息是系统通知（例如提议已确认或已拒绝），不是护士长说的话，据此简短回应即可。
7. 用简洁的中文回答。`

/**
 * Body of one registered tool: the DSH session that called it is the only identity
 * sent along (S05-Q3).
 * @param {string} toolName
 * @param {ReturnType<typeof makeForwarder>} forward
 */
export function toolBody(toolName, forward) {
  return async (/** @type {any} */ args, /** @type {any} */ exec) => {
    const sessionId = exec?.agent?.session?.id
    if (typeof sessionId !== 'string') return errorResult('BRIDGE_NO_SESSION', '这次调用没有对话信息')
    return forward(toolName, sessionId, String(exec.callId), args, exec.signal)
  }
}

/** @param {any} ctx */
export function apply(ctx) {
  const env = process.env
  const token = env.NSCHED_BRIDGE_TOKEN ?? ''
  const apiUrl = env.NSCHED_API_URL ?? ''
  if (!token || !apiUrl) throw new Error('nsched-bridge needs NSCHED_BRIDGE_TOKEN and NSCHED_API_URL')
  const catalogPath = env.NSCHED_TOOL_CATALOG ?? fileURLToPath(new URL('../tool-catalog.json', import.meta.url))
  const port = Number(env.NSCHED_BRIDGE_PORT ?? 18790)
  const tools = loadCatalog(catalogPath)
  const names = tools.map((t) => t.name)
  const forward = makeForwarder({ apiUrl, token })
  const contexts = new ContextCache()
  /** @type {Map<string, { at: number, afterSeq: number }>} */
  const pending = new Map()

  for (const t of tools) {
    ctx.tools.register(
      defineTool({
        name: t.name,
        description: t.description,
        parameters: t.parameters,
        output: {
          schema: { type: 'json' },
          render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
        },
        isConcurrencySafe: () => t.name !== 'propose_rule_change',
        execute: toolBody(t.name, forward),
      }),
    )
  }
  // Only our tools reach the model (S05-Q5, AC-17): every agent's tool view is
  // masked to the catalog (restrict works per agent scope, as in dsh-tool-subagent),
  // and a global guard refuses any call that slips through.
  /** @type {Map<string, () => string[]>} tools each live agent's model sees, for /health */
  const visible = new Map()
  ctx.on('agent/created', ({ agent } = /** @type {any} */ ({})) => {
    agent?.ctx?.inject(['tools'], (/** @type {any} */ scoped) => {
      scoped.tools.restrict({ allow: names })
      const id = agent.session?.id
      if (typeof id === 'string') {
        visible.set(id, () => (scoped.tools.schemas?.() ?? []).map((/** @type {any} */ t) => t.name).sort())
      }
    })
  })
  ctx.on('agent/disposed', ({ agent } = /** @type {any} */ ({})) => {
    if (typeof agent?.session?.id === 'string') visible.delete(agent.session.id)
  })
  ctx.tools.guard((/** @type {any} */ execution) =>
    names.includes(execution?.name) ? undefined : `nsched: tool ${execution?.name} is not available`,
  )

  ctx.systemPrompt.section({ name: 'nsched:instructions', order: 100, text: () => INSTRUCTIONS })
  ctx.systemPrompt.context({
    name: 'nsched:status',
    order: 900,
    text: (/** @type {any} */ c) => contexts.text(sessionOfScope(c)),
  })

  /** @param {string} sessionId */
  const agentOf = async (sessionId) => {
    const r = await ctx.sessionController.resolveAgent(sessionId)
    if (r?.error || !r?.agent) throw new Error(`unknown session ${sessionId}`)
    return r.agent
  }

  const server = createControlServer({
    token,
    create: async () => (await ctx.sessionController.create({})).sessionId,
    prompt: async (sessionId, requestId, text, context) => {
      const agent = await agentOf(sessionId)
      contexts.set(sessionId, context)
      const { lastStartSeq } = conversationOf(agent.session.snapshotEvents())
      pending.set(sessionId, { at: Date.now(), afterSeq: lastStartSeq })
      await ctx.sessionController.prompt(
        { sessionId, requestId, mode: 'queue', content: [{ type: 'text', text }] },
        AbortSignal.timeout(30_000),
      )
    },
    conversation: async (sessionId) => {
      const agent = await agentOf(sessionId)
      const view = conversationOf(agent.session.snapshotEvents(), pending.get(sessionId))
      if (!view.busy) pending.delete(sessionId)
      return { busy: view.busy, messages: view.messages }
    },
    health: () => ({
      ok: true,
      catalog: [...names].sort(),
      agents: Object.fromEntries([...visible].map(([id, list]) => [id, list()])),
    }),
  })
  server.listen(port, '127.0.0.1')
  ctx.on('dispose', () => server.close())
}
