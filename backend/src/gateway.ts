import OpenAI from 'openai'
import { and, eq } from 'drizzle-orm'
import { Hono, type Context } from 'hono'
import type { z } from 'zod'
import {
  chatChunk, chatRequest, chatResponse, embeddingRequest, embeddingResponse, embeddingUsage, modelUsage, requestId,
  type aiRequestResponse,
} from '../contract'
import type { ModelConfig as Config } from './config'
import type { Database } from './db'
import { body, errorBody, fail, type Env } from './http'
import { aiRequests } from './schema'
import type { Clock } from './clock'
import { finish, recordUsage, reserve, validUsage, type AIRequest, type Operation, type Usage } from './wallet'

const responseLimit = 32 * 1024 * 1024
const eventLimit = 1024 * 1024
const upstreamModel = (config: Config, operation: Operation) => operation === 'chat' ? config.CHAT_MODEL : config.EMBEDDING_MODEL
type Failure = 'model_failed' | 'missing_usage' | 'invalid_usage'

export function requestSummary(request: AIRequest): z.output<typeof aiRequestResponse> {
  const { requestId, operation, state, charged, inputTokens, outputTokens, outcome, acceptedAt, finishedAt } = request
  return {
    requestId, operation, model: operation, state, charged,
    inputTokens: state === 'settled' ? inputTokens : null, outputTokens: state === 'settled' ? outputTokens : null,
    outcome, acceptedAt: acceptedAt.toISOString(), finishedAt: finishedAt?.toISOString() ?? null,
  }
}

function tokenUsage(usage: { prompt_tokens: number; completion_tokens?: number }, raw: unknown): Usage {
  const source = usageField(raw) as { prompt_tokens_details?: { cached_tokens?: number }; prompt_cache_hit_tokens?: number }
  const details = source?.prompt_tokens_details?.cached_tokens
  const hits = source?.prompt_cache_hit_tokens
  const cachedTokens = details !== undefined && hits !== undefined && hits !== details ? -1 : details ?? hits ?? 0
  return { inputTokens: usage.prompt_tokens, outputTokens: usage.completion_tokens ?? 0, cachedTokens }
}

async function acceptedRequest(db: Database, accountId: string, id: string) {
  const [request] = await db.select().from(aiRequests).where(and(eq(aiRequests.accountId, accountId), eq(aiRequests.requestId, id)))
  return request
}

// Keep enough time to collect final usage after disconnect, then cancel the upstream.
function transportSignal(client: AbortSignal, timeout: number, grace: number) {
  const controller = new AbortController()
  const hardStop = setTimeout(() => controller.abort(), timeout)
  let disconnectStop: ReturnType<typeof setTimeout> | undefined
  const disconnected = () => { disconnectStop = setTimeout(() => controller.abort(), grace) }
  if (client.aborted) disconnected()
  else client.addEventListener('abort', disconnected, { once: true })
  return {
    signal: controller.signal,
    close() {
      clearTimeout(hardStop)
      clearTimeout(disconnectStop)
      client.removeEventListener('abort', disconnected)
      controller.abort()
    },
  }
}

// Bound buffered JSON and each SSE event in memory, never the cumulative stream.
async function* decoded(body: ReadableStream<Uint8Array>, signal: AbortSignal, streaming: boolean) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  // After fetch resolves, a pending body read can outlive the request signal.
  // Cancel the owned reader too, so the wallet can finish within the lease.
  const cancel = () => reader.cancel().catch(() => undefined)
  signal.addEventListener('abort', cancel, { once: true })
  let size = 0
  try {
    while (!signal.aborted) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (!streaming && size > responseLimit) throw new Error('Upstream response exceeded its limit')
      yield decoder.decode(value, { stream: true })
    }
    if (signal.aborted) throw signal.reason
    yield decoder.decode()
  } finally {
    signal.removeEventListener('abort', cancel)
    await cancel()
    reader.releaseLock()
  }
}

async function* sseData(chunks: AsyncIterable<string>) {
  let buffer = ''
  let data = ''
  for await (const text of chunks) {
    buffer += text
    let newline = buffer.search(/[\r\n]/)
    while (newline >= 0 && !(buffer[newline] === '\r' && newline === buffer.length - 1)) {
      const line = buffer.slice(0, newline)
      const width = buffer.slice(newline, newline + 2) === '\r\n' ? 2 : 1
      buffer = buffer.slice(newline + width)
      if (line.startsWith('data:')) data += line.slice(5).replace(/^ /, '') + '\n'
      if (!line && data) {
        yield data.slice(0, -1)
        data = ''
      }
      if (data.length > eventLimit) throw new Error('Upstream event exceeded its limit')
      newline = buffer.search(/[\r\n]/)
    }
    if (buffer.length > eventLimit) throw new Error('Upstream line exceeded its limit')
  }
  // A trailing CR is a complete line ending under SSE.
  if (buffer === '\r' && data) yield data.slice(0, -1)
}

async function jsonResponse(chunks: AsyncIterable<string>) {
  let text = ''
  for await (const chunk of chunks) text += chunk
  return JSON.parse(text) as unknown
}

function usableOutput(delta: z.infer<typeof chatChunk>['choices'][number]['delta']) {
  return [delta.content, delta.reasoning_content, delta.refusal].some((value) => typeof value === 'string' && value.length > 0)
    || (Array.isArray(delta.tool_calls) && delta.tool_calls.length > 0)
    || Boolean(delta.function_call?.name || delta.function_call?.arguments)
}

function overlayModel(value: unknown, model: Operation) {
  return typeof value === 'object' && value !== null ? { ...value, model } : value
}

export function createGateway(db: Database, config: Config, clock: Clock) {
  const routes = new Hono<Env>()

  if (!config.LEDGER_SERVICE_SECRET) {
    const gateway: Gateway = {
      config, clock,
      async alreadyAccepted(c, id) { return Boolean(await acceptedRequest(db, c.get('account').id, id)) },
      admit(c, input) {
        const account = c.get('account')
        return reserve(db, {
          ...input, accountId: account.id, sessionId: account.sessionId,
          leaseMs: config.AI_TIMEOUT_MS + 5000, concurrency: config.AI_MAX_CONCURRENT,
        }, clock)
      },
      settle: (request, decision) => settleLocal(db, clock, request, decision),
    }
    routes.route('/', inferenceRoutes(gateway))
  }
  routes.get('/ai/requests/:requestId', async (c) => {
    const id = requestId.safeParse(c.req.param('requestId'))
    if (!id.success) return fail(c, 'not_found')
    c.header('X-Request-ID', id.data)
    const request = await acceptedRequest(db, c.get('account').id, id.data)
    return request ? c.json(requestSummary(request)) : fail(c, 'not_found')
  })

  return routes
}

export type Limits = Pick<AIRequest, 'inputLimit' | 'outputLimit' | 'operation' | 'requestId'>
export type Reservation = Limits & Pick<AIRequest, 'budget' | 'id' | 'owner' | 'accountId' | 'deadline'>
type Admission = Awaited<ReturnType<typeof reserve>>
type Rejected = { error: NonNullable<Admission['error']> | 'invalid_request'; replay?: undefined }
  | { replay: object; error?: undefined }
export type Gateway = {
  highReasoning?: boolean
  upstreamStatus?(status: number): void
  config: Config
  clock: Clock
  alreadyAccepted(c: Context<Env>, id: string): Promise<boolean>
  admit(c: Context<Env>, limits: Limits): Promise<Rejected | { request: Reservation; error?: undefined; replay?: undefined }>
  settle(request: Reservation, decision: Settlement): Promise<Pick<AIRequest, 'state' | 'outcome'> | undefined>
}

export function inferenceRoutes(gateway: Gateway) {
  const routes = new Hono<Env>()
  routes.post('/chat/completions', (c) => proxy(c, gateway, 'chat'))
  routes.post('/embeddings', (c) => proxy(c, gateway, 'embedding'))
  return routes
}
type ModelInput = z.output<typeof chatRequest> | z.output<typeof embeddingRequest>
type Transport = ReturnType<typeof transportSignal>

export function planUpstream(config: Config, model: string, payload: ModelInput) {
  const upstream = { ...payload, model }
  const chat = 'messages' in payload ? payload : undefined
  const wantsStream = chat?.stream === true
  const outputLimit = chat ? chat.max_tokens ?? chat.max_completion_tokens ?? config.AI_MAX_OUTPUT_TOKENS : 0
  if (outputLimit > config.AI_MAX_OUTPUT_TOKENS) return
  // Byte-based upper bound for text tokenization, plus framing overhead for message/embedding items.
  const count = 'input' in payload && Array.isArray(payload.input) ? payload.input.length : 1
  const items = chat ? chat.messages.length + (chat.tools?.length ?? 0) : count
  if (!chat && config.EMBEDDING_BATCH_SIZE && count > config.EMBEDDING_BATCH_SIZE) return
  const estimate = Buffer.byteLength(JSON.stringify(payload)) + 32 + items * 16
  // Use bytes only for a conservative hold. The provider tokenizes and validates the actual prompt.
  const inputLimit = Math.min(estimate, config.AI_MAX_INPUT_TOKENS * count)
  if (chat) {
    Object.assign(upstream, { stream: wantsStream })
    delete (upstream as Partial<typeof chat>).max_tokens
    delete (upstream as Partial<typeof chat>).max_completion_tokens
    delete (upstream as Partial<typeof chat>).stream_options
    Object.assign(upstream, { [config.AI_OUTPUT_PARAMETER]: outputLimit })
    if (wantsStream) Object.assign(upstream, { stream_options: { include_usage: true } })
  }
  return { upstream, wantsStream, inputLimit, outputLimit, embeddingCount: count }
}

function isEventStream(response: Response) {
  return response.headers.get('Content-Type')?.toLowerCase().startsWith('text/event-stream')
}

async function fetchUpstream(config: Config, operation: Operation, upstream: NonNullable<ReturnType<typeof planUpstream>>['upstream'], client: AbortSignal, transport: Transport) {
  const path = operation === 'chat' ? '/chat/completions' : '/embeddings'
  if (client.aborted) return
  const provider = new OpenAI({
    baseURL: config.MODEL_API_URL!.replace(/\/+$/, ''), apiKey: config.MODEL_API_KEY!,
    maxRetries: 0, timeout: config.AI_TIMEOUT_MS, logLevel: 'off', fetchOptions: { redirect: 'error' },
  })
  // Keep the original stream intact until usage is validated and the ledger commits.
  return provider.post(path, { body: upstream, signal: transport.signal }).asResponse().catch((error: unknown) => {
    if (error instanceof OpenAI.APIError && error.status) return new Response(null, { status: error.status })
  })
}

export async function proxy(c: Context<Env>, gateway: Gateway, operation: Operation) {
  const { config, clock } = gateway
  const id = requestId.safeParse(c.req.header('X-Request-ID'))
  if (!id.success) return fail(c, 'invalid_request')
  c.header('X-Request-ID', id.data)
  const statusUrl = `/v1/ai/requests/${id.data}`
  const model = upstreamModel(config, operation)
  const parsed = operation === 'chat' ? await body(c, chatRequest) : await body(c, embeddingRequest)
  if (!parsed.success) return fail(c, 'invalid_request')
  if (!model || (operation === 'chat' && parsed.data.model !== 'chat' && !gateway.highReasoning)) {
    if (await gateway.alreadyAccepted(c, id.data)) return fail(c, 'request_already_accepted', { statusUrl })
    return fail(c, 'model_unavailable')
  }
  const payload = parsed.data
  const plan = planUpstream(config, model, payload)
  if (!plan) return fail(c, 'request_too_large')
  const { upstream, wantsStream, inputLimit, outputLimit, embeddingCount } = plan
  if (operation === 'chat' && gateway.highReasoning) Object.assign(upstream, { reasoning_effort: 'high' })
  const client = c.req.raw.signal
  const admission = await gateway.admit(c, { requestId: id.data, operation, inputLimit, outputLimit })
  if (admission.replay) return fail(c, 'request_already_accepted', { statusUrl })
  if (admission.error) return fail(c, admission.error)
  const request = admission.request
  const transport = transportSignal(client, Math.max(0, request.deadline.getTime() - clock().getTime() - 5000),
    config.AI_DISCONNECT_GRACE_MS)
  const response = await fetchUpstream(config, operation, upstream, client, transport)
  gateway.upstreamStatus?.(response?.status ?? 0)
  if (!response?.ok || !response.body || (wantsStream && !isEventStream(response))) {
    transport.close()
    await response?.body?.cancel().catch(() => undefined)
    await terminal(gateway, request, { kind: 'release', failure: 'model_failed' })
    return fail(c, response?.status === 429 ? 'rate_limited' : 'model_failed')
  }
  const chunks = decoded(response.body, transport.signal, wantsStream)
  if (wantsStream) {
    return c.body(stream(gateway, sseData(chunks), request, client, transport), 200, {
      'Content-Type': 'text/event-stream; charset=utf-8', 'X-Accel-Buffering': 'no',
    })
  }

  const raw = await jsonResponse(chunks).catch(() => undefined)
  transport.close()
  return settleJsonResponse(c, gateway, request, { raw, client, embeddingCount, operation })
}


async function settleJsonResponse(c: Context<Env>, gateway: Gateway, request: Reservation,
  { raw, client, embeddingCount, operation }: { raw: unknown; client: AbortSignal; embeddingCount: number; operation: Operation },
) {
  const value = overlayModel(raw, operation)
  const output = operation === 'chat' ? chatResponse.safeParse(value) : embeddingResponse.safeParse(value)
  if (!output.success || client.aborted) {
    await terminal(gateway, request, { kind: 'release', failure: invalidJsonReason(raw, operation) })
    return fail(c, 'model_failed')
  }
  const result = output.data
  if ('data' in result && !validEmbeddings(result.data, embeddingCount, gateway.config.EMBEDDING_DIMENSIONS)) {
    await terminal(gateway, request, { kind: 'release', failure: 'model_failed' })
    return fail(c, 'model_failed')
  }
  const usage = tokenUsage(result.usage, raw)
  if (!validUsage(request, usage)) {
    await terminal(gateway, request, { kind: 'release', failure: 'invalid_usage' })
    return fail(c, 'model_failed')
  }
  const finished = await terminal(gateway, request, { kind: 'completed', usage })
  return finished?.state === 'settled' ? c.json(result) : fail(c, 'model_failed')
}

function usageField(raw: unknown) {
  return typeof raw === 'object' && raw !== null && 'usage' in raw ? raw.usage : undefined
}

function invalidJsonReason(raw: unknown, operation: Operation): Failure {
  const usage = usageField(raw)
  const usageSchema = operation === 'chat' ? modelUsage : embeddingUsage
  if (raw && usage == null) return 'missing_usage'
  if (usage != null && !usageSchema.safeParse(usage).success) return 'invalid_usage'
  return 'model_failed'
}

function validEmbeddings(items: z.output<typeof embeddingResponse>['data'], count: number, dimensions?: number) {
  return items.length === count && new Set(items.map((item) => item.index)).size === items.length
    && !items.some((item) => item.index >= items.length || item.embedding.length !== dimensions)
}

type Incomplete = { kind: 'release'; failure: Failure } | { kind: 'interrupted'; usage: Usage }
export type Settlement = { kind: 'completed'; usage: Usage } | Incomplete

function terminal(gateway: Gateway, request: Reservation, decision: Settlement) {
  return gateway.settle(request, decision)
}

export async function settleLocal(db: Database, clock: Clock, request: Reservation, decision: Settlement) {
  if (decision.kind === 'release') return finish(db, request, clock, decision.failure)
  if (await recordUsage(db, request, decision.usage, decision.kind === 'interrupted', clock)) {
    return finish(db, request, clock)
  }
}

type UsageReceipt = { usage: Usage; frame: z.output<typeof chatChunk> }
type ChatProgress = { receipt?: UsageReceipt; finishedChoice: boolean; forwarded: boolean }
type ChatResult = ChatProgress & { end: 'done' | Failure }
type ChatSettlement = ({ kind: 'completed' } & UsageReceipt) | Incomplete

// Only a completed delivery can publish the withheld usage frame. Conflicting evidence voids any earlier receipt.
function chatSettlement({ receipt, finishedChoice, forwarded, end }: ChatResult, connected: boolean): ChatSettlement {
  if (end === 'invalid_usage') return { kind: 'release', failure: end }
  if (receipt && finishedChoice && end === 'done' && connected) return { kind: 'completed', ...receipt }
  if (receipt && forwarded) return { kind: 'interrupted', usage: receipt.usage }
  return { kind: 'release', failure: end === 'done' ? 'missing_usage' : end }
}

function parseFrame(data: string, request: Reservation, { receipt, finishedChoice }: ChatProgress) {
  const decoded: unknown = JSON.parse(data)
  const frame = chatChunk.safeParse(overlayModel(decoded, 'chat'))
  if (!frame.success) {
    const claimsUsage = usageField(decoded) != null
    return { kind: 'failure', failure: claimsUsage ? 'invalid_usage' : 'model_failed' } as const
  }
  const choice = frame.data.choices[0]
  if (frame.data.usage) {
    const parsedUsage = tokenUsage(frame.data.usage, decoded)
    if (receipt || choice || !validUsage(request, parsedUsage)) return { kind: 'failure', failure: 'invalid_usage' } as const
    return { kind: 'usage', receipt: { usage: parsedUsage, frame: frame.data } } as const
  }
  if (choice && (receipt || finishedChoice)) return { kind: 'failure', failure: 'invalid_usage' } as const
  return { kind: 'output', choice, frame: frame.data } as const
}

async function relayChat(
  events: AsyncIterable<string>, request: Reservation, send: (text: string) => Promise<boolean>,
): Promise<ChatResult> {
  const progress: ChatProgress = { finishedChoice: false, forwarded: false }
  try {
    for await (const data of events) {
      if (data === '[DONE]') return { ...progress, end: 'done' }
      const frame = parseFrame(data, request, progress)
      if (frame.kind === 'failure') return { ...progress, end: frame.failure }
      if (frame.kind === 'usage') {
        progress.receipt = frame.receipt
        continue
      }
      if (frame.choice) progress.finishedChoice = frame.choice.finish_reason !== null
      const sent = await send(`data: ${JSON.stringify(frame.frame)}\n\n`)
      if (sent && frame.choice && usableOutput(frame.choice.delta)) progress.forwarded = true
    }
    return { ...progress, end: 'missing_usage' }
  } catch {
    return { ...progress, end: 'model_failed' }
  }
}

function stream(
  gateway: Gateway, events: AsyncIterable<string>, request: Reservation, client: AbortSignal,
  transport: Transport,
) {
  const channel = new TransformStream<Uint8Array>()
  const writer = channel.writable.getWriter()
  const encoder = new TextEncoder()
  let connected = !client.aborted
  const disconnect = () => {
    connected = false
    void writer.abort().catch(() => undefined)
  }
  client.addEventListener('abort', disconnect, { once: true })
  if (!connected) disconnect()
  // A reader that stops consuming must not stall the wallet past the processing window.
  transport.signal.addEventListener('abort', disconnect, { once: true })
  const send = (text: string) => {
    if (!connected) return Promise.resolve(false)
    return writer.write(encoder.encode(text)).then(() => connected, () => {
      connected = false
      return false
    })
  }
  const sendError = (code: 'model_failed' | 'service_unavailable') =>
    send(`event: error\ndata: ${JSON.stringify(errorBody(code, request.requestId))}\n\n`)

  async function transfer() {
    const result = await relayChat(events, request, send)
    const decision = chatSettlement(result, connected)
    const settled = await terminal(gateway, request, decision)
    if (decision.kind === 'completed' && settled?.state === 'settled' && settled.outcome === 'completed') {
      if (await send(`data: ${JSON.stringify(decision.frame)}\n\n`)) await send('data: [DONE]\n\n')
    } else {
      await sendError('model_failed')
    }
  }
  // On a database fault the reservation remains durable for recovery; output cannot be marked successful.
  void transfer().catch(() => sendError('service_unavailable')).finally(async () => {
    client.removeEventListener('abort', disconnect)
    transport.signal.removeEventListener('abort', disconnect)
    transport.close()
    await writer.close().catch(() => undefined)
  })
  return channel.readable
}
