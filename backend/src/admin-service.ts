import { desc, eq, sql } from 'drizzle-orm'
import type { z } from 'zod'
import {
  accountMergeRequest, accountMergeResponse, productResponse, reconciliationItem, reconciliationScan,
  refundResponse, versionResponse,
} from '../contract'
import { Commerce, freezeRefund, reconcile, refundView, retryIssue, type Issue } from './commerce'
import type { Config } from './config'
import { BusinessError } from './errors'
import { creditGrantPolicies, discrepancies, modelRates, operationsAudit, products, quotes, refunds } from './schema'
import { merge } from './account-merge'
import { auditCommands } from './audit'
import { pagePosition, pageResult, type Page } from './pagination'
import type { productRequest, quoteRequest, modelRateRequest, grantPolicyRequest, refundRequest, reconciliationRequest } from '../contract'

const issueView = ({ id, channel, kind, reference, status, createdAt }: Issue) =>
  ({ id, channel, kind, reference, status, createdAt: createdAt.toISOString() })

export function adminService(service: Commerce, config: Config) {
  const { db, clock } = service
  const command = auditCommands(service, config)

  function product(id: string, key: string, body: z.infer<typeof productRequest>) {
    const { kind, name, active } = body
    const family = kind === 'plan' ? body.family : null
    return command('product', id, { key, body }, productResponse, async (tx, auditId) => {
      await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${'product:' + id}, 0))`)
      const [before] = await tx.select().from(products).where(eq(products.id, id)).for('update')
      if (before && (before.kind !== kind || before.family !== family)) throw new BusinessError('state_conflict')
      const after = { id, kind, family, name, active }
      await tx.insert(products).values(after).onConflictDoUpdate({ target: products.id, set: { name, active } })
      return { result: { id, auditId }, before, after }
    })
  }

  function quote(productId: string, key: string, body: z.infer<typeof quoteRequest>) {
    return command('quote', productId, { key, body }, versionResponse, async (tx, auditId) => {
      const [product] = await tx.select().from(products).where(eq(products.id, productId)).for('update')
      if (!product) throw new BusinessError('not_found')
      if (product.kind === 'plan' && !body.validDays) throw new BusinessError('invalid_policy')
      const { effectiveAt, reason, ...values } = body
      const [row] = await tx.insert(quotes).values({ productId, ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    })
  }

  function rate(key: string, body: z.infer<typeof modelRateRequest>) {
    return command('rate', body.operation, { key, body }, versionResponse, async (tx, auditId) => {
      const { effectiveAt, reason, ...values } = body
      if (values.model !== values.operation || (values.operation === 'embedding' && values.outputPerMillion !== 0)) {
        throw new BusinessError('invalid_policy')
      }
      const [row] = await tx.insert(modelRates).values({ ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    })
  }

  function grantPolicy(key: string, body: z.infer<typeof grantPolicyRequest>) {
    return command('grant_policy', body.plan, { key, body }, versionResponse, async (tx, auditId) => {
      const { effectiveAt, reason, ...values } = body
      const [row] = await tx.insert(creditGrantPolicies).values({ ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    })
  }

  function mergeAccounts(key: string, body: z.infer<typeof accountMergeRequest>) {
    return command('merge', body.sourceId, { key, body }, accountMergeResponse,
      (tx, auditId) => merge(tx, config, body, auditId, clock))
  }

  async function refund(id: string, key: string, body: z.infer<typeof refundRequest>) {
    const record = await command('refund', id, { key, body }, refundResponse, async (tx) => {
      const result = await freezeRefund(tx, id, clock)
      return { result, before: { status: 'fulfilled' }, after: { status: 'refund_pending', refundId: result.id } }
    })
    await service.advance(id, record.id)
    const [current] = await db.select().from(refunds).where(eq(refunds.id, record.id))
    return refundView(current!)
  }

  async function issues(query: Page) {
    const { limit, before } = pagePosition(query, discrepancies)
    const rows = await db.select().from(discrepancies).where(before)
      .orderBy(desc(discrepancies.createdAt), desc(discrepancies.id)).limit(limit + 1)
    return pageResult(rows, limit, issueView)
  }

  async function reconcileDay(key: string, body: z.infer<typeof reconciliationRequest>) {
    const { channel, date } = body
    const provider = service.providers[channel]
    if (!provider) throw new BusinessError('channel_unavailable')
    const bill = await provider.readReconciliation(date)
    return command('reconcile', channel + ':' + date, { key, body }, reconciliationScan, async (tx, auditId) => {
      if (bill === 'unknown') throw new BusinessError('service_unavailable')
      await reconcile(tx, provider, date, bill, clock())
      const result = { checked: bill.length, auditId }
      return { result, after: result }
    })
  }

  function retry(targetId: string, key: string, body: z.infer<typeof refundRequest>) {
    return command('retry', targetId, { key, body }, reconciliationItem, async (tx) => {
      const [item] = await tx.select().from(discrepancies).where(eq(discrepancies.id, targetId))
      if (!item) throw new BusinessError('not_found')
      const result = issueView(await retryIssue(tx, item, clock()))
      return { result, before: issueView(item), after: result }
    })
  }

  async function audit(query: Page) {
    const { limit, before } = pagePosition(query, operationsAudit)
    const rows = await db.select().from(operationsAudit).where(before)
      .orderBy(desc(operationsAudit.createdAt), desc(operationsAudit.id)).limit(limit + 1)
    return pageResult(rows, limit, ({ id, actor, action, reference, reason, before, after, createdAt }) =>
      ({ id, actor, action, reference, reason, before, after, createdAt: createdAt.toISOString() }))
  }

  return { product, quote, rate, grantPolicy, mergeAccounts, refund, issues, reconcileDay, retry, audit }
}
