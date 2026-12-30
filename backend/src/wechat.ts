import {
  createCipheriv, createDecipheriv, generateKeyPairSync, randomBytes, randomUUID, sign, verify,
} from 'node:crypto'
import { and, eq, gte, lt } from 'drizzle-orm'
import { z } from 'zod'
import type { doublePaymentControl } from '../contract'
import type { Database } from './db'
import { BusinessError } from './errors'
import {
  InvalidWebhook, type Fact, type PaymentFact, type PaymentInput, type PaymentLookup,
  type PaymentProvider, type RefundInput,
} from './payments'
import { doubleRefunds, doubleTrades } from './schema'
import type { Clock } from './clock'

const appid = 'wx_xenix_double'
const mchid = 'test-merchant'
const serial = 'PUB_KEY_ID_1000000001'
const identifier = z.string().min(1).max(128)
const money = z.number().int().positive()
const envelope = z.object({
  id: identifier, event_type: identifier, resource_type: z.literal('encrypt-resource'),
  resource: z.object({
    algorithm: z.literal('AEAD_AES_256_GCM'), ciphertext: z.base64(),
    associated_data: z.string(), nonce: z.string().length(12), original_type: z.enum(['transaction', 'refund']),
  }),
})
const compact = (id: string) => id.replaceAll('-', '')
const localId = z.string().regex(/^[0-9a-f]{32}$/).transform((s) =>
  [s.slice(0, 8), s.slice(8, 12), s.slice(12, 16), s.slice(16, 20), s.slice(20)].join('-')).pipe(z.uuid())
const trade = z.object({
  mchid: z.literal(mchid), appid: z.literal(appid), trade_type: z.literal('NATIVE'),
  out_trade_no: localId, transaction_id: identifier, trade_state: z.literal('SUCCESS'),
  amount: z.object({ total: money, currency: z.string() }),
})
const refund = z.object({
  mchid: z.literal(mchid), out_trade_no: localId, out_refund_no: localId, transaction_id: identifier,
  refund_id: identifier, refund_status: z.enum(['SUCCESS', 'CLOSED', 'ABNORMAL']),
  amount: z.object({ total: money, refund: money, currency: z.string().optional() }),
})

type Control = z.infer<typeof doublePaymentControl>
type Fault = Extract<Control, { action: 'fault' }>
type Trade = typeof doubleTrades.$inferSelect
function paymentFact(row: Trade): PaymentFact {
  const { orderId, amount, currency, transactionId, status } = row
  const common = { orderId, amount, currency, kind: 'payment' as const }
  if (status === 'paid') return { ...common, status, transactionId }
  if (status === 'closed') return { ...common, status }
  return { ...common, status: 'pending', providerId: compact(orderId), action: { type: 'qr', codeUrl: row.codeUrl } }
}

// No merchant credentials or network. The double issues Native v3 envelopes with ephemeral platform keys.
export function wechatDouble(db: Database, clock: Clock) {
  const transport = notificationTransport(clock)
  const faults = new Map<Fault['operation'], Fault['result']>()
  return { provider: doubleProvider(db, clock, transport, faults), control: doubleControls(db, clock, transport, faults) }
}

function notificationTransport(clock: Clock) {
  const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 })
  const key = randomBytes(32)
  function notification(fact: Exclude<Fact, { kind: 'external_refund' }>) {
    const common = { mchid, out_trade_no: compact(fact.orderId) }
    const original_type = fact.kind === 'payment' ? 'transaction' : 'refund'
    let payload
    let event_type
    if (fact.kind === 'payment' && fact.status === 'paid') {
      event_type = 'TRANSACTION.SUCCESS'
      payload = { ...common, appid, transaction_id: fact.transactionId, trade_state: 'SUCCESS', trade_type: 'NATIVE',
        amount: { total: fact.amount, currency: fact.currency } }
    } else if (fact.kind === 'refund' && fact.status !== 'pending') {
      const refund_status = fact.status === 'succeeded' ? 'SUCCESS' : fact.status === 'failed' ? 'CLOSED' : 'ABNORMAL'
      event_type = 'REFUND.' + refund_status
      payload = { ...common, transaction_id: fact.transactionId, refund_id: fact.providerRefundId,
        out_refund_no: compact(fact.refundId), refund_status,
        amount: { total: fact.amount, refund: fact.amount, currency: fact.currency } }
    } else throw new BusinessError('state_conflict')
    const nonce = randomBytes(9).toString('base64url')
    const cipher = createCipheriv('aes-256-gcm', key, nonce)
    cipher.setAAD(Buffer.from(original_type))
    const ciphertext = Buffer.concat([cipher.update(JSON.stringify(payload)), cipher.final(), cipher.getAuthTag()])
    const body = JSON.stringify({
      id: randomUUID(), create_time: clock().toISOString(), event_type, resource_type: 'encrypt-resource',
      resource: { original_type, algorithm: 'AEAD_AES_256_GCM', associated_data: original_type, nonce,
        ciphertext: ciphertext.toString('base64') },
    })
    const timestamp = String(Math.floor(clock().getTime() / 1000))
    const salt = randomBytes(16).toString('hex')
    const signature = sign('RSA-SHA256', Buffer.from([timestamp, salt, body, ''].join('\n')), privateKey)
    return { headers: { 'wechatpay-timestamp': timestamp, 'wechatpay-nonce': salt,
      'wechatpay-signature': signature.toString('base64'), 'wechatpay-serial': serial }, body }
  }

  function decode(raw: Buffer, headers: Headers) {
    const timestamp = headers.get('wechatpay-timestamp')
    const salt = headers.get('wechatpay-nonce')
    const signature = headers.get('wechatpay-signature')
    if (headers.get('wechatpay-serial') !== serial || !timestamp || !/^\d{10}$/.test(timestamp) || !salt || !signature
        || Math.abs(Number(timestamp) - clock().getTime() / 1000) > 300) throw new InvalidWebhook()
    const message = Buffer.concat([Buffer.from(timestamp + '\n' + salt + '\n'), raw, Buffer.from('\n')])
    if (!verify('RSA-SHA256', message, publicKey, Buffer.from(signature, 'base64'))) throw new InvalidWebhook()
    const { id: eventId, resource, event_type } = envelope.parse(JSON.parse(raw.toString()))
    const bytes = Buffer.from(resource.ciphertext, 'base64')
    const decipher = createDecipheriv('aes-256-gcm', key, resource.nonce)
    decipher.setAAD(Buffer.from(resource.associated_data))
    decipher.setAuthTag(bytes.subarray(-16))
    const data = JSON.parse(Buffer.concat([decipher.update(bytes.subarray(0, -16)), decipher.final()]).toString())
    return { eventId, fact: notificationFact(resource.original_type, event_type, data) }
  }

  return { notification, decode }
}

function notificationFact(originalType: 'transaction' | 'refund', event_type: string, data: unknown): Fact {
  if (originalType === 'transaction') {
    const value = trade.parse(data)
    if (event_type !== 'TRANSACTION.SUCCESS') throw new InvalidWebhook()
    return { kind: 'payment', status: 'paid', orderId: value.out_trade_no, transactionId: value.transaction_id,
      amount: value.amount.total, currency: value.amount.currency }
  }
  const value = refund.parse(data)
  if (event_type !== 'REFUND.' + value.refund_status || value.amount.total !== value.amount.refund) throw new InvalidWebhook()
  return { kind: 'refund', orderId: value.out_trade_no, transactionId: value.transaction_id,
    refundId: value.out_refund_no, providerRefundId: value.refund_id, amount: value.amount.refund,
    currency: value.amount.currency ?? 'CNY',
    status: value.refund_status === 'SUCCESS' ? 'succeeded' : value.refund_status === 'CLOSED' ? 'failed' : 'abnormal' }
}

type DoubleTransport = ReturnType<typeof notificationTransport>
type DoubleFaults = Map<Fault['operation'], Fault['result']>

function doubleProvider(db: Database, clock: Clock, { decode }: DoubleTransport, faults: DoubleFaults): PaymentProvider {
  async function run<T>(operation: Fault['operation'], execute: () => Promise<T>) {
    const fault = faults.get(operation)
    if (fault === 'unknown') return 'unknown' as const
    const result = await execute()
    return fault === 'lost_response' ? 'unknown' as const : result
  }

  async function lookup({ orderId }: PaymentLookup) {
    const [row] = await db.select().from(doubleTrades).where(eq(doubleTrades.orderId, orderId))
    return row ? paymentFact(row) : 'missing' as const
  }
  function newTrade(input: PaymentInput, status: Trade['status']) {
    const { orderId, amount, currency } = input
    return { orderId, amount, currency, status, transactionId: compact(randomUUID()),
      codeUrl: 'weixin://wxpay/bizpayurl?pr=TEST' + compact(orderId), changedAt: clock() }
  }

  return {
    channel: 'wechat', merchant: mchid,
    createPayment: (input) => run('createPayment', async () => {
      await db.insert(doubleTrades).values(newTrade(input, 'pending')).onConflictDoNothing()
      return lookup({ orderId: input.orderId, providerId: null })
    }),
    queryPayment: (input) => run('queryPayment', () => lookup(input)),
    closePayment: (input) => run('closePayment', () => db.transaction(async (tx) => {
      // A tombstone prevents a delayed create from reopening the same trade number.
      await tx.insert(doubleTrades).values(newTrade(input, 'closed')).onConflictDoNothing()
      const match = eq(doubleTrades.orderId, input.orderId)
      const [row] = await tx.select().from(doubleTrades).where(match).for('update')
      if (row!.status === 'closed' || row!.status === 'paid') return paymentFact(row!)
      const [updated] = await tx.update(doubleTrades).set({
        status: row!.status === 'pay_on_close' ? 'paid' : 'closed', changedAt: clock(),
      }).where(match).returning()
      return paymentFact(updated!)
    })),
    async verifyNotification(payload, headers) {
      try { return decode(payload, headers) } catch { throw new InvalidWebhook() }
    },
    ...doubleRefundsApi(db, clock, lookup, run),
    readReconciliation: (date) => run('bill', async () => {
      const start = new Date(date)
      const end = new Date(start.getTime() + 86400_000)
      const trades = await db.select().from(doubleTrades).where(and(
        gte(doubleTrades.changedAt, start), lt(doubleTrades.changedAt, end), eq(doubleTrades.status, 'paid'),
      ))
      const refunds = await db.select().from(doubleRefunds).where(and(
        gte(doubleRefunds.changedAt, start), lt(doubleRefunds.changedAt, end),
      ))
      return [...trades.map(paymentFact), ...refunds.map((r) => r.fact)]
    }),
  }

}

type RunDouble = <T>(operation: Fault['operation'], execute: () => Promise<T>) => Promise<T | 'unknown'>

function doubleRefundsApi(db: Database, clock: Clock,
  lookup: (input: PaymentLookup) => Promise<PaymentFact | 'missing'>, run: RunDouble,
): Pick<PaymentProvider, 'createRefund' | 'queryRefund'> {
  return {
    createRefund: (input: RefundInput) => run('createRefund', async () => {
      const paid = await lookup({ orderId: input.orderId, providerId: null })
      if (paid === 'missing' || paid.status !== 'paid' || paid.transactionId !== input.transactionId
          || paid.amount !== input.amount || paid.currency !== input.currency) return 'unknown' as const
      await db.insert(doubleRefunds).values({
        orderId: input.orderId, refundId: input.refundId, changedAt: clock(),
        fact: { ...input, kind: 'refund', status: 'pending', providerRefundId: compact(randomUUID()) },
      }).onConflictDoNothing()
      const [row] = await db.select().from(doubleRefunds).where(eq(doubleRefunds.refundId, input.refundId))
      return row?.fact ?? 'unknown' as const
    }),
    queryRefund: ({ refundId }) => run('queryRefund', async () => {
      const [row] = await db.select().from(doubleRefunds).where(eq(doubleRefunds.refundId, refundId))
      return row?.fact ?? 'missing' as const
    }),
  }
}

function doubleControls(db: Database, clock: Clock, { notification }: DoubleTransport, faults: DoubleFaults) {
  return async function control(input: Control) {
    if (input.action === 'fault') {
      faults.set(input.operation, input.result)
      return
    }
    if (input.action === 'payment') {
      if (input.notify && input.result !== 'paid') throw new BusinessError('state_conflict')
      const [row] = await db.update(doubleTrades).set({ status: input.result, changedAt: clock() })
        .where(eq(doubleTrades.orderId, input.orderId)).returning()
      if (!row) throw new BusinessError('not_found')
      return input.notify ? notification(paymentFact(row)) : undefined
    }
    if (input.notify && input.result === 'pending') throw new BusinessError('state_conflict')
    const match = eq(doubleRefunds.refundId, input.refundId)
    const [row] = await db.select().from(doubleRefunds).where(match)
    if (!row) throw new BusinessError('not_found')
    const fact = { ...row.fact, status: input.result }
    await db.update(doubleRefunds).set({ fact, changedAt: clock() }).where(match)
    return input.notify ? notification(fact) : undefined
  }
}
