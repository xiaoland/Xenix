import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createApp, loadConfig, migrateForward, takeCall } from '../dist/test-support.js'

export async function checkHistory({ databaseUrl, sql }) {
  await sql("select pg_advisory_lock(hashtextextended('xenix:migrations',0))")
  try {
    await assert.rejects(migrateForward(databaseUrl, 'drizzle'), /Another migration/)
  } finally {
    await sql("select pg_advisory_unlock(hashtextextended('xenix:migrations',0))")
  }
  const { rows: [original] } = await sql('select * from drizzle.__drizzle_migrations order by id limit 1')
  for (const [field, edited] of [['hash', 'modified'], ['created_at', 1]]) {
    await sql('update drizzle.__drizzle_migrations set ' + field + '=$1 where id=$2', [edited, original.id])
    try {
      await assert.rejects(migrateForward(databaseUrl, 'drizzle'), /diverges/)
    } finally {
      await sql('update drizzle.__drizzle_migrations set ' + field + '=$1 where id=$2', [original[field], original.id])
    }
  }
  await migrateForward(databaseUrl, 'drizzle')
}

export async function checkBudgets({ db, env, sql }) {
  // 登录测试也会计入当日发送次数。用独立日期覆盖北京时间午夜的预算切换。
  const clock = () => new Date('2035-01-01T15:59:59Z')
  const cfg = { DATABASE_URL: env.DATABASE_URL, SMS_PROVIDER: 'pnvs', AUTH_SECRET: env.AUTH_SECRET,
    AUTH_PUBLIC_ORIGIN: 'https://business.example', PNVS_ROLE: 'DedicatedSms', PNVS_SIGN: 'Test', PNVS_TEMPLATE: 'T1', SMS_DAILY_LIMIT: '2' }
  assert.equal(loadConfig({ ...cfg, SMS_DAILY_LIMIT: undefined }).SMS_DAILY_LIMIT, undefined)
  assert.throws(() => loadConfig({ ...cfg, PNVS_ROLE: undefined }))
  const publicLogin = { ...cfg, XENIX_ENVIRONMENT: 'another-region', EMAIL_PROVIDER: 'worker',
    EMAIL_WORKER_URL: 'https://email.example/login', EMAIL_WORKER_SECRET: 'a'.repeat(48) }
  assert.equal(loadConfig(publicLogin).SMS_PROVIDER, 'pnvs')
  assert.equal(loadConfig(publicLogin).EMAIL_PROVIDER, 'worker')
  const account = createApp(db, loadConfig({ ...env, SMS_DAILY_LIMIT: '2' }), { clock })
  const tryPhone = n => account.request('/v1/auth/challenges', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ purpose: 'login', identity: { kind: 'sms', phone: '1301000000' + n } }),
  })
  const results = await Promise.all([1, 2, 3, 4].map(tryPhone))
  assert.deepEqual(results.map(r => r.status).sort(), [201, 201, 429, 429])
  for (const r of results.filter(r => r.status === 429)) assert.ok(Number(r.headers.get('retry-after')) > 0)
  assert.equal((await sql("select count(*)::int n from auth_challenges where subject like '+861301000000%'")).rows[0].n, 2)
  assert.equal(await takeCall(db, 'mbd', 0, clock()), false)
  const open = createApp(db, loadConfig({ ...env, SMS_DAILY_LIMIT: undefined }), { clock })
  const send = await open.request('/v1/auth/challenges', {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ purpose: 'login', identity: { kind: 'sms', phone: '13010000005' } }),
  })
  assert.equal(send.status, 201)
  const day = '2035-01-01'
  assert.equal((await sql("select attempts from provider_calls where day=$1 and provider='sms'", [day])).rows[0].attempts, 3)
  assert.equal(await takeCall(db, 'sms', 2, new Date('2035-01-01T16:00:00Z')), true)
}

export async function checkBackfill({ sql }) {
  const batch = await readFile(new URL('../backfills/gateway-model.sql', import.meta.url), 'utf8')
  const get = async () => (await sql('select * from ai_requests where "gatewayTariff" is not null order by id')).rows
  const original = await get()
  assert.ok(original.length)
  assert.equal(original[0].model, original[0].gatewayTariff.model)
  await sql('update ai_requests set model=operation::text where id=$1', [original[0].id])
  assert.equal((await sql(batch, [1])).rowCount, 1)
  assert.equal((await sql(batch, [1])).rowCount, 0)
  assert.deepEqual(await get(), original)
}

export async function checkAnalytics({ sql }) {
  const definition = await readFile(new URL('../../analytics/consumer.sql', import.meta.url), 'utf8')
  await sql(definition)
  await sql(definition)
  assert.equal((await sql('select coalesce(sum(inconsistent_debits),0) as mismatch from xenix_bi.ai_reconciliation')).rows[0].mismatch, 0)
  const patterns = await sql('select sum(responses)::int as responses, sum(copied)::int as copied from xenix_bi.response_patterns')
  assert.deepEqual(patterns.rows, [{ responses: 1, copied: 1 }])
  const result = await sql(`
    select (select sum(requests) from xenix_bi.inference) = (select count(*) from ai_requests) calls,
    (select sum(charged_credits) from xenix_bi.inference) = (select sum(charged) from ai_requests) billed,
    (select sum(turns) from xenix_bi.inference) >= 1 turns,
    (select sum(accounts) from xenix_bi.activation) = (select count(*) from accounts where status='active') signups,
    (select sum(net_fen) from xenix_bi.cashflow) =
      (select sum((quote->>'amount')::int) from orders where "paidAt" is not null)
        - (select sum(amount) from refunds where status='succeeded') net,
    (select count(*) from information_schema.columns where table_schema='xenix_bi'
        and column_name in ('id','accountId','requestId','turnId','email','subject','merchant','transactionId')) = 0 safe
  `)
  assert.deepEqual(result.rows, [{ calls:true, billed:true, turns:true, signups:true, net:true, safe:true }])
  await sql(`insert into xenix_bi.automation_sources
    select 'fixture', sha256(convert_to(id::text,'UTF8')) from accounts where status='active' limit 1`)
  const classified = await sql('select sum(automated_accounts) as automated from xenix_bi.activation')
  assert.equal(Number(classified.rows[0].automated), 1)
  await sql('delete from xenix_bi.automation_sources')
}

// The generator compares snapshots. Also compare what PostgreSQL actually installed:
// hand-edited SQL can apply successfully while silently omitting a modeled column.
export async function checkInstalledSchema({ sql }) {
  const metadata = async name => JSON.parse(await readFile(new URL('../drizzle/meta/' + name, import.meta.url), 'utf8'))
  const { entries } = await metadata('_journal.json')
  const latest = await metadata(entries.at(-1).tag.slice(0, 4) + '_snapshot.json')
  const expected = Object.values(latest.tables).flatMap(table => Object.values(table.columns).map(column =>
    [table.name, column.name, column.notNull]))
  const { rows } = await sql(`
    select c.relname as relation, a.attname as field, a.attnotnull as required
    from pg_catalog.pg_attribute a
    join pg_catalog.pg_class c on c.oid = a.attrelid
    where c.relnamespace = 'public'::regnamespace and c.relkind in ('r', 'p')
      and a.attnum > 0 and not a.attisdropped`)
  assert.deepEqual(rows.map(({ relation, field, required }) => [relation, field, required]).sort(), expected.sort())
}

// Replay a settled ledger row on a closed billing day without changing its postings.
export async function checkReconciliation({ sql }) {
  await sql('begin')
  try {
    const selected = await sql(`update ai_requests set provider='bailian', "providerCost"=0.012,
      "acceptedAt"='2020-01-01 16:00:00+00', model='fixture'
      where id=(select id from ai_requests where "billingBasis"='metered' and state='settled'
        and "gatewayCharge" > 0 limit 1) returning id`)
    const { id } = selected.rows[0]
    const difference = async () => (await sql(`select difference_cny from xenix_bi.ai_reconciliation
      where provider='bailian' and day='2020-01-02'`)).rows[0].difference_cny
    const snapshot = (scope, models) => sql(`insert into ai_cost_snapshots
      (provider, scope, period, currency, amount, models, "observedAt")
      values ('bailian', $1, '2020-01-01 16:00:00+00', 'CNY', 0.015, $2, now())
      on conflict (provider, scope, period, currency) do update set models=excluded.models`, [scope, models])
    await snapshot('account', null)
    assert.equal(await difference(), null, '账户余额不能替代密钥账单')
    await snapshot('api_key', ['other'])
    assert.equal(await difference(), null, '供应商未确认该模型')
    await snapshot('api_key', ['fixture'])
    assert.equal(await difference(), 0.003)
    await sql('update ai_requests set "gatewayCharge"=0 where id=$1', [id])
    assert.equal(await difference(), null, '网关回执与账本冲突')
    await sql(`update ai_requests set "gatewayCharge"=charged, "billingBasis"='estimated' where id=$1`, [id])
    assert.equal(await difference(), null, '估算扣费仍待核对')
  } finally {
    await sql('rollback')
  }
}
