import assert from 'node:assert/strict'
import test from 'node:test'
import worker from './index.mjs'

const recipient = 'alice@example.org'
const sender = 'noreply@example.org'

async function deliver(settings, to = recipient, auth = 'Bearer fixture', code = '123456') {
  const sent = []
  const env = {
    SERVICE_KEY: 'fixture', SENDER: sender,
    MAIL: { async send(mail) { sent.push(mail); return { messageId: 'fixture' } } },
    ...settings,
  }
  const request = new Request('https://mail.example.org/login', {
    method: 'POST', headers: { authorization: auth }, body: JSON.stringify({ to, code }),
  })
  const reply = await worker.fetch(request, env)
  const diagnostics = reply.status === 502 || reply.status === 429 ? await reply.json() : undefined
  return { status: reply.status, sent, ...(diagnostics && { diagnostics }) }
}

test('拒绝未授权请求、无效发件人、多收件人和不合规验证码', async () => {
  assert.deepEqual(await deliver({}, recipient, ''), { status: 403, sent: [] })
  for (const result of [
    await deliver({}, ''),
    await deliver({}, recipient, 'Bearer fixture', 'abc'),
    await deliver({}, 'a@example.org,b@example.org'),
    await deliver({ SENDER: '' }),
  ]) assert.deepEqual(result, { status: 400, sent: [] })
})

test('登录邮件按请求逐个送达不同域名和带标签的邮箱', async () => {
  for (const to of [recipient, 'bob@example.net', 'checks+unique@example.com']) {
    const { status, sent } = await deliver({}, to)
    assert.equal(status, 204)
    assert.equal(sent.length, 1)
    assert.equal(sent[0].from, sender)
    assert.equal(sent[0].to, to)
    assert.equal(sent[0].subject, 'Xenix 登录验证码')
  }
})

test('邮件渠道拒绝时返回可诊断的错误说明', async () => {
  const result = await deliver({ MAIL: { send() {
    throw Object.assign(new Error('请求过于频繁'), { code: 'E_RATE_LIMIT_EXCEEDED' })
  } } })
  assert.equal(result.status, 429)
  assert.equal(result.diagnostics.code, 'E_RATE_LIMIT_EXCEEDED')
  assert.equal(result.diagnostics.message, '请求过于频繁')
})
