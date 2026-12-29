import assert from 'node:assert/strict'
import { createHash, randomUUID, scryptSync } from 'node:crypto'
import { once } from 'node:events'
import { readFile } from 'node:fs/promises'
import { serve } from '@hono/node-server'
import { getConnInfo } from '@hono/node-server/conninfo'
import pg from 'pg'
import Stripe from 'stripe'
import { createApp, loadConfig, openDatabase } from '../dist/test-support.js'
import { createTestRoles } from './privileges.mjs'
import { consumerHttp } from './consumer-http.mjs'
import { fakeModelAndBilling, localSecret } from './upstream-double.mjs'

const adminUrl = new URL(process.env.XENIX_TEST_DATABASE_URL ?? process.env.DATABASE_URL
  ?? 'postgres://xenix:xenix-dev-only@127.0.0.1:55492/xenix_credits')
const devHost = adminUrl.hostname === '127.0.0.1' && adminUrl.port === '55492' && adminUrl.pathname === '/xenix_credits'
const ciHost = process.env.GITHUB_ACTIONS === 'true' && adminUrl.hostname === '127.0.0.1'
  && adminUrl.port === '55482' && adminUrl.pathname === '/xenix_consumer'
assert.ok((devHost || ciHost) && !adminUrl.search && adminUrl.protocol === 'postgres:',
  'Tests require the designated local PostgreSQL instance')

export async function disposableDatabase(t) {
  const parent = new pg.Client({ connectionString: adminUrl.href })
  await parent.connect()
  const dbName = 'xenix_credits_test_' + randomUUID().replaceAll('-', '')
  const databaseUrl = new URL(adminUrl)
  databaseUrl.pathname = '/' + dbName
  let created = false
  let pgClient
  let service
  const listeners = []
  t.after(async () => {
    for (const listener of listeners) {
      const closed = new Promise((resolve) => listener.close(resolve))
      listener.closeAllConnections()
      await closed
    }
    try {
      await service?.close()
      await pgClient?.end()
    } finally {
      try {
        // pg-pool can finish end() before its last socket closes. Let PostgreSQL
        // wait for disconnects and report leaked clients instead of killing them.
        if (created) await parent.query('DROP DATABASE "' + dbName + '"')
      } finally {
        await parent.end()
      }
    }
  })
  await parent.query('CREATE DATABASE "' + dbName + '" TEMPLATE template0')
  created = true
  pgClient = new pg.Client({ connectionString: databaseUrl.href })
  pgClient.setTypeParser(1700, Number) // Match the number mode of the money columns in the disposable fixture.
  await pgClient.connect()
  if (ciHost) await createTestRoles((query, params) => pgClient.query(query, params))
  const runtime = new URL(databaseUrl)
  if (ciHost) runtime.searchParams.set('options', '-c role=xenix')
  service = openDatabase(runtime.href)
  return { ciHost, databaseUrl: databaseUrl.href, sql: (text, params) => pgClient.query(text, params), db: service.db, listeners }
}

async function installLegacy(sql) {
  const initial = await readFile(new URL('../drizzle/0000_modern_the_hand.sql', import.meta.url), 'utf8')
  const journal = JSON.parse(await readFile(new URL('../drizzle/meta/_journal.json', import.meta.url), 'utf8'))
  await sql(initial)
  await sql('create schema drizzle; create table drizzle.__drizzle_migrations (id serial primary key, hash text not null, created_at bigint)')
  await sql('insert into drizzle.__drizzle_migrations (hash, created_at) values ($1, $2)',
    [createHash('sha256').update(initial).digest('hex'), journal.entries[0].when])
  const accountId = '10000000-0000-4000-8000-000000000001'
  const email = 'legacy@example.com'
  const password = 'legacy-password-only-test'
  const salt = 'legacy-salt-test'
  const token = 'b'.repeat(42) + 'Y'
  await sql('insert into accounts (id, email, "passwordHash", credits) values ($1, $2, $3, 17)',
    [accountId, email, salt + ':' + scryptSync(password, salt, 32).toString('hex')])
  await sql(`insert into credit_ledger (reference, "accountId", amount, reason, "createdAt") values
    ('stripe:checkout:cs_old', $1, 20, 'topup', '2026-01-01'),
    ('model:legacy-request', $1, -3, 'model', '2026-01-02')`, [accountId])
  await sql(`insert into sessions values ($1, $2, '2090-01-01')`,
    [createHash('sha256').update(token).digest('hex'), accountId])
  await sql(`insert into subscriptions values ('sub_old', $1, 'cus_old', 'active')`, [accountId])
  return { accountId, email, password, token }
}

export async function consumerFixture(t) {
  const logs = []
  t.mock.method(console, 'error', (...args) => logs.push(args))
  const { ciHost, databaseUrl, sql, db, listeners } = await disposableDatabase(t)
  const legacy = await installLegacy(sql)
  const fake = fakeModelAndBilling()
  listeners.push(fake.server)
  if (!fake.server.listening) await once(fake.server, 'listening')
  const host = '127.0.0.1'
  const upstreamPort = fake.server.address().port
  const env = {
    DATABASE_URL: databaseUrl, NODE_ENV: 'test', HOST: host,
    AUTH_SECRET: 'local-fixture-key-do-not-deploy-123456789',
    EMAIL_PROVIDER: 'double', SMS_PROVIDER: 'double', WECHAT_LOGIN_PROVIDER: 'double',
    WECHAT_PAY_PROVIDER: 'double', ADMIN_TOKEN: 'test-admin-' + randomUUID(), ADMIN_ACTOR: 'test-operator',
    MODEL_API_URL: 'http://' + host + ':' + upstreamPort + '/v1', MODEL_API_KEY: 'private-upstream-test-secret',
    CHAT_MODEL: 'private-upstream-chat', CHAT_CONTEXT_WINDOW: '128000', EMBEDDING_MODEL: 'private-upstream-embedding',
    EMBEDDING_DIMENSIONS: '2', EMBEDDING_PROFILE: 'fixture-vectors-v1',
    AI_MAX_OUTPUT_TOKENS: '64', AI_TIMEOUT_MS: '1500', AI_DISCONNECT_GRACE_MS: '500',
    STRIPE_SECRET_KEY: 'sk_test_fixture', STRIPE_WEBHOOK_SECRET: localSecret,
    STRIPE_TOPUP_PRICE: 'price_topup', STRIPE_TOPUP_CREDITS: '20',
    STRIPE_SUBSCRIPTION_PRICE: 'price_subscription', STRIPE_SUBSCRIPTION_CREDITS: '50',
    BILLING_RETURN_URL: 'https://example.com/account',
  }
  const stripe = new Stripe(env.STRIPE_SECRET_KEY, { host, port: upstreamPort, protocol: 'http', maxNetworkRetries: 0 })
  const config = loadConfig(env)
  let ms = Date.now() + 10_000
  const clock = () => new Date(ms)
  const advance = (delta) => { ms += delta }
  const application = createApp(db, config, { clock, stripe, connectionInfo: getConnInfo })
  const api = serve({ fetch: application.fetch, hostname: host, port: 0 })
  listeners.push(api)
  if (!api.listening) await once(api, 'listening')
  const origin = 'http://' + host + ':' + api.address().port

  return {
    ...consumerHttp(origin), ciHost, application, logs, legacy, fake, db, clock, advance, sql, databaseUrl, env, host, logins: {},
  }
}
