import { eq } from 'drizzle-orm'
import { z } from 'zod'
import type { Lookup, PaymentFact } from './payments'
import type { Config } from './config'
import { applyFact, type Commerce, freezeRefund, lockedOrder } from './commerce'
import { BusinessError } from './errors'
import { auditCommands } from './audit'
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
const response = z.object({ auditId: z.uuid(), orderId: z.uuid(), status: z.string(), refundId: z.uuid().optional(), refundAmount: z.int32().positive().optional() })

// Offline only. MBD requires a fresh merchant lookup. Jinshuju payments require a verified event or the autonomous reader.
// An operator may record an external refund only for the previously frozen balance.
export async function reviewStore(service: Commerce, config: Config, raw: unknown) {
  const input = storeReview.parse(raw)
  const { orderId, transactionId, amount, currency } = input
  if (!config.ADMIN_ACTOR || !config.ADMIN_TOKEN) throw new BusinessError('forbidden')
  const [lookup] = await service.db.select().from(orders).where(eq(orders.id, orderId))
  if (!lookup || (input.action !== 'confirm-refund' && lookup.quote.amount !== amount) || lookup.quote.currency !== currency)
    throw new BusinessError('state_conflict')
  const store = service.jinshuju
  const mbd = service.providers.mbd
  const provider = lookup.channel === 'jinshuju' ? store : lookup.channel === 'mbd' ? mbd : undefined
  if (!provider || lookup.merchant !== provider.merchant) throw new BusinessError('state_conflict')
  // A form can be repriced. Refund the order snapshot, never the replacement quote.
  const authorized = 'forms' in provider
    ? lookup.providerId && [...provider.forms.values()].includes(lookup.providerId)
    : lookup.providerId === config.MBD_WORK
  if (!authorized) throw new BusinessError('state_conflict')
  let fact: Lookup<PaymentFact> | undefined
  if (input.action === 'check-payment') {
    if (lookup.channel !== 'mbd' || !mbd) throw new BusinessError('state_conflict')
    fact = await mbd.queryPayment(lookupInput(lookup))
  }
  const command = auditCommands(service, config)
  const args = { key: input.key, body: input }
  const record = await command(lookup.channel + '-' + input.action, orderId, args, response, async (tx, auditId) => {
    const order = await lockedOrder(tx, orderId)
    const before = { status: order.status }
    let refundId: string | undefined
    let refundAmount = amount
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
        const frozen = await freezeRefund(tx, orderId, service.clock, 'reviewed-store')
        refundId = frozen.id
        refundAmount = frozen.amount
      } else {
        refundId = input.refundId
        if (!await applyFact(tx, provider, {
          kind: 'refund', orderId, transactionId, refundId, providerRefundId: input.providerRefundId,
          status: input.result, amount, currency,
        }, service.clock())) throw new BusinessError('state_conflict')
      }
    }
    const [updated] = await tx.select({ status: orders.status }).from(orders).where(eq(orders.id, orderId))
    const summary = { auditId, orderId, status: updated!.status, ...(refundId && { refundId, refundAmount }) }
    return { result: summary, before, after: summary }
  })
  if (record.status === 'paid') await service.advance(orderId)
  return { ...record, status: (await service.get(lookup.accountId, orderId)).status }
}

function lookupInput(order: typeof orders.$inferSelect) {
  return { orderId: order.id, providerId: order.providerId }
}
