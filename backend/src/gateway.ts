import { and, eq } from 'drizzle-orm'
import { Hono, type Context } from 'hono'
import type { z } from 'zod'
import {
  chatChunk, chatRequest, chatResponse, embeddingRequest, embeddingResponse, embeddingUsage, modelUsage, requestId,
  type aiRequestResponse,
} from '../contract'
import type { Config } from './config'
import type { Database } from './db'
import { body, errorBody, fail, type Env } from './http'
import { aiRequests } from './schema'
import type { Clock } from './clock'
import { finish, recordUsage, reserve, validUsage, type AIRequest, type Operation, type Usage } from './wallet'

const responseLimit = 16 * 1024 * 1024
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

function tokenUsage(usage: { prompt_tokens: number; completion_tokens?: number }) {
  return { inputTokens: usage.prompt_tokens, outputTokens: usage.completion_tokens ?? 0 }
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

// The limit applies to decompressed bytes and to each SSE event retained in memory.
async function* decoded(body: ReadableStream<Uint8Array>) {
  const reader = body.getReader()
  const decoder = new TextDecoder('utf-8', { fatal: true })
  let size = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (size > responseLimit) throw new Error('Upstream response exceeded its limit')
      yield decoder.decode(value, { stream: true })
    }
    yield decoder.decode()
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

async function* sseData(body: ReadableStream<Uint8Array>) {
  let buffer = ''
  let data = ''
  for await (const text of decoded(body)) {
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

async function jsonResponse(body: ReadableStream<Uint8Array>) {
  let text = ''
  for await (const chunk of decoded(body)) text += chunk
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

  async function terminal(request: AIRequest, usage: Usage | undefined, interrupted: boolean, failure: Failure) {
    if (usage && !await recordUsage(db, request, usage, interrupted, clock)) return
    return finish(db, request, clock, failure)
  }

  function stream(
    upstream: ReadableStream<Uint8Array>, request: AIRequest, client: AbortSignal,
    transport: ReturnType<typeof transportSignal>,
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
      let forwarded = false
      let finishedChoice = false
      let done = false
      let usage: Usage | undefined
      let usageFrame: z.infer<typeof chatChunk> | undefined
      let failure: Failure = 'missing_usage'
      try {
        for await (const data of sseData(upstream)) {
          if (data === '[DONE]') {
            done = true
            break
          }
          const decodedFrame: unknown = JSON.parse(data)
          const frame = chatChunk.safeParse(overlayModel(decodedFrame, 'chat'))
          if (!frame.success) {
            // Model error bodies stay inside the upstream transport.
            const claimsUsage = typeof decodedFrame === 'object' && decodedFrame !== null
              && 'usage' in decodedFrame && decodedFrame.usage !== null
            if (claimsUsage) usage = undefined
            failure = claimsUsage ? 'invalid_usage' : 'model_failed'
            break
          }
          const choice = frame.data.choices[0]
          if (frame.data.usage) {
            const parsedUsage = tokenUsage(frame.data.usage)
            if (usage || choice || !validUsage(request, parsedUsage)) {
              usage = undefined
              failure = 'invalid_usage'
              break
            }
            usage = parsedUsage
            usageFrame = frame.data
            continue
          }
          if (choice) {
            if (usage || finishedChoice) {
              usage = undefined
              failure = 'invalid_usage'
              break
            }
            finishedChoice = choice.finish_reason !== null
          }
          const sent = await send(`data: ${JSON.stringify(frame.data)}\n\n`)
          if (sent && choice && usableOutput(choice.delta)) forwarded = true
        }
      } catch {
        failure = 'model_failed'
      }

      const completed = done && finishedChoice && connected
      const eligible = completed || forwarded
      const result = await terminal(request, eligible ? usage : undefined, !completed, failure)
      if (completed && usage && result?.state === 'settled' && result.outcome === 'completed') {
        if (await send(`data: ${JSON.stringify(usageFrame)}\n\n`)) await send('data: [DONE]\n\n')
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

  async function proxy(
    c: Context<Env>, operation: Operation,
  ) {
    const id = requestId.safeParse(c.req.header('X-Request-ID'))
    if (!id.success) return fail(c, 'invalid_request')
    c.header('X-Request-ID', id.data)
    const account = c.get('account')
    const statusUrl = `/v1/ai/requests/${id.data}`
    const model = upstreamModel(config, operation)
    const parsed = operation === 'chat' ? await body(c, chatRequest) : await body(c, embeddingRequest)
    if (!parsed.success) return fail(c, 'invalid_request')
    if (!model) {
      if (await acceptedRequest(db, account.id, id.data)) return fail(c, 'request_already_accepted', { statusUrl })
      return fail(c, 'model_unavailable')
    }
    const payload = parsed.data
    const upstream = { ...payload, model }
    const chat = 'messages' in payload ? payload : undefined
    const wantsStream = chat?.stream === true
    const outputLimit = chat ? chat.max_tokens ?? chat.max_completion_tokens ?? config.AI_MAX_OUTPUT_TOKENS : 0
    if (outputLimit > config.AI_MAX_OUTPUT_TOKENS) return fail(c, 'request_too_large')
    // Byte-based upper bound for text tokenization, plus framing overhead for message/embedding items.
    const items = chat ? chat.messages.length + (chat.tools?.length ?? 0)
      : 'input' in payload && Array.isArray(payload.input) ? payload.input.length : 1
    const inputLimit = Buffer.byteLength(JSON.stringify(payload)) + 32 + items * 16
    if (inputLimit > config.AI_MAX_INPUT_TOKENS) return fail(c, 'request_too_large')
    if (chat) {
      Object.assign(upstream, { stream: wantsStream })
      delete (upstream as Partial<typeof chat>).max_tokens
      delete (upstream as Partial<typeof chat>).max_completion_tokens
      delete (upstream as Partial<typeof chat>).stream_options
      Object.assign(upstream, { [config.AI_OUTPUT_PARAMETER]: outputLimit })
      if (wantsStream) Object.assign(upstream, { stream_options: { include_usage: true } })
    }
    const client = c.req.raw.signal
    const admission = await reserve(db, {
      accountId: account.id, sessionId: account.sessionId, requestId: id.data, operation, inputLimit, outputLimit,
      leaseMs: config.AI_TIMEOUT_MS + 5000, concurrency: config.AI_MAX_CONCURRENT,
    }, clock)
    if (admission.replay) return fail(c, 'request_already_accepted', { statusUrl })
    if (admission.error) return fail(c, admission.error)
    const request = admission.request
    const transport = transportSignal(client, Math.max(0, request.deadline.getTime() - clock().getTime() - 5000),
      config.AI_DISCONNECT_GRACE_MS)
    const path = operation === 'chat' ? '/chat/completions' : '/embeddings'
    const response = client.aborted ? undefined : await fetch(`${config.MODEL_API_URL!.replace(/\/+$/, '')}${path}`, {
      method: 'POST', redirect: 'error', signal: transport.signal,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${config.MODEL_API_KEY}` },
      body: JSON.stringify(upstream),
    }).catch(() => undefined)
    if (!response?.ok || !response.body) {
      transport.close()
      await response?.body?.cancel().catch(() => undefined)
      await terminal(request, undefined, true, 'model_failed')
      return fail(c, 'model_failed')
    }
    if (wantsStream) {
      if (!response.headers.get('Content-Type')?.toLowerCase().startsWith('text/event-stream')) {
        transport.close()
        await response.body.cancel().catch(() => undefined)
        await terminal(request, undefined, true, 'model_failed')
        return fail(c, 'model_failed')
      }
      return c.body(stream(response.body, request, client, transport), 200, {
        'Content-Type': 'text/event-stream; charset=utf-8', 'X-Accel-Buffering': 'no',
      })
    }

    const raw = await jsonResponse(response.body).catch(() => undefined)
    transport.close()
    const value = overlayModel(raw, operation)
    const output = operation === 'chat' ? chatResponse.safeParse(value) : embeddingResponse.safeParse(value)
    if (!output.success || client.aborted) {
      const usage = typeof raw === 'object' && raw !== null && 'usage' in raw ? raw.usage : undefined
      const usageSchema = operation === 'chat' ? modelUsage : embeddingUsage
      const reason = raw && usage == null ? 'missing_usage'
        : usage != null && !usageSchema.safeParse(usage).success ? 'invalid_usage' : 'model_failed'
      await terminal(request, undefined, true, reason)
      return fail(c, 'model_failed')
    }
    const result = output.data
    if ('data' in result && (
      result.data.length !== ('input' in payload && Array.isArray(payload.input) ? payload.input.length : 1)
      || new Set(result.data.map((item) => item.index)).size !== result.data.length
      || result.data.some((item) => item.index >= result.data.length || item.embedding.length !== config.EMBEDDING_DIMENSIONS)
    )) {
      await terminal(request, undefined, true, 'model_failed')
      return fail(c, 'model_failed')
    }
    const usage = tokenUsage(result.usage)
    if (!validUsage(request, usage)) {
      await terminal(request, undefined, true, 'invalid_usage')
      return fail(c, 'model_failed')
    }
    const finished = await terminal(request, usage, false, 'model_failed')
    return finished?.state === 'settled' ? c.json(result) : fail(c, 'model_failed')
  }

  routes.post('/chat/completions', (c) => proxy(c, 'chat'))
  routes.post('/embeddings', (c) => proxy(c, 'embedding'))
  routes.get('/ai/requests/:requestId', async (c) => {
    const id = requestId.safeParse(c.req.param('requestId'))
    if (!id.success) return fail(c, 'not_found')
    c.header('X-Request-ID', id.data)
    const request = await acceptedRequest(db, c.get('account').id, id.data)
    return request ? c.json(requestSummary(request)) : fail(c, 'not_found')
  })

  return routes
}
