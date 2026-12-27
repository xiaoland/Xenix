import { eq } from 'drizzle-orm'
import { z } from 'zod'
import type { Lookup, PaymentFact } from './payments'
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
  z.strictObject({ ...common, action: z.literal('confirm-jinshuju-payment'),
    merchant: z.string().min(1).max(128), form: reference, x_field_1: z.string().regex(/^[0-9a-f]{32}$/),
    status: z.literal('paid'), paidAt: z.iso.datetime({ offset: true }) }),
  z.strictObject({ ...common, action: z.literal('freeze-refund') }),
  z.strictObject({ ...common, action: z.literal('confirm-refund'), refundId: z.uuid(),
    providerRefundId: reference, result: z.enum(['succeeded', 'failed']) }),
])
const response = z.object({ auditId: z.uuid(), orderId: z.uuid(), status: z.string(), refundId: z.uuid().optional() })

// Offline only. MBD is queried live. Jinshuju requires operator attestation from the merchant dashboard.
// An operator may record an external refund only for a previously frozen whole lot.
export async function reviewStore(service: Commerce, config: Config, raw: unknown) {
  const input = storeReview.parse(raw)
  const { orderId, transactionId, amount, currency } = input
  if (!config.ADMIN_ACTOR || !config.ADMIN_TOKEN) throw new BusinessError('forbidden')
  const [lookup] = await service.db.select().from(orders).where(eq(orders.id, orderId))
  if (!lookup || lookup.quote.amount !== amount || lookup.quote.currency !== currency)
    throw new BusinessError('state_conflict')
  const store = service.jinshuju
  const mbd = service.providers.mbd
  const provider = lookup.channel === 'jinshuju' ? store : lookup.channel === 'mbd' ? mbd : undefined
  if (!provider || lookup.merchant !== provider.merchant ||
      lookup.providerId !== (lookup.channel === 'jinshuju' ? store?.form : config.MBD_WORK))
    throw new BusinessError('state_conflict')
  let fact: Lookup<PaymentFact> | undefined
  if (input.action === 'check-payment') {
    if (lookup.channel !== 'mbd' || !mbd) throw new BusinessError('state_conflict')
    fact = await mbd.queryPayment(lookupInput(lookup))
  } else if (input.action === 'confirm-jinshuju-payment') {
    const paidAt = new Date(input.paidAt)
    if (lookup.channel !== 'jinshuju' || input.merchant !== lookup.merchant || input.form !== lookup.providerId ||
        input.x_field_1 !== orderId.replaceAll('-', '') || paidAt.getTime() < Math.floor(lookup.createdAt.getTime() / 1000) * 1000 ||
        paidAt > service.clock()) throw new BusinessError('state_conflict')
    fact = { kind: 'payment' as const, status: input.status, transactionId, amount, currency, orderId, paidAt }
  }
  const command = auditCommands(service, config)
  const args = { headers: { 'idempotency-key': input.key }, body: input }
  const operation = input.action === 'confirm-jinshuju-payment' ? 'confirm-payment' : input.action
  const record = await command(lookup.channel + '-' + operation, orderId, args, response, async (tx, auditId) => {
    const order = await lockedOrder(tx, orderId)
    const before = { status: order.status }
    let refundId: string | undefined
    if (input.action === 'check-payment' || input.action === 'confirm-jinshuju-payment') {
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
        refundId = (await freezeRefund(tx, orderId, service.clock, 'reviewed-store')).id
      } else {
        refundId = input.refundId
        if (!await applyFact(tx, provider, {
          kind: 'refund', orderId, transactionId, refundId, providerRefundId: input.providerRefundId,
          status: input.result, amount, currency,
        }, service.clock())) throw new BusinessError('state_conflict')
      }
    }
    const [updated] = await tx.select({ status: orders.status }).from(orders).where(eq(orders.id, orderId))
    const summary = { auditId, orderId, status: updated!.status, ...(refundId && { refundId }) }
    const after = input.action === 'confirm-jinshuju-payment'
      ? { ...summary, merchant: input.merchant, form: input.form, transactionId, paidAt: input.paidAt, amount, currency }
      : summary
    return { result: summary, before, after }
  })
  if (record.status === 'paid') await service.advance(orderId)
  return { ...record, status: (await service.get(lookup.accountId, orderId)).status }
}

function lookupInput(order: typeof orders.$inferSelect) {
  return { orderId: order.id, providerId: order.providerId }
}
