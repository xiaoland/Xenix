import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { endpoints, errorResponse, problems, problemType, streamEvent } from '../dist/contract.js'

export const examplePath = new URL('../contract/examples.json', import.meta.url)
export const recordExamples = process.env.XENIX_RECORD_CONTRACT_EXAMPLES === '1'
export const examples = recordExamples ? {} : JSON.parse(await readFile(examplePath, 'utf8'))
export const checked = new Map()
export const uuidFixture = '00000000-0000-4000-8000-000000000001'
export const tokenFixture = 'a'.repeat(42) + 'Y'
export const markedText = 'CONTENT_MUST_NOT_PERSIST_182D'
export const emailInput = (email, purpose = 'login') => ({
  purpose, identity: { kind: 'email', email },
})
export const chat = { model: 'chat', max_tokens: 4, messages: [{ role: 'user', content: markedText }] }
export const embed = { model: 'embedding', input: markedText }
const names = {
  responses: 'POST /v1/response-events',
  health: 'GET /healthz', me: 'GET /v1/me', challenge: 'POST /v1/auth/challenges',
  verify: 'POST /v1/auth/challenges/{id}/verify', callback: 'GET /v1/auth/wechat/callback',
  identityList: 'GET /v1/me/identities', unlink: 'DELETE /v1/me/identities/{id}',
  sessions: 'GET /v1/auth/sessions', signout: 'DELETE /v1/auth/session',
  otherSession: 'DELETE /v1/auth/sessions/{id}', allSessions: 'DELETE /v1/auth/sessions',
  wallet: 'GET /v1/wallet', entries: 'GET /v1/wallet/entries', usage: 'GET /v1/usage',
  conversation: 'GET /v1/usage/conversations/{id}',
  chat: 'POST /v1/chat/completions', embeddings: 'POST /v1/embeddings', request: 'GET /v1/ai/requests/{requestId}',
  checkout: 'POST /v1/billing/checkout', portal: 'POST /v1/billing/portal', webhook: 'POST /v1/billing/webhook',
  outbox: 'GET /__dev/auth/outbox/{id}', delivery: 'POST /__dev/auth/delivery/{kind}',
  wechatGet: 'GET /__dev/auth/wechat/authorize', wechatPost: 'POST /__dev/auth/wechat/authorize',
}
export const sample = (endpoint, label) => ({ sample: [names[endpoint], label] })

function comparable(value, key = '') {
  if (Array.isArray(value)) return value.map((item) => comparable(item))
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([field, entry]) => [field, comparable(entry, field)]))
  }
  if (typeof value !== 'string') return value
  const notice = comparableNotice(value, key)
  if (notice !== undefined) return notice
  if (/^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/.test(value)) return uuidFixture
  if (/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)) return '<time>'
  return comparableCredential(value, key) ?? comparableCallback(value, key) ?? value
}

function comparableNotice(value, key) {
  if (['sourceProof', 'targetProof'].includes(key)) return tokenFixture
  if (key === 'codeUrl' && value.startsWith('weixin://wxpay/bizpayurl?pr=TEST')) return '<test-qr>'
  if (key.startsWith('wechatpay-') && key !== 'wechatpay-serial') return '<' + key + '>'
  if (key === 'body' && value.includes('"resource_type":"encrypt-resource"')) return '<encrypted-notice>'
  if (key === 'date' && /^\d{4}-\d\d-\d\d$/.test(value)) return '<bill-date>'
  if (['cursor', 'nextCursor'].includes(key)) return '<cursor>'
  if (key === 'stripe-signature' && value.startsWith('t=')) return '<test-signature>'
}

function comparableCredential(value, key) {
  if (/^[\w-]{43}$/.test(value) && ['token', 'claimToken', 'proof', 'state', 'code'].includes(key)) return tokenFixture
  if (/^\d{6}$/.test(value) && key === 'code') return '123456'
  if (key === 'id' && /^\d+$/.test(value)) return '<ledger-entry>'
  if (key === 'reference' && value.startsWith('opening:0001:')) return 'opening:0001:' + uuidFixture
}

function comparableCallback(value, key) {
  if (value.startsWith('http://127.0.0.1:') && ['callbackUrl', 'authorizationUrl'].includes(key)) {
    const url = new URL(value)
    for (const key of ['state', 'code']) if (url.searchParams.has(key)) url.searchParams.set(key, tokenFixture)
    url.port = '8788'
    return url.href
  }
  if (value.startsWith('/v1/ai/requests/')) return '/v1/ai/requests/' + uuidFixture
}

function validateExample(endpoint, example) {
  if (example.status >= 400) {
    assert.deepEqual(errorResponse.parse(example.body), example.body)
    const code = endpoint.errors.find(code => problemType(code) === example.body.type)
    assert.ok(code, example.body.type)
    assert.equal(example.status, problems[code].status)
    assert.equal(example.body.title, problems[code].title)
    return
  }
  const schema = endpoint.responses[example.status]
  assert.ok(schema, String(example.status))
  assert.deepEqual(schema.parse(example.body), example.body)
  for (const section of ['headers', 'params', 'query', 'body']) {
    if (endpoint[section]) assert.equal(endpoint[section].safeParse(example.request[section] ?? {}).success, true, section)
  }
}

function verifyExample(name, label, actual) {
  const endpoint = endpoints[name]
  assert.ok(endpoint, name)
  validateExample(endpoint, actual)
  if (recordExamples) (examples[name] ??= {})[label] = actual
  const expected = examples[name]?.[label]
  assert.ok(expected, name + ' / ' + label)
  validateExample(endpoint, expected)
  assert.equal(actual.status, expected.status)
  assert.deepEqual(comparable(actual.request), comparable(expected.request), name + ' / ' + label + ' request')
  assert.deepEqual(comparable(actual.body), comparable(expected.body), name + ' / ' + label)
  assert.equal(actual.contentType, expected.contentType)
  assert.equal(actual.retryAfter, expected.retryAfter)
  assert.equal(actual.echoedRequestId !== undefined, expected.echoedRequestId !== undefined)
  if (actual.echoedRequestId) {
    assert.equal(actual.echoedRequestId, actual.request.headers?.['x-request-id'] ?? actual.request.params?.requestId)
    if (actual.status >= 400) assert.equal(actual.body.requestId, actual.echoedRequestId)
  }
  if (!checked.has(name)) checked.set(name, new Set())
  checked.get(name).add(label)
}

function parseEvents(text) {
  return text.trim().split(/\r?\n\r?\n/).filter(Boolean).map((frame) => {
    const lines = frame.split(/\r?\n/)
    const event = lines.find((line) => line.startsWith('event: '))?.slice(7)
    const data = lines.filter((line) => line.startsWith('data: ')).map((line) => line.slice(6)).join('\n')
    const obj = { ...(event ? { event } : {}), data: data === '[DONE]' ? data : JSON.parse(data) }
    assert.deepEqual(streamEvent.parse(obj), obj)
    return obj
  })
}

async function readResponse(res) {
  const type = res.headers.get('content-type')?.split(';')[0] ?? null
  const body = res.status === 204 ? null : type === 'text/event-stream'
    ? parseEvents(await res.text()) : ['application/json', 'application/problem+json'].includes(type) ? await res.json() : await res.text()
  return { type, body }
}

function validateExchange(path, { origin, options, sample, status, type, body, retry, res }) {
  const url = new URL(path, origin)
  const name = Object.keys(endpoints).find((key) => {
    const [method, route] = key.split(' ')
    return method === (options.method ?? 'GET') && new RegExp('^' + route.replace(/\{\w+\}/g, '[^/]+') + '$').test(url.pathname)
  })
  assert.ok(name, path)
  if (sample) assert.equal(sample[0], name)
  const template = name.split(' ')[1].split('/')
  const fields = url.pathname.split('/')
  const params = Object.fromEntries(template.map((key, index) => [key, fields[index]])
    .filter(([key]) => key.startsWith('{')).map(([key, value]) => [key.slice(1, -1), value]))
  const headers = {
    ...(options.token ? { authorization: 'Bearer ' + tokenFixture } : {}),
    ...(options.id ? { 'x-request-id': options.id } : {}),
    ...(options.proof ? { 'x-reauth-proof': tokenFixture } : {}),
    ...options.headers,
  }
  const request = {
    ...(Object.keys(params).length ? { params } : {}),
    ...(url.search ? { query: Object.fromEntries(url.searchParams) } : {}),
    ...(Object.keys(headers).length ? { headers } : {}),
    ...(options.body !== undefined ? { body: options.body } : {}),
  }
  const exchange = {
    request, status, contentType: type, body, ...(retry ? { retryAfter: Number(retry) } : {}),
    ...(res.headers.has('x-request-id') ? { echoedRequestId: res.headers.get('x-request-id') } : {}),
  }
  if (sample) verifyExample(name, sample[1], exchange)
  else validateExample(endpoints[name], exchange)
}

export function consumerHttp(origin) {
  async function fetchApi(path, options = {}) {
    const { method = 'GET', body, token, id, proof, headers, signal } = options
    return fetch(origin + path, {
      method, signal, headers: {
        ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: 'Bearer ' + token } : {}),
        ...(id ? { 'X-Request-ID': id } : {}),
        ...(proof ? { 'X-Reauth-Proof': proof } : {}),
        ...headers,
      },
      ...(body !== undefined ? { body: typeof body === 'string' ? body : JSON.stringify(body) } : {}),
    })
  }

  async function call(path, { status = 200, code, sample, ...options } = {}) {
    const res = await fetchApi(path, options)
    const { type, body } = await readResponse(res)
    assert.equal(res.status, status, path + ' ' + JSON.stringify(body))
    assert.equal(res.headers.get('cache-control'), 'no-store')
    if (code) assert.equal(body.type, problemType(code), path)
    if (res.status >= 400) {
      assert.equal(type, 'application/problem+json')
      assert.equal(body.status, res.status)
      assert.deepEqual(errorResponse.parse(body), body)
    }
    const retry = res.headers.get('retry-after')
    if (res.status === 429) assert.ok(/^\d+$/.test(retry))
    validateExchange(path, { origin, options, sample, status, type, body, retry, res })
    return body
  }

  const challenge = (input, options = {}) => call('/v1/auth/challenges', { method: 'POST', body: input, status: 201, ...options })
  const verify = (id, body, options = {}) => call('/v1/auth/challenges/' + id + '/verify', { method: 'POST', body, ...options })
  const outbox = (id, options = {}) => call('/__dev/auth/outbox/' + id, options)
  const wallet = (token) => call('/v1/wallet', { token })
  async function login(email, extra = {}) {
    const { challengeId } = await challenge(emailInput(email, 'login'))
    return verify(challengeId, { code: (await outbox(challengeId)).code, ...extra })
  }
  async function prove(token, identityId, scope) {
    const { challengeId } = await challenge({ purpose: 'reauth', identityId, scope }, { token })
    return (await verify(challengeId, { code: (await outbox(challengeId)).code }, { token })).proof
  }
  return { fetchApi, call, challenge, verify, outbox, wallet, login, prove }
}
