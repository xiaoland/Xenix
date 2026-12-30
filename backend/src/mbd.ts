import { z } from 'zod'
import type { Config } from './config'
import type { PaymentProvider } from './payments'

// Ordinary creator storefront, not the separate MBD Pay product. No payment notification
// or charge initiation API is available here. Only an authenticated lookup is evidence.
const receipt = z.object({
  code: z.literal(200),
  result: z.object({
    orderid: z.string().regex(/^[a-zA-Z0-9_-]{1,128}$/),
    creatorid: z.string(), urlkey: z.string(), out_order_id: z.string().optional(),
    orderamount: z.union([z.string(), z.number()]).transform(String)
      .pipe(z.string().regex(/^\d{1,8}(?:\.\d{1,2})?$/)),
    state: z.enum(['success', 'cancel', 'invalid']),
  }),
})
const missing = z.object({ code: z.literal(400), error_info: z.literal('无此订单') })
const reference = (id: string) => id.replaceAll('-', '')

export function mbdProvider(config: Config, acquire: () => Promise<boolean>, transport = fetch): PaymentProvider | undefined {
  const { MBD_TOKEN: token, MBD_CREATOR: creator, MBD_WORK: work, MBD_QUOTE_ID: quoteId } = config
  if (!token || !creator || !work || !quoteId) return
  return {
    channel: 'mbd', merchant: creator, quoteId, checkIntervalMs: 30_000,
    async createPayment({ orderId, amount, currency }) {
      const url = new URL('https://mbd.pub/o/bread/' + encodeURIComponent(work))
      url.searchParams.set('out_order_id', reference(orderId))
      return { kind: 'payment', status: 'pending', orderId, providerId: work, amount, currency,
        action: { type: 'qr', codeUrl: url.href } }
    },
    async queryPayment({ orderId, providerId }) {
      // No purchase link has been issued yet.
      if (!providerId) return 'missing'
      const ref = reference(orderId)
      try {
        if (!await acquire()) return 'unknown'
        const response = await transport('https://x.mbd.pub/api/order-detail?out_order_id=' + ref, {
          headers: { 'x-token': token }, signal: AbortSignal.timeout(5000), redirect: 'error',
        })
        const body: unknown = await response.json()
        if (response.status === 400 && missing.safeParse(body).success) return 'missing'
        const parsed = receipt.safeParse(body)
        if (!response.ok || !parsed.success) return 'unknown'
        const order = parsed.data.result
        if (order.creatorid !== creator || order.urlkey !== providerId ||
          (order.out_order_id !== undefined && order.out_order_id !== ref)) return 'unknown'
        const [yuan, fen = ''] = order.orderamount.split('.')
        const amount = Number(yuan) * 100 + Number(fen.padEnd(2, '0'))
        const fact = { kind: 'payment' as const, orderId, currency: 'CNY', amount }
        if (order.state === 'success') return { ...fact, status: 'paid', transactionId: order.orderid }
        return { ...fact, status: 'closed' }
      } catch {
        return 'unknown'
      }
    },
    // Closes the local offer after a missing lookup. An external work link cannot be revoked.
    async closePayment({ orderId, amount, currency }) {
      return { kind: 'payment', status: 'closed', orderId, amount, currency }
    },
    async verifyNotification() { return undefined },
    async createRefund() { return 'unknown' },
    async queryRefund() { return 'unknown' },
    async readReconciliation() { return 'unknown' },
  }
}
