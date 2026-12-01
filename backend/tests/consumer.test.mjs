import assert from 'node:assert/strict'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { randomUUID } from 'node:crypto'
import { spawn } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { test } from 'node:test'

test('account, ledger, model streaming and session revocation through the built service', async (t) => {
  assert.ok(process.env.DATABASE_URL, 'Use a disposable migrated PostgreSQL database')
  let shouldReject = false
  let modelRequest
  const upstream = createServer(async (request, response) => {
    const chunks = []
    for await (const chunk of request) chunks.push(chunk)
    modelRequest = { headers: request.headers, payload: JSON.parse(Buffer.concat(chunks)) }
    if (shouldReject) {
      response.writeHead(503).end()
      return
    }
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    response.end('data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"inspect_data","arguments":"{}"}}]}}]}\n\ndata: [DONE]\n\n')
  }).listen(0, '127.0.0.1')
  await once(upstream, 'listening')
  t.after(() => upstream.close())

  const server = spawn(process.execPath, ['dist/server.js'], {
    env: {
      ...process.env, HOST: '127.0.0.1', PORT: '18188', FREE_CREDITS: '1',
      SIGNUP_INVITE_CODE: 'test-invitation',
      MODEL_API_URL: `http://127.0.0.1:${upstream.address().port}/v1`,
      MODEL_API_KEY: 'server-only-test-key', CHAT_MODEL: 'example-upstream-model',
    },
    stdio: ['ignore', 'pipe', 'inherit'],
  })
  t.after(() => server.kill())
  const url = 'http://127.0.0.1:18188'
  let ready
  for (let attempt = 0; attempt < 100; attempt += 1) {
    ready = await fetch(`${url}/healthz`).catch(() => undefined)
    if (ready?.ok) break
    await delay(50)
  }
  assert.equal(ready?.status, 200)
  server.stdout.resume()

  const call = (path, method, body, token) => fetch(`${url}/v1/${path}`, {
    method,
    headers: {
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    ...(body ? { body: JSON.stringify(body) } : {}),
  })
  const email = `xenix-test+${randomUUID()}@example.com`
  const password = 'test-only-password'
  assert.equal((await call('me', 'GET')).status, 401)
  assert.equal((await call('auth/register', 'POST', { email, password })).status, 403)
  const created = await call('auth/register', 'POST', { email, password, inviteCode: 'test-invitation' })
  assert.equal(created.status, 201)
  const { token } = await created.json()
  assert.equal((await (await call('me', 'GET', null, token)).json()).credits, 1)

  const chat = {
    model: 'chat', stream: true, messages: [{ role: 'user', content: 'Inspect the data' }],
    tools: [{ type: 'function', function: { name: 'inspect_data', parameters: {} } }],
  }
  shouldReject = true
  assert.equal((await call('chat/completions', 'POST', chat, token)).status, 502)
  assert.equal((await (await call('me', 'GET', null, token)).json()).credits, 1)

  shouldReject = false
  const outcomes = await Promise.all([
    call('chat/completions', 'POST', chat, token), call('chat/completions', 'POST', chat, token),
  ])
  assert.deepEqual(outcomes.map((response) => response.status).sort(), [200, 402])
  assert.match(await outcomes.find((response) => response.ok).text(), /tool_calls/)
  assert.equal(modelRequest.payload.model, 'example-upstream-model')
  assert.deepEqual(modelRequest.payload.tools, chat.tools)
  assert.equal(modelRequest.headers.authorization, 'Bearer server-only-test-key')
  assert.equal((await (await call('me', 'GET', null, token)).json()).credits, 0)

  assert.equal((await call('auth/session', 'DELETE', null, token)).status, 204)
  assert.equal((await call('me', 'GET', null, token)).status, 401)
  assert.equal((await call('auth/login', 'POST', { email, password })).status, 200)
})
