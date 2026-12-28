import assert from 'node:assert/strict'
import test from 'node:test'
import worker from './index.mjs'

const recipient = 'alice@example.org'
const sender = 'noreply@example.org'

async function deliver(settings, to = recipient, auth = 'Bearer fixture', code = '123456') {
  const sent = []
  const env = {
    SERVICE_KEY: 'fixture', SENDER: sender, DELIVERY: 'restricted',
    MAIL: { async send(mail) { sent.push(mail); return { messageId: 'fixture' } } },
    ...settings,
  }
  const request = new Request('https://mail.example.org/login', {
    method: 'POST', headers: { authorization: auth }, body: JSON.stringify({ to, code }),
  })
  const reply = await worker.fetch(request, env)
  return { status: reply.status, sent }
}

test('未授权、缺收件人、错误地址或不合规验证码均不投递', async () => {
  const restricted = { RECIPIENT: recipient }
  assert.deepEqual(await deliver(restricted, recipient, ''), { status: 403, sent: [] })
  for (const result of [
    await deliver({}),
    await deliver(restricted, 'bob@example.org'),
    await deliver(restricted, recipient, 'Bearer fixture', 'abc'),
    await deliver({ DELIVERY: 'public' }, 'a@example.org,b@example.org'),
    await deliver({ DELIVERY: 'public', SENDER: '' }),
  ]) assert.deepEqual(result, { status: 400, sent: [] })
})

test('从绑定读取发件人，按配置选择指定收件人或公开投递', async () => {
  for (const [settings, to] of [
    [{ RECIPIENT: recipient }, recipient],
    [{ DELIVERY: 'public' }, 'bob@example.org'],
  ]) {
    const { status, sent } = await deliver(settings, to)
    assert.equal(status, 204)
    assert.equal(sent.length, 1)
    assert.equal(sent[0].from, sender)
    assert.equal(sent[0].to, to)
    assert.equal(sent[0].subject, 'Xenix 登录验证码')
  }
})

test('只允许指定邮箱和同一邮箱的加号地址', async () => {
  const settings = { EXTRA_RECIPIENT: 'checks@example.org' }
  assert.equal((await deliver(settings, 'checks+unique@example.org')).status, 204)
  assert.equal((await deliver(settings, 'checks+unique@other.example.org')).status, 400)
  assert.equal((await deliver(settings, 'checks-extra@example.org')).status, 400)
})
