import { eq } from 'drizzle-orm'
import { z } from 'zod'
import type { Config } from './config'
import { applyFact, type Commerce, freezeRefund, lockedOrder } from './commerce'
import { BusinessError } from './http'
import { auditCommands } from './operations'
import { orders } from './schema'

const reference = z.string().regex(/^[a-zA-Z0-9_-]{1,128}$/)
const common = {
  orderId: z.uuid(), key: z.uuid(), reason: z.string().trim().min(1).max(500),
  transactionId: reference, amount: z.int32().positive(), currency: z.literal('CNY'),
}
export const storeReview = z.discriminatedUnion('action', [
  z.strictObject({ ...common, action: z.literal('check-payment') }),
  z.strictObject({ ...common, action: z.literal('freeze-refund') }),
  z.strictObject({ ...common, action: z.literal('confirm-refund'), refundId: z.uuid(),
    providerRefundId: reference, result: z.enum(['succeeded', 'failed']) }),
])
const response = z.object({ auditId: z.uuid(), orderId: z.uuid(), status: z.string(), refundId: z.uuid().optional() })

// Offline operator command only. A late payment requires a fresh merchant lookup.
// An operator may record an external refund only for a previously frozen whole lot.
export async function reviewStore(service: Commerce, config: Config, raw: unknown) {
  const input = storeReview.parse(raw)
  const { orderId, transactionId, amount, currency } = input
  const provider = service.providers.mbd
  if (!provider || !config.ADMIN_ACTOR || !config.ADMIN_TOKEN) throw new BusinessError('forbidden')
  const [lookup] = await service.db.select().from(orders).where(eq(orders.id, orderId))
  if (!lookup || lookup.channel !== 'mbd' || lookup.merchant !== provider.merchant || lookup.providerId !== config.MBD_WORK
    || lookup.quote.amount !== amount || lookup.quote.currency !== currency) throw new BusinessError('state_conflict')
  const fact = input.action === 'check-payment' ? await provider.queryPayment(lookupInput(lookup)) : undefined
  const command = auditCommands(service, config)
  const args = { headers: { 'idempotency-key': input.key }, body: input }
  const record = await command('mbd-' + input.action, orderId, args, response, async (tx, auditId) => {
    const order = await lockedOrder(tx, orderId)
    const before = { status: order.status }
    let refundId: string | undefined
    if (input.action === 'check-payment') {
      if (!fact || typeof fact === 'string' || fact.status !== 'paid' || fact.transactionId !== transactionId
        || fact.orderId !== order.id || fact.amount !== amount || fact.currency !== currency) {
        throw new BusinessError('state_conflict')
      }
      if (order.status === 'closed') {
        await tx.update(orders).set({ status: 'closing' }).where(eq(orders.id, orderId))
      }
      if (!await applyFact(tx, provider, fact, service.clock())) throw new BusinessError('state_conflict')
    } else {
      if (order.transactionId !== transactionId) throw new BusinessError('state_conflict')
      if (input.action === 'freeze-refund') {
        refundId = (await freezeRefund(tx, orderId, service.clock, 'reviewed-mbd')).id
      } else {
        refundId = input.refundId
        if (!await applyFact(tx, provider, {
          kind: 'refund', orderId, transactionId, refundId, providerRefundId: input.providerRefundId,
          status: input.result, amount, currency,
        }, service.clock())) throw new BusinessError('state_conflict')
      }
    }
    const [after] = await tx.select({ status: orders.status }).from(orders).where(eq(orders.id, orderId))
    const summary = { auditId, orderId, status: after!.status, refundId }
    return { result: summary, before, after: summary }
  })
  if (record.status === 'paid') await service.advance(orderId)
  return { ...record, status: (await service.get(lookup.accountId, orderId)).status }
}

function lookupInput(order: typeof orders.$inferSelect) {
  return { orderId: order.id, providerId: order.providerId }
}
