import OpenAI from 'openai'
import { countTokens, setMergeCacheSize } from 'gpt-tokenizer/encoding/o200k_base'
import { Hono, type Context } from 'hono'
import type { z } from 'zod'
import {
  chatChunk, chatRequest, chatResponse, conversationId, embeddingRequest, embeddingResponse, embeddingUsage, modelUsage, requestId,
} from '../contract'
import type { ModelConfig as Config } from './config'
import { body, errorBody, fail, type Env } from './http'
import { errorInfo } from './traces'
import type { Clock } from './clock'
import type { reserve, AIRequest, Operation } from './wallet'
import { validUsage, type Usage } from './usage'

const responseLimit = 32 * 1024 * 1024
const eventLimit = 1024 * 1024
const upstreamModel = (config: Config, operation: Operation) => operation === 'chat' ? config.CHAT_MODEL : config.EMBEDDING_MODEL
type Failure = 'model_failed' | 'missing_usage' | 'invalid_usage'

function tokenUsage(usage: { prompt_tokens: number; completion_tokens?: number }, raw: unknown): Usage {
  const source = usageField(raw) as { prompt_tokens_details?: { cached_tokens?: number }; prompt_cache_hit_tokens?: number }
  const details = source?.prompt_tokens_details?.cached_tokens
  const hits = source?.prompt_cache_hit_tokens
  const cachedTokens = details !== undefined && hits !== undefined && hits !== details ? -1 : details ?? hits ?? 0
  return { inputTokens: usage.prompt_tokens, outputTokens: usage.completion_tokens ?? 0, cachedTokens }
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

function usableOutput(delta: Completion) {
  return [delta.content, delta.reasoning_content, delta.refusal].some((value) => typeof value === 'string' && value.length > 0)
    || (Array.isArray(delta.tool_calls) && delta.tool_calls.length > 0)
    || Boolean(delta.function_call?.name || delta.function_call?.arguments)
}

function overlayModel(value: unknown, model: Operation) {
  return typeof value === 'object' && value !== null ? { ...value, model } : value
}

export type Limits = Pick<AIRequest, 'inputLimit' | 'outputLimit' | 'operation' | 'requestId'>
export type Reservation = Limits & Pick<AIRequest, 'budget' | 'id' | 'owner' | 'accountId' | 'deadline'>
type Admission = Awaited<ReturnType<typeof reserve>>
type Rejected = { error: NonNullable<Admission['error']> | 'invalid_request'; replay?: undefined }
  | { replay: object; error?: undefined }
type Report = (step: string, detail: Record<string, unknown>) => void
export type Gateway = {
  hosted?: boolean
  report?: Report
  upstreamStatus?(status: number, source: string | null, providerRequestId: string | null): void
  config: Config
  clock: Clock
  alreadyAccepted(c: Context<Env>, id: string): Promise<boolean>
  admit(c: Context<Env>, limits: Limits & { conversationId?: string }, estimatedInput: number): Promise<Rejected | { request: Reservation; error?: undefined; replay?: undefined }>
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

// This tokenizer estimates only. Never keep a cross-request cache of customer text.
setMergeCacheSize(0)
const count = (text: string) => countTokens(text, { disallowedSpecial: new Set<string>() })
export function estimatePrompt(payload: ModelInput) {
  if ('input' in payload) return typeof payload.input === 'string' ? count(payload.input)
    : payload.input.reduce((sum, text) => sum + count(text), 0)
  const tools = payload.tools?.length ? count(JSON.stringify(payload.tools)) : 0
  return payload.messages.reduce((total, m) => {
    const { role, content, ...extra } = m
    const text = typeof content === 'string' ? content : content?.map(p => p.text).join('') ?? ''
    return total + 3 + count(role) + count(text) + (Object.keys(extra).length ? count(JSON.stringify(extra)) : 0)
  }, tools + 3)
}

type Completion = z.output<typeof chatChunk>['choices'][number]['delta'] | z.output<typeof chatResponse>['choices'][number]['message']
function replyText(m: Completion) {
  const calls = m.tool_calls?.map(t => (t.function?.name ?? '') + (t.function?.arguments ?? '')).join('')
  return [m.content, m.reasoning_content, m.refusal, m.function_call?.name, m.function_call?.arguments, calls].join('')
}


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
  // Local single-process compatibility only. Hosted requests use independent tariff and model limits.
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

async function fetchUpstream(config: Config, operation: Operation, upstream: NonNullable<ReturnType<typeof planUpstream>>['upstream'], client: AbortSignal, transport: Transport, report?: Report) {
  const path = operation === 'chat' ? '/chat/completions' : '/embeddings'
  if (client.aborted) return
  const provider = new OpenAI({
    baseURL: config.MODEL_API_URL!.replace(/\/+$/, ''), apiKey: config.MODEL_API_KEY!,
    maxRetries: 0, timeout: config.AI_TIMEOUT_MS, logLevel: 'off', fetchOptions: { redirect: 'error' },
  })
  // Keep the original stream intact until usage is validated and the ledger commits.
  return provider.post(path, { body: upstream, signal: transport.signal }).asResponse().catch((error: unknown) => {
    const api = error instanceof OpenAI.APIError ? error : undefined
    report?.('upstream_error', { status: api?.status, error: errorInfo(error), response: api?.error,
      providerRequestId: api?.headers?.get('x-request-id'), retryAfter: api?.headers?.get('retry-after') })
    if (api?.status) return new Response(null, { status: api.status, headers: api.headers })
  })
}

export async function proxy(c: Context<Env>, gateway: Gateway, operation: Operation) {
  const { config, clock } = gateway
  const id = requestId.safeParse(c.req.header('X-Request-ID'))
  const conversation = conversationId.optional().safeParse(c.req.header('X-Xenix-Conversation-ID'))
  if (!id.success) return fail(c, 'invalid_request', { reason: 'X-Request-ID: ' + id.error.message })
  if (!conversation.success) return fail(c, 'invalid_request', { reason: 'X-Xenix-Conversation-ID: ' + conversation.error.message })
  c.header('X-Request-ID', id.data)
  const statusUrl = `/v1/ai/requests/${id.data}`
  const model = upstreamModel(config, operation)
  const parsed = operation === 'chat' ? await body(c, chatRequest) : await body(c, embeddingRequest)
  if (!parsed.success) return fail(c, 'invalid_request')
  if (!model || (operation === 'chat' && parsed.data.model !== 'chat' && !gateway.hosted)) {
    if (await gateway.alreadyAccepted(c, id.data)) return fail(c, 'request_already_accepted', { statusUrl })
    return fail(c, 'model_unavailable')
  }
  const payload = parsed.data
  const plan = planUpstream(config, model, payload)
  if (!plan) return fail(c, 'request_too_large')
  const { upstream, wantsStream, inputLimit, outputLimit, embeddingCount } = plan
  const title = payload.model === 'title'
  if (title && (wantsStream || !('messages' in payload) || payload.tools?.length)) {
    return fail(c, 'invalid_request', { reason: 'title requires non-streaming chat without tools' })
  }
  if (gateway.hosted && 'messages' in upstream) {
    // Provider defaults apply unless the caller specified an output length.
    if ('messages' in payload && !payload.max_tokens && !payload.max_completion_tokens) {
      delete upstream.max_tokens
      delete upstream.max_completion_tokens
    }
    if (title) delete upstream.reasoning_effort
  }
  const client = c.req.raw.signal
  const ceiling = gateway.hosted ? config.AI_MAX_INPUT_TOKENS * embeddingCount : inputLimit
  const estimate = gateway.hosted ? Math.min(ceiling, estimatePrompt(payload)) : inputLimit
  const admission = await gateway.admit(c, {
    requestId: id.data, conversationId: conversation.data, operation: title ? 'title' : operation, inputLimit: ceiling, outputLimit,
  }, estimate)
  if (admission.replay) return fail(c, 'request_already_accepted', { statusUrl })
  if (admission.error) return fail(c, admission.error)
  const request = admission.request
  const transport = transportSignal(client, Math.max(0, request.deadline.getTime() - clock().getTime() - 5000),
    config.AI_DISCONNECT_GRACE_MS)
  const response = await fetchUpstream(config, operation, upstream, client, transport, gateway.report)
  gateway.upstreamStatus?.(response?.status ?? 0, response?.headers.get('x-xenix-source') ?? null,
    response?.headers.get('x-request-id') ?? null)
  if (!response?.ok || !response.body || (wantsStream && !isEventStream(response))) {
    if (response?.ok) gateway.report?.('invalid_transport', { contentType: response.headers.get('content-type'),
      wantsStream, hasBody: !!response.body })
    transport.close()
    await response?.body?.cancel().catch(() => undefined)
    await terminal(gateway, request, { kind: 'release', failure: 'model_failed' })
    return fail(c, response?.status === 429 ? 'rate_limited' : 'model_failed')
  }
  const chunks = decoded(response.body, transport.signal, wantsStream)
  if (wantsStream) {
    return c.body(stream(gateway, sseData(chunks), request, client, transport, estimate), 200, {
      'Content-Type': 'text/event-stream; charset=utf-8', 'X-Accel-Buffering': 'no',
    })
  }

  const raw = await jsonResponse(chunks).catch(error => {
    gateway.report?.('decode_error', { error: errorInfo(error) })
  })
  transport.close()
  return settleJsonResponse(c, gateway, request, { raw, client, embeddingCount, operation, estimate })
}


async function settleJsonResponse(c: Context<Env>, gateway: Gateway, request: Reservation,
  { raw, client, embeddingCount, operation, estimate }: { raw: unknown; client: AbortSignal; embeddingCount: number; operation: Operation; estimate: number },
) {
  let value = overlayModel(raw, operation)
  let estimated = false
  if (gateway.hosted && usageField(raw) == null) {
    if (operation === 'chat') {
      const reply = chatResponse.omit({ usage: true }).safeParse(value)
      const message = reply.data?.choices[0]?.message
      if (message && usableOutput(message)) {
        const tokens = Math.min(request.outputLimit, count(replyText(message)))
        value = { ...reply.data, usage: { prompt_tokens: estimate, completion_tokens: tokens, total_tokens: estimate + tokens } }
        estimated = true
      }
    } else if (value && typeof value === 'object') {
      value = { ...value, usage: { prompt_tokens: estimate, total_tokens: estimate } }
      estimated = true
    }
  }
  const output = operation === 'chat' ? chatResponse.safeParse(value) : embeddingResponse.safeParse(value)
  if (!output.success || (!gateway.hosted && client.aborted)) {
    if (!output.success) gateway.report?.('invalid_response', { issues: output.error.issues, usage: usageField(raw),
      response: raw && typeof raw === 'object' && 'error' in raw ? raw.error : undefined })
    await terminal(gateway, request, { kind: 'release', failure: invalidJsonReason(raw, operation) })
    return fail(c, 'model_failed')
  }
  const result = output.data
  if ('data' in result && !validEmbeddings(result.data, embeddingCount, gateway.config.EMBEDDING_DIMENSIONS)) {
    gateway.report?.('invalid_embeddings', { expected: embeddingCount, received: result.data.length,
      dimensions: gateway.config.EMBEDDING_DIMENSIONS, actual: [...new Set(result.data.map(item => item.embedding.length))] })
    await terminal(gateway, request, { kind: 'release', failure: 'model_failed' })
    return fail(c, 'model_failed')
  }
  const usage = tokenUsage(result.usage, raw)
  if (!validUsage(request, usage)) {
    gateway.report?.('invalid_usage', { usage, inputLimit: request.inputLimit, outputLimit: request.outputLimit })
    await terminal(gateway, request, { kind: 'release', failure: 'invalid_usage' })
    return fail(c, 'model_failed')
  }
  const finished = await terminal(gateway, request, { kind: client.aborted ? 'interrupted' : 'completed', usage, estimated })
  return (finished?.state === 'settled' || (gateway.hosted && !finished)) ? c.json(result) : fail(c, 'model_failed')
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

type Incomplete = { kind: 'release'; failure: Failure } | { kind: 'interrupted'; usage: Usage; estimated?: boolean }
export type Settlement = { kind: 'completed'; usage: Usage; estimated?: boolean } | Incomplete

function terminal(gateway: Gateway, request: Reservation, decision: Settlement) {
  // If the ledger never receives this decision, recovery retains only the original debit.
  const result = gateway.settle(request, decision)
  return gateway.hosted ? result.catch(error => {
    gateway.report?.('settlement_failed', { error: errorInfo(error) })
    return undefined
  }) : result
}

type UsageReceipt = { usage: Usage; estimated?: boolean; frame: z.output<typeof chatChunk> }
type ChatProgress = { receipt?: UsageReceipt; finishedChoice: boolean; forwarded: boolean }
type ChatResult = ChatProgress & { end: 'done' | Failure }
type ChatSettlement = ({ kind: 'completed' } & UsageReceipt) | Incomplete

// Only a completed delivery can publish the withheld usage frame. Conflicting evidence voids any earlier receipt.
function chatSettlement({ receipt, finishedChoice, forwarded, end }: ChatResult, connected: boolean): ChatSettlement {
  if (end === 'invalid_usage') return { kind: 'release', failure: end }
  if (receipt && finishedChoice && end === 'done' && connected) return { kind: 'completed', ...receipt }
  if (receipt && forwarded) return { kind: 'interrupted', usage: receipt.usage, estimated: receipt.estimated }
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
    if (receipt || (choice && (finishedChoice || !choice.finish_reason)) || !validUsage(request, parsedUsage)) return { kind: 'failure', failure: 'invalid_usage' } as const
    const metered: UsageReceipt = { usage: parsedUsage, frame: { ...frame.data, choices: [] } }
    return { kind: 'usage', choice, receipt: metered } as const
  }
  if (choice && (receipt || finishedChoice)) return { kind: 'failure', failure: 'invalid_usage' } as const
  return { kind: 'output', choice, frame: frame.data } as const
}

export async function relayChat(
  events: AsyncIterable<string>, request: Reservation, send: (text: string) => Promise<boolean>, estimate?: number, report?: Report,
): Promise<ChatResult> {
  const progress: ChatProgress = { finishedChoice: false, forwarded: false }
  let last: z.output<typeof chatChunk> | undefined
  let tail = ''
  let tokens = 0
  let eventIndex = 0
  let end: ChatResult['end'] = 'missing_usage'
  try {
    for await (const data of events) {
      if (data === '[DONE]') { end = 'done'; break }
      eventIndex++
      const frame = parseFrame(data, request, progress)
      if (frame.kind === 'failure') {
        report?.('invalid_frame', { eventIndex, failure: frame.failure, response: data, receivedUsage: !!progress.receipt })
        end = frame.failure
        break
      }
      if (frame.kind === 'usage') {
        progress.receipt = frame.receipt
        if (!frame.choice) continue
      }
      const outgoing = frame.kind === 'output' ? frame.frame
        : { ...frame.receipt.frame, choices: [frame.choice!], usage: undefined }
      if (frame.choice) progress.finishedChoice = frame.choice.finish_reason !== null
      const sent = await send(`data: ${JSON.stringify(outgoing)}\n\n`)
      if (frame.choice && usableOutput(frame.choice.delta)) {
        if (sent && !progress.forwarded) report?.('first_output', { eventIndex })
        if (sent) progress.forwarded = true
        if (estimate !== undefined) {
          last = outgoing
          tail += replyText(frame.choice.delta)
          // Bound in-memory text while preserving token boundaries across small SSE fragments.
          if (tail.length >= 8192) { tokens += count(tail); tail = '' }
        }
      }
    }
  } catch (error) {
    report?.('stream_error', { eventIndex, error: errorInfo(error) })
    end = 'model_failed'
  }
  if (estimate !== undefined && last && !progress.receipt && end !== 'invalid_usage') {
    const output = Math.min(request.outputLimit, tokens + count(tail))
    const usage = { prompt_tokens: estimate, completion_tokens: output, total_tokens: estimate + output }
    progress.receipt = { usage: tokenUsage(usage, null), estimated: true, frame: { ...last, choices: [], usage } }
  }
  return { ...progress, end }
}

function stream(
  gateway: Gateway, events: AsyncIterable<string>, request: Reservation, client: AbortSignal,
  transport: Transport,
  estimate: number,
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
    const result = await relayChat(events, request, send, gateway.hosted ? estimate : undefined, gateway.report)
    const decision = chatSettlement(result, connected)
    if (decision.kind !== 'completed' || decision.estimated) {
      gateway.report?.('stream_end', { end: result.end, connected, finishedChoice: result.finishedChoice,
        forwarded: result.forwarded, decision: decision.kind, usage: result.receipt?.usage, estimated: result.receipt?.estimated })
    }
    const settled = await terminal(gateway, request, decision)
    if (decision.kind === 'completed' && ((settled?.state === 'settled' && settled.outcome === 'completed') || (gateway.hosted && !settled))) {
      if (await send(`data: ${JSON.stringify(decision.frame)}\n\n`)) await send('data: [DONE]\n\n')
    } else {
      await sendError('model_failed')
    }
  }
  // A failed settlement call never replays the model request.
  void transfer().catch(error => {
    gateway.report?.('transfer_error', { error: errorInfo(error) })
    return sendError('service_unavailable')
  }).finally(async () => {
    client.removeEventListener('abort', disconnect)
    transport.signal.removeEventListener('abort', disconnect)
    transport.close()
    await writer.close().catch(() => undefined)
  })
  return channel.readable
}
