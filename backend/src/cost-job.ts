import Models, { GetBillingOverviewRequest } from '@alicloud/modelstudio20260210'
import { $OpenApiUtil } from '@alicloud/openapi-core'
import { z } from 'zod'
import { ecsCredential, sdkDefault } from './aliyun'
import type { Clock } from './clock'
import type { Config } from './config'
import type { Database } from './db'
import { backgroundFailure, type TraceConfig } from './traces'
import { costSnapshots } from './schema'

const hourMs = 3_600_000
const cny = z.string().regex(/^-?\d{1,12}(?:\.\d{1,12})?$/)
const groupNames = z.array(z.string().min(1).max(160))
type Settings = TraceConfig & Pick<Config, 'BILLING_ROLE' | 'BAILIAN_REGION' | 'BAILIAN_COST_KEY_ID' | 'DEEPSEEK_BALANCE_KEY'>

export async function recordCost(db: Database, observedAt: Date, provider: 'bailian' | 'deepseek',
  period: Date, value: string | undefined, currency?: string, groups?: string[]) {
  if (currency !== 'CNY') throw new Error('Unexpected currency')
  const amount = cny.parse(value?.replaceAll(',', ''))
  const models = groups === undefined ? null : groupNames.parse(groups)
  await db.insert(costSnapshots).values({
    provider, period, currency, observedAt, amount, models,
    scope: provider === 'bailian' ? 'api_key' : 'account',
  }).onConflictDoUpdate({
    target: [costSnapshots.provider, costSnapshots.scope, costSnapshots.period, costSnapshots.currency],
    set: { observedAt, amount, models },
  })
}

async function collect(db: Database, clock: Clock, config: Settings, hour: Date) {
  async function deepseek() {
    const result = await fetch('https://api.deepseek.com/user/balance', {
      headers: { Authorization: 'Bearer ' + config.DEEPSEEK_BALANCE_KEY }, redirect: 'error', signal: AbortSignal.timeout(10000),
    })
    if (!result.ok) throw new Error('DeepSeek balance HTTP ' + result.status + ' ' + await result.text())
    const accounts = z.object({ balance_infos: z.array(z.object({
      currency: z.string(), total_balance: z.string(),
    })) }).parse(await result.json()).balance_infos
    const balance = accounts.find(a => a.currency === 'CNY')
    await recordCost(db, clock(), 'deepseek', hour, balance?.total_balance, balance?.currency)
  }
  async function bailian(sdk: Models, keyId: string, daysAgo: number) {
    const day = new Date(hour.getTime() + 8 * hourMs - daysAgo * 24 * hourMs).toISOString().slice(0, 10)
    const { body } = await sdk.getBillingOverview(new GetBillingOverviewRequest({
      granularity: 'DAY', timePeriod: { start: day, end: day }, regionId: config.BAILIAN_REGION,
      groupBy: [{ code: 'BASE_MODEL' }],
      filter: { dimensions: [{ code: 'API_KEY_ID', values: [keyId], selectType: 'IN' }] },
    }))
    if (!body?.success) throw new Error('Billing unavailable ' + day + ' ' + JSON.stringify(body))
    // Empty dates have no currency or invoice. Do not fabricate a zero-CNY bill.
    if (body.data?.groups?.length === 0 && !body.data.currency && Number(body.data.totalAmount) === 0) return
    await recordCost(db, clock(), 'bailian', new Date(day + 'T00:00:00+08:00'), body.data?.totalAmount,
      body.data?.currency, body.data?.groups?.flatMap(group => group.key ? [group.key] : []))
  }

  const status: Record<string, string> = {}
  async function check(name: string, work: () => Promise<void>) {
    const started = Date.now()
    try { await work(); status[name] = 'ok' }
    catch (e) {
      backgroundFailure(config, 'billing.collect', name, e, started)
      status[name] = 'failed'
    }
  }
  const keyId = config.BAILIAN_COST_KEY_ID
  await Promise.all([config.DEEPSEEK_BALANCE_KEY && check('deepseek', deepseek), (async () => {
    if (!keyId) return
    const sdk = new (sdkDefault(Models))(new $OpenApiUtil.Config({
      credential: ecsCredential(config.BILLING_ROLE!), disableSdkUserAgentInsights: true,
      endpoint: 'modelstudio.' + config.BAILIAN_REGION + '.aliyuncs.com', regionId: config.BAILIAN_REGION, connectTimeout: 3500, readTimeout: 8000,
    }))
    for (const days of [0, 1, 2]) await check('billing-' + days, () => bailian(sdk, keyId, days))
  })()])
  if (Object.values(status).every(s => s === 'ok')) console.info('Provider costs collected', status)
  else console.error('Provider cost collection incomplete', status)
}

// Tick from the existing backend recovery loop. A slow provider must never delay wallet or order recovery.
export function costCollection(db: Database, clock: Clock, config: Settings, run = collect) {
  let lastSlot: number | undefined
  let running: Promise<void> | undefined
  return {
    tick() {
      if (!config.BAILIAN_COST_KEY_ID && !config.DEEPSEEK_BALANCE_KEY) return
      const now = clock().getTime()
      const slot = Math.floor((now - 7 * 60_000) / hourMs)
      if (running || slot === lastSlot) return
      lastSlot = slot
      running = run(db, clock, config, new Date(Math.floor(now / hourMs) * hourMs))
        .catch(error => backgroundFailure(config, 'billing.collect', 'collect', error, now))
        .finally(() => { running = undefined })
    },
    async drain() { await running },
  }
}
