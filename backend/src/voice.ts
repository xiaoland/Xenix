import { randomUUID } from 'node:crypto'
import type { ClientRequest } from 'node:http'
import { errorInfo } from './traces'
import { debuglog } from 'node:util'
import { WebSocket } from 'ws'
import { z } from 'zod'
import { transcriptionClientEvent, type transcriptionServerEvent } from '../contract'
import { charge, speechTariff, type RuntimeConfig } from './gateway-pricing'

const debug = debuglog('xenix-voice')
type Diagnose = (step: string, details: Record<string, unknown>) => void
type Admission = { id: string; owner: string; deadline: Date }
type Hooks = {
  diagnose: Diagnose
  upstreamStatus: (status: number, durationMs: number) => void
  admit: (budget: number, hold: number) => Promise<Admission | { error: string }>
  bind: (reservation: Admission, reference: string) => Promise<boolean>
  settle: (reservation: Admission, seconds: number | undefined, interrupted: boolean, failure?: 'model_failed' | 'missing_usage') => Promise<void>
}
const upstreamEvent = z.object({
  header: z.object({ event: z.string(), task_id: z.string() }),
  payload: z.object({
    usage: z.object({ duration: z.int32().nonnegative() }).nullish(),
    output: z.object({ sentence: z.object({
      sentence_id: z.int32().nonnegative(), text: z.string().nullish(),
      sentence_end: z.boolean().optional(), heartbeat: z.boolean().optional(),
    }).nullish() }).nullish(),
  }),
})

// Read the rejection body before closing. By default ws only reports the status code.
// The request closes on upgrade, independently of the length of the recording.
export function speechHandshake(report: Hooks['upstreamStatus'], diagnose: Diagnose) {
  return (request: ClientRequest, socket: WebSocket) => {
    const start = Date.now()
    let status = 0
    request.once('response', res => { status = res.statusCode ?? 0 })
    request.once('upgrade', res => { status = res.statusCode ?? 0 })
    request.once('close', () => report(status, Date.now() - start))
    socket.once('unexpected-response', (_, res) => {
      const { headers } = res
      let body = ''
      let length = 0
      res.setEncoding('utf8')
      res.on('data', (part: string) => {
        length += part.length
        if (body.length < 16384) body += part.slice(0, 16384 - body.length)
      })
      res.on('error', error => diagnose('response_error', { message: error.message }))
      res.once('close', () => {
        diagnose('http_rejected', {
          status: res.statusCode, statusText: res.statusMessage, response: body,
          truncated: body.length < length, complete: res.complete, retryAfter: headers['retry-after'],
          providerRequestId: headers['x-request-id'] ?? headers['x-acs-request-id'] ?? headers['request-id'],
        })
        socket.terminate()
      })
    })
    request.end()
  }
}

export function speechSession(client: WebSocket, runtime: RuntimeConfig, accountId: string, hooks: Hooks, secondsLimit: number) {
  const route = runtime.transcription!
  const rate = speechTariff(runtime, accountId)
  const cost = (audioSeconds: number) => charge(rate, { inputTokens: 0, outputTokens: 0, audioSeconds })
  const task = randomUUID().replaceAll('-', '')
  let phase: 'init' | 'connecting' | 'ready' | 'stopping' | 'closed' = 'init'
  let reservation: Admission | undefined
  let up: WebSocket | undefined
  let seconds: number | undefined
  let audioBytes = 0
  let frames = 0
  let sentences = 0
  const providerHost = new URL(route.baseUrl).host
  let rejected = false
  let reference: string | undefined
  const detail: Diagnose = (step, fields) => hooks.diagnose(step, {
    task, model: route.model, providerHost,
    phase, providerRequestId: reference, audioBytes, frames, sentences, seconds, ...fields,
  })
  let cancelled = false
  let timeout = setTimeout(() => void end('unavailable'), 10000)
  const reply = (value: z.infer<typeof transcriptionServerEvent>) => {
    if (client.readyState === WebSocket.OPEN) client.send(JSON.stringify(value))
  }
  async function end(error?: string) {
    if (phase === 'closed') return
    detail('finished', { error, cancelled })
    phase = 'closed'
    clearTimeout(timeout)
    up?.terminate()
    if (reservation) {
      // Silence can end successfully without any usage frames. Release immediately.
      // A partial duration on a failed connection is not a final receipt.
      const billed = audioBytes && !error ? seconds : undefined
      await hooks.settle(reservation, billed, cancelled, audioBytes ? 'missing_usage' : 'model_failed')
        .catch(error => detail('settlement_failed', { error: errorInfo(error) }))
    }
    if (error) cancelled = true
    if (error) reply({ type: 'error', error: { code: error } })
    else reply({ type: 'session.finished' })
    client.close()
  }
  function finish() {
    if (phase !== 'ready') return
    phase = 'stopping'
    if (!audioBytes) return void end()
    up!.send(JSON.stringify({ header: { action: 'finish-task', task_id: task, streaming: 'duplex' }, payload: { input: {} } }))
  }
  async function connect(context: string) {
    phase = 'connecting'
    detail('admission', { secondsLimit, sampleRate: 16000 })
    const result = await hooks.admit(cost(secondsLimit), cost(1))
    if ('error' in result) return end(result.error)
    if (cancelled || client.readyState !== WebSocket.OPEN) return hooks.settle(result, undefined, true)
    reservation = result
    const ws = new WebSocket('wss://' + providerHost + '/api-ws/v1/inference', {
      finishRequest: speechHandshake(hooks.upstreamStatus, (step, fields) => {
        if (step === 'http_rejected') rejected = true
        detail(step, fields)
      }),
      headers: { Authorization: 'Bearer ' + route.apiKey }, handshakeTimeout: 8000, perMessageDeflate: false,
    })
    up = ws
    ws.on('upgrade', response => {
      const id = response.headers['x-request-id']
      if (typeof id === 'string') reference = id
    })
    ws.on('error', (error: NodeJS.ErrnoException) => {
      if (phase === 'closed') return
      if (!rejected) detail('connection_error', { code: error.code, syscall: error.syscall, message: error.message })
      void end('model_failed')
    })
    ws.on('close', (code, reason) => {
      if (phase === 'closed') return
      detail('upstream_closed', { code, reason: reason.toString() })
      void end('interrupted')
    })
    ws.on('open', () => {
      const vocabulary = Object.fromEntries(context.split('\n').map(s => s.trim()).filter(Boolean).map(s => [s, 2]))
      if (!reference) return void end('missing_usage')
      void hooks.bind(result, reference).then(bound => {
        if (!bound || phase !== 'connecting') return end('service_unavailable')
        ws.send(JSON.stringify({
          header: { action: 'run-task', task_id: task, streaming: 'duplex' },
          payload: {
            task_group: 'audio', task: 'asr', function: 'recognition', model: route.model, input: {},
            parameters: { format: 'pcm', sample_rate: 16000, ...(context && { vocabulary }) },
          },
        }))
      }).catch(error => { detail('bind_failed', { error: errorInfo(error) }); return end('service_unavailable') })
    })
    ws.on('message', data => {
      if (phase === 'closed') return
      try {
        const message = JSON.parse(data.toString())
        // Failure envelopes can omit the success payload, including task-start failures.
        if (message?.header?.event === 'task-failed' || (message?.code && !message?.header?.event)) {
          detail('task_failed', { response: message })
          return void end('model_failed')
        }
        const { header, payload } = upstreamEvent.parse(message)
        if (header.task_id !== task) {
          detail('task_mismatch', { received: header.task_id })
          return void end('invalid_response')
        }
        if (payload.usage) seconds = Math.max(seconds ?? 0, payload.usage.duration)
        if (header.event === 'task-started' && phase === 'connecting') {
          phase = 'ready'
          detail('ready', {})
          clearTimeout(timeout)
          timeout = setTimeout(() => void end('interrupted'), Math.max(1, result.deadline.getTime() - Date.now() - 5000))
          reply({ type: 'session.updated' })
        } else if (header.event === 'result-generated') {
          const sentence = payload.output?.sentence
          if (!sentence || sentence.heartbeat) return
          const item_id = String(sentence.sentence_id)
          if (sentence.sentence_end) {
            sentences++
            debug('task=%s sentence=%s text=%j', task, item_id, sentence.text)
            reply({ type: 'conversation.item.input_audio_transcription.completed', item_id, transcript: sentence.text ?? '' })
          } else reply({ type: 'conversation.item.input_audio_transcription.text', item_id, text: '', stash: sentence.text ?? '' })
        } else if (header.event === 'task-finished') void end()
      } catch (error) {
        detail('invalid_response', { message: String(error), response: data.toString().slice(0, 16384) })
        void end('invalid_response')
      }
    })
  }
  function invalidClientFrame(reason: string, extra?: Record<string, unknown>) {
    detail('invalid_client_frame', { reason, ...extra })
    void end('invalid_request')
  }
  client.on('message', (raw, binary) => {
    try {
      if (binary) return invalidClientFrame('expected_json')
      const event = transcriptionClientEvent.parse(JSON.parse(raw.toString()))
      if (phase === 'init' && event.type === 'session.update') {
        void connect(event.session.input_audio_transcription.corpus?.text ?? '').catch(error => {
          detail('setup_failed', { error: errorInfo(error) })
          return end('service_unavailable')
        })
      } else if (phase !== 'ready') return invalidClientFrame('unexpected_phase', { type: event.type })
      else if (event.type === 'session.finish') finish()
      else if (event.type === 'input_audio_buffer.append') {
        const pcm = Buffer.from(event.audio, 'base64')
        if (!pcm.length || pcm.length % 2 || pcm.toString('base64') !== event.audio) {
          return invalidClientFrame('invalid_pcm16', { encodedLength: event.audio.length, bytes: pcm.length })
        }
        frames++
        audioBytes += pcm.length
        if (audioBytes > secondsLimit * 32000) return void end('request_too_large')
        up!.send(pcm)
      } else invalidClientFrame('unexpected_event', { type: event.type })
    } catch (error) { invalidClientFrame('parse_error', { error: errorInfo(error) }) }
  })
  const cancel = (info: Record<string, unknown>) => {
    if (phase !== 'closed') detail('client_disconnected', info)
    cancelled = true
    if (phase === 'ready') finish()
    else if (phase !== 'stopping') void end('interrupted')
  }
  client.on('close', (code, reason) => cancel({ code, reason: reason.toString() }))
  client.on('error', error => cancel({ error: errorInfo(error) }))
  reply({ type: 'session.created' })
}
