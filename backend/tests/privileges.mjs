import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const load = file => readFile(new URL(file, import.meta.url), 'utf8')

// The production grants execute against a throwaway database. Only this connection
// owns the test data. HTTP traffic uses an independent pool running as xenix.
export async function createTestRoles(sql) {
  for (const name of ['xenix', 'xenixbi', 'xenixbackfill']) {
    if (!(await sql('select 1 from pg_roles where rolname=$1', [name])).rowCount) {
      await sql('create role ' + name + ' nologin')
    }
  }
}

export async function checkPrivileges(sql) {
  const grants = await load('../../infra/consumer/host/privileges.sql')
  await sql(grants)
  await sql(await load('../../analytics/consumer.sql'))
  await sql(grants) // An API redeploy must preserve independently published views.
  try {
    await sql('set role xenix')
    for (const query of ['delete from orders where false', 'update credit_ledger set amount=0 where false',
      'update payment_events set id=id where false', 'select amount from ai_cost_snapshots limit 0',
      'create table public.unexpected (id integer)']) {
      await assert.rejects(sql(query), { code: '42501' })
    }
    await sql('set role xenixbi')
    await sql('select * from xenix_bi.activation limit 0')
    await sql('select * from xenix_bi.response_patterns limit 0')
    await assert.rejects(sql('select * from public.response_events'), { code: '42501' })
    await assert.rejects(sql('select * from xenix_bi.provider_balances'), { code: '42501' })
    await assert.rejects(sql('select * from public.accounts'), { code: '42501' })
    await sql('set role xenixbackfill')
    await sql(await load('../backfills/gateway-model.sql'), [1])
    await assert.rejects(sql('update ai_requests set state=state where false'), { code: '42501' })
  } finally {
    await sql('reset role')
  }
  // Simulated payment providers have their own tables only in the local HTTP suite.
  await sql('grant select, insert, update on double_trades, double_refunds to xenix')
}
