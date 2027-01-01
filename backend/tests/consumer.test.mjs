import { responseAnalysis } from './response-analysis.mjs'
import { checkAnalytics, checkReconciliation, checkBackfill, checkBudgets, checkHistory, checkInstalledSchema } from './governance.mjs'
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { challengeSource, loadConfig, planUpstream, pnvsSms } from '../dist/test-support.js'
import { finish, reserve } from '../dist/test-support.js'
import { commerceTests } from './commerce.mjs'
import { consumerFixture } from './consumer-fixture.mjs'
import { accountLifecycle, registrationRisk, accessList, legacyMigration, loginDelivery, wechatCallback, identityAndSessions, revocationDuringAdmission } from './consumer-auth.mjs'
import { modelRequests, interruptedStreams, walletSettlement } from './consumer-ai.mjs'
import { legacyStripe, stripeOrders } from './consumer-stripe.mjs'
import { productionContracts, runtimeRecovery } from './consumer-runtime.mjs'
import { hostedPrecharge, hostedEstimates } from './precharge.mjs'
import { splitLedger } from './split-ledger.mjs'

test('多地址连接失败时保留每次尝试的目标、原因和系统错误码', async () => {
  const { errorInfo } = await import('../dist/test-support.js')
  const attempts = ['ETIMEDOUT', 'ECONNREFUSED'].map((code, i) =>
    Object.assign(new Error(code), { code, syscall: 'connect', address: '192.0.2.' + (i + 1), port: 443 }))
  const failure = new AggregateError(attempts, '')
  const saved = JSON.parse(JSON.stringify(errorInfo(failure)))
  assert.deepEqual(saved.errors.map(e => [e.syscall, e.code, e.address, e.port]), [
    ['connect', 'ETIMEDOUT', '192.0.2.1', 443], ['connect', 'ECONNREFUSED', '192.0.2.2', 443],
  ])
})

test('语音客户端失败可区分二进制帧、解析失败和时序错误', async () => {
  const { EventEmitter } = await import('node:events')
  const { speechSession } = await import('../dist/test-support.js')
  for (const [message, binary, reason] of [
    ['abc', true, 'expected_json'], ['{', false, 'parse_error'],
    ['{"type":"session.finish"}', false, 'unexpected_phase'],
  ]) {
    const events = []
    const socket = Object.assign(new EventEmitter(), { close() {} })
    speechSession(socket, { transcription: { baseUrl: 'https://test.invalid', perSecond: 0.001 },
      assignments: {}, groups: { default: 1.2 } }, 'client', {
      diagnose: (step, detail) => events.push({ step, ...detail }),
    }, 60)
    socket.emit('message', Buffer.from(message), binary)
    assert.equal(events[0].step, 'invalid_client_frame')
    assert.equal(events[0].reason, reason)
    assert.equal(events[1].error, 'invalid_request')
  }
})

test('语音握手只报告一次上游状态和时长，保留 WebSocket 失败行为', async t => {
  const { createServer } = await import('node:http')
  const { WebSocket, WebSocketServer } = await import('ws')
  const { speechHandshake } = await import('../dist/test-support.js')
  const rejection = JSON.stringify({ code: 'AccessDenied', message: '模型不可用' })
  const server = createServer()
  const sockets = new WebSocketServer({ noServer: true })
  t.after(() => { sockets.close(); server.close() })
  server.on('upgrade', (req, socket, head) => {
    if (req.url === '/101') sockets.handleUpgrade(req, socket, head, ws => ws.close())
    else if (req.url === '/403') socket.end('HTTP/1.1 403 Forbidden\r\nX-Request-Id: upstream-7\r\n' +
      'Content-Length: ' + Buffer.byteLength(rejection) + '\r\n\r\n' + rejection)
    else socket.destroy()
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  for (const expected of [101, 403, 0]) {
    const events = []
    const diagnostics = []
    const logged = Promise.withResolvers()
    let failed = false
    const client = new WebSocket('ws://127.0.0.1:' + server.address().port + '/' + expected, {
      finishRequest: speechHandshake((...fields) => { events.push(fields); logged.resolve() },
        (step, fields) => diagnostics.push({ step, ...fields })),
    })
    client.on('error', () => { failed = true })
    await Promise.all([logged.promise, new Promise(resolve => client.once('close', resolve))])
    assert.equal(failed, expected !== 101)
    if (expected === 403) {
      assert.equal(diagnostics[0].step, 'http_rejected')
      assert.equal(diagnostics[0].providerRequestId, 'upstream-7')
      assert.equal(diagnostics[0].response, rejection)
      assert.equal(diagnostics[0].truncated, false)
    } else assert.deepEqual(diagnostics, [])
    assert.equal(events.length, 1)
    assert.equal(events[0].length, 2)
    assert.equal(events[0][0], expected)
    assert.ok(Number.isInteger(events[0][1]) && events[0][1] >= 0)
  }
})

test('测试库忽略业务连接，允许本地动态端口，拒绝外部主机和连接覆盖参数', async () => {
  const { testDatabase } = await import('../dist/test-support.js')
  const DATABASE_URL = 'postgres://example.org/live'
  assert.equal(testDatabase({ DATABASE_URL }).href, testDatabase({}).href)
  const local = 'postgresql://localhost:34567/temporary'
  assert.equal(testDatabase({ DATABASE_URL, XENIX_TEST_DATABASE_URL: local }).href, local)
  for (const value of [DATABASE_URL, local + '?host=example.org']) {
    assert.throws(() => testDatabase({ XENIX_TEST_DATABASE_URL: value }))
  }
})

test('仅显式信任的本机反代可提供单一的来源 IP', () => {
  const ip = '203.0.113.8'
  assert.equal(challengeSource('::ffff:127.0.0.1', ip, true), ip)
  assert.equal(challengeSource('::1', '2001:db8::1', true), '2001:db8::1')
  assert.equal(challengeSource('127.0.0.1', ip, false), '127.0.0.1')
  assert.equal(challengeSource('127.0.0.1', ip + ', 10.0.0.1', true), '127.0.0.1')
  assert.equal(challengeSource('192.0.2.3', ip, true), '192.0.2.3')
  assert.throws(() => loadConfig({ DATABASE_URL: 'postgres://localhost/db', HOST: '0.0.0.0', TRUST_LOCAL_PROXY: 'true' }), /loopback/)
})

test('按模型的真实上限预占，长中文提示不按 UTF-8 字节数拒绝', () => {
  const cfg = loadConfig({ DATABASE_URL: 'postgres://localhost/db', AI_MAX_INPUT_TOKENS: '1000000', AI_MAX_OUTPUT_TOKENS: '393216' })
  const payload = { model: 'chat', messages: [{ role: 'user', content: '中'.repeat(340000) }] }
  const plan = planUpstream(cfg, 'model', payload)
  assert.equal(plan.inputLimit, 1000000)
  assert.equal(plan.upstream.max_tokens, 393216)
  assert.equal(planUpstream(cfg, 'model', { ...payload, max_completion_tokens: 4097 }).upstream.max_tokens, 4097)
  assert.equal(planUpstream(cfg, 'model', { ...payload, max_tokens: 393217 }), undefined)
  const embedding = { ...cfg, AI_MAX_INPUT_TOKENS: 8192, EMBEDDING_BATCH_SIZE: 10 }
  assert.equal(planUpstream(embedding, 'embed', { input: Array(10).fill('中'.repeat(4096)) }).inputLimit, 81920)
  assert.equal(planUpstream(embedding, 'embed', { input: Array(11).fill('a') }), undefined)
})

test('PNVS 投递失败保留渠道错误说明和平台请求编号', async () => {
  const sender = pnvsSms({ roleName: 'test', signName: '测试', templateCode: '100001' }, {
    async sendSmsVerifyCode() {
      return { statusCode: 200, body: { success: false, code: 'Limit', message: '超出发送频率', requestId: 'pnvs-id' } }
    },
  })
  const response = await sender.send({ subject: '+8613000000000', challengeId: 'test', code: '012345' })
  assert.equal(response.result, 'unavailable')
  assert.equal(response.detail.providerRequestId, 'pnvs-id')
  assert.equal(response.detail.message, '超出发送频率')
})

test('PNVS 为每个手机号投递各自的挑战，禁用重试与验证码回传', async () => {
  const sent = []
  const sender = pnvsSms({ roleName: 'fixture', signName: '测试', templateCode: '100001' }, {
    async sendSmsVerifyCode(request) {
      sent.push(request)
      return { body: { code: 'OK', success: true } }
    },
  })
  const delivery = { subject: '+8613000000000', code: '012345', challengeId: 'test' }
  assert.equal((await sender.send(delivery)).result, 'accepted')
  assert.equal((await sender.send({ ...delivery, subject: '+8613000000001', challengeId: 'next' })).result, 'accepted')
  assert.deepEqual(sent.map(r => [r.phoneNumber, r.outId]), [['13000000000', 'test'], ['13000000001', 'next']])
  assert.deepEqual(JSON.parse(sent[0].templateParam), { code: delivery.code, min: '5' })
  assert.equal(sent[0].autoRetry, 0)
  assert.equal(sent[0].returnVerifyCode, false)
})

test('消费后端通过隔离 PostgreSQL、真实 HTTP 与本地上游验收', { timeout: 150_000 }, async (t) => {
  const fixture = await consumerFixture(t)
  await t.test('0000 迁移保留历史、吊销旧会话，认领须双重证明', () => legacyMigration(fixture))
  await t.test('实际迁移后的表、列和可空约束与最新模型快照一致', () => checkInstalledSchema(fixture))
  await t.test('邮箱与短信验证码、重发、失败及尝试上限', () => loginDelivery(fixture))
  await t.test('账号停用、恢复与注销保留账本及登录时所示版本', () => accountLifecycle(fixture))
  await t.test('可选账号名单覆盖发码、在途验证码和已登录会话', () => accessList(fixture))
  await t.test('域名热更新、同设备并发注册、跨机登录、客服解绑与重复赠额', () => registrationRisk(fixture))
  await t.test('共享出口下不同收件人互不占用配额，切换 IP 仍受同一收件人重发限制', async () => {
    const input = i => ({ purpose: 'login', identity: { kind: 'email', email: 'nat' + i + '@example.com' } })
    for (let i = 0; i < 31; i++) await fixture.challenge(input(i))
    await fixture.challenge(input(0), { headers: { 'X-Forwarded-For': '192.0.2.200' }, status: 429, code: 'rate_limited' })
  })
  await t.test('并发迁移、历史文件或时间戳漂移时拒绝执行', () => checkHistory(fixture))
  await t.test('跨目标的并发短信预算、停发及跨日复位', () => checkBudgets(fixture))
  await t.test('微信领取凭据、回调单次消费、拒绝、取消与 provider 故障', () => wechatCallback(fixture))
  await t.test('身份绑定与解绑、二次验证用途及三类会话撤销', () => identityAndSessions(fixture))
  await t.test('请求已鉴权但仍在等待账号锁时撤销会话，不产生预占', () => revocationDuringAdmission(fixture))
  await t.test('模型 JSON、工具流、请求去重、用量、积分流水及内容隔离', () => modelRequests(fixture))
  await t.test('流中断后有证据结算，缺用量、超预算和失败释放', () => interruptedStreams(fixture))
  await t.test('分离网关必须通过私网与会话鉴权，预占和结算按账号隔离', () => splitLedger(fixture))
  await t.test('按原始费率证据独立回填，仅处理遗留行，允许重跑', () => checkBackfill(fixture))
  await t.test('并发预占、按最早到期扣款、预占跨到期、重试与恢复', () => walletSettlement(fixture))
  await t.test('Stripe 结账与门户可用，签名和旧流水去重接入新钱包', () => legacyStripe(fixture))
  const restart = await commerceTests(t, { ...fixture, commerce: fixture.application.commerce, reserve, finish })
  await t.test('Stripe SDK 对本地回环替身执行统一支付、关单、退款和账单操作', () => stripeOrders(fixture))
  await t.test('预扣即时入账、差额退款、免预扣与网关掉线后幂等恢复', () => hostedPrecharge(fixture))
  await t.test('托管网关只为有效输出估算，支持合并用量帧和明确失败退款', () => hostedEstimates(fixture))
  await t.test('独立分析视图聚合与业务账本一致，不包含用户与交易标识', () => checkAnalytics(fixture))
  await t.test('仅用口径一致的已结束账期计算差额，余额、缺失和异常不可当作已对平', () => checkReconciliation(fixture))
  await t.test('复核每轮回答的多次扣费与后续行为，跨账号不串联，清理正文保留账本', () => responseAnalysis(fixture))
  await t.test('生产双重禁用和样例覆盖', () => productionContracts(fixture))
  await t.test('构建入口启动后自动恢复超期预占并清理过期会话', () => runtimeRecovery(fixture, restart))
})

test('OTel 业务 Span 保留请求关联和失败状态，不序列化整个请求', async () => {
  const { recordEvent, gatewayEvent } = await import('../dist/test-support.js')
  const { TracerProvider, SimpleSpanProcessor, InMemorySpanExporter } = await import('@opentelemetry/sdk-trace')
  const exporter = new InMemorySpanExporter()
  const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter })] })
  const key = 'private-user-controlled-id'
  const turn = 'private-opaque-turn'
  recordEvent(provider.getTracer("test"), key, 100, 142, { stage: 'ledger.reserve', result: 'insufficient_credits',
    prompt: 'secret-prompt', headers: { authorization: 'Bearer secret-token' } }, turn)
  await provider.forceFlush()
  const [span] = exporter.getFinishedSpans()
  assert.doesNotMatch(JSON.stringify(span.attributes), /private-|secret-|Bearer|prompt/)
  assert.match(span.attributes['xenix.request'], /^[0-9a-f]{32}$/)
  const event = gatewayEvent(key, 'settle', 503, 18)
  assert.equal(event.traceId, span.attributes['xenix.request'])
  assert.deepEqual(Object.keys(event).sort(), ['durationMs', 'event', 'revision', 'stage', 'status', 'traceId'])
  assert.doesNotMatch(JSON.stringify(event), /private-|secret-|Bearer|prompt/)
  assert.equal(span.status.code, 2)
  assert.deepEqual(span.duration, [0, 42000000])
  await provider.shutdown()
  assert.throws(() => loadConfig({ DATABASE_URL: 'postgres://localhost/db', XENIX_OTLP_TRACES_ENDPOINT: 'https://legacy.invalid' }))
})

test('Hono 的成功和拒绝请求共享路由模板，保留 W3C 父链并记录耗时', async () => {
  const { Hono } = await import('hono')
  const { trace, context, propagation } = await import('@opentelemetry/api')
  const { AsyncLocalStorageContextManager } = await import('@opentelemetry/context-async-hooks')
  const { W3CTraceContextPropagator } = await import('@opentelemetry/core')
  const { TracerProvider, SimpleSpanProcessor, InMemorySpanExporter } = await import('@opentelemetry/sdk-trace')
  const { observeHttp } = await import('../dist/test-support.js')
  const exporter = new InMemorySpanExporter()
  const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter })] })
  trace.setGlobalTracerProvider(provider)
  context.setGlobalContextManager(new AsyncLocalStorageContextManager().enable())
  propagation.setGlobalPropagator(new W3CTraceContextPropagator())
  try {
    const app = new Hono()
    app.use('*', observeHttp('api'))
    app.get('/orders/:id', c => c.body(null, Number(c.req.param('id'))))
    app.use('/orders/*', async (_, next) => next())
    for (const code of [200, 401]) {
      const headers = { traceparent: '00-' + 'a'.repeat(32) + '-' + 'b'.repeat(16) + '-01', 'x-request-id': String(code) }
      const res = await app.request('/orders/' + code + '?secret=hidden', { headers })
      assert.equal(res.status, code)
    }
    await provider.forceFlush()
    const spans = exporter.getFinishedSpans()
    assert.deepEqual(spans.map(s => s.attributes['http.response.status_code']), [200, 401])
    for (const s of spans) {
      assert.equal(s.attributes['http.route'], '/orders/:id')
      assert.equal(s.spanContext().traceId, 'a'.repeat(32))
      assert.equal(s.parentSpanContext.spanId, 'b'.repeat(16))
      assert.ok(s.duration[0] || s.duration[1])
      assert.doesNotMatch(JSON.stringify(s.attributes), /hidden/)
    }
  } finally {
    propagation.disable()
    context.disable()
    trace.disable()
    await provider.shutdown()
  }
})
