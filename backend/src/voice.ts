import { randomUUID } from 'node:crypto'
import type { ClientRequest } from 'node:http'
import { WebSocket } from 'ws'
import { z } from 'zod'
import { transcriptionClientEvent, type transcriptionServerEvent } from '../contract'
import { charge, speechTariff, type RuntimeConfig } from './gateway-pricing'

type Admission = { id: string; owner: string; deadline: Date }
type Hooks = {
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

// Observe the HTTP handshake without taking over ws's rejection handling.
// The request closes on upgrade, independently of the length of the recording.
export function speechHandshake(report: Hooks['upstreamStatus']) {
  return (request: ClientRequest) => {
    const start = Date.now()
    let status = 0
    request.once('response', res => { status = res.statusCode ?? 0 })
    request.once('upgrade', res => { status = res.statusCode ?? 0 })
    request.once('close', () => report(status, Date.now() - start))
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
  let cancelled = false
  let timeout = setTimeout(() => void end('unavailable'), 10000)
  const reply = (value: z.infer<typeof transcriptionServerEvent>) => {
    if (client.readyState === WebSocket.OPEN) client.send(JSON.stringify(value))
  }
  async function end(error?: string) {
    if (phase === 'closed') return
    phase = 'closed'
    clearTimeout(timeout)
    up?.terminate()
    if (reservation) {
      // Silence can end successfully without any usage frames. Release immediately.
      // A partial duration on a failed connection is not a final receipt.
      const billed = audioBytes && !error ? seconds : undefined
      await hooks.settle(reservation, billed, cancelled, audioBytes ? 'missing_usage' : 'model_failed')
        .catch(() => undefined)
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
    const result = await hooks.admit(cost(secondsLimit), cost(1))
    if ('error' in result) return end(result.error)
    if (cancelled || client.readyState !== WebSocket.OPEN) return hooks.settle(result, undefined, true)
    reservation = result
    const ws = new WebSocket('wss://' + new URL(route.baseUrl).host + '/api-ws/v1/inference', {
      finishRequest: speechHandshake(hooks.upstreamStatus),
      headers: { Authorization: 'Bearer ' + route.apiKey }, handshakeTimeout: 8000, perMessageDeflate: false,
    })
    up = ws
    let reference: string | undefined
    ws.on('upgrade', response => {
      const id = response.headers['x-request-id']
      if (typeof id === 'string') reference = id
    })
    ws.on('error', () => void end('model_failed'))
    ws.on('close', () => void end('interrupted'))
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
      }).catch(() => end('service_unavailable'))
    })
    ws.on('message', data => {
      if (phase === 'closed') return
      try {
        const { header, payload } = upstreamEvent.parse(JSON.parse(data.toString()))
        if (header.task_id !== task) return void end('invalid_response')
        if (payload.usage) seconds = Math.max(seconds ?? 0, payload.usage.duration)
        if (header.event === 'task-started' && phase === 'connecting') {
          phase = 'ready'
          clearTimeout(timeout)
          timeout = setTimeout(() => void end('interrupted'), Math.max(1, result.deadline.getTime() - Date.now() - 5000))
          reply({ type: 'session.updated' })
        } else if (header.event === 'result-generated') {
          const sentence = payload.output?.sentence
          if (!sentence || sentence.heartbeat) return
          const item_id = String(sentence.sentence_id)
          if (sentence.sentence_end) reply({ type: 'conversation.item.input_audio_transcription.completed', item_id, transcript: sentence.text ?? '' })
          else reply({ type: 'conversation.item.input_audio_transcription.text', item_id, text: '', stash: sentence.text ?? '' })
        } else if (header.event === 'task-finished') void end()
        else if (header.event === 'task-failed') void end('model_failed')
      } catch { void end('invalid_response') }
    })
  }
  client.on('message', (raw, binary) => {
    try {
      if (binary) return void end('invalid_request')
      const event = transcriptionClientEvent.parse(JSON.parse(raw.toString()))
      if (phase === 'init' && event.type === 'session.update') {
        void connect(event.session.input_audio_transcription.corpus?.text ?? '').catch(() => end('service_unavailable'))
      } else if (phase !== 'ready') return void end('invalid_request')
      else if (event.type === 'session.finish') finish()
      else if (event.type === 'input_audio_buffer.append') {
        const pcm = Buffer.from(event.audio, 'base64')
        if (!pcm.length || pcm.length % 2 || pcm.toString('base64') !== event.audio) return void end('invalid_request')
        audioBytes += pcm.length
        if (audioBytes > secondsLimit * 32000) return void end('request_too_large')
        up!.send(pcm)
      } else void end('invalid_request')
    } catch { void end('invalid_request') }
  })
  const cancel = () => {
    cancelled = true
    if (phase === 'ready') finish()
    else if (phase !== 'stopping') void end('interrupted')
  }
  client.on('close', cancel)
  client.on('error', cancel)
  reply({ type: 'session.created' })
}
