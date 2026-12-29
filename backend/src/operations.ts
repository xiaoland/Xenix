import { randomUUID } from 'node:crypto'
import { and, asc, desc, eq, gt, inArray, isNull, sql } from 'drizzle-orm'
import type { Hono } from 'hono'
import type { z } from 'zod'
import {
  accountMergeRequest, accountMergeResponse, productResponse, reconciliationItem, reconciliationScan,
  refundResponse, versionResponse,
} from '../contract'
import { activeIdentities, digest, matchesSecret, sessionIsActive } from './accounts'
import { signer } from './auth'
import { Commerce, freezeRefund, reconcile, refundView, retryIssue, type Issue } from './commerce'
import type { Config } from './config'
import { bind, pagePosition, pageResult } from './contract-routes'
import type { Transaction } from './db'
import { BusinessError } from './errors'
import { fail, type Env } from './http'
import {
  accounts, aiRequests, authChallenges, creditGrantPolicies, creditLots, discrepancies, identities, modelRates,
  operationsAudit, orders, products, quotes, refunds, sessions, subscriptions, wallets,
} from './schema'
import type { Clock } from './clock'
import { moveCredits } from './wallet'

type Merge = z.infer<typeof accountMergeRequest>

async function merge(tx: Transaction, config: Config, input: Merge, auditId: string, clock: Clock) {
  const { sourceId, targetId, sourceProof, targetProof } = input
  if (sourceId === targetId) throw new BusinessError('merge_ineligible')
  if (!config.AUTH_SECRET) throw new BusinessError('invalid_merge_proof')
  const sign = signer(config)
  const proofs = [sign('proof', sourceProof), sign('proof', targetProof)]
  // Match the lock order used by the identity endpoints. Both proofs and accounts are exclusive.
  const challenges = await tx.select().from(authChallenges).where(inArray(authChallenges.proofDigest, proofs))
    .orderBy(asc(authChallenges.id)).for('update')
  const parties = [sourceId, targetId]
  const owners = await tx.select().from(accounts).where(inArray(accounts.id, parties)).orderBy(asc(accounts.id)).for('update')
  if (owners.length !== 2 || owners.some((row) => row.status !== 'active' || (row.id === sourceId && row.legacyCheckoutAt))) {
    throw new BusinessError('merge_ineligible')
  }
  const now = clock()
  for (const [index, id] of parties.entries()) {
    const proof = challenges.find((item) => item.proofDigest === proofs[index])
    if (!proof || !mergeProofMatches(proof, id, parties[1 - index]!, now, index === 0 ? 'merge_into' : 'accept_merge')
        || !await sessionIsActive(tx, id, proof.sessionId!, now)) throw new BusinessError('invalid_merge_proof')
    const [identity] = await tx.select().from(identities).where(and(activeIdentities(id), eq(identities.id, proof.identityId!)))
    if (!identity) throw new BusinessError('invalid_merge_proof')
  }
  const lots = await mergeableCredits(tx, sourceId)
  for (const lot of lots) {
    if (lot.available) await moveCredits(tx, lot, 'merge_revoke', auditId + ':' + lot.id, now)
  }
  await tx.update(authChallenges).set({ proofUsedAt: now }).where(inArray(authChallenges.proofDigest, proofs))
  const moved = await tx.update(identities).set({ accountId: targetId }).where(activeIdentities(sourceId))
    .returning({ id: identities.id })
  await tx.update(accounts).set({ status: 'merged', mergedInto: targetId }).where(eq(accounts.id, sourceId))
  const revoked = await tx.update(sessions).set({ revokedAt: now }).where(and(
    inArray(sessions.accountId, parties), isNull(sessions.revokedAt), gt(sessions.expiresAt, now),
  )).returning({ id: sessions.id })
  const result = { accountId: targetId, revokedSessions: revoked.length, auditId }
  return { result, before: { sourceId, targetId, free: lots.reduce((sum, lot) => sum + lot.available, 0) },
    after: { ...result, sourceId, identitiesMoved: moved.length } }
}

function mergeProofMatches(proof: typeof authChallenges.$inferSelect, accountId: string, targetId: string,
  now: Date, action: 'merge_into' | 'accept_merge',
) {
  return proof.accountId === accountId && proof.targetId === targetId && proof.purpose === 'reauth'
    && proof.reauthAction === action && !proof.proofUsedAt && proof.proofExpiresAt && proof.proofExpiresAt > now
    && proof.sessionId
}

async function mergeableCredits(tx: Transaction, sourceId: string) {
  const [source] = await tx.select({ debt: wallets.debt }).from(wallets).where(eq(wallets.accountId, sourceId))
  if (source?.debt) throw new BusinessError('merge_ineligible')
  const [order] = await tx.select({ id: orders.id }).from(orders).where(eq(orders.accountId, sourceId)).limit(1)
  const [subscription] = await tx.select().from(subscriptions).where(eq(subscriptions.accountId, sourceId)).limit(1)
  const [reservation] = await tx.select({ id: aiRequests.id }).from(aiRequests).where(and(
    eq(aiRequests.accountId, sourceId), eq(aiRequests.state, 'reserved'))).limit(1)
  const lots = await tx.select().from(creditLots).where(eq(creditLots.accountId, sourceId))
  if (order || subscription || reservation || lots.some((lot) => lot.bucket !== 'free' || lot.reserved || lot.frozen)) {
    throw new BusinessError('merge_ineligible')
  }
  return lots
}

const issueView = ({ id, channel, kind, reference, status, createdAt }: Issue) =>
  ({ id, channel, kind, reference, status, createdAt: createdAt.toISOString() })

type Command = { headers: { 'idempotency-key': string }; body: { reason: string } }
type Change<T> = { result: T; before?: unknown; after: unknown }

export function auditCommands({ db, clock }: Commerce, config: Config) {
  return async function command<T>(action: string, reference: string, input: Command, response: z.ZodType<T>,
    apply: (tx: Transaction, auditId: string) => Promise<Change<T>>,
  ): Promise<T> {
    const actor = config.ADMIN_ACTOR!
    const key = input.headers['idempotency-key']
    const inputHash = digest(JSON.stringify([action, reference, input.body]))
    return db.transaction(async (tx) => {
      await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${'admin:' + actor + ':' + key}, 0))`)
      const [old] = await tx.select().from(operationsAudit).where(and(
        eq(operationsAudit.actor, actor), eq(operationsAudit.key, key)))
      if (old) {
        if (old.inputHash !== inputHash) throw new BusinessError('idempotency_conflict')
        return response.parse(old.result)
      }
      const id = randomUUID()
      const { before, after, result } = await apply(tx, id)
      const value = response.parse(result)
      await tx.insert(operationsAudit).values({ id, actor, key, action, reference, inputHash,
        reason: input.body.reason, before, after, result: value, createdAt: clock() })
      return value
    })
  }
}

type AuditCommand = ReturnType<typeof auditCommands>

function catalogCommands(app: Hono<Env>, command: AuditCommand) {
  bind(app, 'PUT /v1/admin/catalog/products/{id}', (input) => {
    const id = input.params.id
    const { kind, name, active } = input.body
    const family = kind === 'plan' ? input.body.family : null
    return command('product', id, input, productResponse, async (tx, auditId) => {
      await tx.execute(sql`select pg_advisory_xact_lock(hashtextextended(${'product:' + id}, 0))`)
      const [before] = await tx.select().from(products).where(eq(products.id, id)).for('update')
      if (before && (before.kind !== kind || before.family !== family)) throw new BusinessError('state_conflict')
      const after = { id, kind, family, name, active }
      await tx.insert(products).values(after).onConflictDoUpdate({ target: products.id, set: { name, active } })
      return { result: { id, auditId }, before, after }
    })
  })
  bind(app, 'POST /v1/admin/catalog/products/{id}/quotes', (input) => {
    const productId = input.params.id
    return command('quote', productId, input, versionResponse, async (tx, auditId) => {
      const [product] = await tx.select().from(products).where(eq(products.id, productId)).for('update')
      if (!product) throw new BusinessError('not_found')
      if (product.kind === 'plan' && !input.body.validDays) throw new BusinessError('invalid_policy')
      const { effectiveAt, reason, ...values } = input.body
      const [row] = await tx.insert(quotes).values({ productId, ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    })
  })
  bind(app, 'POST /v1/admin/model-rates', (input) =>
    command('rate', input.body.operation, input, versionResponse, async (tx, auditId) => {
      const { effectiveAt, reason, ...values } = input.body
      if (values.model !== values.operation || (values.operation === 'embedding' && values.outputPerMillion !== 0)) {
        throw new BusinessError('invalid_policy')
      }
      const [row] = await tx.insert(modelRates).values({ ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    }))
  bind(app, 'POST /v1/admin/credit-grant-policies', (input) =>
    command('grant_policy', input.body.plan, input, versionResponse, async (tx, auditId) => {
      const { effectiveAt, reason, ...values } = input.body
      const [row] = await tx.insert(creditGrantPolicies).values({ ...values, effectiveAt: new Date(effectiveAt) })
        .onConflictDoNothing().returning()
      if (!row) throw new BusinessError('version_conflict')
      return { result: { id: row.id, auditId }, after: row }
    }))
}

function accountAndRefundCommands(app: Hono<Env>, service: Commerce, config: Config, command: AuditCommand) {
  const { db, clock } = service
  bind(app, 'POST /v1/admin/account-merges', (input) =>
    command('merge', input.body.sourceId, input, accountMergeResponse,
      (tx, auditId) => merge(tx, config, input.body, auditId, clock)))

  bind(app, 'POST /v1/admin/orders/{id}/refunds', async (input) => {
    const id = input.params.id
    const record = await command('refund', id, input, refundResponse, async (tx) => {
      const result = await freezeRefund(tx, id, clock)
      return { result, before: { status: 'fulfilled' }, after: { status: 'refund_pending', refundId: result.id } }
    })
    await service.advance(id, record.id)
    const [current] = await db.select().from(refunds).where(eq(refunds.id, record.id))
    return refundView(current!)
  })
}

function reconciliationRoutes(app: Hono<Env>, service: Commerce, command: AuditCommand) {
  const { db, clock } = service
  bind(app, 'GET /v1/admin/reconciliation', async ({ query }) => {
    const { limit, before } = pagePosition(query, discrepancies)
    const rows = await db.select().from(discrepancies).where(before)
      .orderBy(desc(discrepancies.createdAt), desc(discrepancies.id)).limit(limit + 1)
    return pageResult(rows, limit, issueView)
  })
  bind(app, 'POST /v1/admin/reconciliation', async (input) => {
    const { channel, date } = input.body
    const provider = service.providers[channel]
    if (!provider) throw new BusinessError('channel_unavailable')
    const bill = await provider.readReconciliation(date)
    return command('reconcile', channel + ':' + date, input, reconciliationScan, async (tx, auditId) => {
      if (bill === 'unknown') throw new BusinessError('service_unavailable')
      await reconcile(tx, provider, date, bill, clock())
      const result = { checked: bill.length, auditId }
      return { result, after: result }
    })
  })
  bind(app, 'POST /v1/admin/reconciliation/{id}/retry', (input) =>
    command('retry', input.params.id, input, reconciliationItem, async (tx) => {
      const [item] = await tx.select().from(discrepancies).where(eq(discrepancies.id, input.params.id))
      if (!item) throw new BusinessError('not_found')
      const result = issueView(await retryIssue(tx, item, clock()))
      return { result, before: issueView(item), after: result }
    }))
}

export function administration(app: Hono<Env>, service: Commerce, config: Config) {
  const { db } = service
  app.use('/v1/admin/*', async (c, next) => {
    if (!config.ADMIN_TOKEN || !matchesSecret('Bearer ' + config.ADMIN_TOKEN, c.req.header('Authorization') ?? '')) {
      return fail(c, 'forbidden')
    }
    await next()
  })

  const command = auditCommands(service, config)
  catalogCommands(app, command)
  accountAndRefundCommands(app, service, config, command)
  bind(app, 'GET /v1/admin/audit', async ({ query }) => {
    const { limit, before } = pagePosition(query, operationsAudit)
    const rows = await db.select().from(operationsAudit).where(before)
      .orderBy(desc(operationsAudit.createdAt), desc(operationsAudit.id)).limit(limit + 1)
    return pageResult(rows, limit, ({ id, actor, action, reference, reason, before, after, createdAt }) =>
      ({ id, actor, action, reference, reason, before, after, createdAt: createdAt.toISOString() }))
  })
  reconciliationRoutes(app, service, command)
}
