import assert from 'node:assert/strict'
import { once } from 'node:events'
import { pathToFileURL } from 'node:url'
import { serve } from '@hono/node-server'
import { consumerHttp } from './consumer-http.mjs'
import { disposableDatabase } from './consumer-fixture.mjs'
import { checkPrivileges } from './privileges.mjs'
import { migrateForward } from '../dist/test-support.js'
import { test } from 'node:test'

test('上一版 API 在新结构和新授权下仍可注册、写会话并访问钱包与订单', async t => {
  const { databaseUrl, ciHost, sql, listeners } = await disposableDatabase(t)
  assert.ok(ciHost, 'Requires the disposable CI PostgreSQL cluster')
  await migrateForward(databaseUrl, 'drizzle')
  await checkPrivileges(sql)

  const previous = await import(pathToFileURL(process.argv[2]).href)
  const runtime = new URL(databaseUrl)
  runtime.searchParams.set('options', '-c role=xenix')
  const config = previous.loadConfig({
    DATABASE_URL: runtime.href, HOST: '127.0.0.1', NODE_ENV: 'test',
    EMAIL_PROVIDER: 'double', AUTH_SECRET: 'temporary-rollback-probe-test-secret',
  })
  const service = previous.openDatabase(runtime.href)
  try {
    const app = previous.createApp(service.db, config)
    const server = serve({ fetch: app.fetch, hostname: config.HOST, port: 0 })
    listeners.push(server)
    if (!server.listening) await once(server, 'listening')
    const { call, login } = consumerHttp('http://127.0.0.1:' + server.address().port)
    await call('/healthz')
    const { token, accountId } = await login('compatibility@example.com')
    assert.equal((await call('/v1/me', { token })).id, accountId)
    for (const path of ['/v1/wallet', '/v1/wallet/entries', '/v1/usage', '/v1/catalog', '/v1/orders']) {
      await call(path, { token })
    }
  } finally {
    await service.close()
  }
})
