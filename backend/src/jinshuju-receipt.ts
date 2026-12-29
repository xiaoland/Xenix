import { z } from 'zod'
import type { PaymentEvent, Quote } from './payments'

const row = z.strictObject({
  serial: z.string().regex(/^[1-9]\d*$/),
  due: z.string(), discount: z.string(), trade: z.string(), status: z.string(),
  channel: z.string(), product: z.string(), reference: z.string(),
})
const snapshot = z.strictObject({ form: z.string(), rows: z.array(row) })
type ReceiptQuote = Pick<Quote, 'amount' | 'currency' | 'kind' | 'name' | 'credits'>

function fen(input: string) {
  if (!/^\d+(?:\.\d{1,2})?$/.test(input)) throw new Error('amount')
  const [yuan, fraction = ''] = input.split('.')
  const value = Number(yuan) * 100 + Number(fraction.padEnd(2, '0'))
  if (!Number.isSafeInteger(value)) throw new Error('amount')
  return value
}

// Index the complete form once. Only an actual WeChat payment can settle a bound order.
export function receipts(input: unknown, form: string) {
  const data = snapshot.parse(input)
  if (data.form !== form) throw new Error('form')
  const serials = new Set<string>()
  const trades = new Set<string>()
  const entries = new Map<string, z.infer<typeof row>[]>()
  for (const r of data.rows) {
    if (serials.has(r.serial) || (r.trade && trades.has(r.trade))) throw new Error('duplicate')
    serials.add(r.serial)
    if (r.trade) trades.add(r.trade)
    if (['未付款', '未支付', '已超时'].includes(r.status)) continue
    const rows = entries.get(r.reference) ?? []
    rows.push(r)
    entries.set(r.reference, rows)
  }
  return (orderId: string, quote: ReceiptQuote): PaymentEvent | undefined => {
    const matches = entries.get(orderId.replaceAll('-', ''))
    if (!matches) return
    if (matches.length !== 1) throw new Error('ambiguous')
    const r = matches[0]!
    const amount = fen(r.due)
    const product = r.product.replace(/\s*（数量：1）$/, '')
    if (r.status !== '已付款' || r.channel !== '微信支付' || !/^\d{28}$/.test(r.trade) ||
        quote.kind !== 'pack' || quote.currency !== 'CNY' || amount <= 0 || amount !== quote.amount ||
        fen(r.discount) !== 0 || product === r.product ||
        product !== quote.name + ' · ' + Number(quote.credits) + ' 积分') throw new Error('unverified ' + JSON.stringify({
          serial: r.serial, status: r.status, channel: r.channel, tradeLength: r.trade.length,
          amount, discount: r.discount, product: r.product, expected: quote,
        }))
    return {
      eventId: form + '-' + r.serial,
      fact: { kind: 'payment', status: 'paid', currency: quote.currency, amount,
        transactionId: r.trade, sourceForm: form, orderId },
    }
  }
}
