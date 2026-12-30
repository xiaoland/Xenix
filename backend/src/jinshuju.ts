import { z } from 'zod'
import type { PaymentEvent } from './payments'
import type { Config } from './config'

// Free-plan x_field_1 is editable. Use it for matching only, never as proof of payment.
export function jinshujuStore(config: Config) {
  const { JINSHUJU_FORM: form, JINSHUJU_MERCHANT: merchant, JINSHUJU_QUOTE_ID: quoteId } = config
  if (!merchant) return
  const forms = new Map<string, string>(config.JINSHUJU_OFFERS)
  if (form && quoteId) forms.set(quoteId, form)
  return { channel: 'jinshuju' as const, merchant, forms, accepting: config.JINSHUJU_ACCEPT_NEW === 'true' }
}

export type JinshujuStore = NonNullable<ReturnType<typeof jinshujuStore>>

export function formLink(form: string, orderId: string) {
  const url = new URL('https://jinshuju.net/f/' + form)
  url.searchParams.set('x_field_1', orderId.replaceAll('-', ''))
  return { type: 'qr' as const, codeUrl: url.href }
}

// Only parse deliveries from the authenticated, paid-only rule. A generic entry
// or a browser redirect is not a payment signal. Discard all other form fields.
const paidNotice = z.object({
  form: z.string().regex(/^[A-Za-z0-9_-]{1,128}$/),
  entry: z.object({
    serial_number: z.int().positive(),
    x_field_1: z.string().regex(/^[0-9a-f]{32}$/),
    total_price: z.union([z.number(), z.string()]).transform(String)
      .pipe(z.string().regex(/^\d{1,8}(?:\.\d{1,2})?$/)),
    status: z.literal('paid').optional(),
    payment_status: z.literal('paid').optional(),
  }),
  status: z.literal('paid').optional(),
})

export function paidEvent(store: JinshujuStore, raw: unknown): PaymentEvent | { reason: string } {
  const parsed = paidNotice.safeParse(raw)
  if (!parsed.success) return { reason: parsed.error.message }
  const { form, entry } = parsed.data
  if (![...store.forms.values()].includes(form)) return { reason: 'unknown_form: ' + form }
  const compact = entry.x_field_1
  const id = z.uuid().safeParse([compact.slice(0,8), compact.slice(8,12), compact.slice(12,16),
    compact.slice(16,20), compact.slice(20)].join('-'))
  if (!id.success) return { reason: 'invalid_order_id: ' + compact }
  const [yuan, fen = ''] = entry.total_price.split('.')
  const amount = Number(yuan) * 100 + Number(fen.padEnd(2, '0'))
  if (!amount || amount > 2147483647) return { reason: 'invalid_amount: ' + entry.total_price }
  // A serial number is unique within a form, not across a merchant's forms.
  const eventId = form + '-' + entry.serial_number
  return { eventId, fact: { kind: 'payment', status: 'paid', orderId: id.data,
    currency: 'CNY', amount, sourceForm: form, transactionId: eventId } }
}
