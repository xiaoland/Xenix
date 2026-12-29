import { createServer } from 'node:http'
import { setTimeout as delay } from 'node:timers/promises'
import { markedText } from './consumer-http.mjs'

export const localSecret = 'whsec_test_fixture'
export const stripeCheckout = 'https://checkout.stripe.com/test-fixture'
export const stripePortal = 'https://billing.stripe.com/test-fixture'

const chunk = (choice, usage) => JSON.stringify({
  id: 'chatcmpl_test', object: 'chat.completion.chunk', created: 100,
  model: 'private-upstream-chat', choices: choice ? [{ index: 0, ...choice }] : [],
  ...(usage ? { usage } : {}),
})
const usage = { prompt_tokens: 2, completion_tokens: 2, total_tokens: 4 }

function isStripePath(url) {
  return url?.startsWith('/v1/checkout/') || url?.startsWith('/v1/refunds')
    || url?.startsWith('/v1/billing_portal/') || url?.startsWith('/v1/subscriptions/')
}

function stripeRequest(req, res, send, payload, { stripeTraffic, stripeSessions, stripeRefunds, subscribed }) {
  const { url } = req
  stripeTraffic.push({ url, form: payload, key: req.headers['idempotency-key'] })
  const form = new URLSearchParams(payload)
  const orderId = form.get('metadata[xenixOrderId]')
  const list = (collection) => send({ object: 'list', data: [...collection.values()], has_more: false })
  if (url.startsWith('/v1/checkout/sessions?')) return list(stripeSessions)
  if (url.startsWith('/v1/refunds?')) return list(stripeRefunds)
  if (url === '/v1/checkout/sessions' && orderId) {
    const id = 'cs_' + orderId
    const session = { id, metadata: { xenixOrderId: orderId }, mode: form.get('mode'), payment_status: 'unpaid',
      client_reference_id: form.get('client_reference_id'), currency: form.get('line_items[0][price_data][currency]'),
      amount_total: Number(form.get('line_items[0][price_data][unit_amount]')), url: stripeCheckout }
    stripeSessions.set(id, session)
    return send(session)
  }
  if (url.startsWith('/v1/checkout/sessions/cs_') && !url.includes('/line_items')) {
    const session = stripeSessions.get(url.split('/')[4])
    if (url.endsWith('/expire')) session.status = 'expired'
    return send(session)
  }
  if (url === '/v1/refunds' && orderId) {
    const xenixRefundId = form.get('metadata[xenixRefundId]')
    const row = { id: 're_' + xenixRefundId, metadata: { xenixOrderId: orderId, xenixRefundId },
      amount: Number(form.get('amount')), currency: 'cny', payment_intent: form.get('payment_intent'), status: 'pending' }
    stripeRefunds.set(row.id, row)
    return send(row)
  }
  if (url.startsWith('/v1/refunds/re_')) return send(stripeRefunds.get(url.split('/').at(-1)))
  if (url.includes('/line_items')) return send({ object: 'list', data: [{ price: { id: 'price_topup' }, quantity: 1 }] })
  if (url === '/v1/checkout/sessions') return send({ url: stripeCheckout })
  if (url === '/v1/billing_portal/sessions') return send({ url: stripePortal })
  const sub = subscribed.get(url.split('/').at(-1))
  if (sub) return send(sub)
  return res.writeHead(404).end()
}

function modelRequest(req, res, send, payload, { upstreamTraffic, mode }) {
  const { url } = req
  const body = JSON.parse(payload)
  upstreamTraffic.push({ url, body, auth: req.headers.authorization })
  if (mode === 'throttle') return res.writeHead(429, { 'x-request-id': 'quota-fixture', 'retry-after': '30' }).end(markedText + '_UPSTREAM_QUOTA')
  if (mode === 'unavailable') return res.writeHead(503).end(markedText + '_UPSTREAM_ERROR')
  if (url === '/v1/embeddings') {
    const input = Array.isArray(body.input) ? body.input : [body.input]
    return send({
      object: 'list', model: body.model,
      data: input.map((_, index) => ({ object: 'embedding', index, embedding: mode === 'bad-dimensions' ? [0.2] : [0.1, 0.2] })),
      usage: { prompt_tokens: 2, total_tokens: 2 },
    })
  }
  if (body.stream) return modelStream(res, mode)
  const completion = {
    id: 'chatcmpl_test', object: 'chat.completion', model: body.model, created: 100,
    choices: [{ index: 0, message: { role: 'assistant', content: 'model response' }, finish_reason: 'stop' }],
    ...(mode === 'missing' ? {} : { usage }),
  }
  if (mode === 'json-hang') return res.writeHead(200, { 'Content-Type': 'application/json' }).write(JSON.stringify(completion))
  return send(completion)
}

const finalUsage = chunk(null, usage)
const usageSequences = {
  missing: [],
  'slow-missing': [],
  'over-budget': [chunk(null, { prompt_tokens: 2, completion_tokens: 500, total_tokens: 502 })],
  'duplicate-usage': [finalUsage, finalUsage],
  'late-output': [finalUsage, chunk({ delta: { content: 'late' }, finish_reason: null })],
}

async function modelStream(res, mode) {
  res.writeHead(200, { 'Content-Type': 'text/event-stream' })
  if (mode === 'empty') return res.end('data: ' + finalUsage + '\r\n\r\n')
  res.write(': fake upstream\r\n\r\ndata: ' + chunk({
    delta: { tool_calls: [{ index: 0, id: 'call_fixture', type: 'function', function: { name: 'inspect', arguments: '{}' } }] },
    finish_reason: null,
  }) + '\r\n\r\n')
  if (mode === 'hang') return
  if (mode === 'slow' || mode === 'slow-missing') await delay(150)
  if (mode === 'truncated') {
    await delay(30)
    res.destroy()
    return
  }
  res.write('data: ' + chunk({ delta: {}, finish_reason: 'stop' }) + '\n\n')
  for (const frame of usageSequences[mode] ?? [finalUsage]) res.write('data: ' + frame + '\n\n')
  if (mode === 'usage-then-truncated') {
    await delay(30)
    res.destroy()
    return
  }
  res.end('data: [DONE]\n\n')
}

export function fakeModelAndBilling() {
  const data = { upstreamTraffic: [], subscribed: new Map(), stripeTraffic: [], stripeSessions: new Map(), stripeRefunds: new Map() }
  let mode = 'normal'
  const server = createServer(async (req, res) => {
    let payload = ''
    for await (const chunk of req) payload += chunk
    const send = (value) => res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(value))
    if (isStripePath(req.url)) return stripeRequest(req, res, send, payload, data)
    return modelRequest(req, res, send, payload, { upstreamTraffic: data.upstreamTraffic, mode })
  }).listen(0, '127.0.0.1')
  return { server, ...data, mode: (value) => { mode = value } }
}
