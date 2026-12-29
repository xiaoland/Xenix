import { and, eq, inArray, isNull, notInArray, sql } from 'drizzle-orm'
import { z } from 'zod'
import { lockAccount } from './accounts'
import { auditCommands } from './audit'
import type { Commerce } from './commerce'
import type { Config } from './config'
import type { Transaction } from './db'
import { BusinessError } from './errors'
import { accounts, aiRequests, creditLots, identities, orders, sessions, subscriptions, wallets } from './schema'

const request = z.strictObject({
  action: z.enum(['suspend-account', 'restore-account', 'close-account']),
  accountId: z.uuid(), key: z.uuid(), reason: z.string().trim().min(1).max(500),
  ticket: z.string().regex(/^[A-Za-z0-9_-]{1,128}$/),
})
const response = z.object({ auditId: z.uuid(), accountId: z.uuid(), status: z.enum(['active', 'suspended', 'closed']) })

async function requireSettled(tx: Transaction, id: string) {
  const [wallet] = await tx.select().from(wallets).where(eq(wallets.accountId, id))
  const lots = await tx.select().from(creditLots).where(eq(creditLots.accountId, id))
  const [request] = await tx.select({ id: aiRequests.id }).from(aiRequests).where(and(
    eq(aiRequests.accountId, id), eq(aiRequests.state, 'reserved'))).limit(1)
  const [order] = await tx.select({ id: orders.id }).from(orders).where(and(
    eq(orders.accountId, id), inArray(orders.status, ['pending_payment', 'closing', 'paid', 'refund_pending']))).limit(1)
  const [plan] = await tx.select().from(subscriptions).where(and(
    eq(subscriptions.accountId, id), notInArray(subscriptions.status, ['canceled', 'incomplete_expired']))).limit(1)
  if (!wallet || wallet.debt || request || order || plan ||
      lots.some(lot => lot.reserved || lot.frozen || (lot.bucket !== 'free' && lot.available))) {
    throw new BusinessError('state_conflict')
  }
}

// Internal review only. Confirm ownership and disposition of outstanding rights in the support ticket first.
export async function reviewAccount(service: Commerce, config: Config, raw: unknown) {
  if (!config.ADMIN_ACTOR || !config.ADMIN_TOKEN) throw new BusinessError('forbidden')
  const input = request.parse(raw)
  const { accountId, action, ticket } = input
  return auditCommands(service, config)(action, accountId, { key: input.key, body: input }, response, async (tx, auditId) => {
    const account = await lockAccount(tx, accountId)
    if (!account || account.status !== (action === 'restore-account' ? 'suspended' : 'active')) {
      throw new BusinessError('state_conflict')
    }
    const now = service.clock()
    const status = action === 'suspend-account' ? 'suspended' : action === 'restore-account' ? 'active' : 'closed'
    if (status === 'closed') {
      await requireSettled(tx, accountId)
      await tx.update(identities).set({ removedAt: now, subject: sql`'removed:' || ${identities.id}::text` })
        .where(eq(identities.accountId, accountId))
    }
    if (status !== 'active') {
      await tx.update(sessions).set({ revokedAt: now })
        .where(and(eq(sessions.accountId, accountId), isNull(sessions.revokedAt)))
    }
    await tx.update(accounts).set({ status, ...(status === 'closed' && { email: null, passwordHash: null }) })
      .where(eq(accounts.id, accountId))
    const result = { auditId, accountId, status } as const
    return { result, before: { status: account.status }, after: { status, ticket } }
  })
}
